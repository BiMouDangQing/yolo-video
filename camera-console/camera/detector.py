"""YOLO26 实时检测引擎。

在独立线程里消费最新一帧（旧帧直接丢弃，避免画面延迟堆积），
把标注后的 JPEG 交给 MJPEG 接口。torch / ultralytics 全部惰性导入，
未安装检测依赖时控制台仍可正常用于相机调试。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import cv2
import numpy as np

from .kalman_tracker import KalmanTracker
from .reid import ReIDMatcher

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"


def _version_tuple(text: str) -> tuple[int, ...]:
    out: list[int] = []
    for part in text.split(".")[:3]:
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


_NAMES_CACHE: dict[str, dict[int, str]] = {}


def load_class_names(model_path: str | None) -> dict[int, str]:
    """读取模型的类别名（带缓存，避免重复加载 YOLO）。"""
    if not model_path:
        return {}
    key = str(model_path)
    if key in _NAMES_CACHE:
        return _NAMES_CACHE[key]
    try:
        from ultralytics import YOLO

        model = YOLO(key)
        names = {int(k): str(v) for k, v in model.names.items()}
    except Exception:  # noqa: BLE001 - 类别名拿不到时返回空，不影响检测
        return {}
    _NAMES_CACHE[key] = names
    return names


def precision_kwargs(half: bool) -> dict:
    """ultralytics 8.4 起 half=True 已弃用，改为 quantize=16。"""
    if not half:
        return {}
    try:
        import ultralytics

        if _version_tuple(ultralytics.__version__) >= (8, 4):
            return {"quantize": 16}
    except Exception:  # noqa: BLE001 - 版本拿不到时退回旧参数
        pass
    return {"half": True}


def list_models() -> list[dict]:
    if not MODELS_DIR.is_dir():
        return []
    items = []
    for path in sorted(MODELS_DIR.glob("*.pt")):
        items.append({"name": path.name, "path": str(path), "sizeMB": round(path.stat().st_size / 1024**2, 1)})
    return items


def import_model(filename: str, data: bytes) -> dict:
    """把上传的模型文件保存到 models/ 目录，返回模型信息。

    文件名做安全处理：只保留 basename，过滤非法字符，拒绝非 .pt 后缀。
    """
    from werkzeug.utils import secure_filename

    safe = secure_filename(filename) or ""
    if not safe.lower().endswith(".pt"):
        raise RuntimeError("只支持 .pt 格式的模型文件")
    # secure_filename 可能剥掉中文等字符，若结果为空则退回一个固定名
    if not safe or safe == ".pt":
        safe = f"imported_model_{int(time.time())}.pt"

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = MODELS_DIR / safe
    # 同名文件覆盖（用户重复导入同名模型视为更新）
    dest.write_bytes(data)

    # 校验文件可被 YOLO 加载（失败则回滚，避免留下坏文件）
    try:
        from ultralytics import YOLO

        probe = YOLO(str(dest))
        task = getattr(probe, "task", "")
        names_count = len(getattr(probe, "names", {}) or {})
        _NAMES_CACHE.pop(str(dest), None)
    except Exception as exc:  # noqa: BLE001
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"模型文件无法被 ultralytics 加载：{exc}") from exc

    return {
        "name": dest.name,
        "path": str(dest),
        "sizeMB": round(dest.stat().st_size / 1024**2, 1),
        "task": task,
        "classes": names_count,
    }


def runtime_info() -> dict:
    """探测检测依赖与 GPU，供前端展示与置灰。"""
    info = {"available": False, "torch": "", "cuda": False, "gpus": [], "models": list_models()}
    try:
        import torch
    except ImportError as exc:
        info["error"] = f"缺少 torch（{exc.name}）"
        return info
    info["torch"] = torch.__version__
    info["cuda"] = bool(torch.cuda.is_available())
    if info["cuda"]:
        for i in range(torch.cuda.device_count()):
            info["gpus"].append({"id": f"cuda:{i}", "name": torch.cuda.get_device_name(i)})
    else:
        info["gpus"].append({"id": "cpu", "name": "CPU"})
    try:
        import ultralytics

        info["ultralytics"] = ultralytics.__version__
        cfg = Path(ultralytics.__file__).parent / "cfg" / "models" / "26"
        info["yolo26"] = cfg.is_dir() and any(cfg.glob("yolo26*.yaml"))
        info["available"] = bool(info["yolo26"])
        if not info["yolo26"]:
            info["error"] = "当前 ultralytics 版本不含 YOLO26 支持（需要 8.4 及以上）"
    except ImportError as exc:
        info["error"] = f"缺少 ultralytics（{exc.name}）"
    return info


class DetectionEngine:
    """单路检测线程。start() / stop() 幂等。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition()
        self._pending: np.ndarray | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._model = None
        self._names: dict[int, str] = {}
        self._device = "cpu"
        self._conf = 0.25
        self._iou = 0.45
        self._imgsz = 640
        self._half = False
        self._class_ids: list[int] | None = None
        self._model_name = ""
        self._error = ""
        self._track = False
        self._tracker = "bytetrack.yaml"
        self._predict = False
        self._predict_detail = False

        # 卡尔曼滤波器：trackId -> KalmanTracker
        self._kf_lock = threading.Lock()
        self._kf: dict[int, KalmanTracker] = {}

        # 重识别（ReID）：目标短暂丢失后重出现时复用旧 ID
        # 丢失目标池：trackId -> {label, cx, cy, lost_at(帧序号), box}
        self._reid_lock = threading.Lock()
        self._reid = ReIDMatcher(max_lost=30, dist_thresh=80.0)

        self._out_lock = threading.Lock()
        self._jpeg: bytes | None = None
        self._seq = 0
        self._detections: list[dict] = []
        self._counts: dict[str, int] = {}
        self._infer_ms = 0.0
        self._processed = 0
        self._stamps: list[float] = []

        # 后处理（作用于分割 mask，与检测同线程）
        self._task = ""
        self._post_op = ""
        self._post_params: dict = {}
        self._post_jpeg: bytes | None = None
        self._post_meta: dict = {}
        self._post_proc_ms = 0.0
        self._post_error = ""

    # ------------------------------------------------------------- 生命周期
    def start(
        self,
        model_path: str | Path,
        device: str = "auto",
        conf: float = 0.25,
        iou: float = 0.45,
        imgsz: int = 640,
        half: bool = False,
        class_ids: list[int] | None = None,
        track: bool = False,
        tracker: str = "bytetrack.yaml",
        predict: bool = False,
        predict_detail: bool = False,
    ) -> dict:
        self.stop()
        path = Path(model_path)
        if not path.is_file():
            raise RuntimeError(f"模型文件不存在：{path}")

        try:
            import torch
            from ultralytics import YOLO
        except ImportError as exc:  # noqa: BLE001
            raise RuntimeError(f"缺少检测依赖（{exc.name}），请用带 torch + ultralytics 的环境启动") from exc

        resolved = device
        if resolved == "auto":
            resolved = "cuda:0" if torch.cuda.is_available() else "cpu"
        if resolved.startswith("cuda") and not torch.cuda.is_available():
            resolved = "cpu"

        model = YOLO(str(path))
        use_half = bool(half) and resolved.startswith("cuda")

        with self._lock:
            self._model = model
            self._names = dict(model.names)
            self._task = getattr(model, "task", "")
            self._device = resolved
            self._conf = float(conf)
            self._iou = float(iou)
            self._imgsz = int(imgsz)
            self._half = use_half
            self._class_ids = list(class_ids) if class_ids else None
            self._model_name = path.name
            self._track = bool(track)
            self._tracker = tracker or "bytetrack.yaml"
            self._predict = bool(predict)
            self._predict_detail = bool(predict_detail)
            self._error = ""
            self._processed = 0
            self._stamps.clear()
            self._post_op = ""
            self._post_params = {}
            self._post_error = ""
            with self._kf_lock:
                self._kf.clear()
            with self._out_lock:
                self._jpeg = None
                self._detections = []
                self._counts = {}
                self._infer_ms = 0.0
                self._post_jpeg = None
                self._post_meta = {}
            self._running = True
            self._thread = threading.Thread(target=self._loop, name="detect-loop", daemon=True)
            self._thread.start()

        return self.status()

    def stop(self) -> None:
        with self._cond:
            self._running = False
            self._pending = None
            self._cond.notify_all()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        with self._lock:
            self._model = None
            self._names = {}
            self._error = ""
            self._track = False
            self._predict = False
            self._predict_detail = False
            self._post_op = ""
            self._post_params = {}
        with self._kf_lock:
            self._kf.clear()
        # 重识别状态重置：停止后重新开启检测时，历史丢失池不应影响新会话
        self._reid = ReIDMatcher(max_lost=30, dist_thresh=80.0)
        with self._out_lock:
            self._jpeg = None
            self._detections = []
            self._counts = {}
            self._infer_ms = 0.0
            self._post_jpeg = None
            self._post_meta = {}

    # ------------------------------------------------------------- 数据提交
    def submit(self, frame: np.ndarray) -> None:
        """只保留最新帧：检测慢于采集时丢中间帧，避免延迟越积越大。"""
        if not self._running:
            return
        with self._cond:
            self._pending = frame
            self._cond.notify()

    def latest_jpeg(self) -> bytes | None:
        with self._out_lock:
            return self._jpeg

    def latest_post_jpeg(self) -> bytes | None:
        with self._out_lock:
            return self._post_jpeg

    # ------------------------------------------------------------- 推理循环
    def _loop(self) -> None:
        while True:
            with self._cond:
                while self._running and self._pending is None:
                    self._cond.wait(0.5)
                if not self._running:
                    return
                frame = self._pending
                self._pending = None
            if frame is None:
                continue

            model = self._model
            if model is None:
                return

            kwargs = {
                "device": self._device,
                "conf": self._conf,
                "iou": self._iou,
                "imgsz": self._imgsz,
                "verbose": False,
            }
            kwargs.update(precision_kwargs(self._half))
            if self._class_ids:
                kwargs["classes"] = self._class_ids

            with self._lock:
                track = self._track
                tracker_cfg = self._tracker

            try:
                if track:
                    result = model.track(frame, persist=True, tracker=tracker_cfg, **kwargs)[0]
                else:
                    result = model.predict(frame, **kwargs)[0]
            except Exception as exc:  # noqa: BLE001 - 单帧失败不应终止整条流
                with self._lock:
                    self._error = f"推理失败：{exc}"
                time.sleep(0.05)
                continue

            # 重识别：目标短暂丢失后重出现时复用旧 ID。
            # 必须在 plot() 之前改写 result.boxes.id，保证画面标签与 API 的
            # trackId 一致（否则画面上显示的仍是 ByteTrack 分配的新 ID）。
            if track and result.boxes is not None and result.boxes.id is not None:
                try:
                    _apply_reid(result, self._names, self._reid)
                except Exception as exc:  # noqa: BLE001 - ReID 失败不应终止整条流
                    with self._lock:
                        self._error = f"重识别失败：{exc}"

            annotated = result.plot()

            # 提取分割 mask（原图分辨率），供后处理算子使用
            masks = _extract_masks(result, frame)

            # 后处理（作用于 mask，与检测同线程，实时）
            post_jpeg = None
            post_meta: dict = {}
            post_ms = 0.0
            with self._lock:
                op = self._post_op
                params = dict(self._post_params)
            if op and masks:
                from . import postprocess as pp
                t0 = time.perf_counter()
                try:
                    post_img, post_meta = pp.run(op, frame, masks, params)
                    ok2, pbuf = cv2.imencode(".jpg", post_img, [int(cv2.IMWRITE_JPEG_QUALITY), 84])
                    if ok2:
                        post_jpeg = pbuf.tobytes()
                    post_ms = (time.perf_counter() - t0) * 1000
                    self._post_error = ""
                except Exception as exc:  # noqa: BLE001 - 单帧后处理失败不应终止检测
                    post_meta = {}
                    self._post_error = str(exc)

            dets = []
            counts: dict[str, int] = {}
            motions: dict[int, dict] = {}
            with self._lock:
                predict = self._predict and track
                predict_detail = self._predict_detail
            if result.boxes is not None and len(result.boxes):
                xyxy = result.boxes.xyxy.cpu().numpy()
                confs = result.boxes.conf.cpu().numpy()
                clss = result.boxes.cls.cpu().numpy().astype(int)
                track_ids = None
                if result.boxes.id is not None:
                    track_ids = result.boxes.id.cpu().numpy().astype(int)
                for i, ((x1, y1, x2, y2), cf, cid) in enumerate(zip(xyxy, confs, clss)):
                    label = self._names.get(int(cid), str(cid))
                    det = {
                        "label": label,
                        "conf": round(float(cf), 3),
                        "xyxy": [round(float(x1), 1), round(float(y1), 1), round(float(x2), 1), round(float(y2), 1)],
                    }
                    tid = int(track_ids[i]) if track_ids is not None else None
                    if tid is not None:
                        det["trackId"] = tid
                        # 卡尔曼速度估计与方向预测
                        if predict:
                            cx = (float(x1) + float(x2)) / 2.0
                            cy = (float(y1) + float(y2)) / 2.0
                            with self._kf_lock:
                                kf = self._kf.get(tid)
                                if kf is None:
                                    kf = KalmanTracker()
                                    self._kf[tid] = kf
                            vx, vy, ex, ey = kf.update(cx, cy)
                            speed = float((vx * vx + vy * vy) ** 0.5)
                            # 方向角（度，0 = 向右，逆时针）
                            deg = float(np.degrees(np.arctan2(-vy, vx))) % 360.0
                            det["velocity"] = [round(vx, 2), round(vy, 2)]
                            det["speed"] = round(speed, 2)
                            det["direction"] = round(deg, 1)
                            motions[tid] = {
                                "vx": vx, "vy": vy, "cx": cx, "cy": cy,
                                "ex": ex, "ey": ey, "speed": speed, "deg": deg,
                                "label": label,
                            }
                    dets.append(det)
                    counts[label] = counts.get(label, 0) + 1

            # 在标注图上绘制运动方向箭头
            if motions:
                annotated = _draw_motion_arrows(annotated, motions, detail=predict_detail)

            ok, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if not ok:
                continue

            now = time.monotonic()
            with self._out_lock:
                self._jpeg = buf.tobytes()
                self._detections = dets
                self._counts = counts
                self._infer_ms = float(result.speed.get("inference", 0.0))
                self._processed += 1
                self._seq += 1
                self._post_jpeg = post_jpeg
                self._post_meta = post_meta
                self._post_proc_ms = post_ms
                self._stamps.append(now)
                if len(self._stamps) > 30:
                    self._stamps = self._stamps[-30:]

    # ------------------------------------------------------------- 状态
    def status(self) -> dict:
        with self._lock:
            running = self._running
            base = {
                "enabled": running,
                "model": self._model_name,
                "device": self._device,
                "conf": self._conf,
                "iou": self._iou,
                "imgsz": self._imgsz,
                "half": self._half,
                "track": self._track,
                "tracker": self._tracker,
                "predict": self._predict,
                "predict_detail": self._predict_detail,
                "classes": list(self._class_ids) if self._class_ids else [],
                "error": self._error,
                "task": self._task,
            }
        with self._out_lock:
            stamps = list(self._stamps)
            base.update(
                {
                    "frames": self._processed,
                    "inferMs": round(self._infer_ms, 2),
                    "detections": self._detections[:50],
                    "counts": self._counts,
                }
            )
        if len(stamps) >= 2 and stamps[-1] > stamps[0]:
            base["fps"] = round((len(stamps) - 1) / (stamps[-1] - stamps[0]), 1)
        else:
            base["fps"] = 0.0
        with self._lock:
            post_op = self._post_op
            post_error = self._post_error
        with self._out_lock:
            base["post"] = {
                "enabled": bool(post_op),
                "op": post_op,
                "meta": self._post_meta,
                "procMs": round(self._post_proc_ms, 2),
                "error": post_error,
                "hasMask": self._task == "segment",
            }
        return base

    # ------------------------------------------------------------- 后处理
    def start_post(self, op: str, params: dict | None = None) -> dict:
        """在检测结果上启用后处理算子（需分割模型提供 mask）。"""
        with self._lock:
            if not self._running or self._model is None:
                raise RuntimeError("请先开启检测，再运行后处理")
            if self._task != "segment":
                raise RuntimeError("当前模型不是分割模型，无法进行 mask 后处理（请选择 yolo26n-seg.pt）")
            self._post_op = op
            self._post_params = dict(params or {})
            self._post_error = ""
        with self._out_lock:
            self._post_jpeg = None
            self._post_meta = {}
        return self.post_status()

    def stop_post(self) -> dict:
        with self._lock:
            self._post_op = ""
            self._post_params = {}
        with self._out_lock:
            self._post_jpeg = None
            self._post_meta = {}
        return self.post_status()

    def update_post(self, op: str | None = None, params: dict | None = None) -> dict:
        with self._lock:
            if op is not None:
                self._post_op = op
            if params is not None:
                self._post_params.update(params)
        return self.post_status()

    def post_status(self) -> dict:
        with self._lock:
            running = self._running
            op = self._post_op
            error = self._post_error
            task = self._task
        with self._out_lock:
            return {
                "enabled": running and bool(op),
                "op": op,
                "meta": self._post_meta,
                "procMs": round(self._post_proc_ms, 2),
                "error": error,
                "task": task,
                "hasMask": task == "segment",
            }

    # ------------------------------------------------------------- 追踪
    def set_track(self, track: bool, tracker: str | None = None) -> dict:
        """运行中切换追踪开关与 tracker，无需重启检测。"""
        with self._lock:
            if not self._running or self._model is None:
                raise RuntimeError("请先开启检测，再开启追踪")
            if tracker is not None:
                self._tracker = tracker
            self._track = bool(track)
        return self.status()

    def set_predict(self, predict: bool, detail: bool | None = None) -> dict:
        """运行中切换卡尔曼方向预测开关（可同时调整详细显示）。"""
        with self._lock:
            if not self._running or self._model is None:
                raise RuntimeError("请先开启检测，再开启方向预测")
            self._predict = bool(predict)
            if detail is not None:
                self._predict_detail = bool(detail)
        if not predict:
            with self._kf_lock:
                self._kf.clear()
        return self.status()

    def set_classes(self, class_ids: list[int] | None) -> dict:
        """运行中切换类别过滤（None = 不过滤）。"""
        with self._lock:
            if not self._running or self._model is None:
                raise RuntimeError("请先开启检测，再设置类别过滤")
            self._class_ids = list(class_ids) if class_ids else None
        return self.status()


def _apply_reid(result, names: dict[int, str], reid: ReIDMatcher) -> None:
    """在 plot 之前用重识别改写 result.boxes 的 track id，使丢失后重出现的目标复用旧 ID。

    直接修改 result.boxes.data 的 track_id 列（第 4 列，即 data[:, 4]），
    保证后续 result.plot() 画出的标签与检测结果的 trackId 一致。
    """
    boxes = result.boxes
    ids = boxes.id.cpu().numpy().astype(int)
    xyxy = boxes.xyxy.cpu().numpy()
    clss = boxes.cls.cpu().numpy().astype(int)

    reid_input = []
    for i in range(len(ids)):
        x1, y1, x2, y2 = xyxy[i]
        label = names.get(int(clss[i]), str(clss[i]))
        cx = (float(x1) + float(x2)) / 2.0
        cy = (float(y1) + float(y2)) / 2.0
        reid_input.append((int(ids[i]), label, cx, cy))

    id_map = reid.resolve(reid_input)
    if not id_map:
        return

    # 改写 data 的 track_id 列（第 4 列，索引 4）。
    # model.track() 返回的是 inference tensor，不能原地修改，需 clone 后整体替换。
    import torch
    new_data = boxes.data.clone()
    new_ids = [float(id_map.get(int(t), int(t))) for t in ids]
    id_tensor = torch.as_tensor(new_ids, dtype=new_data.dtype, device=new_data.device)
    new_data[:, 4] = id_tensor
    boxes.data = new_data


def _draw_motion_arrows(annotated: np.ndarray, motions: dict[int, dict], detail: bool = False) -> np.ndarray:
    """在标注图上为每个追踪目标绘制速度方向箭头。

    detail=False：简洁模式，只画一根黄色方向箭头。
    detail=True：详细模式，额外显示速度值、方向角、卡尔曼预测位置点与预测轨迹。
    """
    img = annotated
    for tid, m in motions.items():
        vx, vy = m["vx"], m["vy"]
        cx, cy = m["cx"], m["cy"]
        ex, ey = m.get("ex", cx), m.get("ey", cy)
        speed = m.get("speed", (vx * vx + vy * vy) ** 0.5)
        deg = m.get("deg", 0.0)
        if speed < 0.5:
            continue
        # 箭头长度随速度缩放（至少 20px，最多 60px）
        length = float(np.clip(speed, 20.0, 60.0))
        n = speed
        ax = cx + vx / n * length
        ay = cy + vy / n * length
        pt1 = (int(round(cx)), int(round(cy)))
        pt2 = (int(round(ax)), int(round(ay)))
        cv2.arrowedLine(img, pt1, pt2, (0, 255, 255), 2, cv2.LINE_AA, tipLength=0.3)

        if not detail:
            continue

        # 卡尔曼预测位置（观测中心 → 滤波后位置）
        pt_est = (int(round(ex)), int(round(ey)))
        cv2.circle(img, pt_est, 3, (0, 200, 255), -1, cv2.LINE_AA)
        cv2.line(img, pt1, pt_est, (0, 200, 255), 1, cv2.LINE_AA)

        # 预测轨迹：从当前箭头末端向外延展 3 个步长
        step_x, step_y = vx / n * 24.0, vy / n * 24.0
        px, py = cx, cy
        for _ in range(3):
            nx, ny = px + step_x, py + step_y
            cv2.circle(img, (int(round(nx)), int(round(ny))), 2, (0, 255, 255), -1, cv2.LINE_AA)
            px, py = nx, ny

        # 文字：速度 + 方向角
        txt = f"v={speed:.1f}px {deg:.0f}deg"
        (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
        tx = int(round(cx + 6))
        ty = int(round(cy - 8))
        cv2.rectangle(img, (tx - 2, ty - th - 3), (tx + tw + 2, ty + 2), (0, 0, 0), -1)
        cv2.putText(img, txt, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1, cv2.LINE_AA)
    return img


def _extract_masks(result, frame: np.ndarray) -> list[np.ndarray]:
    """从分割推理结果提取原图分辨率的 binary mask 列表。"""
    if getattr(result, "masks", None) is None:
        return []
    h, w = frame.shape[:2]
    masks: list[np.ndarray] = []
    # 优先用 xy 多边形（原图分辨率），比 masks.data 的推理分辨率更准确
    xy = getattr(result.masks, "xy", None)
    if xy is not None:
        for poly in xy:
            m = np.zeros((h, w), np.uint8)
            if poly is not None and len(poly) >= 3:
                cv2.fillPoly(m, [np.asarray(poly, dtype=np.int32)], 255)
            masks.append(m)
        return masks
    # 兜底：把 masks.data（推理分辨率）resize 回原图
    data = getattr(result.masks, "data", None)
    if data is not None:
        arr = data.cpu().numpy().astype(np.uint8)
        for i in range(arr.shape[0]):
            masks.append(cv2.resize(arr[i], (w, h), interpolation=cv2.INTER_NEAREST))
    return masks

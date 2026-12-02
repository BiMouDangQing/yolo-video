"""相机会话管理：设备枚举、连接、取流线程、图像广播。

全局只维护一路相机（工业相机通常单路调试），HTTP 层通过 CameraManager 访问；
取流线程拿到最新帧后放进 LatestFrame，MJPEG 与快照接口共享。
"""

from __future__ import annotations

import os
import threading
import time

import cv2
import numpy as np

from .base import BaseDriver, CameraError, DeviceInfo
from .detector import DetectionEngine, list_models, runtime_info, load_class_names, import_model
from .mock_driver import MockDriver

SIM_PREFIX = "sim:"

# 取流过程中不可写的属性：图像格式与 ROI 需要先停流
STREAM_LOCKED_PARAMS = frozenset(
    {"PixelFormat", "Width", "Height", "OffsetX", "OffsetY"}
)

# 录像输出固定帧率：不追相机帧率，按固定节拍写帧（快则跳帧、慢则补帧），
# 保证视频时长严格等于真实时间，相机帧率波动也不会快进/缩水。
RECORD_OUT_FPS = 25.0


class LatestFrame:
    """只保留最新一帧的线程安全容器。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._jpeg: bytes | None = None
        self._bgr = None
        self._seq = 0

    def publish(self, bgr) -> None:
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        if not ok:
            return
        with self._cond:
            self._jpeg = buf.tobytes()
            self._bgr = bgr
            self._seq += 1
            self._cond.notify_all()

    def snapshot_bgr(self):
        with self._cond:
            return None if self._bgr is None else self._bgr.copy()

    def wait_jpeg(self, last_seq: int, timeout: float = 2.0):
        with self._cond:
            if self._seq == last_seq:
                self._cond.wait(timeout)
            return self._seq, self._jpeg


class CameraManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._driver: BaseDriver | None = None
        self._devices: list[DeviceInfo] = []
        self._source = "auto"
        self._frame = LatestFrame()
        self._thread: threading.Thread | None = None
        self._running = threading.Event()
        self._last_error = ""
        self._stream_auto = True
        self._detect = DetectionEngine()
        self._roi: dict | None = None
        self._capture_dir_override = ""
        self._auto_capture = threading.Event()
        self._auto_capture_thread: threading.Thread | None = None
        self._auto_capture_interval_ms = 1000
        self._auto_capture_prefix = "shot"
        self._capture_seq = 0
        self._auto_capture_last = ""
        self._record = threading.Event()
        self._record_writer = None
        self._record_temp_path = ""
        self._record_segment_start = 0.0
        self._record_dir = ""
        self._record_segment_minutes = 1
        self._record_segments = 0
        self._record_current = ""
        self._record_error = ""
        self._record_size: tuple[int, int] | None = None
        self._record_fps = RECORD_OUT_FPS
        self._record_next_ts = 0.0
        self._record_last_frame = None

    # --------------------------------------------------------------- 设备
    def list_devices(self, refresh: bool = True) -> dict:
        if not refresh and self._devices:
            return self._payload()
        devices: list[DeviceInfo] = []
        sdk_error = ""
        try:
            from .huaray import enumerate_devices

            devices = enumerate_devices()
        except Exception as exc:  # noqa: BLE001 - SDK 缺失时降级到模拟相机
            sdk_error = str(exc).splitlines()[0]

        # 无真机时提供模拟相机，保证界面可用
        devices.append(
            DeviceInfo(
                index=0,
                key=f"{SIM_PREFIX}0",
                name="模拟相机 SIM-0001",
                model="SIM-1280x720",
                serial="SIM0001",
                vendor="Camera Console",
                ip="-",
                interface="SIM",
                backend="mock",
            )
        )
        with self._lock:
            self._devices = devices
        payload = self._payload()
        payload["sdkError"] = sdk_error
        return payload

    def _payload(self) -> dict:
        return {
            "devices": [d.to_dict() for d in self._devices],
            "connected": self._driver is not None,
            "connectedKey": self._driver.device.key if self._driver else None,
        }

    # --------------------------------------------------------------- 连接
    def connect(self, key: str) -> dict:
        self.disconnect()
        if not self._devices:
            self.list_devices(refresh=True)
        device = next((d for d in self._devices if d.key == key), None)
        if device is None:
            raise CameraError(f"未找到设备：{key}")

        if device.backend == "mock":
            driver: BaseDriver = MockDriver(device)
        else:
            from .huaray import HuarayDriver

            driver = HuarayDriver(device)

        try:
            driver.open()
        except Exception:
            try:
                driver.close()
            except Exception:  # noqa: BLE001 - 关闭失败不应掩盖原始错误
                pass
            raise

        with self._lock:
            self._driver = driver
            self._last_error = ""
            self._start_stream_locked()
        params = driver.read_all()
        self._roi = self._roi_from_params(params)
        return {"device": driver.describe(), "params": params}

    def disconnect(self) -> None:
        self._detect.stop()
        self.auto_capture_stop()
        self.record_stop()
        with self._lock:
            self._stop_stream_locked()
            driver = self._driver
            self._driver = None
        if driver is not None:
            try:
                driver.close()
            except Exception as exc:  # noqa: BLE001
                self._last_error = str(exc)
        self._roi = None
        self._capture_dir_override = ""
        self._capture_seq = 0
        self._auto_capture_last = ""
        self._record_dir = ""
        self._record_segments = 0
        self._record_current = ""
        self._record_error = ""

    @property
    def driver(self) -> BaseDriver:
        if self._driver is None:
            raise CameraError("相机未连接，请先连接设备")
        return self._driver

    def status(self) -> dict:
        driver = self._driver
        if driver is None:
            return {"connected": False, "streaming": False}
        try:
            info = driver.describe()
        except Exception:  # noqa: BLE001
            info = driver.device.to_dict()
        return {
            "connected": True,
            "streaming": self._running.is_set(),
            "device": info,
            "stats": driver.stream_stats(),
            "detect": self._detect.status(),
            "lastError": self._last_error,
        }

    # --------------------------------------------------------------- 参数
    def read_params(self) -> list[dict]:
        return self.driver.read_all()

    def write_param(self, key: str, value) -> dict:
        with self._lock:
            # 像素格式与 ROI 在取流中不可写（相机返回 IMV_INVALID_ACCESS），
            # 需要先停流、写入成功后再恢复取流
            need_pause = key in STREAM_LOCKED_PARAMS and self._running.is_set()
            if need_pause:
                self._stop_stream_locked()
            try:
                self.driver.write_param(key, value)
            finally:
                if need_pause and self._driver is not None and self._driver.opened:
                    self._start_stream_locked()
            # 单个参数变化会级联影响其它参数（如 ROI 限制 Offset），整体回读
            params = self.driver.read_all()
            if key in STREAM_LOCKED_PARAMS:
                self._roi = self._roi_from_params(params)
            return {"params": params}

    def execute_command(self, key: str) -> None:
        with self._lock:
            self.driver.execute_command(key)

    # --------------------------------------------------------------- ROI
    def _roi_from_params(self, params: list[dict]) -> dict | None:
        by_key = {p["key"]: p for p in params}
        w = by_key.get("Width")
        h = by_key.get("Height")
        if not w or not h:
            return None
        try:
            width = int(w.get("value") or 0)
            height = int(h.get("value") or 0)
            ox = int((by_key.get("OffsetX") or {}).get("value") or 0)
            oy = int((by_key.get("OffsetY") or {}).get("value") or 0)
        except (TypeError, ValueError):
            return None
        if width <= 0 or height <= 0:
            return None
        return {"x": ox, "y": oy, "width": width, "height": height}

    def _sensor_size(self) -> tuple[int, int]:
        """读传感器全幅。

        Width.max / Height.max 会随 OffsetX / OffsetY 变化（Width.max = 全幅 - OffsetX），
        必须先归零 offset 再读，得到的才是真实传感器全幅。
        """
        params = {p["key"]: p for p in self.driver.read_all()}
        wmax = int(params["Width"]["max"])
        hmax = int(params["Height"]["max"])
        winc = int(params["Width"]["inc"] or 1)
        hinc = int(params["Height"]["inc"] or 1)
        # 用「当前 max + 当前 offset」推算全幅，兼容 offset 非零的会话
        ox = int(params["OffsetX"]["value"] or 0)
        oy = int(params["OffsetY"]["value"] or 0)
        return wmax + ox, hmax + oy, winc, hinc

    def set_roi(self, x: int, y: int, width: int, height: int) -> dict:
        """设置 ROI（全幅传感器坐标系）。

        相机属性是四个独立 feature（Width/Height/OffsetX/OffsetY），
        取流中均不可写，需一次性停流后按「offset 归零 → 尺寸 → offset」
        的顺序写入（offset 上限依赖尺寸，先归零避免中间态越界）。
        """
        with self._lock:
            driver = self.driver
            full_w, full_h, winc, hinc = self._sensor_size()
            xinc = int(self.driver.read_param("OffsetX").get("inc") or 1)
            yinc = int(self.driver.read_param("OffsetY").get("inc") or 1)

            width = max(winc, min(full_w, int(round(width))))
            height = max(hinc, min(full_h, int(round(height))))
            width = width // winc * winc
            height = height // hinc * hinc
            x = max(0, min(full_w - width, int(round(x))))
            y = max(0, min(full_h - height, int(round(y))))
            x = x // xinc * xinc
            y = y // yinc * yinc

            need_pause = self._running.is_set()
            if need_pause:
                self._stop_stream_locked()
            try:
                driver.write_param("OffsetX", 0)
                driver.write_param("OffsetY", 0)
                driver.write_param("Width", width)
                driver.write_param("Height", height)
                driver.write_param("OffsetX", x)
                driver.write_param("OffsetY", y)
            finally:
                if need_pause and driver.opened:
                    self._start_stream_locked()
            roi = {"x": x, "y": y, "width": width, "height": height}
            self._roi = roi
            return {"roi": roi, "params": driver.read_all()}

    def reset_roi(self) -> dict:
        """重置 ROI 为传感器全幅。"""
        with self._lock:
            driver = self.driver
            full_w, full_h, winc, hinc = self._sensor_size()
            full_w = full_w // winc * winc
            full_h = full_h // hinc * hinc

            need_pause = self._running.is_set()
            if need_pause:
                self._stop_stream_locked()
            try:
                driver.write_param("OffsetX", 0)
                driver.write_param("OffsetY", 0)
                driver.write_param("Width", full_w)
                driver.write_param("Height", full_h)
            finally:
                if need_pause and driver.opened:
                    self._start_stream_locked()
            roi = {"x": 0, "y": 0, "width": full_w, "height": full_h}
            self._roi = roi
            return {"roi": roi, "params": driver.read_all()}

    # --------------------------------------------------------------- 取流
    def _start_stream_locked(self) -> None:
        self._running.set()
        self._thread = threading.Thread(target=self._grab_loop, name="grab-loop", daemon=True)
        self._thread.start()

    def _stop_stream_locked(self) -> None:
        self._running.clear()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            # grab 线程的 IMV_GetFrame 最多阻塞 1s，等待其退出后再关闭句柄
            thread.join(timeout=2.5)
        # 取流线程退出后相机仍处于 grabbing 状态，必须显式停流，
        # 否则 PixelFormat / ROI 这类属性会写入失败（IMV_INVALID_ACCESS）
        driver = self._driver
        if driver is not None and driver.opened:
            try:
                driver.stop_stream()
            except Exception as exc:  # noqa: BLE001 - 停流失败不掩盖上层操作
                self._last_error = str(exc)

    def _grab_loop(self) -> None:
        previous = 0.0
        while self._running.is_set():
            driver = self._driver
            if driver is None or not driver.opened:
                break
            try:
                frame = driver.grab_frame(timeout_ms=800)
            except Exception as exc:  # noqa: BLE001 - 相机掉线：记录并停止
                self._last_error = str(exc)
                break
            if frame is None:
                time.sleep(max(0.0, 0.02 - (time.time() - previous)))
                continue
            previous = time.time()
            self._frame.publish(frame)
            self._detect.submit(frame)
            self._record_frame(frame)
        self._running.clear()

    def mjpeg_stream(self, annotated: bool = False, postprocess: bool = False):
        """生成 multipart/x-mixed-replace 帧流。

        annotated=True 时输出带检测框的画面；postprocess=True 时输出检测结果后处理画面；
        两者取其一（后处理优先）。对应引擎未出结果前退回原始帧，避免开流瞬间画面卡住。
        """
        seq = 0
        boundary = b"--frame\r\n"
        while True:
            seq, jpeg = self._frame.wait_jpeg(seq, timeout=2.0)
            if postprocess:
                pp = self._detect.latest_post_jpeg()
                if pp is not None:
                    jpeg = pp
            elif annotated:
                det = self._detect.latest_jpeg()
                if det is not None:
                    jpeg = det
            if jpeg is None:
                time.sleep(0.05)
                continue
            yield boundary + b"Content-Type: image/jpeg\r\nContent-Length: " + str(
                len(jpeg)
            ).encode() + b"\r\n\r\n" + jpeg + b"\r\n"

    def postprocess(self, op: str, params: dict | None = None) -> dict:
        """取当前检测结果运行后处理算子，返回 base64 结果图与元数据。"""
        from . import postprocess as pp
        from .detector import _extract_masks

        # 检测引擎需要已在运行，且为分割模型
        det_status = self._detect.status()
        if not det_status.get("enabled"):
            raise CameraError("请先开启检测（需分割模型），再运行后处理")
        if det_status.get("task") != "segment":
            raise CameraError("当前模型不是分割模型，请选择 yolo26n-seg.pt")

        frame = self._frame.snapshot_bgr()
        if frame is None:
            raise CameraError("暂无图像帧")
        # 单帧模式下无法拿到同一帧的 mask，需要重新推理一次
        model = self._detect._model
        if model is None:
            raise CameraError("检测模型未就绪")
        result = model.predict(frame, verbose=False)[0]
        masks = _extract_masks(result, frame)

        result_img, meta = pp.run(op, frame, masks, params or {})
        ok, buf = cv2.imencode(".jpg", result_img, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if not ok:
            raise CameraError("结果图编码失败")
        import base64

        return {"image": base64.b64encode(buf.tobytes()).decode("ascii"), "meta": meta}

    def snapshot_jpeg(self) -> bytes | None:
        seq, jpeg = self._frame.wait_jpeg(-1, timeout=0.0)
        if jpeg is not None:
            return jpeg
        driver = self._driver
        if driver is None:
            return None
        frame = driver.grab_frame(timeout_ms=1200) if driver.opened else None
        if frame is None:
            return None
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        return buf.tobytes() if ok else None

    # ------------------------------------------------------------ 文件操作
    def capture_dir(self) -> str:
        if self._capture_dir_override:
            path = self._capture_dir_override
        else:
            path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "captures")
        os.makedirs(path, exist_ok=True)
        return path

    def set_capture_dir(self, path: str) -> str:
        path = (path or "").strip()
        if not path:
            self._capture_dir_override = ""
            return self.capture_dir()
        os.makedirs(path, exist_ok=True)
        self._capture_dir_override = path
        return path

    def capture(self, prefix: str = "shot") -> dict:
        driver = self.driver
        self._capture_seq += 1
        name = time.strftime(f"{prefix}_%Y%m%d_%H%M%S")
        suffix = f"_{self._capture_seq:04d}" if self._capture_seq > 1 else ""
        path = os.path.join(self.capture_dir(), f"{name}{suffix}.jpg")
        driver.save_image(path)
        self._auto_capture_last = path
        return {"path": path, "name": os.path.basename(path), "roi": self._roi}

    # ------------------------------------------------------------ 定时拍照
    def auto_capture_status(self) -> dict:
        return {
            "running": self._auto_capture.is_set(),
            "intervalMs": self._auto_capture_interval_ms,
            "dir": self.capture_dir(),
            "count": self._capture_seq,
            "last": self._auto_capture_last,
            "roi": self._roi,
        }

    def auto_capture_start(self, interval_ms: int) -> dict:
        interval_ms = int(interval_ms)
        if interval_ms < 50:
            raise CameraError("拍照间隔不能小于 50 ms")
        self._auto_capture_interval_ms = interval_ms
        if self._auto_capture.is_set():
            return self.auto_capture_status()
        self._auto_capture.set()
        self._auto_capture_thread = threading.Thread(
            target=self._auto_capture_loop, name="auto-capture", daemon=True
        )
        self._auto_capture_thread.start()
        return self.auto_capture_status()

    def auto_capture_stop(self) -> dict:
        self._auto_capture.clear()
        thread = self._auto_capture_thread
        self._auto_capture_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.5)
        return self.auto_capture_status()

    def _auto_capture_loop(self) -> None:
        next_deadline = time.monotonic()
        while self._auto_capture.is_set():
            now = time.monotonic()
            if now >= next_deadline:
                try:
                    self.capture(self._auto_capture_prefix)
                except Exception as exc:  # noqa: BLE001 - 单次失败不中断定时拍照
                    self._last_error = str(exc)
                next_deadline += self._auto_capture_interval_ms / 1000.0
                # 落后过多（保存耗时超周期）时跳帧对齐，避免死循环追拍
                if next_deadline < now:
                    next_deadline = now + self._auto_capture_interval_ms / 1000.0
            else:
                # 分片睡眠，能及时响应停止
                self._auto_capture.wait(min(next_deadline - now, 0.05))

    # ------------------------------------------------------------ 录像
    def _record_dir_path(self) -> str:
        if self._record_dir:
            path = self._record_dir
        else:
            path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "records")
        os.makedirs(path, exist_ok=True)
        return path

    def set_record_dir(self, path: str) -> str:
        path = (path or "").strip()
        if not path:
            self._record_dir = ""
            return self._record_dir_path()
        os.makedirs(path, exist_ok=True)
        self._record_dir = path
        return path

    @staticmethod
    def _stamp(dt: float) -> str:
        return time.strftime("%Y%m%d_%H%M%S", time.localtime(dt))

    def record_status(self) -> dict:
        return {
            "recording": self._record.is_set(),
            "segmentMinutes": self._record_segment_minutes,
            "dir": self._record_dir_path(),
            "segments": self._record_segments,
            "current": self._record_current,
            "fps": round(self._record_fps, 2),
            "error": self._record_error,
            "roi": self._roi,
        }

    def record_start(self, segment_minutes: int) -> dict:
        segment_minutes = float(segment_minutes)
        if segment_minutes <= 0:
            raise CameraError("录像分段时长必须大于 0 分钟")
        if self._driver is None:
            raise CameraError("请先连接相机，再开始录像")
        self._record_segment_minutes = segment_minutes
        if self._record.is_set():
            return self.record_status()
        self._record_error = ""
        self._record_segments = 0
        self._record_size = None
        self._record_segment_start = time.time()
        # 时间戳驱动：从录像起点按固定节拍写帧，不依赖相机帧率
        self._record_next_ts = self._record_segment_start
        self._record_last_frame = None
        self._record.set()
        return self.record_status()

    def record_stop(self) -> dict:
        self._record.clear()
        self._close_record_segment()
        return self.record_status()

    def _record_frame(self, frame) -> None:
        """时间戳驱动的录像写帧。

        每次拿到相机新帧，就推进到「当前时间之前所有应写的节拍」，缺的节拍
        重复上一帧补齐（相机慢时），多的新帧只在到达节拍时才写（相机快时自然跳帧）。
        这样写入帧数 = 经过时间 × RECORD_OUT_FPS，视频时长严格等于真实时间。
        """
        if not self._record.is_set():
            return
        try:
            if self._record_writer is None:
                self._open_record_segment(self._record_segment_start, frame.shape[1], frame.shape[0])
            writer = self._record_writer
            if writer is None:
                return
            self._record_last_frame = frame
            interval = 1.0 / RECORD_OUT_FPS
            # 把「当前帧到达时刻」之前欠下的节拍全部补写
            now = time.time()
            while self._record_next_ts <= now + 1e-6:
                # 分段到点则收尾当前段、下一拍自动开新段
                if self._record_next_ts - self._record_segment_start >= self._record_segment_minutes * 60.0:
                    self._close_record_segment()
                    self._open_record_segment(self._record_next_ts, frame.shape[1], frame.shape[0])
                    writer = self._record_writer
                    if writer is None:
                        return
                writer.write(self._record_last_frame)
                self._record_next_ts += interval
        except Exception as exc:  # noqa: BLE001 - 录像单帧失败只记录，不中断取流
            self._record_error = str(exc)
            self._close_record_segment()

    def _open_record_segment(self, start: float, width: int, height: int) -> None:
        if self._record_writer is not None:
            return
        self._record_segment_start = start
        start_stamp = self._stamp(start)
        # 写入阶段用 .mp4 扩展名（OpenCV 依扩展名选后端，.tmp 会被当成图片序列），
        # 收尾后再改名补上结束时间。
        path = os.path.join(self._record_dir_path(), f"{start_stamp}_recording.mp4")
        self._record_temp_path = path
        self._record_segments += 1
        self._record_current = path
        self._record_size = (width, height)
        self._record_fps = RECORD_OUT_FPS
        try:
            self._record_writer = cv2.VideoWriter(
                path,
                cv2.VideoWriter_fourcc(*"mp4v"),
                RECORD_OUT_FPS,
                (width, height),
            )
        except Exception as exc:  # noqa: BLE001
            self._record_error = str(exc)
            self._record_writer = None
            self._record_current = ""

    def _close_record_segment(self) -> None:
        writer = self._record_writer
        self._record_writer = None
        if writer is not None:
            try:
                writer.release()
            except Exception as exc:  # noqa: BLE001
                self._record_error = str(exc)
        temp = self._record_temp_path
        self._record_temp_path = ""
        if not temp or not os.path.isfile(temp):
            self._record_current = ""
            return
        # 起止日期命名：start_yyyyMMdd_HHMMSS - end_yyyyMMdd_HHMMSS.mp4
        end = time.time()
        final = os.path.join(
            os.path.dirname(temp),
            f"{self._stamp(self._record_segment_start)}-{self._stamp(end)}.mp4",
        )
        try:
            os.replace(temp, final)
        except OSError:
            final = temp
        self._record_current = final

    def save_config(self, name: str = "camera") -> str:
        safe = "".join(ch for ch in name if ch.isalnum() or ch in "-_") or "camera"
        path = os.path.join(self.capture_dir(), time.strftime(f"{safe}_%Y%m%d_%H%M%S.mvcfg"))
        self.driver.save_config(path)
        return path

    def load_config(self, path: str) -> list[dict]:
        with self._lock:
            self.driver.load_config(path)
            return self.driver.read_all()

    def force_ip(self, ip: str, mask: str | None, gateway: str | None) -> None:
        self.driver.force_ip(ip, mask, gateway)

    # --------------------------------------------------------------- 检测
    def detect_info(self) -> dict:
        info = runtime_info()
        info["status"] = self._detect.status()
        return info

    def detect_start(self, **kwargs) -> dict:
        if self._driver is None:
            raise CameraError("请先连接相机，再开启检测")
        return self._detect.start(**kwargs)

    def detect_stop(self) -> dict:
        self._detect.stop()
        return self._detect.status()

    def detect_status(self) -> dict:
        return self._detect.status()

    def detect_track(self, track: bool, tracker: str | None = None) -> dict:
        if self._driver is None:
            raise CameraError("请先连接相机，再开启追踪")
        try:
            return self._detect.set_track(track, tracker)
        except RuntimeError as exc:
            raise CameraError(str(exc)) from exc

    def detect_predict(self, predict: bool, detail: bool | None = None) -> dict:
        if self._driver is None:
            raise CameraError("请先连接相机，再开启方向预测")
        try:
            return self._detect.set_predict(predict, detail)
        except RuntimeError as exc:
            raise CameraError(str(exc)) from exc

    def detect_classes(self, class_ids: list[int] | None) -> dict:
        if self._driver is None:
            raise CameraError("请先连接相机，再设置类别过滤")
        try:
            return self._detect.set_classes(class_ids)
        except RuntimeError as exc:
            raise CameraError(str(exc)) from exc

    def class_names(self, model_path: str | None) -> dict[int, str]:
        return load_class_names(model_path)

    def import_model(self, filename: str, data: bytes) -> dict:
        return import_model(filename, data)

    # --------------------------------------------------------------- 后处理
    def postprocess_start(self, op: str, params: dict | None = None) -> dict:
        if self._driver is None:
            raise CameraError("请先连接相机，再运行后处理")
        try:
            return self._detect.start_post(op, params)
        except RuntimeError as exc:
            raise CameraError(str(exc)) from exc

    def postprocess_stop(self) -> dict:
        return self._detect.stop_post()

    def postprocess_update(self, op: str | None = None, params: dict | None = None) -> dict:
        return self._detect.update_post(op, params)

    def postprocess_status(self) -> dict:
        return self._detect.post_status()


manager = CameraManager()

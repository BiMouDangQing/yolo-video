"""YOLO26 实时检测演示。

从相机（或模拟源）取流 → YOLO26 推理 → 标注框叠加 → 按 q 退出。
这个脚本用于验证环境，也用作后续接入 Web 服务的最小参考实现。

用法：
    python demo_detect.py                     # 自动选源与设备
    python demo_detect.py --source 0          # 摄像头 / 视频文件 / 图片目录
    python demo_detect.py --device cuda:1 --half
    python demo_detect.py --model models/yolo26s.pt --imgsz 960
    python demo_detect.py --record out.mp4    # 同时录制标注后的视频

无图形界面（如远程/服务器）时用 --headless，只打印统计，不弹窗。
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np

MODELS_DIR = Path(__file__).resolve().parent / "models"
DEFAULT_MODEL = MODELS_DIR / "yolo26n.pt"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"


def resolve_source(source: str):
    """把 --source 解析成 cv2.VideoCapture 可用的值。"""
    if source.isdigit():
        return int(source)
    return source


def open_capture(source: str):
    cap = cv2.VideoCapture(resolve_source(source))
    if not cap.isOpened():
        return None
    return cap


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="YOLO26 实时检测演示")
    p.add_argument("--model", default=str(DEFAULT_MODEL))
    p.add_argument("--source", default="0", help="摄像头序号、视频路径或图片目录；0 为默认摄像头")
    p.add_argument("--device", default="auto", help="auto / cuda:0 / cuda:1 / cpu")
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--conf", type=float, default=0.25)
    p.add_argument("--iou", type=float, default=0.45)
    p.add_argument("--half", action="store_true", help="GPU 上用 FP16 推理（更快）")
    p.add_argument("--classes", default="", help="只保留这些类别 id，逗号分隔，如 0,2")
    p.add_argument("--record", default="", help="把标注结果录成 mp4")
    p.add_argument("--headless", action="store_true", help="不弹窗，只打印统计")
    p.add_argument("--save-frame", default="", help="把第一帧检测结果存成图片后退出")
    return p


def main() -> int:
    args = build_parser().parse_args()

    model_path = Path(args.model)
    if not model_path.is_file():
        print(f"[错误] 模型文件不存在：{model_path}")
        return 1

    try:
        import torch
        from ultralytics import YOLO
    except ImportError as exc:  # noqa: BLE001
        print(f"[错误] 缺少依赖 {exc.name}。请用本项目自己的环境运行：")
        print(f'    "{VENV_PYTHON}" demo_detect.py')
        return 1

    if args.device == "auto":
        device = "cuda:0" if torch.cuda.is_available() else "cpu"
    else:
        device = args.device
    half = args.half and device.startswith("cuda")

    print(f"模型 {model_path.name} · 设备 {device} · imgsz {args.imgsz} · FP16 {'开' if half else '关'}")

    model = YOLO(str(model_path))
    class_ids = [int(c) for c in args.classes.split(",") if c.strip().isdigit()] or None

    def infer(frame: np.ndarray):
        kwargs = {
            "device": device,
            "imgsz": args.imgsz,
            "conf": args.conf,
            "iou": args.iou,
            "verbose": False,
        }
        if half:
            # ultralytics 8.4 起 half=True 已弃用，改用 quantize=16
            kwargs["quantize"] = 16
        if class_ids:
            kwargs["classes"] = class_ids
        return model.predict(frame, **kwargs)[0]

    # 预热：首帧包含 CUDA kernel 编译与显存分配
    infer(np.zeros((args.imgsz, args.imgsz, 3), dtype=np.uint8))

    cap = open_capture(args.source)
    if cap is None:
        print(f"[错误] 无法打开视频源：{args.source}")
        print("       若没有摄像头，可用 --source <视频文件路径> 或 --save-frame 走单帧测试。")
        return 1

    writer = None
    times: deque[float] = deque(maxlen=30)
    frames = 0
    started = time.time()

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break

            t0 = time.perf_counter()
            result = infer(frame)
            times.append(time.perf_counter() - t0)
            frames += 1

            annotated = result.plot()
            instant_fps = 1.0 / (sum(times) / len(times)) if times else 0.0
            label = f"{instant_fps:5.1f} FPS  {len(result.boxes)} obj  {device}"
            cv2.putText(annotated, label, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 240, 160), 2)

            if args.record:
                if writer is None:
                    h, w = annotated.shape[:2]
                    writer = cv2.VideoWriter(
                        args.record, cv2.VideoWriter_fourcc(*"mp4v"), 25.0, (w, h)
                    )
                writer.write(annotated)

            if args.save_frame:
                cv2.imwrite(args.save_frame, annotated)
                print(f"已保存 {args.save_frame}，检出 {len(result.boxes)} 个目标")
                return 0

            if args.headless:
                if frames % 30 == 0:
                    print(f"帧 {frames}  {instant_fps:5.1f} FPS  {len(result.boxes)} obj")
                continue

            cv2.imshow("YOLO26 detect - press q to quit", annotated)
            if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                break
    except KeyboardInterrupt:
        print("\n已中断。")
    finally:
        cap.release()
        if writer is not None:
            writer.release()
        cv2.destroyAllWindows()

    elapsed = time.time() - started
    avg = frames / elapsed if elapsed > 0 else 0.0
    print(f"共 {frames} 帧，平均 {avg:.1f} FPS，耗时 {elapsed:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())

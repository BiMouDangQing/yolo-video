"""YOLO26 实时检测环境自检。

逐项确认：torch / CUDA / GPU / ultralytics / yolo26 支持 / 模型文件 / 真实推理，
最后跑一段持续推理给出 FPS。每项失败都会明确指出缺什么、怎么补。

用法：
    python check_env.py                 # 完整自检（含 GPU 实测）
    python check_env.py --cpu-only      # 只测 CPU
    python check_env.py --model D:\\path\\yolo26s.pt
    python check_env.py --quick         # 跳过持续 FPS 测量

退出码 0 表示环境可用，1 表示存在阻塞问题。
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
DEFAULT_MODEL = MODELS_DIR / "yolo26n.pt"
PROJECT_ROOT = BASE_DIR.parent
VENV_DIR = PROJECT_ROOT / ".venv"

# 以脚本方式运行时，确保能 import 同目录下的 camera 包
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

OK = "[ OK ]"
WARN = "[WARN]"
FAIL = "[FAIL]"


class Report:
    def __init__(self) -> None:
        self.failed = 0
        self.warned = 0

    def ok(self, msg: str) -> None:
        print(f"{OK} {msg}")

    def warn(self, msg: str) -> None:
        self.warned += 1
        print(f"{WARN} {msg}")

    def fail(self, msg: str) -> None:
        self.failed += 1
        print(f"{FAIL} {msg}")


def check_python(rep: Report) -> None:
    v = sys.version_info
    print(f"Python {sys.version.split()[0]}  ({sys.executable})")
    if v < (3, 9):
        rep.fail("ultralytics 需要 Python 3.9 或更高版本")
    elif sys.maxsize <= 2**32:
        rep.fail("当前是 32 位解释器，torch / 工业相机 SDK 都需要 64 位")
    else:
        rep.ok(f"Python {v.major}.{v.minor} 64-bit")


def check_isolation(rep: Report) -> None:
    """确认依赖装在项目自己的 .venv 里，而不是借用别的项目 / 全局环境。"""
    exe = Path(sys.executable).resolve()
    in_venv = sys.prefix != sys.base_prefix
    try:
        under_project = exe.is_relative_to(VENV_DIR)
    except AttributeError:  # Python < 3.9
        under_project = str(exe).lower().startswith(str(VENV_DIR).lower())

    print(f"       环境位置 {sys.prefix}")
    if not in_venv:
        rep.fail(
            "当前是全局 / 基础解释器，会污染系统环境。请改用项目环境："
            f"\n              {VENV_DIR}\\Scripts\\python.exe check_env.py"
        )
        return
    if not under_project:
        rep.fail(
            f"当前虚拟环境不在项目内（{sys.prefix}），会与其它项目互相影响。"
            f"\n              本项目环境应为：{VENV_DIR}"
        )
        return
    rep.ok(f"已隔离在项目环境 {VENV_DIR.name}")

    import sysconfig

    purelib = Path(sysconfig.get_paths()["purelib"]).resolve()
    if purelib.is_relative_to(VENV_DIR):
        rep.ok(f"第三方包只从项目内加载（{purelib.parent.parent.name}）")
    else:
        rep.warn(f"包目录不在项目内：{purelib}")


def check_torch(rep: Report, require_gpu: bool) -> tuple[object, bool]:
    try:
        import torch
    except ImportError as exc:
        rep.fail(f"缺少 torch（{exc.name}）。安装：pip install torch torchvision --index-url https://download.pytorch.org/whl/cu124")
        return None, False

    rep.ok(f"torch {torch.__version__}")

    cuda_build = torch.version.cuda
    if cuda_build is None:
        msg = "当前 torch 是 CPU 版本（+cpu），无法用 GPU 推理"
        rep.fail(msg) if require_gpu else rep.warn(msg + "，将退回 CPU")
        return torch, False

    rep.ok(f"torch 编译时 CUDA 版本 {cuda_build}")

    if not torch.cuda.is_available():
        msg = "torch 带 CUDA 但检测不到可用 GPU（驱动不匹配或没有 NVIDIA 显卡）"
        rep.fail(msg) if require_gpu else rep.warn(msg)
        return torch, False

    count = torch.cuda.device_count()
    rep.ok(f"检测到 {count} 块 GPU")
    for i in range(count):
        props = torch.cuda.get_device_properties(i)
        print(f"       [{i}] {props.name}  {props.total_memory / 1024**3:.1f} GB  sm_{props.major}{props.minor}")

    try:
        x = torch.randn(256, 256, device="cuda:0")
        y = (x @ x.T).sum().item()
        torch.cuda.synchronize()
        rep.ok(f"CUDA 计算验证通过（结果 {y:.3f}）")
    except Exception as exc:  # noqa: BLE001
        rep.fail(f"CUDA 计算失败：{exc}")
        return torch, False

    return torch, True


def check_ultralytics(rep: Report) -> object | None:
    try:
        import ultralytics
    except ImportError as exc:
        rep.fail(f"缺少 ultralytics（{exc.name}）。安装：pip install ultralytics")
        return None

    rep.ok(f"ultralytics {ultralytics.__version__}")

    cfg = Path(ultralytics.__file__).parent / "cfg" / "models" / "26"
    if cfg.is_dir() and any(cfg.glob("yolo26*.yaml")):
        rep.ok(f"内置 YOLO26 模型配置（{len(list(cfg.glob('yolo26*.yaml')))} 个）")
    else:
        rep.fail(f"当前 ultralytics 不含 YOLO26 配置（{cfg} 不存在），需要 8.4 及以上版本")

    missing = []
    for mod in ("tqdm", "seaborn", "cpuinfo", "yaml", "requests", "PIL", "scipy", "torchvision"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        rep.warn("缺少可选依赖：" + ", ".join(missing) + "（训练/绘图可能受影响）")
    else:
        rep.ok("ultralytics 运行依赖完整")

    return ultralytics


def check_model(rep: Report, path: Path) -> bool:
    if path.is_file():
        size_mb = path.stat().st_size / 1024**2
        rep.ok(f"模型文件 {path.name}（{size_mb:.1f} MB）")
        return True
    rep.warn(f"模型文件不存在：{path}（首次推理会自动下载，或先用 --model 指定路径）")
    return False


def run_inference(rep: Report, model_path: Path, device: str, quick: bool) -> bool:
    import numpy as np
    from ultralytics import YOLO

    t0 = time.perf_counter()
    model = YOLO(str(model_path))
    print(f"       加载模型 {model_path.name} 耗时 {(time.perf_counter() - t0) * 1000:.0f} ms")
    rep.ok(f"模型加载成功，{len(model.names)} 个类别")

    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[200:520, 300:900] = (40, 120, 200)

    kwargs = {"device": device, "verbose": False, "imgsz": 640}
    if device.startswith("cuda"):
        # ultralytics 8.4 起 half=True 已弃用，改用 quantize=16（FP16）
        kwargs["quantize"] = 16

    t0 = time.perf_counter()
    model.predict(frame, **kwargs)
    rep.ok(f"首帧推理（含预热）{(time.perf_counter() - t0) * 1000:.0f} ms")

    if quick:
        return True

    n = 30
    t0 = time.perf_counter()
    for _ in range(n):
        model.predict(frame, **kwargs)
    per = (time.perf_counter() - t0) / n * 1000
    print(f"       持续推理 {n} 帧：{per:.1f} ms/帧  ≈ {1000 / per:.1f} FPS @1280x720 imgsz=640")

    if per > 500:
        rep.warn("单帧超过 500 ms，实时检测会明显掉帧；建议缩小 imgsz 或改用 GPU")
    else:
        rep.ok(f"{device} 推理吞吐可用")
    return True


def check_camera_sdk(rep: Report) -> None:
    """探测华睿 IMV SDK 与在线相机（不连接，只枚举）。"""
    try:
        from camera.huaray import enumerate_devices, sdk_status
    except Exception as exc:  # noqa: BLE001
        rep.fail(f"无法导入相机驱动模块：{exc}")
        return

    status = sdk_status()
    if not status["found"]:
        rep.warn(
            "未找到华睿 IMV Python SDK（IMVApi.py），只能使用模拟相机。\n"
            "       期望位置：<MV Viewer>/Development/Samples/Python/IMV/MVSDK\n"
            "       或设置环境变量 IMV_SDK_DIR 指向 MV Viewer 安装根目录"
        )
        return
    rep.ok(f"IMV SDK：{status['sdk_dir']}")
    if status["runtime_dir"]:
        rep.ok(f"运行库：{status['runtime_dir']}")
    else:
        rep.warn("未找到 Runtime/x64，MVSDKmd.dll 可能无法加载")

    try:
        devices = enumerate_devices()
    except Exception as exc:  # noqa: BLE001
        rep.fail(f"SDK 已找到但加载失败：{exc}")
        return

    if not devices:
        rep.warn("SDK 就绪，但未枚举到相机（检查网线、供电、网段）")
        return
    for dev in devices:
        rep.ok(
            f"相机 [{dev.interface}] {dev.vendor} {dev.model} "
            f"SN={dev.serial} IP={dev.ip or '-'}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="YOLO26 实时检测环境自检")
    parser.add_argument("--model", default=str(DEFAULT_MODEL))
    parser.add_argument("--device", default="auto", help="auto / cuda:0 / cuda:1 / cpu")
    parser.add_argument("--cpu-only", action="store_true", help="忽略 GPU，只验证 CPU 路径")
    parser.add_argument("--quick", action="store_true", help="跳过持续 FPS 测量")
    args = parser.parse_args()

    rep = Report()
    print("=" * 68)
    print(" YOLO26 实时检测环境自检")
    print("=" * 68)

    print("\n[1/7] Python 解释器")
    check_python(rep)
    if rep.failed:
        return 1

    print("\n[2/7] 环境隔离")
    check_isolation(rep)
    if rep.failed:
        return 1

    print("\n[3/7] PyTorch / CUDA")
    torch, has_cuda = check_torch(rep, require_gpu=not args.cpu_only and args.device != "cpu")
    if torch is None:
        return 1

    if args.cpu_only or args.device == "cpu":
        device = "cpu"
    elif args.device != "auto":
        device = args.device
    else:
        device = "cuda:0" if has_cuda else "cpu"
    print(f"       将使用 device={device}")

    print("\n[4/7] ultralytics")
    if check_ultralytics(rep) is None:
        return 1

    print("\n[5/7] 工业相机 SDK")
    check_camera_sdk(rep)

    print("\n[6/7] 模型文件")
    model_path = Path(args.model)
    exists = check_model(rep, model_path)

    print("\n[7/7] 推理实测")
    try:
        ok = run_inference(rep, model_path, device, args.quick or not exists)
    except Exception as exc:  # noqa: BLE001
        rep.fail(f"推理失败：{exc}")
        traceback.print_exc()
        ok = False

    print("\n" + "=" * 68)
    if rep.failed:
        print(f" 结论：存在 {rep.failed} 个阻塞问题，{rep.warned} 个警告")
        return 1
    if rep.warned:
        print(f" 结论：可用，但有 {rep.warned} 个警告")
    else:
        print(" 结论：环境完全就绪")
    print("=" * 68)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

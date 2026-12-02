"""相机控制台 HTTP 服务。

Flask + 单页前端，把《工业相机 SDK 开发手册（Python 篇）》里的接口暴露成 REST：
  GET    /api/devices            枚举设备（IMV_EnumDevices）
  POST   /api/connect            连接相机（IMV_CreateHandle / IMV_Open）
  POST   /api/disconnect         断开（IMV_Close / IMV_DestroyHandle）
  GET    /api/status             连接状态与流统计（IMV_GetStatisticsInfo）
  GET    /api/params             读取全部参数（IMV_GetXxxFeatureValue）
  PUT    /api/params/<key>       设置参数（IMV_SetXxxFeatureValue）
  POST   /api/params/<key>/exec  执行命令属性（IMV_ExecuteCommandFeature）
  GET    /api/stream.mjpg        实时预览
  GET    /api/snapshot           单帧 JPEG
  POST   /api/capture            保存图片（IMV_SaveImageToFile）
  POST   /api/config/save        导出设备配置（IMV_SaveDeviceCfg）
  POST   /api/config/load        导入设备配置（IMV_LoadDeviceCfg）
  POST   /api/gige/force-ip      修改相机 IP（IMV_GIGE_ForceIpAddress）

运行：python app.py   然后浏览器打开 http://127.0.0.1:8760
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser

# 便携 Python（embeddable）默认不把当前工作目录加入 sys.path，导致
# `from camera import manager` 找不到包；这里显式补上脚本所在目录。
# 对普通 venv 启动无副作用（目录已存在 sys.path 时不会重复）。
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from flask import Flask, Response, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException

from camera import manager
from camera.base import CameraError

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__, static_folder="web", static_url_path="/static", template_folder="web")
app.config["JSON_AS_ASCII"] = False


def _error(message: str, status: int = 400, **extra):
    payload = {"ok": False, "error": message}
    payload.update(extra)
    return jsonify(payload), status


@app.errorhandler(CameraError)
def _handle_camera_error(exc: CameraError):
    return _error(str(exc))


@app.errorhandler(HTTPException)
def _handle_http_exception(exc: HTTPException):
    # 404/405 等路由类错误走 Flask 默认处理，不要被兜底处理器误判成 500
    return exc


@app.errorhandler(Exception)
def _handle_unexpected(exc: Exception):
    traceback.print_exc()
    return _error(f"服务器内部错误：{exc}", status=500)


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/devices")
def api_devices():
    refresh = request.args.get("refresh", "1") not in ("0", "false")
    return jsonify(manager.list_devices(refresh=refresh))


@app.post("/api/connect")
def api_connect():
    key = (request.get_json(silent=True) or {}).get("key", "")
    if not key:
        return _error("缺少设备标识 key")
    return jsonify(manager.connect(key))


@app.post("/api/disconnect")
def api_disconnect():
    manager.disconnect()
    return jsonify({"ok": True})


@app.get("/api/status")
def api_status():
    return jsonify(manager.status())


@app.get("/api/params")
def api_params():
    return jsonify({"params": manager.read_params()})


@app.put("/api/params/<key>")
def api_set_param(key: str):
    body = request.get_json(silent=True) or {}
    if "value" not in body:
        return _error("缺少 value 字段")
    return jsonify({"ok": True, **manager.write_param(key, body["value"])})


@app.post("/api/params/<key>/exec")
def api_exec_param(key: str):
    manager.execute_command(key)
    return jsonify({"ok": True})


@app.post("/api/roi")
def api_set_roi():
    body = request.get_json(silent=True) or {}
    for field in ("x", "y", "width", "height"):
        if field not in body:
            return _error(f"缺少 ROI 字段 {field}")
    try:
        result = manager.set_roi(
            int(body["x"]), int(body["y"]), int(body["width"]), int(body["height"])
        )
    except (TypeError, ValueError):
        return _error("ROI 坐标与尺寸必须是整数")
    return jsonify({"ok": True, **result})


@app.post("/api/roi/reset")
def api_reset_roi():
    return jsonify({"ok": True, **manager.reset_roi()})


@app.get("/api/stream.mjpg")
def api_stream():
    annotated = request.args.get("detect", "0") in ("1", "true")
    postprocess = request.args.get("post", "0") in ("1", "true")
    resp = Response(
        manager.mjpeg_stream(annotated=annotated, postprocess=postprocess),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


@app.post("/api/postprocess")
def api_postprocess():
    body = request.get_json(silent=True) or {}
    op = (body.get("op") or "").strip()
    if not op:
        return _error("缺少后处理算子 op")
    params = body.get("params") or {}
    try:
        result = manager.postprocess(op, params)
    except ValueError as exc:
        return _error(str(exc))
    return jsonify({"ok": True, **result})


@app.post("/api/postprocess/start")
def api_postprocess_start():
    body = request.get_json(silent=True) or {}
    op = (body.get("op") or "").strip()
    if not op:
        return _error("缺少后处理算子 op")
    params = body.get("params") or {}
    try:
        status = manager.postprocess_start(op, params)
    except ValueError as exc:
        return _error(str(exc))
    return jsonify({"ok": True, "status": status})


@app.post("/api/postprocess/stop")
def api_postprocess_stop():
    return jsonify({"ok": True, "status": manager.postprocess_stop()})


@app.post("/api/postprocess/update")
def api_postprocess_update():
    body = request.get_json(silent=True) or {}
    op = (body.get("op") or "").strip() or None
    params = body.get("params") or None
    return jsonify({"ok": True, "status": manager.postprocess_update(op, params)})


@app.get("/api/postprocess/status")
def api_postprocess_status():
    return jsonify(manager.postprocess_status())


@app.get("/api/snapshot")
def api_snapshot():
    jpeg = manager.snapshot_jpeg()
    if jpeg is None:
        return _error("暂无图像帧", status=503)
    return Response(jpeg, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/capture")
def api_capture():
    result = manager.capture()
    return jsonify({"ok": True, **result})


@app.post("/api/capture/settings")
def api_capture_settings():
    body = request.get_json(silent=True) or {}
    if "dir" in body:
        manager.set_capture_dir(body.get("dir") or "")
    if "intervalMs" in body:
        manager._auto_capture_interval_ms = int(body["intervalMs"])
    return jsonify({"ok": True, "status": manager.auto_capture_status()})


@app.post("/api/capture/start")
def api_capture_start():
    body = request.get_json(silent=True) or {}
    try:
        interval = int(body["intervalMs"])
    except (TypeError, ValueError):
        return _error("intervalMs 必须是整数（毫秒）")
    try:
        status = manager.auto_capture_start(interval)
    except CameraError as exc:
        return _error(str(exc))
    return jsonify({"ok": True, "status": status})


@app.post("/api/capture/stop")
def api_capture_stop():
    return jsonify({"ok": True, "status": manager.auto_capture_stop()})


@app.get("/api/capture/status")
def api_capture_status():
    return jsonify({"ok": True, "status": manager.auto_capture_status()})


@app.post("/api/record/settings")
def api_record_settings():
    body = request.get_json(silent=True) or {}
    if "dir" in body:
        manager.set_record_dir(body.get("dir") or "")
    if "segmentMinutes" in body:
        try:
            manager._record_segment_minutes = float(body["segmentMinutes"])
        except (TypeError, ValueError):
            return _error("segmentMinutes 必须是数字（分钟）")
    return jsonify({"ok": True, "status": manager.record_status()})


@app.post("/api/record/start")
def api_record_start():
    body = request.get_json(silent=True) or {}
    try:
        minutes = float(body.get("segmentMinutes"))
    except (TypeError, ValueError):
        return _error("segmentMinutes 必须是数字（分钟）")
    try:
        status = manager.record_start(minutes)
    except CameraError as exc:
        return _error(str(exc))
    return jsonify({"ok": True, "status": status})


@app.post("/api/record/stop")
def api_record_stop():
    return jsonify({"ok": True, "status": manager.record_stop()})


@app.get("/api/record/status")
def api_record_status():
    return jsonify({"ok": True, "status": manager.record_status()})

@app.get("/api/captures/<name>")
def api_capture_file(name: str):
    safe = os.path.basename(name)
    path = os.path.join(manager.capture_dir(), safe)
    if not os.path.isfile(path):
        return _error("文件不存在", status=404)
    return send_file(path)


@app.get("/api/records/<name>")
def api_record_file(name: str):
    safe = os.path.basename(name)
    path = os.path.join(manager._record_dir_path(), safe)
    if not os.path.isfile(path):
        return _error("文件不存在", status=404)
    return send_file(path, as_attachment=True, download_name=safe)


@app.post("/api/config/save")
def api_config_save():
    name = (request.get_json(silent=True) or {}).get("name", "camera")
    path = manager.save_config(name)
    return jsonify({"ok": True, "path": path, "name": os.path.basename(path)})


@app.post("/api/config/load")
def api_config_load():
    body = request.get_json(silent=True) or {}
    path = body.get("path") or ""
    if not os.path.isfile(path):
        return _error(f"配置文件不存在：{path}")
    return jsonify({"ok": True, "params": manager.load_config(path)})


@app.post("/api/gige/force-ip")
def api_force_ip():
    body = request.get_json(silent=True) or {}
    ip = (body.get("ip") or "").strip()
    if not ip:
        return _error("缺少相机 IP")
    mask = (body.get("mask") or "").strip() or None
    gateway = (body.get("gateway") or "").strip() or None
    # 手册 3.2.3：掩码与网关必须同时为空或同时有值
    if (mask is None) != (gateway is None):
        return _error("子网掩码与网关必须同时填写，或同时留空")
    manager.force_ip(ip, mask, gateway)
    return jsonify({"ok": True})


@app.get("/api/detect")
def api_detect_info():
    return jsonify(manager.detect_info())


@app.post("/api/detect/start")
def api_detect_start():
    body = request.get_json(silent=True) or {}
    model = (body.get("model") or "").strip()
    if not model:
        return _error("请选择模型")
    try:
        class_ids = [int(c) for c in (body.get("classes") or []) if str(c).strip().isdigit()]
    except (TypeError, ValueError):
        return _error("classes 必须是类别 id 列表")
    status = manager.detect_start(
        model_path=model,
        device=body.get("device") or "auto",
        conf=float(body.get("conf", 0.25)),
        iou=float(body.get("iou", 0.45)),
        imgsz=int(body.get("imgsz", 640)),
        half=bool(body.get("half", False)),
        class_ids=class_ids or None,
        track=bool(body.get("track", False)),
        tracker=(body.get("tracker") or "").strip() or "bytetrack.yaml",
        predict=bool(body.get("predict", False)),
        predict_detail=bool(body.get("predict_detail", False)),
    )
    return jsonify({"ok": True, "status": status})


@app.post("/api/detect/stop")
def api_detect_stop():
    return jsonify({"ok": True, "status": manager.detect_stop()})


@app.post("/api/detect/track")
def api_detect_track():
    body = request.get_json(silent=True) or {}
    track = bool(body.get("track", False))
    tracker = (body.get("tracker") or "").strip() or None
    return jsonify({"ok": True, "status": manager.detect_track(track, tracker)})


@app.post("/api/detect/predict")
def api_detect_predict():
    body = request.get_json(silent=True) or {}
    predict = bool(body.get("predict", False))
    detail = body.get("detail")
    detail = bool(detail) if detail is not None else None
    return jsonify({"ok": True, "status": manager.detect_predict(predict, detail)})


@app.post("/api/detect/classes")
def api_detect_classes():
    body = request.get_json(silent=True) or {}
    raw = body.get("classes") or []
    try:
        class_ids = [int(c) for c in raw if str(c).strip().isdigit()]
    except (TypeError, ValueError):
        return _error("classes 必须是类别 id 列表")
    return jsonify({"ok": True, "status": manager.detect_classes(class_ids or None)})


@app.get("/api/detect/class-names")
def api_detect_class_names():
    model = (request.args.get("model") or "").strip()
    names = manager.class_names(model or None)
    items = [{"id": k, "name": v} for k, v in sorted(names.items())]
    return jsonify({"ok": True, "names": items})


@app.get("/api/detect/status")
def api_detect_status():
    return jsonify(manager.detect_status())


@app.post("/api/detect/import")
def api_detect_import():
    file = request.files.get("model")
    if file is None or not file.filename:
        return _error("请选择要上传的模型文件")
    # 限制模型文件大小（防止误传超大体量文件）
    data = file.read()
    if len(data) > 2 * 1024**3:
        return _error("模型文件过大（超过 2GB）")
    if not data:
        return _error("模型文件为空")
    try:
        info = manager.import_model(file.filename, data)
    except RuntimeError as exc:
        return _error(str(exc))
    return jsonify({"ok": True, "model": info})


def _set_console_title(text: str) -> None:
    # 服务在独立控制台窗口里跑。用户常把"浏览器盖住控制台"误当成"窗口已关闭"，
    # 所以标题必须写明状态，并在退出后提示按键关闭。
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW(text)
    except Exception:
        pass


def _flash_console_window() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("hwnd", wintypes.HWND),
                ("dwFlags", wintypes.DWORD),
                ("uCount", wintypes.UINT),
                ("dwTimeout", wintypes.DWORD),
            ]

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if not hwnd:
            return
        # FLASHW_ALL | FLASHW_TIMERNOFG：标题栏+任务栏一起闪，直到用户切回窗口
        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x00000003 | 0x0000000C, 8, 0)
        ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
    except Exception:
        pass


def _port_in_use(host: str, port: int) -> bool:
    # 用「能否连上」判断占用：Windows 上 SO_REUSEADDR 允许重复 bind，
    # 仅靠 bind 探活会把已占用端口误判为空闲。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def _find_port_owner(host: str, port: int):
    """返回监听指定端口的进程 PID；找不到（或权限不足）返回 None。"""
    try:
        import psutil
    except ImportError:
        return None
    try:
        for conn in psutil.net_connections(kind="tcp"):
            try:
                if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port:
                    return conn.pid
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
    except (psutil.AccessDenied, OSError):
        pass
    # net_connections 在部分环境拿不到 LISTEN，退回逐进程扫描
    try:
        for proc in psutil.process_iter(["pid", "connections"]):
            try:
                conns = proc.info.get("connections") or []
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                continue
            for conn in conns:
                if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port:
                    return proc.info["pid"]
    except (psutil.AccessDenied, OSError):
        pass
    return None


def _is_own_process(pid) -> bool:
    """判断占用端口的进程是否本项目遗留的上一个服务。

    判据：可执行文件是项目 .venv 的 python，且命令行含 app.py、
    工作目录或命令行指向本项目目录。
    """
    try:
        import psutil
    except ImportError:
        return False
    try:
        proc = psutil.Process(pid)
        exe = (proc.exe() or "").lower()
        cmdline = [str(c).lower() for c in (proc.cmdline() or [])]
        cwd = (proc.cwd() or "").lower()
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
        return False

    venv_py = os.path.normpath(
        os.path.join(PROJECT_ROOT, "..", ".venv", "Scripts", "python.exe")
    ).lower()
    project_root = PROJECT_ROOT.lower()

    # cmdline[0] 是实际启动的解释器路径（venv 的 python.exe 是 Anaconda python 的
    # 副本，proc.exe() 会返回底层 anaconda\python.exe，故不能用 exe() 判断）。
    launcher = cmdline[0] if cmdline else ""
    exe_match = exe == venv_py or launcher == venv_py
    has_app = any("app.py" in c for c in cmdline)
    cwd_match = cwd == project_root
    cmd_path_match = any(project_root in c for c in cmdline)
    return exe_match and has_app and (cwd_match or cmd_path_match)


def _kill_process_tree(pid) -> bool:
    """结束进程及其子进程（先子后父），返回是否成功。"""
    try:
        import psutil
    except ImportError:
        return False
    try:
        proc = psutil.Process(pid)
        for child in proc.children(recursive=True):
            try:
                child.kill()
            except (psutil.AccessDenied, psutil.NoSuchProcess):
                pass
        proc.kill()
        return True
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
        return False


def _wait_port_free(host: str, port: int, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _port_in_use(host, port):
            return True
        time.sleep(0.1)
    return False


def _find_free_port(host: str, start: int, max_tries: int = 200) -> int:
    for p in range(start, start + max_tries):
        if not _port_in_use(host, p):
            return p
    raise RuntimeError("找不到空闲端口")


def _resolve_port(host: str, port: int) -> int:
    """端口被占用时：若是本项目遗留服务则关闭后原地重启，否则自动切换空闲端口。"""
    if not _port_in_use(host, port):
        return port

    owner = _find_port_owner(host, port)
    if owner is not None and _is_own_process(owner):
        print(f"[提示] 端口 {port} 被本项目遗留的上一个服务占用（PID {owner}），正在自动关闭并重启。")
        _kill_process_tree(owner)
        if _wait_port_free(host, port):
            return port
        print(f"[警告] 无法结束旧服务（PID {owner}），改为自动切换端口。")
    else:
        who = f"（PID {owner}）" if owner is not None else ""
        print(f"[提示] 端口 {port} 被其他程序占用{who}，自动切换空闲端口。")

    new_port = _find_free_port(host, port + 1)
    print(f"[提示] 已自动切换到端口 {new_port}。")
    return new_port


def _open_browser_later(url: str, delay: float = 1.2) -> None:
    def _run() -> None:
        try:
            webbrowser.open(url)
        finally:
            # 浏览器会抢焦点并盖住控制台窗口，闪一下任务栏把注意力拉回来，
            # 避免用户以为"启动成功后窗口就关闭了"。
            _flash_console_window()

    threading.Timer(delay, _run).start()


def main() -> int:
    parser = argparse.ArgumentParser(description="工业相机控制台（华睿 IMV SDK）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("CAMERA_CONSOLE_PORT", 8760)))
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args()

    if _port_in_use(args.host, args.port):
        print(f"[提示] 端口 {args.port} 已被占用，正在识别占用来源。")
    port = _resolve_port(args.host, args.port)

    url = f"http://{args.host}:{port}"
    _set_console_title(f"相机控制台 - 运行中 - {url}")
    print(f"相机控制台已启动：{url}")
    print("这个窗口必须保持打开，关闭窗口即停止服务。")
    print("按 Ctrl+C 停止服务。")
    if not args.no_browser:
        _open_browser_later(url)

    try:
        app.run(host=args.host, port=port, debug=args.debug, threaded=True, use_reloader=False)
    except OSError as exc:
        _set_console_title("相机控制台 - 启动失败")
        print(f"[错误] 启动失败：{exc}")
        return 1
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        _set_console_title("相机控制台 - 已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""模拟相机驱动。

没有插入相机 / 未安装 IMV SDK 时，前端仍能完整跑通：本驱动生成合成图像并模拟
曝光、增益、ROI、触发等参数行为，接口语义与 huaray.py 一致。
"""

from __future__ import annotations

import time

import cv2
import numpy as np

from .base import BaseDriver, CameraError, DeviceInfo, PARAM_DEFS, param_payload

SENSOR_W, SENSOR_H = 1280, 720

NUMERIC = {
    "ExposureTime": {"min": 16.0, "max": 1000000.0, "inc": 1.0, "default": 12000.0},
    "Gain": {"min": 0.0, "max": 24.0, "inc": 0.1, "default": 0.0},
    "AcquisitionFrameRate": {"min": 0.1, "max": 60.0, "inc": 0.1, "default": 30.0},
}

ENUM_OPTIONS = {
    "ExposureAuto": ["Off", "Once", "Continuous"],
    "GainAuto": ["Off", "Once", "Continuous"],
    "TriggerMode": ["Off", "On"],
    "TriggerSource": ["Software", "Line0", "Line1", "Counter0"],
    "PixelFormat": ["Mono8", "BayerRG8", "RGB8", "BGR8"],
}

DEFAULTS = {
    "ExposureAuto": "Off",
    "ExposureTime": 12000.0,
    "GainAuto": "Off",
    "Gain": 0.0,
    "AcquisitionFrameRateEnable": False,
    "AcquisitionFrameRate": 30.0,
    "Width": SENSOR_W,
    "Height": SENSOR_H,
    "OffsetX": 0,
    "OffsetY": 0,
    "TriggerMode": "Off",
    "TriggerSource": "Software",
    "PixelFormat": "BGR8",
    "ReverseX": False,
    "ReverseY": False,
    "DeviceUserID": "IMV-SIM-0001",
}


def _options(symbols: list[str], current: str) -> list[dict]:
    return [
        {"value": idx, "symbol": symbol, "label": symbol, "selected": symbol == current}
        for idx, symbol in enumerate(symbols)
    ]


class MockDriver(BaseDriver):
    backend = "mock"

    def __init__(self, device: DeviceInfo) -> None:
        super().__init__(device)
        self.values: dict = dict(DEFAULTS)
        self.values["DeviceUserID"] = device.name or DEFAULTS["DeviceUserID"]
        self._t0 = time.time()
        self._frame_idx = 0
        self._last_frame = None
        self._next_deadline = 0.0
        self._trigger_pending = False
        self._grabbed = 0
        self._dropped = 0
        self._fps = 0.0
        self._fps_window_start = time.time()
        self._fps_window_frames = 0
        self._grid = self._build_background()

    # --- 连接 -------------------------------------------------------------
    def open(self) -> None:
        self.opened = True
        self._t0 = time.time()

    def close(self) -> None:
        self.opened = False
        self._last_frame = None

    # --- 参数 -------------------------------------------------------------
    def _numeric_meta(self, key: str) -> dict:
        if key in ("Width", "Height"):
            sensor = SENSOR_W if key == "Width" else SENSOR_H
            inc = 8 if key == "Width" else 2
            return {"min": 64, "max": sensor, "inc": inc}
        if key == "OffsetX":
            return {"min": 0, "max": SENSOR_W - int(self.values["Width"]), "inc": 2}
        if key == "OffsetY":
            return {"min": 0, "max": SENSOR_H - int(self.values["Height"]), "inc": 2}
        meta = NUMERIC[key]
        return {"min": meta["min"], "max": meta["max"], "inc": meta["inc"]}

    def read_param(self, key: str) -> dict:
        pdef = next(p for p in PARAM_DEFS if p.key == key)
        value = self.values.get(key)
        if pdef.type in ("int", "double"):
            meta = self._numeric_meta(key)
            vtype = int if pdef.type == "int" else float
            return param_payload(
                pdef,
                vtype(value),
                min=vtype(meta["min"]),
                max=vtype(meta["max"]),
                inc=vtype(meta["inc"]),
            )
        if pdef.type == "enum":
            symbols = ENUM_OPTIONS[key]
            if value not in symbols:
                value = symbols[0]
            return param_payload(pdef, value, options=_options(symbols, value))
        if pdef.type == "command":
            return param_payload(pdef, None, writable=False, note="命令属性")
        return param_payload(pdef, value)

    def read_all(self) -> list[dict]:
        return [self.read_param(p.key) for p in PARAM_DEFS]

    def write_param(self, key: str, value) -> None:
        pdef = next((p for p in PARAM_DEFS if p.key == key), None)
        if pdef is None:
            raise CameraError(f"未知参数：{key}")
        if not pdef.type == "command" and not self.opened:
            raise CameraError("相机未连接")

        if pdef.type == "int":
            meta = self._numeric_meta(key)
            num = int(round(float(value)))
            inc = int(meta["inc"])
            num = max(int(meta["min"]), min(int(meta["max"]), num))
            if inc > 1:
                num = int(meta["min"]) + (num - int(meta["min"])) // inc * inc
            self.values[key] = num
            if key in ("Width", "Height"):
                limit = SENSOR_W if key == "Width" else SENSOR_H
                offset_key = "OffsetX" if key == "Width" else "OffsetY"
                self.values[offset_key] = min(self.values[offset_key], limit - num)
        elif pdef.type == "double":
            meta = self._numeric_meta(key)
            num = float(value)
            num = max(float(meta["min"]), min(float(meta["max"]), num))
            self.values[key] = round(num, 3)
        elif pdef.type == "bool":
            self.values[key] = bool(value)
        elif pdef.type == "enum":
            symbols = ENUM_OPTIONS[key]
            if isinstance(value, str) and value in symbols:
                self.values[key] = value
            elif isinstance(value, int) and 0 <= value < len(symbols):
                self.values[key] = symbols[value]
            else:
                raise CameraError(f"参数 {key} 不支持取值 {value!r}")
        elif pdef.type == "string":
            self.values[key] = str(value)[:64]
        else:
            raise CameraError(f"参数 {key} 需要执行而非写入")

        if key == "ExposureAuto" and self.values[key] != "Off":
            self.values["ExposureTime"] = 9000.0
        if key == "GainAuto" and self.values[key] != "Off":
            self.values["Gain"] = 4.0

    def execute_command(self, key: str) -> None:
        if key != "TriggerSoftware":
            raise CameraError(f"未知命令属性：{key}")
        self._trigger_pending = True

    # --- 取流 -------------------------------------------------------------
    def _build_background(self) -> np.ndarray:
        canvas = np.full((SENSOR_H, SENSOR_W, 3), (16, 18, 20), np.uint8)
        for x in range(0, SENSOR_W, 80):
            cv2.line(canvas, (x, 0), (x, SENSOR_H), (28, 32, 36), 1)
        for y in range(0, SENSOR_H, 80):
            cv2.line(canvas, (0, y), (SENSOR_W, y), (28, 32, 36), 1)
        return canvas

    def _pixel_format_frame(self, frame: np.ndarray) -> np.ndarray:
        fmt = self.values["PixelFormat"]
        if fmt == "Mono8":
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        if fmt == "BayerRG8":
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            tinted = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
            tinted[:, :, 1] = np.clip(tinted[:, :, 1].astype(np.int16) + 18, 0, 255)
            return tinted
        if fmt == "RGB8":
            return frame[:, :, ::-1].copy()
        return frame

    def _render(self) -> np.ndarray:
        t = time.time() - self._t0
        exposure = float(self.values["ExposureTime"])
        gain = float(self.values["Gain"])
        sensor = self._grid.copy()

        cx = int(SENSOR_W / 2 + 180 * np.sin(t * 0.7))
        cy = int(SENSOR_H / 2 + 90 * np.cos(t * 0.9))
        for radius, color in ((220, (64, 70, 76)), (160, (86, 94, 100)), (100, (120, 130, 136))):
            cv2.circle(sensor, (cx, cy), radius, color, 1)

        sweep = int((t * 220) % (SENSOR_W + 240)) - 120
        cv2.rectangle(sensor, (sweep, 0), (sweep + 46, SENSOR_H), (52, 58, 64), -1)
        cv2.line(sensor, (cx - 40, cy), (cx + 40, cy), (150, 160, 168), 1)
        cv2.line(sensor, (cx, cy - 40), (cx, cy + 40), (150, 160, 168), 1)

        bright = max(0.12, min(2.2, exposure / 8000.0)) * (1.0 + gain / 26.0)
        sensor = np.clip(sensor.astype(np.float32) * bright, 0, 255)

        w = int(self.values["Width"])
        h = int(self.values["Height"])
        ox = int(self.values["OffsetX"])
        oy = int(self.values["OffsetY"])
        roi = sensor[oy : oy + h, ox : ox + w]

        noise_sigma = 1.5 + gain * 1.4
        roi = roi + np.random.normal(0, noise_sigma, roi.shape)
        frame = np.clip(roi, 0, 255).astype(np.uint8)

        if self.values["ReverseX"]:
            frame = cv2.flip(frame, 1)
        if self.values["ReverseY"]:
            frame = cv2.flip(frame, 0)

        frame = self._pixel_format_frame(frame)
        stamp = time.strftime("%H:%M:%S", time.localtime())
        label = f"SIM  {w}x{h}  ROI({ox},{oy})  #{self._frame_idx:06d}  {stamp}"
        cv2.putText(frame, label, (14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (240, 180, 90), 1, cv2.LINE_AA)
        return frame

    def grab_frame(self, timeout_ms: int = 1000):
        if not self.opened:
            return None
        if self.values["TriggerMode"] == "On":
            if not self._trigger_pending:
                time.sleep(min(0.05, timeout_ms / 1000.0))
                return None
            self._trigger_pending = False
        else:
            deadline = self._next_deadline
            now = time.time()
            if now < deadline:
                time.sleep(min(0.04, deadline - now))
                return None
            period = 1.0 / max(1.0, float(self.values["AcquisitionFrameRate"]))
            self._next_deadline = now + period

        frame = self._render()
        self._last_frame = frame
        self._frame_idx += 1
        self._grabbed += 1
        self._fps_window_frames += 1
        window = time.time() - self._fps_window_start
        if window >= 1.0:
            self._fps = self._fps_window_frames / window
            self._fps_window_start = time.time()
            self._fps_window_frames = 0
        return frame

    def save_image(self, path: str) -> str:
        frame = self._last_frame if self._last_frame is not None else self._render()
        if not cv2.imwrite(path, frame):
            raise CameraError(f"图像写入失败：{path}")
        return path

    def stream_stats(self) -> dict:
        return {
            "fps": round(self._fps, 1),
            "frames": self._grabbed,
            "dropped": self._dropped,
            "width": int(self.values["Width"]),
            "height": int(self.values["Height"]),
            "pixelFormat": str(self.values["PixelFormat"]),
        }

    # --- 设备配置 ---------------------------------------------------------
    def save_config(self, path: str) -> None:
        import json

        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.values, fh, ensure_ascii=False, indent=2)

    def load_config(self, path: str) -> None:
        import json

        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except OSError as exc:
            raise CameraError(f"配置文件读取失败：{exc}") from exc
        for key, value in data.items():
            if key in DEFAULTS:
                try:
                    self.write_param(key, value)
                except CameraError:
                    continue

"""参数模型与相机驱动基类。

参数定义严格对齐《工业相机 SDK 开发手册（Python 篇）》3.5 节的属性操作：
每种数据类型都有对应的读取/写入接口，因此在 UI 侧也按 int / double / bool / enum /
string / command 六类渲染。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ParamDef:
    key: str
    label: str
    group: str
    type: str  # int | double | bool | enum | string | command
    unit: str = ""
    hint: str = ""


GROUP_ORDER = ["曝光", "增益", "采集", "ROI", "触发", "图像", "设备"]

PARAM_DEFS: list[ParamDef] = [
    ParamDef("ExposureAuto", "自动曝光", "曝光", "enum", hint="Off / Once / Continuous"),
    ParamDef("ExposureTime", "曝光时间", "曝光", "double", "µs", "仅在自动曝光关闭时生效"),
    ParamDef("GainAuto", "自动增益", "增益", "enum"),
    ParamDef("Gain", "增益", "增益", "double", "dB", "仅在自动增益关闭时生效"),
    ParamDef("AcquisitionFrameRateEnable", "限制帧率", "采集", "bool"),
    ParamDef("AcquisitionFrameRate", "目标帧率", "采集", "double", "fps"),
    ParamDef("Width", "图像宽度", "ROI", "int", "px"),
    ParamDef("Height", "图像高度", "ROI", "int", "px"),
    ParamDef("OffsetX", "水平偏移", "ROI", "int", "px"),
    ParamDef("OffsetY", "垂直偏移", "ROI", "int", "px"),
    ParamDef("TriggerMode", "触发模式", "触发", "enum"),
    ParamDef("TriggerSource", "触发源", "触发", "enum"),
    ParamDef("TriggerSoftware", "软触发一次", "触发", "command", hint="执行 TriggerSoftware 命令属性"),
    ParamDef("PixelFormat", "像素格式", "图像", "enum"),
    ParamDef("ReverseX", "水平镜像", "图像", "bool", hint="相机内实现，不占用带宽"),
    ParamDef("ReverseY", "垂直镜像", "图像", "bool"),
    ParamDef("DeviceUserID", "设备用户名", "设备", "string"),
]

_PARAM_BY_KEY = {p.key: p for p in PARAM_DEFS}


def param_def(key: str) -> ParamDef:
    return _PARAM_BY_KEY[key]


def param_payload(
    pdef: ParamDef,
    value: Any = None,
    *,
    min: Any = None,
    max: Any = None,
    inc: Any = None,
    options: list[dict] | None = None,
    writable: bool = True,
    available: bool = True,
    note: str = "",
) -> dict:
    """组装单个参数的 JSON 结构，前端据此渲染控件。"""
    return {
        "key": pdef.key,
        "label": pdef.label,
        "group": pdef.group,
        "type": pdef.type,
        "unit": pdef.unit,
        "hint": pdef.hint,
        "value": value,
        "min": min,
        "max": max,
        "inc": inc,
        "options": options or [],
        "writable": writable,
        "available": available,
        "note": note,
    }


@dataclass
class DeviceInfo:
    index: int
    key: str
    name: str
    model: str
    serial: str
    vendor: str
    ip: str
    interface: str
    backend: str  # "huaray" | "mock"

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "key": self.key,
            "name": self.name,
            "model": self.model,
            "serial": self.serial,
            "vendor": self.vendor,
            "ip": self.ip,
            "interface": self.interface,
            "backend": self.backend,
        }


class CameraError(Exception):
    """可预期的相机操作错误，直接展示给前端。"""


class BaseDriver:
    """驱动接口：真实 SDK 与模拟相机实现同一套语义。"""

    backend = "base"

    def __init__(self, device: DeviceInfo) -> None:
        self.device = device
        self.opened = False

    # --- 连接 -------------------------------------------------------------
    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def describe(self) -> dict:
        return self.device.to_dict()

    # --- 参数 -------------------------------------------------------------
    def read_all(self) -> list[dict]:
        raise NotImplementedError

    def read_param(self, key: str) -> dict:
        raise NotImplementedError

    def write_param(self, key: str, value: Any) -> None:
        raise NotImplementedError

    def execute_command(self, key: str) -> None:
        raise NotImplementedError

    # --- 取流 -------------------------------------------------------------
    def grab_frame(self, timeout_ms: int = 1000):
        """返回一帧 BGR ndarray，无帧时返回 None。"""
        raise NotImplementedError

    def save_image(self, path: str) -> str:
        raise NotImplementedError

    def stream_stats(self) -> dict:
        return {}

    # --- 设备配置 ---------------------------------------------------------
    def save_config(self, path: str) -> None:
        raise NotImplementedError

    def load_config(self, path: str) -> None:
        raise NotImplementedError

    def force_ip(self, ip: str, mask: str | None, gateway: str | None) -> None:
        raise CameraError("当前设备不支持修改 IP（仅 GigE 相机可用）")

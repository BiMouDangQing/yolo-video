"""华睿 IMV SDK（MVSDKmd.dll + IMVApi.py）驱动实现。

接口与语义对应《工业相机 SDK 开发手册（Python 篇）》：
  - 系统：IMV_EnumDevices / IMV_CreateHandle / IMV_DestroyHandle
  - 相机：IMV_Open / IMV_Close / IMV_GetDeviceInfo / IMV_GIGE_ForceIpAddress
  - 存储：IMV_SaveDeviceCfg / IMV_LoadDeviceCfg
  - 取流：IMV_StartGrabbing / IMV_GetFrame / IMV_ReleaseFrame / IMV_StopGrabbing
  - 属性：IMV_GetXxxFeatureValue / IMV_SetXxxFeatureValue / IMV_ExecuteCommandFeature
  - 图像：IMV_PixelConvert / IMV_SaveImageToFile

SDK 未安装或未接相机时不导入本模块（由 manager 动态选择驱动），因此这里的导入
错误只会在真正需要真实相机时暴露。

实测得到的三条硬性约束（踩过坑，改动前请先读）：
  1. SDK 的实际安装位置由 IMV_SDK_DIR 或默认探测决定，本机在 D:\\MV Viewer，
     不在 C:\\Program Files\\HuarayTech（那里只有文档）。
  2. IMVApi.py 用相对路径 ../../../../../Runtime/x64/MVSDKmd.dll 加载库，
     必须把工作目录切到 MVSDK 目录才能找到；且 MVSDKmd.dll 依赖同目录的
     CLProtocol 等库，只有把它们所在目录加进 PATH 才能加载成功
     （os.add_dll_directory 对 CLProtocol 的隐式依赖无效，实测报 WinError 1114）。
  3. IMV_CreateHandle 必须在 IMV_EnumDevices 之后调用，否则返回 -103
     （IMV_INVALID_PARAM）；索引按值取地址传 void*。
"""

from __future__ import annotations

import contextlib
import ctypes
import io
import os
import sys
import time
import warnings
from ctypes import byref, c_bool, c_double, c_int64, c_ubyte, c_uint
from ctypes import POINTER, cast, memset, sizeof

import cv2
import numpy as np

from .base import (
    PARAM_DEFS,
    BaseDriver,
    CameraError,
    DeviceInfo,
    param_def,
    param_payload,
)

IMV_OK = 0
# 设备与主机 IP 网段不匹配（官方 ForceIp 示例注释里标注为 IMV_ERROR_INVALID_IP）
IMV_INVALID_IP = -107

_IMV_ERRORS = {
    -101: "通用错误",
    -102: "句柄无效（相机可能已被其他程序占用）",
    -103: "参数错误",
    -104: "帧句柄无效",
    -105: "无效的帧",
    -106: "相机/事件/流资源无效",
    -107: "设备与主机 IP 网段不匹配",
    -108: "内存不足",
    -109: "传入的内存空间不足",
    -110: "属性类型错误",
    -111: "属性不可访问或读写失败",
    -112: "属性值超出范围或不是步长整数倍",
    -113: "设备不支持该功能",
}

_SDK_ENV_VARS = ("IMV_SDK_DIR", "IMV_SDK_PYTHON_DIR", "IMV_PYTHON_SDK_DIR")
_DEFAULT_ROOTS = (
    r"D:\MV Viewer",
    r"C:\Program Files\HuarayTech\MV Viewer",
    r"C:\Program Files (x86)\HuarayTech\MV Viewer",
)
_PYTHON_SUBDIR = os.path.join("Development", "Samples", "Python", "IMV", "MVSDK")


def _candidate_sdk_dirs() -> list[str]:
    """候选的 MVSDK 目录（含 IMVApi.py 的那一层）。"""
    dirs: list[str] = []
    for var in _SDK_ENV_VARS:
        raw = os.environ.get(var)
        if not raw:
            continue
        # 允许直接给到 MVSDK 目录，也允许给到安装根目录
        dirs.append(raw)
        dirs.append(os.path.join(raw, _PYTHON_SUBDIR))
    for root in _DEFAULT_ROOTS:
        dirs.append(os.path.join(root, _PYTHON_SUBDIR))

    seen: set[str] = set()
    out: list[str] = []
    for path in dirs:
        norm = os.path.normpath(path)
        if norm.lower() not in seen:
            seen.add(norm.lower())
            out.append(norm)
    return out


def _find_sdk_dir() -> str | None:
    for path in _candidate_sdk_dirs():
        if os.path.isfile(os.path.join(path, "IMVApi.py")):
            return path
    return None


def _runtime_dir_for(sdk_dir: str) -> str:
    """MVSDK 目录对应 MV Viewer 的 Runtime/x64（向上 5 级）。"""
    root = sdk_dir
    for _ in range(5):
        root = os.path.dirname(root)
    candidate = os.path.join(root, "Runtime", "x64")
    if os.path.isdir(candidate):
        return candidate
    for base in _DEFAULT_ROOTS:
        rt = os.path.join(base, "Runtime", "x64")
        if os.path.isdir(rt):
            return rt
    return ""


def _import_imv():
    """加载 IMVApi / IMVDefines，必要时修正工作目录与 DLL 搜索路径。"""
    sdk_dir = _find_sdk_dir()
    if sdk_dir is None:
        tried = "\n".join(f"  - {p}" for p in _candidate_sdk_dirs())
        raise CameraError(
            "未找到华睿 IMV Python SDK（IMVApi.py）。\n"
            "请在 MV Viewer 安装目录的 Development/Samples/Python/IMV/MVSDK 下确认该文件，"
            "或设置环境变量 IMV_SDK_DIR 指向 MV Viewer 安装根目录。\n"
            f"已尝试：\n{tried}"
        )

    runtime_dir = _runtime_dir_for(sdk_dir)
    if runtime_dir:
        # MVSDKmd.dll 的隐式依赖只认 PATH，add_dll_directory 不够
        current = os.environ.get("PATH", "")
        if runtime_dir not in current.split(os.pathsep):
            os.environ["PATH"] = runtime_dir + os.pathsep + current
        try:
            os.add_dll_directory(runtime_dir)
        except (AttributeError, OSError):
            pass

    if sdk_dir not in sys.path:
        sys.path.insert(0, sdk_dir)

    # IMVApi.py 用相对路径加载 DLL，只认进程当前工作目录
    previous_cwd = os.getcwd()
    try:
        os.chdir(sdk_dir)
        with warnings.catch_warnings():
            # IMVDefines.py 的文档字符串含 \~ 转义，屏蔽噪声告警
            warnings.simplefilter("ignore", SyntaxWarning)
            with contextlib.redirect_stdout(io.StringIO()):
                import IMVApi  # type: ignore
                import IMVDefines  # type: ignore
    except OSError as exc:
        raise CameraError(
            f"华睿 IMV SDK 加载失败：{exc}\n"
            f"SDK 目录：{sdk_dir}\n"
            f"运行库目录：{runtime_dir or '（未找到 Runtime/x64）'}\n"
            "常见原因：缺少 VC++ 2013 运行库、SDK 目录不完整、或 32/64 位不匹配。"
        ) from exc
    except ImportError as exc:
        raise CameraError(f"华睿 IMV SDK 导入失败：{exc}\nSDK 目录：{sdk_dir}") from exc
    finally:
        os.chdir(previous_cwd)

    return {"api": IMVApi, "defines": IMVDefines, "sdk_dir": sdk_dir}


def _text(raw) -> str:
    """SDK 的字符串字段是 c_char 数组，按 NUL 截断后解码。"""
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.split(b"\x00", 1)[0].decode("utf-8", "ignore").strip()
    if isinstance(raw, str):
        return raw.split("\x00", 1)[0].strip()
    return str(raw).strip()


def _ip_to_int(ip: str) -> int | None:
    """点分十进制 IP → 32 位整数；非法输入返回 None。"""
    parts = str(ip).strip().split(".")
    if len(parts) != 4:
        return None
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if any(n < 0 or n > 255 for n in nums):
        return None
    return (nums[0] << 24) | (nums[1] << 16) | (nums[2] << 8) | nums[3]


def _int_to_ip(value: int) -> str:
    return ".".join(str((value >> s) & 0xFF) for s in (24, 16, 8, 0))


def _same_subnet(ip_a: str, mask: str, ip_b: str) -> bool:
    a = _ip_to_int(ip_a)
    b = _ip_to_int(ip_b)
    m = _ip_to_int(mask)
    if a is None or b is None or m is None:
        return False
    return (a & m) == (b & m)


def _ok(ret: int, action: str) -> None:
    if ret == IMV_OK:
        return
    reason = _IMV_ERRORS.get(ret, "未知错误")
    raise CameraError(f"{action}失败，错误码 {ret}（{reason}）")


class HuarayDriver(BaseDriver):
    backend = "huaray"

    def __init__(self, device: DeviceInfo, imv=None) -> None:
        super().__init__(device)
        self._mod = imv or _import_imv()
        self.api = self._mod["api"]
        self.defines = self._mod["defines"]
        self.cam = self.api.MvCamera()
        self._grabbing = False
        self._frame_count = 0
        self._dropped = 0
        self._fps = 0.0
        self._fps_t0 = time.time()
        self._fps_n = 0
        self._last_bgr: np.ndarray | None = None
        self._last_auto_ip = ""
        self._last_auto_ip_error = ""

    # ------------------------------------------------------------------ 连接
    def _device_net_info(self) -> dict:
        """读设备与主机网卡 IP 信息（IMV_GetDeviceInfo）。失败时返回空字典。"""
        dev = self.defines.IMV_DeviceInfo()
        if self.cam.IMV_GetDeviceInfo(dev) != IMV_OK:
            return {}
        info: dict = {}
        try:
            gige = dev.DeviceSpecificInfo.gigeDeviceInfo
            info["ip"] = _text(gige.ipAddress)
            info["mask"] = _text(gige.subnetMask)
            info["gateway"] = _text(gige.defaultGateWay)
            info["ipConfig"] = _text(gige.ipConfiguration)
        except (AttributeError, ValueError):
            pass
        try:
            iface = dev.InterfaceInfo.gigeInterfaceInfo
            info["hostIp"] = _text(iface.ipAddress)
            info["hostMask"] = _text(iface.subnetMask)
            info["hostGateway"] = _text(iface.defaultGateWay)
        except (AttributeError, ValueError):
            pass
        return info

    def _pick_host_ip_for_device(self, info: dict) -> str:
        """选一个与设备同网段的主机 IP（无则回退 hostIp）。"""
        dev_ip = info.get("ip") or ""
        mask = info.get("mask") or info.get("hostMask") or ""
        host_ip = info.get("hostIp") or ""
        candidates = [host_ip]
        for addr in self._host_addresses():
            if addr and addr not in candidates:
                candidates.append(addr)
        # 设备与某网卡同网段 → 该网卡就是正确链路
        for cand in candidates:
            if cand and mask and _same_subnet(cand, mask, dev_ip):
                return cand
        return host_ip

    @staticmethod
    def _host_addresses() -> list[str]:
        """本机所有 IPv4 地址（含 169.254 link-local，工业相机常用）。"""
        addrs: list[str] = []
        try:
            import socket

            infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
            for info in infos:
                ip = info[4][0]
                if ip and ip not in addrs and ip != "127.0.0.1":
                    addrs.append(ip)
        except OSError:
            pass
        # psutil 可拿到未绑定主机名的网卡（更全）
        try:
            import psutil

            for _name, snics in psutil.net_if_addrs().items():
                for snic in snics:
                    if snic.family.name == "AF_INET":
                        ip = snic.address
                        if ip and ip not in addrs and ip != "127.0.0.1":
                            addrs.append(ip)
        except Exception:  # noqa: BLE001
            pass
        return addrs

    def open(self) -> None:
        # CreateHandle 依赖 SDK 内部已枚举的设备表，必须先枚举一次
        try:
            self.api.MvCamera.IMV_EnumDevices(
                self.defines.IMV_DeviceList(),
                self.defines.IMV_EInterfaceType.interfaceTypeAll,
            )
        except Exception:  # noqa: BLE001 - 枚举失败交给 CreateHandle 报具体错误
            pass

        mode = int(self.defines.IMV_ECreateHandleMode.modeByIndex)
        ident = c_uint(self.device.index)
        _ok(
            self.cam.IMV_CreateHandle(mode, byref(ident)),
            f"创建设备句柄（索引 {self.device.index}）",
        )

        # GigE 设备先探测网段是否匹配：不匹配则先改临时 IP（官方 ForceIp 示例
        # 在 Open 之前改 IP），再打开，避免 -107（IMV_INVALID_IP）。
        if self.device.interface == "GigE" and not self._ip_ready():
            if not self._auto_match_ip_before_open():
                # 自动匹配失败，仍按原流程尝试 Open，由 _ok 报出具体错误
                ret = self.cam.IMV_Open()
                _ok(ret, "打开相机")
                self.opened = True
                return

        ret = self.cam.IMV_Open()
        if ret == IMV_INVALID_IP:
            # 兜底：Open 前探测未触发或判定有误，仍拿到 -107
            if self._auto_match_ip_before_open():
                ret = self.cam.IMV_Open()
        _ok(ret, "打开相机")
        self.opened = True

        # 自动匹配了临时 IP 时，按官方示例把新 IP 持久化到相机（掉电不丢）
        if self._last_auto_ip:
            self._persist_ip()

    def _persist_ip(self) -> None:
        """把自动匹配得到的新 IP 持久化到相机（GevPersistent*）。

        对应官方 ForceIp 示例：IMV_Open 成功后写
        GevCurrentIPConfigurationPersistentIP + GevPersistentIPAddress /
        GevPersistentSubnetMask / GevPersistentDefaultGateway。
        持久化失败不抛错（连接本身已成功），只记录错误供排查。
        """
        try:
            _ok(
                self.cam.IMV_SetBoolFeatureValue("GevCurrentIPConfigurationPersistentIP", True),
                "设置持久化 IP 使能",
            )
            info = self._device_net_info()
            mask = (info.get("mask") or "").strip()
            gw = (info.get("gateway") or "").strip()
            self.cam.IMV_SetStringFeatureValue("GevPersistentIPAddress", self._last_auto_ip)
            if mask:
                self.cam.IMV_SetStringFeatureValue("GevPersistentSubnetMask", mask)
            if gw:
                self.cam.IMV_SetStringFeatureValue("GevPersistentDefaultGateway", gw)
        except Exception as exc:  # noqa: BLE001 - 持久化失败不影响已建立连接
            self._last_auto_ip_error = f"自动匹配 IP 成功，但持久化失败：{exc}"
        else:
            self._last_auto_ip_error = ""

    def _ip_ready(self) -> bool:
        """判断设备与主机是否同网段（GigE）。信息不全时保守返回 True，不阻塞打开。"""
        info = self._device_net_info()
        dev_ip = info.get("ip") or ""
        mask = info.get("mask") or ""
        host_ip = info.get("hostIp") or ""
        ip_config = info.get("ipConfig") or ""
        # 官方示例用 ipConfiguration=='Valid' 判断已匹配
        if ip_config and ip_config.lower() in ("valid", "lla"):
            return True
        if not dev_ip or not host_ip:
            return True
        if mask and _same_subnet(host_ip, mask, dev_ip):
            return True
        return False

    def _auto_match_ip_before_open(self) -> bool:
        """设备与主机网段不匹配时，把设备临时 IP 改到主机网段（Open 前执行）。

        采用官方 ForceIp 示例同款逻辑：以主机网卡 IP 为模板，前三段不变、
        末段选一个未被占用的值作为设备新临时 IP，用主机网卡掩码/网关下发
        `IMV_GIGE_ForceIpAddress`。只改临时 IP（不掉电持久化）。
        返回是否已成功改 IP；改完仍由调用方决定是否 Open。
        """
        info = self._device_net_info()
        if not info:
            self._last_auto_ip_error = "自动匹配 IP 失败：无法读取设备/网卡信息"
            return False
        host_ip = self._pick_host_ip_for_device(info)
        host_mask = info.get("hostMask") or "255.255.255.0"
        host_gw = info.get("hostGateway") or ""
        if not host_ip or _ip_to_int(host_ip) is None:
            self._last_auto_ip_error = "自动匹配 IP 失败：主机无可用 IPv4 地址"
            return False

        host_ip_int = _ip_to_int(host_ip)
        base = host_ip_int & 0xFFFFFF00  # 前三段
        occupied = {_ip_to_int(a) for a in self._host_addresses() if _ip_to_int(a) is not None}
        occupied.add(host_ip_int)

        new_ip = ""
        for last in range(1, 255):
            candidate = base | last
            if candidate in occupied:
                continue
            new_ip = _int_to_ip(candidate)
            break
        if not new_ip:
            self._last_auto_ip_error = "自动匹配 IP 失败：主机网段无可用地址"
            return False

        ret = self.cam.IMV_GIGE_ForceIpAddress(
            new_ip,
            host_mask,
            host_gw,
        )
        if ret != IMV_OK:
            self._last_auto_ip_error = f"自动匹配 IP 失败：IMV_GIGE_ForceIpAddress 错误码 {ret}"
            return False
        self._last_auto_ip_error = ""
        self._last_auto_ip = new_ip
        return True

    def close(self) -> None:
        if not self.opened:
            return
        try:
            if self._grabbing:
                self.cam.IMV_StopGrabbing()
                self._grabbing = False
        finally:
            try:
                self.cam.IMV_Close()
            finally:
                self.cam.IMV_DestroyHandle()
                self.opened = False
                self._last_bgr = None

    def describe(self) -> dict:
        info = self.device.to_dict()
        try:
            dev = self.defines.IMV_DeviceInfo()
            if self.cam.IMV_GetDeviceInfo(dev) == IMV_OK:
                info["vendor"] = _text(dev.vendorName) or info["vendor"]
                info["model"] = _text(dev.modelName) or info["model"]
                info["serial"] = _text(dev.serialNumber) or info["serial"]
                info["name"] = _text(dev.cameraName) or info["name"]
                info["firmware"] = _text(dev.deviceVersion)
                info["key"] = _text(dev.cameraKey) or info["key"]
                try:
                    gige = dev.DeviceSpecificInfo.gigeDeviceInfo
                    info["ip"] = _text(gige.ipAddress) or info["ip"]
                    info["mac"] = _text(gige.macAddress)
                    info["mask"] = _text(gige.subnetMask)
                    info["gateway"] = _text(gige.defaultGateWay)
                    info["ipConfig"] = _text(gige.ipConfiguration)
                except (AttributeError, ValueError):
                    pass
                try:
                    iface = dev.InterfaceInfo.gigeInterfaceInfo
                    info["hostIp"] = _text(iface.ipAddress)
                    info["hostMask"] = _text(iface.subnetMask)
                    info["hostGateway"] = _text(iface.defaultGateWay)
                except (AttributeError, ValueError):
                    pass
        except Exception:  # noqa: BLE001 - 信息缺省不影响主流程
            pass
        info["backend"] = self.backend
        if self._last_auto_ip:
            info["autoIp"] = self._last_auto_ip
        if self._last_auto_ip_error:
            info["autoIpError"] = self._last_auto_ip_error
        return info

    # ------------------------------------------------------------------ 属性
    def _available(self, key: str) -> bool:
        try:
            return bool(self.cam.IMV_FeatureIsAvailable(key))
        except Exception:  # noqa: BLE001
            return False

    def _writable(self, key: str) -> bool:
        try:
            return bool(self.cam.IMV_FeatureIsWriteable(key))
        except Exception:  # noqa: BLE001
            return True

    def _read_int(self, key: str) -> tuple[int, int, int, int]:
        value = c_int64(0)
        _ok(self.cam.IMV_GetIntFeatureValue(key, value), f"读取 {key}")
        lo, hi, inc = c_int64(0), c_int64(0), c_int64(0)
        self.cam.IMV_GetIntFeatureMin(key, lo)
        self.cam.IMV_GetIntFeatureMax(key, hi)
        self.cam.IMV_GetIntFeatureInc(key, inc)
        return value.value, lo.value, hi.value, max(1, inc.value)

    def _read_double(self, key: str) -> tuple[float, float, float]:
        value = c_double(0)
        _ok(self.cam.IMV_GetDoubleFeatureValue(key, value), f"读取 {key}")
        lo, hi = c_double(0), c_double(0)
        self.cam.IMV_GetDoubleFeatureMin(key, lo)
        self.cam.IMV_GetDoubleFeatureMax(key, hi)
        return value.value, lo.value, hi.value

    def _read_string(self, key: str) -> str:
        buf = self.defines.IMV_String()
        _ok(self.cam.IMV_GetStringFeatureValue(key, buf), f"读取 {key}")
        return _text(buf.str)

    def _read_enum(self, key: str) -> tuple[str, list[dict]]:
        """读取枚举的当前 symbol 与全部可选项。

        IMV_EnumEntryList 需要调用方提供缓冲：先取数量，再按数量分配
        IMV_EnumEntryInfo 数组，把指针和字节数填进结构体后回传。
        """
        symbol = self.defines.IMV_String()
        current = ""
        if self.cam.IMV_GetEnumFeatureSymbol(key, symbol) == IMV_OK:
            current = _text(symbol.str)

        entries: list[dict] = []
        count = c_uint(0)
        if self.cam.IMV_GetEnumFeatureEntryNum(key, count) == IMV_OK and count.value:
            buf = (self.defines.IMV_EnumEntryInfo * count.value)()
            holder = self.defines.IMV_EnumEntryList()
            holder.nEnumEntryBufferSize = sizeof(buf)
            holder.pEnumEntryInfo = cast(buf, POINTER(self.defines.IMV_EnumEntryInfo))
            if self.cam.IMV_GetEnumFeatureEntrys(key, holder) == IMV_OK:
                for i in range(count.value):
                    label = _text(buf[i].name)
                    if not label:
                        continue
                    entries.append(
                        {
                            "value": int(buf[i].value),
                            "symbol": label,
                            "label": label,
                            "selected": label == current,
                        }
                    )
        if not entries and current:
            entries = [{"value": 0, "symbol": current, "label": current, "selected": True}]
        return current, entries

    def read_param(self, key: str) -> dict:
        pdef = param_def(key)
        try:
            if not self._available(key):
                return param_payload(pdef, None, available=False, note="相机不支持该属性")
            writable = self._writable(key)

            if pdef.type == "int":
                value, lo, hi, inc = self._read_int(key)
                return param_payload(pdef, value, min=lo, max=hi, inc=inc, writable=writable)
            if pdef.type == "double":
                value, lo, hi = self._read_double(key)
                return param_payload(
                    pdef,
                    round(value, 4),
                    min=round(lo, 4),
                    max=round(hi, 4),
                    inc=0.1 if hi > lo else None,
                    writable=writable,
                )
            if pdef.type == "bool":
                flag = c_bool(False)
                _ok(self.cam.IMV_GetBoolFeatureValue(key, flag), f"读取 {key}")
                return param_payload(pdef, bool(flag.value), writable=writable)
            if pdef.type == "enum":
                current, entries = self._read_enum(key)
                return param_payload(pdef, current, options=entries, writable=writable)
            if pdef.type == "string":
                return param_payload(pdef, self._read_string(key), writable=writable)
            return param_payload(pdef, None, writable=False, note="命令属性")
        except CameraError as exc:
            return param_payload(pdef, None, available=False, note=str(exc))

    def read_all(self) -> list[dict]:
        return [self.read_param(p.key) for p in PARAM_DEFS]

    def write_param(self, key: str, value) -> None:
        pdef = param_def(key)
        if not self.opened:
            raise CameraError("相机未连接")
        if not self._available(key):
            raise CameraError(f"相机不支持属性 {key}")

        if pdef.type == "int":
            _ok(self.cam.IMV_SetIntFeatureValue(key, int(round(float(value)))), f"设置 {key}")
        elif pdef.type == "double":
            _ok(self.cam.IMV_SetDoubleFeatureValue(key, float(value)), f"设置 {key}")
        elif pdef.type == "bool":
            _ok(self.cam.IMV_SetBoolFeatureValue(key, bool(value)), f"设置 {key}")
        elif pdef.type == "enum":
            if isinstance(value, str):
                _ok(self.cam.IMV_SetEnumFeatureSymbol(key, value), f"设置 {key}={value}")
            else:
                _ok(self.cam.IMV_SetEnumFeatureValue(key, int(value)), f"设置 {key}={value}")
        elif pdef.type == "string":
            _ok(self.cam.IMV_SetStringFeatureValue(key, str(value)), f"设置 {key}")
        else:
            raise CameraError(f"参数 {key} 是命令属性，请使用执行接口")

    def execute_command(self, key: str) -> None:
        if not self.opened:
            raise CameraError("相机未连接")
        _ok(self.cam.IMV_ExecuteCommandFeature(key), f"执行 {key}")

    # ------------------------------------------------------------------ 取流
    def start_stream(self) -> None:
        if self._grabbing:
            return
        _ok(self.cam.IMV_StartGrabbing(), "开始取流")
        self._grabbing = True
        self._fps_t0 = time.time()
        self._fps_n = 0

    def stop_stream(self) -> None:
        if not self._grabbing:
            return
        self._grabbing = False
        self.cam.IMV_StopGrabbing()

    def grab_frame(self, timeout_ms: int = 1000):
        if not self.opened:
            return None
        if not self._grabbing:
            self.start_stream()

        frame = self.defines.IMV_Frame()
        ret = self.cam.IMV_GetFrame(frame, timeout_ms)
        if ret != IMV_OK:
            # 超时是常态（上层继续轮询），资源类错误上抛给取流线程
            if ret in (-102, -106):
                _ok(ret, "取帧")
            return None
        try:
            bgr = self._frame_to_bgr(frame)
        finally:
            # 手册 5.1：每帧必须释放，否则缓存占满只能取到 8 张
            self.cam.IMV_ReleaseFrame(frame)

        if bgr is None:
            self._dropped += 1
            return None

        self._frame_count += 1
        self._fps_n += 1
        elapsed = time.time() - self._fps_t0
        if elapsed >= 1.0:
            self._fps = self._fps_n / elapsed
            self._fps_t0 = time.time()
            self._fps_n = 0
        self._last_bgr = bgr
        return bgr

    def _frame_to_bgr(self, frame) -> np.ndarray | None:
        """把 IMV_Frame 转成 BGR ndarray。

        实测这台相机默认输出 BayerRG8，必须走 IMV_PixelConvert 才出彩色；
        Mono8 直读、BGR8 直拷，其余格式统一转码。
        """
        info = frame.frameInfo
        width = int(info.width)
        height = int(info.height)
        src_format = int(info.pixelFormat)
        src_len = int(info.size)
        if width <= 0 or height <= 0 or not frame.pData:
            return None

        pix = self.defines.IMV_EPixelType
        mono8 = int(pix.gvspPixelMono8)
        bgr8 = int(pix.gvspPixelBGR8)

        if src_format == mono8:
            gray = np.ctypeslib.as_array(
                cast(frame.pData, POINTER(c_ubyte)), shape=(width * height,)
            ).reshape(height, width)
            return cv2.cvtColor(gray.copy(), cv2.COLOR_GRAY2BGR)
        if src_format == bgr8:
            arr = np.ctypeslib.as_array(
                cast(frame.pData, POINTER(c_ubyte)), shape=(width * height * 3,)
            ).reshape(height, width, 3)
            return arr.copy()

        need = width * height * 3
        dst = (c_ubyte * need)()
        param = self.defines.IMV_PixelConvertParam()
        memset(byref(param), 0, sizeof(param))
        param.nWidth = width
        param.nHeight = height
        param.ePixelFormat = src_format
        param.pSrcData = cast(frame.pData, POINTER(c_ubyte))
        param.nSrcDataLen = src_len
        param.nPaddingX = int(info.paddingX)
        param.nPaddingY = int(info.paddingY)
        param.eBayerDemosaic = int(
            getattr(self.defines.IMV_EBayerDemosaic, "demosaicBilinear", 0)
        )
        param.eDstPixelFormat = bgr8
        param.pDstBuf = dst
        param.nDstBufSize = need
        if self.cam.IMV_PixelConvert(param) != IMV_OK:
            return None
        arr = np.ctypeslib.as_array(dst, shape=(need,)).reshape(height, width, 3)
        return arr.copy()

    def save_image(self, path: str) -> str:
        """优先用 SDK 的 IMV_SaveImageToFile（手册 3.6.2），失败再退回 cv2。"""
        if self._last_bgr is None:
            raise CameraError("当前没有可保存的图像")
        frame = np.ascontiguousarray(self._last_bgr)
        if frame.ndim == 2:
            frame = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)

        try:
            param = self.defines.IMV_SaveImageToFileParam()
            memset(byref(param), 0, sizeof(param))
            param.nWidth = int(frame.shape[1])
            param.nHeight = int(frame.shape[0])
            param.nPixelFormat = int(self.defines.IMV_EPixelType.gvspPixelBGR8)
            param.pSrcData = frame.ctypes.data_as(POINTER(c_ubyte))
            param.nSrcDataLen = int(frame.size)
            param.eImageType = _image_type_for(self.defines, path)
            param.pImagePath = path.encode("utf-8")
            param.nQuality = 90
            if self.cam.IMV_SaveImageToFile(param) == IMV_OK:
                return path
        except (AttributeError, OSError, ValueError):
            pass
        if not cv2.imwrite(path, frame):
            raise CameraError(f"图像写入失败：{path}")
        return path

    def stream_stats(self) -> dict:
        stats: dict = {
            "fps": round(self._fps, 1),
            "frames": self._frame_count,
            "dropped": self._dropped,
            "grabbing": self._grabbing,
        }
        try:
            info = self.defines.IMV_StreamStatisticsInfo()
            if self.cam.IMV_GetStatisticsInfo(info) == IMV_OK:
                gige = info.gigeStatisticsInfo
                stats["lost"] = int(gige.lostPacketBlock)
                stats["errors"] = int(gige.imageError)
                stats["received"] = int(gige.imageReceived)
                if gige.fps > 0:
                    stats["deviceFps"] = round(float(gige.fps), 1)
                if gige.bandwidth > 0:
                    stats["bandwidthMBps"] = round(float(gige.bandwidth), 2)
        except (AttributeError, OSError):
            pass
        return stats

    # ------------------------------------------------------------ 设备配置
    def save_config(self, path: str) -> None:
        _ok(self.cam.IMV_SaveDeviceCfg(path), "保存设备配置")

    def load_config(self, path: str) -> None:
        err_list = self.defines.IMV_ErrorList()
        _ok(self.cam.IMV_LoadDeviceCfg(path, err_list), "加载设备配置")
        failed = int(getattr(err_list, "nParamCnt", 0) or 0)
        if failed:
            raise CameraError(f"设备配置已加载，但有 {failed} 个属性未生效")

    def force_ip(self, ip: str, mask: str | None, gateway: str | None) -> None:
        _ok(
            self.cam.IMV_GIGE_ForceIpAddress(
                ip,
                (mask or ""),
                (gateway or ""),
            ),
            "设置相机 IP",
        )


def _image_type_for(defines, path: str) -> int:
    enum_cls = getattr(defines, "IMV_ESaveType", None)
    if enum_cls is None:
        return 0
    ext = os.path.splitext(path)[1].lower()
    name = {
        ".jpg": "typeImageJpeg",
        ".jpeg": "typeImageJpeg",
        ".png": "typeImagePng",
        ".tif": "typeImageTif",
        ".tiff": "typeImageTif",
    }.get(ext, "typeImageBmp")
    return int(getattr(enum_cls, name, 0))


def sdk_status() -> dict:
    """给自检与界面用的 SDK 探测结果（不连接相机）。"""
    sdk_dir = _find_sdk_dir()
    return {
        "found": sdk_dir is not None,
        "sdk_dir": sdk_dir or "",
        "runtime_dir": _runtime_dir_for(sdk_dir) if sdk_dir else "",
        "candidates": _candidate_sdk_dirs(),
    }


def enumerate_devices() -> list[DeviceInfo]:
    """枚举在线相机（GigE / USB3 / CameraLink）。"""
    imv = _import_imv()
    api, defines = imv["api"], imv["defines"]

    device_list = defines.IMV_DeviceList()
    ret = api.MvCamera.IMV_EnumDevices(
        device_list, defines.IMV_EInterfaceType.interfaceTypeAll
    )
    _ok(ret, "枚举设备")

    devices: list[DeviceInfo] = []
    for index in range(int(device_list.nDevNum)):
        try:
            item = device_list.pDevInfo[index]
        except (TypeError, ValueError):
            continue

        cam_type = int(item.nCameraType)
        if cam_type == int(getattr(defines.IMV_ECameraType, "typeGigeCamera", 0)):
            interface = "GigE"
        elif cam_type == int(getattr(defines.IMV_ECameraType, "typeU3vCamera", 1)):
            interface = "USB3"
        elif cam_type == int(getattr(defines.IMV_ECameraType, "typeCLCamera", 2)):
            interface = "CameraLink"
        else:
            interface = "Other"

        ip = ""
        mac = ""
        try:
            gige = item.DeviceSpecificInfo.gigeDeviceInfo
            ip = _text(gige.ipAddress)
            mac = _text(gige.macAddress)
        except (AttributeError, ValueError):
            pass

        key = _text(item.cameraKey) or f"huaray:{index}"
        devices.append(
            DeviceInfo(
                index=index,
                key=key,
                name=_text(item.cameraName) or _text(item.modelName) or key,
                model=_text(item.modelName),
                serial=_text(item.serialNumber),
                vendor=_text(item.vendorName),
                ip=ip or mac,
                interface=interface,
                backend="huaray",
            )
        )
    return devices

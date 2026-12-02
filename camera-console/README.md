# 相机控制台（camera-console）

一个浏览器端的工业相机调试台：枚举设备 → 连接 → 实时预览 → 读写核心参数 → 保存图像 / 导入导出相机配置。
后端直接把《工业相机 SDK 开发手册（Python 篇）Ver1.1》里的华睿 IMV 接口映射成 REST + MJPEG，前端是零构建的原生页面。

## 快速开始

依赖装在**项目自己的环境**里，不碰系统 Python、也不借用其它项目的环境：

```powershell
cd D:\model\model\video-yolo
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r camera-console\requirements.txt

cd camera-console
..\.venv\Scripts\python.exe app.py    # 或双击 start.bat
```

浏览器打开 <http://127.0.0.1:8760>。

`start.bat` 只用项目内的 `..\.venv`，找不到或依赖不全时会直接告诉你该跑哪条命令，出错时窗口会停在 `Press any key to continue`，不会一闪而过。可传参覆盖默认值：

```bat
start.bat --port 8761          :: 换端口
start.bat --no-browser         :: 不自动打开浏览器
```

端口被占用时会明确提示，而不是静默退出。退出码含义：`0` 正常停止、
`1` 端口被占用、`2` 项目环境缺失或依赖不全。

> `start.bat` 全文必须保持纯 ASCII。cmd.exe 解析批处理时按字节计算行内偏移，
> 含中文的 `REM` / `echo` 会让偏移错位，把注释后半截当命令执行（窗口里会冒出
> `'xxx' 不是内部或外部命令`）。中文提示统一由 `app.py` 打印，脚本里只写英文。

未接相机、或未安装 IMV SDK 时，页面会自动提供一个「模拟相机 SIM-0001」：曝光 / 增益 / ROI / 触发 / 像素格式全部可调，画面为实时合成的检测图，用于先把界面和流程跑通。

## 接入真实相机

页面需要 SDK 的 Python 接口文件 `IMVApi.py` / `IMVDefines.py` 与运行库 `MVSDKmd.dll`。

SDK 安装根目录的探测顺序（找到 `Development/Samples/Python/IMV/MVSDK/IMVApi.py` 即采用）：

1. 环境变量 `IMV_SDK_DIR`（指向安装根目录或直接指向 MVSDK 目录）
2. `D:\MV Viewer`
3. `C:\Program Files\HuarayTech\MV Viewer`
4. `C:\Program Files (x86)\HuarayTech\MV Viewer`

> 本机实测：SDK 装在 **`D:\MV Viewer`**，而 `C:\Program Files\HuarayTech\MV Viewer`
> 下只有 `Documentations`（无 SDK）。所以不要把路径硬编码到 Program Files。

也可以把 SDK 的 `Development\Samples\Python\IMV` 目录整体拷到 `camera-console\vendors\IMV\`。

已跑通的设备：`REEMOON Technology RM-50GC`（GigE，SN `DH51715AAK00077`，
IP `169.254.220.31`），`2448×2048` / `BayerRG8` / 约 23–30 fps。

Python 必须为 64 位，与 `Runtime\x64\MVSDKmd.dll` 对应。加载 SDK 有三个实测坑，
`camera/huaray.py` 已处理，二次开发时注意：

- `IMVApi.py` 用相对路径加载 DLL，只认进程当前工作目录，必须先 `chdir` 到 MVSDK 目录。
- `MVSDKmd.dll` 的隐式依赖（`CLProtocol_*` → `CLSerCOM.dll`）只认 `PATH`，
  仅用 `os.add_dll_directory()` 会报 `WinError 1114`。
- `IMV_CreateHandle` 必须在 `IMV_EnumDevices` 之后调用，否则返回 `-103`。

SDK 缺失时左侧会显示具体缺哪个文件，不会静默失败；此时自动降级到模拟相机。

## 支持的功能

| 分组 | 属性 | 类型 |
| --- | --- | --- |
| 曝光 | `ExposureAuto` / `ExposureTime` | enum / double |
| 增益 | `GainAuto` / `Gain` | enum / double |
| 采集 | `AcquisitionFrameRateEnable` / `AcquisitionFrameRate` | bool / double |
| ROI | `Width` / `Height` / `OffsetX` / `OffsetY` | int |
| 触发 | `TriggerMode` / `TriggerSource` / `TriggerSoftware` | enum / 命令 |
| 图像 | `PixelFormat` / `ReverseX` / `ReverseY` | enum / bool |
| 设备 | `DeviceUserID` | string |

每个参数的取值范围（min / max / inc）与枚举项都由相机实时回读，不在前端硬编码。
相机不支持某个属性时该控件置灰并注明原因；写入后整体回读一次，ROI 之类的级联约束会同步刷新。

新增参数：在 `camera/base.py` 的 `PARAM_DEFS` 里加一条即可，前后端自动适配（`group` 决定分组，`type` 决定控件）。

## YOLO26 实时检测

预览画面可以叠加 YOLO26 检测框。检测依赖与相机调参解耦：没装 torch / ultralytics 时，
控制台照常可用，只是检测卡片置灰并说明原因。

**环境要求**：CUDA 版 torch + ultralytics ≥ 8.4（内置 YOLO26 配置）。

本项目使用**项目内独立环境** `D:\model\model\video-yolo\.venv`（Python 3.13.5、
torch 2.6.0+cu124、ultralytics 8.4.216、双 3090），不引用其它项目的环境，
避免不同项目的依赖版本互相冲突。`start.bat` 只用这个环境。

```powershell
# 环境自检（隔离 / Python / CUDA / GPU / ultralytics / 相机 SDK / YOLO26 / 推理吞吐）
..\.venv\Scripts\python.exe check_env.py
```

界面上：连接相机后，右侧「参数」面板顶部有 **YOLO26 检测** 卡片，选模型与设备、
点「开启检测」即可；停止后恢复原始画面。

命令行实时检测：

```powershell
..\.venv\Scripts\python.exe demo_detect.py --source 0
..\.venv\Scripts\python.exe demo_detect.py --source clip.mp4 --device cuda:1 --half --record out.mp4
..\.venv\Scripts\python.exe demo_detect.py --source tests/sample.jpg --save-frame out.jpg
```

模型放在 `models/`，默认 `yolo26n.pt`；把其它 `yolo26*.pt` 丢进去，界面下拉框会自动列出。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/detect` | 探测 torch/CUDA/ultralytics/YOLO26 支持、可选模型与设备 |
| POST | `/api/detect/start` | 启动检测（`model` / `device` / `conf` / `iou` / `imgsz` / `half` / `classes`） |
| POST | `/api/detect/stop` | 停止检测 |
| GET | `/api/detect/status` | 检测帧率、推理耗时、帧数、检测框与类别计数 |
| GET | `/api/stream.mjpg?detect=1` | 输出带检测框的 MJPEG 流 |

## HTTP 接口

| 方法 | 路径 | 对应 SDK |
| --- | --- | --- |
| GET | `/api/devices` | `IMV_EnumDevices` |
| POST | `/api/connect` | `IMV_CreateHandle` + `IMV_Open` |
| POST | `/api/disconnect` | `IMV_Close` + `IMV_DestroyHandle` |
| GET | `/api/status` | `IMV_GetStatisticsInfo` |
| GET | `/api/params` | `IMV_GetXxxFeatureValue` |
| PUT | `/api/params/<key>` | `IMV_SetXxxFeatureValue` / `IMV_SetEnumFeatureSymbol` |
| POST | `/api/params/<key>/exec` | `IMV_ExecuteCommandFeature` |
| GET | `/api/stream.mjpg` | `IMV_GetFrame` + `IMV_ReleaseFrame` |
| GET | `/api/snapshot` | 单帧 JPEG |
| POST | `/api/capture` | `IMV_SaveImageToFile`（失败退回 cv2） |
| POST | `/api/config/save` | `IMV_SaveDeviceCfg` |
| POST | `/api/config/load` | `IMV_LoadDeviceCfg` |
| POST | `/api/gige/force-ip` | `IMV_GIGE_ForceIpAddress` |
| GET | `/api/detect` | 检测能力探测（不改相机状态） |
| POST | `/api/detect/start` | 启动 YOLO26 检测 |
| POST | `/api/detect/stop` | 停止检测 |
| GET | `/api/detect/status` | 检测统计 |

## 结构

```
video-yolo/
├─ .venv/                  本项目独立环境（torch+CUDA / ultralytics / Flask）
└─ camera-console/
   ├─ app.py               Flask 路由
   ├─ check_env.py         环境自检 7 项（含隔离与相机 SDK 探测）
   ├─ demo_detect.py       命令行实时检测演示
   ├─ camera/
   │  ├─ base.py           参数定义 + 驱动基类
   │  ├─ huaray.py         IMV SDK 驱动（真实相机）
   │  ├─ mock_driver.py    模拟相机
   │  ├─ manager.py        连接 / 取流线程 / MJPEG 广播
   │  └─ detector.py       YOLO26 检测引擎
   ├─ models/              YOLO26 权重（默认 yolo26n.pt）
   ├─ web/                 index.html · styles.css · app.js
   ├─ captures/            截图与 .mvcfg 配置输出
   ├─ vendors/IMV/         （可选）放入 SDK 的 IMV 目录
   ├─ requirements.txt
   └─ start.bat
```

## 环境隔离

本项目所有第三方依赖只装在项目根目录的 `.venv` 内：

- `start.bat` 只用 `..\.venv\Scripts\python.exe`，不再扫描 `CONDA_PREFIX` 或其它项目的 envs 目录。
- `check_env.py` 会校验解释器与包目录确实在 `.venv` 内；用全局 Python 运行会直接 `FAIL` 并退出码 1。
- `requirements.txt` 通过 `--extra-index-url` 拉 CUDA 版 torch（PyPI 上 Windows 的 torch 是 CPU 版）。

需要重建环境时（例如换机器）：

```powershell
cd D:\model\model\video-yolo
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r camera-console\requirements.txt
.venv\Scripts\python.exe camera-console\check_env.py
```

## 实现要点

- **必须释放帧**：每次 `IMV_GetFrame` 后都在 `finally` 里调用 `IMV_ReleaseFrame`，否则缓存占满只能取到 8 张（手册 5.1）。
- **同步取帧**：走 `IMV_GetFrame` 主动取流，不与 `IMV_AttachGrabbing` 回调机制混用（两者互斥）。
- **像素格式**：BGR8 直接零拷贝读取；Mono8 转灰度三通道；其它格式走 `IMV_PixelConvert` 统一转 BGR8。
- **参数回读**：写入后整体回读，避免前端显示与相机实际值不一致。
- **GigE 改 IP**：子网掩码与网关要么都填、要么都空，否则接口直接返回错误（手册 3.2.3）。
- **检测丢帧策略**：检测慢于采集时只保留最新帧，不排队，避免画面延迟越积越大。
- **`half` 已弃用**：ultralytics 8.4 起 FP16 改用 `quantize=16`，`camera/detector.py` 按版本自动切换。

## 已知限制

- 只维护一路相机会话；多相机需扩展 `manager.py`（可参考 SDK 的 `MultiCameraGrab` 例程）。
- 未实现录像（`IMV_OpenRecord` / `IMV_InputOneFrame` / `IMV_CloseRecord`）。
- 未实现图像翻转/旋转（`IMV_FlipImage` / `IMV_RotateImage`）；相机端 `ReverseX` / `ReverseY` 已支持。
- 未注册事件回调（断线、参数更新、消息通道）。
- 检测结果只在界面上展示，未落库、未做告警；换模型需重启检测。

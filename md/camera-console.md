# 相机控制台（camera-console）

基于《工业相机 SDK 开发手册（Python 篇）Ver1.1》实现的浏览器端工业相机调试台。
位置：[camera-console/](../camera-console)，文档：[README](../camera-console/README.md)。

## 功能

- 设备枚举（GigE / USB3 / CameraLink）与连接、断开
- MJPEG 实时预览，顶部显示 FPS / 分辨率 / 帧数 / 丢帧
- 参数读写：曝光、增益、帧率、ROI、触发、像素格式、镜像、设备用户名
- 可视化框选 ROI：在预览画面上拖动框选，一次性写入 Width/Height/OffsetX/OffsetY，
  支持步长对齐、级联范围校正与「重置全幅」
- 软触发执行（`TriggerSoftware` 命令属性）
- 保存单帧（`IMV_SaveImageToFile`，失败退回 cv2）
- **定时拍照**：可设置多少 ms 触发一次、可设置保存路径（默认 `captures/`），
  与 ROI 联动（拍照状态实时显示当前 ROI，拍摄的是 ROI 画面）
- **录像**：启动/停止按钮，可设置多少分钟保存一段视频，默认保存到 `records/`，
  按「起始日期-截止日期」命名（`起始_yyyyMMdd_HHMMSS-结束_yyyyMMdd_HHMMSS.mp4`）
- 导出 / 导入设备配置（`IMV_SaveDeviceCfg` / `IMV_LoadDeviceCfg`）
- GigE 改 IP（`IMV_GIGE_ForceIpAddress`）
- YOLO26 实时检测：在预览画面上叠加检测框，可切换模型 / GPU / 置信度 / 输入尺寸 / FP16。
  模型下拉自动列出 `models/` 下所有 `.pt`，含**实例分割模型 `yolo26n-seg.pt`**（`plot()` 直接绘制 mask）；
  支持**导入自定义 `.pt` 模型**（上传后保存到 `models/` 并自动选中，校验格式与可加载性）
- **目标追踪**：在检测基础上跨帧关联目标 ID，稳定编号同一目标，画面叠加 ID 标签。
  支持 ByteTrack / BoT-SORT 两种 tracker，运行中可随时切换或关闭（无需重启检测）。
- **卡尔曼方向预测**：追踪开启后，用匀速模型卡尔曼滤波器估计每个目标的运动速度向量，
  在画面绘制黄色方向箭头，检测结果附加 `velocity` / `speed` / `direction` 字段。
- **类别过滤**：按类别过滤检测与追踪目标（`classes` 参数），模型下拉选择后自动加载类别列表，
  可只检测/追踪指定类别（如 person），运行中切换无需重启。
- 检测结果后处理（**实时流模式**，作用于分割 mask，需先开启分割检测，运行时不暂停画面）：
  - **漫水填充**：填充每个分割 mask 内部的空洞，输出空洞数
  - **分水岭**：距离变换 + 分水岭，分离粘连的 mask 区域，输出区域数
  - **中间区域选择**：对每个 mask 包围框取中心比例区域（比例可调），输出矩形坐标
  - **内接最大圆**：对每个 mask 求最大内接圆，输出圆心坐标与半径
  - 每个算子都在检测推理循环内执行（与检测同线程），天然实时；比例改动即时生效
- SDK 缺失或无相机时自动启用模拟相机，界面与流程可完整跑通

真实相机已接通过（见下方「接入真实相机」）：连接后 17 个参数全部可读，
实时预览约 23–30 fps；叠加 YOLO26 检测后稳定在 24–26 fps、单帧推理 4.5–7.3 ms（FP16）。

## 运行

依赖装在项目内独立环境 `D:\model\model\video-yolo\.venv`，不污染系统 Python、也不借用其它项目的环境。

```powershell
cd D:\model\model\video-yolo
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r camera-console\requirements.txt

cd camera-console
..\.venv\Scripts\python.exe app.py    # 或 start.bat
```

访问 <http://127.0.0.1:8760>。可用 `--host` / `--port` / `--debug` / `--no-browser` 覆盖默认监听与启动行为；
默认端口也可用环境变量 `CAMERA_CONSOLE_PORT` 指定。

`start.bat` 只使用项目内的 `..\.venv\Scripts\python.exe`：找不到环境或依赖不全时，
直接打印应该执行的安装命令；失败时窗口停在 `Press any key to continue`，不会一闪而过。常用参数：

```bat
start.bat --port 8761      :: 显式指定端口（默认 8760）
start.bat --no-browser     :: 不自动打开浏览器
```

### 端口自动处理

启动时端口被占用不再直接报错退出，而是用 `psutil` 自动识别占用来源并分别处理：

- 被**本项目遗留的上一个服务**占用（用项目 `.venv` 的 `python.exe` 跑的 `app.py`，
  且工作目录/命令行指向本项目）→ 自动结束该进程树，等端口释放后**原地重启**；
- 被**其他程序**占用 → 不杀占用者，自动从 `port+1` 起探测空闲端口并**切换端口启动**。

端口探测用 `connect_ex` 真实连接（避免 Windows `SO_REUSEADDR` 下 `bind` 探活失效）。
识别"是否本项目遗留"时用 `cmdline[0]` 判断解释器——因为 venv 的 `python.exe` 是
Anaconda python 的副本，`proc.exe()` 会返回底层 `anaconda\python.exe` 导致误判。

退出码：`0` 正常停止、`1` 启动失败（真正的 OSError，端口占用已自动处理）、
`2` 项目环境缺失或依赖不全。

### 控制台窗口行为

服务跑在这个控制台窗口里，**窗口关掉就等于停服务**。浏览器启动后会抢焦点，
很容易把控制台完全盖住，让人误以为"启动成功后窗口自己关闭了"。所以：

- 窗口标题实时反映状态：`相机控制台 - 运行中 - http://127.0.0.1:8760`。
  若标题变成 `已停止` / `启动失败`，说明服务真的退出了，不是被浏览器遮住。
- 自动打开浏览器后，`app.py` 会调 `FlashWindowEx` 闪烁任务栏图标，把注意力拉回控制台。
- 服务退出后脚本执行 `pause`，窗口停在 `Press any key to continue`，不会一闪而过。
- 用 `--no-browser` 启动则不闪任务栏（标题仍照常设置）。

> **`start.bat` 必须保持纯 ASCII。** cmd.exe 按字节计算行内偏移，批处理里出现中文
> `REM` / `echo` 会让偏移错位，把注释后半截当成命令执行，窗口里因此多出一行
> `'xxx' 不是内部或外部命令`。所以脚本只写英文提示，中文由 `app.py` 打印。

## 接入真实相机

实测环境（2026-11-21，已跑通）：

| 项 | 值 |
| --- | --- |
| 相机 | `REEMOON Technology RM-50GC`，GigE，SN `DH51715AAK00077` |
| 相机 IP | `169.254.220.31`（link-local），MAC `30:2f:ac:04:df:05` |
| 主机网卡 | 「以太网 29」`169.254.220.96/16`，同网段可直接 ping 通 |
| SDK 位置 | `D:\MV Viewer\Development\Samples\Python\IMV\MVSDK` |
| 运行库 | `D:\MV Viewer\Runtime\x64`（`MVSDKmd.dll` + GenICam 系列） |
| 分辨率 / 格式 | `2448×2048`，默认 `BayerRG8`，约 23–30 fps |

SDK 安装根目录由 `IMV_SDK_DIR` 指定；未设置时按 `D:\MV Viewer` →
`C:\Program Files\HuarayTech\MV Viewer` → x86 版本依次探测。
注意 `C:\Program Files\HuarayTech\MV Viewer` 下**只有文档、没有 SDK**，
不要把路径硬编码到那里。

加载 SDK 有三条实测得到的硬性约束（`camera/huaray.py` 已全部处理）：

1. **`IMVApi.py` 用相对路径加载 DLL**（`../../../../../Runtime/x64/MVSDKmd.dll`），
   只认进程当前工作目录，必须先 `chdir` 到 MVSDK 目录。
2. **`MVSDKmd.dll` 的隐式依赖只认 `PATH`**：它依赖同目录的
   `CLProtocol_MD_VC120_v3_0.dll`，后者还要找 `CLSerCOM.dll`；
   仅用 `os.add_dll_directory()` 会报 `WinError 1114`，必须把
   `Runtime\x64` 加进 `os.environ["PATH"]`。
3. **`IMV_CreateHandle` 必须在 `IMV_EnumDevices` 之后调用**，
   否则返回 `-103`（`IMV_INVALID_PARAM`）；索引按值取地址传 `void*`。

另外两个取流相关的坑：

- **`PixelFormat` / `Width` / `Height` / `OffsetX` / `OffsetY` 在取流中不可写**，
  写入返回 `-111`（`IMV_INVALID_ACCESS`）。[camera/manager.py](../camera-console/camera/manager.py)
  对这些参数做「停流 → 写入 → 恢复取流」，单次写入约 0.13 s。
- 读 double 属性要配 `IMV_GetDoubleFeatureMin/Max`，
  不要用 Int 的接口去读（会错误地得到 `[0,0]`）。

### 网段自动匹配（-107 自动处理）

GigE 相机连接时若报 `-107（设备与主机 IP 网段不匹配）`，驱动会自动把设备
**临时 IP** 改到主机网段再打开，无需手动改网卡：

- 采用官方 `ForceIp.py` 示例同款逻辑（在 `IMV_Open` 之前改 IP）：以主机网卡
  IP 为模板，前三段不变、末段选一个未被本机占用的值作为设备新临时 IP，
  用主机网卡的掩码/网关下发 `IMV_GIGE_ForceIpAddress`，再 `IMV_Open`。
- **自动匹配成功后自动持久化**：`IMV_Open` 成功后写
  `GevCurrentIPConfigurationPersistentIP=True` + `GevPersistentIPAddress` /
  `GevPersistentSubnetMask` / `GevPersistentDefaultGateway`（官方示例同款），
  掉电后仍保持新 IP。持久化失败不阻断连接，只记录到 `autoIpError`。
- `describe()` 返回 `hostIp`/`hostMask`/`hostGateway`（主机网卡）与设备 `ip`/`mask`/
  `ipConfig`；自动匹配成功后 `autoIp` 字段带新 IP，前端会 toast「已自动匹配设备 IP」。
- 实测（2026-12-01）：设备 `169.254.220.1`、主机 `169.254.220.96/16`，
  自动匹配为 `169.254.220.1` 后正常出流（约 24 fps）。
- 关键坑：`IMVApi.py` 的 `IMV_GIGE_ForceIpAddress` 已在封装里对参数 `.encode('ascii')`，
  调用方**必须传 str 而不是 bytes**，否则报 `'bytes' object has no attribute 'encode'`
  （本仓库原来 `force_ip` 也踩了这个坑，已一并修正）。

不确定 SDK 是否就绪时先探测一次：

```powershell
.venv\Scripts\python.exe check_env.py --quick   # 看第 5 项「工业相机 SDK」
```

它会打印 SDK 目录、运行库目录与枚举到的相机（含 SN / IP / 接口类型）。

## 关键实现

| 位置 | 说明 |
| --- | --- |
| [camera/base.py](../camera-console/camera/base.py) | `PARAM_DEFS` 参数清单 + 驱动基类；新增参数只需加一条定义 |
| [camera/huaray.py](../camera-console/camera/huaray.py) | IMV SDK 驱动：枚举、连接、属性读写、取帧与像素转换、保存、配置、改 IP；`sdk_status()` 供自检使用 |
| [camera/mock_driver.py](../camera-console/camera/mock_driver.py) | 模拟相机：合成画面 + 参数语义一致的本地实现 |
| [camera/manager.py](../camera-console/camera/manager.py) | 会话管理、取流线程、最新帧广播（MJPEG / 快照共用）；帧投递给检测线程；`STREAM_LOCKED_PARAMS` 负责停流写参；定时拍照线程、录像（分段 mp4 写入）与 ROI 缓存 |
| [camera/detector.py](../camera-console/camera/detector.py) | YOLO26 检测引擎：独立线程、只保留最新帧、输出标注 JPEG；`.pt` 模型直接加载，`task=segment` 时 `plot()` 绘制 mask；追踪模式用 `model.track(persist=True)` 关联稳定 ID；卡尔曼预测与类别过滤 |
| [camera/kalman_tracker.py](../camera-console/camera/kalman_tracker.py) | 单目标匀速模型卡尔曼滤波器（状态 `[x,y,vx,vy]`），估计运动速度与方向 |
| [camera/postprocess.py](../camera-console/camera/postprocess.py) | 检测结果后处理算子（漫水填充 / 分水岭 / 中间区域 / 内接最大圆），作用于分割 mask；`run()` 内做降采样长边 1280 与坐标还原 |
| [app.py](../camera-console/app.py) | Flask 路由，REST + MJPEG + `/api/postprocess`（单帧）+ `/api/postprocess/{start,stop,update,status}`（实时）+ `/api/capture{,/settings,/start,/stop,/status}`（定时拍照）+ `/api/record{,/settings,/start,/stop,/status}`（录像） |
| [web/app.js](../camera-console/web/app.js) | 前端逻辑；`applySession()` 统一装配「新连接」与「接管已有会话」，`boot()` 在服务端已连着相机时走接管分支 |
| [web/](../camera-console/web) | 原生 HTML/CSS/JS，零构建 |
| [check_env.py](../camera-console/check_env.py) | 环境自检（7 项）：解释器 / 环境隔离 / torch+CUDA / ultralytics / **相机 SDK** / 模型 / 推理吞吐 |
| [demo_detect.py](../camera-console/demo_detect.py) | 命令行实时检测演示（摄像头 / 视频 / 图片，可录制 mp4） |

要点：

- 每帧 `IMV_GetFrame` 后必须 `IMV_ReleaseFrame`，否则缓存占满只能取到 8 张（手册 5.1）。
- 只用同步取帧 `IMV_GetFrame`，不与 `IMV_AttachGrabbing` 回调机制混用（两者互斥）。
- 非 BGR8 / Mono8 的帧（Bayer 等）走 `IMV_PixelConvert` 转 BGR8；
  实测 BayerRG8 → BGR8 双线性去马赛克耗时 1.6–3.7 ms。
- 帧数据在 `frame.pData` 上（`frameHandle` 是不透明句柄），
  不要写成 `frame.frameHandle.pData`。
- 参数写入后整体回读，ROI 之类的级联约束同步刷新
  （例：`Width=1024` 后 `OffsetX` 上限由 0 变为 1424）。
- **可视化框选 ROI**：见 `camera/manager.py` 的 `set_roi` / `reset_roi` / `_sensor_size`
  与 `web/app.js` 的框选逻辑。ROI 是 Width/Height/OffsetX/OffsetY 四个独立 feature，
  取流中均不可写，需停流后按「offset 归零 → 尺寸 → offset」顺序写入再恢复取流。
  **关键坑**：华睿相机 `Width.max` 随 `OffsetX` 动态变化（`Width.max = 全幅 - OffsetX`），
  重置全幅时若在 offset 非零时读 `Width.max` 会把全幅错判成缩水值（如 2348×1948），
  必须用「当前 max + 当前 offset」推算真实全幅，或先把 offset 归零再读。
  步长（本机 RM-50GC 为 4）由后端对齐。
- **定时拍照与 ROI 联动**：`CameraManager` 缓存当前 ROI（`_roi`），连接、`set_roi`、
  `reset_roi`、`write_param`（Width/Height/OffsetX/OffsetY 任一变化）都会刷新它；
  `capture()` 保存 `IMV_SaveImageToFile` 的当前帧（本来就是 ROI 画面），返回的
  `roi` 字段与 `/api/capture/status` 里的 `roi` 都是这个缓存，前端拍照面板据此
  实时显示「ROI WxH @(x,y)」。定时拍照在独立线程跑，按 `intervalMs` 固定周期触发，
  分片睡眠以便及时响应停止；间隔下限 50 ms，断开连接时自动停止并复位计数与路径。
- **录像（分段 mp4）**：`CameraManager.record_start(segment_minutes)` / `record_stop()` 控制；
  取流线程每帧调用 `_record_frame()`，把当前 ROI 帧写入 `cv2.VideoWriter`（`mp4v`）。
  **时间戳驱动、固定输出帧率**（`RECORD_OUT_FPS = 25`）：不追相机帧率，而是每 1/25 秒
  写一帧——相机帧快了自然跳帧、慢了用上一帧补上，保证「写入帧数 = 经过时间 × 25」，
  视频时长严格等于真实时间，相机帧率实时波动也不会快进/缩水。
  到分段时长时收尾当前段、下一拍自动开新段，实现「x 分钟保存一段」。
  **命名**：写入阶段用 `起始时间_recording.mp4`，收尾后改名为
  `起始_yyyyMMdd_HHMMSS-结束_yyyyMMdd_HHMMSS.mp4`（起止都是实际墙钟时间）。
  **关键坑**：`cv2.VideoWriter` 按**扩展名**选后端，`.tmp` 会被当成图片序列写出空文件
  （`moov atom not found`），必须全程用 `.mp4` 扩展名，收尾时再 `os.replace` 改名。
  写入尺寸取自首帧（`frame.shape`），与 ROI 尺寸一致；断开连接时自动停止并复位。
- GigE 改 IP 时掩码与网关必须同时填写或同时留空（手册 3.2.3）。
- **检测结果后处理（实时）**：见 `camera/postprocess.py` 的 `flood_fill` / `watershed` / `center_region` /
  `inscribed_circle` 与 `run()`，前端 `web/app.js` 的 `startPostprocess` / `stopPostprocess` /
  `updatePostprocessParams`。
  **后处理作用在模型识别结果（分割 mask）之上**，而不是原始画面——四个算子都以
  `DetectionEngine` 从分割推理结果提取的 binary mask（`_extract_masks`）为输入。
  **与检测同线程**：后处理在 `DetectionEngine._loop` 内、推理之后立即执行，
  因此天然与检测同步、实时，不会像独立线程那样多出一帧延迟，
  也不会像单帧覆盖层那样一点就暂停画面。
  结果经 `/api/stream.mjpg?post=1` 叠加在预览上。
  **前置条件**：后处理需要分割模型（`yolo26n-seg.pt`，`task=segment`）；用检测模型
  （无 mask）启动后处理会报错提示。`center` 的比例通过 `POST /api/postprocess/update` 热更新。
  **关键坑**：全幅（2448×2048）下 CPU 算子很慢（分水岭 500ms+），无法实时，
  因此 `run()` 先把 mask 降采样到长边 1280（分水岭降至 ~180ms），再放大回原图叠加；
  坐标类元数据（rect/circles 的 center/radius）按 scale 还原，否则标注位置会偏移。
- 页面加载时若服务端**已连着相机**（关窗失败或直接刷新页面），必须走「接管已有会话」，
  不能走 `connectDevice`——它会被 `state.connectedKey` 守卫拦掉，
  结果是没有画面、没有参数、状态一直停在「未连接」。
  两种情况统一由 `applySession()` 装配界面。
  另注：headless 截图看不出 MJPEG 画面属正常现象，判断是否有画面应查
  `img#live` 的 `src` 与 `naturalWidth`。

- **预览画面被占位符盖住**：`.view-placeholder` 用 `display:flex` 显式声明显示方式，
  其优先级高于浏览器默认的 `[hidden]{display:none}`，导致 JS 设 `hidden=true` 后占位符
  仍可见，用不透明背景（`--bg-inset`）把实时画面完全盖住——表现就是「提示连接成功，
  但画面区是纯色/无画面」。修复：在 `styles.css` 顶部加全局兜底
  `[hidden]{display:none!important;}`，使所有靠 `hidden` 属性隐藏的元素真正隐藏。
  排查时用 CDP 读 `getComputedStyle(el).display`：若 `hidden=true` 但 `display=flex`，
  即为此类覆盖问题。

## YOLO26 实时检测环境

控制台本身只依赖 Flask / OpenCV / NumPy；**检测功能额外需要 CUDA 版 torch + ultralytics**，
且 ultralytics 需 8.4 及以上才内置 YOLO26 配置。

依赖全部装在**项目内独立环境** `D:\model\model\video-yolo\.venv`，不引用其它项目的环境
（例如 `yolov8-gpu`），避免不同项目的依赖版本互相冲突。

| 项目 | 版本 / 状态 |
| --- | --- |
| 环境位置 | `D:\model\model\video-yolo\.venv`（`include-system-site-packages = false`） |
| Python | 3.13.5 (64-bit)，由 `D:\anaconda\python.exe` 创建 |
| torch | 2.6.0+cu124（CUDA 可用） |
| torchvision | 0.21.0+cu124 |
| ultralytics | 8.4.216（内置 `cfg/models/26/`，9 个 YOLO26 配置） |
| numpy / opencv | 2.5.4 / 5.1.0 |
| Flask | 3.1.3 |
| GPU | RTX 3090 Ti (24GB) + RTX 3090 (24GB) |

首次创建（换机器或重建时）：

```powershell
cd D:\model\model\video-yolo
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r camera-console\requirements.txt
```

`requirements.txt` 里用 `--extra-index-url https://download.pytorch.org/whl/cu124` 拉 CUDA 版 torch，
因为 PyPI 上 Windows 的 torch 是 CPU 版（`+cpu`）。

自检：

```powershell
cd D:\model\model\video-yolo\camera-console
..\.venv\Scripts\python.exe check_env.py
```

自检会先校验**环境隔离**：解释器与包目录必须都在项目 `.venv` 内，
用全局解释器（如 `D:\anaconda\python.exe`）运行会直接 `[FAIL]` 并返回退出码 1。

实测输出：2 块 GPU、FP16 下 1280×720 / imgsz=640 **约 130–186 FPS**（首帧含 CUDA 预热约 0.4 s）。

模型放在 `camera-console/models/`，默认 `yolo26n.pt`（5.3 MB，COCO 80 类）。
其它规格可自行下载同名权重（`yolo26s.pt` / `yolo26m.pt` / `yolo26l.pt` / `yolo26x.pt`）后放入该目录，
界面下拉框会自动列出 `models/*.pt`。

**实例分割模型** `yolo26n-seg.pt`（6.4 MB）也已放入 `models/`，检测引擎直接加载
（`task=segment`，`plot()` 自动绘制 mask），在下拉框里与检测模型并列选择即可。

**导入自定义模型**：界面模型下拉框旁有「导入」按钮，可上传自己训练的 `.pt` 模型
（点击后选择本地文件，保存到 `models/` 并在下拉框自动选中）。导入时会做三项校验：
只接受 `.pt` 后缀、限制 2GB、用 ultralytics 试加载（失败则回滚，不留下坏文件）。
成功后可像内置模型一样切换检测、读取类别名、做类别过滤。

### 界面里怎么用

连接相机后，右侧「参数」面板顶部的 **YOLO26 检测** 卡片：

1. 选模型与设备（`cuda:0` / `cuda:1` / `cpu`），必要时改置信度与输入尺寸
2. FP16 半精度默认开启（仅 GPU 生效）
3. 点「开启检测」→ 画面切换为带框版本，卡片显示推理耗时 / 检测帧率 / 已处理帧数与各类别计数
4. 勾选「目标追踪」→ 画面叠加稳定 ID 标签，卡片 badge 显示「追踪中」，可切换 ByteTrack / BoT-SORT
5. 再点「停止检测」恢复原始画面

检测依赖缺失或 ultralytics 版本过低时，卡片会显示具体原因并置灰按钮，不影响相机调参。

### 命令行验证

```powershell
# 自检环境（含隔离检查）
..\.venv\Scripts\python.exe check_env.py

# 摄像头实时检测（按 q 退出）
..\.venv\Scripts\python.exe demo_detect.py --source 0

# 视频文件 + 第二块 GPU + FP16 + 录制
..\.venv\Scripts\python.exe demo_detect.py --source clip.mp4 --device cuda:1 --half --record out.mp4

# 单帧出图（无摄像头时验证链路）
..\.venv\Scripts\python.exe demo_detect.py --source tests/sample.jpg --save-frame out.jpg
```

### 检测相关接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/detect` | 检测能力探测：torch/CUDA/ultralytics/YOLO26 支持、可选模型与设备、当前状态 |
| POST | `/api/detect/start` | 启动检测，body：`model` / `device` / `conf` / `iou` / `imgsz` / `half` / `classes` / `track` / `tracker` / `predict` |
| POST | `/api/detect/stop` | 停止检测 |
| POST | `/api/detect/track` | 运行中切换追踪，body：`track`（bool）/ `tracker`（`bytetrack.yaml` / `botsort.yaml`），无需重启检测 |
| POST | `/api/detect/predict` | 运行中切换卡尔曼方向预测，body：`predict`（bool），无需重启检测 |
| POST | `/api/detect/classes` | 运行中切换类别过滤，body：`classes`（类别 id 列表，空 = 不过滤），无需重启检测 |
| GET | `/api/detect/class-names` | 读取模型类别名，query：`model`（模型路径），返回 `[{id,name}]` |
| POST | `/api/detect/import` | 导入自定义 `.pt` 模型（multipart/form-data，字段名 `model`），保存到 `models/` 并返回模型信息 |
| GET | `/api/detect/status` | 检测帧率、推理耗时、帧数、检测框（含 `trackId` / `velocity` / `speed` / `direction`）、类别计数、追踪/预测状态 |
| GET | `/api/stream.mjpg?detect=1` | 输出带检测框（追踪开启时带 ID，预测开启时带方向箭头）的 MJPEG 流（未出结果前退回原始帧） |

`/api/status` 的 `detect` 字段也会带上检测状态，前端每秒轮询一次即可同步。

### 实现要点

- **独立线程 + 只保留最新帧**：检测慢于采集时丢弃中间帧，避免延迟越积越大（不是排队）。
- **惰性导入**：`torch` / `ultralytics` 只在启动检测时导入，未装检测依赖时控制台照常可用。
- **`half` 已弃用**：ultralytics 8.4 起改用 `quantize=16` 表示 FP16，代码按版本自动切换。
- **追踪 = 检测 + 跨帧 ID 关联**：启用后 `_loop` 用 `model.track(persist=True)` 替代 `predict`，
  ByteTrack 自动关联同一目标并分配稳定 ID，`plot()` 直接叠加 ID 标签；`lap` 库由 ultralytics 自动补装。
- **重识别（ReID）复用丢失目标 ID**：[camera/reid.py](../camera-console/camera/reid.py) 维护「近期丢失目标池」，
  当 ByteTrack 因目标短暂丢失（遮挡/漏检）后重出现而分配新 ID 时，按「类别一致 + 位置邻近」匹配旧目标并复用旧 ID，
  解决"丢失后再出现 ID 变了"的问题。关键实现：必须在 `result.plot()` **之前**改写 ID，且因 `model.track()`
  返回的是 inference tensor（不能原地改），需 `data.clone()` 后整体替换 `boxes.data` 的 track_id 列（第 4 列）。
- **运行中可切换追踪**：`set_track()` 只改开关/tracker，不重启检测线程。
- **卡尔曼方向预测**：[camera/kalman_tracker.py](../camera-console/camera/kalman_tracker.py) 实现匀速模型卡尔曼滤波器
  （状态 `[x, y, vx, vy]`，观测中心点），每个 `trackId` 维护一个滤波器；`_draw_motion_arrows()` 按速度在框中心画箭头，
  箭头长度随速度缩放（20–60px）。方向角 `direction` 以度计，0° 向右、逆时针增加。
  注意：箭头必须在 `cv2.imencode` **之前**绘制，否则输出 JPEG 不含箭头（曾出现此 bug）。
- **类别过滤**：`classes` 参数传给 ultralytics（`predict`/`track` 均支持），运行中由 `set_classes()` 切换；
  类别名通过 `load_class_names()` 带缓存读取，前端切换模型时自动刷新下拉框。
- **断开相机即停检测**：`disconnect()` 会先停检测线程，避免线程残留。
- **单帧失败不杀流**：推理异常只记录到 `error` 并继续下一帧。

## 未实现

录像（`IMV_OpenRecord` 系列）、图像翻转/旋转（`IMV_FlipImage` / `IMV_RotateImage`）、
事件回调（断线 / 参数更新 / 消息通道）、多相机并行会话、检测结果的结构化落库与告警。

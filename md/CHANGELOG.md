# 改动日志

## 2026-12-02

### 修复：录像时长缩水 + 画面快进（改为时间戳驱动写帧）

录像 `cv2.VideoWriter` 的 fps 原写死 25.0，相机实际取流帧率不足 25 时，
「写入帧数 ÷ 真实时间」与文件声明 25fps 不一致，导致视频时长缩水、播放快进。
初版改成「取相机实测帧率」仍不能根治——相机帧率实时波动，固定值永远追不上。

最终改为**时间戳驱动、固定输出帧率**（`RECORD_OUT_FPS = 25`）：

- `camera/manager.py`：`_record_frame()` 不再「来一帧写一帧」，而是按 1/25 秒节拍
  写帧——相机帧快了自然跳帧、慢了用上一帧补上；写入帧数恒等于「经过时间 × 25」，
  视频时长严格等于真实时间，帧率如何波动都不会快进/缩水。
  `record_start()` 初始化时间戳基准与上一帧缓存；`_open_record_segment()` 固定用
  `RECORD_OUT_FPS` 创建 writer（不再写死 25 也不追相机帧率）。
- `md/camera-console.md`：录像说明改为「时间戳驱动、固定输出帧率」。

验证：mock 相机 25fps 录 2.2s → 54 帧 @25fps = 2.16s（吻合）；把相机压到 10fps
录 3s → 74 帧 @25fps = 2.96s（补帧保时长），两种情况下时长均与真实时间一致。

## 2026-12-01

### 新增：连接时自动匹配网段（-107 自动处理）

GigE 相机连接报 `-107（设备与主机 IP 网段不匹配）` 时，驱动自动把设备临时 IP
改到主机网段再打开，无需手动改网卡：

- `camera/huaray.py`：新增 IP 工具 `_ip_to_int` / `_int_to_ip` / `_same_subnet` 与
  `_host_addresses`（psutil + getaddrinfo 拿本机 IPv4，含 169.254 link-local）；
  `HuarayDriver.open()` 打开前对 GigE 设备探测网段，不匹配则 `_auto_match_ip_before_open()`
  以主机网卡 IP 为模板改临时 IP（官方 ForceIp 示例逻辑）再 `IMV_Open`；`describe()`
  返回 `hostIp`/`hostMask`/`hostGateway`/`ipConfig`，成功后带 `autoIp`。
- **自动匹配成功后自动持久化**：新增 `_persist_ip()`，`IMV_Open` 成功后写
  `GevCurrentIPConfigurationPersistentIP=True` + `GevPersistentIPAddress` /
  `GevPersistentSubnetMask` / `GevPersistentDefaultGateway`，掉电不丢；
  持久化失败不阻断连接，只记录到 `autoIpError`。
- **修正既有 bug**：`IMV_GIGE_ForceIpAddress` 封装内部已 `.encode('ascii')`，
  原 `force_ip` 传 bytes 会报 `'bytes' object has no attribute 'encode'`，
  已改为传 str（自动匹配与「修改 IP」按钮共用同一修正）。
- 前端 `connectDevice`：连接返回 `autoIp` 时 toast「已自动匹配设备 IP」。
- 文档更新 `md/camera-console.md` 增补「网段自动匹配」小节。

验证：本机真机实测（设备 169.254.220.1、主机 169.254.220.96/16）自动匹配后
正常出流约 24 fps；IP 工具函数、重枚举、disconnect 均通过。

## 2026-12-01

### 新增：录像功能（启动/停止按钮、可设分段时长、起止日期命名）

在「定时拍照」面板下方新增「录像」面板：

- **启动 / 停止按钮**：点击开始录像、再点停止；录像状态条实时显示「录像中/未录像」、
  已存段数、最近文件。
- **可设 x 分钟保存一段**：输入分段时长（分钟，下限 > 0），到点自动收尾当前段、
  下一帧开新段，实现「每 x 分钟一段」。
- **保存路径可设**：留空默认 `camera-console/records/`，路径不存在自动创建。
- **起止日期命名**：每段视频命名 `起始_yyyyMMdd_HHMMSS-结束_yyyyMMdd_HHMMSS.mp4`
  （起止为实际墙钟时间）。

后端：

- `camera/manager.py`：新增录像状态字段与 `set_record_dir` / `record_status` /
  `record_start` / `record_stop` / `_record_frame` / `_open_record_segment` /
  `_close_record_segment`；取流线程 `_grab_loop` 每帧调 `_record_frame` 写 `cv2.VideoWriter`
  （`mp4v` + 25fps，尺寸取首帧即 ROI 尺寸）。断开连接时自动停止并复位。
- `app.py`：新增 `POST /api/record/settings`、`POST /api/record/start`、
  `POST /api/record/stop`、`GET /api/record/status`，以及 `GET /api/records/<name>`
  下载录制文件。

前端（`index.html` / `app.js` / `styles.css`）：复用拍照面板的 `.cap-panel` 样式，
  新增录像面板（分段时长输入、路径输入、开始/停止按钮、状态条）；
  `state.record` + `renderRecordStatus` / `fetchRecordStatus` / `applyRecordSettings` /
  `toggleRecording` / `bindRecordEvents`；`pollStatus` 与 `applySession` 后拉取录像状态。

验证：Python/JS 语法通过；mock 驱动下录像 1s 分段 2.2s 内产出 2 段、
  命名 `起始-结束.mp4`、`cv2.VideoCapture` 可正常打开（1280×720、35 帧）；
  分段滚动、停止、REST 端点 smoke 均通过。

> 关键坑：`cv2.VideoWriter` 按扩展名选后端，`.tmp` 扩展名会被当成图片序列写出空文件，
> 必须全程用 `.mp4` 扩展名，收尾时再 `os.replace` 改名。

## 2026-11-25

### 新增：定时拍照功能（间隔可设、路径可设、与 ROI 联动）

在图像预览下方新增「定时拍照」面板，支持：

- **间隔可设**：输入多少 ms 触发一次拍照（下限 50 ms），点击「开始拍照」后按固定周期
  自动保存，运行中可改间隔即时生效。
- **保存路径可设**：输入框填写目录绝对路径，留空则用默认 `camera-console/captures/`；
  路径不存在会自动创建。
- **与 ROI 联动**：面板实时显示当前 ROI（`ROI WxH @(x,y)`）；`CameraManager` 缓存 ROI，
  连接 / 框选 / 重置 / 写 Width/Height/OffsetX/OffsetY 都会刷新，单帧保存与定时拍照
  返回的 `roi` 字段、以及状态接口里的 `roi` 都来自该缓存，保证拍摄的就是当前 ROI 画面。

后端：

- `camera/manager.py`：新增 `_roi` 缓存与 `_roi_from_params()`；`set_roi` / `reset_roi` /
  `write_param`（STREAM_LOCKED_PARAMS）回写缓存；`capture()` 改为返回 `{path,name,roi}`；
  新增 `set_capture_dir` / `auto_capture_start` / `auto_capture_stop` / `auto_capture_status`
  与定时拍照线程 `_auto_capture_loop`（分片睡眠可及时停止，落后超周期时跳帧对齐）。
  断开连接时停止定时拍照并复位计数/路径/ROI。
- `app.py`：新增 `POST /api/capture/settings`、`POST /api/capture/start`、
  `POST /api/capture/stop`、`GET /api/capture/status`；`POST /api/capture` 返回结构扩展
  为 `{ok, path, name, roi}`（兼容原 `path`/`name` 字段）。

前端（`index.html` / `app.js` / `styles.css`）：

- 预览工具栏下方新增「定时拍照」面板：间隔输入（ms）、保存路径输入、开始/停止按钮、
  状态条（已拍张数、当前目录、上次文件）。
- `state.capture` 状态 + `renderCaptureStatus` / `renderCaptureRoi` / `toggleAutoCapture` /
  `applyCaptureSettings` / `fetchCaptureStatus`；`pollStatus` 与 `applySession` 后拉取拍照状态。
- ROI 框选 / 重置后即时调用 `renderCaptureRoi` 更新面板；断开连接时复位面板。

验证：Python/JS 语法通过；mock 驱动下 100ms 间隔 350ms 内拍 4 张、停止后计数不变；
`set_roi(100,50,640,480)` 后 `capture()['roi']` 与状态接口 `roi` 均返回
`{x:100,y:50,width:640,height:480}`；REST 各端点 smoke 通过。

## 2026-11-24

### 修复：卡尔曼箭头不显示

箭头绘制正常，但 MJPEG 流输出一直是旧帧，导致画面看不到箭头。根因是
`cv2.imencode` 在 `_draw_motion_arrows()` **之前**执行，编码的是未画箭头的旧 buf。
修复：把编码移到绘制之后，确保输出的 JPEG 含箭头与预测点。

### 新增：重识别（ReID）解决 ID 漂移

目标短暂丢失（遮挡/漏检）后重出现时，ByteTrack 会分配新 ID，导致 ID 膨胀。
新增 `camera/reid.py` 重识别模块：

- 维护「近期丢失目标池」（含最后位置、类别、时间戳），新目标按「类别一致 +
  位置邻近（中心距离阈值）」匹配旧目标，命中则复用旧 ID。
- `camera/detector.py` 在 `result.plot()` 前执行 ReID，改写 `boxes.data` 的 track_id
  列；因 inference tensor 不可原地改，需 `data.clone()` 后整体替换 `boxes.data`。
- 观测验证：20 秒内 6 个目标 ID 稳定为 1~6（book=4、bottle=1、chair=6、
  keyboard=3、mouse=2、orange=5），`max_tid` 不膨胀；修复前 chair 曾膨胀到 tid=14。

### 新增：卡尔曼箭头详细显示开关

在「卡尔曼方向预测」旁增加「详细箭头」开关，控制画面箭头显示的详略：

- 简洁模式（默认）：只画一根黄色方向箭头。
- 详细模式：额外显示每个目标的**速度值 + 方向角文本**、卡尔曼预测位置点
  （观测中心 → 滤波位置连线）、沿速度方向外延 3 个步长的**预测轨迹点**。
- `camera/detector.py`：`start()` 新增 `predict_detail` 参数；`_draw_motion_arrows()`
  新增 `detail` 参数（预测位置点、轨迹、文字标注）；`set_predict()` 新增 `detail`
  参数支持运行中单独切换详细显示；`status()` 返回 `predict_detail`。
- `camera/manager.py` / `app.py`：`detect_predict()` 透传 `detail`；
  `detect/start` 透传 `predict_detail`；`POST /api/detect/predict` 接受 `detail`。
- 前端（`index.html` / `app.js`）：检测卡片新增「详细箭头」开关（紧邻方向预测开关，
  仅在预测开启时可操作）；运行中切换即时生效。

验证：`predict_detail` 字段在启动 / 状态 / 运行中切换三处均正确；
离线绘制对比简洁模式（271 像素）与详细模式（664 像素）元素显著增多；
服务端返回的 HTML / JS 均含新元素。

### 新增：导入自定义模型

支持上传自己训练的 `.pt` 模型进行检测：

- `camera/detector.py`：新增 `import_model()`——保存上传的模型到 `models/`，
  `secure_filename` 安全处理文件名、只接受 `.pt` 后缀、用 ultralytics 试加载校验
  （失败回滚不留下坏文件）、返回模型信息（`task` / `classes`）。
- `app.py`：新增 `POST /api/detect/import`（multipart/form-data，字段 `model`），
  限制 2GB、空文件拦截。
- `camera/manager.py`：`import_model()` 转发。
- 前端：模型下拉框旁加「导入」按钮 + 隐藏的 `<input type=file accept=".pt">`，
  上传后刷新下拉框并自动选中新模型、刷新类别过滤列表。
- 导入后可与内置模型一样切换检测、读取类别名、做类别过滤。



### 新增：端口自动处理（识别占用者 → 关闭或切换）

启动时端口被占用不再直接报错退出，而是自动识别占用来源并采取不同策略：

- `app.py`：新增 `_find_port_owner()`（用 psutil 找到监听该端口的 PID）、
  `_is_own_process()`（判断是否本项目 `.venv` 启动的 `app.py` 遗留服务，
  用 `cmdline[0]` 判断解释器——因 venv 的 python.exe 是 Anaconda python 副本，
  `proc.exe()` 会返回底层 `anaconda\python.exe` 导致误判）、
  `_kill_process_tree()`、`_wait_port_free()`、`_find_free_port()`、`_resolve_port()`。
- `_resolve_port()` 逻辑：
  - 端口空闲 → 直接使用；
  - 被**本项目遗留服务**占用 → 自动结束进程树，等待释放后原地重启；
  - 被**其他程序**占用 → 不杀，自动从 `port+1` 起找空闲端口启动。
- `main()` 改用 `_resolve_port()` 替代原先「端口占用即退出」逻辑。
- `requirements.txt` 新增 `psutil>=5.9`。
- `start.bat`：退出码 1 的提示改为通用「启动失败」文案（端口占用已自动处理，
  不再需要手动 `--port`）。

### 新增：卡尔曼方向预测 + 类别过滤

在目标追踪基础上增加两个功能：

**卡尔曼方向预测**

- 新增 `camera/kalman_tracker.py`：匀速模型卡尔曼滤波器，状态 `[x, y, vx, vy]`，
  以检测框中心点为观测，估计速度向量。
- `camera/detector.py`：`start()` 新增 `predict` 参数；追踪 + 预测开启时，对每个
  `trackId` 维护一个滤波器，检测结果附带 `velocity` / `speed` / `direction`（方向角，
  0° 向右、逆时针）；`_draw_motion_arrows()` 在画面按速度画黄色方向箭头（长度 20–60px）；
  新增 `set_predict()`（运行中切换）。
- `camera/manager.py` / `app.py`：新增 `POST /api/detect/predict`。

**类别过滤**

- `camera/detector.py`：新增 `load_class_names()`（带缓存读取模型类别名）、
  `set_classes()`（运行中切换过滤）；`status()` 返回 `classes`。
- `camera/manager.py` / `app.py`：新增 `POST /api/detect/classes`、`GET /api/detect/class-names`。
- 前端（`index.html` / `app.js`）：检测卡片新增「卡尔曼方向预测」开关 +「类别过滤」下拉，
  切换模型时自动加载类别列表，运行中切换过滤无需重启检测。

### 新增：目标追踪模块

在检测基础上增加跨帧目标追踪（稳定 ID + 画面叠加 ID 标签）：

- `camera/detector.py`：`DetectionEngine.start()` 新增 `track` / `tracker` 参数；
  追踪开启时 `_loop` 用 `model.track(persist=True, tracker=…)` 替代 `predict`，
  检测结果附带 `trackId`；新增 `set_track()`（运行中切换开关/tracker，无需重启检测）；
  `status()` 返回 `track` / `tracker` 字段。
- `camera/manager.py` / `app.py`：新增 `POST /api/detect/track` 路由，`detect/start`
  透传 `track` / `tracker`。
- 前端（`index.html` / `app.js` / `styles.css`）：检测卡片新增「目标追踪」开关 +
  ByteTrack / BoT-SORT 选择器；追踪开启时 badge 显示「追踪中」、复选框勾选，
  类别 chip 额外显示「追踪 N 个目标」；运行中切换即时生效。
- 依赖：ByteTrack 需要的 `lap` 由 ultralytics 首次 `track()` 时自动补装。

修复一个顺带发现的缺陷：`app.py` 的兜底 `@app.errorhandler(Exception)` 会把
404 等 `HTTPException` 也吞成 500（如 `/favicon.ico` 返回 500），现新增
`@app.errorhandler(HTTPException)` 让路由类错误走 Flask 默认处理（favicon 恢复 404）。

验证：真实相机 `RM-50GC` 追踪检测 24.2 FPS、49 帧、检测带 `trackId`；
运行中切换 ByteTrack ↔ BoT-SORT 均正常、可即时关闭；前端追踪开启时
badge「追踪中」/ 复选框勾选 / tracker 值正确。

## 2026-11-21

### 重构：后处理改为作用于模型识别结果（分割 mask）

用户澄清需求后，把上一版的「对原始画面做图像处理」改为**在模型识别结果（分割 mask）之上做后处理**：

- 四个算子语义重定义（`camera/postprocess.py`）：
  - **漫水填充** → 填充每个分割 mask 内部的空洞
  - **分水岭** → 距离变换 + 分水岭，分离粘连的 mask 区域
  - **中间区域** → 对每个 mask 包围框取中心比例区域
  - **内接最大圆** → 对每个 mask 求最大内接圆（圆心 + 半径）
- **与检测同线程**：后处理并入 `DetectionEngine._loop`（推理后立即执行），
  不再用独立的 `PostprocessEngine` 线程——后处理依赖检测产出的 mask，
  同线程保证天然同步、实时，无额外帧延迟、不暂停画面。
- `camera/detector.py`：新增 `_extract_masks()`（优先用 `masks.xy` 多边形填充原图分辨率
  mask，兜底 resize `masks.data`）；`start_post` / `stop_post` / `update_post` / `post_status`；
  `status()` 返回 `post` 字段与 `task`。
- `camera/manager.py`：移除 `PostprocessEngine` 依赖；后处理接口转发到检测引擎；
  `mjpeg_stream(postprocess=…)` 改取 `DetectionEngine.latest_post_jpeg()`。
- 前端：面板标题改为「检测结果后处理」，提示需先开启分割检测；
  元数据详情（矩形坐标 / 圆心 + 半径）显示；移除种子点点击 / 极性等不再适用的交互。
- **前置校验**：非分割模型（无 mask）启动后处理会返回明确错误提示。
- **降采样**：`run()` 把 mask 降到长边 1280 运算再还原坐标（watershed 500ms→184ms，
  inscribed 245ms→99ms），圆心/半径误差 ≤1~2 像素。

验证：离线合成 mask（空洞填充 2 个、内接圆圆心半径正确）；真实相机分割检测 + 四算子
热切换，`post=1` 流输出正确 JPEG；前端点击算子后状态条显示元数据详情、live 切到 post 流。

### 新增：实例分割模型 + 后处理实时化（不再暂停画面）

**1. 实例分割模型 `yolo26n-seg.pt`**

- 下载 ultralytics 官方 `yolo26n-seg.pt`（6.4 MB）放入 `camera-console/models/`。
- 检测引擎（`camera/detector.py`）无需改动：`.pt` 直接加载，`task=segment` 时
  `plot()` 自动绘制 mask；前端模型下拉框自动列出并可选。
- 验证：bus 图推理出 5 个 mask，真实相机上 cuda:0 + FP16 跑 11.8 FPS / 16.7 ms。

**2. 后处理从「单帧覆盖层」改为「实时流」**

原实现点击算子后 `POST /api/postprocess` 返回一张 base64 单帧，覆盖层盖住画面——
即「一点后处理画面就暂停」。现改为后台引擎持续处理、实时叠加：

- `camera/postprocess.py` 新增 `PostprocessEngine`：与 `DetectionEngine` 同构的
  独立线程，只保留最新帧、丢弃中间帧，产出标注 JPEG 供 MJPEG 流使用；
  `start` / `stop` / `update`（热更新算子/参数）/ `status`。
- **降采样**：全幅 2448×2048 下 CPU 算子太慢（分水岭 348 ms），先降到长边 1280
  处理（分水岭 52 ms），再放大回原尺寸；坐标类元数据按 scale 还原。
- `camera/manager.py`：`_grab_loop` 投帧给后处理引擎；`mjpeg_stream(postprocess=…)`
  支持输出后处理流；新增 `postprocess_start/stop/update/status` 管理方法。
- `app.py` 新增 `POST /api/postprocess/{start,stop,update}` 与 `GET /api/postprocess/status`；
  `GET /api/stream.mjpg?post=1` 输出后处理流。
- 前端：算子按钮点击即启动实时后处理（`live` src 切到 `post=1` 流），新增「停止」按钮；
  比例 / 极性 / 容差 / 种子点改动经 `update` 热更新即时生效；`pollStatus` 同步元数据与耗时。
- 移除单帧覆盖层 `.pp-overlay` / `pp-img`；种子点点击改绑到 `live` 画面，
  用 `screenToFrame`（帧局部坐标）而非 `screenToSensor`（传感器全幅坐标，会叠加 ROI offset
  导致坐标不一致）。

验证：

- 离线：`PostprocessEngine` 端到端 inscribed 圆心 (400,400) 半径 196.9（真实 200）；
  降采样 scale 0.523、元数据坐标/半径正确还原。
- 真实相机（RM-50GC）：实时 inscribed 72 帧 / 18.5 ms（~54 FPS，超相机 24 FPS）；
  `post=1` 流单帧 266 KB 后处理结果；floodfill 点击改种子点后面积变化，`live` 持续在流上（不暂停）。
- 前端 CDP：连接 GigE、模型下拉含 `yolo26n-seg.pt`、四算子 + 停止按钮、
  点击「内接最大圆」后 `active=true`、状态条实时显示圆心/半径、停止后恢复。

### 新增：图像后处理功能（漫水填充 / 分水岭 / 中间区域 / 内接最大圆）

在预览画面下方加「图像后处理」面板，对当前帧运行 OpenCV 算子，结果以单帧覆盖层
展示，可随时「返回实时」。

- **漫水填充**：从种子点扩散填充颜色相近的连通区域（绿色高亮），输出面积 px 与包围框；
  默认用画面中心，点击结果图可重选种子点（坐标换算复用 ROI 的 `screenToSensor`）。
- **分水岭**：OTSU 二值化 + 距离变换定位前景，`cv2.watershed` 分割，红色标边界，
  输出区域数。
- **中间区域选择**：高亮画面中心矩形（比例滑块 10%–90%），外部变暗，返回区域坐标；
  裁剪图以独立 base64 `crop` 字段下发。
- **内接最大圆**：前景距离变换最大值点即圆心，距离为半径，输出圆心坐标与半径；
  支持「亮区域 / 暗区域」前景极性。

实现：

- `camera/postprocess.py` 新增四个算子 + `process()` 分发，每个算子返回
  `(标注结果图, 元数据)`，坐标均为「当前画面」像素坐标（ROI 裁剪后的局部坐标）。
- `camera/manager.py` 新增 `postprocess(op, params)`：取当前帧（`snapshot_bgr`，
  无缓存帧时退回到 `grab_frame`）跑算子，结果编码 base64。中间区域算子的裁剪图
  ndarray 单独编码为 `crop` 字段（不能混进 `meta`，否则 JSON 序列化报错）。
- `app.py` 新增 `POST /api/postprocess`，body：`op` + `params`。
- `web/index.html` 加结果覆盖层 `.pp-overlay` 与工具面板 `.pp-panel`。
- `web/app.js` 加 `runPostprocess` / `showPostprocess` / `hidePostprocess` /
  `ppPointToSensor`，漫水填充种子点选取与「返回实时」交互。
- `web/styles.css` 加结果覆盖层与工具面板样式。

验证：

- 离线合成图：floodfill 面积 5025 ≈ π×40²=5026、分水岭 2 区、中间区域 rect 正确、
  内接圆圆心 (80,100) 半径 39.5 ≈ 真实半径 40，四算子逻辑正确。
- 真实相机（RM-50GC）端到端：四算子接口均返回 >300KB 的 JPEG 与正确元数据。
- 前端 CDP 真实浏览器：四个按钮点击后结果覆盖层可见、`data:image/jpeg` 正常加载、
  元数据文案正确、点「返回实时」覆盖层隐藏。

### 新增：可视化框选 ROI 功能

在预览画面上拖动鼠标框选感兴趣区域，把相机 ROI（Width/Height/OffsetX/OffsetY）
一次性设置到选定区域，支持步长对齐、级联范围校正与「重置全幅」。

实现：

- `camera/manager.py` 新增 `set_roi(x,y,width,height)` / `reset_roi()` /
  `_sensor_size()`。ROI 是四个独立 feature，取流中均不可写，因此按
  「offset 归零 → 尺寸 → offset」顺序在停流后写入（offset 上限依赖尺寸，
  先归零避免中间态越界），写完恢复取流。
- `app.py` 新增 `POST /api/roi`（框选写入）与 `POST /api/roi/reset`（重置全幅）。
- `web/index.html` 预览区加 `.roi-layer` 选择层与「框选 ROI」「重置全幅」按钮。
- `web/app.js` 加拖拽框选、屏幕坐标 → 传感器全幅坐标换算（叠加当前 offset）、
  Esc 取消、步长对齐后端完成。
- `web/styles.css` 加框选虚线框 + 遮罩 + 提示条样式。

关键坑（真实相机 RM-50GC 实测）：华睿相机的 `Width.max` 是动态的，随
`OffsetX` 变化（`Width.max = 传感器全幅 - OffsetX`）。若在 offset 非零时读
`Width.max` 再用于「重置全幅」，会把全幅错判成缩水后的值（如 2348×1948）。
修复：`_sensor_size()` 用「当前 max + 当前 offset」推算真实全幅，offset 归零后
再写尺寸。

验证（真实相机端到端）：

- 设置 `1024×768 @(100,100)` → 相机 Width=1024/Height=768/OffsetX=100/OffsetY=100，
  取流自动恢复，帧率由 24 升到 86.2 FPS（降分辨率后相机跑更快）；
  `Width=1024` 后 `OffsetX.max` 由 0 变 1424（级联正确）。
- 步长对齐：`103/101/1000/750` → `100/100/1000/748`（步长 4）。
- 连续多次设置/重置，全幅始终恢复为 2448×2048。
- 前端 CDP 模拟框选：进入框选模式 → 拖拽 → 退出，ROI 正确写入
  `972×816 @(492,408)`，重置按钮出现，overlay 显示新 ROI。

### 修复：连接成功后画面区仍无画面（占位符 CSS 覆盖 hidden）

现象：界面显示「GigE 已连接」、型号 `RM-50GC` 都正常，但画面区一直是纯色、
没有实时画面。后端与前端逻辑均正常：MJPEG 单帧 454 KB、浏览器 `naturalWidth=2448`
（已解码），快照亮度正常（mean 157）。

根因在 `web/styles.css`：`.view-placeholder` 用 `display:flex` 显式声明，
其优先级高于浏览器 UA 样式表的 `[hidden]{display:none}`，因此 JS 设置
`placeholder.hidden = true` 后占位符仍可见，用不透明背景 `--bg-inset`
（`#0d1013`）把画面完全盖住。

证据（CDP 读 computedStyle）：`hidden=true` 但 `display=flex`、
`background=rgb(13,16,19)`；页面中心像素 BGR `(19.5,16.7,13.9)` ≈ `--bg-inset`，
而相机快照为 mean 157 的明亮画面——正是占位符盖在画面上。

改动：`web/styles.css` 顶部加全局兜底 `[hidden]{display:none!important;}`。

验证（CDP）：修复后 `display=none`；截图中心 BGR 由 `(19.5,16.7,13.9)` 变为
`(131.4,125.2,123.8)`，std 由 6.5 → 76.9，唯一颜色数由 115 → 99077，画面正常显示。

### 修复：前端界面没有画面（服务端已连接时页面停在「未连接」）

现象：页面能枚举到设备、后端也能取到图（快照 450 KB、MJPEG 6 秒 33 MB），
但界面中间没有画面，参数区空白，连接状态一直显示「未连接」。

根因在 `web/app.js` 的 `boot()` / `connectDevice()`：服务端**已连着相机**时，
`refreshDevices()` 已从 `/api/devices` 拿到 `connectedKey` 并写入 `state.connectedKey`，
`boot()` 再调 `connectDevice(auto)` 就撞上首行守卫
`if (state.connectedKey === dev.key) return;` 直接返回——
预览、参数读取、状态更新、`pollStatus` 全被跳过。该守卫把「发起连接」和
「接管已有会话」两种语义混在了一起。

改动：

- `web/app.js` 拆出 `applySession(device, params)`，统一负责装配一个已建立的会话
  （渲染设备列表 / 设备信息 / 参数 / 启动预览 / 置连接状态 / 起状态轮询）。
- `connectDevice()` 里原来的装配代码改为调用 `applySession()`；
  `boot()` 检测到 `state.connectedKey` 已存在时，先拉 `/api/params` 再走
  `applySession()` 接管会话，而不是调 `connectDevice()`。

验证（headless Edge dump DOM）：
服务端已连接时 → `img#live` 的 `src` 为 `/api/stream.mjpg?...`、
`conn-text` 为「GigE 已连接」、`meta-model` 为 `RM-50GC`、遮罩 `hidden`、
参数区渲染 7 组 / 17 项；断开服务端会话后刷新页面 → 走全新连接路径，结果一致；
探针页读 `naturalWidth` 得 **2448×2048**，证明 MJPEG 在浏览器里能正常解码。
（headless 截图看不出画面属正常现象，不作为判据。）

### 修复：启动成功后控制台窗口"消失"（实际是被浏览器遮住）

现象：双击 `start.bat` 启动成功后，用户以为 cmd 窗口自己关闭了。

逐项排查后确认**窗口并没有关闭**，`start.bat` 的 `pause`、退出码分级、`app.py`
主循环都正常（实测双击后控制台存活 20 秒以上）。真实原因是：`app.py` 自动打开浏览器后，
浏览器窗口抢到焦点并把控制台**完整盖住**，看起来像窗口消失。

改动：

- `app.py` 新增 `_set_console_title()` / `_flash_console_window()`：
  - 窗口标题实时反映状态，运行中为 `相机控制台 - 运行中 - http://127.0.0.1:8760`，
    退出后变为 `相机控制台 - 已停止`，启动失败为 `相机控制台 - 启动失败`。
    标题是"服务是否真的活着"的可靠判据。
  - 自动打开浏览器后调 `FlashWindowEx`（`FLASHW_ALL | FLASHW_TIMERNOFG`）
    闪烁任务栏图标，把用户注意力拉回控制台。`--no-browser` 时不闪。
  - 启动提示补一行「这个窗口必须保持打开，关闭窗口即停止服务」。
- `start.bat` 横幅下补英文提示 `Keep this window OPEN...`（仍保持纯 ASCII，
  非 ASCII 字节数 0、无 BOM、全 CRLF）。

验证：真实双击 → 窗口标题 `相机控制台 - 运行中 - ...`，服务 24 秒稳定监听；
`--no-browser` 模式 `/api/detect` 返回 200 且 `cuda=true`、双卡、`yolo26=true`；
端口冲突时中文提示正常、退出码 1、窗口停在 `pause`；`check_env.py` 7/7 通过。

### 新功能：接通真实华睿相机（REEMOON RM-50GC）

设备：`REEMOON Technology RM-50GC`，GigE，SN `DH51715AAK00077`，
IP `169.254.220.31`，MAC `30:2f:ac:04:df:05`；主机侧「以太网 29」`169.254.220.96/16`。

排查中发现本机 SDK 实际装在 `D:\MV Viewer`（`C:\Program Files\HuarayTech` 下只有 PDF），
且原先的驱动实现有三处与真实 SDK 不符，已全部修正：

- `camera/huaray.py` 重写：
  - SDK 定位改为「`IMV_SDK_DIR` 环境变量 → `D:\MV Viewer` → Program Files → x86」探测，
    并新增 `sdk_status()` 返回 SDK/运行库目录供自检与界面使用。
  - `IMVApi.py` 用相对路径加载 DLL，改为先 `chdir` 到 MVSDK 目录再 import。
  - `MVSDKmd.dll` 的隐式依赖（`CLProtocol_*` → `CLSerCOM.dll`）只认 `PATH`，
    改用 `os.environ["PATH"]` 注入 `Runtime\x64`；此前只用 `add_dll_directory`
    会报 `WinError 1114`。
  - `IMV_CreateHandle` 改为先 `IMV_EnumDevices` 再调用（否则 `-103`），
    模式常量改为 `int(...)`，索引用 `byref(c_uint)`。
  - 帧数据改从 `frame.pData` 读取（原代码误用 `frame.frameHandle.pData`）。
  - 枚举项结构体字段修正为 `nEnumEntryBufferSize` / `pEnumEntryInfo`，
    并按数量自行分配 `IMV_EnumEntryInfo` 数组。
  - double 属性改用 `IMV_GetDoubleFeatureMin/Max`（原来错误地复用 Int 接口，
    导致曝光/增益范围返回 `[0,0]`）。
  - 错误码翻译成中文，`-103/-111/-102` 等都给出可读原因。
  - 新增 `IMV_PixelConvert` 路径：BayerRG8 → BGR8 双线性去马赛克实测 1.6–3.7 ms。
- `camera/manager.py`：新增 `STREAM_LOCKED_PARAMS`，`write_param` 对
  `PixelFormat` / ROI 参数自动「停流 → 写入 → 恢复取流」
  （这些属性在取流中写入返回 `-111`）；`_stop_stream_locked` 补上
  `driver.stop_stream()`，否则相机仍处于 grabbing 状态。
- `check_env.py`：自检从 6 项扩为 7 项，新增「工业相机 SDK」，
  打印 SDK 目录、运行库目录、枚举到的相机（接口类型 / 厂商 / 型号 / SN / IP）。
- `web/app.js`：区分两种提示——「未检测到 IMV SDK」与「SDK 就绪但未枚举到相机」。

验证（真实相机，非模拟）：`/api/devices` 返回 `RM-50GC` + `sim:0`；
连接后 17 个参数全可读（`2448×2048`、`BayerRG8`、曝光 `20000 µs`、增益 `1.0 dB`、
帧率 `60`、固件 `V2.001.00.0.R(20241027,338931)`）；取流 23–30 fps、丢帧 0；
MJPEG 2 s 内约 49 帧；`PixelFormat` 经停流写入后自动恢复取流（0.13 s）；
ROI 级联正确（`Width=1024` 后 `OffsetX` 上限 1424）；软触发 5/5 成功；
叠加 YOLO26（`cuda:0` + FP16）后 24–26 fps、推理 4.5–7.3 ms，
检出 person/tv/laptop/keyboard/bottle 与画面一致；`check_env.py` 7/7 通过。

### 修复：`start.bat` 中的中文注释被 cmd 拆行执行

现象：双击 `start.bat` 后窗口里多出一行 `'本互相污染。' 不是内部或外部命令`，
再往下才正常启动。

原因：cmd.exe 解析批处理时按字节读取，`chcp 65001` 下的 UTF-8 中文注释会让行内
偏移算错，把一条 `REM` 的后半截当成命令执行。这是 cmd 处理多字节字符的老问题，
和文件编码/BOM 无关。

- `start.bat` 重写为**纯 ASCII**（非 ASCII 字节 0），无 BOM、CRLF 换行；
  英文提示保留，所有中文提示交由 `app.py` 打印（`PYTHONUTF8=1` 已保证不乱码）。
- 顺带把启动流程改成显式跳转（`:no_venv` / `:deps_broken` / `:done`），
  缺环境、缺依赖、端口占用三种失败路径都打印可复制的修复命令。
- 退出码分级：`0` 正常停止、`1` 端口被占用、`2` 项目环境缺失或依赖不全，
  提示语按退出码给，不再把「环境缺失」误报成「端口被占用」。
- 新增 CUDA 探测提示：环境正常但 GPU 不可用时给出降级到 CPU 的警告。

验证：`start.bat --no-browser --port 8790` 输出干净无杂行，中文正常；
`/api/status` → `connected=false`，`/api/detect` → `cuda=true` + 双卡 + `yolo26n.pt`，
连接 `sim:0` 后 17 个参数可读；开启检测 73 帧 / 9.7 FPS / 13.22 ms（FP16），
快照 58 KB JPEG；同端口起第二份进程正确提示「端口已被占用」并返回退出码 1；
`check_env.py` 在项目 `.venv` 下 6/6 通过，在 `D:\anaconda\python.exe` 下
`[FAIL] 环境隔离` 并返回 1。

### 重构：改为项目内独立环境，不再借用其它项目 env

按「环境必须属于当前项目」的要求，把依赖从 `yolov8-gpu` 迁出，改为项目根目录
`D:\model\model\video-yolo\.venv`（`include-system-site-packages = false`）。

- 新建 `.venv`：Python 3.13.5，`torch 2.6.0+cu124` / `torchvision 0.21.0+cu124` /
  `ultralytics 8.4.216` / `opencv-python 5.1.0` / `numpy 2.5.4` / `Flask 3.1.3`，
  另补齐 `tqdm`、`seaborn`、`py-cpuinfo`、`pyyaml`、`scipy`。双 3090 可用，实测 130–186 FPS。
- `requirements.txt`：加 `--extra-index-url https://download.pytorch.org/whl/cu124`，
  避免 PyPI 上的 Windows CPU 版 torch；显式固定 torch / torchvision 版本。
- `start.bat`：删除对 `CONDA_PREFIX`、`D:\anaconda`、`yolov8-gpu` 等外部环境的探测，
  改为只用项目内 `..\.venv\Scripts\python.exe`；缺环境 / 缺依赖时打印具体安装命令。
- `check_env.py`：新增「环境隔离」检查，解释器与包目录必须位于项目 `.venv` 内，
  用全局解释器运行会 `[FAIL]` 并返回退出码 1。
- `demo_detect.py`：依赖缺失提示改为指向项目环境，不再硬编码外部 env 路径。
- 文档（README / camera-console.md）同步改为项目内环境的命令与结构说明。

### 新增：YOLO26 实时检测环境与界面

在 `camera-console` 中接入 YOLO26 实时检测，并把运行环境准备到位。

- 环境：复用 `D:\anaconda\envs\yolov8-gpu`（Python 3.10.20 / torch 2.6.0+cu124 /
  ultralytics 8.4.112 / RTX 3090 Ti + RTX 3090），补装 `flask` 与
  `tqdm` / `seaborn` / `py-cpuinfo` 三个 ultralytics 依赖。
- 新增 `camera-console/check_env.py`：逐项自检 Python / torch / CUDA / GPU /
  ultralytics / YOLO26 配置 / 模型 / 推理吞吐，失败时指明缺什么、怎么补。
- 新增 `camera-console/demo_detect.py`：命令行实时检测（摄像头 / 视频 / 单图，
  支持 `--device` / `--half` / `--imgsz` / `--classes` / `--record` / `--headless`）。
- 新增 `camera-console/camera/detector.py`：`DetectionEngine` 独立检测线程，
  只保留最新帧（丢中间帧防延迟堆积），输出标注后的 JPEG；torch / ultralytics 惰性导入。
- `camera/manager.py`：取流线程把帧投递给检测线程；`mjpeg_stream(annotated=True)`
  优先输出标注画面；`disconnect()` 同时停止检测；`status()` 增加 `detect` 字段。
- `app.py`：新增 `/api/detect`、`/api/detect/start`、`/api/detect/stop`、
  `/api/detect/status`，MJPEG 支持 `?detect=1`。
- `web/`：参数面板顶部新增「YOLO26 检测」卡片（模型 / 设备 / 置信度 / 输入尺寸 /
  FP16 / 启停按钮 / 推理耗时 / 检测帧率 / 类别计数），依赖缺失时置灰并说明原因。
- 新增 `camera-console/models/`，放入 `yolo26n.pt`（5.3 MB）。
- `start.bat` 改为两轮选择解释器：优先「依赖齐全且 torch 能用 CUDA」的环境
  （`yolov8-gpu`），找不到才退回仅装了 Flask/OpenCV/NumPy 的解释器，并在启动时
  打印 YOLO26 是否可用。

验证：`check_env.py` 全项通过（2 块 GPU，FP16 下 1280×720 / imgsz=640 约 60–125 FPS）；
`demo_detect.py` 在图片 / 视频 / FP16 / 双 GPU / 录制场景下均正常；bus.jpg 实测检出
bus 0.923、person ×4，标注改动 63842 像素；浏览器点击「开启检测」后 badge 变为「检测中」、
流地址自动带 `detect=1`，后端累计 43–141 帧、10.2 FPS、推理 14.2 ms；
`start.bat` 确认选中 `D:\anaconda\envs\yolov8-gpu\python.exe`。

## 2026-11-20

### 新增：工业相机控制台（camera-console）

依据《工业相机 SDK 开发手册（Python 篇）Ver1.1》新增浏览器端相机调试台，代码位于
`camera-console/`，模块文档见 [camera-console.md](./camera-console.md)。

- 新增 Flask 后端 `camera-console/app.py`：设备枚举、连接/断开、参数读写、命令执行、
  MJPEG 预览、快照、保存图像、导入导出配置、GigE 改 IP。
- 新增 IMV SDK 驱动 `camera-console/camera/huaray.py`，覆盖 `IMV_EnumDevices`、
  `IMV_CreateHandle`、`IMV_Open/Close`、`IMV_GetXxxFeatureValue` /
  `IMV_SetXxxFeatureValue`、`IMV_ExecuteCommandFeature`、`IMV_StartGrabbing` /
  `IMV_GetFrame` / `IMV_ReleaseFrame`、`IMV_PixelConvert`、`IMV_SaveImageToFile`、
  `IMV_SaveDeviceCfg` / `IMV_LoadDeviceCfg`、`IMV_GIGE_ForceIpAddress`。
- 新增模拟相机 `camera-console/camera/mock_driver.py`：无 SDK / 无相机时提供合成画面
  与一致的参数语义，保证界面可完整验证。
- 新增会话与取流管理 `camera-console/camera/manager.py`：单路相机、后台取流线程、
  最新帧广播；SDK 缺失时降级到模拟相机并把原因透传给前端。
- 新增零构建前端 `camera-console/web/`（index.html / styles.css / app.js）：
  设备列表、实时预览、按 int/double/bool/enum/string/command 六类渲染参数控件、
  分组折叠、Toast 提示、配置与改 IP 对话框。
- 新增 `camera-console/requirements.txt`、`camera-console/start.bat`、
  `camera-console/README.md`，以及 `camera-console/vendors/IMV/` 用于放置 SDK 文件。

验证：Flask 服务在 8760 端口正常启动；模拟相机连接后 17 个参数完整回读，
参数写入（曝光、ROI 级联、枚举）、软触发、快照、配置导出/导入均返回成功；
Edge headless 加载页面后 7 个参数分组正常渲染，MJPEG 流与 `/api/status` 持续返回 200。

### 修复：启动脚本「无法启动」与端口冲突静默退出

用户反馈双击 `start.bat` 无法启动。实测定位到三类原因并修复：

- **解释器选错导致缺依赖闪退**：机器上 `py` 启动器默认指向 Python 3.14（无 Flask/OpenCV），
  而 PATH 里的 `python` 指向 Anaconda 3.13.5（依赖齐全）。`start.bat` 原来直接调 `python`
  且无任何校验，一旦解析到 3.14 就在窗口里抛 `ModuleNotFoundError` 后立即关闭。
  现改为依次探测 `%CONDA_PREFIX%`、`D:\anaconda`、常见 conda 路径、`where python`、
  `where py`，只接受 `import flask, cv2, numpy` 成功的解释器，并跳过 `WindowsApps` 占位符；
  找不到时打印安装指引并停在 `pause`。
- **窗口一闪而过看不到错误**：脚本结尾统一加 `pause`，失败时打印退出码与换端口提示。
- **端口占用静默失败**：`app.py` 新增启动前端口探测。注意 Windows 上 `SO_REUSEADDR`
  允许重复 `bind`，原先用 `bind` 探活会把已占用端口误判为空闲，已改为 `connect_ex`
  真正连一次；占用时明确报错并以退出码 1 退出。

顺带改动：

- `app.py` 启动后自动打开浏览器（可 `--no-browser` 关闭），支持
  `CAMERA_CONSOLE_PORT` 环境变量设置默认端口，并对 `OSError` / `Ctrl+C` 给出可读提示。
- `start.bat` 设置 `chcp 65001` + `PYTHONUTF8=1` + `PYTHONIOENCODING=utf-8`，
  修复重定向输出时中文乱码。
- [camera-console/README.md](../camera-console/README.md) 补充启动参数与排错说明。

验证：`start.bat --port 8797` 正常启动并返回 HTTP 200；端口被占用时输出中文提示、
退出码 1 且窗口停在 `Press any key`；缺少依赖的解释器被正确跳过；UTF-8 输出中文无乱码。

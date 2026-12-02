/* ─────────────────────────────────────────────────────────────
   相机控制台前端：枚举设备 → 连接 → 实时预览 → 参数读写
   参数按后端返回的 type 渲染（int / double / bool / enum / string / command）
   ───────────────────────────────────────────────────────────── */

const state = {
  devices: [],
  params: [],
  connectedKey: null,
  streaming: true,
  sdkError: "",
  openGroups: new Set(),
  detect: { available: false, running: false },
  postprocess: { active: false, op: null },
  capture: { running: false, intervalMs: 1000, dir: "", count: 0, last: "" },
  record: { recording: false, segmentMinutes: 1, dir: "", segments: 0, current: "" },
};

const $ = (id) => document.getElementById(id);

/* ─────────────────────────── 网络 ─────────────────────────── */

async function api(path, options = {}) {
  const opts = { headers: { "Content-Type": "application/json" }, ...options };
  if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  const res = await fetch(path, opts);
  const isJson = (res.headers.get("content-type") || "").includes("application/json");
  const data = isJson ? await res.json() : null;
  if (!res.ok || (data && data.ok === false)) {
    throw new Error((data && data.error) || `请求失败 (HTTP ${res.status})`);
  }
  return data;
}

function toast(message, kind = "ok") {
  const el = document.createElement("div");
  el.className = "toast";
  el.dataset.kind = kind;
  el.textContent = message;
  $("toasts").appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity .2s";
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 220);
  }, kind === "error" ? 6000 : 3000);
}

/* ─────────────────────────── 连接状态 ─────────────────────────── */

function setConn(stateName, text) {
  const el = $("conn-state");
  el.dataset.state = stateName;
  $("conn-text").textContent = text;
}

function renderMetrics(stats) {
  if (!stats) return;
  if (stats.fps !== undefined) $("m-fps").textContent = Number(stats.fps).toFixed(1);
  if (stats.frames !== undefined) $("m-frames").textContent = stats.frames;
  const dropped = (stats.dropped || 0) + (stats.lost || 0);
  $("m-dropped").textContent = dropped;
  if (stats.width && stats.height) {
    $("m-res").textContent = `${stats.width}×${stats.height}`;
    $("ov-roi").textContent = `${stats.width}×${stats.height} ${stats.pixelFormat || ""}`.trim();
  }
}

function setLive(on) {
  document.querySelector(".view-frame").dataset.live = on ? "true" : "false";
  $("view-placeholder").hidden = on;
  $("btn-stream-toggle").textContent = on ? "暂停预览" : "恢复预览";
}

/* ─────────────────────────── 设备列表 ─────────────────────────── */

function renderDevices(payload) {
  state.devices = payload.devices || [];
  state.connectedKey = payload.connectedKey || state.connectedKey;
  if (payload.sdkError !== undefined) state.sdkError = payload.sdkError;
  const list = $("device-list");
  list.replaceChildren();

  if (!state.devices.length) {
    const li = document.createElement("li");
    li.className = "device-empty";
    li.textContent = "未发现相机";
    list.appendChild(li);
  }

  for (const dev of state.devices) {
    const isSim = dev.backend === "mock";
    const li = document.createElement("li");
    li.className = "device";
    li.dataset.active = String(dev.key === state.connectedKey);
    li.innerHTML = `
      <div class="device-name">
        <span class="device-tag" data-sim="${isSim}">${isSim ? "SIM" : dev.interface}</span>
        <span>${escapeHtml(dev.name || dev.key || "未命名设备")}</span>
      </div>
      <div class="device-sub">
        <span>${escapeHtml(dev.model || "—")}</span>
        <span>${escapeHtml(dev.ip && dev.ip !== "-" ? dev.ip : dev.serial || "")}</span>
      </div>`;
    li.addEventListener("click", () => connectDevice(dev));
    list.appendChild(li);
  }

  const note = $("sdk-note");
  const hasReal = state.devices.some((d) => d.backend !== "mock");
  if (state.sdkError) {
    note.hidden = false;
    note.innerHTML = `<strong>未检测到 IMV SDK，已启用模拟相机</strong><br>${escapeHtml(state.sdkError)}`;
  } else if (!hasReal) {
    // SDK 正常但没枚举到相机：与「SDK 缺失」是两种不同的问题，分开提示
    note.hidden = false;
    note.innerHTML =
      "<strong>IMV SDK 已就绪，但未枚举到相机</strong><br>" +
      "检查网线连接、相机供电，以及主机网卡是否与相机在同一网段。";
  } else {
    note.hidden = true;
  }
}

function escapeHtml(text) {
  return String(text == null ? "" : text).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

async function refreshDevices() {
  try {
    const payload = await api("/api/devices?refresh=1");
    renderDevices(payload);
  } catch (err) {
    toast(`枚举设备失败：${err.message}`, "error");
  }
}

/* ─────────────────────────── 连接 / 断开 ─────────────────────────── */

async function connectDevice(dev) {
  if (state.connectedKey === dev.key) return;
  setConn("idle", "连接中…");
  try {
    const data = await api("/api/connect", { method: "POST", body: { key: dev.key } });
    state.connectedKey = dev.key;
    applySession(data.device || {}, data.params || []);
    if (data.device && data.device.autoIp) {
      toast(`已自动匹配设备 IP：${data.device.autoIp}`, "info");
    } else {
      toast(`已连接 ${info_name(data.device)}`);
    }
  } catch (err) {
    setConn("error", "连接失败");
    toast(`连接失败：${err.message}`, "error");
  }
}

/* 装配一个已建立的会话（无论是刚连上，还是接管服务端已存在的连接）。
   必须与 connectDevice 共用，否则页面刷新后会停在「未连接」且没有画面。 */
function applySession(device, params) {
  state.params = params || [];
  renderDevices({ devices: state.devices, connectedKey: state.connectedKey });
  renderDeviceMeta(device);
  renderParams();
  startPreview();
  refreshRoiState();
  const label = device.backend === "mock" ? "模拟" : device.interface || "相机";
  setConn("live", `${label} 已连接`);
  pollStatus();
  fetchCaptureStatus();
  fetchRecordStatus();
}

function info_name(info) {
  return (info && (info.name || info.model)) || "相机";
}

async function disconnect() {
  try {
    await api("/api/disconnect", { method: "POST" });
  } catch (err) {
    toast(`断开时出错：${err.message}`, "error");
  }
  state.connectedKey = null;
  state.params = [];
  stopPreview();
  exitRoiMode();
  state.postprocess.active = false;
  state.postprocess.op = null;
  setPpActive(null);
  $("pp-status").hidden = true;
  $("pp-meta").textContent = "";
  $("btn-roi-reset").hidden = true;
  renderCaptureRoi(null);
  state.capture.running = false;
  state.capture.count = 0;
  state.capture.last = "";
  const capBtn = $("btn-cap-toggle");
  capBtn.textContent = "开始拍照";
  capBtn.classList.remove("btn-danger");
  $("cap-status").hidden = true;
  $("cap-meta").textContent = "";
  $("cap-count").textContent = "";
  state.record.recording = false;
  state.record.segments = 0;
  state.record.current = "";
  const recBtn = $("btn-rec-toggle");
  recBtn.textContent = "开始录像";
  recBtn.classList.remove("btn-danger");
  $("rec-status-tag").textContent = "未录像";
  $("rec-status-tag").dataset.active = "false";
  $("rec-status").hidden = true;
  $("rec-meta").textContent = "";
  $("rec-count").textContent = "";
  setConn("idle", "未连接");
  $("live").removeAttribute("src");
  setLive(false);
  $("m-fps").textContent = "—";
  $("m-frames").textContent = "—";
  $("m-dropped").textContent = "—";
  $("m-res").textContent = "—";
  $("ov-device").textContent = "无信号";
  $("ov-roi").textContent = "";
  $("param-groups").innerHTML = '<p class="param-empty">连接相机后显示可配置参数</p>';
  renderDeviceMeta({});
  renderDevices({ devices: state.devices, connectedKey: null });
  setDetectBadge("off", "未启用");
  $("detect-stats").hidden = true;
  $("det-counts").replaceChildren();
  $("btn-detect-toggle").textContent = "开启检测";
  state.detect.running = false;
  setConn("idle", "未连接");
}

function renderDeviceMeta(info) {
  $("meta-model").textContent = info.model || "—";
  $("meta-serial").textContent = info.serial || "—";
  $("meta-vendor").textContent = info.vendor || "—";
  $("meta-iface").textContent = info.interface || "—";
  $("meta-ip").textContent = info.ip && info.ip !== "-" ? info.ip : "—";
  if (info.model || info.name) {
    $("ov-device").textContent = `${info.vendor || ""} ${info.model || info.name}`.trim();
  }
}

/* ─────────────────────────── 预览 ─────────────────────────── */

function startPreview() {
  state.streaming = true;
  let suffix = "";
  if (state.postprocess.active) suffix = "&post=1";
  else if (state.detect.running) suffix = "&detect=1";
  $("live").src = `/api/stream.mjpg?t=${Date.now()}${suffix}`;
  setLive(true);
}

function stopPreview() {
  state.streaming = false;
  $("live").src = "";
  setLive(false);
}

function togglePreview() {
  if (!state.connectedKey) return;
  // 正在展示后处理结果时，该按钮退化为「返回实时」
  if (state.postprocess.active) {
    stopPostprocess();
    return;
  }
  if (state.streaming) {
    stopPreview();
  } else {
    startPreview();
  }
}

/* ─────────────────────────── ROI 框选 ─────────────────────────── */

const roiState = {
  active: false,
  drawing: false,
  startX: 0,
  startY: 0,
};

/* 当前 ROI（传感器全幅坐标系）与传感器上限，来自参数回读 */
function currentRoi() {
  const p = (k) => state.params.find((x) => x.key === k);
  const w = p("Width"), h = p("Height"), ox = p("OffsetX"), oy = p("OffsetY");
  if (!w || !h) return null;
  return {
    width: Number(w.value),
    height: Number(h.value),
    x: ox ? Number(ox.value) : 0,
    y: oy ? Number(oy.value) : 0,
    maxW: w.max != null ? Number(w.max) : Number(w.value),
    maxH: h.max != null ? Number(h.max) : Number(h.value),
  };
}

function refreshRoiState() {
  const roi = currentRoi();
  if (!roi) return;
  const isFull = roi.x === 0 && roi.y === 0 &&
    roi.width >= roi.maxW && roi.height >= roi.maxH;
  $("btn-roi-reset").hidden = isFull;
}

/* 屏幕坐标 → 传感器全幅坐标：显示的是当前 ROI 画面，需叠加当前偏移 */
function screenToSensor(clientX, clientY) {
  const img = $("live");
  const roi = currentRoi();
  const rect = img.getBoundingClientRect();
  const nw = img.naturalWidth || rect.width;
  const nh = img.naturalHeight || rect.height;
  if (!rect.width || !rect.height || !nw || !nh) return null;
  const sx = (clientX - rect.left) * (nw / rect.width);
  const sy = (clientY - rect.top) * (nh / rect.height);
  const cx = Math.max(0, Math.min(nw, sx));
  const cy = Math.max(0, Math.min(nh, sy));
  return {
    x: Math.round((roi ? roi.x : 0) + cx),
    y: Math.round((roi ? roi.y : 0) + cy),
  };
}

function enterRoiMode() {
  if (!state.connectedKey) return toast("请先连接相机", "info");
  roiState.active = true;
  roiState.drawing = false;
  const layer = $("roi-layer");
  layer.hidden = false;
  $("btn-roi").textContent = "取消框选";
  $("roi-hint").textContent = "在画面上拖动框选 ROI（Esc 取消）";
}

function exitRoiMode() {
  roiState.active = false;
  roiState.drawing = false;
  const layer = $("roi-layer");
  layer.hidden = true;
  layer.classList.remove("drawing");
  const box = $("roi-box");
  box.style.display = "none";
  $("btn-roi").textContent = "框选 ROI";
}

/* 视口坐标 → .roi-layer 本地坐标（.roi-box 是 absolute，参考系是 layer 左上角） */
function viewportToLayer(clientX, clientY) {
  const rect = $("roi-layer").getBoundingClientRect();
  return { x: clientX - rect.left, y: clientY - rect.top };
}

function updateRoiBox(x1, y1, x2, y2) {
  const box = $("roi-box");
  const a = viewportToLayer(x1, y1);
  const b = viewportToLayer(x2, y2);
  const left = Math.min(a.x, b.x);
  const top = Math.min(a.y, b.y);
  const w = Math.abs(b.x - a.x);
  const h = Math.abs(b.y - a.y);
  box.style.left = `${left}px`;
  box.style.top = `${top}px`;
  box.style.width = `${w}px`;
  box.style.height = `${h}px`;
  box.style.display = "block";
  return { left, top, w, h };
}

async function applyRoiFromBox(clientX1, clientY1, clientX2, clientY2) {
  const a = screenToSensor(clientX1, clientY1);
  const b = screenToSensor(clientX2, clientY2);
  if (!a || !b) return toast("无法确定画面坐标", "error");
  const x = Math.min(a.x, b.x);
  const y = Math.min(a.y, b.y);
  const w = Math.abs(a.x - b.x);
  const h = Math.abs(a.y - b.y);
  if (w < 4 || h < 4) {
    exitRoiMode();
    return toast("框选区域过小，请重新框选", "info");
  }
  exitRoiMode();
  try {
    const data = await api("/api/roi", {
      method: "POST",
      body: { x, y, width: w, height: h },
    });
    state.params = data.params || state.params;
    syncParams(state.params);
    refreshRoiState();
    $("ov-roi").textContent = `${data.roi.width}×${data.roi.height} @(${data.roi.x},${data.roi.y})`;
    renderCaptureRoi(data.roi);
    toast(`ROI 已设置：${data.roi.width}×${data.roi.height} @(${data.roi.x},${data.roi.y})`);
  } catch (err) {
    toast(`设置 ROI 失败：${err.message}`, "error");
  }
}

async function resetRoi() {
  try {
    const data = await api("/api/roi/reset", { method: "POST" });
    state.params = data.params || state.params;
    syncParams(state.params);
    refreshRoiState();
    $("ov-roi").textContent = `${data.roi.width}×${data.roi.height}`;
    renderCaptureRoi(data.roi);
    toast(`ROI 已重置为全幅 ${data.roi.width}×${data.roi.height}`);
  } catch (err) {
    toast(`重置 ROI 失败：${err.message}`, "error");
  }
}

function bindRoiEvents() {
  const layer = $("roi-layer");

  layer.addEventListener("mousedown", (e) => {
    if (!roiState.active) return;
    e.preventDefault();
    roiState.drawing = true;
    layer.classList.add("drawing");
    roiState.startX = e.clientX;
    roiState.startY = e.clientY;
    updateRoiBox(e.clientX, e.clientY, e.clientX, e.clientY);
  });

  layer.addEventListener("mousemove", (e) => {
    if (!roiState.active || !roiState.drawing) return;
    const rect = layer.getBoundingClientRect();
    const cx = Math.min(rect.right, Math.max(rect.left, e.clientX));
    const cy = Math.min(rect.bottom, Math.max(rect.top, e.clientY));
    updateRoiBox(roiState.startX, roiState.startY, cx, cy);
  });

  layer.addEventListener("mouseup", (e) => {
    if (!roiState.active || !roiState.drawing) return;
    roiState.drawing = false;
    layer.classList.remove("drawing");
    applyRoiFromBox(roiState.startX, roiState.startY, e.clientX, e.clientY);
  });

  layer.addEventListener("mouseleave", () => {
    if (roiState.drawing) {
      roiState.drawing = false;
      layer.classList.remove("drawing");
      $("roi-box").style.display = "none";
    }
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && roiState.active) exitRoiMode();
  });

  $("btn-roi").addEventListener("click", () => {
    if (roiState.active) exitRoiMode();
    else enterRoiMode();
  });
  $("btn-roi-reset").addEventListener("click", resetRoi);
}

/* ─────────────────────── 检测结果后处理（实时） ─────────────────────── */

const ppMeta = {
  floodfill: "漫水填充 · {count} 个 mask · 填补 {holes} 个空洞",
  watershed: "分水岭 · {regions} 个区域（{count} 个 mask）",
  center: "中间区域 · {count} 个矩形 · {rects}",
  inscribed: "内接最大圆 · {count} 个 · {circles}",
};

function setPpActive(op) {
  state.postprocess.op = op;
  document.querySelectorAll(".pp-tools .btn[data-op]").forEach((b) => {
    b.dataset.active = String(b.dataset.op === op);
  });
  document.querySelectorAll(".pp-opt[data-for]").forEach((o) => {
    o.hidden = o.dataset.for !== op;
  });
  $("pp-hint").textContent = op
    ? "已开启，点击「停止」退出，回到检测画面"
    : "作用于分割 mask，需先开启分割检测";
}

/* 把后处理引擎的元数据渲染到状态条 */
function renderPpMeta(meta) {
  const tpl = ppMeta[state.postprocess.op] || "";
  $("pp-meta").textContent = tpl.replace(/\{(\w+)\}/g, (_, k) => {
    const v = meta[k];
    if (v == null) return "—";
    if (Array.isArray(v)) {
      if (v.length && typeof v[0] === "object") {
        // inscribed: [{center, radius}] / center: [[x,y,w,h]]
        return v.map((o) => {
          if (Array.isArray(o)) return `[${o.map((n) => Math.round(n)).join(",")}]`;
          return `(${Math.round(o.center[0])},${Math.round(o.center[1])}) r${Number(o.radius).toFixed(0)}`;
        }).join(" ");
      }
      return v.map((n) => Math.round(n)).join(",");
    }
    return v;
  });
}

function startPostprocess(op) {
  if (!state.connectedKey) return toast("请先连接相机", "info");
  if (!state.detect.running) return toast("请先在「YOLO26 检测」开启分割模型检测", "info");
  setPpActive(op);
  startPostprocessStream(op, {});
}

async function startPostprocessStream(op, params) {
  try {
    await api("/api/postprocess/start", { method: "POST", body: { op, params } });
    state.postprocess.active = true;
    state.postprocess.op = op;
    $("pp-status").hidden = false;
    $("btn-stream-toggle").textContent = "返回实时";
    if (state.streaming) startPreview(); // 切到 post=1 流
  } catch (err) {
    toast(`后处理启动失败：${err.message}`, "error");
    setPpActive(null);
  }
}

async function updatePostprocessParams(params) {
  if (!state.postprocess.active) return;
  try {
    const data = await api("/api/postprocess/update", { method: "POST", body: { params } });
    if (data.status && data.status.meta) renderPpMeta(data.status.meta);
  } catch (err) {
    toast(`后处理参数更新失败：${err.message}`, "error");
  }
}

async function stopPostprocess() {
  try {
    await api("/api/postprocess/stop", { method: "POST" });
  } catch (err) {
    /* 忽略停流失败 */
  }
  state.postprocess.active = false;
  state.postprocess.op = null;
  setPpActive(null);
  $("pp-status").hidden = true;
  $("pp-meta").textContent = "";
  $("btn-stream-toggle").textContent = state.streaming ? "暂停预览" : "恢复预览";
  if (state.streaming) startPreview(); // 切回检测流
}

/* 从 /api/status 同步后处理状态（元数据、耗时） */
function renderPostprocessStatus(pp) {
  if (!pp) return;
  if (pp.enabled) {
    state.postprocess.active = true;
    state.postprocess.op = pp.op;
    setPpActive(pp.op);
    $("pp-status").hidden = false;
    if (pp.meta && Object.keys(pp.meta).length) renderPpMeta(pp.meta);
    $("pp-fps").textContent = pp.procMs ? `${Number(pp.procMs).toFixed(1)} ms` : "";
    if (pp.error) toast(`后处理异常：${pp.error}`, "error");
  } else if (state.postprocess.active) {
    // 服务端后处理已停（如检测停止或相机断开），本地同步
    state.postprocess.active = false;
    setPpActive(null);
    $("pp-status").hidden = true;
  }
}

function bindPostprocessEvents() {
  const runMap = {
    floodfill: () => startPostprocess("floodfill"),
    watershed: () => startPostprocess("watershed"),
    center: () => startPostprocess("center"),
    inscribed: () => startPostprocess("inscribed"),
  };
  document.querySelectorAll(".pp-tools .btn[data-op]").forEach((btn) => {
    btn.addEventListener("click", () => runMap[btn.dataset.op]());
  });

  $("btn-pp-stop").addEventListener("click", stopPostprocess);

  $("pp-center-ratio").addEventListener("input", () => {
    $("pp-center-ratio-v").textContent = `${$("pp-center-ratio").value}%`;
    updatePostprocessParams({ ratio: Number($("pp-center-ratio").value) / 100 });
  });
}

async function pollStatus() {
  clearInterval(state.statusTimer);
  if (!state.connectedKey) return;
  const tick = async () => {
    if (!state.connectedKey) return clearInterval(state.statusTimer);
    try {
      const data = await api("/api/status");
      if (!data.connected) {
        if (data.lastError) toast(`相机连接中断：${data.lastError}`, "error");
        await disconnect();
        return;
      }
      renderMetrics(data.stats);
      if (data.device) renderDeviceMeta(data.device);
      if (data.detect) renderDetectStatus(data.detect);
      if (data.detect && data.detect.post) renderPostprocessStatus(data.detect.post);
      if (data.lastError && data.lastError !== state.lastError) {
        state.lastError = data.lastError;
        toast(data.lastError, "error");
      }
    } catch (err) {
      /* 短暂网络抖动忽略 */
    }
  };
  tick();
  state.statusTimer = setInterval(tick, 1000);
  fetchCaptureStatus();
  fetchRecordStatus();
}

/* ─────────────────────────── YOLO26 检测 ─────────────────────────── */

function setDetectBadge(stateName, text) {
  const el = $("detect-badge");
  el.dataset.state = stateName;
  el.textContent = text;
}

async function loadDetectInfo() {
  try {
    const info = await api("/api/detect");
    state.detect.available = !!info.available;
    state.detect.runtime = info;

    const note = $("detect-note");
    if (!info.available) {
      note.hidden = false;
      note.textContent = info.error || "检测不可用：当前解释器缺少 torch / ultralytics，或 ultralytics 版本不含 YOLO26。";
      $("btn-detect-toggle").disabled = true;
    } else {
      note.hidden = true;
      $("btn-detect-toggle").disabled = false;
    }

    const modelSel = $("det-model");
    modelSel.replaceChildren();
    const models = info.models || [];
    if (!models.length) {
      modelSel.innerHTML = '<option value="">models/ 下没有 .pt 模型</option>';
    } else {
      for (const m of models) {
        const opt = document.createElement("option");
        opt.value = m.path;
        opt.textContent = `${m.name} · ${m.sizeMB}MB`;
        modelSel.appendChild(opt);
      }
    }

    if (modelSel.value) loadClassFilter(modelSel.value);

    const devSel = $("det-device");
    devSel.replaceChildren();
    for (const g of info.gpus || []) {
      const opt = document.createElement("option");
      opt.value = g.id;
      opt.textContent = g.name === "CPU" ? "CPU" : `${g.name} (${g.id})`;
      devSel.appendChild(opt);
    }

    if (info.status && info.status.enabled) {
      state.detect.running = true;
      setDetectBadge("on", "检测中");
      $("btn-detect-toggle").textContent = "停止检测";
    }
  } catch (err) {
    $("detect-note").hidden = false;
    $("detect-note").textContent = `读取检测能力失败：${err.message}`;
    $("btn-detect-toggle").disabled = true;
  }
}

function renderDetectStatus(det) {
  if (!det || det.enabled === undefined) return;
  state.detect.running = !!det.enabled;

  if (det.error) setDetectBadge("error", "异常");
  else if (det.enabled && det.track) setDetectBadge("on", "追踪中");
  else if (det.enabled) setDetectBadge("on", "检测中");
  else setDetectBadge("off", "未启用");

  $("btn-detect-toggle").textContent = det.enabled ? "停止检测" : "开启检测";
  $("detect-stats").hidden = !det.enabled;
  $("det-ms").textContent = det.enabled ? `${Number(det.inferMs || 0).toFixed(1)} ms` : "—";
  $("det-fps").textContent = det.enabled ? `${Number(det.fps || 0).toFixed(1)}` : "—";
  $("det-frames").textContent = det.enabled ? det.frames : "—";

  // 同步追踪开关与 tracker 选择
  const trackEl = $("det-track");
  const predictEl = $("det-predict");
  const predictDetailEl = $("det-predict-detail");
  if (det.enabled) {
    trackEl.checked = !!det.track;
    trackEl.disabled = false;
    if (det.tracker) $("det-tracker").value = det.tracker;
    predictEl.checked = !!det.predict;
    predictEl.disabled = false;
    predictDetailEl.checked = !!det.predict_detail;
    predictDetailEl.disabled = !det.predict;
  } else {
    trackEl.checked = false;
    trackEl.disabled = true;
    predictEl.checked = false;
    predictEl.disabled = true;
    predictDetailEl.checked = false;
    predictDetailEl.disabled = true;
  }

  const counts = $("det-counts");
  counts.replaceChildren();
  const trackIds = new Map();
  for (const d of det.detections || []) {
    if (d.trackId != null) trackIds.set(d.trackId, d.label);
  }
  for (const [label, n] of Object.entries(det.counts || {})) {
    const chip = document.createElement("span");
    chip.className = "detect-chip";
    chip.textContent = `${label} × ${n}`;
    counts.appendChild(chip);
  }
  if (trackIds.size) {
    const chip = document.createElement("span");
    chip.className = "detect-chip detect-chip-track";
    chip.textContent = `追踪 ${trackIds.size} 个目标`;
    counts.appendChild(chip);
  }

  if (det.error && det.error !== state.detect.lastError) {
    state.detect.lastError = det.error;
    toast(det.error, "error");
  }
}

async function toggleDetect() {
  if (!state.connectedKey) return toast("请先连接相机", "info");
  const btn = $("btn-detect-toggle");
  btn.disabled = true;

  try {
    if (state.detect.running) {
      const data = await api("/api/detect/stop", { method: "POST" });
      renderDetectStatus(data.status);
      toast("检测已停止");
    } else {
      setDetectBadge("loading", "加载中…");
      const data = await api("/api/detect/start", {
        method: "POST",
        body: {
          model: $("det-model").value,
          device: $("det-device").value,
          conf: Number($("det-conf").value),
          imgsz: Number($("det-imgsz").value),
          half: $("det-half").checked,
          track: $("det-track").checked,
          tracker: $("det-tracker").value,
          predict: $("det-predict").checked,
          predict_detail: $("det-predict-detail").checked,
          classes: currentClassFilter(),
        },
      });
      renderDetectStatus(data.status);
      toast(`检测已开启 · ${data.status.device}`);
    }
    if (state.streaming) startPreview();
  } catch (err) {
    setDetectBadge("error", "启动失败");
    toast(`检测操作失败：${err.message}`, "error");
  } finally {
    btn.disabled = !state.detect.available;
  }
}

/* 运行中切换追踪，无需重启检测 */
async function setTrack(enabled, tracker) {
  if (!state.detect.running) return;
  try {
    const data = await api("/api/detect/track", {
      method: "POST",
      body: { track: enabled, tracker },
    });
    renderDetectStatus(data.status);
    toast(enabled ? `追踪已开启 · ${tracker || ""}` : "追踪已关闭");
  } catch (err) {
    toast(`追踪切换失败：${err.message}`, "error");
  }
}

function bindTrackEvents() {
  $("det-track").addEventListener("change", () => {
    setTrack($("det-track").checked, $("det-tracker").value);
  });
  $("det-tracker").addEventListener("change", () => {
    if ($("det-track").checked) setTrack(true, $("det-tracker").value);
  });
  $("det-predict").addEventListener("change", () => {
    setPredict($("det-predict").checked);
  });
  $("det-predict-detail").addEventListener("change", () => {
    setPredictDetail($("det-predict-detail").checked);
  });
  $("det-class-filter").addEventListener("change", () => {
    setClasses(currentClassFilter());
  });
  $("det-model").addEventListener("change", () => {
    loadClassFilter($("det-model").value);
  });
}

/* 运行中切换卡尔曼方向预测 */
async function setPredict(enabled) {
  if (!state.detect.running) return;
  try {
    const data = await api("/api/detect/predict", {
      method: "POST",
      body: { predict: enabled },
    });
    renderDetectStatus(data.status);
    toast(enabled ? "方向预测已开启 · 卡尔曼滤波" : "方向预测已关闭");
  } catch (err) {
    toast(`方向预测切换失败：${err.message}`, "error");
  }
}

/* 运行中切换卡尔曼箭头详细显示（不影响预测本身） */
async function setPredictDetail(detail) {
  if (!state.detect.running) return;
  try {
    const data = await api("/api/detect/predict", {
      method: "POST",
      body: { predict: true, detail },
    });
    renderDetectStatus(data.status);
    toast(detail ? "已开启详细箭头显示" : "已关闭详细箭头显示");
  } catch (err) {
    toast(`箭头显示切换失败：${err.message}`, "error");
  }
}

function currentClassFilter() {
  const v = $("det-class-filter").value;
  return v === "" ? [] : [Number(v)];
}

/* ─────────────────────────── 模型导入 ─────────────────────────── */

async function importModelFile(file) {
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".pt")) {
    toast("只支持 .pt 格式的模型文件", "error");
    return;
  }
  const fd = new FormData();
  fd.append("model", file);

  const btn = $("btn-model-import");
  btn.disabled = true;
  const originalText = btn.textContent;
  btn.textContent = "导入中…";
  try {
    const res = await fetch("/api/detect/import", { method: "POST", body: fd });
    const data = await res.json().catch(() => null);
    if (!res.ok || (data && data.ok === false)) {
      throw new Error((data && data.error) || `导入失败 (HTTP ${res.status})`);
    }
    // 刷新模型下拉并选中新导入的模型
    const model = data.model;
    const sel = $("det-model");
    const opt = document.createElement("option");
    opt.value = model.path;
    opt.textContent = `${model.name} · ${model.sizeMB}MB`;
    // 去重：若同名已存在则替换
    let replaced = false;
    for (const o of sel.options) {
      if (o.value === model.path) { replaced = true; break; }
    }
    if (!replaced) sel.appendChild(opt);
    sel.value = model.path;
    loadClassFilter(model.path);
    toast(`模型已导入 · ${model.name}（${model.classes} 类）`);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = originalText;
  }
}

function bindModelImportEvents() {
  $("btn-model-import").addEventListener("click", () => {
    $("model-file").click();
  });
  $("model-file").addEventListener("change", (e) => {
    importModelFile(e.target.files[0]);
    e.target.value = ""; // 允许重复选择同一文件
  });
}

/* 运行中切换类别过滤 */
async function setClasses(classIds) {
  if (!state.detect.running) return;
  try {
    const data = await api("/api/detect/classes", {
      method: "POST",
      body: { classes: classIds },
    });
    renderDetectStatus(data.status);
    toast(classIds.length ? "已应用类别过滤" : "已清除类别过滤");
  } catch (err) {
    toast(`类别过滤切换失败：${err.message}`, "error");
  }
}

/* 根据模型加载类别列表到过滤下拉框 */
async function loadClassFilter(modelPath) {
  if (!modelPath) return;
  try {
    const data = await api(`/api/detect/class-names?model=${encodeURIComponent(modelPath)}`);
    const sel = $("det-class-filter");
    const prev = sel.value;
    sel.replaceChildren();
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "全部类别";
    sel.appendChild(all);
    for (const n of data.names || []) {
      const opt = document.createElement("option");
      opt.value = String(n.id);
      opt.textContent = `${n.name} (${n.id})`;
      sel.appendChild(opt);
    }
    if (prev && [...sel.options].some((o) => o.value === prev)) sel.value = prev;
  } catch (err) {
    toast(`读取类别列表失败：${err.message}`, "error");
  }
}

/* ─────────────────────────── 参数渲染 ─────────────────────────── */

const GROUP_ORDER = ["曝光", "增益", "采集", "ROI", "触发", "图像", "设备"];

function renderParams() {
  const root = $("param-groups");
  root.replaceChildren();

  if (!state.params.length) {
    root.innerHTML = '<p class="param-empty">未读取到参数</p>';
    return;
  }

  if (!state.openGroups.size) {
    state.params.forEach((p) => state.openGroups.add(p.group));
  }

  const groups = new Map();
  for (const p of state.params) {
    if (!groups.has(p.group)) groups.set(p.group, []);
    groups.get(p.group).push(p);
  }
  const names = [...groups.keys()].sort((a, b) => {
    const ia = GROUP_ORDER.indexOf(a);
    const ib = GROUP_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });

  for (const name of names) {
    const items = groups.get(name);
    const section = document.createElement("section");
    section.className = "pgroup";
    section.dataset.open = String(state.openGroups.has(name));

    const head = document.createElement("button");
    head.type = "button";
    head.className = "pgroup-head";
    head.innerHTML = `<span class="chev">▾</span><span>${escapeHtml(name)}</span>` +
      `<span class="pgroup-count">${items.filter((i) => i.available).length}/${items.length}</span>`;
    head.addEventListener("click", () => {
      const open = section.dataset.open === "true";
      section.dataset.open = String(!open);
      if (open) state.openGroups.delete(name);
      else state.openGroups.add(name);
    });
    section.appendChild(head);

    const body = document.createElement("div");
    body.className = "pgroup-body";
    for (const param of items) body.appendChild(renderParam(param));
    section.appendChild(body);
    root.appendChild(section);
  }
}

function renderParam(param) {
  const field = document.createElement("div");
  field.className = "pfield";
  field.dataset.available = String(param.available !== false);
  field.dataset.key = param.key;

  const top = document.createElement("div");
  top.className = "pfield-top";
  top.innerHTML = `
    <span class="pfield-label">${escapeHtml(param.label)}<small>${escapeHtml(param.key)}</small></span>
    <span class="pfield-value"></span>`;
  field.appendChild(top);
  const valueLabel = top.querySelector(".pfield-value");

  if (param.available === false) {
    valueLabel.textContent = "不可用";
    if (param.note) {
      const hint = document.createElement("div");
      hint.className = "pfield-hint";
      hint.textContent = param.note;
      field.appendChild(hint);
    }
    return field;
  }

  switch (param.type) {
    case "int":
    case "double":
      buildNumberField(field, param, valueLabel);
      break;
    case "bool":
      buildBoolField(field, param, valueLabel);
      break;
    case "enum":
      buildEnumField(field, param, valueLabel);
      break;
    case "string":
      buildStringField(field, param, valueLabel);
      break;
    case "command":
      buildCommandField(field, param, valueLabel);
      break;
    default:
      valueLabel.textContent = String(param.value);
  }

  if (param.hint && param.type !== "command") {
    const hint = document.createElement("div");
    hint.className = "pfield-hint";
    hint.textContent = param.hint + (param.unit ? `（单位 ${param.unit}）` : "");
    field.appendChild(hint);
  }
  return field;
}

function fmt(param, value) {
  if (value == null || Number.isNaN(value)) return "—";
  const decimals = param.type === "double" ? (Math.abs(value) < 10 ? 2 : 1) : 0;
  const num = Number(value);
  const text = param.type === "double" ? num.toFixed(decimals) : String(value);
  return param.unit ? `${text} ${param.unit}` : text;
}

function buildNumberField(field, param, valueLabel) {
  const row = document.createElement("div");
  row.className = "pfield-row";

  const hasRange = param.min != null && param.max != null && param.max > param.min;
  const disabled = param.writable === false;

  if (hasRange) {
    const range = document.createElement("input");
    range.type = "range";
    range.min = param.min;
    range.max = param.max;
    range.step = param.inc || (param.type === "int" ? 1 : 0.1);
    range.value = param.value;
    range.disabled = disabled;
    range.addEventListener("input", () => {
      valueLabel.textContent = fmt(param, Number(range.value));
      number.value = range.value;
    });
    range.addEventListener("change", () => commit(param, Number(range.value), field));
    row.appendChild(range);
  }

  const number = document.createElement("input");
  number.type = "number";
  number.value = param.value;
  if (param.min != null) number.min = param.min;
  if (param.max != null) number.max = param.max;
  number.step = param.inc || (param.type === "int" ? 1 : 0.1);
  number.disabled = disabled;
  number.addEventListener("change", () => commit(param, Number(number.value), field));
  number.addEventListener("keydown", (e) => {
    if (e.key === "Enter") number.blur();
  });
  row.appendChild(number);
  field.appendChild(row);

  valueLabel.textContent = fmt(param, param.value);

  const rng = field.querySelector('input[type="range"]');
  field._sync = (next) => {
    if (rng) rng.value = next;
    number.value = next;
    valueLabel.textContent = fmt(param, next);
  };
}

function buildBoolField(field, param, valueLabel) {
  valueLabel.textContent = param.value ? "开启" : "关闭";
  const row = document.createElement("div");
  row.className = "pfield-row";
  row.innerHTML = `
    <label class="switch">
      <input type="checkbox" ${param.value ? "checked" : ""} ${param.writable === false ? "disabled" : ""}>
      <span class="track"></span>
    </label>`;
  const input = row.querySelector("input");
  input.addEventListener("change", () => commit(param, input.checked, field));
  field.appendChild(row);
  field._sync = (next) => {
    input.checked = !!next;
    valueLabel.textContent = next ? "开启" : "关闭";
  };
}

function buildEnumField(field, param, valueLabel) {
  valueLabel.textContent = param.value || "—";
  const select = document.createElement("select");
  select.disabled = param.writable === false || !param.options.length;
  for (const opt of param.options) {
    const option = document.createElement("option");
    option.value = String(opt.symbol ?? opt.value);
    option.textContent = opt.label || opt.symbol;
    if (opt.selected || opt.symbol === param.value) option.selected = true;
    select.appendChild(option);
  }
  select.addEventListener("change", () => commit(param, select.value, field));
  field.appendChild(select);
  field._sync = (next) => {
    if (next != null) select.value = String(next);
    valueLabel.textContent = next || "—";
  };
}

function buildStringField(field, param, valueLabel) {
  valueLabel.textContent = param.value || "—";
  const input = document.createElement("input");
  input.type = "text";
  input.value = param.value || "";
  input.disabled = param.writable === false;
  input.addEventListener("change", () => commit(param, input.value, field));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") input.blur();
  });
  field.appendChild(input);
  field._sync = (next) => {
    input.value = next ?? "";
    valueLabel.textContent = next || "—";
  };
}

function buildCommandField(field, param, valueLabel) {
  valueLabel.textContent = "命令";
  const btn = document.createElement("button");
  btn.className = "btn btn-primary btn-sm";
  btn.textContent = param.label;
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await api(`/api/params/${encodeURIComponent(param.key)}/exec`, { method: "POST" });
      toast(`已执行 ${param.key}`);
    } catch (err) {
      toast(`执行失败：${err.message}`, "error");
    } finally {
      setTimeout(() => (btn.disabled = false), 120);
    }
  });
  field.appendChild(btn);
}

/* 参数写入：写后整体回读（ROI 等参数会级联影响其它参数的范围） */
async function commit(param, value, field) {
  if (value == null || (typeof value === "number" && Number.isNaN(value))) return;
  field.classList.add("pfield-busy");
  try {
    const data = await api(`/api/params/${encodeURIComponent(param.key)}`, {
      method: "PUT",
      body: { value },
    });
    syncParams(data.params || state.params);
  } catch (err) {
    toast(`设置 ${param.key} 失败：${err.message}`, "error");
    /* 失败后回读真实值，避免界面与相机不一致 */
    try {
      const data = await api("/api/params");
      syncParams(data.params || state.params);
    } catch (_) { /* 忽略回读失败 */ }
  } finally {
    field.classList.remove("pfield-busy");
  }
}

/* 就地回填已渲染的控件，避免整棵重建导致焦点丢失 */
function syncParams(params) {
  state.params = params;
  const root = $("param-groups");
  for (const next of params) {
    const el = root.querySelector(`.pfield[data-key="${cssEscape(next.key)}"]`);
    if (el && el._sync) el._sync(next.value);
  }
  refreshRoiState();
}

function describe(param) {
  if (!param) return "—";
  if (param.type === "bool") return param.value ? "开启" : "关闭";
  if (param.type === "command") return "命令";
  if (param.type === "enum") return param.value || "—";
  if (param.type === "string") return param.value || "—";
  return fmt(param, param.value);
}

function cssEscape(text) {
  return String(text).replace(/["\\]/g, "\\$&");
}

/* ─────────────────────────── 动作 ─────────────────────────── */

async function captureShot() {
  if (!state.connectedKey) return toast("请先连接相机", "info");
  try {
    const data = await api("/api/capture", { method: "POST" });
    $("last-file").textContent = data.name;
    $("last-file").title = data.path;
    toast(`已保存 ${data.name}`);
  } catch (err) {
    toast(`保存失败：${err.message}`, "error");
  }
}

/* ─────────────────────────── 定时拍照 ─────────────────────────── */

function renderCaptureStatus(status) {
  if (!status) return;
  state.capture.running = !!status.running;
  state.capture.count = status.count || 0;
  state.capture.last = status.last || "";
  if (status.dir) state.capture.dir = status.dir;

  const btn = $("btn-cap-toggle");
  if (status.running) {
    btn.textContent = "停止拍照";
    btn.classList.add("btn-danger");
  } else {
    btn.textContent = "开始拍照";
    btn.classList.remove("btn-danger");
  }

  const statusEl = $("cap-status");
  statusEl.hidden = !status.running && !status.count;
  $("cap-meta").textContent = status.running
    ? `每 ${status.intervalMs} ms 拍一张 · ${status.dir}`
    : (status.last ? `上次：${status.last}` : "");
  $("cap-count").textContent = status.count ? `已拍 ${status.count} 张` : "";

  renderCaptureRoi(status.roi);
}

function renderCaptureRoi(roi) {
  const el = $("cap-roi");
  if (roi && roi.width && roi.height) {
    el.textContent = `ROI ${roi.width}×${roi.height} @(${roi.x},${roi.y})`;
    el.dataset.active = "true";
  } else {
    el.textContent = "ROI 未设置";
    el.dataset.active = "false";
  }
}

async function fetchCaptureStatus() {
  try {
    const data = await api("/api/capture/status");
    renderCaptureStatus(data.status);
  } catch (err) {
    /* 忽略 */
  }
}

async function applyCaptureSettings() {
  const intervalMs = Number($("cap-interval").value);
  const dir = $("cap-dir").value.trim();
  if (!Number.isFinite(intervalMs) || intervalMs < 50) {
    return toast("间隔不能小于 50 ms", "info");
  }
  state.capture.intervalMs = intervalMs;
  state.capture.dir = dir;
  try {
    const data = await api("/api/capture/settings", {
      method: "POST",
      body: { intervalMs, dir },
    });
    renderCaptureStatus(data.status);
  } catch (err) {
    toast(`保存拍照设置失败：${err.message}`, "error");
  }
}

async function toggleAutoCapture() {
  if (!state.connectedKey) return toast("请先连接相机", "info");
  const running = state.capture.running;
  try {
    if (running) {
      const data = await api("/api/capture/stop", { method: "POST" });
      renderCaptureStatus(data.status);
      toast("已停止定时拍照");
    } else {
      await applyCaptureSettings();
      const data = await api("/api/capture/start", {
        method: "POST",
        body: { intervalMs: state.capture.intervalMs },
      });
      renderCaptureStatus(data.status);
      toast(`已开始定时拍照（每 ${state.capture.intervalMs} ms）`);
    }
  } catch (err) {
    toast(`操作失败：${err.message}`, "error");
  }
}

function bindCaptureEvents() {
  $("btn-cap-toggle").addEventListener("click", toggleAutoCapture);
  $("cap-interval").addEventListener("change", () => {
    if (state.capture.running) applyCaptureSettings();
  });
  $("cap-dir").addEventListener("change", () => {
    if (state.capture.running) applyCaptureSettings();
  });
}

/* ─────────────────────────── 录像 ─────────────────────────── */

function renderRecordStatus(status) {
  if (!status) return;
  state.record.recording = !!status.recording;
  state.record.segmentMinutes = status.segmentMinutes || 1;
  state.record.segments = status.segments || 0;
  state.record.current = status.current || "";
  if (status.dir) state.record.dir = status.dir;

  const btn = $("btn-rec-toggle");
  if (status.recording) {
    btn.textContent = "停止录像";
    btn.classList.add("btn-danger");
  } else {
    btn.textContent = "开始录像";
    btn.classList.remove("btn-danger");
  }

  const tag = $("rec-status-tag");
  if (status.recording) {
    tag.textContent = "录像中";
    tag.dataset.active = "true";
  } else {
    tag.textContent = "未录像";
    tag.dataset.active = "false";
  }

  const statusEl = $("rec-status");
  statusEl.hidden = !status.recording && !status.segments;
  $("rec-meta").textContent = status.recording
    ? `每 ${status.segmentMinutes} 分钟一段 · ${status.dir}`
    : (status.current ? `最近：${basename(status.current)}` : "");
  $("rec-count").textContent = status.segments ? `已存 ${status.segments} 段` : "";
}

function basename(path) {
  if (!path) return "";
  return String(path).replace(/\\/g, "/").split("/").pop();
}

async function fetchRecordStatus() {
  try {
    const data = await api("/api/record/status");
    renderRecordStatus(data.status);
  } catch (err) {
    /* 忽略 */
  }
}

async function applyRecordSettings() {
  const segmentMinutes = Number($("rec-segment").value);
  const dir = $("rec-dir").value.trim();
  if (!Number.isFinite(segmentMinutes) || segmentMinutes <= 0) {
    return toast("分段时长必须大于 0 分钟", "info");
  }
  state.record.segmentMinutes = segmentMinutes;
  state.record.dir = dir;
  try {
    const data = await api("/api/record/settings", {
      method: "POST",
      body: { segmentMinutes, dir },
    });
    renderRecordStatus(data.status);
  } catch (err) {
    toast(`保存录像设置失败：${err.message}`, "error");
  }
}

async function toggleRecording() {
  if (!state.connectedKey) return toast("请先连接相机", "info");
  const recording = state.record.recording;
  try {
    if (recording) {
      const data = await api("/api/record/stop", { method: "POST" });
      renderRecordStatus(data.status);
      toast("已停止录像");
    } else {
      await applyRecordSettings();
      const data = await api("/api/record/start", {
        method: "POST",
        body: { segmentMinutes: state.record.segmentMinutes },
      });
      renderRecordStatus(data.status);
      toast(`已开始录像（每 ${state.record.segmentMinutes} 分钟一段）`);
    }
  } catch (err) {
    toast(`操作失败：${err.message}`, "error");
  }
}

function bindRecordEvents() {
  $("btn-rec-toggle").addEventListener("click", toggleRecording);
  $("rec-segment").addEventListener("change", () => {
    if (state.record.recording) applyRecordSettings();
  });
  $("rec-dir").addEventListener("change", () => {
    if (state.record.recording) applyRecordSettings();
  });
}


async function saveConfig() {
  if (!state.connectedKey) return toast("请先连接相机", "info");
  try {
    const data = await api("/api/config/save", { method: "POST", body: { name: "camera" } });
    toast(`配置已导出：${data.name}`);
    $("config-path").value = data.path;
  } catch (err) {
    toast(`导出配置失败：${err.message}`, "error");
  }
}

async function loadConfig(path) {
  try {
    const data = await api("/api/config/load", { method: "POST", body: { path } });
    state.params = data.params || [];
    renderParams();
    toast("配置已加载");
  } catch (err) {
    toast(`加载配置失败：${err.message}`, "error");
  }
}

async function forceIp(ip, mask, gateway) {
  try {
    await api("/api/gige/force-ip", { method: "POST", body: { ip, mask, gateway } });
    toast(`IP 已下发：${ip}`);
  } catch (err) {
    toast(`修改 IP 失败：${err.message}`, "error");
  }
}

/* ─────────────────────────── 事件绑定 ─────────────────────────── */

function bindEvents() {
  $("btn-refresh").addEventListener("click", refreshDevices);
  $("btn-disconnect").addEventListener("click", disconnect);
  $("btn-snapshot").addEventListener("click", captureShot);
  $("btn-stream-toggle").addEventListener("click", togglePreview);
  $("btn-config-save").addEventListener("click", saveConfig);
  $("btn-detect-toggle").addEventListener("click", toggleDetect);
  bindRoiEvents();
  bindPostprocessEvents();
  bindTrackEvents();
  bindModelImportEvents();
  bindCaptureEvents();
  bindRecordEvents();

  $("btn-params-reset").addEventListener("click", async () => {
    if (!state.connectedKey) return;
    try {
      const data = await api("/api/params");
      state.params = data.params || [];
      renderParams();
      toast("参数已回读");
    } catch (err) {
      toast(`回读失败：${err.message}`, "error");
    }
  });

  $("btn-config-load").addEventListener("click", () => $("dlg-config-load").showModal());
  $("dlg-config-load").addEventListener("close", () => {
    if ($("dlg-config-load").returnValue !== "ok") return;
    const path = $("config-path").value.trim();
    if (!path) return toast("请填写配置文件路径", "info");
    loadConfig(path);
  });

  $("btn-force-ip").addEventListener("click", () => $("dlg-force-ip").showModal());
  $("dlg-force-ip").addEventListener("close", () => {
    if ($("dlg-force-ip").returnValue !== "ok") return;
    const ip = $("ip-value").value.trim();
    if (!ip) return toast("请填写 IP 地址", "info");
    forceIp(ip, $("ip-mask").value.trim(), $("ip-gateway").value.trim());
  });

  window.addEventListener("beforeunload", () => {
    navigator.sendBeacon("/api/disconnect");
  });
}

/* ─────────────────────────── 启动 ─────────────────────────── */

async function boot() {
  bindEvents();
  await loadDetectInfo();
  await refreshDevices();

  // 服务端可能仍连着上次的相机（关窗失败或直接刷新页面）。
  // 这种情况必须接管已有会话，不能走 connectDevice——它会被
  // connectedKey 守卫拦掉，导致没有画面、没有参数。
  if (state.connectedKey) {
    const dev = state.devices.find((d) => d.key === state.connectedKey);
    if (dev) {
      try {
        const data = await api("/api/params");
        applySession(dev, data.params || []);
        return;
      } catch (err) {
        toast(`接管已有会话失败：${err.message}`, "error");
      }
    }
  }

  const sim = state.devices.find((d) => d.backend === "mock");
  const real = state.devices.find((d) => d.backend !== "mock");
  const auto = real || sim;
  if (auto) connectDevice(auto);
}

document.addEventListener("DOMContentLoaded", boot);

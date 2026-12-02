"""检测结果后处理：作用于模型分割 mask 的四个算子。

这些算子以模型识别结果（分割 mask）为输入，而不是原始画面：
1. 漫水填充 —— 填充 mask 内部的空洞（洞补全）
2. 分水岭   —— 分离粘连 / 重叠的 mask 区域
3. 中间区域 —— 对每个 mask 包围框取中心比例区域
4. 内接最大圆 —— 对每个 mask 求最大内接圆（圆心 + 半径）

由 DetectionEngine 在推理循环内调用（与检测同线程），
因此天然与检测同步、实时，不会像独立线程那样多出一帧延迟。
"""

from __future__ import annotations

import cv2
import numpy as np

OPS = ("floodfill", "watershed", "center", "inscribed")


# ---------------------------------------------------------------------------
# 1. 漫水填充：填充每个 mask 内部的空洞
# ---------------------------------------------------------------------------
def flood_fill(masks: list[np.ndarray]) -> tuple[list[np.ndarray], int]:
    filled: list[np.ndarray] = []
    total_holes = 0
    for m in masks:
        out = m.copy()
        contours, hierarchy = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if hierarchy is not None and len(contours):
            for i in range(len(contours)):
                # hierarchy[0][i] = [next, prev, first_child, parent]
                # parent != -1 表示这是内轮廓（空洞）
                if hierarchy[0][i][3] != -1:
                    cv2.drawContours(out, contours, i, 255, -1)
                    total_holes += 1
        filled.append(out)
    return filled, total_holes


# ---------------------------------------------------------------------------
# 2. 分水岭：对合并后的前景做距离变换 + 分水岭，分离粘连区域
# ---------------------------------------------------------------------------
def watershed(masks: list[np.ndarray]) -> tuple[np.ndarray, int]:
    if not masks:
        return np.zeros((1, 1, 3), np.uint8), 0
    h, w = masks[0].shape[:2]
    merged = np.zeros((h, w), np.uint8)
    for m in masks:
        merged = cv2.bitwise_or(merged, m)
    if not np.any(merged):
        return np.zeros((h, w, 3), np.uint8), 0

    kernel = np.ones((3, 3), np.uint8)
    sure_bg = cv2.dilate(merged, kernel, iterations=3)
    dist = cv2.distanceTransform(merged, cv2.DIST_L2, 5)
    if dist.max() <= 0:
        return np.zeros((h, w, 3), np.uint8), 0
    _, sure_fg = cv2.threshold(dist, 0.4 * dist.max(), 255, 0)
    sure_fg = np.uint8(sure_fg)
    unknown = cv2.subtract(sure_bg, sure_fg)
    _, markers = cv2.connectedComponents(sure_fg)
    markers = markers + 1
    markers[unknown == 255] = 0

    color = cv2.cvtColor(merged, cv2.COLOR_GRAY2BGR)
    markers = cv2.watershed(color, markers)

    labels = markers.copy()
    labels[markers == -1] = 0
    regions = len(np.unique(labels[labels > 1]))
    overlay = np.zeros((h, w, 3), np.uint8)
    for lab in np.unique(labels):
        if lab <= 1:
            continue
        overlay[labels == lab] = _palette(lab)
    border = np.zeros((h, w, 3), np.uint8)
    border[markers == -1] = (0, 0, 255)
    return cv2.addWeighted(overlay, 0.7, border, 1.0, 0), regions


def _palette(idx: int) -> tuple[int, int, int]:
    palette = [
        (0, 255, 0), (255, 0, 0), (0, 0, 255), (255, 255, 0),
        (255, 0, 255), (0, 255, 255), (128, 255, 0), (255, 128, 0),
    ]
    return palette[(idx - 2) % len(palette)]


# ---------------------------------------------------------------------------
# 3. 中间区域：对每个 mask 包围框取中心比例区域
# ---------------------------------------------------------------------------
def center_region(masks: list[np.ndarray], ratio: float = 0.5) -> tuple[np.ndarray, list[list[int]]]:
    ratio = float(np.clip(ratio, 0.1, 0.9))
    rects: list[list[int]] = []
    if not masks:
        return np.zeros((1, 1, 3), np.uint8), rects
    h, w = masks[0].shape[:2]
    region = np.zeros((h, w), np.uint8)
    for m in masks:
        x, y, bw, bh = cv2.boundingRect(m)
        cw = int(bw * ratio)
        ch = int(bh * ratio)
        cx = x + (bw - cw) // 2
        cy = y + (bh - ch) // 2
        rects.append([cx, cy, cw, ch])
        region[cy:cy + ch, cx:cx + cw] = 255
    overlay = np.zeros((h, w, 3), np.uint8)
    overlay[region > 0] = (0, 255, 0)
    return np.where(region[..., None] > 0, overlay, overlay * 0.45).astype(np.uint8), rects


# ---------------------------------------------------------------------------
# 4. 内接最大圆：对每个 mask 做距离变换，最大值即最大内接圆
# ---------------------------------------------------------------------------
def inscribed_circle(masks: list[np.ndarray]) -> tuple[np.ndarray, list[dict]]:
    circles: list[dict] = []
    if not masks:
        return np.zeros((1, 1, 3), np.uint8), circles
    h, w = masks[0].shape[:2]
    result = np.zeros((h, w, 3), np.uint8)
    for m in masks:
        dist = cv2.distanceTransform(m, cv2.DIST_L2, 5)
        _, max_val, _, max_loc = cv2.minMaxLoc(dist)
        cx, cy = int(max_loc[0]), int(max_loc[1])
        r = float(max_val)
        circles.append({"center": [cx, cy], "radius": round(r, 1)})
        cv2.circle(result, (cx, cy), int(r), (0, 255, 0), 2)
        cv2.drawMarker(result, (cx, cy), (0, 0, 255), cv2.MARKER_CROSS, 14, 2)
    return result, circles


# ---------------------------------------------------------------------------
# 分发
# ---------------------------------------------------------------------------
_MAX_SIDE = 1280  # 降采样长边，保证 mask 后处理可实时（全幅 distanceTransform 需 500ms+）


def run(op: str, bgr: np.ndarray, masks: list[np.ndarray], params: dict | None = None) -> tuple[np.ndarray, dict]:
    """在分割 mask 上运行后处理算子，返回 (叠加结果图, 元数据)。

    为满足实时要求，先把 mask 降采样到长边 _MAX_SIDE 再运算，
    坐标类元数据按 scale 还原到原图分辨率（圆心/半径误差 ≤1~2 像素）。
    """
    params = params or {}
    if not masks:
        raise RuntimeError("当前模型未输出分割 mask，请先使用分割模型（如 yolo26n-seg.pt）")

    h, w = masks[0].shape[:2]
    scale = _downscale_factor(h, w)
    if scale < 1.0:
        masks = _resize_masks(masks, scale)

    if op == "floodfill":
        filled, holes = flood_fill(masks)
        vis = _draw_masks(filled, color=(0, 255, 0))
        meta: dict = {"holes": holes, "count": len(masks)}
    elif op == "watershed":
        vis, regions = watershed(masks)
        meta = {"regions": regions, "count": len(masks)}
    elif op == "center":
        vis, rects = center_region(masks, params.get("ratio", 0.5))
        meta = {"rects": rects, "count": len(masks)}
    elif op == "inscribed":
        vis, circles = inscribed_circle(masks)
        meta = {"circles": circles, "count": len(masks)}
    else:
        raise ValueError(f"未知的后处理算子：{op}")

    meta = _scale_meta(meta, scale)
    if scale < 1.0:
        vis = cv2.resize(vis, (w, h), interpolation=cv2.INTER_NEAREST)
    return _overlay_on_frame(bgr, vis), meta


def _downscale_factor(h: int, w: int) -> float:
    max_side = max(h, w)
    if max_side <= _MAX_SIDE:
        return 1.0
    return _MAX_SIDE / max_side


def _resize_masks(masks: list[np.ndarray], scale: float) -> list[np.ndarray]:
    out = []
    for m in masks:
        h, w = m.shape[:2]
        out.append(cv2.resize(m, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_NEAREST))
    return out


def _scale_meta(meta: dict, scale: float) -> dict:
    """把降采样后的坐标/半径还原到原图分辨率。scale=1.0 时原样返回。"""
    if scale >= 0.999:
        return meta
    out = dict(meta)
    if "rects" in out:
        out["rects"] = [[round(float(n) / scale) for n in r] for r in out["rects"]]
    if "circles" in out:
        out["circles"] = [
            {
                "center": [round(float(c["center"][0]) / scale), round(float(c["center"][1]) / scale)],
                "radius": round(float(c["radius"]) / scale, 1),
            }
            for c in out["circles"]
        ]
    return out


def _draw_masks(masks: list[np.ndarray], color: tuple[int, int, int]) -> np.ndarray:
    if not masks:
        return np.zeros((1, 1, 3), np.uint8)
    h, w = masks[0].shape[:2]
    result = np.zeros((h, w, 3), np.uint8)
    for m in masks:
        contours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(result, contours, -1, color, 2)
    return result


def _overlay_on_frame(frame: np.ndarray, overlay: np.ndarray) -> np.ndarray:
    """把算子可视化叠加到原始帧上（半透明），无叠加处保留原帧。"""
    if frame is None:
        return overlay
    if overlay.shape[:2] != frame.shape[:2]:
        overlay = cv2.resize(overlay, (frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_NEAREST)
    nonzero = overlay.any(axis=2)
    result = frame.copy()
    result[nonzero] = cv2.addWeighted(frame, 0.35, overlay, 0.65, 0)[nonzero]
    return result

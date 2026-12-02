"""目标重识别（ReID）：目标短暂丢失后重出现时复用旧 ID。

ByteTrack 在目标完全消失超过其内部记忆后，重新出现会分配全新 ID。
本模块维护一个「近期丢失目标池」，当检测到全新 ID 时，按
「类别一致 + 位置邻近」在丢失池里查找旧目标，命中则复用旧 ID，
从而避免"丢失后再出现 ID 变了"的问题。

匹配纯用几何/类别特征（无外观特征提取），对快速移动目标
可适当调大 dist_thresh；对遮挡频繁的场景调大 max_lost。
"""

from __future__ import annotations


class ReIDMatcher:
    """基于类别 + 位置邻近的轻量重识别。

    resolve(dets) 输入一帧的检测列表 [(tid, label, cx, cy)]，
    返回 {原始 tid: 最终 tid} 的映射，并更新内部状态。
    """

    def __init__(self, max_lost: int = 30, dist_thresh: float = 80.0) -> None:
        self.max_lost = max_lost
        self.dist_thresh = dist_thresh
        self._frame = 0
        # 上一帧活跃：tid -> {label, cx, cy, frame}
        self._active: dict[int, dict] = {}
        # 丢失池：tid -> {label, cx, cy, lost_frame}
        self._lost: dict[int, dict] = {}

    def resolve(self, dets: list[tuple[int, str, float, float]]) -> dict[int, int]:
        """返回 {原始 tid: 最终 tid}。"""
        self._frame += 1
        prev_active = self._active
        cur: dict[int, tuple[str, float, float]] = {
            tid: (label, cx, cy) for tid, label, cx, cy in dets
        }

        mapping: dict[int, int] = {}
        for tid, (label, cx, cy) in cur.items():
            if tid in prev_active:
                mapping[tid] = tid
            else:
                matched = self._match(label, cx, cy)
                if matched is not None:
                    mapping[tid] = matched  # 复用丢失的旧 ID
                else:
                    mapping[tid] = tid  # 全新目标

        # 更新上一帧活跃集合
        self._active = {
            tid: {"label": l, "cx": c, "cy": cy_, "frame": self._frame}
            for tid, (l, c, cy_) in cur.items()
        }

        final_ids = set(mapping.values())

        # 丢失池里本帧复用的 ID 移除
        for tid in list(self._lost.keys()):
            if tid in final_ids:
                del self._lost[tid]

        # 上一帧活跃、本帧消失的 ID 移入丢失池
        for tid, info in prev_active.items():
            if tid not in final_ids:
                self._lost[tid] = {
                    "label": info["label"],
                    "cx": info["cx"],
                    "cy": info["cy"],
                    "lost_frame": self._frame,
                }

        # 清理超时的丢失池
        for tid in list(self._lost.keys()):
            if self._frame - self._lost[tid]["lost_frame"] > self.max_lost:
                del self._lost[tid]

        return mapping

    def _match(self, label: str, cx: float, cy: float) -> int | None:
        """在丢失池里找同类 + 位置最近且在阈值内的目标。"""
        best_tid = None
        best_dist = float("inf")
        for tid, info in self._lost.items():
            if info["label"] != label:
                continue
            dx = cx - info["cx"]
            dy = cy - info["cy"]
            d = (dx * dx + dy * dy) ** 0.5
            if d < best_dist and d <= self.dist_thresh:
                best_dist = d
                best_tid = tid
        return best_tid


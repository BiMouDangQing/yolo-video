"""目标运动预测：匀速模型卡尔曼滤波器。

对每个追踪目标维护一个 4 状态 [x, y, vx, vy] 的卡尔曼滤波器，
以检测框中心点为观测，估计速度向量（像素/帧），用于预测移动方向。
"""

from __future__ import annotations

import cv2
import numpy as np


class KalmanTracker:
    """单目标匀速卡尔曼滤波器。

    update(cx, cy) 返回 (vx, vy, ex, ey)：
    - vx / vy：滤波后的速度分量（像素/帧）
    - ex / ey：滤波后的位置估计
    """

    def __init__(self) -> None:
        self._kf = cv2.KalmanFilter(4, 2)
        # 状态转移（匀速模型，dt = 1 帧）
        self._kf.transitionMatrix = np.array(
            [[1, 0, 1, 0], [0, 1, 0, 1], [0, 0, 1, 0], [0, 0, 0, 1]], np.float32
        )
        # 观测矩阵（只观测位置）
        self._kf.measurementMatrix = np.array(
            [[1, 0, 0, 0], [0, 1, 0, 0]], np.float32
        )
        self._kf.processNoiseCov = np.eye(4, dtype=np.float32) * 1e-2
        self._kf.measurementNoiseCov = np.eye(2, dtype=np.float32) * 1e-1
        self._kf.errorCovPost = np.eye(4, dtype=np.float32)
        self._init = False

    def update(self, x: float, y: float) -> tuple[float, float, float, float]:
        meas = np.array([[x], [y]], np.float32)
        if not self._init:
            self._kf.statePost = np.array([[x], [y], [0], [0]], np.float32)
            self._init = True
            return 0.0, 0.0, x, y
        self._kf.predict()
        est = self._kf.correct(meas)
        return float(est[2, 0]), float(est[3, 0]), float(est[0, 0]), float(est[1, 0])

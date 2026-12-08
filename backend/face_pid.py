# -*- coding: utf-8 -*-
"""face_pid — 人脸 PID 平滑跟头（Python 参考实现；固件 vision_pid.cpp 同阈值镜像）。

契约：tests/P4_CONTRACT.md §1（唯一真源；先改契约再改实现）。
`TargetPid`（§4）是绝对目标角（`face_target`）的参考实现，与 FacePid 同阈值。

算法（每帧 update 一次，~50Hz）::

    err ─▶ 一阶低通 (tau=0.15s，滤掉检测噪声/边界翻转)
        ─▶ 迟滞死区：静止需 |filt|>deadzone 才开始动；
           运动中需 |filt|<deadzone-hysteresis 才停下——死区边界来回抖不产生高频翻转
        ─▶ 输出 = 中位 + 符号*(|filt|-deadzone)（比例带，Kp=1）
        ─▶ 夹紧到可执行行程（限位内缩 SAFE_MARGIN，永不越界、永不非有限）

rate 是本帧输出角速度 (deg/s)，与误差正相关（大误差大 rate）。
状态机：无显式态；moving 标志 = 本帧是否离开迟滞带。
"""
from __future__ import annotations

import math

YAW_MIN, YAW_MAX = -128.0, 128.0
PITCH_MIN, PITCH_MAX = 3.0, 65.0
SAFE_MARGIN = 5.0               # 与固件 PROTOCOL 执行余量同口径
TAU_S = 0.15                    # 低通时间常数：检测帧率噪声进不了输出
_KP = 1.0


def _finite(v: float, fallback: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return fallback
    return f if math.isfinite(f) else fallback


class FacePid:
    """死区+迟滞+低通的比例跟头环；输入为视线误差 (deg)，输出绝对位姿。"""

    def __init__(self, limits: dict | None = None,
                 deadzone: float = 3.0, hysteresis: float = 1.5):
        lim = limits or {}
        self.yaw_lo = float(lim.get("yaw_min", YAW_MIN)) + SAFE_MARGIN
        self.yaw_hi = float(lim.get("yaw_max", YAW_MAX)) - SAFE_MARGIN
        self.pitch_lo = float(lim.get("pitch_min", PITCH_MIN)) + SAFE_MARGIN
        self.pitch_hi = float(lim.get("pitch_max", PITCH_MAX)) - SAFE_MARGIN
        self.deadzone = max(0.0, float(deadzone))
        self.hysteresis = max(0.0, float(hysteresis))
        self.yaw = (self.yaw_lo + self.yaw_hi) / 2.0     # 中位起
        self.pitch = (self.pitch_lo + self.pitch_hi) / 2.0
        self._fy = 0.0                                   # 低通后的 yaw 误差
        self._fp = 0.0
        self._moving_y = False
        self._moving_p = False
        self.rate = 0.0

    def update(self, yaw_error: float, pitch_error: float, dt: float) -> dict:
        dt = _finite(dt, 0.0)
        ey = _finite(yaw_error, 0.0)
        ep = _finite(pitch_error, 0.0)

        alpha = dt / (dt + TAU_S) if dt > 0 else 0.0     # dt=0：滤波冻结，输出不动
        self._fy += alpha * (ey - self._fy)
        self._fp += alpha * (ep - self._fp)

        prev_yaw, prev_pitch = self.yaw, self.pitch
        self.yaw = self._axis(self._fy, self.yaw, self.yaw_lo, self.yaw_hi,
                              self._moving_y, center_sign=1.0)
        self._moving_y = self._hysteresis_active(self._fy, self._moving_y)
        self.pitch = self._axis(self._fp, self.pitch, self.pitch_lo, self.pitch_hi,
                                self._moving_p, center_sign=1.0)
        self._moving_p = self._hysteresis_active(self._fp, self._moving_p)

        moved = abs(self.yaw - prev_yaw) + abs(self.pitch - prev_pitch)
        self.rate = moved / dt if dt > 0 else 0.0
        return {"yaw": self.yaw, "pitch": self.pitch,
                "rate": self.rate, "moving": self._moving_y or self._moving_p}

    # ---------- 内部 ----------

    def _hysteresis_active(self, filt: float, was_moving: bool) -> bool:
        """迟滞带：静止态要越过 deadzone 才启动；运动态回到 deadzone-hysteresis 内才停。"""
        stop_level = max(0.0, self.deadzone - self.hysteresis)
        a = abs(filt)
        return a > stop_level if was_moving else a > self.deadzone

    @staticmethod
    def _clamp(v: float, lo: float, hi: float) -> float:
        return lo if v < lo else hi if v > hi else v

    def _axis(self, filt: float, cur: float, lo: float, hi: float,
              active: bool, center_sign: float) -> float:
        if not active:
            return cur                                  # 带内冻结：输出不动
        # 比例带：超出迟滞启动阈的部分映射为位移；中位=lo/hi 中心
        mid = (lo + hi) / 2.0
        level = max(0.0, self.deadzone - self.hysteresis)
        drive = (abs(filt) - level) * _KP * center_sign
        out = mid + math.copysign(drive, filt)
        return self._clamp(out, lo, hi)


class TargetPid:
    """绝对目标角跟头环（PROTOCOL `face_target` / P4_CONTRACT §4）。

    与 FacePid 的区别：输入是目标角而不是视线误差，每拍用**实测位姿**算
    `target - cur`，输出 = 实测 + 限幅步进（不超过 max_rate*dt），死区/迟滞/低通
    与 FacePid 同阈值。固件 `VisionPid::set_target` 按同一算法镜像。
    """

    def __init__(self, limits: dict | None = None,
                 deadzone: float = 3.0, hysteresis: float = 1.5,
                 tau: float = TAU_S, max_rate: float = 60.0):
        lim = limits or {}
        self.yaw_lo = float(lim.get("yaw_min", YAW_MIN)) + SAFE_MARGIN
        self.yaw_hi = float(lim.get("yaw_max", YAW_MAX)) - SAFE_MARGIN
        self.pitch_lo = float(lim.get("pitch_min", PITCH_MIN)) + SAFE_MARGIN
        self.pitch_hi = float(lim.get("pitch_max", PITCH_MAX)) - SAFE_MARGIN
        self.deadzone = max(0.0, float(deadzone))
        self.hysteresis = max(0.0, float(hysteresis))
        self.tau = max(1e-6, float(tau))
        self.max_rate = max(0.0, float(max_rate))
        self.target_yaw = (self.yaw_lo + self.yaw_hi) / 2.0
        self.target_pitch = (self.pitch_lo + self.pitch_hi) / 2.0
        self._fy = 0.0
        self._fp = 0.0
        self._moving_y = False
        self._moving_p = False

    def set_target(self, yaw: float, pitch: float) -> None:
        """绝对目标角，立即夹紧到可执行行程（非有限值取中位，不抛异常）。"""
        mid_y = (self.yaw_lo + self.yaw_hi) / 2.0
        mid_p = (self.pitch_lo + self.pitch_hi) / 2.0
        self.target_yaw = self._clamp(_finite(yaw, mid_y), self.yaw_lo, self.yaw_hi)
        self.target_pitch = self._clamp(_finite(pitch, mid_p), self.pitch_lo, self.pitch_hi)

    def update(self, yaw: float, pitch: float, dt: float) -> dict:
        dt = _finite(dt, 0.0)
        mid_y = (self.yaw_lo + self.yaw_hi) / 2.0
        mid_p = (self.pitch_lo + self.pitch_hi) / 2.0
        cur_y = self._clamp(_finite(yaw, mid_y), self.yaw_lo, self.yaw_hi)
        cur_p = self._clamp(_finite(pitch, mid_p), self.pitch_lo, self.pitch_hi)

        # 误差按实测位姿算；低通与 FacePid 同 tau，dt=0 时冻结。
        ey = self.target_yaw - cur_y
        ep = self.target_pitch - cur_p
        alpha = dt / (dt + self.tau) if dt > 0 else 0.0
        self._fy += alpha * (ey - self._fy)
        self._fp += alpha * (ep - self._fp)

        self._moving_y = self._hysteresis_active(self._fy, self._moving_y)
        self._moving_p = self._hysteresis_active(self._fp, self._moving_p)

        max_step = self.max_rate * max(0.0, dt)
        out_y = self._step(cur_y, self._fy, max_step, self._moving_y,
                           self.yaw_lo, self.yaw_hi, ey)
        out_p = self._step(cur_p, self._fp, max_step, self._moving_p,
                           self.pitch_lo, self.pitch_hi, ep)
        return {"yaw": out_y, "pitch": out_p,
                "moving": self._moving_y or self._moving_p}

    # ---------- 内部 ----------

    def _hysteresis_active(self, filt: float, was_moving: bool) -> bool:
        stop_level = max(0.0, self.deadzone - self.hysteresis)
        a = abs(filt)
        return a > stop_level if was_moving else a > self.deadzone

    def _step(self, cur: float, filt: float, max_step: float,
              active: bool, lo: float, hi: float, err: float | None = None) -> float:
        if not active:
            return cur                                   # 到点保持：跟随实测，不抖不回中
        if err is not None and filt * err <= 0.0:
            return cur                                   # 滤波方向已与真误差相反：停在目标处，绝不反向爬
        level = max(0.0, self.deadzone - self.hysteresis)
        step = min((abs(filt) - level) * _KP, max_step)
        if err is not None:
            step = min(step, abs(err))                   # 步长不超过到目标的真实距离，不越过目标
        return self._clamp(cur + math.copysign(step, filt), lo, hi)

    @staticmethod
    def _clamp(v: float, lo: float, hi: float) -> float:
        return lo if v < lo else hi if v > hi else v

# -*- coding: utf-8 -*-
"""daypart — 时段判定的唯一真源（PC 本地时钟；设备无 RTC）。

app.py 的模块级 NIGHT_* 可被 /night 路由和测试 monkeypatch，所以这里的函数
接受显式覆盖参数；不传就读本模块的环境默认值。语音通路（voice_assistant）
不需要 app 的调试开关，直接调用本模块即可，避免反向 import app 的分层倒置。
"""
from __future__ import annotations

import os
import time
from typing import Optional

NIGHT_START = int(os.environ.get("STACKCHAN_NIGHT_START", "23"))
NIGHT_END = int(os.environ.get("STACKCHAN_NIGHT_END", "7"))
NIGHT_DISABLE = os.environ.get("STACKCHAN_NIGHT_DISABLE", "") == "1"


def night_now(ts: Optional[time.struct_time] = None, *, start: int | None = None,
              end: int | None = None, disabled: bool | None = None) -> bool:
    """True when the local clock is inside the deep-night window."""
    s = NIGHT_START if start is None else int(start)
    e = NIGHT_END if end is None else int(end)
    off = NIGHT_DISABLE if disabled is None else bool(disabled)
    hour = (ts or time.localtime()).tm_hour
    if off:
        return False
    if s == e:
        return False
    if s < e:
        return s <= hour < e
    return hour >= s or hour < e


def band_of(hour: int) -> str:
    """非深夜时段的客观分档：清晨/白天/傍晚（边界 5/8/17/21）。"""
    if 5 <= hour < 8:
        return "清晨"
    if 17 <= hour < 21:
        return "傍晚"
    return "白天"


def period_now(ts: Optional[time.struct_time] = None, *, start: int | None = None,
               end: int | None = None, disabled: bool | None = None) -> str:
    """N55 时段四档：清晨/白天/傍晚/深夜。"""
    t = ts or time.localtime()
    if night_now(t, start=start, end=end, disabled=disabled):
        return "深夜"
    return band_of(t.tm_hour)

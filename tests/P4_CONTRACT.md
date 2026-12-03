# P4 验收契约（测试先行 · 待开发对齐）

> 状态：**测试先行草稿**。P4 以固件（`firmware/main/motion.cpp`、`vision_pid.cpp`）为主，
> pytest 无法直测 C++，故约定后端/工具侧提供**同算法的 Python 参考实现**，供本套件做
> 破坏性边界门禁；固件侧用同一组阈值做镜像。模块缺失时 `importorskip` 跳过，落地即激活。

模块位置：

- `backend/face_pid.py`
- `backend/teach_replay.py`
- `backend/video_stream.py`

---

## 1. `face_pid` — 人脸 PID 跟头（死区 / 防抖 / 限位防撞）

```python
class FacePid:
    def __init__(self, limits: dict | None = None,
                 deadzone: float = 3.0, hysteresis: float = 1.5): ...
    def update(self, yaw_error: float, pitch_error: float, dt: float) -> dict: ...
    # 返回 {"yaw": float, "pitch": float, "rate": float, "moving": bool}
```

**硬性保证**：

1. **死区不抖**：`|error| <= deadzone` 时 `moving is False`，输出角度不变化（不追指标）。
2. **防抖/迟滞**：在 `deadzone ± hysteresis` 附近来回抖动时，不得产生高频正负翻转
   （连续帧方向切换次数受控）。
3. **限位防撞**：任何误差下输出夹紧在 `limits`（默认 yaw ±128°、pitch 3..87°），
   并保留安全余量；永不越界。
4. **比例响应**：大误差的 `rate` 明显大于小误差（正相关、不反向）。
5. **鲁棒**：`dt=0`、NaN/Inf 误差不得崩溃或输出非法值。

---

## 2. `teach_replay` — 手掰示教关键帧录制回放

```python
class TeachReplay:
    def __init__(self, *, max_frames: int = 2000): ...
    def record(self, yaw: float, pitch: float, t: float | None = None) -> int: ...
    def clear(self) -> None: ...
    def __len__(self) -> int: ...
    def play(self, elapsed_s: float) -> dict: ...   # 按时间取样，返回 {"yaw","pitch"}
```

**硬性保证**：

1. **回放插值**：两帧之间按时间线性/平滑插值，端点精确命中录制值。
2. **边界保持**：`elapsed` 早于首帧→保持首帧；晚于末帧→保持末帧（不越界、不抖动）。
3. **无序时间戳**：时间戳乱序被规范化（排序）或拒绝，回放不产生倒退抖动。
4. **空/单帧**：空录制 `play` 不崩溃（返回中位或 no-op）；单帧回放恒为该帧。
5. **容量上限**：超过 `max_frames` 时拒绝或丢弃最旧帧，内存不无界增长。

---

## 3. `video_stream` — 第一人称视频流断连恢复

```python
class VideoStream:
    def __init__(self, *, max_retries: int = 5, backoff: float = 0.5): ...
    def on_frame(self, data: bytes) -> None: ...
    def on_disconnect(self) -> float: ...   # 返回下次重试延迟（秒）
    def on_connect(self) -> None: ...
    @property
    def state(self) -> str: ...             # idle|connecting|live|backoff|failed
```

**硬性保证**：

1. **在线/离线切换**：收到帧→`live`；断开→`backoff`；重连成功→`live`。
2. **指数退避**：连续断开时重试延迟单调不减，且有上限（不无限增长）。
3. **重试上限**：达到 `max_retries` 后进入 `failed`，停止无限重试。
4. **抖动不泄漏**：快速 connect/disconnect 交替 N 次，不遗留未完成的异步任务/句柄。
5. **空帧**：空 `data` 不崩、不计为有效帧。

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
3. **限位防撞**：任何误差下输出夹紧在 `limits`（默认 yaw ±128°、pitch 3..73°），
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

---

## 4. `vision_pid` — 绝对目标角 `face_target`（2026-12-05，T3）

固件实现为 `VisionPid::set_target(yaw, pitch)`，阈值与上面 `face_pid` 同一组；本节的
Python 参考实现是 `backend/face_pid.TargetPid`，pytest 用同一组用例做边界门禁，
C++ 侧同算法镜像。

```python
class TargetPid:
    def __init__(self, limits: dict | None = None,
                 deadzone: float = 3.0, hysteresis: float = 1.5,
                 tau: float = 0.15, max_rate: float = 60.0): ...
    def set_target(self, yaw: float, pitch: float) -> None: ...   # 绝对目标角
    def update(self, yaw: float, pitch: float, dt: float) -> dict: ...
    # 返回 {"yaw": float, "pitch": float, "moving": bool}
```

**硬性保证**：

1. **目标角语义**：`set_target` 存的是绝对目标角（不是误差），立即夹紧到可执行行程；
   运行时软限位（堵转收窄、低电量收窄）收窄后同样生效。
2. **收敛**：每拍按**实测位姿**算误差 `target - cur`，一阶低通 `tau=0.15s`，
   死区 3.0° / 迟滞 1.5°，输出 = 实测 + 限幅步进，步进不超过 60°/s（与示教回放同限速），
   永不越界、永不非有限。
3. **到点保持**：进入死区后输出跟随实测位姿（原地保持），`moving is False`，
   但控制权仍在 `face_target` 手里——不抖、不回中、不让呼吸抢走。
4. **断供交还**：连续 500ms 无新 `face_target`，`tick` 返回 false 并退出目标模式，
   位姿保持不动，回 idle。
5. **与 `face{on}` 互斥**：两条路径共用同一个 `VisionPid`，同一时刻只有一种驱动；
   `face_target` 到达时先退出设备端跟头（不再消费 `provide_error` 帧）。
6. **单写者 / 人类优先 / safe**：输出仍从控制核 tick 的同一 submit 点进入；
   合法 `cmd` 立即退出目标模式；`mode=safe` 时全停并锁定保持。
7. **非法值**：非数字 `E_INVALID_TYPE`、NaN/Inf `E_NOT_FINITE`、行程外
   `E_OUT_OF_RANGE`，整帧拒收，不得部分执行。
8. **`provide_error` 保留**：设备端摄像头检测（`provide_error`）仍走原误差路径，
   供固件内跟踪使用；`face_target` 不采用「后端换算误差下发」的备选方案
   （跨链路延迟会漂）。

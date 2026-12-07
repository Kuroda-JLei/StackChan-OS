# StackChan-OS 测试基建

真机没到位之前，先用模拟器把 P0/P1 的验收标准变成可执行断言。所有结论都必须由这里的脚本跑出来，不接受口头汇报。

## 目录

```
tests/
  PROTOCOL.md              设备协议契约（WS + 串口），改协议先改这里
  simulator/               虚拟 StackChan 硬件（WS 服务 + 串口线协议 + 舵机物理 + 心跳 + 互斥）
  test_p0_*.py             P0 自动化用例
  run_p0.py                P0 一键实测，输出可直接引用的数据
  test_p2_sim.py           P2 模拟器验收（event 帧 / rgb 0..5 / emotion / night / 低电量）
  P3_CONTRACT.md           P3 验收契约（ai_brain / memory_store / voice_pipeline 测试先行，待开发对齐）
  test_p3_ai_brain.py      P3 结构化 JSON 回复校验 + LLM 故障/注入兜底（模块缺失自动 skip）
  test_p3_memory_store.py  P3 SQLite 记忆持久化 + 好感度夹紧 + 并发/坏库边界
  test_p3_voice_pipeline.py P3 mock 语音 + 打断（barge-in）边界
  P4_CONTRACT.md           P4 验收契约（face_pid / teach_replay / video_stream 测试先行）
  test_p4_face_pid.py      P4 人脸跟头 PID 死区/防抖/限位防撞边界
  test_p4_teach_replay.py  P4 手掰示教关键帧录制/回放边界
  test_p4_video_stream.py  P4 第一人称视频流断连恢复状态机
  dev_up.py                本地全链路一键启动（模拟器 + 后台 + 网页）
  smoke_start.py           一键启动脚本冒烟（三端就绪 + 经后台跑一次 P2 往返）
  run_regression.py        一键全链路回归（起三件套 → 桌面/iPhone 点击 → P1 → 情绪联调 → 端到端用户旅程 → 机身屏审美 → 截图 → 收尾）
  p1/cdp.js                极简 Chrome DevTools 客户端（不依赖 puppeteer）
  p1/click_regression.js   真鼠标/触摸点击回归（灯效/亮度/表情/归中/摇杆方向与 40Hz 节流/抽屉）
  p1/user_journey.js       端到端用户旅程（在线→进操控→画圆/慢调/急停→设备侧到位→Home 回正→注入摇晃摸头
                           看设备侧表情→灯光/动作/表情库/声音→断网不下发并重连→聊天→无报错/卡顿/内存泄漏），
                           桌面+iPhone 各一遍（2026-12-07 按当前 web/ 重写）
  p1/check_emotion_sync.mjs 设备侧情绪是否被前端同步且不抛异常（2026-12-07 起不再等 idle→sleepy）
  p1/screen_audit.js       机身 320x240 屏审美三条红线量化门禁（去状态栏/表情占比/锐利灵动，直接量 canvas 像素）
  p1/fw_display_audit.py   固件侧同一组红线的源码级门禁（render_face 不得常驻状态/双眼占比/无模糊）
  p1/p1_checks.js          P1 检查项：帧率 / 触控 / 断网不下发 / 急反向
  p1/run_p1.js             P1 一键跑
  p1/capture.js            三视图截图留档（桌面 / iPhone 390x844 / 机身屏幕 320x240）
  p1/selftest.html         自检页，用来验证 P1 脚本本身是有效的
```

## 怎么跑

```bash
# 全链路回归（推荐；端口被占用会自动 +1，跑完自动收尾）
py -3.12 tests/run_regression.py
py -3.12 tests/run_regression.py --skip p1,shots     # 只跑点击回归
py -3.12 tests/run_regression.py --skip journey,aesthetic    # 不跑端到端旅程与审美门禁
py -3.12 tests/run_regression.py --skip desktop,mobile,p1,emotion,journey,aesthetic   # 只重拍截图

# 单项脚本（需先起三件套，见下方“真后台联调”）
node tests/p1/user_journey.js --url "http://127.0.0.1:8080/?test=1&ws=ws://127.0.0.1:8765/ws" \
  --sim-ws ws://127.0.0.1:8799 --state http://127.0.0.1:8765/state [--mobile]
node tests/p1/check_emotion_sync.mjs --url "http://127.0.0.1:8080/?test=1&ws=ws://127.0.0.1:8765/ws" --state http://127.0.0.1:8765/state
node tests/p1/screen_audit.js --url http://127.0.0.1:8080/screen.html

# P0（默认 39 个用例，30 秒内跑完）
python -m pytest
python -m pytest -m "not slow"          # 跳过 30s 长跑
STACKCHAN_SLOW=1 python -m pytest tests/test_p0_latency.py   # 带 30s 长跑

# P0 实测报告（换 --ws 即打真机后台）
python tests/run_p0.py
python tests/run_p0.py --ws ws://192.168.1.9:8765

# P1（真页面还没有时，先用自检页验证脚本本身）
node tests/p1/run_p1.js --url "file:///D:/jss18/AI/StackChan-OS/tests/p1/selftest.html"
node tests/p1/run_p1.js --url http://127.0.0.1:8080 --headed

# P1 视觉留档：桌面 / iPhone 390x844 / 机身屏幕 320x240
node tests/p1/capture.js --url http://127.0.0.1:8080/ --screen-url http://127.0.0.1:8080/screen.html
```

真后台联调（模拟器当设备）：
```bash
python tests/simulator/stackchan_sim.py --ws-port 8799 --serial-port 8766
# 另开一个窗口，cwd=backend
STACKCHAN_LINK=tcp:127.0.0.1:8766 python -m uvicorn app:app --port 8765
python tests/run_p0.py --ws ws://127.0.0.1:8765/ws
```

## P0 覆盖点 → 用例

| 验收项 | 用例 |
|---|---|
| 非法角度拒收（-1/181/9999/NaN/null/字符串/布尔/缺轴） | `test_p0_servo_safety.py` |
| 安全余量夹紧、急反向不越界 | 同上 |
| 洪泛限速 ≤50Hz、队列深度 1、不积压 | `test_p0_rate_limit.py` |
| 延迟 P95 <100ms、30s 长时间不漂移 | `test_p0_latency.py` |
| 心跳 3.5s 超时进 safe（保持姿态）、持续心跳不误判 | `test_p0_heartbeat.py` |
| 双客户端互斥、主控断开交接 | `test_p0_mutex_reconnect.py` |
| 断线重连 <2s | 同上 |
| 串口线协议与 WS 行为一致 | `test_p0_serial.py` |

## P1 页面契约

用例通过 CDP 驱动真实 Chrome（iPhone 视口 + 触摸仿真 + 断网仿真），页面需要提供：

| 契约 | 用途 |
|---|---|
| `#joystick` 或 `[data-testid="joystick"]` | 摇杆元素，必须有 `touch-action: none` |
| `window.__stackchanChat.getState().manualCount` | 真实下发帧数（只在真发出 cmd 帧时 +1；离线/观察者/回复中不动） |
| `window.__stackchanChat.getState().pose`：`{yaw, pitch}` | 核对下发目标是否越界 |
| `window.__stackchanChat.getState().deviceConnected` | 断网检测（断网不锁摇杆：只做本地预览，且一帧都不下发） |
| `window.__stackchanChat.getRobotState().fps` | 页面自报帧率（与 rAF 实测取小值） |

钩子必须真的暴露，不能用假数据（2026-12-07 起页面无条件暴露 `window.__stackchanChat`，`?test=1` 不再是开关）。

检查项结果三态：PASS / FAIL / **NOT_READY**（页面还没做出来，不算通过）。

## 已知限制

- Windows 的 asyncio/线程定时器粒度约 15.6ms，模拟器执行频率实测 27~31Hz（限速上限 50Hz，不影响"不超限"的判定）。Linux 构建机上会更接近 50Hz。
- 模拟器只做运动学：没有舵机电流、堵转、PWM 抖动。堵转保护必须真机验。
- 延迟测的是"客户端发出 → 设备受理"的 RTT，不含机械到位时间。真机在局域网内跑 `run_p0.py --ws` 才有意义。

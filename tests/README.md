# StackChan-OS 测试基建

真机没到位之前，先用模拟器把 P0/P1 的验收标准变成可执行断言。所有结论都必须由这里的脚本跑出来，不接受口头汇报。

## 目录

```
tests/
  PROTOCOL.md              设备协议契约（WS + 串口），改协议先改这里
  simulator/               虚拟 StackChan 硬件（WS 服务 + 串口线协议 + 舵机物理 + 心跳 + 互斥）
  test_p0_*.py             P0 自动化用例
  run_p0.py                P0 一键实测，输出可直接引用的数据
  p1/cdp.js                极简 Chrome DevTools 客户端（不依赖 puppeteer）
  p1/p1_checks.js          P1 检查项：帧率 / 触控 / 断网锁 / 急反向
  p1/run_p1.js             P1 一键跑
  p1/selftest.html         自检页，用来验证 P1 脚本本身是有效的
```

## 怎么跑

```bash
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
| `[data-testid="conn-status"]`，`data-state="online|offline"` | 断网检测 |
| 摇杆断线时 `data-disabled="true"`（或 aria-disabled） | 防盲操 |
| `window.__stackchanTest.commands`：`[{t, yaw, pitch}]` | 核对下发指令是否越界 |
| `window.__stackchanTest.fps` | 页面自报帧率（与 rAF 实测取小值） |

钩子只在 `?test=1` 时开启也可以，脚本会带上该参数——但必须真的暴露，不能用假数据。

检查项结果三态：PASS / FAIL / **NOT_READY**（页面还没做出来，不算通过）。

## 已知限制

- Windows 的 asyncio/线程定时器粒度约 15.6ms，模拟器执行频率实测 27~31Hz（限速上限 50Hz，不影响"不超限"的判定）。Linux 构建机上会更接近 50Hz。
- 模拟器只做运动学：没有舵机电流、堵转、PWM 抖动。堵转保护必须真机验。
- 延迟测的是"客户端发出 → 设备受理"的 RTT，不含机械到位时间。真机在局域网内跑 `run_p0.py --ws` 才有意义。

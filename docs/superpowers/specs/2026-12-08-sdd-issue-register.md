# StackChan-OS 全量问题、改进点与测试矩阵台账（2026-12-08）

> **文档定位**：本文件为当前仓库（`feat/p4-devtools`）的**唯一问题总表与整改测试基线**，汇总三路来源：
> 1. [2026-12-08-sdd-current-symptoms.md](file:///D:/jss18/AI/StackChan-OS/docs/superpowers/specs/2026-12-08-sdd-current-symptoms.md)（已登记条目通过 ID 交叉引用，不重复复制正文，避免双源漂移）；
> 2. 2026-12-08 00:5x 设备重启后的实时只读快照与现场反馈；
> 3. 本轮对固件、后端、前端、协议、构建脚本与项目文档的交叉静态审计。
>
> **铁律**：未在真机跑过或缺少硬件实测的条目一律标为 `未验证`；本文件仅作台账与规格基线，不代表代码已修改。

---

## §0 取证基线与环境现状

### 0.1 自动化门禁基线（2026-12-08 整改收尾实测）
- `pwsh ./test.ps1 -SkipFirmware`：**退出码 0 / ALL GREEN**
  - `pytest`：**596 passed, 2 skipped**（41.51s，解释器 `C:\Users\jss18\AppData\Local\Programs\Python\Python312\python.exe`）
  - `run_p0 --ws`：**10/10 PASS**
  - `smoke_start`：**3/3 PASS**
- 固件编译门禁：`pwsh ./flash.ps1 -BuildOnly -IdfPath C:\esp-idf -IdfToolsPath C:\Espressif -BuildDir <仓库绝对路径>\.tmp\fw-build-v54 -Sdkconfig <仓库绝对路径>\.tmp\sdkconfig.v54` → **退出码 0**，0 error，`stackchan-os.bin` 0x108480 字节（app 分区余 74%）；`firmware/build/` 未动。
- 前端隔离端口审计（不碰 8765/8094）：`screen_audit` 101/101、`face_gaze_audit` 37/37、`chat_checks` 45/45、`joystick` 10/10、`run_p1` 5/5、`fe_regression` 10/10，控制台 0 报错。
- 注：用 `C:\Espressif\tools\python\python.exe`（Python 3.11）加 `--noconftest` 跑 `test_action_registry.py` 时因缺 `fastapi` 报 2 例失败，属环境假红，不计入代码缺陷。
- 2026-12-08 晚（俯仰上限 73°→65° + `FW-9…FW-12`）复跑含固件编译的完整门禁：`pwsh ./test.ps1 -IdfPath C:\esp-idf -BuildDir <仓库绝对路径>\.tmp\fw-build-v54 -Sdkconfig <仓库绝对路径>\.tmp\sdkconfig.v54` → **退出码 0 / ALL GREEN**；`idf.py build` 0 error，`stackchan-os.bin` 0x108660 字节（app 分区余 74%）；pytest 596 passed 2 skipped、`run_p0 --ws` 10/10、`smoke_start` 3/3。

### 0.2 常驻 8765 快照对比（未碰 8094；2026-12-08 18:50 为让设备停转发过一帧 `cmd`）

| 观测时机 | `/healthz` 关键字段 | `/state` 关键字段 | 结论 |
|---|---|---|---|
| 重启前（`t=2233.94s`） | `device_connected=true`, `controller=false`, `clients=0`, `cmd_sent=1043` | `yaw=-53.125`, `target_yaw=34`, `pitch=43.125`, `pitch_hi=82`, `fb_ok=37362`, `fb_fail=2`, `fb_streak=0`, `servo_scan=2`, 无 `wr_att`/`tx_ok` | 设备在线但头不跟目标；固件与 8765 均为旧版 |
| 设备重启后（`t=34.22s`） | `device_connected=true`, `controller=false`, `clients=0`, `cmd_sent=1043` | `yaw=3.125`, `pitch=63.75`, `target_pitch=45.80`, `smooth_pitch=45.04`, `pitch_hi=82`, `night=true`, `muted=true`, `backlight=15`, `fb_ok=243`, `fb_fail=113`, `fb_streak=113`, `tick_hz=94`, `tick_ms=21.691`, `servo_scan=2` | **设备已重启，8765 后端未重启**（`cmd_sent` 仍 `1043`）；固件仍旧版；开机 `243` 次反馈成功后出现连续 `113` 次丢包（间歇性故障） |
| 2026-12-08 18:47–18:51（老板反馈「总是转来转去、很吵」） | `device_connected=true`, `controller=true`, `clients=3`, `cmd_sent=1043` | 24s 采样：`target_yaw` `-68.56` → `0/45`（`motion=look`）→ `-66.74` → `-70.88`（`motion=look`）；`pitch_hi=82`，仍无 `wr_att`/`tx_ok` | `cmd_sent` 全程 `1043` = 后台一帧没发，噪声源是固件待机张望 IdleMotion；固件仍是 12-07 白天那版（`pitch_hi=82`、无写总线计数） |

- **18:50 让设备停转**：设备随后自行重启（`t` 从 1589s 归零），重启后经 `/ws` 接管 controller 发了一帧普通 `cmd {yaw:0, pitch:45}`（**不带** `center`，进入 W9b 手动保持态，待机张望永久让位）。复测连续 21s `target=(0,45)` 不动、`motion` 恒 `idle`，不再出现 `look`；保持期间 `yaw` 在 `0.625/-0.625/0` 之间跳（±1~2 格），即上力保持的 PID 微抖，对应老板说的「底部座机还是会影响头部转动、会响」。这帧 `cmd` 可逆：触摸/摇晃/拿起或网页「回正」会解除保持态，旧固件上待机张望会重新开始，根治要烧录本轮固件。

### 0.3 字段约定
- **状态取值**：`已实测`（运行期真实输出证实）、`已静态核实`（源码行直接核对，未上机实测）、`未验证`（缺真机/串口/烧录实测）、`已修（本轮）`（本轮已改代码并过桌面门禁或固件编译门禁；真机效果仍按 `未验证` 计，不得写成通过）。
- **症状文档引用约定**：`[症状Doc: 症状 X]` / `[症状Doc: A1–A10]` / `[症状Doc: B1–B6]` / `[症状Doc: 三-X]` 指向 [2026-12-08-sdd-current-symptoms.md](file:///D:/jss18/AI/StackChan-OS/docs/superpowers/specs/2026-12-08-sdd-current-symptoms.md)。

---

## §1 P0 前置阻塞（不解除则真机修复无法生效）

| ID | 严重度 | 位置 | 证据 | 状态 | 来源 | 依赖 | 验收标准 (DoD) |
|---|---|---|---|---|---|---|---|
| `P0-1` | **阻塞** | `[症状Doc: 症状 7, A1, A7]` | `/state` 无 `wr_att`/`wr_skip`/`wr_keep`/`tx_ok`/`tx_drop`；`pitch_hi=82`（旧 `87-5`）；远程复位（esptool 三种策略）连不上芯片 | `已实测` | 症状文档 + 重启实测 | 需物理断电重插 + 烧录 | 烧录最新固件后 `/state` 出现写总线/串口计数且 `pitch_hi=60`（`65-5`） |
| `P0-2` | **阻塞** | `[症状Doc: 症状 5, A8]` | 8765 `/healthz` 重启设备前后 `cmd_sent` 均停在 `1043`，12-07 后端修复未在 8765 进程生效 | `已实测` | 症状文档 + 重启实测 | 需重启 8765 进程 | 重启 8765 后加载最新 `backend/` 代码，`/healthz` 与新功能链路可测 |
| `P0-3` | **阻塞** | [IMPOSSIBLE.md:7](file:///D:/jss18/AI/StackChan-OS/IMPOSSIBLE.md#L7) / [PROGRESS.md:41](file:///D:/jss18/AI/StackChan-OS/PROGRESS.md#L41) vs `/state` | 设备重启 `34.2s` 时 `servo_scan=2`、`fb_ok=243` 后突发 `fb_fail=113`、`fb_streak=113`、`tick_hz=94`、`tick_ms=21.691`（间歇性连续丢包；根因未验证） | `已实测`（现象）/ `未验证`（根因） | 本轮重启实测 | 需新固件计数 + 真机串口复测（需老板授权） | 区分「物理总线掉线/供电跌落/写打死总线」，连续 10 分钟 `fb_streak=0` |

---

## §2 舵机、控制与硬件链路问题（Firmware）

### 2.1 症状文档已登记项（交叉引用）
- **头部卡死不跟随目标**：`[症状Doc: 症状 1, A2, B1]`（`control.cpp:1280-1286`, `:1149-1155`, `:47-51`）
- **抚摸头部不蹭手 / 400ms 首响应延迟**：`[症状Doc: 症状 2, A5, B2]`（`control.cpp:986, 989, 1506`）
- **运行时从不卸力，手掰不动**：`[症状Doc: 症状 3, A3]`（`main.cpp:155-157`, `servo_bus.cpp:84`, `motion.cpp:54`）
- **舵机声音大（速度参数 0 + 不卸力 + 1s 保活）**：`[症状Doc: 症状 4, A4, B4]`（`servo_bus.cpp:98-99`, `control.cpp:47-51`）
- **俯仰限位口径不一致 & `zero_pitch=620` 未目视标定**：`[症状Doc: 症状 6, A7, B3]`
- **`motion` 错误帧不带 `id`**：`[症状Doc: A9]`（`control.cpp:761`）
- **相机 `138240 vs 153600`**：`[症状Doc: B5]`
- **板载麦/喇叭不可用**：`audio_link.cpp` 仅空骨架 `IDLE`，`hardware_pins_verified_` 未核验，当前只能靠电脑浏览器出声（来源：用户现场摘要 / `PROGRESS.md` 待办 4）。

### 2.2 本轮新发现问题（Firmware）

| ID | 严重度 | 位置 | 证据 | 状态 | 来源 | 依赖 | 验收标准 (DoD) |
|---|---|---|---|---|---|---|---|
| `FW-1` | **高** | [control.cpp:825-827](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L825-L827), [control.cpp:1170-1172](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L1170-L1172) | `night` 切换与 `battery_low` 事件在持有 `std::lock_guard<std::mutex> lk(mtx_)` 时直接循环调用 `kv.second.send(...)`。若为 `tcp_send` 会取 `s_tx_mtx` 并调 lwIP 阻塞 `send()`/`shutdown()`，阻塞发生时 100Hz `tick()`、`state_task`、`ui_task` 整链卡死 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过；真机需烧录后复测 | 事件全部入 `deferred_ev` 或锁外队列发送，持 `mtx_` 期间零网络/串口 I/O |
| `FW-2` | **高** | [control.cpp:958-979](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L958-L979), [control.cpp:1099-1107](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L1099-L1107) | `motion_.target()` 与 `vision_.tick()` 写入 `pend_yaw_`/`pend_pitch_` 时未设置 `slew_dps_`；下游 `Spring2` 直接用遗留 `slew_dps_`（如 `IdleMotion` 的 `40°/s` 或回正的 `25°/s`），把后续动作和视觉跟踪错误限速 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过；限速效果需真机复测 | `motion` 与 `vision` 驱动路径显式设定目标 `slew_dps_`，不再继承上一动作残值 |
| `FW-3` | **中** | [control.cpp:1502-1535](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L1502-L1535) | `on_touch` 在边缘保存 `pet_prev_emotion_ = emotion_`（可能是 `dizzy`/`surprised` 瞬时态），松手恢复时把 `emotion_transient_` 设为 `false`，永久锁死瞬时表情；且 `:1521`/`:1532` 改 `rgb_preset_` 未判断 `night_`，会顶掉夜间月光灯效 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过；表情与灯效需真机复测 | 若摸前为瞬时态则松手回 `neutral`（或保留剩余计时）；`night_` 为真时保持 `rgb_preset_=5` |
| `FW-4` | **中** | [usb_net.cpp:167,200](file:///D:/jss18/AI/StackChan-OS/firmware/main/usb_net.cpp#L167-L200) | `:167` 配置 `ESP_NETIF_NETSTACK_DEFAULT_ETH`，其 DHCP 事件为 `IP_EVENT_ETH_GOT_IP`，但 `:200` 监听的是 `IP_EVENT_STA_GOT_IP`，`on_got_ip` 永不触发，`usb_net_ip()` 恒为 `"0.0.0.0"` | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过；取 IP 需真机 USB NCM 复测 | 改为监听 `IP_EVENT_ETH_GOT_IP` 并验证 `usb_net_ip()` 返回有效 IP |
| `FW-5` | **中** | [transport_serial.cpp:18-56](file:///D:/jss18/AI/StackChan-OS/firmware/main/transport_serial.cpp#L18-L56) | `serial_log_bridge`（`esp_log_set_vprintf` 钩子）绕过 `s_tx_mtx` 直接写 USB-Serial-JTAG，多任务 `ESP_LOG*` 可插断 JSON 帧；且 `:51-52` 声称 ISR 安全但 `usb_serial_jtag_write_bytes` 非 ISR 安全 API | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过；不打断 JSON 行需串口抓包复测 | 日志输出加非阻塞缓冲/互斥或明确隔离，不打断完整 JSON 行；禁止 ISR 路径调用 |
| `FW-6` | **中** | [transport_tcp.cpp:48-76](file:///D:/jss18/AI/StackChan-OS/firmware/main/transport_tcp.cpp#L48-L76) | 64 位 `s_client_last_ms` 在 `serve_client`（`:76`）无锁写、`tcp_send`（`:61`）持 `s_tx_mtx` 写、`server_task` 持 `s_state_mtx` 读，32 位 ESP32-S3 上存在撕裂与竞态 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过 | `s_client_last_ms` 改为 `std::atomic<uint64_t>` 或统一锁保护 |
| `FW-7` | **中** | [audio_link.h:30,40-42](file:///D:/jss18/AI/StackChan-OS/firmware/main/audio_link.h#L30-L42) | `AudioRing` 的 `head_`/`tail_`/`read_off_` 非 `std::atomic`，双核缺内存序保证；且 `abort_play()` 从控制任务调 `reset()` 与消费任务 `pop()` 并发修改下标；且 `reset()` 会清零 `dropped_`，barge-in 与 stop/start 后丢帧统计丢失 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过；音频链路仍是空骨架，行为无法在桌面验证 | SPSC 改用 `std::atomic` acquire/release，停止播放走原子标志由消费端安全复位 |
| `FW-8` | **低-中** | [camera_link.cpp:236](file:///D:/jss18/AI/StackChan-OS/firmware/main/camera_link.cpp#L236) vs [vision_pid.cpp:158-160](file:///D:/jss18/AI/StackChan-OS/firmware/main/vision_pid.cpp#L158-L160)；[axp2101.cpp:21-32](file:///D:/jss18/AI/StackChan-OS/firmware/main/axp2101.cpp#L21-L32)；`control.cpp` 多处 `error_json` | 1) 板载手势跟踪假设俯仰中位 `45°`，`VisionPid` 按 `8..68` 算中位 `38°`，两者口径不一致（差 7°），实际偏置量未验证；2) `AXP2101::init` 探测失败未清 `dev_=nullptr`，后续 1Hz 持续发失败 I2C；3) `face`/`face_pose`/`motion`/`wifi_cfg` 等其余错误/ack 回执同样传 `nullptr` 缺 `id` | `已修（本轮）`；编译门禁通过，真机 `未验证` | 本轮审计 | 编译门禁已过；(a) 偏置量需真机确认 | 统一俯仰中位口径；I2C 探测失败释放/置空 `dev_`；全量错误/ack 回执透传请求 `id` |

---

| `FW-9` | **高** | [control.cpp:1085-1113](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L1085-L1113), [control.h:196](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.h#L196) | 待机张望 IdleMotion 写死每 4~8s 触发一次：50% 环视 ±30~70°、30% 微观察、10% 快瞥 ±50~80° 且 120°/s。摆在桌上什么都不干也一直甩头，很吵；2026-12-08 实测 24s 内 `target_yaw` 从 -68 跳到 0/45 再跳到 -70，`motion=look` 两次出现，`cmd_sent` 全程 1043 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 老板 2026-12-08「闲时不动就好」 | 编译门禁已过；真机需烧录后复测 | 默认不排程（`state.idle_motion=false`），`config.idle_motion=true` 才开；开启后 15~30s 一次、只做 ±8~18° 微望、25°/s，环视与快瞥不再使用 |
| `FW-10` | **高** | [control.cpp:1033-1050](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L1033-L1050) | 摸头 HeadPet 每 0.9~1.8s 在三档差别很大的动作间随机跳（A 抬头 +15~25°／B 低头 -0~5° 并左右甩 ±15°／C 仰头 +25~40°），速度 60°/s；从 +40° 砸到 -5° 再扭 15°，手心底下像抽动；叠加旧固件 87° 上限会仰成近似直角 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 老板 2026-12-08 手感反馈 | 编译门禁已过；触感需真机复测 | 两档小幅同向蹭手（80% 轻蹭 pitch+6~12°、左右 ±5~8°；20% 惊喜 pitch+12~15°、左右 ±3°），独立速度档 `kSlewRubDps=30°/s`，间隔 1.5~2.5s，去掉低头反向档 |
| `FW-11` | **高** | [control.cpp:1157-1192](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L1157-L1192), [control.cpp:891-908](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L891-L908) | 除示教外永远 100% 上力死锁 + 1s 保活重发，线圈持续啸叫、手掰不动；实测保持期间 `yaw` 在 0.625/-0.625/0 之间来回跳（±1~2 格），就是上力保持的 PID 微抖 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 老板 2026-12-08「座机还是会影响头部转动、会响」 | 编译门禁已过；**需真机确认俯仰轴断力矩后是否下垂** | 目标与输出都稳定 400ms 后断两轴力矩；新目标当拍重新上力并先读实际位置对齐；`state.relaxed`/`relax_cnt` 可观测；`config.torque_relax=false` 可关；safe 态不卸力 |
| `FW-12` | **中** | [servo_bus.cpp:93-116](file:///D:/jss18/AI/StackChan-OS/firmware/main/servo_bus.cpp#L93-L116), [servo_bus.h:12-24](file:///D:/jss18/AI/StackChan-OS/firmware/main/servo_bus.h#L12-L24) | `set_targets_deg` 给 `WritePos` 的速度参数写死 0（0 = 不限速，满功率硬冲），齿轮齿隙共振出高频声 | `已修（本轮）`；编译门禁通过，真机 `未验证` | 老板 2026-12-08 噪音反馈 | 编译门禁已过；**速度单位与「到达时间≠0 时是否生效」均未验证** | 按当前速度档写 `speed = 档位角速度 × 16/5`（raw 格/秒），换算收在 `ServoBus::speed_from_dps` 一处；真机若仍啸叫可把 `kGlideMs` 置 0 让速度寄存器生效 |
| `FW-13` | **中** | [robot_3d.js:290,464](file:///D:/jss18/AI/StackChan-OS/web/js/robot_3d.js#L290), [actions.v1.json:81](file:///D:/jss18/AI/StackChan-OS/protocol/actions.v1.json#L81), [vision_pid.h:65-66](file:///D:/jss18/AI/StackChan-OS/firmware/main/vision_pid.h#L65-L66), [chat_checks.mjs:71,159](file:///D:/jss18/AI/StackChan-OS/tests/p1/chat_checks.mjs#L71) | 俯仰上限 73°→65°（执行 60°）首笔提交只改了固件、后端限位、前端协议常量、模拟器、契约文档与五个测试，漏掉四处写死的旧值：3D 渲染夹紧 `8..68`、动作注册表 `ceiling.pitch=68`（`look:天花板` 会下发 68，超过通告上限 65 会被整帧拒收）、`VisionPid` 默认执行行程 `8..68` 与中位 38、三份审计脚本里的 68。补跑前端审计时 `chat_checks` 以 `actual [8,60] / expected [8,68]` 报红抓出 | `已修（本轮）`；编译门禁与六项前端审计全绿，真机 `未验证` | 老板 2026-12-08「压低俯仰上限」+ 审计抓出 | 编译门禁已过；`gen_action_registry.py --check` OK | 四处同步到 60；3D 渲染改为从 `getSafeBounds()` 取执行行程，不再留第四份硬编码；`look:天花板` 目标角回到可执行范围内 |

## §3 后端服务与通信链路问题（Backend）

### 3.1 症状文档已登记项（交叉引用）
- **语音通路无说话期伴随动作 & 非流式**：`[症状Doc: 症状 5, A6, B6, 三-12]`（`voice_assistant.py:107, 139-142`）
- **`/ws` 未知 `type` 原样下发设备（缺 `E_UNKNOWN_TYPE`）**：`[症状Doc: A10]`（`app.py:850-858`, `vision_api.py:170`）
- **`avatar_sync` 不查控制权角色**：`[症状Doc: 三-11]`（`app.py:766-768`）

### 3.2 本轮新发现问题（Backend）

| ID | 严重度 | 位置 | 证据 | 状态 | 来源 | 依赖 | 验收标准 (DoD) |
|---|---|---|---|---|---|---|---|
| `BE-1` | **高** | [app.py:237-241](file:///D:/jss18/AI/StackChan-OS/backend/app.py#L237-L241), [device_link.py:74-79](file:///D:/jss18/AI/StackChan-OS/backend/device_link.py#L74-L79) | `_SerialClient.send` 直接 `asyncio.to_thread(self.ser.write, data)`，未将 `serial.SerialException` 转为 `ConnectionError`；`pump_commands` 只捕获 `ConnectionError`，串口写入报错后协程永久退出，重连后 `/ws` `cmd` 仍全数积压不再下发 | `已修（本轮）`；pytest 覆盖，真机 `未验证` | 本轮审计 | 已过（tests/test_batch_a_backend.py） | `_SerialClient.send` 将 `SerialException`/`OSError` 转为 `ConnectionError`，单测模拟写入异常后重连可恢复发帧 |
| `BE-2` | **中高** | [app.py:827-858](file:///D:/jss18/AI/StackChan-OS/backend/app.py#L827-L858) | 已知特权帧 `zero_cal`、`config`、`wifi_cfg` 未进 `is_controller` 门禁，任何 `observer` 端均可触发舵机零点校准或改写 Wi-Fi 凭据 | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_batch_a_backend.py） | `zero_cal`/`config`/`wifi_cfg` 三类特权帧过控制器门禁，observer 收 `E_NOT_CONTROLLER`。**本轮不做下行 type 白名单**：未知 type 仍原样下发，白名单单列 `DEC-3`（爆炸半径大，需拍板） |
| `BE-3` | **中** | [app.py:293-323](file:///D:/jss18/AI/StackChan-OS/backend/app.py#L293-L323) | `Hub.add` 把 `observer_only=True` 加入 `self.observers`，但 `Hub.claim` 未拦截 `ws in self.observers`，只读观察端发 `controller_takeover` 可抢占 `controller` | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_batch_a_backend.py） | `Hub.claim` 拒绝 `self.observers` 中的连接并返回 `False` |
| `BE-4` | **中** | [device_link.py:215-218](file:///D:/jss18/AI/StackChan-OS/backend/device_link.py#L215-L218) | `ManagedLink.run` 先赋值 `self.client = client`（`:215`），再绕过 `self._send_lock` 直接 `await client.send({"type": "ping", ...})`（`:218`），与 `ManagedLink.send` 并发可交错写 | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_batch_a_backend.py） | 初始 `ping` 走 `_send_lock` 或在赋值 `self.client` 前完成 |
| `BE-5` | **中** | [chat_service.py:321,358](file:///D:/jss18/AI/StackChan-OS/backend/chat_service.py#L321-L358), [chat_service.py:560-568](file:///D:/jss18/AI/StackChan-OS/backend/chat_service.py#L560-L568) | 1) `create_task(self._fire_companion(...))` 未保留任务引用且 `:358` 在伴随动作完成前清除 `chat_busy_until`；2) `_move` 的 `cmd` 回退分支（`:560-568`）未检查 `hub.last_error_at`，遇设备拒收会空等完整个 `frame_window` | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_batch_a_backend.py + tests/test_chat_service.py） | 托管 `_fire_companion` 任务引用并修正 busy 窗口；`cmd` 分支同样认 `last_error_at` 立即中止 |
| `BE-6` | **中** | [voice_assistant.py:105-115,134-159](file:///D:/jss18/AI/StackChan-OS/backend/voice_assistant.py#L105-L115) | `_on_text` 调 `ai_brain.reply` 漏传 `affinity`/`stage`/`body`（虽 `:170` 仍加好感）；发 `emotion` 缺 `hold_ms`；`self.turn += 1` 在 `await` 前自增，并发语音回合会串号 | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_p3_voice_assistant.py） | 使用局部变量 `turn_id`；对齐 `chat_service` 传人格参数与 `hold_ms` |
| `BE-7` | **低** | [app.py:569,587-590](file:///D:/jss18/AI/StackChan-OS/backend/app.py#L569-L590) | `/healthz` 的 `"controller": bool`（WS 控制端）与 `/state` 的 `"controller": "serial"`（设备通道）同名不同义；且 `GET /state` 未判 `if hub is None:`，初始化前调用会 `AttributeError` | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_batch_a_backend.py） | `GET /state` 增加 `if hub is None` 兜底；在契约文档明确字段语义（或按需增别名） |
| `BE-8` | **中** | [chat.js:362-367](file:///D:/jss18/AI/StackChan-OS/web/js/chat.js#L362-L367) vs [ai_brain.py:704-716](file:///D:/jss18/AI/StackChan-OS/backend/ai_brain.py#L704-L716), [ai_brain.py:738-800](file:///D:/jss18/AI/StackChan-OS/backend/ai_brain.py#L738-L800) | 前端「兜底回复不可见」已修（`4693785`，`chat.js` 已有 `source === 'fallback'` 可见提示），台账原证据过期；残留真问题是 `reply_stream` 首句已 `on_sentence` 抢跑播出后若超时/解析失败，整段回落 `_fallback()`，用户先听到模型首句、再听到无关兜底句 | `已静态核实`；本轮未修 | 本轮自查 | 需产品决策 | 兜底策略待拍板（`DEC-2`）：首句已播时不再补兜底句，或整段改流式 |

---

## §4 前端与协议一致性问题（Web & Protocol）

| ID | 严重度 | 位置 | 证据 | 状态 | 来源 | 依赖 | 验收标准 (DoD) |
|---|---|---|---|---|---|---|---|
| `FE-1` | **中** | [screen.html:170-189,376-378,406-408](file:///D:/jss18/AI/StackChan-OS/web/screen.html#L376-L408) | 30s 无互动触发 `applyRule('sleepy', ..., { sticky: true })` 后，~50ms 后 20Hz `state`（`msg.emotion='neutral'`）到达 `:377`，因 `face.emotion !== msg.emotion` 立刻用 `applyRule('neutral', ...)` 覆盖回 `neutral`。净效果是**每 30s 闪一次约 50ms 的 sleepy**，不是持续抖动；同时 `applyRule` 无条件刷新 `state.lastActiveAt`，让同步流自我续命 | `已修（本轮）`；隔离端口 E2E 覆盖，真机 `未验证` | 本轮审计 | 已过（tests/p1/fe_regression.mjs 10/10 + screen_audit 101/101） | 在线状态下 30s 空闲困倦不被 `state` 顶回 `neutral`（仅在设备端真实切换情绪或明确唤醒时覆盖） |
| `FE-2` | **低-中** | [chat.js:1147,1461-1473](file:///D:/jss18/AI/StackChan-OS/web/js/chat.js#L1461-L1473) | 点击 `#newChat` 清空对话并设 `face.setEmotion('neutral')`，但未调用 `stopReplySpeech()`（`:1147`），旧回复多句 TTS 继续播放并在 `ended` 时把旧情绪重发给设备 | `已修（本轮）`；隔离端口 E2E 覆盖 | 本轮审计 | 已过（tests/p1/fe_regression.mjs 10/10） | `#newChat` 调用 `stopReplySpeech()`，旧音频立即中断且不再发旧情绪帧 |
| `FE-3` | **低-中** | [action_registry.py:82](file:///D:/jss18/AI/StackChan-OS/backend/action_registry.py#L82) vs [actions.v1.json:579-585](file:///D:/jss18/AI/StackChan-OS/protocol/actions.v1.json#L579-L585) | `actions.v1.json` 限定 `nudge.params.direction` 仅为 `["left","right","up","down"]`，但 `is_action` 检查全部 7 个方向（含 `ceiling`/`floor`/`center`），导致 `"nudge:center:稍微"` 成为静默空操作 | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_action_registry.py） | `is_action` 与 `_match_nudge` 严格读取 `nudge.params.direction` 枚举 |
| `FE-4` | **低** | [test_web_module_syntax.py](file:///D:/jss18/AI/StackChan-OS/tests/test_web_module_syntax.py) | 仅扫描外链 `<script type="module" src="...">`，未覆盖 `web/screen.html` 内联 `<script type="module">` 语法与相对/动态 import 检查 | `已修（本轮）`；pytest 覆盖 | 本轮审计 | 已过（tests/test_web_module_syntax.py） | 提取 `screen.html` 内联模块纳入 `node --check` 门禁 |
| `FE-5` | **作废** | [screen.html:232-233](file:///D:/jss18/AI/StackChan-OS/web/screen.html#L232-L233) | 原条目「回复中表情被覆盖」已在 2026-12-07 修复（已有 `phase === 'replying'` 分支与修复注释），本轮自查确认无残留 | `已修（2026-12-07）`，本轮作废 | 本轮自查 | 无 | 不再跟踪 |

---

## §5 环境、脚本、文档矛盾与未实施/待裁决项

| ID | 类别 | 位置 | 事实与矛盾 | 处置建议 |
|---|---|---|---|---|
| `DOC-1` | 文档过期 | [IMPOSSIBLE.md:7](file:///D:/jss18/AI/StackChan-OS/IMPOSSIBLE.md#L7) / [PROGRESS.md:41](file:///D:/jss18/AI/StackChan-OS/PROGRESS.md#L41) | 文档定性 B-3 为「全波特率无应答、fb_fail 100%」，与最新 `8765` `/state` 实测（`fb_ok=243` 转 `fb_streak=113` 间歇丢包）矛盾 | **本轮已做**：`IMPOSSIBLE.md` 第 2 条与 `PROGRESS.md` 卡点已改为「间歇性连续丢包（`fb_ok=243` → `fb_streak=113`），根因未验证」；原「全波特率无应答、fb_fail 100%」的探针结论标为过期，不再当定因用 |
| `DOC-2` | 环境/脚本 | [IMPOSSIBLE.md:6](file:///D:/jss18/AI/StackChan-OS/IMPOSSIBLE.md#L6), [flash.ps1:13-20,29,36-37](file:///D:/jss18/AI/StackChan-OS/flash.ps1#L13-L37), [test.ps1:40](file:///D:/jss18/AI/StackChan-OS/test.ps1#L40) | `IMPOSSIBLE.md:6` 写「本机无 ESP-IDF」，但 `C:\esp-idf` 与 `C:\Espressif` 实存（`Test-Path` 为 `True`）；`D:\jss18\AI\StackChan\.esp\esp-idf-v5.5.4` 不存在（`False`），`flash.ps1:37` 命中 `C:\esp-idf` 但 `:29` 仅在显式传 `-IdfToolsPath` 时设 `IDF_TOOLS_PATH`，且 `test.ps1:40` 调 `flash.ps1 -BuildOnly` 未透传 `-IdfToolsPath`/`-BuildDir`/`-Sdkconfig` | **本轮已做**：`IMPOSSIBLE.md` 第 1 条改为「本机有 v5.4.1 工具链、可编译、未烧录」；`flash.ps1` 未显式传 `-IdfToolsPath` 时自动探测 `C:\Espressif`；`test.ps1` 固件步骤支持透传 `-IdfPath/-IdfToolsPath/-BuildDir/-Sdkconfig`，默认仍 `-SkipFirmware` |
| `DOC-3` | 工作区差异 | `git status -s` vs 现场反馈 | 现场反馈提及「工作区还有 8 个 `tests/` 文件处于未提交修改状态」，与实际不符：截至 2026-12-08 整改收尾，`git status -s` 只有 5 项未跟踪（`docs/face-gallery/`、`docs/sdd/2026-12-07-face-emotion-plan.md`、`2026-12-08-sdd-current-symptoms.md`、`2026-12-08-sdd-issue-register.md`、`advisor-port-design.md`），**无已修改的 `tests/` 文件**；`tests/test_ws_ping.py` 已随 Batch A 入库 | 如实记录客观差异，后续提交前再以 `git status` 为准 |
| `DEC-1` | 待裁决/未实施 | [PROGRESS.md:28,48-58](file:///D:/jss18/AI/StackChan-OS/PROGRESS.md#L48-L58) | 1) **14 表情扩展**（破 `face_pose` 协议，配套 `2026-12-07-face-emotion-plan.md`）；2) **流式 LLM + TTS**（`voice_pipeline.speak` 会顶掉前一段）；3) **删 UI 动作抽屉**（与已锁定规范冲突）；4) **运行时静默/夜间分级卸力** + 舵机 `WritePos` 速度参数调优；5) **`.tmp/` 临时文件清理** | 均列为老板裁决项，未拍板前不擅自实施 |
| `DEC-2` | 待裁决/未实施 | [ai_brain.py:704-716](file:///D:/jss18/AI/StackChan-OS/backend/ai_brain.py#L704-L716), [ai_brain.py:738-800](file:///D:/jss18/AI/StackChan-OS/backend/ai_brain.py#L738-L800) | `BE-8` 兜底策略：`reply_stream` 首句已 `on_sentence` 抢跑播出后若超时/解析失败，整段回落 `_fallback()`，用户先听到模型首句、再听到无关兜底句 | 待拍板：首句已播时不再补兜底句，或整段改流式；未拍板前不改 |
| `DEC-3` | 待裁决/未实施 | [app.py:850-858](file:///D:/jss18/AI/StackChan-OS/backend/app.py#L850-L858), [control.cpp:450-801](file:///D:/jss18/AI/StackChan-OS/firmware/main/control.cpp#L450-L801) | `A10` 下行 type 白名单：未知 type 目前原样下发设备。固件受理类型清单为 `cmd/ping/state_req/rgb|led/emotion/face_pose/face/volume/face_target/zero_cal/motion/wifi_cfg/config`；`led` 是 `rgb` 的别名，白名单按字面写会静默丢帧 | 待拍板：新增或复用帧类型会被静默丢弃、只有真机才暴露，本轮只做特权帧控制权门禁（`BE-2`） |
| `DEC-4` | 待裁决/未实施 | [app.py:766-768](file:///D:/jss18/AI/StackChan-OS/backend/app.py#L766-L768) | `avatar_sync` 不查控制权角色，观察者也能向其它窗口广播（症状 三-11） | 待拍板：限 controller 会改变「观察端镜像表情」语义，本轮不动 |

---

## §6 还需要改进的地方（按优先级）

1. **P0（立即解除盲飞）**：物理断电重插设备 → 用 `C:\esp-idf` + `C:\Espressif` 烧录最新固件（含 `wr_att`/`tx_ok` 计数与 `kPitchHi=73`）→ 重启 `8765` 后端进程，使 12-07 修复与排障观测口正式生效。
2. **P1（控制环与通信可靠性）——本轮已实施**（后端过 pytest 门禁；固件只过编译门禁，真机未验证）：
   - 固件侧（已改）：`control.cpp` 全部事件发送迁出 `mtx_`；`motion`/`vision` 显式设定 `slew_dps_`；`on_touch` 保护瞬时表情与 `night_` 灯效；`usb_net.cpp` 修正 `IP_EVENT_ETH_GOT_IP`；`transport_serial` 日志桥与 JSON 帧互斥且不阻塞；`transport_tcp` 与 `AudioRing` 补齐原子同步。
   - 后端侧（已改）：`_SerialClient.send` 包装 `SerialException` 防 `pump_commands` 死亡；`zero_cal`/`config`/`wifi_cfg` 三类特权帧加控制器门禁、`observer_only` 抢占拦截；`ManagedLink.run` 初始 `ping` 进 `_send_lock`；`chat_service` 托管 `_fire_companion` 且 `cmd` 回退认 `last_error_at`。未知 type 的下行白名单未做，留 `DEC-3`。
3. **P1（原厂手感与互动体验，部分需拍板）**：
   - HeadPet 蹭手不再被 `auto_free` 整段让位（区分 `IdleMotion` 与强指令），降低 `400ms` 首响应延迟；
   - 评估静止 200ms/夜间分级卸力与 `WritePos` 非零速度档位，解决「手掰不动」与舵机噪音；
   - 语音通路 `voice_assistant.py` 对齐 `chat_service`（补 P6 人格、`hold_ms`、说话期伴随动作、局部 `turn_id`）；
   - （已做）前端 `screen.html` 修复 30s 困倦与 20Hz `state` 抖动冲突、`#newChat` 中断旧 TTS、`action_registry` 严格校验 `nudge` 方向。
4. **P2（可观测性与工程 hygiene）**：
   - （已做）修复 `flash.ps1`/`test.ps1` 的 IDF 工具链自动探测与隔离构建参数；
   - （已做）补齐其余 `on_line` 错误/ack 帧 `id` 透传与 `GET /state` `hub is None` 兜底；
   - （待授权）清理 `.tmp/` 探针残留；`IMPOSSIBLE.md`/`PROGRESS.md` 本轮已同步。

---

## §7 需要考虑的测试点（全量验证矩阵）

| 测试层级 | 测试对象 / 场景 | 验证方式 / 预期标准 | 硬件依赖 |
|---|---|---|---|
| **1. 桌面回归门禁** | 全量后端/协议/逻辑 | `pwsh ./test.ps1 -SkipFirmware` 退出码 `0`（`pytest`、`run_p0 --ws`、`smoke_start` 全绿） | 无（桌面） |
| **1. 注册表一致性** | `actions.v1.json` vs `action_registry.h` | `py -3.12 tools/gen_action_registry.py --check` 输出 `OK` | 无（桌面） |
| **2. 新增后端单测** | `BE-1` `SerialException` 恢复 | 模拟 `ser.write` 抛 `SerialException`，验证 `pump_commands` 不退出且重连后后续 `cmd` 正常发出 | 无（Mock） |
| **2. 新增后端单测** | `BE-2`/`BE-3` 权限门禁 | `observer` 发 `zero_cal`/`config`/`wifi_cfg`/未知帧均收 `E_NOT_CONTROLLER`；`?role=observer` 发 `controller_takeover` 返回失败 | 无（桌面 WS） |
| **2. 新增后端单测** | `BE-5`/`BE-6`/`BE-7`/`FE-3` | `cmd` 回退遇 `E_BAD_STATE` `<0.5s` 中止；并发语音回合 `turn_id` 不串号且带 `affinity`/`stage`/`body`/`hold_ms`；`nudge:center:稍微` 被 `is_action` 拦截；`hub=None` 时 `GET /state` 不抛 500 | 无（桌面） |
| **3. 前端语法与 E2E** | `FE-4` + `tests/p1/*` | `test_web_module_syntax.py` 覆盖 `screen.html` 内联模块；隔离端口跑 `screen_audit`、`face_gaze`、`chat_checks`、`joystick` 全绿（控制台 0 报错） | 无（隔离服务） |
| **3. 新增前端 E2E** | `FE-1`/`FE-2` | `screen.html` 连 WS 空闲 30s 后保持 `sleepy` 不抖回 `neutral`；多句 TTS 播放中点 `#newChat` 立即停播且不发旧情绪 | 无（隔离服务） |
| **4. 固件编译门禁** | `DOC-2` + 全部 `FW-*` | `pwsh ./flash.ps1 -BuildOnly -IdfPath C:\esp-idf -IdfToolsPath C:\Espressif -BuildDir <仓库绝对路径>\.tmp\fw-build-v54 -Sdkconfig <仓库绝对路径>\.tmp\sdkconfig.v54` 退出码 `0`。**2026-12-08 已通过**：0 error，`stackchan-os.bin` 0x108480 字节。相对路径会落到未被 gitignore 的 `firmware/.tmp`，必须用绝对路径 | 无（IDF v5.4.1） |
| **5. 真机验证（需烧录/物理复位）** | `P0-1`/`P0-3` 总线稳定性 | 烧录新固件并重连后，连续 10 分钟观测 `/state` 的 `fb_ok`/`fb_streak`/`wr_att`/`wr_skip`/`tx_ok`/`tx_drop`，定位 B-3 间歇丢包根因 | **真机（当前未验证）** |
| **5. 真机验证（需真机）** | `症状 1-6` / `FW-1~8` | 实测头部跟随与堵转恢复、摸头蹭手、俯仰 `60°` 上限与 `zero_pitch=620` 水平目视标定、夜间 `night_` 灯效不被摸头覆盖、USB NCM 获取 IP、手势与视觉跟踪限速符合预期、错误帧与 ack 的 `id` 回带、`AudioRing` 清空请求不丢帧、Si12T 触摸、板载麦/喇叭引脚核验 | **真机（当前未验证）** |

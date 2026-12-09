# StackChan 设备协议契约 v0.1

这份文档是测试侧的验收基准。固件/后台实现只要行为对得上，字段名可协商，但改动必须先改这里。

## 传输

1. WebSocket（网页端 ↔ 本地后台，后台再桥到设备串口）
2. 串口（后台 ↔ ESP32-S3）：行式 JSON，一行一条，`\n` 结尾，UTF-8

两者消息体一致，因此模拟器用同一套编解码。

## 上行（客户端 → 设备）

| type | 字段 | 说明 |
|---|---|---|
| `cmd` | `id` 任意、`yaw` 数字(deg)、`pitch` 数字(deg)；可选 `center` 布尔（2026-12-06，W9b） | 控制指令，高频发送，允许覆盖。`center:true` = 显式回正：移动到 (0°,45°) 并解除手动保持态（网页「回正」与 AI「回正」指令用）；缺省 = 普通手动定位（指哪停哪，见 W9b） |
| `ping` | `t` 客户端单调时钟 | 心跳/测延迟，设备原样回传 `t` |
| `state_req` | — | 立即要一帧状态 |
| `rgb` | `preset` 数字 0..5（0=关；也接受 Web 的字符串 id）；可选 `mode:"follow"` | 手动切灯效并**锁定用户覆盖**（含 0=关闭锁定），直到显式 `mode:"follow"` 回跟随情绪 |
| `emotion` | `name` 字符串、可选 `hold_ms` 数字（200..30000） | 触发一次表情（缺省约 4.5s 后回落 neutral；带 `hold_ms` 时按该时长，AI 可按句长下发；越界按端点夹紧，非法值按缺省），并自动联动灯效 |
| `face_pose` | `params` 7 元素数字数组 `[rx, ry, mouthW, curve, open, gx, gy]`，或 `null`/缺省表示清除 | 屏幕姿态参数覆盖（2026-12-06，P3）：网页表情调试面板把滑块结果同步到真机屏——情绪（emotion）不变、灯效不联动，仅屏幕五官姿态按给定参数渲染（眨眼/眼神/呼吸动画照常）。夹紧范围：rx 6..20、ry 1..20、mouthW 8..40、curve -8..8、open 0..14、gx/gy -10..10；数组长度≠7 或含非数字 → `E_INVALID_TYPE`。任何 emotion/touch/imu 事件（含 emotion 帧）都会清除覆盖；`state.pose_active` 回显覆盖是否生效 |
| `config` | `night` 布尔、`mute` 布尔；可选 `idle_motion` 布尔（缺省 false）、可选 `torque_relax` 布尔（缺省 false） | 后台按本地时间推送的深度夜间配置；`mute` 跟随 `night`（夜间静音、白天解除），`STACKCHAN_MUTE_LOCK=1` 时白天帧仍带 `mute:true`；`STACKCHAN_NIGHT_DISABLE=1` 为调试门，全天白天且不隐式改 `mute`；`idle_motion`（2026-12-08）= 待机张望开关，缺省关（闲时不动），`torque_relax`（2026-12-08 起，2026-12-09 改缺省关）= 静止卸力开关，缺省关（真机上卸力会让俯仰轴被重力拽下垂，见「静止卸力」条目）；两者都不落 NVS，重启回缺省；浏览器经后台 `/ws` 下发时观察者回 `E_NOT_CONTROLLER`（2026-12-08，BE-2 特权帧门禁；后台自身按本地时间推送不受影响） |
| `wifi_cfg` | `ssid` 字符串（UTF-8 字节 1..32）、`password` 字符串（UTF-8 字节 0 或 8..64） | 运行时配网（2026-12-05，T1）：写入 NVS 并排队重连 STA；非法 → `E_INVALID_TYPE` / `E_OUT_OF_RANGE`；任何链路（serial/tcp）都可下发；**设备侧**不查 controller 身份（配网属链路维护，单客户端受信通道），但**浏览器经后台 `/ws` 下发时**观察者回 `E_NOT_CONTROLLER`（2026-12-08，BE-2 特权帧门禁）；`password` 仅在线传输，不进日志/数据库/回显 |
| `volume` | `value` 数字 0..100 | 设置音量绝对值（不是相对步进）：落 NVS namespace `stackchan`、key `volume`，重启后保持；非整数按就近取整；越界 `E_OUT_OF_RANGE`、非数字 `E_INVALID_TYPE`；回 `state` 帧回显。与 `config.mute` 独立：mute 只控是否出声，不改音量值。**不得塞进 `config` 帧**——夜间深度配置会冲掉用户音量（P-13）。观察者下发回 `E_NOT_CONTROLLER`（2026-12-05，T3） |
| `face_target` | `yaw` 数字(deg)、`pitch` 数字(deg) | 绝对目标角，行程与 `cmd` 相同（yaw ±128°、pitch 3..68°），越界整帧拒收 `E_OUT_OF_RANGE`。到达时若设备端跟头 `face{on}` 已开，先退出跟头再按目标角驱动；连续 500ms 无新 `face_target` 交还控制权（回 idle，保持当前位姿）。与 `face{on}` 互斥；PLAY/DANCE 回放期间让位给动作（回放结束或 stop 后生效）；受单写者纪律、人类优先、safe 全停约束（见 P4 契约）。观察者下发回 `E_NOT_CONTROLLER`（2026-12-05，T3） |
| `zero_cal` | 可选 `save` 布尔（缺省 true）、可选 `mode` 字符串（`"factory"` 恢复出厂零点 460/685） | 舵机装配零点校准（2026-12-06，W7）：**以当前实际位置为 yaw=0°/pitch=45° 的正前方平视基准**，把 yaw/pitch 两轴零点 tick 写入 NVS（namespace `stackchan`，keys `zyaw`/`zpitch`），重启保持。用于消除装配偏差导致的"上电顶到限位/平视歪斜"。观察者下发回 `E_NOT_CONTROLLER`（2026-12-08 起后台 `/ws` 层也拦，BE-2）；舵机读数失败回 `E_NOT_READY`。回执 `zero_cal_ack` |

## 下行（设备 → 客户端）

| type | 字段 | 说明 |
|---|---|---|
| `hello` | `fw`、`role`(controller/observer)、`limits{yaw,pitch,safe_margin}`、`cmd_max_hz`、`heartbeat_timeout`、`caps[]`、`motion_names[]` | 连接后首帧；`caps` 声明固件支持的可选能力（`rgb`/`emotion`/`night`/`motion`/`face`/`camera`/`face_pose`）；`motion_names[]`（2026-12-06，N65）回显 motion 帧 cmd name 全集（动作注册表生成物） |
| `queued` | `id`、`depth`、`t`、`rx_t` | 指令已受理（不代表已执行） |
| `state` | `t`、`yaw`、`pitch`、`target_yaw`、`target_pitch`、`battery`、`charging`、`mode`(online/safe)、`controller`、`emotion`、`rgb_preset`、`rgb_mode`(follow/manual/off)、`night`、`muted`、`idle_motion`、`relaxed`、`relax_cnt`、`volume`、`pose_active` | 20Hz 主动推送 + 按需；`target_yaw/pitch` 是**基准目标**（最近指令/系统设定的角度，2026-12-06，W9b），手动保持期间 target 读数稳定不漂。（2026-12-07：头部微呼吸已按老板裁决删除，`target_*` 就是提交给弹簧内核的目标角，不再有「伺服输出层的呼吸扰动」这一层。）`volume` 是 0..100 的当前音量回显（2026-12-05，T3）。`rgb_mode`（2026-12-06，W8）：灯效三态，见 P2 灯效契约。`pose_active`（2026-12-06，P3）：屏幕姿态参数覆盖是否生效，见 `face_pose` 帧。`idle_motion`/`relaxed`/`relax_cnt`（2026-12-08）：待机张望开关、当前是否处于卸力态、累计卸力次数。诊断字段（2026-12-06，W7）：`smooth_yaw`/`smooth_pitch`（平滑提交层当前输出）、`tick_hz`（控制环实测频率）、`tick_ms`（近 1s 最差 tick 耗时）、`fb_ok`/`fb_fail`/`fb_streak`（舵机反馈读数成功/失败累计与连续失败）、`servo_scan`（开机总线扫描应答数：-1 未扫描，0 全部波特率无应答=总线硬件死亡，>0 应答舵机数）、`wr_att`/`wr_skip`（2026-12-07：写总线尝试次数 / 因整格 raw 目标未变而跳过的次数——降噪后空闲期 `wr_skip` 应持续增长而 `wr_att-wr_skip` 不涨；`wr_keep`（2026-12-07 追加）为纯保活重发次数——目标未变、仅到 1s 周期重发，上力期间写总线不等应答，保活是丢失写的唯一恢复路径，所以空闲期 `wr_keep` 应约等于秒数而 `wr_att-wr_skip-wr_keep` 不涨；2026-12-08 起静止即卸力，卸力期间不写总线，`wr_keep` 停涨、`relax_cnt` 涨；`tx_ok`/`tx_drop`（2026-12-07 追加）为 USB 串口链路整帧写成功/被丢弃次数——写改为非阻塞后，后端不读串口时 `tx_drop` 持续增长而控制环不再被拖死（`tx_ok` 停滞 + `tx_drop` 增长 = 主机侧读循环已死）） |
| `pong` | `t`、`rx_t` | 心跳回包，`rx_t` 是设备收到时的单调时钟 |
| `error` | `code`、可选 `axis`/`id` | 见下。**2026-12-08（FW-8c）起除 `E_BAD_JSON` 外，固件所有错误帧都原样回带请求帧的 `id`**（`E_BAD_JSON` 时 root 尚未解析，无 id 可回）；此前只有 `cmd`/`volume`/`face_target`/`zero_cal` 四个分支带，其余分支的发起方无法按 id 配对 |
| `wifi_cfg_ack` | `state`="saved"、可选 `id` | `wifi_cfg` 回执（2026-12-05，T1）：saved 表示已落盘，不代表已联网；经 TCP 下发时重配必断链，回执可能收不到，客户端以断链 + 后续 event/重连为准。`id`（2026-12-08，FW-8c）：原样回带请求帧的 `id`，请求未带则不带 |
| `zero_cal_ack` | `state`("saved"/"factory")、`yaw_zero`、`pitch_zero`、可选 `id` | `zero_cal` 回执（2026-12-06，W7）：报告生效后的零点 tick；随后正常推 `state`。`id`（2026-12-08，FW-8c）：原样回带请求帧的 `id`，请求未带则不带；后台仍按发起者定向投递（`pending_zero_cal_ws`），不改成按 id 路由——浏览器不一定发 id、旧固件也不回带 |

### 字段同名不同义：`controller`（2026-12-08，BE-7）

两个端点都有 `controller`，**含义不同，字段名不改**（改名会同时破固件与前端契约）：

| 位置 | 类型 | 含义 |
|---|---|---|
| `GET /healthz` 的 `controller` | 布尔 | 后台此刻**是否有 WS 控制端在线**（`bool(hub and hub.controller)`） |
| `state` 帧（设备 → 客户端）的 `controller` | 字符串或 `null` | **设备侧**当前持有控制权的链路 id（`control.cpp` 的 `controller_`；无持有者时为 `null`） |

判「我能不能下发」只看 `hello.role` 与 `E_NOT_CONTROLLER`，不要拿这两个字段互相推断。`GET /state` 在后台尚未建 hub 时回 `503` + `{"type":"state","mode":"offline"}`，不抛 500（2026-12-08，BE-7）。

## 错误码

| code | 触发 |
|---|---|
| `E_INVALID_TYPE` | 值不是数字（字符串、null、布尔、缺失） |
| `E_NOT_FINITE` | NaN / ±Inf |
| `E_OUT_OF_RANGE` | 超出安全行程 |
| `E_NOT_CONTROLLER` | 观察者发指令 |
| `E_BAD_JSON` / `E_UNKNOWN_TYPE` | 协议错误 |
| `E_BAD_STATE` | P4：motion 指令与当前模式不匹配（空轨迹 play、录制期 cmd 等） |
| `E_NOT_READY` | 固件未就绪 |
| `E_BUSY` | 重配进行中再收到 `wifi_cfg` 凭证（覆盖待生效参数并回此码；2026-12-05，T1） |

## 硬性行为（验收项）

0. **零点与中位**（2026-12-03 总监拍板）：yaw 逻辑零点 = 0°，行程 ±128° 左右对称，`-1°` 是合法左转，不得拒收；pitch 中位 45°。归中 = `(yaw 0°, pitch 45°)`。装配零点 tick 出厂默认 yaw=460/pitch=685（pitch 于 2026-12-09 由 620 定为 685：老板在真机上逐档看姿态，确认「逻辑 8°」那一档才是要的「屏幕微仰面对人」。按协议 45° 就落在零点上，所以把零点抬到 685，烧录后待机实测稳定停在 8.4375°~9.4°，即那一档。现场刻度实测约 3.08 tick/deg（标称 3.2），同一零点下 8° 与 45° 相差 114~118 tick，来自 `zero_cal` 读数推算、重复测量差几 tick，不作精确标定值。此前 583/545 都是按方向性反馈推算的估计值；现场仍可用 `zero_cal` 覆盖），可用 `zero_cal` 按本机装配标定并落 NVS（2026-12-06，W7）。
0.1 **平滑执行**（2026-12-06 W7 斜率限幅 → 2026-12-06 N07 升级二阶弹簧）：所有位姿目标经控制核 submit 点的**二阶临界阻尼弹簧**（刚度按速度档二次映射 k=10+(s/1000)²×640、阻尼 c=2√k 恒无过冲，移植原厂 stackchan servo.cpp；速度档保留为输出角速度上限，进静止窗口即吸附目标消尾部微写）后下发，舵机写位置时带到达时间参数做段间插值——起步柔、中段稳、落点轻柔缓冲，不瞬时硬拐；角度契约（行程/限位/拒收）不变。写位置同时按当前速度档写入目标速度寄存器（speed = 档位角速度 × 16/5，即 raw 格/秒；2026-12-08），不再一律写 0（0 = 不限速）；该寄存器在到达时间≠0 时是否生效未验证，真机若仍啸叫可把 `kGlideMs` 置 0 让它生效。**物理安全上限**（SDD-01 §M1 老板钦定，保守占位值，真机标定只改参数）：最大角速度 ω_max=240°/s、最大角加速度 α_max=4000°/s²，插值层内置钳制，所有速度档不得突破。位姿直写白名单仅两处：submit 弹簧输出、堵转急停；白名单外出现 `set_targets_deg` 调用即门禁失败（tests/test_p8_motion_easing.py）。堵转保护触发的急停不经平滑，立即生效。
0.2 **上电归中**（2026-12-06，W7）：固件启动先读两轴实际角度，再从实际位置以缓速（≤60°/s）平滑归中到 `(0°, 45°)`，禁止上电瞬间全速跳转（此前"上电顶到限位卡死"的主要诱因）。
0.3 **总线失活降级**（2026-12-06，W7）：舵机反馈读数连续失败 >100 次判总线失活，反馈轮询退避到 1Hz、堵转检测暂停（写指令仍照常下发），读数一旦恢复立即回到 50ms 正常轮询——死总线不得拖垮控制环频率。**降频档不是终态**（2026-12-07）：连续失败累计到 120 次就清零 streak 重新按 50ms 探测，否则一次失活会把自己永久锁死在 1Hz 失败态、读回永远起不来。开机 3s/6s 两阶段总线自检：无应答时先重上舵机电源轨再扫，仍无应答则扫全部常用波特率（发现异波特率舵机则切换过去自愈），结果进 `state.servo_scan` 并上串口日志。
1. **安全限位**：行程按固件实测值——yaw ±128°、pitch 3..68°；执行角度再内缩 5°。越界指令整帧拒收，不得部分执行、不得输出 PWM 毛刺。
2. **限速**：执行频率 ≤ 50Hz；指令是最新值覆盖，队列深度恒为 1，禁止积压。
3. **心跳**：超过 3.5s 无任何 `cmd`/`ping` 即判离线，`mode=safe`，目标锁定当前角度（保持），不主动回中。心跳由链路持有者（backend）维持：设备连接期间 backend 每 1s 向设备发一帧 `ping`；浏览器 controller 的 `cmd`/`ping` 转发同样刷新心跳。浏览器标签页后台节流导致前端 ping 暂停，不应再把设备拖进 safe（2026-12-05 定，此前真机整夜 safe 的根因）。
4. **互斥**：同一时刻只有一个 `controller`，其余为 `observer`，观察者指令返回 `E_NOT_CONTROLLER`。调试接管：任一 WS 客户端可发 `{"type":"controller_takeover"}`，backend 立即把 controller 位移交该客户端（回 `hello role=controller`），并给原 controller 重发 `hello role=observer`；仅用于本地调试窗口，设备侧无需改动（serial 链路本来就是唯一设备通道）。（2026-12-05 定）**接管可被拒绝**（2026-12-07）：原 controller 在 1.5s 内发过 `cmd` 说明它正在拖摇杆/定位，此时 `claim` 直接返回 False 且不动 controller 位，回给请求方的 `hello` 是真实角色（`observer`）——不得回 `controller` 让前端误以为拿到了控制权。
5. **延迟**：`queued.rx_t - ping.t`（同机）应 <100ms P95；客户端用 `ping.t` 与 `rx_t` 的差值即可算单向延迟，不需要对时。
6. **恢复**：断线重连后 ≤2s 可继续控制，`mode` 回 `online`。

## 联调修正（2026-12-03，P0 真联调）

1. **`queued` 由后台回执**：固件端不再对合法 `cmd` 逐帧回 `queued`（115200 串口逐帧回执会打满带宽），只在错误时回 `error`；设备→后台只保留 20Hz `state` 流。本地后台在校验合法后立即向浏览器回一条 `queued`（`id`/`depth`/`t`/`rx_t`）。延迟仍以 `ping`/`pong` 客户端自计时为准。测试模拟器保留逐条回执以兼容现有用例。
2. **后台下行合并**：本地后台对 controller 的 `cmd` 按 50Hz latest-wins 合并后下发；用 `perf_counter` 循环补齐（Windows asyncio 定时器 15.6ms 早醒，单次 `sleep` 会跑到 ~64Hz）；超频帧直接丢弃并在 `/healthz` 的 `cmd_dropped` 计数；`ping`/`state_req` 不参与合并。
3. **后台 `state_req` 仅探活**：设备 20Hz 主动推送 state，后台不再固定 50ms 轮询；只在连续 1s 收不到 state 时补发一次 `state_req`。真机 20Hz 推送时从不触发；模拟器串口不推 state，靠它兜底（否则 `run_p0.py --ws` 会卡在 `wait_state`）。

## 与固件现状的差异（2026-12-03，总监确认）

1. `servo_bus.cpp` 注释写 yaw 为 "continuous" 是误标：实际走 Feetech SCSCL 位置模式（`WritePos`/`ReadPos`，raw 0..1000，zero=460），具备绝对位置反馈，行程 ±128°。开发会清理该注释，`state.yaw` 契约成立。
2. pitch 行程 3..68°，与本文件一致。`control.h` 里 `rt_yaw_lo_/hi_`、`rt_pitch_lo_/hi_` 初值 0.0f 的隐患已确认，开发在 `init()` 里显式初始化为上述范围。
3. 固件 tick 100Hz、状态推送 20Hz、最新值覆盖、软限位、主从互斥的结构与本协议一致，字段名以 `control.cpp` 落地后为准。

## P2 事件帧（2026-12-03，传感器/头像）

设备主动上行，后台广播给所有客户端（observer 也收）：

| type | 字段 | 说明 |
|---|---|---|
| `event` | `name`、`t` + 载荷 | 传感器/状态事件 |

事件类型：
- `name=touch`，`gesture` ∈ `Press/Release/SwipeForward/SwipeBackward`（Si12T 顶部 3 区摸头）
- `name=imu`，`event=shake`（BMI270 摇晃）
- `name=power`，`state` ∈ `battery_low`（电量跌破 15%，每次只发一次）/`night_on`/`night_off`（`config.night` 切换时上发）。**2026-12-07 老板裁决「不要睡眠功能」**：`dim`（60s 降背光）/`sleep`（120s 卸力）/`wake`（唤醒）已从固件删除，`wake_from_power_save` 路径不存在，任何客户端不得再等这些事件。
- `name=wifi`，`state` ∈ `connecting`/`connected`/`failed_ap`；`connected` 附 `ip`（事件载荷，不进 state 帧）（2026-12-05，T1）

## P2 灯效与情绪契约（2026-12-04，三方对齐）

`rgb_preset` 在 `state` 与 `rgb` 指令里统一用整数，Web 的字符串 id 只作为兼容别名：

| preset | 名称 | Web id | 色值 |
|---|---|---|---|
| 0 | 关闭 | `off` | 全灭 |
| 1 | 静谧冰蓝 | `ice-blue` | `#8EC5FC` |
| 2 | 暖阳琥珀 | `warm-amber` | `#F6B97A` |
| 3 | 柔光薄荷绿 | `soft-mint` | `#8EE0C2` |
| 4 | 微醺落日粉 | `sunset-blush` | `#F4A9B8` |
| 5 | 深夜月光微白 | `moonlight-white` | `#E8EEF5` |

- `emotion` ∈ `neutral/happy/surprised/sad/sleepy/dizzy/thinking/speaking`（`thinking`/`speaking` 2026-12-06 入列，灯效联动同 neutral→1；AI 思考/播报与网页手动锁定用）。触摸手势（`Press`/`SwipeForward`/`SwipeBackward`）统一 happy 且**抚摸期间不超时**（2026-12-06，W9），`Release` 恢复抚摸前表情；摇晃（`imu`/`shake`）3.0s；`emotion` 指令缺省 4.5s，可带 `hold_ms`（200..30000）覆盖；**`hold_ms: 0`（2026-12-06，W8）= 手动锁定持久保持，直到下一个 emotion/touch/imu 事件或指令**（网页表情库/操控页手动选表情用）。到期回落 `neutral`。**空闲不再自动转 `sleepy`**（2026-12-07 老板裁决「不要睡眠功能」）；`sleepy` 只能由 `emotion` 帧显式指定，且下一次 `cmd`/触摸/摇晃会唤醒回 `neutral`。
- 表情自动联动灯效：happy→2、surprised→3、sad→4、sleepy→5、neutral/dizzy→1。**灯效三态（2026-12-06 定稿）**：`state.rgb_mode` ∈ `follow`（跟随情绪，缺省）/`manual`（用户锁定常亮）/`off`（用户锁定关闭）。用户手动发 `rgb preset` 即锁定（`manual`，preset 0 为 `off`），之后 emotion 帧、触摸、摇晃、夜间切换、表情超时均**不得**改动用户选择；只有用户显式发 `rgb mode:"follow"` 才回到情绪联动。`sleep` 时灯环熄灭（preset 0 临时），`wake` 按锁定/跟随语义恢复。
- 电量 <15%：yaw 执行范围收到 ±40°、pitch 收到 25..65°，待机张望幅度 ×0.6（`control.cpp:1054`）、速度降档（`:1102` 蔫态 ×0.5；待机张望路径在 `:1072` 已先乘一次 0.5，实际 ×0.25，与注释「×0.5」不符，待真机核对），并上发一次 `battery_low`。充电回到 15% 以上自动解除。头部微呼吸已删，无「呼吸幅度减半」。
- 深度夜间（默认 23:00–07:00，`STACKCHAN_NIGHT_START`/`STACKCHAN_NIGHT_END` 可改）：后台只对 `hello.caps` 含 `night` 的设备下发 `config{night:true,mute:true}`，固件把背光降到 15%、灯环切 5（深夜月光）、`muted=true`；白天自动恢复并上发 `night_off`。
- `config` 帧的 `mute` 语义（2026-12-05 定稿）：设备不自行决定静音，完全由后台 `mute` 字段驱动；后台在夜间推 `night:true,mute:true`，白天推 `night:false,mute:false`。调试/验证窗口用 `STACKCHAN_NIGHT_DISABLE=1`（全天白天）配 `STACKCHAN_MUTE_LOCK=1`（白天仍推 `mute:true`，静默验证不触发喇叭）；`GET /night` 读取当前状态，`GET /night?hard=1` 立即以锁定语义清夜间门。夜间切换设备侧上发 `power/night_on|night_off` 事件。

## Wi-Fi 引导行为（2026-12-05，T1）

1. 凭证优先级：NVS > 编译期 CONFIG > soft-AP 兜底。STA 10s 无 IP 回落 soft-AP「StackChan-OS」（192.168.4.1:8765）。
2. mDNS `_stackchan._tcp`（stackchan.local:8765）在 STA 与 AP 双模都发布。
3. 配网成功立即关 AP；AP 回落 10 分钟无客户端连接自动关闭并回 STA 重试（P-9）。
4. `wifi_cfg` 触发的重连走同一路径：成功 → 上发 `event wifi connected(ip)`；失败 → 回落 AP 并上发 `event wifi failed_ap`。
5. 经 TCP 下发 `wifi_cfg` 时回执可能收不到（重配必断链），客户端以断链 + 后续 event/重连为准。

## 真机替换点

模拟器 `--ws-port`/`--serial-port` 换成真机的端口即可跑同一套用例；用例不假设设备在本地，URL 通过 `STACKCHAN_WS` 环境变量覆盖。

## P4 运动与视觉契约（2026-12-04，总监工单）

`caps` 扩展：`motion`（示教/回放/跳舞）、`face`（设备端人脸跟头闭环）、`camera`（帧流上行）。
模拟器/固件按实际能力声明；客户端必须协商后才发对应指令。

上行（客户端 → 设备）：

| type | 字段 | 说明 |
|---|---|---|
| `face` | `on` 布尔 | 人脸跟头开关。`on` 时设备以内部目标误差跑 PID（死区 3.0°/迟滞 1.5°/余量 5°，与 backend/face_pid.py 同阈值镜像），输出仍走同一 submit 与限位 |
| `motion` | `cmd` ∈ `teach_start/teach_stop/play/dance/clear/stop` ＋ 社交原语 `greet/nod/shake_head/tilt/think/stretch/sing/snooze/scan`（2026-12-06，W9/N65：name 全集以动作注册表 protocol/actions.v1.json 为单一真源，经 hello `motion_names[]` 回显，未知名回 `E_UNKNOWN_TYPE`） | 示教录制（卸力+ReadPos 20Hz 采样）、按时间轴回放、节拍舞、清空轨迹（仅 IDLE 可 clear）。设备状态经 `state.motion` 上报。**社交原语**：固件内置平滑动作序列（基于触发时基线位姿的相对偏移关键帧），一帧指令名即播，播完自回 `idle`；忙时（TEACH/PLAY/DANCE/GESTURE 中）回 `E_BAD_STATE`；`stop`/合法 `cmd` 立即中断（人类优先）；后端/AI/语音只发动作名，不再逐帧 cmd |

下行（设备 → 客户端）：

| type | 字段 | 说明 |
|---|---|---|
| `state` | 新增 `motion` ∈ `idle/teach/play/dance/face/gesture/look` | 运动模式：TEACH/PLAY/DANCE/GESTURE 激活时优先显示，否则 face（跟头开启且未断供），否则 idle；`gesture`（2026-12-06，W9）= 社交原语播放中；`look`（2026-12-06，W9）= 待机张望 IdleMotion 触发后 ~1.2s 内 |
| `frame` | `fmt`=`jpg`、`seq`、`t`、`b64`、`source` | 摄像头帧，5fps 上限，**仅当 camera 开且走 TCP 通道**；115200 串口永不推帧（base64 单帧即可打满 servo 带宽）。`b64` 解码 ≤64KB。`source` ∈ `device`（机身摄像头，TCP 上行）/`webcam`（网页摄像头，浏览器 POST `/camera/frame` 上行）；缺省按来源通道判定（TCP 链路帧=device，HTTP POST 须显式带 source，缺省 webcam） |

帧双缓冲与退避（2026-12-05，总监复审定稿）：
- 后台按 source 分槽缓存 `_frames[device]/[webcam]`，互不覆盖；`_video` 断流退避状态机只由 device 路驱动，webcam 路不影响 `state/backoff`。
- `GET /camera/state` 同时报告两槽 `seq` 与新鲜度；`GET /camera/frame?source=...` 显式取槽，缺省取 device 新鲜帧（≤2s），device 过期回落 webcam，再否则 404。
- `/vision/ask` 视觉问答：device 帧超过 2s 未刷新自动回落 webcam 帧，都没有则走纯文本降级；AI「看情况」在无设备时仍能看网页摄像头。
- `/camera/frame` POST 携带 `source`；未知 source 回 `error{code:"E_INVALID_TYPE"}`，且不计有效帧。

硬性行为：
1. **单写者纪律**：face/motion/teach 回放的位姿都从控制核 tick 的同一 submit 点进入，不得从其他任务直接碰 servo。
2. **示教安全**：`teach_start` 卸力 5s 内无人掰自动回 `idle` 上力；录制上限 2000 帧（超出丢最旧，与 backend/teach_replay.py 一致）；回放输出逐帧限幅 60°/s 等效步进，舵机行程照常内缩。
3. **人类优先**：合法 `cmd` 到达立即退出 face 跟头与 PLAY/DANCE 回放回 `idle`（TEACH 录制期不响应 cmd 打断，须先 teach_stop/stop）。
4. **safe 模式全停**：心跳超时进 `mode=safe` 时，face/motion 驱动立即停止并锁定保持，与 P0 心跳铁律一致。
5. **非法状态转移**：`motion.cmd` 与当前模式不匹配（空轨迹 play、非录制态 teach_stop 等）回 `error{code:"E_BAD_STATE"}`，不得静默忽略。
6. **断流退避**：后台对 camera 链路用 video_stream.py 状态机（live/backoff 指数退避封顶 60s，max_retries 后 failed），Web 端只读后台缓存帧，不直连设备。

---

## W9 行为仲裁与待机生命感（2026-12-06，P4）

**优先级（高→低）**：safe/堵转/低电保护 ＞ 手动 `cmd` ＞ 触摸/摇晃互动 ＞ 视觉跟踪 `face` ＞ AI 动作（motion 原语/emotion 帧）＞ 待机张望 IdleMotion。所有自动行为从控制核 tick 的同一 submit 点提交（单写者纪律不变），手动 `cmd` 到达后 800ms 内一切自动段让位。

### 待机张望 IdleMotion

- **默认关闭**（2026-12-08 老板裁决：闲时不动，摆在桌上一直转很吵）：`config.idle_motion=true` 才排程，不落 NVS，重启回缺省。
- **排程**（开启后）：仅当 无 safe/自动驱动（motion/vision）/摸头/夜间/手动保持态（W9b） 且距最近用户真实互动（`last_user`，W9a）超 4s 时排程；任一条件破坏立即 `pause()`（本次取消），条件恢复后重新计 15~30s。
- **触发配比**（开启后每 15~30s 一次）：85% 微望（锚定正前方 yaw ±8°~18°、pitch 45±3°，不基于当前位以防漂移）／15% 回正前方（0/45）；全部走 25°/s。原来的 ±30°~70° 环视与 120°/s 快瞥已不再使用（`kSlewGlanceDps` 常量保留仅为门禁对照）。
- **速度分级**（2026-12-06 N07/N08，SDD-01 §M2；全部档位 ≤ 物理上限 ω_max=240°/s、α_max=4000°/s²）：

  | 速度档 | 角速度 | 用途 |
  |---|---|---|
  | cmd 手动指令 | 240°/s | 手动摇杆/cmd：快而稳、跟手 |
  | glance 快瞥 | 120°/s | 2026-12-08 起不再使用（常量保留作门禁对照） |
  | wobble 晃后摇摆 | 90°/s | 晃后衰减摇摆 |
  | pet 归中/回放 | 60°/s | 上电归中、示教回放/跳舞/手势输出 |
  | look 跟踪 | 40°/s | 视觉跟踪/look 原语：慢且丝滑 |
  | rub 蹭手 | 110°/s | 摸头反应（2026-12-09 由 30 提到 110：原档太软，摸上去像没反应） |
  | return 回正 | 25°/s | 回正/晃后扶正/待机微望：缓缓 |

  蔫态修饰（低电 <15%）：所有档位速度 ×0.5、动作幅度 ×0.6；夜间（`night`）：禁用快档，输出角速度上限压到 90°/s。档位表与固件枚举的一致性由 tests/test_p8_motion_easing.py 门禁。

### 动作注册表与意图协议（N65/N66/N71，2026-12-06）

- **注册表单一真源**（N65）：`protocol/actions.v1.json`（`version` 与 `intent_version` 联动）。后端、AI prompt 生成（N68）、网页面板渲染（N69）同读一份；固件动作表由 `tools/gen_action_registry.py` 构建期生成 `firmware/main/action_registry.h` 并入库，`tests/test_action_registry.py` stale 门禁（重新生成不一致即红），**禁运行时两份**。具名动作走既有 `motion` 帧 `cmd` name 枚举（**不新增帧类型**），未知名回 `E_UNKNOWN_TYPE`；支持全集经 hello `motion_names[]` 回显。命名映射表（前端 PRESETS 4 条 / 语音白名单 5 条 / AI action 13 值）在注册表 `naming_map` 落档，是四通路收口（N75）基线。
- **look/nudge 方向原语**（N66）：`look`=绝对方向（词表与目标角见注册表 `directions`：**到位后保持注视，不自动回中**，仅显式 `center/看我` 或高层仲裁离开）；`nudge`=相对当前位姿偏移，程度副词档写死：稍微 ±8° / 正常 ±20° / 大幅 ±40°，结果由固件软限位钳制。两原语走 `cmd` 通道（经插值层与 W9 仲裁）。
- **四通路收口**（N75）：文本（`chat_service.parse_motions`）/ 语音（`voice_assistant.ACTION_WHITELIST` 与逐帧位姿）/ 网页（`GET /actions` 取注册表 + `naming_map.frontend_presets` 别名，前端不再存逐帧 cmd 表）/ 固件（`action_registry.h` 生成物）四处全部从同一份注册表派生；后端统一解析器 `backend/action_registry.py` 提供 `parse_steps`（N74 正则极速通道）、`is_action`、`channel`、`label`、`direction_target`、`nudge_offset`。`tests/test_action_registry.py::test_no_second_handwritten_table` 以 grep 证明无第二份手写清单。
- **意图协议**（N71）：intent 是**后端内部结构，不上线**；下发仍走既有 `emotion` / `motion{cmd}` / speak 通道。schema：`{"intent_version": <与注册表联动>, "steps": [{"action": <注册表 name>, "args": {...}?, "speak": str?}, ...]}`；未知字段忽略、未知动作丢步（不假装执行）。序列边界（写死）：**最大步数 6；总时长上限 30s；单步超时 max(2×duration_ms, 2000ms)**；单步失败（超时/非法）跳过该步继续，**连续 2 步失败整序列中止并回 neutral，不重试**。抢占：用户中途合法 `cmd` 到达 → 序列立即中止、不排队、不恢复（人类优先；恢复语义另立节点）。speak↔动作对齐容差 **±200ms**（真机可收窄至 100ms，禁放宽 >300ms）。执行调度（N73 衔接）：定时推进为主 + 到位确认兜底（到点查 `state` 到位误差 ≤2°，未到位最多再等一个 duration_ms；禁止拿完成确认当唯一条件）。门禁：tests/test_action_registry.py。
- **执行层与门禁一致性**（2026-12-06 复验补齐）：文本聊天执行器 `chat_service.ChatSession` 与意图调度器同口径——单步窗口 `max(2×duration_ms, 2000ms)`（`action_registry.duration_ms`），单步失败跳过、**连续 2 步失败中止并回 neutral(0°,45°)**，链路丢失/让位（`offline`/`observer`）立即中止且不计入步失败；`ACTION_INTENT`（是否明确要求动作）由注册表 gesture 别名 + ≥2 字方向词派生，**不再是第二份手写清单**。`is_action` 只允许 `type=look/nudge` 带 `:` 参数（`nod:left` 一律非法）。
- **前端模块门禁**：`tests/test_web_module_syntax.py` 把 `web/js/*.js` 复制成 `.mjs` 后 `node --check`，强制按 ES 模块解析。理由：`node --check x.js` 会先按 CommonJS 解析、失败再回退探测且**不报错**，曾让「一个 `await` 落在非 async 回调里 → index.html 唯一入口脚本不执行 → 整页白屏」在 451 项全绿下漏过。同文件还校验入口模块存在性与相对 import 可解析。
- **保持到位**：看过去后保持注视，不自动弹回正中；只有回正动作/新指令改变朝向。（头部微呼吸已删，注视期间头是真正静止的。）
- 可观测：触发后 ~1.2s 内 `state.motion = "look"`。

### HeadPet 摸头蹭手

- **转换沿**（Press/SwipeForward/SwipeBackward 首次）：记录抚摸前位姿与表情（`_prev_yaw/_prev_pitch/_prev_emotion`）。
- **抚摸中**：表情 happy 不超时（屏腮红+爱心）；舵机每 1.5~2.5s 随机两动作之一（80% 轻蹭 pitch+6°~12°、左右 ±5°~8°／20% 惊喜 pitch+12°~15°、左右 ±3°），全部基于抚摸前基线向上、不做反向切换，速度档 30°/s（2026-12-08：原来三档随机乱跳、幅度 25°~40°、60°/s，手心底下像抽动）；motion/vision 驱动中与手动 cmd 后 800ms 内不蹭（让位），表情装饰照常。
- **Release**：表情立即恢复 `_prev_emotion`（原生命周期语义）；3s 后舵机以 30°/s 平滑回 `_prev_yaw/_prev_pitch`；Release 丢失时固件 12s 兜底解除摸头态。

### IMU（BMI270）

- **摇晃**：mag>1.8 或 <0.3 连续 2 拍 → dizzy 3s + 头部随晃左右摇摆（±18° 衰减正弦 1.5s，速度档 90°/s）；停稳后缓速（25°/s）扶正回正（0/45），不立刻卡死。
- **拿起**：合加速度持续偏离静息窗口（mag ∈ [1.25,1.8] 或 [0.3,0.75] 持续 ~300ms）→ surprised 3s + 仰头看人（pitch+15°、yaw 偏 20°，40°/s）；摇晃检测优先于拿起。
- 无左右侧边传感器：左右交互由 Si12T 前后滑 + BMI270 倾斜组合补足（前后滑表情映射见 touch 契约）。

### W9a 双计时器：链路心跳 ≠ 用户互动

- `last_rx`（链路活跃）：任何入站帧（含 `ping`/`hello`/`state_req`）刷新，**仅**用于心跳超时进 safe。
- `last_user`（用户真实互动）：仅 `cmd`/`rgb`/`emotion`/`face_pose`/`face`/`face_target`/`motion`/`volume`/`config`/`wifi_cfg`/`zero_cal` 帧与触摸/IMU 事件刷新；`ping`/`hello`/`state_req` 一律不算。
- IdleMotion 排程（4s）只看 `last_user`——连着电脑每秒 ping 时，待机张望照常工作，不再被心跳冲掉。（降背光 60s / 柔和卸力 120s / 空闲困倦 30s / 呼吸微动门控已按 2026-12-07 老板裁决全部删除。）

### W9b 手动保持态：指哪停哪

- `cmd` 定位即进入 `manual_hold`：IdleMotion **永久让位**，头部一直保持在用户所停角度，绝不自动还原/回中。
- 仅两类路径解除 `manual_hold`：① `cmd` 帧带 `center:true`（显式回正，移动到 (0°,45°) 后交还待机生命感）；② 触摸/摇晃/拿起、`face_target` 视觉目标、`motion` 手势动作等主动交互接管（该交互结束后恢复纯待机语义）。
- 模拟器镜像：`submit(..., center=True)` 解除；`simulate_touch/simulate_shake/motion_command/set_face_target` 解除。

### 护机

- 夜间模式降亮度（AXP2101）。（长时无交互柔和卸力与 `wake_from_power_save` 路径已按 2026-12-07 老板裁决「不要睡眠功能」删除。）
- **静止卸力（2026-12-09 起默认关闭）**：2026-12-08 的版本是「目标与输出稳定 400ms 后断两轴力矩（`EnableTorque(0)`）」，缺省开。**真机上这条被证伪**：俯仰轴断力矩后头部确实被重力拽下去，`target_pitch=63` 时实测停在 6.5°，目标与实测长期差 50° 以上，表面上像是「怎么调零点都仰着/垂着」，实际是保持力被切断、头的位置由重力和摩擦决定而非目标角决定。因此 `relax_enabled_` 缺省改为 **false**，`config.torque_relax=true` 才启用。关卸力后 20/26/32/38/45° 五档全部稳停、八秒无漂移、`shrunk` 全程 false。保留的语义：启用时任何新目标到达的当拍立刻重新上力并先读实际位置对齐再走（避免手掰过之后猛跳回旧目标）、卸力期间不写总线（保活重发暂停）、`state.relaxed`/`relax_cnt` 可观测、safe 态不卸力、示教期间由 motion 引擎自己管卸力。SCSCL 在到达时间≠0 时是否真的采用速度寄存器仍**待真机确认**。
- 低电 <15%：行程收窄 ±40°/pitch 25°~65°、速度降档（`control.cpp:1102` ×0.5；待机张望路径 `:1072` 叠加后实际 ×0.25，待真机核对）、IdleMotion 幅度 ×0.6（`:1054`）；低电期间表情 sad 持续（恢复后回 neutral）。头部微呼吸已删。

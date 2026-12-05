# StackChan 设备协议契约 v0.1

这份文档是测试侧的验收基准。固件/后台实现只要行为对得上，字段名可协商，但改动必须先改这里。

## 传输

1. WebSocket（网页端 ↔ 本地后台，后台再桥到设备串口）
2. 串口（后台 ↔ ESP32-S3）：行式 JSON，一行一条，`\n` 结尾，UTF-8

两者消息体一致，因此模拟器用同一套编解码。

## 上行（客户端 → 设备）

| type | 字段 | 说明 |
|---|---|---|
| `cmd` | `id` 任意、`yaw` 数字(deg)、`pitch` 数字(deg) | 控制指令，高频发送，允许覆盖 |
| `ping` | `t` 客户端单调时钟 | 心跳/测延迟，设备原样回传 `t` |
| `state_req` | — | 立即要一帧状态 |
| `rgb` | `preset` 数字 0..5（0=关；也接受 Web 的字符串 id） | 手动切灯效；置用户覆盖，直到下次表情触发 |
| `emotion` | `name` 字符串、可选 `hold_ms` 数字（200..30000） | 触发一次表情（缺省约 4.5s 后回落 neutral；带 `hold_ms` 时按该时长，AI 可按句长下发；越界按端点夹紧，非法值按缺省），并自动联动灯效 |
| `config` | `night` 布尔、`mute` 布尔 | 后台按本地时间推送的深度夜间配置；`mute` 跟随 `night`（夜间静音、白天解除），`STACKCHAN_MUTE_LOCK=1` 时白天帧仍带 `mute:true`；`STACKCHAN_NIGHT_DISABLE=1` 为调试门，全天白天且不隐式改 `mute` |
| `wifi_cfg` | `ssid` 字符串（UTF-8 字节 1..32）、`password` 字符串（UTF-8 字节 0 或 8..64） | 运行时配网（2026-12-05，T1）：写入 NVS 并排队重连 STA；非法 → `E_INVALID_TYPE` / `E_OUT_OF_RANGE`；任何链路（serial/tcp）都可下发；不查 controller 身份（配网属链路维护，单客户端受信通道）；`password` 仅在线传输，不进日志/数据库/回显 |
| `volume` | `value` 数字 0..100 | 设置音量绝对值（不是相对步进）：落 NVS namespace `stackchan`、key `volume`，重启后保持；非整数按就近取整；越界 `E_OUT_OF_RANGE`、非数字 `E_INVALID_TYPE`；回 `state` 帧回显。与 `config.mute` 独立：mute 只控是否出声，不改音量值。**不得塞进 `config` 帧**——夜间深度配置会冲掉用户音量（P-13）。观察者下发回 `E_NOT_CONTROLLER`（2026-12-05，T3） |
| `face_target` | `yaw` 数字(deg)、`pitch` 数字(deg) | 绝对目标角，行程与 `cmd` 相同（yaw ±128°、pitch 3..87°），越界整帧拒收 `E_OUT_OF_RANGE`。到达时若设备端跟头 `face{on}` 已开，先退出跟头再按目标角驱动；连续 500ms 无新 `face_target` 交还控制权（回 idle，保持当前位姿）。与 `face{on}` 互斥；PLAY/DANCE 回放期间让位给动作（回放结束或 stop 后生效）；受单写者纪律、人类优先、safe 全停约束（见 P4 契约）。观察者下发回 `E_NOT_CONTROLLER`（2026-12-05，T3） |

## 下行（设备 → 客户端）

| type | 字段 | 说明 |
|---|---|---|
| `hello` | `fw`、`role`(controller/observer)、`limits{yaw,pitch,safe_margin}`、`cmd_max_hz`、`heartbeat_timeout`、`caps[]` | 连接后首帧；`caps` 声明固件支持的可选能力（`rgb`/`emotion`/`night`/`motion`/`face`/`camera`） |
| `queued` | `id`、`depth`、`t`、`rx_t` | 指令已受理（不代表已执行） |
| `state` | `t`、`yaw`、`pitch`、`target_yaw`、`target_pitch`、`battery`、`mode`(online/safe)、`controller`、`emotion`、`rgb_preset`、`night`、`muted`、`volume` | 20Hz 主动推送 + 按需；`volume` 是 0..100 的当前音量回显（2026-12-05，T3） |
| `pong` | `t`、`rx_t` | 心跳回包，`rx_t` 是设备收到时的单调时钟 |
| `error` | `code`、可选 `axis`/`id` | 见下 |
| `wifi_cfg_ack` | `state`="saved" | `wifi_cfg` 回执（2026-12-05，T1）：saved 表示已落盘，不代表已联网；经 TCP 下发时重配必断链，回执可能收不到，客户端以断链 + 后续 event/重连为准 |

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

0. **零点与中位**（2026-12-03 总监拍板）：yaw 逻辑零点 = 0°，行程 ±128° 左右对称，`-1°` 是合法左转，不得拒收；pitch 中位 45°。归中 = `(yaw 0°, pitch 45°)`。
1. **安全限位**：行程按固件实测值——yaw ±128°、pitch 3..87°；执行角度再内缩 5°。越界指令整帧拒收，不得部分执行、不得输出 PWM 毛刺。
2. **限速**：执行频率 ≤ 50Hz；指令是最新值覆盖，队列深度恒为 1，禁止积压。
3. **心跳**：超过 3.5s 无任何 `cmd`/`ping` 即判离线，`mode=safe`，目标锁定当前角度（保持），不主动回中。心跳由链路持有者（backend）维持：设备连接期间 backend 每 1s 向设备发一帧 `ping`；浏览器 controller 的 `cmd`/`ping` 转发同样刷新心跳。浏览器标签页后台节流导致前端 ping 暂停，不应再把设备拖进 safe（2026-12-05 定，此前真机整夜 safe 的根因）。
4. **互斥**：同一时刻只有一个 `controller`，其余为 `observer`，观察者指令返回 `E_NOT_CONTROLLER`。调试接管：任一 WS 客户端可发 `{"type":"controller_takeover"}`，backend 立即把 controller 位移交该客户端（回 `hello role=controller`），并给原 controller 重发 `hello role=observer`；仅用于本地调试窗口，设备侧无需改动（serial 链路本来就是唯一设备通道）。（2026-12-05 定）
5. **延迟**：`queued.rx_t - ping.t`（同机）应 <100ms P95；客户端用 `ping.t` 与 `rx_t` 的差值即可算单向延迟，不需要对时。
6. **恢复**：断线重连后 ≤2s 可继续控制，`mode` 回 `online`。

## 联调修正（2026-12-03，P0 真联调）

1. **`queued` 由后台回执**：固件端不再对合法 `cmd` 逐帧回 `queued`（115200 串口逐帧回执会打满带宽），只在错误时回 `error`；设备→后台只保留 20Hz `state` 流。本地后台在校验合法后立即向浏览器回一条 `queued`（`id`/`depth`/`t`/`rx_t`）。延迟仍以 `ping`/`pong` 客户端自计时为准。测试模拟器保留逐条回执以兼容现有用例。
2. **后台下行合并**：本地后台对 controller 的 `cmd` 按 50Hz latest-wins 合并后下发；用 `perf_counter` 循环补齐（Windows asyncio 定时器 15.6ms 早醒，单次 `sleep` 会跑到 ~64Hz）；超频帧直接丢弃并在 `/healthz` 的 `cmd_dropped` 计数；`ping`/`state_req` 不参与合并。
3. **后台 `state_req` 仅探活**：设备 20Hz 主动推送 state，后台不再固定 50ms 轮询；只在连续 1s 收不到 state 时补发一次 `state_req`。真机 20Hz 推送时从不触发；模拟器串口不推 state，靠它兜底（否则 `run_p0.py --ws` 会卡在 `wait_state`）。

## 与固件现状的差异（2026-12-03，总监确认）

1. `servo_bus.cpp` 注释写 yaw 为 "continuous" 是误标：实际走 Feetech SCSCL 位置模式（`WritePos`/`ReadPos`，raw 0..1000，zero=460），具备绝对位置反馈，行程 ±128°。开发会清理该注释，`state.yaw` 契约成立。
2. pitch 行程 3..87°，与本文件一致。`control.h` 里 `rt_yaw_lo_/hi_`、`rt_pitch_lo_/hi_` 初值 0.0f 的隐患已确认，开发在 `init()` 里显式初始化为上述范围。
3. 固件 tick 100Hz、状态推送 20Hz、最新值覆盖、软限位、主从互斥的结构与本协议一致，字段名以 `control.cpp` 落地后为准。

## P2 事件帧（2026-12-03，传感器/头像）

设备主动上行，后台广播给所有客户端（observer 也收）：

| type | 字段 | 说明 |
|---|---|---|
| `event` | `name`、`t` + 载荷 | 传感器/状态事件 |

事件类型：
- `name=touch`，`gesture` ∈ `Press/Release/SwipeForward/SwipeBackward`（Si12T 顶部 3 区摸头）
- `name=imu`，`event=shake`（BMI270 摇晃）
- `name=power`，`state` ∈ `dim`（空闲 60s 降背光）/`sleep`（空闲 120s 卸力熄灯）/`wake`（触摸/摇晃/指令唤醒）/`battery_low`（电量跌破 15%，每次只发一次）/`night_on`/`night_off`（后台按本地时间推送的深度夜间切换）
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

- `emotion` ∈ `neutral/happy/surprised/sad/sleepy/dizzy`。保持时长按事件强度分级：轻触（`touch`/`Press`）1.4s、抚摸（`SwipeForward`/`SwipeBackward`）2.2s、摇晃（`imu`/`shake`）3.0s；`emotion` 指令缺省 4.5s，可带 `hold_ms`（200..30000）覆盖。到期回落 `neutral`；空闲 30s 转 `sleepy`，下一次触摸/摇晃/运动指令唤醒。
- 表情自动联动灯效：happy→2、surprised→3、sad→4、sleepy→5、neutral/dizzy→1。用户手动发 `rgb` 后尊重其选择，直到下一次表情触发；`sleep` 时灯环熄灭（preset 0），`wake` 恢复。
- 电量 <15%：yaw 执行范围收到 ±40°、pitch 收到 25..65°，呼吸幅度减半，并上发一次 `battery_low`。充电回到 15% 以上自动解除。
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
| `motion` | `cmd` ∈ `teach_start/teach_stop/play/dance/clear/stop` | 示教录制（卸力+ReadPos 20Hz 采样）、按时间轴回放、节拍舞、清空轨迹（仅 IDLE 可 clear）。设备状态经 `state.motion` 上报 |

下行（设备 → 客户端）：

| type | 字段 | 说明 |
|---|---|---|
| `state` | 新增 `motion` ∈ `idle/teach/play/dance/face` | 运动模式：TEACH/PLAY/DANCE 激活时优先显示，否则 face（跟头开启且未断供），否则 idle |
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
5. **safe 模式全停**：心跳超时进 `mode=safe` 时，face/motion 驱动立即停止并锁定保持，与 P0 心跳铁律一致。
6. **非法状态转移**：`motion.cmd` 与当前模式不匹配（空轨迹 play、非录制态 teach_stop 等）回 `error{code:"E_BAD_STATE"}`，不得静默忽略。
4. **断流退避**：后台对 camera 链路用 video_stream.py 状态机（live/backoff 指数退避封顶 60s，max_retries 后 failed），Web 端只读后台缓存帧，不直连设备。

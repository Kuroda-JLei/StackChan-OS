# StackChan-OS 全站 SDD v1.1 —— 全部待办、已知问题与交接说明（2026-12-05）

## Summary

**目标**：把 StackChan-OS（M5Stack CoreS3 桌面机器人 + FastAPI 后端 :8765 + Web :8094）截至 2026-12-05 的全部待办、已知问题、契约变更、验收标准与交接方式固化为一纸可独立执行的 SDD，供用户新建的会话统一执行。本轮（计划批准后）本会话只做「SDD 落库 + git 提交」（+ 依用户先前要求请顾问做最终复核），不新建会话、不实现 SDD 内任何任务——这是用户 2026-12-05 的明确选择。

**范围**：T0 仓库行尾固化（建议）、T1 Wi-Fi 有线/无线自动切换（用户点名，最高优先，不被硬件阻塞）、T2 舵机恢复后动作验收（被硬件阻塞）、T3 volume/face 契约、T4 MediaPipe 人脸/手指、T5 固件屏预览（待点头）、T6 小晓 TTS + 音量百分比 + 唱歌、T7 传感器反向触发（后端消费既有事件）、T8 P6 面板（待确认）、T9 两张建议卡（待裁决）、T10 收尾、T11 行为调度器 + presence（待确认）、T12 MCP server（待裁决）、T13 ASR/唤醒词（硬件阻塞，待裁决）。

**关键设计决策**（经顾问两轮复审 + 本会话逐条实测核实）：
1. 契约先行，且上下行帧必须不同型：T1 配网上行 `wifi_cfg`、下行回执 `wifi_cfg_ack`（v1.0 的同型歧义已修正）。
2. 配网不阻塞控制核：`wifi_cfg` 只做校验 + NVS 落盘 + 置待重配标志，回执由既有 `send(out)`（control.cpp:420-421）先发出；重配由常驻单飞 worker 延后 ≥300ms 执行（避免回执未写出就 esp_wifi_stop；经 TCP 下发时链路必断，契约写明）。
3. 凭证优先级 NVS > 编译期 CONFIG > soft-AP；配网成功立即关 AP，AP 回落 10 分钟无连接自动关闭（弱口令 stackchan123 暴露面）。
4. auto 链路状态机：有线优先、去抖（连续 3 次扫不到才判离 / 连续 3 次扫到才回切）、单飞扫描（上一轮未结束不开下一轮）、缓存上次成功 TCP 地址兜底 mDNS 失败。
5. SSID 按 UTF-8 字节 1..32 校验（中文 SSID 字符数≠字节数）。
6. volume 独立成帧（不进 config，避免夜间下发冲掉用户音量）+ 固件 NVS 持久化 + state 帧回显当前值。
7. face 绝对目标角必须先在 P4_CONTRACT 定语义：推荐给 VisionPid 加 `set_target(yaw,pitch)`（目标角语义，clamp 到 set_travel，tick 内按实测位姿做死区/迟滞/低通）；备选「后端换算误差走 provide_error」不采用（跨链路延迟会漂）。与既有 `face{on}` 互斥。
8. T7 不动契约、不动固件：PROTOCOL.md:76-78 已定义 touch/imu/power 事件，sensors.cpp 已在调 on_touch/on_imu_shake，control.cpp:796/820 已 emit_event，后端只需消费。
9. hello/state 不加 ip（避免契约膨胀）；链路身份由后端 ManagedLink.current 提供；ip 只出现在 `event name=wifi state=connected` 载荷里。

**非目标**：舵机硬件修复（待用户物理处理）、音频硬件/实体喇叭、设备 LCD 上的配网 UI、WPA3/企业网、zeroconf 强制安装、网页视觉重设计、定时任务（用户明确「先不管」）、未获裁决的 T11/T12/T13 立项。

**执行限制**：未获批准不得 pip install（mediapipe / zeroconf）；烧录仅 `flash.ps1 -Port COM3`；不派开发子代理；并发唯一（用户 2026-12-05 明确「只占用一个并发，不能开多了」：同一时间只允许一个会话做 StackChan-OS 开发，不另开并行会话）；不动设备屏 UI 会话（mvs_9dcf6e0e557e4003bca7c84faa6173f1）的文件；不新建/修改/删除定时任务；不改 git 历史、不 push；每个任务提交前全量 pytest 绿（基线 251 passed / 2 skipped，只增不减）；全程 STACKCHAN_MUTE_LOCK=1，任何 config 帧不发 mute:false。

**批准后本会话执行动作**：① 把本文件全文（CRLF）写入 `D:\jss18\AI\StackChan-OS\docs\superpowers\specs\2026-12-05-stackchan-sdd-v1.md`；② `git add` 该文件并提交到当前分支 feat/p4-devtools（提交信息见 §0，不 push）；③ 汇报落库路径 + 提交号 + §K 交接首条消息；④ 依用户先前「写完整并且顾问审核」的要求，把落库路径与 §L 处置对照发给顾问会话做最终复核，若再有意见仅更新仓库里的 SDD 文件并追加提交。全程不创建任何会话、不实现 SDD 内任何任务。

## 0. 落库与交接方式

- 本文件（canonical 计划文件，Plan Mode 唯一可写路径）：`C:\Users\jss18\.minimax\v2\sessions\2026\12\04\10-21-25-046-session_bXZzX2Y3OTE1YTEyMDI5YzQzN2JiMDEyMDlkZTYyMDVkMDY4\artifacts\plan.md`
- 落库目标（批准后执行）：`D:\jss18\AI\StackChan-OS\docs\superpowers\specs\2026-12-05-stackchan-sdd-v1.md`（沿用该目录既有 `YYYY-MM-DD-<topic>.md` 命名；全文逐字照抄，CRLF，不删改）。
- 提交：`git add docs/superpowers/specs/2026-12-05-stackchan-sdd-v1.md` → `git commit -m "docs(sdd): 全站 SDD v1.1（顾问两轮复审后冻结）"`（分支 feat/p4-devtools；不 push）。
- 交接：用户自行新建会话，模型用与本会话相同的 Kimi 模型（用户 2026-12-05 指定，本会话不代填模型键），且只占用一个并发（不另开并行开发会话或子代理）；把 §K 的「交接首条消息」整段粘贴为新会话第一条消息。新会话第一轮只做「基线复跑 + 重读并发文件 + 复述 SDD 要点 + 停下等指令」（用户选择）。
- 顾问复审记录：v1.0 经顾问会话 `mvs_000da0ee2ec445df8ae685c403d7d06c` 复审提出 A1–A5（阻断）、B1–B4（完整性）、C1–C5（建议）；v1.1 逐条处置见 §L。A1「plan.md 未落盘」经核实为顾问查的是仓库路径（Plan Mode 禁止写仓库），本文件确实在 canonical 路径（146 行、CRLF、已回读首尾），§0 的落库步骤即闭环。

## A. 现状快照（2026-12-05 实测）

- 设备：M5Stack CoreS3（ESP32-S3），固件 0.1.0 已烧录，插在 COM3（USB Serial JTAG，VID_303A / PID_1001）。
- 后端 FastAPI :8765 当前未运行（上一后台实例在舵机排查时被终止，属预期）；关机前串口链路、state 20Hz 遥测、聊天、视觉双缓冲均实测正常。启动命令见 §H。
- 网页静态站端口 8094（start.ps1 或手动起）。
- LLM：环境变量 STACKCHAN_LLM_API_KEY/BASE_URL/MODEL/TIMEOUT 已配置，聊天 source=model 实测在线；真值不入库、不回显。
- 记忆库 backend/data/memory.db 正常（WAL），事实与好感已实测累积。
- 舵机总线硬件死亡（§D P-1）：动作类真机验收全部阻塞；链路/遥测/协议/聊天/视觉/IMU 不受影响。
- 回归基线（本会话 2026-12-05 实跑）：`251 passed, 2 skipped in 33.58s`；`git status` 干净；HEAD=`397b871`（feat/p4-devtools）；7 个 backend 模块 py_compile 全过。顾问独立复跑同结果（33.06s）。
- 行尾实测：`git config core.autocrlf=true`；`git ls-files --eol` 显示 backend/app.py、tests/PROTOCOL.md、web/js/chat.js、firmware/main/control.cpp 均为 `i/lf w/crlf`。
- 当晚已完成（勿重做）：P0 保活 ping + controller_takeover + 夜间门（725af29）；P1 frame.source 双缓冲 + hello 重推锁帧（c009e9b）；P2 聊天接长期记忆（4df9bc3）；P2 多步组合动作 actions[]（397b871）。
- 本 SDD 不含定时任务（用户 2026-12-05 明确「先不管定时任务」）。

## B. Lei 的长期工作方式与硬性要求（平时要求，必须原样遵守）

1. 自主推进：睡觉/离开期间不停下来询问；与顾问商定方向后连续开发 + 测试。遇需用户决定项：记录到 §I，继续做不被阻塞的部分，不替用户决定方向。
2. 一人完成：开发 + 测试由当前会话完成，不派开发子代理；并发唯一（用户 2026-12-05：「只占用一个并发，不能开多了」）——同一时间只允许一个会话做本项目开发，不另开并行会话，顾问复核单次投递、不并发；顾问只用会话 `mvs_000da0ee2ec445df8ae685c403d7d06c`（DS）；禁用 Kimi 做子代理/顾问。
3. 全程静默：调试运行统一 `STACKCHAN_MUTE_LOCK=1`；任何 config 帧绝不发 `mute:false`。
4. 契约先行：先改契约 → 单独提交 → 再改实现 → 提交。
5. UI 纪律：未点名的布局/配色/文案不动；设备 LCD 屏 UI 归另一会话 `mvs_9dcf6e0e557e4003bca7c84faa6173f1`，不越界。T1 的网页改造已被用户点名（web/index.html、web/css/chat.css、web/js/chat.js）。
6. 凭据纪律：密钥只进 gitignored 文件；不回显真值；Wi-Fi 密码不进日志、不进数据库、不复述给用户。
7. 硬件纪律：`firmware/main/board_pins.h` 未验证引脚禁止猜测；硬件音频输出不做；实体喇叭听感不验收。
8. 质量门槛：全量 pytest 绿 + py_compile 改动文件 + 证据留档（抓帧/日志/计数/截图/时间线）；未跑回归不得称完成；被阻塞/未验证项如实标注，不夸大。
9. 烧录：已获批，仅 `flash.ps1 -Port COM3`；COM4/COM5 是蓝牙 SPP，禁止尝试。
10. 并发写者：`web/js/chat.js`、`backend/chat_service.py` 有另一会话并发修改——编辑前必重读、编辑后核对 diff 未踩掉他人改动。
11. 汇报风格：中文、结论先行、附证据、明确区分「已验证 / 未验证 / 被阻塞」。
12. 建议卡（suggest_task）：只存独立、证据确凿、修复明确的小缺陷；不滥发；用户未点卡不得执行。
13. 定时任务：用户 2026-12-05 明确「先不管定时任务」——不得新建/修改/删除任何 cron 任务。
14. 功能口径（用户原话级）：聊天不因设备未连接设限；语音首选音色=小晓（zh-CN-XiaoxiaoNeural）；「声音小一点/大一点」必须可执行并反馈百分比；长期记忆接入对话；多步组合动作；传感器反向触发聊天；人走动盯着看并配表情；手指跟踪；点头/跳舞/闪灯/唱歌。
15. 待评估功能（未点头不做）：设备屏预览窗、语音通话/麦克风入口、记忆性格面板、动作示教面板、P6 子项。

## C. 工程铁律

1. 契约唯一真源：`tests/PROTOCOL.md` + `tests/P3_CONTRACT.md` + `tests/P4_CONTRACT.md`。协议面变更先改契约并单独提交。
2. 上下行帧不同型：新增帧的上行与下行回执必须用不同 `type`（或显式 `dir`），禁止同 `type` 靠字段猜方向。
3. 行尾：工作区 CRLF（autocrlf=true 已保证）；新增文件保持 CRLF；T0 建议用 .gitattributes 固化。
4. 固件单写者纪律：face/motion/teach 位姿只能从控制核 tick 的同一 submit 点进入（PROTOCOL.md:129）；safe 模式全停（:132）；人类优先（:131）。
5. 不得在 `ControlEngine::on_line` 内做任何阻塞 >100ms 的操作（心跳 1s ping、喂狗）；重活一律投递独立任务。
6. 回归门槛：`py -3.12 -m pytest tests/ -q --ignore=tests/p1` 绿（基线 251 passed / 2 skipped，只增不减）+ 改动文件 py_compile。
7. 环境坑（勿重试）：run_code 内无 setTimeout；`read(offset,limit)` 读片段后不可整写回（会截断文件）；grep 敏感词（.env/dotenv）被数据闸门拦；PowerShell 正则含未转义括号会炸；`Start-Process` 传 env 会丢；esptool 打 COM4/COM5 必失败；top-level write/todowrite 须在 run_code 内调用。

## D. 已知问题与阻塞清单

| # | 问题 | 证据 / 现状 | 出路 |
|---|---|---|---|
| P-1 | 舵机总线硬件死亡：pitch（id=2）焊死 58.4° 拖死整条半双工总线；ESP 复位后 read_deg 仍失败、实际值恒 (0,45)；力矩切换/远程复位均无效（ESP 复位不给舵机断电） | `firmware/build/servo_fault_evidence_20261205.md` | 用户物理处理：整机断电重启 → 重插舵总线 → 排查/更换 pitch 舵机。恢复判据：双轴 read_deg 合理且 cmd 可控到位。阻塞 T2、T4 实机跟随、T5 屏动效验收 |
| P-2 | 假在线：总线死期间 `/healthz` 仍报 `device_connected:true`（state 帧 t 冻结 ≥4 分钟） | 同上证据文件 | T9 卡 2（state_age_s）+ 卡 1（servo_ok/servo_err）；若 T9 未执行，按 §J 作为已知缺陷交付 |
| P-3 | mDNS 发布条件：顾问指出仅 STA 成功才发布（`if (sta) mdns_publish();`）；本会话核实 `net_start_task`（transport_tcp.cpp:380-419）内 STA 初始化在 :394、AP 回落 :398、`mdns_publish()` :401 | firmware/main/transport_tcp.cpp | T1：实施前先读 :380-405 确认条件，改成 STA/AP 双模都发布 |
| P-4 | 后端静态链路：`DEVICE_SPEC` 未设即拒绝启动（app.py:32、:301）；frame 门 `self.link.spec.startswith("tcp:")`（app.py:280）；ManagedLink 静态 spec（device_link.py:123-178） | backend/app.py、backend/device_link.py | T1：auto 模式 + retarget + current |
| P-5 | zeroconf 未安装；Windows 解析 stackchan.local 依赖系统 mDNS | py 3.12 实测 find_spec=False | T1：可选增强；兜底 = 手动地址输入（复用 wsInput）+ 缓存上次成功地址；192.168.4.1 soft-AP 兜底仅在本机自开热点时成立（该地址已证伪为校园网他机）；安装需用户批准（§I） |
| P-6 | ai_brain 只渲染 context 末 6 条 | backend/ai_brain.py:241 | 记忆注入已按「尾部 ≤3」规避；扩上下文先改此处 |
| P-7 | 实体喇叭不可验；环境缺 ffmpeg/librosa | 音频链走 pydub/soundfile/edge_tts | T6 范围=协议层 + 文件合成；真机听感不验收 |
| P-8 | chat.js / chat_service.py 并发写者 | 另一会话整晚活跃 | §B-10 |
| P-9 | soft-AP 弱口令长期暴露：STA 失败即回落 AP，口令硬编码 `stackchan123`（transport_tcp.cpp:28-29），无时限 | firmware/main/transport_tcp.cpp | T1 契约写明：配网成功立即关 AP；AP 回落仅在无凭证/STA 失败时开启，10 分钟无客户端连接自动关闭并回 STA 重试 |
| P-10 | 幽灵串口：拔线后 Windows 枚举延迟，`scan_serial` 仍可能列 COM3 → auto 来回抖 | 风险推演 + 既有 USB 监听经验 | T1：连续 3 次（2s tick → 6s）扫不到才判离；连续 3 次扫到才回切 |
| P-11 | 探测重叠：2s tick 内并发探多个地址各 ~1.2s，未装 zeroconf 时 mDNS 更慢 | 风险推演 | T1：单飞扫描（上一轮未结束不开下一轮）+ 缓存上次成功地址 |
| P-12 | 契约错误表缺 `E_BUSY`（固件 transport_tcp.cpp:161 已在用） | tests/PROTOCOL.md:37-43 | T1 契约补登记（若用 busy 回执） |
| P-13 | `config` 帧只承载 night/mute（PROTOCOL.md:21、:97）；把 volume 塞进去会在夜间下发时冲掉用户音量 | tests/PROTOCOL.md | T3：独立 `volume` 帧 + NVS 持久化 + state 回显 |
| P-14 | `face` 帧当前只有 `on` 布尔（PROTOCOL.md:112、control.cpp:345-359）；`vision_pid.h` 只有 enable/provide_error/tick/set_travel，无绝对目标角接口 | tests/PROTOCOL.md、firmware/main/control.cpp、vision_pid.h | T3：先在 P4_CONTRACT 定语义（推荐 VisionPid::set_target），再实现 |

## E. 任务规格

### T0 仓库行尾固化（建议，5 分钟，不阻塞）
- 新建 `.gitattributes`：`backend/*.py text eol=crlf`、`tests/*.py text eol=crlf`、`tests/*.md text eol=crlf`、`web/js/*.js text eol=crlf`（firmware C/C++ 不写规则，避免 renormalize）。
- 加完必须 `git status` 确认无大面积 renormalize diff，只提交 `.gitattributes` 本身。

### T1 Wi-Fi 有线/无线自动切换（最高优先；用户点名；不被硬件阻塞）
目标：插线自动走串口（VID_303A），拔线几秒内自动切 Wi-Fi TCP（mDNS / AP 兜底 / 缓存地址自动发现）；切换窗口内网页聊天、3D 姿态同步、摄像头画面传输均不得中断；设备支持运行时配网（NVS 持久化、断电重连）；网页「设备连接」弹窗支持状态查看、扫描切换、一次配网。

契约变更（先改 `tests/PROTOCOL.md` 并单独提交）：
1. 上行新增 `wifi_cfg`：`ssid` 字符串（UTF-8 字节 1..32）、`password` 字符串（UTF-8 字节 0 或 8..64）；语义=写入 NVS 并排队重连 STA；非法 → `E_INVALID_TYPE` / `E_OUT_OF_RANGE`；任何链路（serial/tcp）都可下发；不查 controller 身份（配网属链路维护，单客户端受信通道）。
2. 下行新增 `wifi_cfg_ack`（与上行不同型）：`state="saved"` 表示已落盘，不代表已联网。
3. P2 事件帧补 `name=wifi`：`state` ∈ `connecting` / `connected` / `failed_ap`；`connected` 附 `ip`（事件载荷，不进 state 帧）。
4. 错误表补登记 `E_BUSY`（固件已在用），用于「重配进行中」。
5. 新增「Wi-Fi 引导行为」小节：凭证优先级 NVS > 编译期 CONFIG > soft-AP 兜底；STA 10s 无 IP 回落 soft-AP「StackChan-OS」（192.168.4.1:8765）；mDNS `_stackchan._tcp`（stackchan.local:8765）在 STA 与 AP 双模都发布；配网成功立即关 AP；AP 回落 10 分钟无客户端连接自动关闭并回 STA 重试；`wifi_cfg` 触发的重连走同一路径（失败同样回落 AP 并上发 `failed_ap`）；经 TCP 下发 `wifi_cfg` 时回执可能收不到（重配必断链），客户端以断链 + 后续 event/重连为准。

固件改造（firmware/main/）：
1. `transport.h` 新增 `void transport_tcp_wifi_configure(const char* ssid, const char* pass);`（只落 NVS + 置待重配标志，不做重活）。
2. `transport_tcp.cpp`：
   - NVS 读写助手（namespace `stackchan`，keys `wifi_ssid` / `wifi_pass`；`nvs_open` READWRITE → `nvs_set_str` → `nvs_commit` → close）。
   - boot 序列（`net_start_task` :380-419）：先读 NVS（非空 → `wifi_init_sta(NVS)`；空且 CONFIG 非空 → `wifi_init_sta(CONFIG)`；否则 AP；失败沿用现有 teardown → AP）。
   - mDNS 改双模发布（去掉 STA-only 条件；实施前先读 :380-405 确认现状）。
   - 常驻单飞 `wifi_recfg_worker`（队列深度 1，禁止每次 `xTaskCreate`）：被唤醒后先延 ≥300ms 确保回执已写出，再按现有拆除顺序（杀 `sta_reconnect_task` → 注销事件实例 → `esp_wifi_stop` → `wifi_init_sta(新)`）；成功 → `mdns_publish()` + `event wifi connected(ip)`；失败 → `wifi_init_ap()` + `event wifi failed_ap`；重配进行中再收到凭证 → 覆盖待生效参数并回 `E_BUSY`，不得并发重配。
   - AP 限时关闭：记录 AP 启动时刻与客户端连接状态，10 分钟无连接 → 关 AP 回 STA 重试。
3. `control.cpp`：strcmp 链加 `wifi_cfg` 分支（放 `config` 分支 :383 前）：校验类型/字节长度 → `transport_tcp_wifi_configure` → `out = {"type":"wifi_cfg_ack","state":"saved"}`；非法 → `error_json`；回执由既有 `send(out)`（:420-421）发出后 worker 才动手。

后端改造（backend/）：
1. 新模块 `device_discovery.py`：`scan_serial()` 用 `serial.tools.list_ports.comports()` 过滤 `vid==0x303A` → `id=serial:COMx`、`label=USB 串口 (COMx)`；`scan_tcp()` 并发探测 `stackchan.local:8765`、`192.168.4.1:8765` 与「上次成功地址缓存」（`asyncio.open_connection` ~1.2s 超时，连上即关；`zeroconf` 可 import 则追加 `_stackchan._tcp.local.` 浏览，缺失静默跳过）；`scan_all()` 合并去重、serial 排前；候选结构 `{id,kind,label}`。
2. `device_link.py`：ManagedLink 增 `async retarget(spec)`（换 spec + 关当前 client，监督循环下轮用新 spec 重连）与 `current` 属性（`{id,kind,label,connected}`）；Hub/WS 零改动。
3. `app.py`：`DEVICE_SPEC` 未设或 `auto` → auto 模式（不再 raise；显式 `serial:` / `tcp:` 保持旧行为）；auto 监督任务 2s tick 且**单飞扫描**：serial 在线 → 保持；serial 连续 3 次扫不到 → 切在线 tcp 候选；tcp 期间 serial 连续 3 次扫到 → 回切（有线优先）；全灭 → 保持重试；`Hub.on_device_msg` 的 frame 门由 `spec.startswith("tcp:")` 改读 `hub.link.current.kind=="tcp"`。
4. REST：`GET /device/scan` → `{ok,auto,current,candidates[]}`；`POST /device/connect`：`{link:"serial:COM3"|"tcp:host:8765"}` → retarget 并关 auto，`{mode:"auto"}` → 开 auto，坏 spec → 400 `{ok:false,error}`；`POST /device/wifi`：`{ssid,password}` 校验（字节 1..32 / 0|8..64）→ `hub.link.send({"type":"wifi_cfg",...})`，链路离线 → 503；密码不进日志、不入库。

网页改造（用户已点名 `web/index.html`、`web/css/chat.css`、`web/js/chat.js`；动手前重读 chat.js）：
1. `index.html` `#connectionDialog`（:171-183）内追加：状态条 `#linkStatus`（绿点「已连接 · USB 串口 (COM3)」/「已连接 · Wi-Fi 无线 (stackchan.local)」；离线显示「自动搜寻中」）；「自动识别」开关 `#autoLinkToggle`（默认开）；`#deviceList` 列表 + 刷新钮；`<details>` 折叠「无线配网」面板（ssid/password 输入、「写入设备」按钮、校园网提示「先打开 Windows 移动热点，再把热点名称密码写入设备；写入成功即可拔掉烧录线」）。不加顶栏按钮、不加页面，保持冷钛灰毛玻璃质感。
2. `chat.js`：复用 `serviceUrl()`（:78，fetch /healthz 在 :218）取后端 http 地址；弹窗打开（:827-837）时 `GET /device/scan` 渲染列表；点列表项 → `POST /device/connect` → 刷新状态条；开关 → `{mode:"auto"}`；写入 → `POST /device/wifi` → 成功提示「已写入，拔掉烧录线即可无线连接」；失败统一显示在 `#connectionDetail`。
3. `chat.css`：复用 field-label / connect-submit / icon-button 风格，新增最小列表行 / 开关 / details 样式。

测试（新文件 `tests/test_p5_device_link.py`）：monkeypatch 扫描器构造候选矩阵——serial 优先、掉线切 tcp、tcp 期间 serial 出现回切、双灭重试、去抖（连续 3 次）、单飞扫描（上一轮未结束不开下一轮）；retarget 后 run 循环用新 spec；`/device/scan` 形状、`/device/connect` 坏 spec 400、`/device/wifi` 离线 503 与在线帧内容断言（`_RecLink` 捕获，断言 type=`wifi_cfg` 且密码不落日志）。

真机验收五步（烧录已获批，全程 MUTE_LOCK=1）：
1. 插线：auto 识别 `serial:COM3`，hello/state 正常。
2. `POST /device/wifi` 写入本机热点 → `wifi_cfg_ack saved` → `event wifi connected(ip)`。
3. 拔线：几秒内切 `tcp:stackchan.local:8765`；`/state` 恢复 20Hz；网页聊天不断；**网页 3D 模型姿态同步不中断**——可执行检查：切换前后各抓一段 WS state 帧序列，确认 `yaw/pitch/target_yaw/target_pitch/emotion/rgb_preset` 广播无断档、`web/js/robot_3d.js` 视图跟随无停顿；camera 帧入 vision_api。
4. 插回线：自动回切 serial，同样复查 3D 同步无断档。
5. 设备断电重启：NVS 凭证直连热点（无 AP 窗口）；AP 回落限时关闭行为另行验证（无凭证场景）。

实施顺序：契约提交 → 后端 TDD 提交 → 固件 build + flash + 真机验收提交 → 网页提交。

### T2 舵机硬件恢复后的动作验收（被 P-1 阻塞）
- 恢复判据：pitch/yaw `read_deg` 数值合理且 `cmd` 可控到位。
- 复验：MOTIONS 12 指令逐个 e2e（greet/dance/think/nap/sing/center/nod 等）+ 组合命令（如「先点头再转转头」）验证 `action_steps` / `action_label` / 逐步失败降级 / 好感累积 / rgb 联动。
- 证据：WS 抓帧 + `/state` 时间线 + 测试计数。

### T3 volume 绝对 0-100 + face 绝对目标角（契约先行；真机部分并入 T2）
契约（PROTOCOL.md + P4_CONTRACT.md，先改先提交）：
1. 独立上行帧 `volume`：`value` 整数 0..100（绝对值，非相对步进）；语义=设置并持久化到 NVS（namespace `stackchan`，key `volume`），重启后保持；与 `config.mute` 独立（mute 只控是否出声，不改 volume 值）。**不得塞进 `config` 帧**（config 是夜间深度配置，夜里下发会冲掉用户音量，P-13）。
2. `state` 帧新增 `volume` 字段回显当前值（后端以 state 为准，不再引入新的 ack 帧型）。
3. face 绝对目标角：新增上行帧 `face_target`（`yaw` / `pitch` 绝对目标角，clamp 与 `cmd` 一致），与既有 `face{on}`（设备端跟头）互斥——`face_target` 到达时若 `vision_` 已 enable 则先退出设备端跟头；连续 500ms 无新 `face_target` 则交还控制权（回 idle，保持当前位姿）；受单写者纪律 / 人类优先 / safe 全停约束（PROTOCOL.md:129-132）。
4. P4_CONTRACT 写死实现语义：推荐 `VisionPid::set_target(yaw,pitch)`（目标角语义，clamp 到 `set_travel` 行程，tick 内按实测位姿做死区 3.0°/迟滞 1.5°/低通 tau 0.15s 收敛，复用现有 `out_y_/out_p_` 与单写者纪律）；备选「后端换算误差走 `provide_error`」不采用（跨链路延迟会漂）。`provide_error` 路径保留给设备端摄像头检测。
实现：backend 校验与调用点；firmware `control.cpp` 加 `volume` / `face_target` 分支（`face_target` 走 `vision_.set_target`，不新增第二个写者）；契约与代码先行提交，face 真机验收并入 T2。

### T4 MediaPipe 人脸/手指检测 → face_target + 网页叠加（代码可做，实机缓验）
- 前置：`pip install mediapipe`（需用户批准，§I）。
- 设计：backend 新增检测模块（帧输入双源 `device` / `webcam` → 人脸 bbox / 手指 landmarks）；误差换算成绝对目标角 → T3 `face_target` 下行；web 视觉页 canvas 叠加手指点 / 人脸框（`chat.js` 属已点名范围）。
- 不被阻塞的验收：单测（假帧）+ 网页叠加手测；实机跟随并入 T2。
- presence（进入/离开/久留）不在 T4 范围，见 T11。

### T5 固件屏实时预览（待用户点头再动）
- 固件 display 加预览模式（默认关，AI 可发帧要求开启）；web 侧「设备屏预览窗」用户原话是「评估后加入」——开工前先向用户确认（§I）。

### T6 小晓 TTS + 音量对话调节 + 唱歌（协议层可做）
- `edge_tts` 首选音色 `zh-CN-XiaoxiaoNeural`（扩展 `voice_pipeline.py` / `voice_api.py`）。
- 「声音小一点 / 大一点」→ 按 T3 `volume` 绝对语义步进（-20 / +20，clamp 0..100）→ `chat_result` 反馈「现在音量 X%」（以 state 回显值为准）。
- 唱歌：web 侧合成播放（MOTIONS `sing` 指令已在）；真机听感不在范围（P-7）。

### T7 传感器反向触发聊天（后端消费既有事件；契约与固件都不动）
- 事实基础：PROTOCOL.md:76-78 已定义 `event{name:touch, gesture∈Press/Release/SwipeForward/SwipeBackward}`、`event{name:imu, event:shake}`、`event{name:power, state∈dim/sleep/wake/battery_low/night_on/night_off}`；`sensors.cpp` 触摸任务（约 :91）已在调 `ControlEngine::on_touch(g)`、IMU 任务（约 :117）已在调 `on_imu_shake()`；`control.cpp:796/817` 与 `:820/833` 已 `emit_event("touch","gesture",...)` / `emit_event("imu","event","shake")`。**禁止新增 event name、禁止改固件。**
- 后端：Hub 收到 touch / imu 事件 → ChatSession 主动冒泡（摸头=Press、抚摸=Swipe*、摇晃=shake）；冷却 ≥60s；主动冒泡不加好感（防误触刷分，写进 P3_CONTRACT §7）；事件照常广播给所有 WS 客户端。
- 测试：注入假事件 → 主动消息生成 + 冷却生效 + 断言 PROTOCOL.md 事件表未被改动；真机触摸/摇晃可实测（Si12T/BMI270 走 I2C，不受 P-1 影响）。

### T8 P6 番茄钟/天气/日程/设置面板/表情库同步（排 T7 后；开工前用户确认优先级）

### T9 两张建议卡（用户裁决后执行，未裁决前不动）
- 卡 1（id `25d8f152`）：固件 state 帧加 `servo_ok` / `servo_err`——改 `tests/PROTOCOL.md:29` 字段表 + `firmware/main/servo_bus.h/.cpp` + `control.cpp:175-191`（state_json）。
- 卡 2（id `dd64f2ee`）：`/healthz` 加 `state_age_s`——改 `backend/app.py`（:410-415）+ 新建 `tests/test_healthz.py`（现无 healthz 覆盖）。

### T10 收尾：全量回归 + 证据包 + 顾问审
- 全量 pytest 绿（251 + 各任务新增数）；各任务证据（抓帧 / 日志 / 截图 / 时间线）汇总；交顾问审；最后向用户交报告。

### T11 行为调度器 BehaviorScheduler + presence 事件（需用户确认；路线图 Phase 1/2 缺口）
- 现状：只有 `night_now()` 夜间开关（725af29）；路线图（docs/superpowers/specs/2026-12-05-upgrade-roadmap.md:29、:36-37）要求把「什么时段做什么表情」泛化成 BehaviorScheduler（时段 × 事件 × 好感 → 情绪/动作/灯光），并补 presence（进入/离开/久留）事件与主动环视。
- 契约：PROTOCOL.md 新增 `event{name:presence, state∈enter/leave/linger}`；P3_CONTRACT 增 BehaviorScheduler 规则表。
- 排期建议：T4 之后、T8 之前；开工前需用户确认（§I）。

### T12 MCP server（需用户裁决是否立项；路线图 Phase 4）
- 现状：后端已有 REST（/motion /face /vision/ask /voice_text /state 等），未包成 MCP server；路线图（:22、:39）目标=被任意 AI 直接操控（see/listen/say/face/move/dance/sense/status/health），对接 Claude/ChatGPT/Cursor。
- 若立项：新增 `backend/mcp_server.py` 薄封装现有 REST + 环境传感（ENV 温湿度/气压，需硬件）；契约不变；需用户裁决（§I）。

### T13 ASR / 唤醒词（硬件阻塞，需用户裁决）
- 现状：语音链仅 mock（`voice_pipeline.py`），`audio_link.h` 引脚未验证（铁律禁猜线），缺真实引擎（路线图 :18、:38）。
- 阻塞：需音频硬件 bring-up + 真实 ASR（Whisper 系）+ 唤醒词/打断；未获用户批准与引脚验证前不动。

## F. 功能目标覆盖矩阵（含「本 SDD 范围」列）

| 目标 | 状态 | 本 SDD 范围 |
|---|---|---|
| AI 用摄像头看情况（后端就绪 + 设备路实测；网页路上行缺失（T15）） | 完成 c009e9b（真链路实测） | T15 |
| 主动环视 + presence（进入/离开/久留 → 表情/问候） | 未做（路线图 Phase 1） | T11（需确认） |
| 长期记忆接入对话 | 完成 4df9bc3（落库 + 好感实测） | 已完成 |
| 多步组合动作 | 代码完成 397b871；真机验收待 T2 | T2 |
| 点头/跳舞/闪灯/唱歌指令集 | 代码完成（MOTIONS 12）；真机验收待 T2 | T2 |
| 时段表情（夜间排程 night 开关） | 完成 725af29 | 已完成 |
| 时段 × 事件 × 好感 行为调度器 | 未做（路线图 Phase 2） | T11（需确认） |
| 聊天不因设备未连接设限 | 完成（离线降级实测） | 已完成 |
| 有线自动串口 / 无线自动 Wi-Fi + 一次配网 | 待做 | T1（主菜） |
| 「声音小一点」可执行 + 百分比反馈 | 待做 | T3 + T6 |
| 语音首选音色=小晓 | 待做 | T6 |
| 盯着人走动配表情 / 手指跟踪 | 待做（检测 + 跟随；presence 另计） | T4（实机需 T2） |
| 传感器反向触发聊天 | 事件已上行；后端未消费 | T7 |
| LLM 工具调用 | 现为规则化 MOTIONS/关键词；native tool_call 未立项 | 待立项（§I） |
| 被任意 AI 操控（MCP server） | 缺失（路线图 Phase 4） | T12（需裁决） |
| 语音 ASR / 唤醒词 / 打断 | 仅 mock；硬件引脚未验证 | T13（硬件阻塞，需裁决） |
| 设备 LCD 屏 UI | 归另一会话 | 不碰 |

## G. 建议执行顺序

1. T1（用户最新点名、完全不被硬件阻塞）
2. T3（T4 / T6 的契约前置）
3. T6
4. T7（IMU / 触摸可实测，演示价值高）
5. T4（代码 + 网页；实机缓验）
6. 用户硬件恢复后 T2 → T4 实机跟随
7. T11 / T12 / T13 按用户裁决；T9 按用户裁决；T5 / T8 按用户确认
8. T0（可随时，5 分钟）
9. T10 收尾

每步完成即：契约（如有）→ 提交 → 全量回归绿。

## H. 已实测命令速查（pwsh；均来自成功记录）

- 回归：`cd D:/jss18/AI/StackChan-OS; py -3.12 -m pytest tests/ -q --ignore=tests/p1`
- 编译：`py -3.12 -m py_compile backend/<改动文件>.py`
- 清端口：`Get-NetTCPConnection -LocalPort 8765 -State Listen -EA SilentlyContinue | %{ Stop-Process -Id $_.OwningProcess -Force }`
- 起后端（必须内联 env + 后台运行）：`$env:STACKCHAN_LINK='serial:COM3'; $env:STACKCHAN_NIGHT_DISABLE='1'; $env:STACKCHAN_MUTE_LOCK='1'; Set-Location D:/jss18/AI/StackChan-OS/backend; py -3.12 -m uvicorn app:app --host 127.0.0.1 --port 8765 *> D:/jss18/AI/StackChan-OS/firmware/build/backend_run.log`
- 探活：`Invoke-WebRequest http://127.0.0.1:8765/healthz` 与 `/state`（`-UseBasicParsing`）
- 烧录：`.\flash.ps1 -Port COM3`（禁 COM4/COM5）
- 依赖探测：`py -3.12 -c "import importlib.util as u; print(bool(u.find_spec('zeroconf')))"`
- 读记忆库：`py -3.12 -c "import sys; sys.path.insert(0,'backend'); import memory_store; s=memory_store.MemoryStore('backend/data/memory.db'); print(s.get_affinity())"`
- 行尾核对：`git config --get core.autocrlf; git ls-files --eol tests/PROTOCOL.md backend/app.py web/js/chat.js`
- WS 消息速查：hello 首帧 `role=controller/observer`；接管 `{type:controller_takeover}`（等第二帧 hello）；聊天 `{type:chat,id,text}` → `chat_status(thinking/moving)` / `chat_result(emotion,action,action_label,action_steps,rgb,source)`；舵机 `{type:cmd,id,yaw,pitch}` → `queued`；state 20Hz（`t,yaw,pitch,target_yaw,target_pitch,battery,mode,controller,fw,emotion,motion,rgb_preset,night,muted`）。
- 测试装配惯例：`app.Hub(_RecLink())` + `hub.device_hello` 直接赋值（见 `tests/test_p2_night_schedule.py:111-128`）；chat Rig 传 `store=memory_store.MemoryStore(':memory:')`。

## I. 需用户决定项

1. 舵机硬件处理时间（断电 / 重插 / 换 pitch）——决定 T2 与 T4 实机验收何时恢复。
2. `pip install mediapipe`（T4）、`zeroconf`（T1 增强）安装批准。
3. T5 设备屏预览窗、T8 P6 子项优先级、语音通话/麦克风入口、记忆性格面板、动作示教面板——是否做、何时做。
4. T9 两张建议卡：执行或撤销。
5. T11 行为调度器 + presence、T12 MCP server、T13 ASR/唤醒词：是否立项（当前均未立项）。
6. LLM native tool_call 升级：开放方向，未立项。
7. T1 验收所需目标 Wi-Fi：用户热点（iPhone 或 Windows 移动热点）SSID/密码，验收现场输入。
8. 新会话模型与并发（用户 2026-12-05 已定）：模型用与本会话相同的 Kimi 模型；并发只占一个，不得同时开第二个开发会话或子代理。本会话不代填模型键。

## J. 完成定义（DoD）

- 每任务：契约（如有）先行提交 + 实现 + 新增测试 + 全量回归绿（≥251 passed）+ 涉及真机的证据留档 + 独立提交。
- 整体：§F 矩阵中「本 SDD 范围」为已完成/已实现的项无遗漏；§I 悬置项全部有用户裁决记录；最终全量回归 + 证据包 + 顾问审核通过。
- 已知缺陷兜底：若 T9 两张卡未获执行，P-2（假在线）作为**已知缺陷**随交付说明一并列出，不得在报告里称「无遗留问题」。

## K. 交接首条消息（用户新建会话后，整段粘贴为第一条消息）

```
接手 StackChan-OS 长期开发。请严格按仓库里的 SDD 执行：先读
D:\jss18\AI\StackChan-OS\docs\superpowers\specs\2026-12-05-stackchan-sdd-v1.md
（全文，含铁律、任务规格 T0–T13、命令速查、需我决定项）。本会话第一轮只做三件事，做完停下等我下一步指令，不要擅自开工实现任何任务：
1) 复跑基线：cd D:/jss18/AI/StackChan-OS; py -3.12 -m pytest tests/ -q --ignore=tests/p1
   期望 251 passed / 2 skipped；git status 干净、HEAD=397b871（分支 feat/p4-devtools）。不符就停下来报告。
2) 重读并发文件：web/js/chat.js、backend/chat_service.py（另一会话在改，编辑前必重读）。
3) 复述你从 SDD 读到的：当前最高优先任务（T1 Wi-Fi 有线/无线自动切换）、被硬件阻塞的任务（舵机总线死亡）、需要我决定的项（SDD §I）。
硬性要求（SDD §B/§C 全文适用，最关键的几条）：
- 全程静默：STACKCHAN_MUTE_LOCK=1，任何 config 帧绝不发 mute:false。
- 契约先行：改协议先改 tests/PROTOCOL.md / P3_CONTRACT.md / P4_CONTRACT.md 并单独提交，再改实现。
- 烧录只允许 flash.ps1 -Port COM3；COM4/COM5 是蓝牙口，禁止尝试。
- 不派开发子代理；顾问只用会话 mvs_000da0ee2ec445df8ae685c403d7d06c；禁用 Kimi 做子代理/顾问。
- 设备 LCD 屏 UI 归另一会话 mvs_9dcf6e0e557e4003bca7c84faa6173f1，不要动它的文件。
- 不新建/不修改定时任务；未获我批准不要 pip install（mediapipe / zeroconf）。
- 每个任务提交前全量 pytest 必须绿，证据留档；被阻塞或未验证的如实说，不要夸大。
- 汇报用中文，结论先行，附证据。
- 并发：同一时间只占用一个并发（用户指定）；不要另开并行开发会话或子代理；顾问复核只单次投递、不并发。
- 模型：本会话使用与上一会话相同的 Kimi 模型（用户指定）。
```

## L. 顾问复审处置对照（v1.0 → v1.1）

| 顾问条目 | 处置 |
|---|---|
| A1 plan.md 未落盘 | 澄清：顾问查的是仓库路径，Plan Mode 禁止写仓库；本文件在 canonical 路径（已回读）。§0 增加落库步骤与提交信息，批准后落库即闭环 |
| A2 T7 重复建设 | 已改：T7 不动契约/固件，只在后端消费既有 touch/imu 事件（PROTOCOL.md:76-78、control.cpp:796/820 实测确认） |
| A3 wifi_cfg 上下行同型 | 已改：上行 `wifi_cfg`，下行 `wifi_cfg_ack`；并写入铁律 C2 |
| A4 vision_pid 无绝对目标接口 | 已改：T3 要求先在 P4_CONTRACT 定语义，推荐 `VisionPid::set_target`，备选误差方案不采用 |
| A5a ack 与重连竞态 | 已改：回执先由 `send(out)` 发出，worker 延 ≥300ms 再重配；契约写明经 TCP 下发回执可能收不到 |
| A5b 任务无上限 | 已改：常驻单飞 worker + 队列深度 1；重配中回 `E_BUSY`（并把 E_BUSY 登记进错误表） |
| A5c AP 弱口令暴露 | 已改：P-9 + 契约「配网成功即关 AP；AP 回落 10 分钟无连接自动关闭」 |
| A5d 幽灵串口 | 已改：P-10 + 状态机连续 3 次去抖 |
| A5e 探测重叠 | 已改：P-11 + 单飞扫描 + 缓存上次成功地址 |
| B1 摄像头 overclaim | 已改：矩阵拆成「看图问答（已完成）」与「主动环视 + presence（T11，需确认）」 |
| B2 时段表情 overclaim | 已改：矩阵拆出「行为调度器（T11）」 |
| B3 MCP server 缺失 | 已改：新增 T12（需裁决）+ 矩阵行 |
| B4 ASR/唤醒词 | 已改：新增 T13（硬件阻塞）+ 矩阵行 |
| C1 volume 塞 config | 已改：独立 `volume` 帧 + NVS 持久化 + state 回显（P-13） |
| C2 SSID 字节长度 | 已改：按 UTF-8 字节 1..32 校验 |
| C3 .gitattributes | 已改：新增 T0（含 renormalize 检查） |
| C4 P-2 与 DoD 冲突 | 已改：§J 增加「T9 未执行则 P-2 作为已知缺陷交付」 |
| C5 行号 | 已改：chat.js `serviceUrl()` 记为 :78（fetch /healthz 在 :218）；index.html `#connectionDialog` :171 属实 |
| 运行时评审：T1 验收漏 3D 同步 | 已改：T1 目标与验收 ③/④ 补「网页 3D 模型姿态同步不中断」及可执行检查（state 帧序列 + robot_3d.js 跟随） |

## §M 落库后终审记录（2026-12-05 本机会话追加；正文 §A–§L 冻结未动）

- M-1 落库核验：本文件与夜间会话 canonical（artifacts/plan.md）逐字节一致，SHA-256 = 84F0A575CEF5F7C96BE909496D885F341DCB9468E8812119B4317A02EDE7585E（双端一致），提交 a9550a4（分支 feat/p4-devtools，未 push，符合不 push 约定）。
- M-2 依赖实测（py -3.12）：edge_tts、mediapipe 均已安装，§I-2 的安装批准前置项自然消除，T4/T6 无环境阻塞；zeroconf 未安装，维持 mDNS 可选增强 + 192.168.4.1 兜底 + 后端缓存地址的既定设计，不新增依赖。
- M-3 真机观察（COM3，serial_dump.py 抓 12s）：无重启循环，PSRAM OOM 12s 无复现、未定论（顾问 Q1-1：坐实判据 = 连续 ≥10min + camera seq 递增出帧 + 无重启 + free heap/PSRAM 余量打印，达判据前一律表述为 12s 无复现）。串口持续刷 cam_hal: FB-SIZE: 138240 != 138240 != 153600——138240=320×216×2（实出），153600=320×240×2（申请）。顾问 Q1-2 硬约束：T1 固件第一步先把 != 两侧对上号——若 fb 按申请分配仅浪费可观察；若按实出分配而驱动仍按 320×240 拷贝/编码 = 越界读（内存安全缺陷），必须单独立项。顾问 Q1-3：T4 像素→角度标定必须用实测帧尺寸（320×216 或运行时读真实帧高），禁止写死 240（纵轴系统性偏约 10%）。
- M-4 网络甄别：192.168.4.1 实测 TTL=254、8765 拒连、arp 表无对应条目，判定为校园网（WLAN=Student）内其他设备，非机身 AP；本机 icssvc 移动热点服务 Stopped。T1 真机验收所需 2.4GHz 热点按 §B-1 由执行方现场自行处置（开热点或改用现网），不询问用户；到场不可行则挂起该验收步骤，编码任务不受影响。
- M-5 新提案 T14（控制权抢占）：用户晨批缺口——网页与设备控制权先到先得、无抢占。现状复核：app.py:205 add() 先到先得，仅存在显式 controller_takeover（app.py:477）。提案：网页端增加显式接管/释放控制权入口；后端在 controller 断开后自动释放；新连接到来时给出现占用者提示。归并位置请顾问裁定（建议紧随 T1 网页改造之后）。
- M-6 新提案 T15（webcam 帧前端上行）：后端通路已齐（vision_api POST /camera/frame + 双槽 + _pick 回落），但 chat.js 仅有 getUserMedia 本地预览，无 toBlob/POST，webcam 帧从未上行，视觉断在前端。提案：chat.js 增加定时 toBlob 后 POST /camera/frame（复用现有节流与开关）。归并位置请顾问裁定（建议并入 T1 网页改造，或作为 T4 前置）。
- M-7 当前状态：顾问终审已放行（批复要点见 §N），附条件已并入本文与执行清单；按 §G 开工 T1，全程不再询问用户（用户已明示授权）。

## §N 顾问终审批复（2026-12-05 送达，放行附条件；要点照录）

- N-1 落库核验（顾问独立复核）：canonical plan.md 39,680B、SHA-256 84F0A575…一致；a9550a4 的 git 对象为 LF 归一化（core.autocrlf=true），还原 CRLF 后与 canonical 逐字节相同，A1 闭环。§M 追加 = 1 file +10 行，正文未动。哈希三值勿混用：canonical 与 a9550a4 还原 CRLF 后 = 84F0A575…（39,680B）；含 §M 工作区 = AC307F5F…（42,266B）；git 对象（LF）= 0FFBB9A0…。此后引用须标注是否含 §M/§N。
- N-2 行号勘误：add() 定义在 app.py:203（M-5 引 :205 为调用处，无碍）；E_BUSY/frame 门/controller_takeover 行号抽查全部命中。
- N-3 Q1 cam_hal 三条硬约束：并入 M-3 与 T1 固件任务（第一步对号 != 两侧；坐实判据 ≥10min；T4 标定禁写死 240）。
- N-4 Q2 依赖两点：T4 开工前须先跑一次真实推理（一帧→一个检测结果）再宣布环境就绪；edge_tts 为云服务，降级分支须覆盖请求失败/超时，不只未安装。
- N-5 Q3 网络三处（否则 T1 验收误判）：①发现必须做协议身份校验——TCP 连通后读一帧 hello 核对 fw/caps（或 ping/pong）才认候选，mDNS 结果同样校验，防止把校园网主机当机身；②192.168.4.1 兜底已证伪，P-5 兜底改为手动地址输入（复用 wsInput）+ 缓存上次成功地址（§F P-5 行已改）；③校园网客户端隔离：PC↔设备 TCP 不通时，设备没连上与网络隔离分开记录，不得把网络问题记成固件 bug。
- N-6 Q4 归并裁定：T14 断开自动释放并入 T1（auto 切换本质即断链+重连，切换瞬间不释放会把控制权锁死在已断客户端，与切换窗口内不中断的验收自相矛盾）；显式接管/释放/占用提示 UI 排在 T1 网页改造之后。T15 作 T4 前置（不并入 T1）：设备掉线/舵机挂起时 webcam 帧是唯一能验检测与网页叠加的通路；§F overclaim 行已改为后端就绪 + 设备路实测；网页路上行缺失（T15）。
- N-7 T15 实现约束：source=webcam 必填（后端双槽分流）；默认关 + 用户显式授权摄像头；节流 ≤5fps；页面不可见时停发；失败静默重试不刷 console。
- N-8 工作区警示：M web/screen.html 为设备屏 UI 会话文件，本会话任何提交不得顺手带入。

## §O 执行对账、增补需求与迁移交接（2026-12-05 下午追加；正文 §A–§L 与 §M/§N 冻结未动）

### O.1 已落库（feat/p4-devtools；提交前回归 274 passed / 2 skipped）
- T1 契约 e5eacab：wifi_cfg / wifi_cfg_ack / wifi 事件 / E_BUSY / Wi-Fi 引导行为。
- T1 后端 9c0c3f0 + c1948a2：device_discovery（hello 身份校验）+ AutoLink 状态机 + /device/* REST + 顾问复审修订（TCP 探测收敛、断开自动释放）。
- T1 固件 acf98e1：NVS 凭据优先（NVS>CONFIG>AP）、STA/AP 双模 mDNS 一次性发布、AP 10min 空闲回退、wifi_recfg_worker（500ms 宽限+300ms drain）、wifi_cfg 处理与 E_BUSY。编译一次通过（bin 0x102720B、分区余量 75%）；未烧录。
- T1 网页 7bad1df：连接弹窗（链路状态条/自动搜寻开关/设备列表/Wi-Fi 配网面板，字节级校验、密码成功后清空、不落日志）。ESM 语法过；浏览器冒烟未做。
- 表情链路修复 0ff13e1：cmd 帧只携 yaw/pitch（后端 validate_cmd 与固件 validate_value 双端强制），表情芯片与动作预设改发 {type:"emotion",name}；修复前设备侧回 E_INVALID_TYPE，表情芯片对设备完全无效。
- 提交卫生：工作区存在并发会话未提交改动，上述三笔提交均按 hunk 级挑选（git apply --cached）并扫描确认零并发会话内容（fw-vision/avatar/TTS 等）。

### O.2 进行中 / 未完成（迁移后续做）
- T1 固件验收（todo #6 不关闭）：烧录 COM3 + 七步串口验收（启动日志/wifi_cfg 三帧有序/E_BUSY/字节校验错误/NVS 优先复位/凭据复原/FB-SIZE 原样行对号）+ OOM ≥10min 浸泡 + 3D 同步断档检查。子代理 A brief 已备（禁改码、机械烧录取证），effort 档位问券未答、派发挂起。
- T1 网页浏览器冒烟（弹窗渲染 + GET 通路；并入 N2 一并验）。
- N2 遥控端到端验收（见 O.4-N2）。
- T14 接管/释放 UI、T3 volume 帧+face_target 契约、T6（并入 N3）、T7（chat_service.py 已被并发会话改动，开工前必须重读）、T4（方向变更见 O.4-N1）、T2（挂起等 P-1 物理修复）、T0、T10。
- T15 作废（见 O.4-N1）。

### O.3 日常要求增补（§B 之外、本会话新增约定，迁移后继续有效）
- 全程不问用户；顾问会话 mvs_000da0ee2ec445df8ae685c403d7d06c 审核替代用户审核。
- 子代理规则：模型 custom_provider:8888ok/deepseek-v4.1-flash，禁用 kimi、不占 kimi 并发，思考程度最高（effort 受工具限制时问用户、不猜档重试）；重要/高难度/高 token 活归主会话；子代理产出先主会话评审、再顾问审核。
- 并发会话文件纪律：本工作区有另一会话实时改动（backend/app.py、ai_brain.py、chat_service.py、device_link.py、firmware/main/camera_link.cpp、vision_pid.*、tests/PROTOCOL.md、tests/test_chat_service.py、test_p2_sim.py、tests/p1/*、web/* 残余、yinpin/*.mp3 等）；编辑前必重读；提交只挑自己 hunk；web/screen.html 与 web/js/quotes.js 绝不提交/回滚。
- 回归基线 274 passed / 2 skipped 只增不减，提交前必跑：py -3.12 -m pytest tests/ -q --ignore=tests/p1 -p no:cacheprovider。
- 汇报：中文、结论先行、区分已验证/未验证/被阻塞。

### O.4 增补需求（2026-12-05 下午用户提出，迁移后按此执行）
- N1 跟踪在固件（方向裁决，最高优先）：手部/人脸跟踪跑在固件 + CoreS3 摄像头，不做 webcam 上行——T15 作废；T4 由「后端 MediaPipe + 网页叠加」改为「固件视觉跟踪（face_target 直出）」，网页仅作状态展示。注意：并发会话已在 firmware/main/vision_pid.cpp、camera_link.cpp、tests/p1/face_gaze_audit.js 动工（未提交），落地前先归并去重、禁双份实现。P-1 舵机修复前只能做检测、不能出动作。
- N2 遥控正确动作：?view=control 的摇杆/表情芯片/动作预设/LED 全部真实驱动固件。表情链路已修（0ff13e1）；摇杆 cmd 链路代码完整（joystick→cmd→validate_cmd→queue_cmd→固件 pend→motion）。待做：浏览器端到端验收（摇杆拖动→GET /state 位姿变化；舵机总线死亡期间以 state 回读为准）。
- N3 脑子+音频串联：AI 回复 → 晓晓 TTS + 表情 + 动作一体。已实测：后端 GET /voice/tts → 200 audio/mpeg（7200B，缓存 yinpin/）；网页 playReplyTts 在册（voiceVolume 默认 0.8，localStorage stackchan-voice-vol 可调）。待做（即 T6 范畴）：voice_pipeline 真实引擎替换 mock、音量对话调节（T3 volume 帧）、唱歌协议层、edge_tts 失败/超时降级分支。
- 已撤回：网页视觉面板删除与对话区恢复（用户原话「算了 ui 你不要管了」）。「视觉支持发消息」「对话区变化」均为并发会话未提交改动（fw-vision-panel/avatar/TTS hunk），非本会话提交。

### O.5 交接时环境状态（2026-12-05 下午实测）
- 8765 后端进程已退出（连接拒绝）；本会话此前手动 POST /device/connect serial:COM3 曾 connected:true（auto 随之关闭；进程消亡后该状态消失，新后端按默认 auto=true 启动）。
- COM3 设备在插（VID 0x303A），运行旧固件；T1 固件 acf98e1 编译产物在 firmware/build/，未烧录。
- 8094 为并发会话 web 静态服务；本会话 8080 已停。
- 子代理派发挂起：effort 问券 ask_900c305076236b594bd7ec7a 未答（工具拒绝 effort=high @ deepseek-v4.1-flash，规则禁止猜档重试；迁移会话可直接裁定档位后按 brief 派发）。
- 顾问会话 mvs_000da0ee2ec445df8ae685c403d7d06c 继续有效。


## §P 执行对账续篇（2026-12-05 晚，总监接管会话追加；正文 §A–§O 冻结未动）

> 来源：迁移交接会话的收口汇报（原样核实）+ 总监接管会话实测。老板 2026-12-05 拍板：推送 feat/p4-devtools（已执行，17 commit 上远端）；本轮全派 W0–W4，顾问汇总评审替代用户审核继续有效。

### P.1 T1 收口结果（迁移会话，已验证）
- bin 污染判定成立 → 从已提交树在 `firmware/build-t1/` 隔离重编（0x1028a0 = 1,058,976 B，SHA256 A56A2608…6876）→ 烧 COM3，Hash verified ×3。
- 七步串口验收：①通过（esptool 复位，"USB serial channel up" 恰好 1 次、0 崩溃）、②通过（wifi_cfg saved）、③通过（E_BUSY）、④通过（错误帧字节校验；字段名是 `code` 不是 `error`）、⑤**失败→定性固件缺陷**（见 P.3）、⑥凭据取证已做（NVS 只读 dump；键在位，存着假凭据 T1ACC_NOSUCH，禁止再写假凭据）、2b reconfig worker failed_ap=FAIL（因⑤）。日志 `firmware/build-t1/accept_t1_log3.txt`。
- 10min OOM 浸泡**通过**：600s / 10698 帧 state / 0 重启 0 崩溃 / max_gap=0（`soak_t1_log.txt`）。
- FB-SIZE 对号已定位：`managed_components/espressif__esp32-camera/driver/cam_hal.c:425-428` 非 JPEG 分支 len(138240) != fb_size(153600) → **短帧丢弃，不是越界写**。后果：固件摄像头全帧丢弃、每帧 ETS 告警 → 归 N1/并发域，迁移会话未动。
- 1.4 TCP 切换 + 3D 断档：**被阻塞未完成**（双因：P.3 固件缺陷 + 热点不可用）。

### P.2 N2 遥控端到端（已提交 0031f1b）
- `web/js/chat.js` 表情芯片与动作预设改发 `{type:'emotion',name}`（原发 cmd 被固件拒收），仅 2 行。
- 协议级 e2e 5/5 通过（接管→cmd ack→target_yaw=20→emotion=surprised+rgb→rgb_preset=3→断开自动释放）；脚本/日志 `firmware/build-t1/n2_e2e.py`、`n2_e2e_log.txt`、`smoke_ws_log.txt`。
- 未验证：浏览器窗内摇杆 UI 拖动（协议层已覆盖同链路）→ 派前端 W4。

### P.3 硬阻塞登记（必须先解）
- **B-1 固件 Wi-Fi 缺陷（新登记，优先级最高）**：boot 日志 `esp_wifi_init failed: ESP_ERR_NO_MEM (int_free=39279, spiram_free=7775976)` → wifi_common_init 早退 → recfg worker 未创建 → E_BUSY 粘滞 + 无 AP + 无 wifi 事件（即 P.1 ⑤ 的根因）。根因方向：`firmware/main/main.cpp:136` 的 camera_link_init 早于 :147-148 的 transport 启动，抢走内部 RAM。这是**固件缺陷，不是环境问题**，两条分开记录。→ 总监亲自修（W1）。
- **B-2 Hosted network: No**：本机热点不可用 → 真连网验收无法做；与 B-1 叠加导致 1.4 挂起。现场开热点或改现网由执行方处置（§B-1）。
- **B-3 P-1 舵机总线**：仍阻塞 T2/T4 实机。注意本次 state 读到 pitch=44.6875，与「曾焊死 58.4°」待对账（老板物理处理时一并复核）。

### P.4 SDD 勘误
- §O 引用的表情修复提交 `0ff15e1`/`0ff13e1` **在仓库中不存在**；真实修复是 `0031f1b`（fix(web): send emotion frames for emotion chips/presets）。§O 相关两行就此作废，以本条为准。

### P.5 回归基线上调
- 现基线 **280 passed / 2 skipped**（起点 274；并发会话 +6；总监接管会话 2026-12-05 18:53 复跑 30.29s 确认）。规则不变：只增不减，提交前必跑 `py -3.12 -m pytest tests/ -q --ignore=tests/p1 -p no:cacheprovider`。

### P.6 并发写者坐实（AntiGravity 侧）
- 经 AntiGravity 会话记录核实：`D:\jss18\AI\StackChan-OS` 工作区脏文件（backend/app.py controller/observers 段、web/screen.html、web/js/chat.js、firmware camera_link/vision_pid 等）来自 UI Redesign 会话（bedcbbdd / 2f1e221c），其最近在跑 joystick.test.mjs、screen_audit.js、重启 8765/8094 服务。**编辑前必重读、提交只挑自己 hunk 的纪律继续适用**；web/screen.html、web/js/quotes.js 绝不提交/回滚。
- 当前运行态：后端 8765（serial:COM3 + MUTE_LOCK + NIGHT_DISABLE）、前端 8094 → http://127.0.0.1:8094/?view=control（服务由并发会话维护，重启前先确认）。

### P.7 本轮任务派发（老板已批准全派）
| 工单 | 内容 | 承担 | 依赖/边界 |
|---|---|---|---|
| W0 | 本 §P 落库 + 提交 push | 总监 | 本节即交付 |
| W1 | 固件 Wi-Fi ESP_ERR_NO_MEM 根因修复（P.3 B-1） | 总监 | 先诊断最小方案；不碰并发未提交逻辑；烧录仅 COM3 |
| W2 | T3 volume 帧 + face_target 契约 + 后端校验 + control.cpp 分支 | 开发工程师 | 契约先行单独提交；vision_pid.cpp 归并并发改动禁双份 |
| W3 | T7 传感器反向触发聊天（纯后端消费既有事件） | 开发工程师 | 开工前重读 chat_service.py；禁新增 event name/改固件 |
| W4 | T14 接管/释放 UI + N2 浏览器摇杆验收 | 前端工程师 | 沿用冷钛银 UI 规范；只动 index.html/chat.css/chat.js |
| W5 | N3/T6 脑音串联（真实 edge_tts + 降级 + 音量对话） | 开发工程师 | 音量部分依赖 W2，W2 落库后衔接 |
- 单口汇总：W2/W3/W4 完成后统一先交 `bot:顾问` 汇总评审，顾问打包**一条**结论发回总监；总监合并、跑全量回归、终审后交付老板。
- 挂起不变：T2/T4 实机等 P-1；T1 的 1.4 等 W1+热点；T5/T8/T9/T11/T12/T13 等老板裁决。

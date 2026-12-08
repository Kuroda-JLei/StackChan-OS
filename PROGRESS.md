# PROGRESS — StackChan-OS（总监维护，全员对齐）

更新：2026-12-08 · 分支 feat/p4-devtools · HEAD **4f4dec9** · 本地领先远端 101 个提交（不 push，等老板明示）

## 当前目标
按 SDD（docs/sdd/2026-12-06-experience-overhaul.md + docs/superpowers/specs/2026-12-06-sdd-0*.md）逐节点推进 V0→V7：收口提交→基线→3D 一致→运动质感→说话控全身+UI 减法→视觉→人格→音频→总验收。效率优先、功能为先；每节点本地 hunk 级提交。

## 已落（2026-12-08 台账整改四批）

按 `docs/superpowers/specs/2026-12-08-sdd-issue-register.md` 台账分四批整改，每批自带门禁证据、可单独回滚。

- **Batch A 后端（f75cadd）**：`BE-1` 串口写异常翻译成 `ConnectionError` 且 `pump_commands` 兜底不退出；`BE-2` `zero_cal`/`config`/`wifi_cfg` 三类特权帧加控制权门禁（不做下行白名单）；`BE-3` `Hub.claim` 拒 observer；`BE-4` 初始 ping 走 `_send_lock`；`BE-5` 伴随动作任务托管 + `cmd` 回退早停；`BE-6` 语音侧局部 `turn_id`、补人格参数与 `hold_ms`；`BE-7` `/state` 无 hub 回 503。新增 `tests/test_batch_a_backend.py`，`tests/test_ws_ping.py` 一并入库，`tests/PROTOCOL.md` 补特权帧门禁与 `controller` 同名不同义说明。
- **Batch B 前端与协议（476c85b）**：`FE-1` 固件状态同步不再刷新 `lastActiveAt`，仅在设备情绪真变化时才覆盖本地 sticky；`FE-2` `#newChat` 先停旧 TTS 并加代次校验；`FE-3` 方向校验改读动作自身 `params.direction`；`FE-4` 内联模块纳入 `node --check` 门禁。新增 `tests/p1/fe_regression.mjs`（隔离端口 E2E 10/10）。反向验证：把两处修复还原后脚本立刻变红。
- **Batch C 固件（dc8aab4，只到编译门禁，未烧录）**：`FW-1` 夜间与电池事件移出引擎锁；`FW-2` motion/vision 显式定速度档；`FW-3` 摸头不锁死瞬时表情、夜间灯效不被顶；`FW-4` USB NCM 改监听 `IP_EVENT_ETH_GOT_IP`；`FW-5` 日志桥补换行并与 JSON 帧互斥、抢不到锁就丢行；`FW-6` 客户端时间戳原子化；`FW-7` `AudioRing` 原子化、`reset()` 改异步清空请求、丢帧统计不再清零；`FW-8` 俯仰零偏基准同源、AXP2101 探测失败释放句柄、错误帧与两个 ack 回带请求 id。编译走 ESP-IDF v5.4.1 + 独立构建目录，0 error。
- **Batch D 文档与脚本**：台账修订、`IMPOSSIBLE.md`/`PROGRESS.md`/`INBOX.md` 同步、`flash.ps1` 自动探测 `C:\Espressif`、`test.ps1` 透传 IDF 参数。
- **门禁**：每批收尾 `pwsh ./test.ps1 -SkipFirmware` 退出码 0。Batch C 收尾为 **596 passed / 2 skipped**、`run_p0 --ws` 10/10、`smoke_start` 3/3。
- **固件真机效果一律未验证**：`P0-1`（断电重插 + 烧录）、`P0-2`（重启 8765）、`P0-3`（串口复测总线间歇丢包）需老板物理操作，本轮不代劳。

## 已落（2026-12-08 真机手感与噪音整改）

老板当天四条真机反馈（摸头仰成直角 / 摸头会晃 / 舵机声音不舒服 / 总是晃来晃去很吵），先诊断再改：

- **诊断（只读采样 24s）**：`cmd_sent` 全程 1043（后台一帧没发），`target_yaw` 从 -68 跳到 0/45 再跳到 -70、`motion=look` 两次出现 → 噪声源是固件待机张望 IdleMotion；`pitch_hi=82`、无 `wr_*` 字段 → 设备跑的是 12-07 白天那版固件，**本轮固件改动必须物理重新烧录才生效**。
- **先让设备停下**：设备自行重启后，经 `/ws` 接管 controller 发一帧普通 `cmd {yaw:0, pitch:45}`（不带 `center`，进 W9b 手动保持态），复测 21s `target=(0,45)` 不动。触摸/摇晃/拿起或网页「回正」会解除保持态，旧固件上待机张望会重新开始。
- **俯仰上限 73°→65°（9d63997 + 4f4dec9 补漏）**：执行上限 60°，平视以上最多抬 15°；后端限位、网页协议常量、模拟器、四份契约文档与五个测试文件同步。首笔漏了四处写死 `8..68` 的地方（3D 渲染夹紧、动作注册表 `ceiling.pitch`、`VisionPid` 默认行程与中位、三份审计脚本），是补跑前端审计时 `chat_checks` 报红抓出来的，已同步到 60，3D 渲染改成从 `getSafeBounds()` 取。
- **固件四项（7d8901f）**：待机张望默认关闭（`config.idle_motion` 开关，开启后 15~30s、±8~18° 微望、25°/s）；摸头改两档小幅同向蹭手（`kSlewRubDps=30°/s`、间隔 1.5~2.5s、去掉低头反向档）；静止 400ms 后断两轴力矩、新目标当拍重新上力并先读实际位置对齐（`config.torque_relax` 开关、safe 态不卸力）；写位置按速度档传真实速度（`ServoBus::speed_from_dps`）。`state` 增 `idle_motion`/`relaxed`/`relax_cnt`。
- **门禁**：含固件编译的完整门禁退出码 0 —— `idf.py build` 0 error（`stackchan-os.bin` 0x108660 字节）、pytest 596 passed 2 skipped、`run_p0 --ws` 10/10、`smoke_start` 3/3；`gen_action_registry.py --check` OK；隔离端口六项前端审计全绿（joystick 10/10、fe_regression 10/10、screen_audit 101/101、face_gaze 37/37、chat_checks 45/45、run_p1 5/5）。
- **保持态会被触摸解除**：18:50 那帧 `cmd` 之后 `touch_cnt` 从 0 涨到 8，保持态被触摸解除，待机张望重新开始（`target_yaw` 回到 51~64）。旧固件上碰一下头或晃一下就会恢复，根治要烧录。
- **未验证**：俯仰轴断力矩后头部是否因重力下垂；SCSCL 速度寄存器的单位、以及到达时间≠0 时是否生效；保持态下的 PID 微抖是否随卸力消失。全部要上真机。

## 已落（2026-12-06）
- N00 收口：工作区 31 文件按主题入库——f1ab62e 固件 W9/渲染+契约+模拟器、1b82321 网页表情锁/摇杆/3D 生命感、0739993 后端 T7 冒泡+动作门+LRU、8509994 p1 审计 pet-v2、5f00ad6 .gitignore+烧录脚本。
- N98 死代码：删 web/js/screen_app.js（20.5KB，0 引用）与 web/css/screen.css（bb5b855）；pet_renderer.classic.js 保留（screen.html + face_gaze_audit 引用）。本轮跨文件引用审计：**web/js、web/css、backend、tools、firmware/main、protocol 共 63 个目标文件零引用数 = 0**，文件级残留已清完。
- **符号级死代码清理（6db6950）**：AST 扫描 backend/tools 顶层符号 211 个（引用范围含 tests/web/firmware/main/protocol，排除 build/managed_components 构建产物——这是前几次扫描超时的真因：firmware 目录 3872 文件 68MB）。判定口径=「自身文件内除定义外无引用 且 跨文件零引用」，15 条候选中 13 条为 FastAPI 路由端点（装饰器注册、框架调用）判定存活；真死代码仅 `canonicalize()`、`reset_cache()` 与 `_cache["mtime"]` 死键，已删（−20 行），`naming_map()` 因测试仍引用保留。全量 500 passed 无回归。
- **未使用 import 清理（cd14a67 / ab91056）**：同口径扫 backend/tools/tests 全部 .py，删除 `video_stream` 的 `math`、`voice_assistant` 的 `Optional`、`run_p0` 的 `statistics` 与 `CMD_MAX_HZ`、`test_p3_memory_store` 的 `re`、`test_p4_sim_motion` 的 `pytest`（合计 −8 行）；`device_discovery` 的 `zeroconf` 是 `# noqa: F401` 可选依赖探测（未安装静默降级），保留。`run_p0.py` 属门禁脚本自身，故该笔用完整门禁验证：EXIT=0 / ALL GREEN。
- **web/js 符号级扫描（无改动）**：同口径扫 `web/`（排除 vendor）+ `tests/p1` 的 js/mjs/html，676 个顶层符号零死代码；唯一候选 `chat_checks.mjs` 的 `dp` 是扫描器假阳性（第 168 行同一行内定义并使用，整行被当定义行排除）。**注意口径坑**：判定「自身文件内除定义外无引用」时，同一行内的定义+使用必须算引用，否则会误报。结论：`web/js` 无需清理。
- **`chat_checks` E2E 首次跑通（45/45）**：此前一直记为「缺 18865 带设备后端、环境不具备」，实为启动姿势问题——`dev_up.py --python` 要单个可执行路径（传 `py -3.12` 会被 argparse 拒收 code=2）。用 `py -3.12 -c "import sys;print(sys.executable)"` 取绝对路径后，`dev_up --sim-ws-port 18799 --sim-serial-port 18766 --backend-port 18865 --web-port 18123 --duration 420` 起全隔离实例（不碰 8765/8094），`node tests/p1/chat_checks.mjs http://127.0.0.1:18123 http://127.0.0.1:18865` → **45 passed / 0 failed**，含「Natural-language turn reaches backend and device telemetry」「Action completion is confirmed by telemetry and labelled as simulated」「No uncaught browser exceptions (0)」；截图落 `artifacts/shots/`。顺带实证 N55 充电态：`GET /state` 真实链路回 `"charging": false`。跑完已停实例，18123/18865/18799/18766 四端口确认释放。
- **v1.0 切线四能力端到端证据（按 AGENTS.md 新增「v1.0 可独立封版切线」规则核对）**：①**网页 3D**——chat_checks 45/45 含「Official model uses its complete head assembly, not detached mesh fragments」「All 60 mechanical-limit and camera-orbit combinations stay inside frame」；②**对话大脑**——chat_checks「Natural-language turn reaches backend and device telemetry」+ 全量 pytest 500 passed；③**纯表情屏**——face_gaze 37/37、screen_audit 59/59；④**语音播报（此前只有单测、无端到端证据）**——隔离 dev_up（18865/18123）实测 `GET /voice/tts?text=你好，我是 StackChan&emotion=happy` → **HTTP 200 / `audio/mpeg` / 12960 B**，音频缓存落 `yinpin/xiaoxiao_happy_59050b768b4d.mp3`（gitignored，不入库）；`GET /voice/status` 回 `{"enabled":true,"speaking":false,"asr_ready":false,"feed_errors":0,"frames_in":0}`——`asr_ready:false` 属机载麦（P7 硬件），不在 v1.0 切线内。已知覆盖缺口：`chat_checks.mjs` 不含任何 voice/TTS 断言（测试覆盖问题，非功能缺陷）。
- N02 基线全绿（eec14a8）：screen_audit 59/59、face_gaze 37/37、chat_checks 45/45、joystick 8/8。
- N94 3D 屏幕脸（d8a22c9）：strokeScale×1.7 + mipmap；8 表情降采样指纹、凑近腮红/爱心/后仰、拉远、横拖跟随全部数值验收。
- N07 弹簧内核（3a79158）：firmware/main/spring.h 半隐式欧拉临界阻尼 + vmax 契约；control/motion 接线。
- N07 DoD + N08（d6f4cf4）：ω_max=240°/s、α_max=4000°/s²；蔫态对齐 SDD-01 §M2（速度×0.5、幅度×0.6）；夜间禁快档。
- N65–N67（723a60b）：protocol/actions.v1.json 单一真源 + tools/gen_action_registry.py 构建期生成 firmware/main/action_registry.h + --check stale 门禁；motion.cpp 手写关键帧表全删。
- N68/N72–N75（a990bbd）：backend/action_registry.py 统一解析器；文本/语音/AI prompt/网页四通路同源；backend/intent_scheduler.py（20 例）。
- **P0 修复批次（a0870a0）**：`chat.js` 的 `await` 落在非 async click 回调里 → 整个 ES 模块解析失败、index.html 唯一入口脚本不执行（**整页白屏**），而 451 项全绿掩盖了它。根因之一是 `.js` 后缀会被按 CommonJS 解析（合法 ESM 与坏文件**同样**报错，无法区分好坏），只有复制成 `.mjs` 才能得到可信判定。已修并补 `tests/test_web_module_syntax.py`（复制成 .mjs 强制 ES 模块解析 + 入口存在性 + 相对 import 可解析）；`presetCommand` 的 `ws://` 直接 fetch 改按 ttsUrl 同法换算 http(s)；chat_service 落实 N71（单步窗口 max(2×duration,2000)、连续 2 步失败中止回 neutral、offline/observer 立即停不计失败）；PRESETS 去掉第二份逐帧位姿表；ACTION_INTENT 改由注册表派生（补 歪头/伸懒腰/巡视/打个招呼/抬抬头/低低头）；is_action 只让 look/nudge 带参数；语音白名单收敛为 gesture+look:<dir>，空帧不外报好感。

- **P1 修复批次（14ef8f8）**：verifier 复验 FAIL 后的 6 项全修。①**P1-1 谎报到位**——固件 `state_task` 每 50ms 推 `push_states()`，`last_state_at` 恒新，理想中的「新鲜度校验」根本挡不住；真正的信号是 `kBadState` 时回的 `error` 帧（`E_BAD_STATE`，`control.cpp:722`），故 Hub 增记 `last_error/last_error_at`，`_move` 认显式拒收即判失败（回归测试 <0.5s 返回、不报 confirmed）。②**D3 残留**——单帧 cmd（look/nudge）改用契约窗口 `max(2×duration,2000)`，实测 4.03s→2.02s；多帧手势回退仍用 `CMD_FRAME_TIMEOUT_S`。③**D-1**——`_recover_neutral` 补 `center:true`，否则被当手动定位置 `manual_hold_`，回正反把机器人锁死。④**D-2**——失败话术按 `status` 归因，在线未确认不再说成「没连上」。⑤**P1-2**——`index.html` 缓存串 bump 到 `20261206a`。⑥**D-3/D-4**——JS 门禁无 node 时 `fail` 不再 `skip`；docstring 去掉有争议的「`.js` 返回 0」论断。
- **P5 视觉链路补全（0b2e926）**：①**帧门控看「送达链路」而非主链路类型**——串口主控 + Wi-Fi 旁观链并存时帧从 tcp 到达却被 `link.current["kind"]=="serial"` 丢弃；改为 `_SerialClient/_TcpClient` 自报 `kind` → `_dispatch(raw, on_msg, kind)` → `app._device_callback(msg, link_kind)` → `Hub.on_device_msg(msg, link_kind)`，仅 serial 送达才丢（保留 `or link.current["kind"]` 兜底，老单参调用语义不变）。②**前端 state 预查防刷屏**——旧 `setInterval(pollDeviceFrame,600)` 每 600ms 直取 `/camera/frame`，404 刷屏；改为先 `fetch(/camera/state)`，`sources.device.fresh!==true` 时只退避不建 `Image()`，退避阶梯 600/1200/2400/5000ms，`/camera/state` 增 `link.kind` 让前端分辨「等首帧」与「串口不推流」。③**跟踪徽标 + 配网引导**——`#fwTrackBadge`（冷蓝点毛玻璃，不占 --accent）、串口链路时露 `#fwWifiHint` 复用既有 `details#wifiPanel`，不新造配网流程。顺带清掉本轮变死的 `deviceFrameHalted`（退避化后只写 false、永不为 true）。
- **P6 人格接线（9909c99）**：①**纠正我自己埋的契约冲突**——地基把好感阶段写成 `<10/<50/≥50`，而 SDD-04 §1（N52，一级必审「顾问裁决数值不动」）是 **陌生 0–29 / 熟悉 30–69 / 亲密 70+**，默认初值 20.0 必须落「陌生」；已改 `affinity_stage()` 并补 N52 迟滞 `resolve_stage()`（升级即时、降级需连续 3 轮且低于阈 5 分、一轮最多降一级）。②**身体快照按 N55 三档衰减**（≤30s 刚刚 / 30–300s 刚才 / >300s 不提），补充电与摇晃；缺项不编造。③**接线**：`app.py` 侧 `_body_snapshot(hub)` 从既有 `state`/`event` 帧与 `night_now()` 组装（不让 chat_service 反向 import 后端主模块），`ChatSession` 增 `body` provider 与跨轮 `stage/stage_streak`，`ai_brain.reply` 增 `stage` 参数；读好感或快照失败只降级、不拦回合。④**补测试**：`tests/test_p6_persona.py` 19 例（边界六点 29.9/30/69.9/70/0/100、迟滞三轮、衰减窗口、prompt 逐字节等价），`test_chat_service.py` 增 4 例护栏（生产默认 `settle_timeout=None` 单帧 2.0s、neutral 帧 `center:true`、阶段注入与迟滞、好感读取抛错不阻断）。⑤**N55 充电态链路补齐（d1176e3）**——verifier 复验指出「宣称已补充电、实际固件 state_json 不输出 charging、后端永拿不到」；已把 `charging_`（`control.h:111`/`control.cpp:816` 由 AXP2101 读入）接进 `state_json()`，模拟器 `DeviceState.charging`+snapshot、`tests/PROTOCOL.md` state 字段表、`_body_snapshot()` 读 `state.charging` 同步打通，并补 `test_body_snapshot_reads_charging_from_state`（真读 device state，非测试直插 body）。⑥**N52 升级同样一轮最多一级（916879a）**——原只给降级做了滞后，升级仍可一轮跨两级（`resolve_stage("陌生",75)`→直接「亲密」），与 N52「禁止同一轮内风格突变」不符；已改并补 `test_upgrade_only_one_stage_per_turn`。**2026-12-07 老板裁决「不扣分」→ 降级分支已删**：`STAGE_DEMOTE_MARGIN`/`STAGE_DEMOTE_TURNS` 常量、`ChatSession.stage_streak` 状态与 3 条降级用例全部移除，`resolve_stage(prev, affinity) -> str` 改为只升不降（升级即时、一轮最多一级），新增 `test_never_demotes`；SDD-04 N52 契约「迟滞防 flap」条款同步改写为「只升不降，扣分机制须另立节点」。⑦**N56 视觉回合聚合人格块（e42b384）**——`chat_service` 视觉分支原先不经 `_persona()`；同时发现 `vision_reply` 的 `if gen is llm_generate` 在 monkeypatch 后恒为真（两边同一对象），else 分支永不可达＝死代码且 `llm_generate` 注入点在视觉路径失效；改用模块常量 `_DEFAULT_LLM_GENERATE` 作默认身份锚，人格块与身体快照按与 `reply` 同一规则前置、缺参时提示词逐字节不变；补 `test_vision_reply_injects_persona_and_keeps_default_body`。⑧**N55 时段四档落地（ed62f28）**——新增 `app.period_now()` 返回 清晨/白天/傍晚/深夜，**深夜直接沿用 `night_now()`**（保持单一来源，不与固件夜间配置分歧），其余三段按本地时钟客观划分（边界 5/8/17/21，不涉 N52 数值裁决）；`_body_snapshot()` 带 `period`，`_body_line()` 对清晨/傍晚/深夜上句、白天不主动噪点，且仍兼容只给 `night` 布尔的旧调用；补时段四档 + 白天不噪点两例。

- **SDD 审计文档处置（8d9e9a6）**：按「真 bug / SDD 写错或已过时 / 需裁决或需真机」三类分流，**不照单全收**。①**已修 5 处真 bug**——3D 歪头轴向（`pitchAxis` 下插无旋转 `rollAxis`；修前 roll 轴=世界竖直轴、左右灯条 dy=0 纯扭头，修后 dyL=-0.082/dyR=+0.072）、摇杆松手回弹（保留 1500ms hold，cancel/失焦/锁定仍立即交回，单测 10/10）、3D 动作演绎（删手写正弦 `playPreset` 与死代码 `nudgePose`，改 `playSteps` 回放 `protocol/actions.v1.json`；relative 步直接叠加不经弹簧——修前点头只到 41.4…47.2、修后 32.7…49.4=基准 −9°/+7°；只在 `action_status=offline` 时本地回放，避免与 20Hz state 流叠加翻倍）、口型时长与情绪底色（语音关闭按 5 字/秒估 1.8–4.5s；TTS 末句补发回复情绪帧）、thinking 思考点与右眉粘连（装饰层只半幅跟随 strokeScale 并夹紧 320 画布；修前 30×24 连通块 → 修后 7 个独立块）。②**顺带修**——无 id 的 `E_NOT_READY` 回执在设备未连时不再显示成校准文案盖掉真实提示；面板动作按钮在 observer/回复中只提示不下发。③**与护栏冲突或需真机，未实施**——删「舵机校准/动作与表情」抽屉（与已锁定 Web UI 规范冲突且属删除操作）、解除 AI 自主动作门禁与动作词模板回复（与防幻觉门冲突）、扩 14 表情（破 `face_pose` 协议，配套 face-emotion-plan 明确需老板拍板）、流式 LLM+TTS、回复被舵机步进阻塞（需新增协议帧+真机），全部列给老板裁决。④**验证**：pytest 498 passed/2 skipped、`test.ps1 -SkipFirmware` EXIT=0、face_gaze 37/37、screen_audit 59/59、chat_checks 45/45、joystick 10/10。
- **固件屏幕背光提亮（dfbbeb1，编译通过 / 未烧录未真机验证）**：AXP2101 DLDO1 电压档——常态 60→100（reg 28=3.3V，M5GFX/CoreS3 官方上限）、空闲 60s 降档 12→60（原常态 2.9V，仍可读）、夜间 15% 不变，三档收成 `kBacklightNormal/Dim/Night` 常量，上电即满亮。**编译已验证**：本机 v5.5.4 工具链已不在（`flash.ps1` 指向的 `D:\jss18\AI\StackChan\.esp\esp-idf-v5.5.4` 与 EIM 记录的 `D:\esp-idf\v5.4.1` 都不存在），改用 `C:\esp-idf`（v5.4，`IDF_TOOLS_PATH=C:\Espressif`）在独立目录 `.tmp/fw-build-v54` + `.tmp/sdkconfig.v54` 构建 → **BUILD_EXIT=0**，`stackchan-os.bin` 0x1076e0 B（app 分区余 74%）；现有 `firmware/build/` 与 `firmware/sdkconfig`（v5.5.4）未动。仍**未烧录、未在真机看观感**。

## 测试现状（本会话实测）
- `pwsh ./test.ps1 -SkipFirmware` → EXIT=0 / ALL GREEN（2026-12-08 Batch C 收尾实测：**596 passed, 2 skipped**、`run_p0 --ws` 10/10、`smoke_start` 3/3；`.tmp/last_verify_pass.json` 为其产物）。
- JS 门禁：`node --check` 对 `.mjs` 复制体 → **exit 0**（P5 改动后复验）。
- `py -3.12 tools/gen_action_registry.py --check` → **OK**。
- `GET /actions` 实测返回 4 条 frontend_presets 映射 + 12 个动作名。
- 独立 verifier（8888ok/deepseek-v4.1-flash）复验 a0870a0：**FAIL**（7 PASS / 2 PARTIAL + 1 个 P1 + 5 个 D 级），已全部修于 14ef8f8，二次复验进行中。
- `look:left` 单步窗口实测 **2.02s**（修前 4.03s）；忙拒收回归测试实测 <0.5s 返回。
- 新增回归：`test_busy_device_rejection_is_never_reported_as_confirmed`、`test_accepted_motion_is_confirmed_via_motion_channel`。

## 卡点 / 未验证
- B-3 舵机总线死活未定案（**探针已做、定因硬件层**：全波特率无应答/fb_fail 100%/扫描 ID1-16 无回应/电源轨重上无效，见 SDD §13 P1；按 AGENTS「v1.0 可独立封版切线」不阻塞桌面发版）；B-4 相机 FB-SIZE 138240≠153600 丢帧；B-1 Wi-Fi NO_MEM。**真机项一律标「未验证（B-x）」，禁写通过。**
- 本机无 C++ 主机编译器：固件靠 `idf.py build`（ESP-IDF v5.4.1 + `C:\Espressif`，独立 `-B` 目录）+ Python 仿真验证，没有主机侧固件单测。
- `tests/p1` 浏览器 E2E 已改走全隔离端口（`dev_up.py` 起 18799/18766/18865/18123，CDP 用 9430/9431/9333/19432），不碰 8765/8094。2026-12-08 实测 `screen_audit` 101/101、`face_gaze_audit` 37/37、`chat_checks` 45/45、`joystick` 10/10、`run_p1` 5/5、`fe_regression` 10/10，控制台 0 报错。
- **N52 降级已裁决（2026-12-07）**：老板定「不扣分」——`add_affinity` 全仓仅 +0.5 正增量、无负向触发，故降级分支按裁决删除（不留只有单测能走到的死代码）；日后若引入扣分机制须另立节点重新评审。
- **N55 时段四档已落（ed62f28）**：`period_now()` 清晨/白天/傍晚/深夜，深夜沿用 `night_now()` 单源；边界取 5/8/17/21 常规值，如需按老板作息改只调这三段边界，不动夜间窗口。
- **N55 夜间双源**：`_body_snapshot` 用后端 `night_now()` 而非设备 `state.night`；当前后端每帧把 night 推给固件（`app.py:178`），二者同源一致，但断连/未推送窗口存在理论分歧，暂不阻塞。

- **屏幕背光改动只到编译（dfbbeb1）**：v5.4 独立目录编译通过，但**未烧录、未真机验证观感**。`flash.ps1` 的 IDF 路径本轮已修（自动探测 `C:\Espressif`）；现有 `firmware/build/` 仍是 v5.5 Python 环境配置，换 v5.4 需 `fullclean` 或另用 `-B` 绝对路径目录——未擅自清构建目录。
- **screen_audit「自然眨眼/眼神微动」两点采样偶发假红**：只取窗口首尾两帧签名，撞同一相位即判静止——同一份代码实测 neutral 帧差 144（FAIL）与 3036（PASS）；12s 连续采样证明眨眼正常（4 次眨眼、112 个采样中 90 个偏离中位数）。未改审计脚本，已存建议卡。

## 待办
1. 已回收 verifier 结论并修完 P1-1/P1-2/D-1…D-4 + D3 残留（14ef8f8）；待二次复验签收。
2. **N96 操控页减法需老板裁决**：删 index.html:61-64 的动作卡片会与已锁定的 Web UI 规范（「动作与表情 drawer」是规范内容）冲突，未擅自删。
3. V4/P5 视觉链路已落（0b2e926）、V5/P6 人格接线已落（9909c99）+ 充电态链路补齐（d1176e3）；浏览器实测、真机双通道、真机人格试听均未验证；V7 收尾总验收进行中。
4. 夜间护机分级卸力、倾听微动作、机载音频（audio_link.cpp 空骨架）、实体屏极简 UI、3D 专注/好奇联动、P8 收尾（error 帧不广播、SDD §13 回写）。
5. SDD 审计 C 类待老板裁决：删「舵机校准」等抽屉 / 解除 AI 自主动作门禁与动作词模板回复 / 扩 14 表情（破 face_pose 协议）/ 流式 LLM+TTS / 回复不被舵机步进阻塞（需新协议帧+真机）。
6. 屏幕背光：工具链已恢复、编译已过，待烧 COM3 验证；夜间 15% 是否也提亮待老板定。
7. `.tmp/` 探针脚本与截图（roll/face/offline/ws_trace/blink_trace/shot 等）待授权后清理。

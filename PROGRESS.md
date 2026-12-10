# PROGRESS — StackChan-OS（总监维护，全员对齐）

更新：2026-12-10 · 分支 feat/p4-devtools · HEAD **b30e032** · 本地领先远端 118 个提交（不 push，等老板明示）

## 当前目标
按第二阶段 SDD（`docs/sdd/2026-12-10-soul-body-sdd.md`）推进：动作内核（双弹簧/固定 dt 修复）→ 摸头强联动 → 肢体语言与动作-表情矩阵 → 语言情绪纵深与心事 → 摄像头主动视觉 → 相处学习/策略层 Bandit → 桌面壳/音频/电源。效率优先、功能为先；每节点本地 hunk 级提交。旧 SDD 已全部删除，本文件为唯一规划真源。

## 当前进度（2026-12-09 第三轮：SDD 全量执行 + 人格反差收尾）

状态口径：`[x]` 已落地（代码/文档 + 证据）｜`[~]` 代码已写但未编译/未烧录/未真机/未浏览器实测｜`[ ]` 未做｜`[!]` 阻塞或待老板拍板。

本轮追加的 5 条人格升级（护短吃醋、两段式 segments、5 类场景剧本、心事日记唤醒、文字呼吸感 + TTS 韵律 + 垫词）已并入任务 5，见下。

外部 AI 提的「奖励归因 + RL 轻量表 + 观察面板」已核实并落地为任务 6（含三条建议的拒绝/改写理由），见下。

### 任务 1 · 摸头强联动（M2）

- [x] T1-1 `Press/Swipe` 沿置 `pet_impulse_pending_`，删除 400ms 首动等待（`on_touch`）。
- [x] T1-2 摸头驱动绕过 `mode_safe_/manual_quiet/auto_active_`（仅让位 `motion_.teaching()`）；回位不再被 `auto_free` 饿死。
- [x] T1-3 三段曲线：首拍 +12~18°/yaw±12° → A45% 大抬 +18~25°/±12°、B30% 甩头 ±32°、C25% 连晃两拍（240ms 反向）；首拍 130°/s、后续契约 rub 110°/s。
- [x] T1-4 表情 `love` →（持续 1.5s）`shy`；Release 保留 2.5s 余韵再恢复原表情；灯效 `love=暖琥珀、shy=落日粉`。
- [x] T1-5 俯仰下限保护：目标先夹 `rt_pitch_hi_-2°`，再抬到 `rt_pitch_lo_+1°` 之上，负俯仰帧不再撞下沿。
- [~] T1-6 固件编译验证（本轮命令仍被权限拒绝，待放行后跑 `idf.py -B .tmp/fw-build-v54 build`）。
- [ ] T1-7 真机验收：首动 ≤80ms、10s ≥5 段、安全态照动、松手 2.5s 回位（需烧录）。
- [ ] T1-8 `pet_gain` 手感回退阀（0.8/1.0/1.2）——未实现。

### 任务 2 · 肢体语言 + 动作↔表情（M3）

- [x] T2-1 `AUTONOMOUS_ACTIONS` 扩到 `nod/tilt/greet/think/shake_head/curious_tilt/look:left/look:right/stretch/sing`（由注册表 `autonomous` 字段派生）。
- [x] T2-2 注册表增加 `emotion/emotion_alt/autonomous/cooldown_ms`；`curious_tilt`、`look:left/right`、`stretch`、`sing` 关键帧已入 `protocol/actions.v1.json`，`gen_action_registry.py --check` OK。
- [x] T2-3 动作节流：同动作 `cooldown_ms` 冷却、连续两轮最多一次、`auto_active_` 期间不补。
- [x] T2-4 动作→表情强制矩阵（`_companion_action` 先定动作再定表情，override 计数），`tests/test_action_emotion_matrix.py` 覆盖。
- [x] T2-5 多段 `segments`：一句 2~3 段独立 emotion/action，段间隔 ≥400ms，最多 2 个动作，`chat_service._valid_segments` 二次校验。
- [x] T2-6 网页动作 chip（点头/摇头/歪头 + 更多）+ pending/ack 失败提示，`web/js/chat.js` 已接线。
- [~] T2-7 3D 与表情屏同一事件已具备；100ms 淡入仅代码层，未做浏览器实测验收。

### 任务 3 · 语言纵深与记忆（M4）

- [x] T3-1 人格提示词：先共情 → 小性格反转 → 轻钩子；倾诉/疲惫/夸奖/被冷落/逗她/深夜六类场景发力方向已写入 `_SCENE_FEW_SHOT`。
- [x] T3-2 `SoulDiary` 结构化诊断日志（due/fire/耗时/落库/异常），失败重试 1 次并计数。
- [x] T3-3 触发补齐：满 6 轮 + 空闲 5 分钟（页面关闭前未接线，改为空闲兜底）。
- [x] T3-4 近况唤醒：最近 1~2 条心事弱注入（≤120 字），夜间降频，不编造。
- [~] T3-5 兜底防呆：`fallback_reason` 已透传前端、兜底句已按 `llm_timeout/parse_error/offline` 分类；`/healthz` 尚未暴露 `llm_ok/llm_timeout/fallback/parse_error` 计数。
- [~] T3-6 心事可见面：`GET /soul/diary?limit=5` 已有；折叠卡片与按 id 删除（C1/C3）未做。

### 任务 4 · 摄像头主动睁眼（M5）

- [~] T4-1 单帧抓拍 `{type:"camera",cmd:"snap"}`：固件 + 后端 `ensure_frame()` 已完成；**帧只走 TCP**，串口-only 按契约回 `E_NOT_READY`（串口永不承载 JPEG）。
- [x] T4-2 `need_vision:true` 两步流程：先垫话+`curious_tilt`，再抓帧 → `vision_reply`；`tests/test_vision_active.py` 7 例覆盖。
- [~] T4-3 按需抓拍已做；60s 断电与极光蓝抓拍指示灯未实现，失败回执已有（`vision_status=no_frame/failed`）。
- [!] T4-4 相机 B-4 定因（`FB-SIZE 138240≠153600` 丢帧）+ 真机 Wi-Fi 取帧验证。

### 任务 5 · 人格反差与情绪价值（第三轮追加）

- [x] T5-1 人设加入「护短 + 嘴硬心软 + 会吃醋」：被吐槽时先站他这边，被夸/摸头先嘴硬再偷偷开心，提到别人家 AI 小吃醋（`_PROMPT_HEAD`）。
- [x] T5-2 一句话两段式 `segments`：每段独立 emotion + action（angry+shake_head → shy+curious_tilt），`_parse_segments` 解析、`_valid_segments` 校验、网页逐段播放。
- [x] T5-3 五类高频场景剧本：累了/心情差、冷落很久、分享开心事、逗她、深夜 23:30 后轻柔关切（`_SCENE_FEW_SHOT`）。
- [x] T5-4 心事日记自动异步反思：满 6 轮或空闲 5 分钟后台写 `soul_diary`，最近 2 条弱注入唤醒（“对了，你之前说的那个事…”）。
- [~] T5-5 文字呼吸感（唔…/哎呀/喂——、长短句错落）+ TTS 情绪韵律（shy/sad −10%、happy/angry +8%）+ `<200ms` 垫词 `/voice/filler` 已接线；浏览器垫词与真机试听未测。

### 任务 6 · 相处学习（奖励归因 + 观察面板，第三轮追加）

来源：外部 AI 给的三条建议（归因账本、RL 轻量表、观察面板）。**先核实再动手**，核实结论与本轮取舍写在最后。

- [x] T6-1 两张 RL 轻量表并入现有 `memory.db`（复用 WAL，不另装库）：`rl_events` 流水（情境/策略/得分/来源/明细/时间，索引 `state_key`，每 200 条裁到最近 2000）+ `rl_policy_stats` 偏好（`state_key+strategy_key` 复合主键、样本数 `n`、均值 `mean`、`locked`、`updated_at`）。老库靠 `CREATE TABLE IF NOT EXISTS` 自动补表，不迁不改旧表（`backend/memory_store.py`，常量 `RL_REWARD_MIN/MAX`、`RL_KEY_MAX_CHARS=80`、`RL_EVENT_KEEP=2000`）。
- [x] T6-2 存取层 `record_rl / rl_stats / rl_events / set_rl_locked / reset_rl_stat`：增量均值 `mean += (r-mean)/n`、奖励夹紧 [-1,1]、非法键/NaN/Inf 一律返回 `{}` 不抛；**锁死只记流水不改偏好**，清零只删偏好不动流水。
- [x] T6-3 归因窗口（`backend/reward_tracker.py`）：`begin()` 登记「她刚用的策略（情绪+动作+正常回应/主动开口）」→ 30s 内的摸头、10s 内接着聊、打断播报、关回复语音、下句吐槽自动结算成一条 `(情境, 策略, 得分)`；同一信号去重、只记最近一条未结算回合、结算幂等、挂起上限 8 条、落库失败只记日志不回灌对话。
- [x] T6-4 情境键 `make_state()`：物理上下文优先（30s 内被摸头 → `刚摸头/{场景}`），否则 `{时段}/{场景}`；6 类场景（情绪低落/被夸/挑逗/开心分享/道别/闲聊）用便宜正则切分，错了也只是样本噪声。
- [x] T6-5 三条真实信号通路接线：固件 `event:touch`（`app.py` 既有收口处）→ `on_touch`；语音打断 `POST /voice/interrupt` → `on_barge_in`；网页关回复语音/手动打断新增 `ws {type:'feedback',kind}` 埋点（`web/js/chat.js`；**WS 端点已拦下该 type，不会误转发给固件**）。
- [x] T6-6 偏好注入提示词：`ChatSession._soul_block` 末尾追加本情境的【相处手感】（≤120 字，只取 n≥2 且均分为正的策略，明写「只作参考，别机械套用」）与跨情境【相处法则】（`meta.rl_reflection`，≤110 字）。软提示且各自限长，学歪最多影响一句话，不改人格。
- [x] T6-7 后台协程 `Hub.reward_loop()`：随 lifespan 起停，每 5s 结算到期窗口、每 10 分钟刷新一次相处法则；退出前 `settle_all()` 把在挂窗口结掉。
- [x] T6-8 观察与纠偏口（`backend/soul_panel.py`，日常聊天页/桌宠页零改动）：`GET /soul/panel`（一屏 HTML，偏好榜单 + 最近 30 条流水 + 相处法则 + 计分规则说明）、`GET /soul/panel.json`、`POST /soul/panel/reset`、`POST /soul/panel/lock`。页面零 JS 依赖（原生 form），form 提交 303 回面板，JSON 请求一律回 JSON，非法入参 400。
- [x] T6-9 单测 `tests/test_reward_tracker.py` 51 例：老库补表、增量均值与夹紧、非法输入、锁死/清零、场景与情境键、五种反馈与窗口边界、去重、幂等、上限、落库异常不外泄、提示词限长、面板 API 与 `app.Hub` 摸头接线。
- [~] T6-10 面板与前端埋点**未做浏览器实测**（无本轮截图证据）；真实 LLM 对话下偏好是否被自然采用未验证；流水裁尾未做长跑验证。
- [!] T6-11 「空闲时让模型以第一人称提炼法则」改为**模板生成**（复用 `state_hint()`）：零 LLM 成本、可单测、不污染 `soul_diary`；若要真 LLM 版需老板定 token 预算后再开。

- [x] T6-12 聊天/语音回合的归因接线：`ChatSession` 每轮 `_learn_reply` 登记策略（垫话不记分、视觉第二段单独记一条），`Hub` 构造后挂 `chat.reward`；`VoiceAssistant` 开口前登记，下轮 10s 内连聊能记到上一轮。
- [x] T6-13 时段抽层 `backend/daypart.py`：`band_of/night_now/period_now` 单一实现，`app.py` 委托但显式传模块级 `NIGHT_*`，保住 `/night?hard=1` 与既有 monkeypatch 口径。
- [x] T6-14 视觉兜底回归修复：删除会吞掉 `no_frame` 的 `_vision_followup_silent`，合并为唯一 `_vision_followup`——抓不到帧也回人话并记分。

**核实后拒绝/改写的三条建议**：

- **「超 60s 未回复 = 负反馈」→ 拒绝**。沉默是默认状态（关页面、去干活、发呆都算），罚沉默会把人格训成话痨，与「少噪点」的产品方向相反。改为：窗口内无反应记**中性 0 分**（进流水可回溯，但不拖低偏好），只对明确负向动作扣分。
- **Thompson Sampling → 改为运行均值 + 样本数 + 锁死**。现阶段样本量小（几十条），采样策略反而让行为抖动、且无法解释「为什么她突然变乖」，与面板「看得懂」的目标冲突。运行均值线性可解释，锁死/清零一键可回滚。
- **「前端静音需要后端感知」→ 前提不成立**。`voiceEnabled` 原本只存前端 localStorage，后端确实看不到；真正能用的信号是**浏览器停掉回复语音**这一动作（原生中文语音不走后端 TTS）。已改为前端新增一行 `feedback` 埋点，而不是让后端去猜。
- 另：建议里「毫秒级查表」属实但没必要——偏好只在组装提示词时读一次，且 `rl_policy_stats` 行数在千级以内。

### 任务 7 · 策略层 Bandit（灵魂 RL，第四轮追加）

来源：外部建议的「Contextual Bandit + 策略记忆」。核实后**拒绝权重级 RL**（PPO/GRPO）：每天几十句与收敛所需几万～几十万条差 3–4 个数量级；微调易把语言能力训崩；本地没有排查手段。改做行为策略层 ε-greedy 老虎机——大模型只负责表达，「这轮用哪种风格 + 多大动作」由查表选。

- [x] T7-1 新建 `backend/policy_bandit.py`：6 个互斥臂（playful/soothe/brief/clingy/quiet/invite，风格与活跃度绑定），`arm:` 前缀与「情绪+动作」旧键并存不覆盖，复用 `rl_policy_stats` 不新建表。
- [x] T7-2 选臂：ε-greedy（默认 0.12），冷启动（每臂 <2 样本）均匀随机；两级回退（本情境够数只信本情境 → 跨情境同臂均值 → 均匀），避免稀疏网格变噪声；锁死的臂不参与探索。
- [x] T7-3 冷启动只记录不干预：`arm.cold` 时不注入【本轮表现】、不收放动作、不启用安静臂；等样本够了才影响表现，避免人格第一晚就抖。
- [x] T7-4 幅度收放 `adjust_action`：quiet/brief 收掉动作、small 把大动作换轻歪头、big 保留；**不凭空补动作**（无动作就安静，避免每句乱动与「动作失败」提示顶掉回复）；用户明确点动作时一律不动。
- [x] T7-5 接线：网页 `ChatSession._soul_block` 每轮选臂并注入【本轮表现】；语音 `VoiceAssistant` 同一口径；`_learn_reply` 优先用臂键记账并带 `explored`，流水 `source` 追加 `+explore`。
- [x] T7-6 面板升级：`/soul/panel` 顶部显示探索率与未结算数；流水对 `explore` 行标「新尝试」；页脚列出 6 个可选臂与冷启动规则。
- [x] T7-7 单测 `tests/test_policy_bandit.py`：臂表、键往返、冷启动、两级回退、锁死不探索、幅度过滤、不补动作；另在 reward/语音测试里钉住网页与语音的选臂接线。
- [~] T7-8 真实 LLM 下「选臂是否被自然采纳」未验证；`ProactiveChat.idle_bubble` 仍是阈值写死，**未接「主动 vs 沉默」臂**——这是当前最大缺口。
- [~] T7-9 真实后端已实测：隔离端口起 `dev_up`，`GET /soul/panel` 200 且含探索率/6 臂/「新尝试」，`/soul/panel.json` 返回 `explore_rate=0.12`、6 个臂；浏览器渲染截图未做。
- [!] T7-10 未做 Thompson Sampling（沿用任务 6 裁决：小样本下运行均值更稳、可解释、可锁死/清零）。

### 额外升级 A1–A8（动作内核）

- [~] A1 单弹簧：gesture 走 control 单层 240°/s，示教/回放仍 60°/s；负俯仰帧抬到物理下沿之上。
- [~] A2 自适应 dt：`MotionEngine::step_dt()` 用相邻 target 真实间隔，夹 5–50ms，替换固定 10ms。
- [ ] A3 注册表幅度回归：Python 单弹簧仿真断言 gesture span ≥ 关键帧 75%（未做）。
- [ ] A4 动作回执：`motion_ack{id,cmd,status,code}` + `motion_ok/motion_rej` 计数（未做，现有 error 帧只覆盖拒收）。
- [~] A5 gesture/vision/face 仲裁：代码按「示教 > 手动 cmd > gesture > 摸头 > vision > 待机」顺序短路；未做冲突注入测试。
- [ ] A6 待机俯仰真源：`kIdlePitchDeg=8` 仍不可达，未统一到实测 44.7° 口径。
- [ ] A7 行程收缩复核：未做 20 次 nod 无意外 `shrunk` 回归。
- [!] A8 俯仰标定：44° 下沿是装配固定还是 `zero_cal` 可调，需真机/机械确认。

### 额外升级 B1–B5（网页）

- [~] B1 摇杆映射：已按非对称行程（中心 44.5、上 63/下 8 按运行时限位）、指数 `|u|^0.55`、死区 0.15°、pointerdown 立即发帧；常量可切换、**待老板最终拍板**，未浏览器实测手感。
- [~] B2 聊天页动作入口（点头/摇头/歪头 3 chip + 更多）已写，未浏览器实测。
- [~] B3 pending/ack 即时反馈（2.5s 超时标红、error 帧回填失败）已写，未浏览器实测。
- [~] B4 一行设备状态条（连接/安全/收缩/电量/动作）已写，未浏览器实测。
- [~] B5 3D 与表情屏同步：事件驱动已具备，100ms 淡入未验收。

### 额外升级 C1–C4 / D1–D7 / E1–E4

- [ ] C1 心事卡片（并入 T3-6）。
- [!] C2 无边框桌宠壳（Tauri v2 / Electron）：仓库内无壳工程，需单独立项。
- [ ] C3 记忆清理：忘掉这条 / 清空最近对话 / 按 id 删除（未做）。
- [x] C4 近况唤醒（已并入 T3-4）。
- [ ] D1 cam_hal 日志限流（同错 5s 聚合 + FB-OVF 单独限流）。
- [ ] D2 `host_ms` 时钟对齐 + `host_t` 回传，端到端延迟可算。
- [ ] D3 只卸 yaw 实验（俯仰保持、偏航断力）。
- [!] D4 板载音频：需 CoreS3 原理图/官方例程。
- [~] D5 情绪 TTS：emotion→prosody 映射已接（shy/sad 慢柔、happy/angry 快扬），缺 key 回落 Edge；未真机试听。
- [~] D6 重连与心跳：网页 WS 2.5s 自动重连、ping 已有；串口/设备链路自动重连与网页原因展示未做。
- [ ] D7 电源策略：待机 60s 降亮度/关相机、低电分级（仅背光/低电限制部分已有，未做相机断电）。
- [x] E1 文档收口：旧 SDD/specs 已删，本 SDD 为唯一真源，PROGRESS/INBOX 同步。
- [~] E2 测试矩阵：弹簧幅度/摇杆映射/动作-表情矩阵/摸头脉冲/fallback 诊断/camera snap 已有单测；缺 A3/A7 的仿真回归。
- [~] E3 门禁：`test.ps1 -SkipFirmware` 已 ALL GREEN；前端四项本轮因权限未跑，注册表 stale 已 OK。
- [ ] E4 日志可观测：`/debug/device-log` + 动作/表情/视觉事件表 + 关键路径打点。

### 里程碑

- M0 文档收口 + 观测：E1 完成；E4 待做。
- M1 动作内核：A1/A2 代码已写（未编译），A3/A4/A5/A6/A7 待做/待验。
- M2 摸头：T1-1…T1-5 代码已写（未编译/未烧录）；真机验收 T1-7 待放行。
- M3 肢体语言：T2-1…T2-6 代码与单测已落，T2-7 待浏览器验收。
- M4 语言纵深：T3-1…T3-4 已落；T3-5/T3-6 部分（healthz 计数、删除/卡片待做）。
- M5 主动视觉：T4-1/T4-2 已落（TCP 抓拍）；T4-3 部分（无断电/指示灯）；B-4 仍阻塞真机。
- M6 桌面壳：阻塞（无壳工程）。
- M7 电源/音频/TTS：D5 已接；D4 硬件阻塞，D7 待做。
- M8 相处学习：T6-1…T6-14 代码 + 面板/归因接线全绿；面板/前端埋点待浏览器实测，真 LLM 下的偏好采纳待观察。
- M9 策略层 Bandit：T7-1…T7-7 代码 + 单测全绿；冷启动不干预、探索率 12%；「主动 vs 沉默」臂与真 LLM 采纳待验证。

### 本轮实测结论（沿用，验收口径）

- `nod` 注册表 16°，真机 `target_pitch` 仅 3.15–4.32°（19–27%）、`pitch` 0.31–0.62°；`shake_head` yaw 0.6–2.8°。根因：motion 60°/s + control 60°/s 双弹簧 + 固定 10ms dt 与实际 66–68Hz 错配；单层 40%、双层 19%，缩水约 5.3 倍。
- 俯仰物理行程 **44–63°（19°）**：`pitch_lo=8` 不可达，压 8° 必触发 `stall on servo 2 at raw=553`、`shrunk=true`，5s 后恢复；摇杆发 63° 停 61.25°（丢 2.8%），线性映射满偏仅 18°，≤2° 拖动实测 0.00°。
- 点击：WS→`event:gesture` 中位 32ms；→`target_pitch` 中位 78ms；→物理位移 469–1110ms（受双弹簧拖慢）。state 下行封顶 17.5Hz。
- 真机报告：[hw-probe-report.md](artifacts/logs/hw-probe-report.md)；探针 `hw_probe{,2,3,4}.py`、仿真 `nod_sim2.py` 在 `artifacts/logs/`。

### 第三轮收尾实测（2026-12-09）

- **全量 pytest**：`698 passed, 2 skipped`（60.66s）。
- **一键门禁**：`pwsh ./test.ps1 -SkipFirmware` → **ALL GREEN**；`run_p0 --ws` 10/10（延迟 P50 0.80ms / P95 1.17ms、200Hz 洪泛不积压、断线重连 0ms）、`smoke_start` 3/3。
- **注册表**：`py -3.12 tools/gen_action_registry.py --check` → `OK: action_registry.h in sync`。
- **JS 语法**：`node --check web/js/joystick.js`、`node --check web/js/chat.js` 通过。
- **未跑**：前端四项审计（`screen_audit` / `face_gaze` / `chat_checks` / `joystick`）本轮因权限拒绝未能起隔离实例，**无本轮浏览器截图证据**；固件编译命令连续被拒，**未编译、未烧录**；真机摸头/点头/摄像头均未复测。

### 任务 6 收尾实测（2026-12-09，相处学习）

- **新增单测**：`py -3.12 -m pytest tests/test_reward_tracker.py -q` → **51 passed**（1.70s）。
- **全量 pytest**：`749 passed, 2 skipped`（59.49s）。
- **一键门禁**：`pwsh ./test.ps1 -SkipFirmware` → **ALL GREEN**（`run_p0 --ws` 10/10、`smoke_start` 3/3）。
- **注册表**：`py -3.12 tools/gen_action_registry.py --check` → `OK: action_registry.h in sync`。
- **未跑**：`/soul/panel` 未开隔离实例做浏览器实测；`web/js/chat.js` 的 `feedback` 埋点未在真实页面里验证（只过了 `node --check`）；未接真 LLM 看偏好采纳效果；固件未编译未烧录（本轮未改固件）。

### 第四轮收尾实测（2026-12-10，策略层 Bandit）

- **全量 pytest**：`762 passed, 2 skipped`（62.95s）。
- **一键门禁**：`pwsh ./test.ps1 -SkipFirmware` → **ALL GREEN**（`run_p0 --ws` 10/10、`smoke_start` 3/3）。
- **修复回归**：首次全量 6 例红——冷启动随机臂让既有确定性测试抖动，且臂补 fallback 动作会把「动作失败」提示顶掉正常回复。改为**冷启动只记录不干预** + **绝不凭空补动作**后全绿。
- **面板实测**：隔离端口（18865/18123，不碰 8765/8094）起真实 `dev_up`，`GET /soul/panel` → 200 且含探索率/6 臂/「新尝试」，`/soul/panel.json` → `explore_rate=0.12`、6 个臂。
- **未跑**：浏览器渲染截图；真 LLM 下选臂采纳；语音回合冷启动实录。

### 第五轮收尾实测（2026-12-10，SDD 收口 + 浏览器实测）

- **SDD 收口**：旧 SDD 全部删除，唯一规划真源改为 `docs/sdd/2026-12-10-soul-body-sdd.md`（§1 现状与两次实测、§2 待拍板 D1–D3、§3–§7 任务 1–5、§8 外部 AI 方案核实、§9 全量升级 H/A/B/C/E、§10 里程碑、§11 验收）。
- **真机探针（COM3，旧固件）**：`fw 0.1.0`（不含工作区改动）；`nod` target_pitch 摆幅 **3.84°**、`shake_head` target_yaw **6.01°**（旧 60°/s 双弹簧复现）；`{"type":"motion"}` 被拒 `E_INVALID_TYPE` 是探针写法误报（固件读 `cmd`，前端发的正是 `cmd`）；抬头目标 45/52/56.5/60/63 全命中，`pitch_lo=8 / pitch_hi=63`。
- **浏览器实测（隔离 18865/18123 + 模拟器）**：摇杆 50% 行程修前 **53.72°**（门 56.5）、满偏 **57.77°**（门 60.5）→ 修后 **58.18° / 63.0°**；根因是 `joystick.js` 下发按 pad 半径归一、旋钮视觉按 travel 归一（1.87:1 不一致）。聊天页动作 chip PASS（~440ms 首个 state、1.2s 内解除 pending）；`/soul/panel` 200 / 8030B / 6 臂 PASS；首包垫词修前 `/voice/filler` 落静态服务 404，已修。
- **本轮修 3 个前端真 bug + 1 个固件链接 bug**：① `web/js/joystick.js` 行程口径统一 travel + 抬头 0.45 次幂；② `web/js/chat.js` 垫词改走 `backendUrl('/voice/filler')`；③ `web/js/chat.js` state 帧按运行时 `pitch_lo/pitch_hi` 收窄行程；④ `firmware/main/camera_link.cpp` 补 `camera_link_request_snap()` 启用分支实现。新增 `tests/p1/joystick.test.mjs` 2 例，`node --test` 12/12。
- **一键门禁**：`pwsh ./test.ps1 -SkipFirmware` → **ALL GREEN / EXIT=0**（pytest **762 passed, 2 skipped** 63.29s、`run_p0 --ws` 10/10、`smoke_start` 3/3）；`gen_action_registry.py --check` OK、`test_web_module_syntax.py` 15 passed。
- **固件编译（2026-12-10）**：首轮链接失败——`CONFIG_STACKCHAN_CAMERA_ENABLE=y` 时 `camera_link_request_snap()` 只在 `#else` 分支有定义，`control.cpp:843` 引用处报 `undefined reference`；已在 `firmware/main/camera_link.cpp` 补启用分支实现，重编 **BUILD_EXIT=0**，`.tmp/fw-build-v54/stackchan-os.bin` **1,085,856 B**。**仍未烧录。**
- **截图**：3D 模型当前姿态已存 `artifacts/shots/2026-12-10-model-pose.png`（隔离实例 18123，中立位）。
- **未验证**：固件未烧录，摸头三段/摇头/抓拍的真机手感全部待烧录；面板未截图；真 LLM 下偏好采纳未观察。

## 已落（2026-12-08 台账整改四批）
按 `docs/sdd/2026-12-09-expression-2-sdd.md` §1/§2 的实测证据与问题分级分四批整改；2026-12-08 台账已折入该 SDD。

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
- `pwsh ./test.ps1 -SkipFirmware` → EXIT=0 / ALL GREEN（2026-12-10 第五轮收尾实测：**762 passed, 2 skipped**、`run_p0 --ws` 10/10、`smoke_start` 3/3；`.tmp/last_verify_pass.json` 为其产物）。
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
3. 相处学习（任务 6）与策略层 Bandit（任务 7）已落并全绿：面板 `/soul/panel` 已显示探索率/臂清单，前端 `feedback` 埋点待浏览器实测；真 LLM 下偏好采纳效果待观察；`ProactiveChat` 空闲开口尚未接「主动 vs 沉默」臂；「空闲时 LLM 提炼法则」若要做需老板定 token 预算。
4. V4/P5 视觉链路已落（0b2e926）、V5/P6 人格接线已落（9909c99）+ 充电态链路补齐（d1176e3）；浏览器实测、真机双通道、真机人格试听均未验证；V7 收尾总验收进行中。
5. 夜间护机分级卸力、倾听微动作、机载音频（audio_link.cpp 空骨架）、实体屏极简 UI、3D 专注/好奇联动、P8 收尾（error 帧不广播、SDD §13 回写）。
6. SDD 审计 C 类待老板裁决：删「舵机校准」等抽屉 / 解除 AI 自主动作门禁与动作词模板回复 / 扩 14 表情（破 face_pose 协议）/ 流式 LLM+TTS / 回复不被舵机步进阻塞（需新协议帧+真机）。
7. 屏幕背光：工具链已恢复、编译已过，待烧 COM3 验证；夜间 15% 是否也提亮待老板定。
8. `.tmp/` 探针脚本与截图（roll/face/offline/ws_trace/blink_trace/shot 等）待授权后清理。

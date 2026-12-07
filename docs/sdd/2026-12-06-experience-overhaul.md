# StackChan-OS 全链路体验升级与问题整改 · SDD

- 文档状态：**进行中**（每完成一阶段回写 §13 进度表）
- 创建日期：2026-12-06
- 来源：用户《StackChan-OS 全链路体验升级与问题整改指令》+ 主会话只读排查实锤
- 适用范围：`web/`（网页前端）、`backend/`（本地服务）、`firmware/`（CoreS3 固件）、`tests/`（契约与测试）
- 铁律：**先改契约再改实现**（`tests/PROTOCOL.md`、`tests/P3_CONTRACT.md`、`tests/P4_CONTRACT.md` 为协议唯一真源）

---

## 1. 总目标与设计原则

把 StackChan-OS 从"机械僵硬的遥控玩具"升级为**有生命感、像桌面宠物一样灵动自然、交互符合直觉的实体机器人**。不零碎修补，按架构分层重做：

1. **动作质感**：真机舵机与网页 3D 模型同享"缓入缓出 + 速度分级 + 多轴微协同"的自然运动学，告别直来直去、到点急停。
2. **待机生命感**：空闲自动左右张望/微观察/呼吸起伏；一旦有外部控制自动让位，空闲数秒后无缝恢复。
3. **身体互动**：摸头持续开心+舵机蹭手/歪头/仰头撒娇，松手延时温柔回位；拿起/摇晃有惊奇/晕眩与缓冲回正。
4. **情绪体系**：8 种表情统一触发矩阵，固件屏、网页屏、3D 模型、声音风格四处一致。
5. **交互直觉**：聊天页就能静音；LED 选了就一直亮；视觉页开跟踪就能看到画面；顶部按钮点了必响应。

### 1.1 优先级栈（仲裁唯一依据，用户钦定）

```
安全堵转/低电保护 ＞ 网页手动摇杆/外部命令(cmd) ＞ 触摸/摇晃等身体互动
＞ 视觉手部跟踪 ＞ AI 语音/聊天动作 ＞ 待机随机行为(IdleMotion)
```

只要用户在操作、说话或跟踪手部，自动 `pause()` 暂停待机张望；空闲 4~8 秒后自动 `resume()`。

---

## 2. 问题清单 · 根因 · 修法（8 大任务 + 补充项）

### 任务 1 舵机朝上卡死 + 摇杆失效 + 顶部按钮异常

| 项 | 现状 | 根因（已实锤） | 修法 |
|---|---|---|---|
| 摇杆 | `joystick.test.mjs` 8 项挂 1（`device synchronization never moves the knob under an active finger`） | `web/js/joystick.js` `_finish()` 保留 `_userOwned=true` 且 `_holdUntil=now+1000`，松手后 `syncFromDevice()` 永远 return，与契约"松手后设备恢复同步权"冲突 | `_finish` 释放所有权；**拖拽期间** `isDragging` 仍严格锁定 |
| 舵机 | 上电/进操控页舵机一直朝上仰死，摇杆推不动 | `servo_bus.cpp` `kPitchZero=620`、`deg_to_raw=zero+deg*3.2` 方向/零点未经本机装配验证；`chat.js` 进 control 视图与 WS hello 强制下发 `CENTER_POSE(yaw:0,pitch:45)`；若 pitch 正方向朝机械上限位则 45° 直接顶死并触发堵转闩锁（`control.cpp` stall 保护） | ①真机诊断（上电 `read_deg` 读实际 raw）②每轴方向符号可配置 + NVS 零点校准（新增 `zero_cal` 协议帧）③上电先读位再平滑归中，不再瞬时跳变 |
| 按钮 | 「操控」「返回聊天」偶发无响应 | `showView()` 每次切视图强发 CENTER_POSE cmd；`syncConnection()` 200ms watchdog 与 `pending/role` 时序竞争 | 审计 `showView`/hello 时序，CENTER_POSE 只在用户显式回正时下发；补 `click_regression.js` 顶部按钮用例 |

### 任务 2 待机无张望 / 摸头无舵机反应 / IMU 互动单薄

| 项 | 现状 | 修法 |
|---|---|---|
| 待机 | 舵机完全不动，只有 4s 后 ±1° 呼吸正弦（`control.cpp:709`） | 新增 `behavior` 模块 IdleMotion 状态机：50% 随机环视 / 30% 当前角微观察 / 10% 快速瞥 / 10% 回正；4~8s 随机间隔；低电/夜间收窄或暂停；高优先来源活动即 pause |
| 触摸 | `on_touch()` 只切 emotion+rgb，Release 无处理，很快回落黑屏发呆 | HeadPet 联动：抚摸开始记录 (emotion,yaw,pitch)；抚摸中保持 happy 不超时 + 随机三动作（A 抬头蹭手 pitch+15~25° yaw±5° / B 歪头撒娇 pitch-0~5° yaw±15° / C 超开心仰头 pitch+25~40°）；每次抚摸推迟恢复倒计时；Release 后 3s 平滑恢复表情与角度；SwipeForward/Backward 补左右扭头 |
| IMU | 仅摇晃→dizzy 3s | 增加"拿起"检测（加速度偏离 1g 持续/倾斜角突变）→surprised 仰头看人；摇晃→dizzy + 头部晃摆，停稳后缓慢扶正回正缓冲，不立刻卡死 |

参考：`D:\jss18\AI\StackChan\vendor\m5stack-StackChan\firmware\main\stackchan\modifiers\`（`idle_motion.h` 配比与 pause/resume、`head_pet.h` 前值记录与恢复、`breath.h`、`imu.h`、`speaking.h`），只取算法不引依赖。

### 任务 3 实体屏表情简陋 / 无触发标准

- 现状：`display.cpp render_face()` 只有圆眼+横线嘴；无 thinking/speaking；表情靠时间被动轮换。
- 修法：见 §6（8 表情绘制）、§5（统一情绪触发矩阵）。待机不轻易黑屏，保持柔和呼吸屏。

### 任务 4 网页表情库/预设/眨眼/滑块混乱

| 项 | 根因 | 修法 |
|---|---|---|
| 预设表情跳回 | `chat.js:20` 每 7.5s 在 chat 视图 `face.react()`；`chat.js:399` 设备 state 在非 expressions 视图一律 `face.setEmotion()` 覆盖手动选择 | 手动选择锁：control/expressions 手动选表情后锁定，禁止后台定时器与设备 state 覆盖，直到用户「恢复默认」或离开 |
| 立即眨眼异常 | `exprBlinkBtn` 只调本地 `blinkNow()`，且与情绪切换眨眼耦合观感差 | 眨眼曲线保持干净"闭-睁"单脉冲；同步下发固件眨眼帧 |
| 滑块无默认/不同步 | 无基准重置；调参不下发 | 新增「恢复默认」按钮（重置参数+回自动联动）；调试结果经 WS 下发真机屏 |

### 任务 5 视觉页开跟踪无摄像头画面

- 根因：`backend/app.py:321` 仅 `link.current["kind"]=="tcp"` 接收 frame；固件 `camera_link.cpp:219` 仅 `has_tcp_link()` 推帧；插 USB 时 AutoLink 锁 `serial:COM3` → 永无帧；网页 `pollDeviceFrame()` 直轮 `/camera/frame` 404 刷屏。
- 修法：
  1. 开跟踪=开图传联动：轮询前先查 `GET /camera/state`（200 JSON），无帧显示引导不刷屏；Wi-Fi TCP 下自动拉流+跟踪徽标叠加。
  2. USB 调试割裂：支持"串口控制 + Wi-Fi 图传"双通道共存（固件双栈已具备，后端 ingest 门控放宽为"帧来自 tcp 链路"）；网页给一键配网引导卡片。
  3. 真机校准 `track_hand_rgb565()` 的 nx/ny 极性与增益（`camera_link.cpp:230`），手往哪移头往哪跟；丢目标近场轻晃搜寻再缓回中。

### 任务 6 声音控制错位

- 现状：网页 TTS 开关在操控页抽屉；聊天页无声音入口；网页播报音量与机身音量混。
- 修法：聊天输入框旁放**网页播报**静音/音量（`voiceEnabled`/`voiceVolume`）；操控页只留**机身硬件**音量/静音（协议 `volume` 0..100 / `config.mute`）；`voice_assistant.py` 补 `ACTION_INTENT`+`NEGATION`（与 `chat_service.py` 同口径）；`yinpin/` 进 `.gitignore` 且 TTS 缓存 LRU 上限 ≤200 条。

### 任务 7 LED 调色不持久

- 根因：前端已发 `{type:'rgb',preset}`；但固件 `control.cpp:1022`（on_touch）、`:417`（emotion 帧）、`:1038`（on_imu_shake）强制 `rgb_user_override_=false`，任意触摸/情绪帧冲掉用户灯色。
- 修法：仅用户显式 `rgb:0`（关闭）或 `rgb` 带 `mode:"follow"`（跟随情绪）时才清 override；前端色板补"跟随情绪/常亮/关闭"三态。

### 任务 8 连接弹窗对齐 + 收尾

- `screen.html:330` 读 `sessionStorage['stackchan-chat-url']` 未拼 `?role=observer` → 副屏可抢主控。**修：强制追加**。
- `web/js/screen_app.js`（670 行）无任何引用 → 删除。
- `backend/data/memory.db` 测试污染 → 重置。
- 弹窗全流程（自动识别/刷新/serial↔tcp/配网/hello.caps）真机联调，杜绝假在线与无效按钮。

### 补充项 A 机载麦克风与喇叭（脱机"耳聋嘴哑"）

`audio_link.cpp` 空骨架，播报全靠电脑网页。目标：ES7210 双麦录音→流式上行→后端 ASR；机身喇叭播 TTS 流（联动固件 volume/mute），不开网页也能对话。

### 补充项 B 舵机机械零点校准

装配偏差几度~十几度。做法：`zero_cal` 协议帧"以此刻为正前方/平视"→ 偏移写 NVS Flash，每台机器校准自己的平视角（参考原厂 `app_setup/workers/servo.cpp`）。

### 补充项 C 长期挂机舵机静音/防发热卸力

现有 120s 空闲释放力矩（`control.cpp:722`）。完善：夜间/深度休眠提前降扭矩档位柔和卸力，消除啸叫防发热；触摸/消息秒醒。

### 补充项 D 对话记忆清理与精选

`memory.db` 每轮闲聊原样落库，久则召回过期废话。做法：区分"用户偏好/重要事实"与"一次性闲聊"（价值标签+召回权重），网页端可查看/删除记忆。

### 补充项 E AI 回复人性化

`ai_brain.py` 系统提示词只是 JSON 说明书，大脑不知道好感度/触摸/电量/夜间。四层改造见 §10。

### 补充项 F 动作体系统一（往上下左右看真实做到且可扩展）

四套动作列表割裂（chat_service 12 / voice 5 / 固件 1 / 网页 4），完全匹配正则脆弱，无"基于当前朝向继续转"概念。统一动作注册表见 §4。

### 补充项 G 实体屏极简 UI（借鉴原厂功能骨架，重做极简呈现）

- 99% 时间纯表情屏（无文字/时钟/常驻状态栏），像有生命的黑曜石面板。
- 状态变化才浮 2s 自动隐去的极简胶囊 Toast（连上 Wi-Fi/配网成功/低电<15%/切静音）。
- 对话状态用光晕/唇动/微表情表达（倾听呼吸光晕+专注眼神；思考微斜眼+轻缓眨眼；播报嘴型随节奏+偶点头）。
- 隐藏快捷卡片：上边缘下滑/长按角落 2s 滑出半透明卡片，只放 4 个机身级功能（音量&亮度滑条 / 待机张望开关 / 配网状态&无线开关 / 舵机平视归中校准），数秒无操作或上滑即收起。

---

## 3. 分层动作仲裁器（behavior 模块）

新增 `firmware/main/behavior.{h,cpp}`：所有姿态目标来源统一注册，按 §1.1 优先级栈仲裁，单一写者仍是 `ControlEngine::tick` 的 submit 点。

```
来源层（高→低）                       激活条件                退出/让位
L0 安全层（stall/低电缩程/心跳安全）    堵转/低电/断链           条件消失自动恢复
L1 手动 cmd（摇杆/方向键/注册表 look）  收到合法 cmd            无新 cmd 后保持到位
L2 身体互动（触摸蹭手/摇晃晃摆）        Si12T/BMI270 事件        Release/停稳 3s 缓冲
L3 视觉跟踪（track_hand）              face on 且检测到目标     丢目标→搜寻→回中
L4 AI 动作（gesture 原语/语音动作）     emotion/motion 帧        序列播完回 IDLE
L5 待机 IdleMotion                     空闲 4~8s 且无上层活动   上层活动即 pause
```

规则：
- 每层活动都刷新 `last_activity_us_`；L5 仅在 `now - last_activity > 4~8s`（随机）且无 L1~L4 活动时输出。
- L2/L3/L4 输出经同一平滑层（§8）与软限位/stall 缩程（L0 始终生效）。
- 呼吸微动（±1~2° 正弦）并入 L5，与张望共用插值不打架。

---

## 4. 动作能力注册表（统一契约）

新建 `tests/ACTIONS_REGISTRY.md`（契约），前后端+固件共用一份 JSON 定义（`web/js/actions.js` 与 `backend/actions_registry.py` 由契约生成/手工同步，固件动作名与其对齐）。

### 4.1 两类原语

**A. 连续方向控制类 `look` / `nudge`**（绝对/相对）

| 名称 | 语义 | 参数 | 安全边界 |
|---|---|---|---|
| `look` | 转到绝对朝向并保持注视（不回弹） | `yaw`,`pitch`（度） | hello.limits ±safe_margin |
| `nudge` | 基于当前角相对偏移 | `dyaw`,`dpitch`，程度 `mild/normal/big`（±10/±25/±45° 档） | 同上，到限位即止 |
| `center` | 回正前方平视（平滑缓回） | — | — |

覆盖说法：往上看/抬头/看天花板（up）、往下看/低头/看地上（down）、往左看/左转头（left）、往右看/右转头（right）、再偏一点/稍微/大幅度（nudge 程度）、回正/看我（center）。

**B. 社交/表演动作类 `gesture`**（固件内置平滑序列，发名字即播）

`nod`（点头赞同）、`shake`（摇头否定）、`greet`（打招呼左右俏皮摆）、`tilt`（歪头卖萌/倾听 10~15°）、`think`（思考仰望）、`nap`（打盹低头）、`sing`（唱歌节拍摇摆）、`stretch`（伸懒腰）、`dance`（既有）。

### 4.2 意图识别

- LLM 路径：聊天中识别身体指令意图→输出结构化 `action`（支持多步序列，如 `["look:right","think","nod"]`）。
- 极速路径：纯短指令（≤6 字精确命中）走 `chat_service` 正则零延迟通道（保留既有 MOTIONS 但改为查注册表）。
- 程度副词：`稍微/一点点`→mild，`大幅度/用力`→big，默认 normal。

---

## 5. 统一情绪触发矩阵（固件+AI 共用）

| 情绪 | 触发时机 | 保持策略 | 灯效（非用户锁定色时） |
|---|---|---|---|
| `neutral` | 常规平稳待机、客观回答 | 常驻基线 | 冰蓝(1) |
| `happy` | 摸头（持续期间+松手延 3s）、夸赞/开心聊天、打招呼/唱歌跳舞 | 触摸期间不超时；其余 4.5s 回落 | 琥珀(2) |
| `surprised` | 被拿起/轻戳/发现新奇、反问惊讶 | 3s | 薄荷(3) |
| `sad` | 安慰难过、道歉委屈、低电(<15%)、动作失败 | 4.5s；低电期间持续 | 落日粉(4) |
| `sleepy` | 长时无交互、夜间模式、说晚安 | 粘滞至下次互动 | 月光白(5) |
| `dizzy` | 被摇晃（BMI270） | 3s+回正缓冲 | 薄荷(3) |
| `thinking` | AI 思考回复期间 | 至回复到达 | 冰蓝(1) |
| `speaking` | AI 语音播报期间（嘴型联动） | 至播报结束 | 跟随当前情绪 |

冲突仲裁：用户手动选表情（网页调试锁）＞ 触摸/摇晃触发 ＞ AI emotion 帧 ＞ 低电/夜间状态 ＞ 超时回落 neutral→sleepy。

---

## 6. 固件屏幕表情系统（display.cpp 重构）

蓝本：网页 `pet_renderer.js` + 原厂 Avatar；framebuffer 直接绘制（不引 LVGL）。

- **8 表情**：neutral 圆润胶囊眼 / happy 弯月笑眼 / sad 八字下垂眼 / surprised 瞪圆+O 嘴 / sleepy 半阖线眼 / dizzy 螺旋 X 眼+波浪嘴 / thinking 大小眼+斜视 / speaking 嘴型随 level 起伏。
- **动画层**：自然眨眼（~5s 一次，180~200ms 闭-睁）；眼神随舵机朝向偏移+随机微游离（2~6s 偷瞄）；呼吸微起伏（五官 1~2px 浮动）；摸头腮红+小爱心装饰；说话口型开合。
- **不黑屏**：待机保持柔和呼吸表情屏；仅夜间模式降亮度（AXP2101），深度休眠才最暗。
- 固件情绪源唯一：`ControlEngine::emotion_`，后端/触摸/IMU 均经 emotion 帧/事件驱动。

---

## 7. 传感器互动细化

### 7.1 HeadPet（摸头蹭手）

1. SwipeForward/SwipeBackward 首次触发：记录 `_prev_emotion,_prev_yaw,_prev_pitch`。
2. 视觉：happy + 爱心/腮红装饰（屏），灯效琥珀。
3. 舵机：只要还在摸，随机三动作循环（A 抬头蹭手 pitch+15~25° yaw±5°；B 歪头撒娇 pitch-0~5° yaw±15°；C 超开心仰头 pitch+25~40°），每次触发重置 3s 恢复倒计时。
4. Release：3s 后平滑恢复 `_prev_*`。

### 7.2 IMU（BMI270）

- 拿起：合加速度持续偏离 1g（0.3<mag<1.8 窗口外持续 ~300ms）或倾斜角突变 → surprised + 仰头左右看。
- 摇晃：mag>1.8 或 <0.3 连续 2 拍 → dizzy + 头部随晃左右摇摆；停稳后缓速扶正回正（不立刻卡死）。
- 左右交互补足：无侧边传感器，用 Si12T 前后滑 + BMI270 倾斜组合判定。

### 7.3 Speaking / 倾听微动作

- 倾听/思考：头微歪 10~15°。
- 播报：嘴型随节奏+轻微点头强调，说完归中。

---

## 8. 平滑运动学（servo 层）

- `ServoBus::set_targets_deg` 增加 time/speed 参数（SCS WritePos 原生支持毫秒到达时间），弃用 `(0,0)` 全速硬拐。
- `ControlEngine` submit 点统一插值：起步柔（ease-out）、中段稳、落点微缓冲（overshoot≤1° 回弹）。
- 速度分级：环视/呼吸 慢速丝滑（~40°/s）；瞥一眼/受惊 快速（~120°/s）；晃后扶正/回正 缓速（~25°/s）；低电全线×0.6。
- 到位保持：看过去后保持注视，不说话不回弹（仅 center/新指令改变）。

---

## 9. 视觉跟踪与图传一体

- **联动**：视觉页「开启固件手部跟踪」→ ①下发 `face:on` ②查 `/camera/state` ③有 device 源即拉流叠"跟踪中"徽标；无 device 源按链路类型引导：tcp 链路等待首帧；serial 链路弹"一键配网切无线"卡片（复用 wifi_cfg）。
- **双通道**：串口主控 + Wi-Fi TCP 旁观链并存时固件仍向 tcp 链推帧；后端 `ingest` 门控从"主链路是 tcp"放宽为"帧确由 tcp 链到达"。
- **防刷屏**：网页轮询先查 `/camera/state`，`fresh=false` 不取帧；404 轮询移除。
- **校准**：真机室内光验证 nx（左右）/ny（上下）极性与增益（现 `nx*24°`、`ny*18°`、0.7 系数）；丢目标：最后方向近场 ±10° 轻晃搜寻 ~1.5s 无果则缓回中。

---

## 10. AI 人性化（ai_brain.py 四层改造）

1. **好感度性格**：affinity→阶段标签（<10 初见害羞客气 / 10~50 熟络俏皮会接梗 / ≥50 亲密撒娇求摸头）注入系统提示词，对话风格随陪伴成长。
2. **身体状态快照**：每次调用附带一行状态（电量%、刚刚被摸过、深夜、当前朝向 yaw/pitch），半夜犯困、摸完粘人、低电讨充电。
3. **去客服腔**：禁"请问有什么可以帮您/随时待命/我还没联网"；短句口语感叹词、第一人称小生物视角；emotion→TTS 语速/音高/停顿映射（开心轻快、困倦慵懒、委屈放慢）。
4. **记忆精选**：只记"用户喜好/名字/约定/重要事实"，一次性闲聊不落库；召回按价值加权。

---

## 11. 声音体系

| 控制点 | 位置 | 作用域 | 协议/存储 |
|---|---|---|---|
| 网页播报静音/音量 | 聊天输入框旁 | 浏览器 TTS（`/voice/tts`） | localStorage `stackchan-voice-enabled/-vol` |
| 机身硬件音量/静音 | 操控页 | 固件喇叭 | `volume` 0..100（NVS 持久）、`config.mute` |

- `voice_assistant.py` 补 `ACTION_INTENT`/`NEGATION` 防护（与 chat_service 同口径），白名单并入注册表。
- TTS 缓存：`yinpin/` 进 `.gitignore`；voice_api 侧 LRU ≤200 条，超限删最旧。

---

## 12. LED 灯效持久化

- 三态：**跟随情绪**（默认，emotion 联动）/ **常亮固定色**（用户色板，锁 `rgb_user_override_=true`）/ **关闭**（preset 0）。
- 固件只在显式 `rgb:0` 或 `{type:'rgb',mode:'follow'}` 时清 override；触摸/情绪帧/情绪超时/待机不再重置。

---

## 13. 分阶段实施与进度

| 阶段 | 内容 | 验收 | 状态 |
|---|---|---|---|
| P0 | 本文档落盘 | — | ✅ 2026-12-06 |
| P1 | joystick 8/8；舵机诊断+方向配置+NVS 零点校准+平滑归中；平滑运动地基；顶部按钮审计+回归 | joystick.test 8/8；真机四向正确到位保持；固件 build 零 error | 🟡 2026-12-06 软件全完成：joystick 8/8 ✅、固件诊断+零点校准+平滑运动+motion 死锁修复已烧录 ✅、chat_checks 45/45 ✅（修复 showView 调未定义 stopVisionCamera 导致视图切换偶发点死＝"顶部按钮偶发无响应"根因；另修移动端操控页摇杆被挤出首屏、320px 顶栏横向溢出两个真 bug）。**真机物理动作待真机**：舵机总线全波特率无应答（fb_fail 100%、扫描 ID1-16 无回应、电源轨重上无效），判定硬件层问题（线序/供电/舵机本体），软件侧已穷尽并加开机自检+波特率自愈+死总线降载（tick_hz 19→95） |
| P2 | LED 三态持久；表情手动锁+恢复默认+真机同步；聊天页静音钮；voice_assistant 防护；yinpin gitignore+LRU | 新增 pytest/click 用例过；LED 不被冲掉 | ✅ 2026-12-06 全部真机验证过：①LED 三态契约（rgb 帧 mode:follow/manual/off，手动即锁定不被 emotion/触摸/摇晃/夜间冲掉，follow 恢复联动）probe9 真机三段验证过；②表情持久锁（hold_ms:0＝锁到下一事件，emotion 枚举+thinking/speaking）probe10 真机端到端过（锁 6s 保持→surprised 接管→800ms 定时回落 neutral），附带修掉 Si12T 触摸底噪幻影 Press/Release（sensors.cpp 加 15% 门限+3 次投票消抖，修复前 10+ 次/8s→修复后 30s 零幻影）——这正是"表情很快跳回"的部分根因；网页 exprLocked 锁手动表情，7.5s 微表情定时器与 state 同步均让位，#exprModeHint 提示跟随/锁定，blinkNow 恒 180ms 干净眨眼；③聊天输入框旁 #voiceToggleBtn 一键静音网页 TTS（localStorage 持久），设备硬件音量独立留在操控页抽屉；④voice_assistant 接入 ACTION_INTENT+NEGATION 幻觉动作门（新增幻觉/否定两例 pytest）；⑤yinpin/ 入 .gitignore 并 git rm --cached 除名，voice_api 加 LRU 上限 200。pytest 365 passed 2 skipped、chat_checks 45/45、joystick 8/8 保持 |
| P3 | 固件 8 表情+眨眼/眼神/呼吸/装饰；情绪矩阵实现 | fw_display_audit 更新过；真机观感验收 | ✅ 2026-12-06（真机观感待明早验收）：①`display.cpp render_face()` 全量重写为 `pet_renderer.js` 同源矢量脸——8 表情姿态表逐参对齐网页 POSES、眨眼状态机（180/300ms 分档+惊讶跳过+20% 连眨+情绪切换/大跳变耦合眨眼）、眼神随机游离（0.8~2.6s 停顿+20% 连环）+舵机朝向偏置（`ControlEngine::gaze_x/y()`，符号留了真机校准点）、4.8s 呼吸微浮、speaking 双正弦口型、摸头腮红+升起爱心（`ControlEngine::petting_`，Press/Swipe 置位 Release 清除 tick 12s 兜底）；ui_task 改 20fps 连续动画（原变化驱动 + 120ms 硬眨眼）；②新契约 `face_pose` 帧（7 参姿态覆盖+夹紧+E_INVALID_TYPE+emotion/touch/imu 事件清除+`state.pose_active` 回显+caps 声明）四端落地：PROTOCOL/固件/模拟器/网页（表情面板滑块 250ms 防抖下发、恢复默认发 null 清除）；③情绪矩阵补两格：AI 思考期 `chat_service` 下发 thinking(hold 15s 兜底)、网页 TTS 播报期下发 speaking(hold 4.5s/句，exprLocked 与调试页不抢占)；④`fw_display_audit.py` 换 pet-v2 口径 14/14 过（含姿态表/锚点与网页一致性）；验证：pytest 366+2skip、chat_checks 45/45、固件烧录 probe12 真机全过（8 表情回显/覆盖设置/事件清除/null 清除/非法拒收/tick_hz=94）。发现既有缺口：设备 error 帧不经后端 WS 广播路由（rgb/emotion 等同病），记 P8 待议 |
| P4 | behavior 仲裁器；IdleMotion；HeadPet；IMU 拿起/摇晃；社交原语；护机卸力/蔫态 | 真机：待机自张望、操控让位、摸头蹭手 3s 恢复 | ✅ 2026-12-06（触摸/IMU 物理手感待真机验收）：①**W9a 双计时器**：`last_rx_us_`（仅链路心跳超时）与 `last_user_us_`（真实互动：cmd/rgb/emotion/face_pose/motion/volume/触摸/IMU）拆分，降背光/卸力/sleepy(30s)/IdleMotion 排程/呼吸门控全改认 `last_user_us_`——后端每秒 ping 不再冲掉待机生命感；②**W9b 手动保持态**：cmd 定位即置 `manual_hold_`（IdleMotion 永久让位，指哪停哪绝不还原），`center:true` 显式回正或触摸/摇晃/拿起/face_target/motion ok 才解除；契约 cmd 帧加可选 `center` 布尔；网页 `sendManual` recenter 带 `center:true`、PRESETS 收尾改回动作前位姿；③**呼吸污染 target 修复**：呼吸正弦扰动原写 `tyaw_` 导致 `state.target_yaw` 以 ±1.2° 漂移，改 target 上报基准（`breath_y_/p_`），呼吸只作用伺服输出层；safe/stall 路径同步 breath 基准；PROTOCOL 注明 target 语义；④**IdleMotion**：4~8s 随机排程，50% 环视/30% 微观察/10% 快瞥/10% 回正，低电幅度减半，safe/卸力/跟踪/抚摸/夜间/手动保持/摇晃期 pause；⑤**社交原语**：motion 帧 gesture 一帧即播（nod/shake/greet 等 8 种），忙时 E_BAD_STATE 拒让，播完自回 idle；⑥**HeadPet 蹭手**+**IMU 摇晃 wobble+扶正**+**拿起检测**+**低电 sad 蔫态**（此前轮次完成）；⑦**P4c 眼神跟随**：gaze 偏置 ±12/±7px、头偏>0.12 游离衰减 22% 并暂停重掷；8 表情姿态表区分度拉大（happy^^ 弯眼/sad 八字±0.34 斜/sleepy 半阖/thinking 大小眼）；网页 `pet_renderer.js` 同逻辑镜像 + `setGazeBias`（state 流驱动）；⑧验证：pytest 374+2skip（含新 `test_p4_sim.py` 7 项）、face_gaze 37/37、screen_audit 59/59、fw_display 14/14、chat_checks 45/45、固件 BUILD_EXIT=0 已烧录、probe13 真机 **ALL_OK**（ping 下 IdleMotion 触发/look 自回/gesture 播放/忙时拒让/手动保持 15s target 稳定 30.0/center 回正后 IdleMotion 恢复）、probe14 对照证明 center 帧链路完好（probe13 初版失败系探针 WS 缓冲积压读旧帧，已修 drain）；真机待验：摸头蹭手/摇晃/拿起的物理手感、`ControlEngine::gaze_x()` 符号校准 |
| P5 | 跟踪+图传联动；双通道；/camera/state 预查；nx/ny 校准 | 真机：开跟踪即见画面，手移头随 | 🟡 2026-12-07 软件侧已落（0b2e926）：①帧门控改看**送达链路**（`_SerialClient.kind`/`_TcpClient.kind` → `_dispatch(raw,on_msg,kind)` → `_device_callback(msg,link_kind)` → `Hub.on_device_msg(msg,link_kind)`），串口主控 + Wi-Fi 旁观链并存时帧不再被主链路类型误丢，仅 serial 送达才丢（保留 `or link.current["kind"]` 兜底，老单参直调语义不变）；②前端 `setInterval(pollDeviceFrame,600)` 直取 `/camera/frame` 的 404 刷屏改为先 `fetch(/camera/state)`，`sources.device.fresh!==true` 只退避（600/1200/2400/5000ms）不建 `Image()`；`/camera/state` 增 `link.kind` 让前端分辨「等首帧」与「串口不推流」；③`#fwTrackBadge` 跟踪徽标（冷蓝点毛玻璃，不占 --accent）+ 串口链路露 `#fwWifiHint` 复用既有 `details#wifiPanel`；④清死变量 `deviceFrameHalted`。验证：`tests/test_p5_vision.py` 9 例、全量 472 passed。**未验证**：真实浏览器渲染与退避观感、真机双通道并存（B-3/B-4），nx/ny 校准未动 |
| P6 | AI 人性化四层；记忆分层；动作注册表统一+多步序列；视觉+方向组合 | test_p3 系列更新过；注册表四端一致 | 🟡 2026-12-07 已落：①人格层（9909c99）`affinity_stage()` 按 N52 锚点 陌生 0–29/熟悉 30–69/亲密 70+（默认初值 20.0 落「陌生」），`resolve_stage()` 升级即时、一轮最多一级，**2026-12-07 老板裁决「不扣分」→ 降级分支已删（只升不降）**；`_body_line()` 按 N55 三档衰减（≤30s 刚刚/30–300s 刚才/>300s 不提）且缺项不编造；`app.py:_body_snapshot(hub)` 只用既有 `state`/`event` 帧与 `night_now()` 组装，`ChatSession` 增 `body` provider 与跨轮 `stage/stage_streak`，读好感/快照失败只降级不拦回合；`persona_block` 未传参时提示词逐字节不变。②动作统一（723a60b/a990bbd）注册表单一真源 + 固件生成 + `--check` stale 门禁 + 四通路同源 + `intent_scheduler`。③既有 TTS 情绪声线映射在 `voice_api.py:_EMOTION_PROSODY`，无需重写。验证：`tests/test_p6_persona.py` 19 例（边界六点/迟滞三轮/衰减窗口/prompt 等价）+ `test_chat_service.py` 4 例护栏（生产默认单帧 2.0s、neutral `center:true`、阶段注入迟滞、好感抛错不阻断），全量 496 passed。④N55 充电态链路补齐（d1176e3）：固件 `state_json()` 出 `charging`（`charging_` 由 AXP2101 读入）+ 模拟器/协议/后端 `_body_snapshot` 同步。**未验证/未落**：真机人格观感与试听、记忆分层（N43，属 SDD-05）未做；N52 降级无负向触发通路（待裁决谁扣好感）；N55 时段仍二值、四档（清晨/白天/傍晚/深夜）未落；夜间取后端时钟而非设备回显；⑤N52 升级同样一轮最多一级（916879a）；⑥视觉回合聚合人格块并修好 vision_reply 注入点死分支（e42b384）；⑦N55 时段四档已落（ed62f28，`period_now()` 深夜沿用 `night_now()` 单源） |
| P7 | 机载麦/喇叭（audio_link）；实体屏 Toast+快捷卡片 | 真机脱机对话；卡片滑出收起 | ⬜ |
| P8 | screen.html observer；删 screen_app.js；memory.db 重置；连接弹窗联调；全量验收 | pytest 全绿；screen_audit 59/59；固件烧录实测 | 🟡 已落：`screen_app.js`(20.5KB)+`screen.css` 已删（bb5b855，零引用审计=0）；`screen.html` 副屏 role 归一修好（5e5e869，`observerUrl()` 用 `URLSearchParams` 强制 `role=observer`，副屏不再抢主控）；全量 495 passed + 注册表 `--check` OK。**未做/未验证**：`memory.db` 重置（涉老板数据，未获授权不动）、连接弹窗联调、浏览器审计已复跑：screen_audit 59/59、face_gaze 37/37、joystick 8/8（P5/P6 批次，隔离端口 8123）；chat_checks 45/45（2026-12-07，隔离 dev_up 18865/18123，截图在 artifacts/shots/）、固件烧录实测（本机无 ESP-IDF 工具链，B-1/B-3/B-4 待真机） |

---

## 14. 验证命令速查

```bash
node --test tests/p1/joystick.test.mjs        # 摇杆 8/8
pytest                                         # 后端全量
node tests/p1/screen_audit.js                  # 屏幕/网页审计 59/59
node tests/p1/click_regression.js --url http://127.0.0.1:8080/?test=1
cd firmware && idf.py build                    # 固件编译（或 build-r1c.ps1）
```

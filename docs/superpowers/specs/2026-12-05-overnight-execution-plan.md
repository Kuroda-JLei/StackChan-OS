# StackChan-OS 长任务执行规划（2026-12-05 夜审版）

> 本文件是把《2026-12-05-upgrade-roadmap.md》落到可执行队列的排期与验收清单。
> 开发由主会话一人完成（用户明令：不派开发子代理，只让顾问审方向），全程静默。
> 契约唯一真源：tests/PROTOCOL.md / P3_CONTRACT.md / P4_CONTRACT.md，先改契约再改实现。
> 回归基线：228 passed / 2 skipped。

## 0. 已定前提（用户 2026-12-05 拍板，不再询问）

- 聊天与全部网页功能**不因设备未连接而设限**；设备连上则叠加实体反应。
- 「摄像头」指**固件摄像头**；手指跟踪也走设备摄像头，网页叠加手指形状。
- 固件屏**默认不显示实时画面**，AI 可被要求切换显示（新增受控预览模式）。
- 屏幕 UI 方案暂用现有 `web/screen.html?v=20261205b`，界面由「屏幕ui」会话后续再改；本规划只做**功能打通**。
- 语音首选音色：`yinpin/xiaoxiao_happy_07b2b3c13d81.mp3`（小晓），后续所有 TTS 向此音色靠拢并做 A/B 比较。
- 烧录通路已验证：`flash.ps1 -Port COM3` 成功；新固件默认关 USB NCM 抢口，COM3 常驻。
- 硬件音频（ES7210/I2S）引脚**未经验证**，board_pins 铁律禁止猜线 → 夜间禁止真机音频 bring-up，唱歌先行走 Web 端合成通路。

## 1. 工作队列（P0 → P6）

### P0 地基与提交（~1h）
- 确认 device_kind=hardware 下的链路状态（hello/caps、帧率、`/state` mode 语义）。
- 修 Bug A：删 `chat.js` emotionMap 劫持（:731-732），预设第 3 元素改为只驱动 `face.setEmotion`，情绪芯片高亮仅由用户显式点击决定；保留 `setControlEmotion` 内 emotion cmd 下发。
- Bug B 不再按 showModal 处理（已实测否证），标记待复现。
- `node --check` + pytest 228/2 → **git commit 存档**（含摄像头链路 + 固件修复 + UI 修复；用户已批准）。

### P1 帧通路补全（~3h，先扩契约）
- 契约新增：上行 `cmd {type:'camera'}`（start/stop/fps），下行 `screen`（屏显模式），`frame.source ∈ device|webcam`；`caps` 增 `lcd_preview`。
- 固件 `camera_link`：收到 camera start/stop 才出帧/停帧（默认按需，省电省带宽）。
- **Webcam 回传**：视觉页「开启摄像头」→ PC getUserMedia → 抓帧 POST `/camera/frame`（带 source=webcam）→ 统一进 `vision_api._latest_frame` → VISION_ASK 无设备也能看图聊天（缺口①）。
- 设备帧 + webcam 帧都进 `_latest_frame`，谁新用谁；`/camera/state` 报告 source。

### P2 AI 大脑升级（~4h，缺口②③）
- `ChatSession` 接入 `MemoryStore`：系统提示词注入「好感度 + recall(top-k) + 时段/在场/电量情境」；对话结束 `remember` 新事实（正则/LLM 择要）。
- 多步序列：SYSTEM_PROMPT 扩 `actions:[...]` 数组（≤8 步，兼容旧单字段 `action`）；`ChatSession.run` 顺序执行，动作间保留表情/灯效；`/healthz` 与日志可观测。
- 情境化 emotion：时间窗 × presence × affinity 参与 emotion 决策（BehaviorScheduler 规则表，放 `backend/behavior.py`）。

### P3 感知→行为闭环（~5h）
- 后端 MediaPipe（已装）人脸/手掌检测，CPU 即可，帧率节流 ≤5fps。
- 人脸误差 → 下行 `{type:'face', ex, ey}` → 固件 `vision_pid.provide_error()`（解死骨架）。
- 手指跟踪：掌心坐标 → 转头跟随 + 网页 `visionOverlay` 叠加手指形状与跟随准星。
- presence 事件（进入/离开/久留）→ P2 调度器触发表情/问候；静止 30s 主动环视。
- 固件屏实时画面：`cmd {type:'screen', mode:'live'|'face'}`，`display.cpp` 新增低帧率预览（默认 off，AI 可要求开，超时自动回表情，不违审美红线）。

### P4 语音与唱歌（~4h，静默约束 + 无硬件方案）
- `voice_pipeline` 接真 TTS：edge-tts（zh-CN-XiaoxiaoNeural，与首选 mp3 同源）；`voice_api` 输出 mp3/PCM。
- 前端语音入口（用户点按式，绝不自动放声；环境静音）：AI 回复自动配语音播放开关默认关；嘴型由 amplitude 包络驱动 3D + 小栈屏。
- 唱歌 = Web Audio 合成旋律（五声音阶短曲）+ 节拍驱动 LED/点头（契约新增 `seq.beat`）；设备端仅收 cmd 灯/舵机。
- **对话调音量**：契约新增 `volume` 指令与 state 字段（0-100）；实体喇叭夜间禁用（引脚未验证，标记 TODO 待用户醒后验证），Web 端播放增益真实生效；「声音小一点」→ AI 返回 `volume: -10` 类语义。

### P5 传感器反向触发（~2h，零固件）
- 固件 `on_touch/on_imu_shake` 已上行 → 后端识别为事件 → 注入聊天流冒泡（摸头开心话术/摇晃「别晃啦头要晕了」+ dizzy 表情）。
- 事件同时喂 BehaviorScheduler（被摸→happy 加好感；夜间摇晃→sleepy 抗议）。

### P6 设置面板与工具技能（~3h，纯前端+复用既有 API）
- 记忆抽屉：查看/删除 facts、好感条、性格预设（温柔/吐槽/极简 → prompt 参数）。
- 动作示教抽屉：接 `/motion` teach_start/stop/play/dance（后端已就绪，UI 缺入口）。
- 番茄钟（localStorage 持久）：倒计时推 `screen.html` 大字模式 + 结束 nod/灯效；天气/日程播报（web_fetch，无 key 优雅降级）。
- 小栈屏预览浮窗 + 「表情库一键同步到设备」（expr JSON → 固件 face cmd）。

## 2. 明确不做（防盲目加功能）

- 硬件 I2S/喇叭 bring-up（引脚未验证，禁止猜线）——留 TODO 等用户在场。
- MCP server 对外接入（Phase 4 路线图项，非今晚主链）。
- 屏幕 UI 视觉改版（归「屏幕ui」会话，本规划只调用其现有页面能力）。
- 唤醒词常驻监听（夜间环境静音 + 误触风险）。

## 3. 验收口径（每阶段交付前必过）

1. pytest 基线不倒（新增用例覆盖新契约），回归计数只增不减。
2. 每个新 cmd/事件先写进契约文档再实现，实现附单测。
3. 浏览器实测截图存 `docs/handoff/evidence/`：帧显示、盯人、手指跟随、多步动作、记忆注入、传感器冒泡、音量调节生效。
4. 全程真机可观测（COM3 日志采样），任何 abort/重启立即回滚该改动。
5. 每完成一个大阶段：git commit（type(scope): 中文），顾问审核结论记入本文件 §5。

## 4. 风险与回滚

- 固件改动若致设备失联：`firmware/backup_firmware_20261205/`（stackchan-os.bin FBEA2591… + bootloader + partition）可用 `flash.ps1 -Port COM3` 恢复；下载模式兜底（长按 RST 3s）。
- 后端回归破坏：逐 commit 回退；模拟器（tests/dev_up.py）与真机双模式互不阻塞。
- webcam/MediaPipe 性能不足：全部节流 + 可开关，默认低负载。

## 5. 顾问审核记录

- （待填：session_send 至顾问会话 mvs_5a18277cfac6441c9fd0f34c102bd8a1）

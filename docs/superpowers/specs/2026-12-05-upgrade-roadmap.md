# StackChan-OS 后半段升级路线图（2026-12-05）

> 目标：让机器人「会用摄像头看情况、有情商地回应、人走动会盯着看并配表情、知道什么时段做什么表情，能点头/跳舞/闪灯/唱歌」，并可被任意 AI 直接操控。
> 依据：现有代码 + 四个参考开源项目（m5stack/StackChan、7H3-CH053N/StackChan-CustomFW、CyberXcyborg/ESP32-TamaPetchi、migratorywhale/stackchan-mcp）。
> 本文件是规划，不含代码改动；动工前先冻结范围。

## 1. 现状盘点（已落地 / 仅骨架 / 缺失）

| 能力域 | 现状 | 关键文件 | 缺口 |
|---|---|---|---|
| 运动控制（点头/摇头/巡视/打招呼） | 已落地 | firmware control.cpp / motion.cpp；web chat.js PRESETS | 动作已通，缺「情绪联动编排」 |
| 表情（机身屏 6 种 + Web 3D 脸 + 表情库 8 种） | 已落地 | display.cpp render_face；pet_renderer.js；chat.js expr | 与 AI 感知无绑定，靠一次性 emotion 指令 |
| 灯效（6 预设 + 情绪自动联动） | 已落地 | rgb.cpp；PROTOCOL §P2 | 缺场景化灯光（唱歌/跳舞节拍） |
| 触摸/IMU/电源/夜间/低电 | 已落地 | sensors.cpp；app.py night_schedule | 事件已发，反应规则简单 |
| 摄像头出帧（QVGA→JPEG→TCP 5fps） | 已编码，待真机验证 | camera_link.cpp；vision_api.py | **真机 bring-up 未完成**（固件 OOM 修复未验证） |
| 人脸跟头闭环 PID | 仅骨架 | vision_pid.h（provide_error 无人调用）；face_pid.py | **缺人脸检测源**：没有检测器把误差喂给 PID |
| 视觉理解（看图问答） | 已落地 | vision_api /vision/ask；ai_brain VLM | 手动问答，无「主动环视→理解→反应」闭环 |
| 语音 ASR/TTS/打断 | 仅 mock | voice_pipeline.py（mock asr/tts）；audio_link.h 引脚未验证 | **缺真实引擎 + 音频硬件 bring-up** |
| 唱歌 | 缺失 | — | 需 I2S DAC/喇叭 PCM 通路 + 曲库 |
| 记忆/好感养成 | 已落地 | memory_store.py（SQLite remember/recall/affinity） | 未接入时段/感知上下文 |
| AI 情商回复 | 部分 | ai_brain SYSTEM_PROMPT→{text,emotion,action} | emotion 只看文本，不看时间/在场/氛围 |
| 被任意 AI 操控（MCP） | 缺失 | 后端已有 REST：/motion /face /vision/ask /voice_text /state | 未包成 MCP server |

## 2. 你要的能力 → 具体差距

- 「摄像头看情况」：需要感知环（Perception Loop）——后端已能拿到帧，缺**周期性采样 → 人脸/人体检测 → 场景 VLM 摘要**。设备内部 RAM 紧张（OOM 史），检测放 PC 后端更稳（对齐 CustomFW 的 host-side 人脸跟踪）。
- 「人走动会盯着看」：后端检测最大人脸/人体中心 → 发 face 误差给 vision_pid → 舵机平滑跟头（PID 已就绪，只差喂数据）。
- 「伴随相应表情」：检测事件映射情绪（进入→surprised/happy，久留→curious，无人→sleepy），同时驱动机身屏 + Web 3D 脸。
- 「什么时段做什么表情」：把现有 night_now() 泛化成**行为调度器 BehaviorScheduler**（作息表：晨起问好/日间专注/傍晚陪聊/深夜困倦静音），叠加情绪层。
- 「情商回答」：ai_brain 输入加上下文：当前时刻、是否有人在场、好感度、近期记忆 → emotion 由「文本+情境」共同决定。
- 「跳舞/闪灯/唱歌」：dance 已有；闪灯配舞步节拍；唱歌走音频通路（bring-up 后播 PCM 曲库）。

## 3. 后半段路线图

- **Phase 0｜地基验收（1~2 天，先做）**：验证固件 OOM 修复（重烧 + 抓 COM3 日志：无 2.24s 重启、拿到 IP、camera cap 出现）→ PC 连同一热点看真机帧 → 修两个 UI bug（预设劫持情绪高亮、弹窗致模型微动）→ 一起提交存档。
- **Phase 1｜会看（感知环）**：后端人脸/人体检测（OpenCV DNN 或 MediaPipe，无 GPU 也可 CPU 跑）喂 vision_pid，实现「盯人」；主动环视采样 + 存在检测。契约先扩 PROTOCOL（face 源、presence 事件）。
- **Phase 2｜会反应（行为/情商引擎）**：BehaviorScheduler（时段×事件×好感→情绪/动作/灯光）；事件驱动反应规则；ai_brain 情境化 prompt；表情-动作-灯效编排（含唱歌/跳舞节拍灯光）。
- **Phase 3｜会听会说会唱（音频）**：audio_link 引脚 bring-up → 真 ASR（Whisper 系）+ TTS（edge-tts/fish）+ 唤醒词/打断 → 曲库 PCM 播放实现唱歌。
- **Phase 4｜被任意 AI 操控（MCP）**：把现有 REST 包成 MCP server（see/listen/say/face/move/dance/sense/status/health），对接 Claude/ChatGPT/Cursor，加环境传感（ENV 温湿度/气压，如接 Unit）。
- **Phase 5｜活起来（养成层，可选）**：借鉴 TamaPetchi/Virtual-Pet 的饥饿/心情/精力随时间衰减 + 跨重启存档（复用 memory_store），拟态性格持久化；可选 Home Assistant/日历主动播报。

## 4. 阻塞项（必须先解）

1. 固件「已修好」未由本会话验证——真机一切验收的前置。
2. 真机帧验证前需停 tests/dev_up.py（模拟器会占 device_kind）并把 PC 连到设备同网段。
3. 人脸检测源、真实 ASR/TTS、音频硬件 bring-up 均为空——是「聪明/会说/会唱」的硬依赖。

## 5. 范围纪律

- UI 布局/配色/文案保持不动，仅按你批准修那两个 bug；新增感知/情绪通过既有控件与后台逻辑接入。
- 契约唯一真源：先改 tests/PROTOCOL.md（+P4_CONTRACT），再改实现。
- 凭据只进 gitignored 文件。

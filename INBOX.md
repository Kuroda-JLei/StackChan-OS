# INBOX.md — 灵感与新需求收纳箱

规则：当一条开发流水线正在运行时，中途想到的新点子、UI 调整或模型想法先记在这里，不直接插队打断正在跑的 Agent。当前任务交卷合入后，再从这里挑下一批。

## 待评估队列
- [ ] （把你中途冒出来的想法一句话丢在这里）

## 待老板拍板（2026-12-08 台账整改收口时登记，未拍板前不实施）

- [ ] **DEC-1 既有裁决项**：14 表情扩展（破 `face_pose` 协议，配套 `docs/sdd/2026-12-07-face-emotion-plan.md`）；流式 LLM + TTS（`voice_pipeline.speak` 会顶掉前一段）；删 UI 动作抽屉（与已锁定 Web UI 规范冲突）；运行时静默/夜间分级卸力 + 舵机 `WritePos` 速度参数调优；`.tmp/` 临时文件与探针截图清理。
- [ ] **DEC-2 `BE-8` 兜底策略**：`ai_brain.reply_stream` 首句已 `on_sentence` 抢跑播出后，若超时或解析失败会整段回落 `_fallback()`，用户先听到模型首句、再听到一句无关兜底话。选项：首句已播时不再补兜底句；或整段改流式。
- [ ] **DEC-3 下行 type 白名单（`A10`）**：`/ws` 未知 type 目前原样下发设备。固件受理类型为 `cmd/ping/state_req/rgb|led/emotion/face_pose/face/volume/face_target/zero_cal/motion/wifi_cfg/config`；`led` 是 `rgb` 的别名，白名单按字面写会静默丢帧。风险是新增或复用帧类型会被静默丢弃、只有真机才暴露，所以本轮只做了 `zero_cal`/`config`/`wifi_cfg` 的控制权门禁（`BE-2`）。
- [ ] **DEC-4 `avatar_sync` 是否限 controller**：`app.py` 里 `avatar_sync` 不查角色，观察者也能向其它窗口广播。限 controller 会改变「观察端镜像表情」的语义，本轮不动。
- [ ] **需物理操作的真机项**：`P0-1` 断电重插并烧录最新固件；`P0-2` 重启常驻 8765 后端；`P0-3` 串口复测舵机总线间歇丢包根因。固件 `FW-1…FW-8` 本轮只过编译门禁，行为一律未验证。

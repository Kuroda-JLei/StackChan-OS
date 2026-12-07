# AGENTS.md — StackChan-OS 仓库地图

新会话进仓先读本页和 `PROGRESS.md`、`IMPOSSIBLE.md`，不用再问背景。

## 仓库定位与真实目录
- 当前真仓：`D:\jss18\AI\StackChan-OS`（分支 `feat/p4-devtools`，远端推送只由老板决定，AI 不得 `git push`）。
- 重要目录：`backend/`（Python FastAPI/WebSocket 大脑与服务）、`web/`（3D 与表情屏前端）、`firmware/`（ESP32-S3 固件）、`protocol/`（动作注册表 `actions.v1.json` 与契约）、`tests/`（全量测试与审计脚本）、`docs/`（SDD 规格真源）。

## 环境与端口铁律
- `8765` 与 `8094` 往往已被老板的常驻演示/真机服务占用，测试与审计一律另开隔离端口，不要杀或抢占这两端口。
- 浏览器实测、后端命令一律静默执行，禁止弹出可见 CMD/PowerShell 窗口。
- 提交遵循 `pr-commit-review`：仅提交本次任务干净改动，无 `Co-Authored-By` 等 AI 署名。

## 一键自动门禁（交卷硬门槛）
- 主入口：`pwsh ./test.ps1 -SkipFirmware`（跑 `pytest` + `run_p0 --ws` + `smoke_start`，必须退出码 0；本机无 ESP-IDF 时加 `-SkipFirmware`，有真机/工具链时去掉该参数）。
- 改动 `web/` 或渲染器时，额外跑对应前端审计（`screen_audit` / `face_gaze` / `chat_checks` / `joystick`）并保留真实截图/控制台 0 报错证据。
- 改动 `protocol/actions.v1.json` 时，按要求同步生成动作注册表并确认无 stale。

## 产品与 UI 双轨规则
- 禁止偷偷破坏现有稳定页面布局；但鼓励用产品视角提出更简洁、更自然的交互改进，在隔离分支或原型里做出对比截图后再请老板 30 秒拍板。
- 默认做减法：少按钮、少噪点、少无用日志面板。
- 老板中途冒出的新点子记进 `INBOX.md`，不打断正在跑的当前流水线。
- **v1.0 可独立封版切线**：网页 3D + 对话大脑 + 纯表情屏 + 语音播报先不依赖未定案硬件（`B-3` 舵机总线 / `B-4` 相机丢帧）独立跑通交付；硬件卡点先做最小串口探针定因，没定案前不阻塞桌面软件发版。

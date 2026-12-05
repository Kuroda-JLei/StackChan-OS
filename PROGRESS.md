# PROGRESS — StackChan-OS（总监维护，全员对齐）

更新：2026-12-05 晚 · 分支 feat/p4-devtools · HEAD=536b474 · 远端已同步（老板批准 push，已执行）· 回归基线 280 passed / 2 skipped

## 当前目标
按 SDD v1.1 + §P 执行闭环：修固件 Wi-Fi 根因（B-1），并行推进 T3/T7，前端只做测试审计，最终合并交顾问终审。

## 已完成
- W0：SDD §P 落库并推送（536b474）。17+1 commit 已在 GitHub（kurodayu23/StackChan-OS）。
- T1 全链已验证（契约/后端/固件/网页，详见 SDD §P.1）。
- N2 协议层验收 5/5（0031f1b）；浏览器端由前端测试中。

## 进行中
- W1（总监亲自）：固件 esp_wifi_init ESP_ERR_NO_MEM 根因修复——方向 main.cpp:136 camera_link_init 抢内部 RAM，先出最小诊断方案再动刀。
- W2/W3（开发工程师）：T3 volume/face_target 契约+实现；T7 传感器触发聊天。完成后统一交顾问。
- W4（前端工程师，已按老板指令改口径）：**只做 N2 端到端测试 + UI 功能性问题清单，不动任何设计**；T14 接管 UI 挂起，等老板给明确需求。

## 卡点
- B-1 固件 Wi-Fi NO_MEM（W1 解）。B-2 本机热点不可用（真连网验收挂起）。B-3 舵机总线死（老板物理处理；pitch 读数 44.69° 与 58.4° 待对账）。
- 并发写者：AntiGravity UI 会话实时改 backend/web 多文件——一切提交 hunk 级挑选。

## 下一步
1. 【W1 总监·进行中】固件 Wi-Fi NO_MEM 修复已编译通过（build-w1，bin 1058976B）。下一步烧 COM3 验证：boot 无 ESP_ERR_NO_MEM、recfg worker 建、wifi_cfg 三帧、E_BUSY 不粘滞、wifi 事件恢复。
2. 【W6 前端】老板新需求：摇杆不回弹（停哪转哪）+ state 同步不拽回 + LED 色板补 ws.send。交互层改动，已派，附浏览器实测。
3. 回收 W2/W3（开发）→ 顾问单口汇总 → 总监合并终审 → 交付。
4. T14/T5/T8 等设计向需求等老板拍板后再派。

## 新增需求池（老板口述，待排）
- 摸头出表情 + 头贴手（T7 冒泡 + face_target 跟手，舵机 P-1 修好后联动）。
- 屏幕固件暂不建议烧（缺 thinking/speaking 表情、脸优先设计未落地）；表情集补全再一次烧。
- 下巴/两侧 Si12T 触摸 + BMI270 IMU 可做：摸头开心/抚摸回应/摇晃头晕/低电犯困/被拿起惊讶。

## 事故记录
- 2026-12-05 晚：总监误用 `git reset --hard` 隔离 T14，冲掉并发会话未提交的 backend/app.py、ai_brain、chat_service、device_link、camera_link.cpp、screen_audit.js、test_chat_service.py 工作区版本。T14 存 t14-hold 分支完好；vision_pid.*+PROTOCOL/P4_CONTRACT 已抢救至 firmware/build-w1/rescue/；web 三文件可从 IDE 找回；backend 未提交改动需 AntiGravity 会话重存或重写。此后只 hunk 级提交，禁用全局 reset/checkout。

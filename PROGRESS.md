# PROGRESS — StackChan-OS（总监维护，全员对齐）

更新：2026-12-06 18:10 · 分支 feat/p4-devtools · HEAD 见 git log · 本地领先远端（不 push，等老板明示）

## 当前目标
按 SDD（docs/sdd/2026-12-06-experience-overhaul.md + docs/superpowers/specs/2026-12-06-sdd-0*.md）逐节点推进 V0→V7：收口提交→基线→3D 一致→运动质感→说话控全身+UI 减法→视觉→人格→音频→总验收。效率优先、功能为先；每节点本地 hunk 级提交。

## 今日已落（2026-12-06）
- N00 收口：工作区 31 文件全部按主题入库——f1ab62e 固件 W9 行为/渲染 + 契约 + 模拟器（15 files, +1714/−241）、1b82321 网页表情锁/摇杆/3D 生命感（7 files, +750/−84）、0739993 后端 T7 冒泡 + 动作门 + LRU（7 files, +367/−13）、8509994 p1 审计 pet-v2、5f00ad6 .gitignore+烧录脚本+yinpin 除名。
- N98 死代码：删 web/js/screen_app.js（20.5KB，全仓 0 引用）与 web/css/screen.css（bb5b855）；pet_renderer.classic.js 保留（screen.html 与 face_gaze_audit 引用）。
- 基线实测（本会话直接跑）：pytest **374 passed / 2 skipped**（34.77s）；joystick **8/8**；fw_display_audit **14/14**。
- 并发检查：17:45 后无新外部写入；无并发写者活动。

## 进行中
- N02 补齐：screen_audit / face_gaze / chat_checks（隔离栈）→ 子代理 bg_bffa4542（8888ok/deepseek-v4.1-flash，只测不改）。
- N94 3D 屏幕脸根因+最小修复 → 子代理 worker（8888ok/deepseek-v4.1-flash），只许改 robot_3d.js；主会话浏览器目检验收。

## 卡点
- B-3 舵机总线：死/活未定案（真机窗口首步探针定案，见 SDD §8 R1）。B-4 相机 FB-SIZE 丢帧。B-1/B-2 Wi-Fi。真机项一律标「未验证(B-x)」。
- 8765 正被真实后端占用（勿动）；8094 有静态服务在跑（screen_audit 可用）。

## 下一步
1. 回收两个子代理结果 → N02/N94 勾选提交。
2. N07 弹簧内核（参考原厂 servo.cpp:35-52/124-163 临界阻尼弹簧，非 S 曲线）。
3. N65 注册表 → N71 意图 → 四通路 → N96 操控页减法（N75 前不动 UI）。

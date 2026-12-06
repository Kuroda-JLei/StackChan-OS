# PROGRESS — StackChan-OS（总监维护，全员对齐）

更新：2026-12-06 22:40 · 分支 feat/p4-devtools · HEAD **a0870a0** · 本地领先远端（不 push，等老板明示）

## 当前目标
按 SDD（docs/sdd/2026-12-06-experience-overhaul.md + docs/superpowers/specs/2026-12-06-sdd-0*.md）逐节点推进 V0→V7：收口提交→基线→3D 一致→运动质感→说话控全身+UI 减法→视觉→人格→音频→总验收。效率优先、功能为先；每节点本地 hunk 级提交。

## 已落（2026-12-06）
- N00 收口：工作区 31 文件按主题入库——f1ab62e 固件 W9/渲染+契约+模拟器、1b82321 网页表情锁/摇杆/3D 生命感、0739993 后端 T7 冒泡+动作门+LRU、8509994 p1 审计 pet-v2、5f00ad6 .gitignore+烧录脚本。
- N98 死代码：删 web/js/screen_app.js（20.5KB，0 引用）与 web/css/screen.css（bb5b855）；pet_renderer.classic.js 保留（screen.html + face_gaze_audit 引用）。本轮跨文件引用审计：**web/js、web/css、backend、tools、firmware/main、protocol 共 63 个目标文件零引用数 = 0**，文件级残留已清完。
- N02 基线全绿（eec14a8）：screen_audit 59/59、face_gaze 37/37、chat_checks 45/45、joystick 8/8。
- N94 3D 屏幕脸（d8a22c9）：strokeScale×1.7 + mipmap；8 表情降采样指纹、凑近腮红/爱心/后仰、拉远、横拖跟随全部数值验收。
- N07 弹簧内核（3a79158）：firmware/main/spring.h 半隐式欧拉临界阻尼 + vmax 契约；control/motion 接线。
- N07 DoD + N08（d6f4cf4）：ω_max=240°/s、α_max=4000°/s²；蔫态对齐 SDD-01 §M2（速度×0.5、幅度×0.6）；夜间禁快档。
- N65–N67（723a60b）：protocol/actions.v1.json 单一真源 + tools/gen_action_registry.py 构建期生成 firmware/main/action_registry.h + --check stale 门禁；motion.cpp 手写关键帧表全删。
- N68/N72–N75（a990bbd）：backend/action_registry.py 统一解析器；文本/语音/AI prompt/网页四通路同源；backend/intent_scheduler.py（20 例）。
- **P0 修复批次（a0870a0）**：`chat.js` 的 `await` 落在非 async click 回调里 → 整个 ES 模块解析失败、index.html 唯一入口脚本不执行（**整页白屏**），而 451 项全绿掩盖了它。根因之一是 `node --check x.js` 对 `.js` 会先按 CommonJS、失败后回退探测且**返回 0**（同一字节存成 `.mjs` 立刻报错）。已修并补 `tests/test_web_module_syntax.py`（复制成 .mjs 强制 ES 模块解析 + 入口存在性 + 相对 import 可解析）；`presetCommand` 的 `ws://` 直接 fetch 改按 ttsUrl 同法换算 http(s)；chat_service 落实 N71（单步窗口 max(2×duration,2000)、连续 2 步失败中止回 neutral、offline/observer 立即停不计失败）；PRESETS 去掉第二份逐帧位姿表；ACTION_INTENT 改由注册表派生（补 歪头/伸懒腰/巡视/打个招呼/抬抬头/低低头）；is_action 只让 look/nudge 带参数；语音白名单收敛为 gesture+look:<dir>，空帧不外报好感。

## 测试现状（本会话实测）
- `py -3.12 -m pytest tests/ -q --ignore=tests/p1 -p no:cacheprovider` → **461 passed, 2 skipped**（36.27s）。
- `py -3.12 tools/gen_action_registry.py --check` → **OK**。
- `GET /actions` 实测返回 4 条 frontend_presets 映射 + 12 个动作名。
- 独立 verifier（8888ok/deepseek-v4.1-flash）复验 a0870a0：**进行中**。

## 卡点 / 未验证
- B-3 舵机总线死活未定案；B-4 相机 FB-SIZE 138240≠153600 丢帧；B-1 Wi-Fi NO_MEM。**真机项一律标「未验证（B-x）」，禁写通过。**
- 本机无 C++ 主机编译器：固件靠 `idf.py build` + Python 仿真验证。
- `tests/p1` 浏览器 E2E 需占用 8094（现被静态服务占着），按约束本轮未跑；视觉验收走数值像素断言（本机模型看不了截图）。

## 待办
1. 回收 verifier 复验结论，按其 P 级项继续修。
2. **N96 操控页减法需老板裁决**：删 index.html:61-64 的动作卡片会与已锁定的 Web UI 规范（「动作与表情 drawer」是规范内容）冲突，未擅自删。
3. V4 视觉双通道 / V5 人格四层 + 记忆分层 / V7 收尾总验收。
4. 夜间护机分级卸力、倾听微动作、机载音频（audio_link.cpp 空骨架）、实体屏极简 UI、3D 专注/好奇联动、P8 收尾（error 帧不广播、SDD §13 回写）。

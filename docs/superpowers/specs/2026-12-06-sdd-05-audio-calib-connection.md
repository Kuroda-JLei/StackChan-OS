# SDD-05 册 5：声音·校准·连接·操控（任务 1/6/7/8/9/10/12，真机通路优先波段）

> 版本：2026-12-06 v1（草案，待 A-02 顾问评审 + A-03 老板批准）
> 依据：v7 批准计划「册 5」章节展开；节点映射见 SDD-00 §6 波段 1（N02~N06、N40、N34、N35、N41、N42）、波段 5（N43）、波段 6（N44~N48）。

## 1. 任务 1 舵机仰死+摇杆失效+视图按钮（最高优先，波段 1 最前；节点 N03~N06）

- **joystick 测试适配 W6（N03）**：joystick.test.mjs 末例改三断言适配 W6（拖拽中不动/松手 1s 持有期不动/显式 recenter 后跟随）；chat.js:390 MANUAL_HOLD_MS 与 holdMs=1000 统一常量；不回退 joystick.js 任何 W6 行。F0 实测 7/8，末例 ERR_ASSERTION（notStrictEqual 两边相同 translate3d）即此已知冲突。
- **CENTER_POSE 克制（N04）**：chat.js:149-155/:367-375 进 control/hello 只初始化本地预览不发 cmd；显式回正按钮才发；PROTOCOL 注「初始位姿以设备 state 为准」；cmd 到点保持不弹回（核查 control.cpp 无自动回中）。
- **视图按钮防御（N05）**：showView 分段防御、pushState/popstate 回环排查、pending 中切换一致；用例：快速连切 ×10、pending 切换、?view= 恢复。
- **pitch 标定步骤（N06，真机，波段 1 必做）**：45 拍照、87 应抬头/3 应低头，反则 servo_bus 翻符号（servo_bus.cpp:16 kPitchZero=620 附近）；三点复测。**前置（SDD-00 §7/§8 B-3）：真机窗口首步先做总线探针定案（yaw±25/pitch 70/20/center，每步 2s 采实际值）——总线活才进入本标定；恒定或读失败则维持「硬件级失效（B-3）」预先挂起、不阻塞 N42。**
- 验收：joystick 8/8；切视图不掰头；回正恰好 1 cmd；按钮必响应；真机四向一致不顶死。
- 提交：`test(p1): joystick 对齐 W6` → `fix(web): 不强发回中` → `fix(web): 视图切换防御` → `docs(firmware): pitch 标定步骤`。

## 2. 任务 10 舵机机械零点校准 NVS（节点 N40，提前到波段 1；一级必审契约）

契约新下行 servo_zero 帧 {axis: yaw|pitch|both, action: set_here|reset}：set_here=当前位姿记为 yaw=0/pitch=45 基准；reset=出厂默认；观察者 E_NOT_CONTROLLER；state 回显。
固件：servo_bus zero 改运行时 offset（NVS stackchan，key sz_yaw/sz_pitch，上电加载，缺失用编译默认；500ms 空闲防抖 commit 沿用 volume 模式）；deg_to_raw/raw_to_deg 统一应用；control.cpp 分支持 mtx_ 校验后调 API。入口：快捷卡片「以此刻为正前方/平视」+网页操控页按钮。与任务 1 关系：先判方向符号，校准管零点偏移不管方向。
测试：仿真器镜像；set_here 回读 0/45、reset 恢复、NVS 重启保持、观察者拒收；真机流程。提交：`feat(firmware): 舵机零点校准 NVS`。

## 3. 任务 6 聊天声音 vs 机身音量拆分（节点 N35）

聊天输入框旁：静音/播报开关（voiceEnabled+localStorage）+ 播报音量（voiceVolume）；关=不播放不发起 /voice/tts。操控抽屉（index.html:71 起）改名「机身音量与静音」：设备 volume 帧+config.mute。voice_assistant.py 的 ACTION_INTENT/NEGATION 与 chat_service.py 同源。yinpin：.gitignore 加 `yinpin/*.mp3`（留 .gitkeep）；voice_api LRU 上限 64（mtime 删最旧）；存量 16 个 mp3 不入提交不删除。
测试：LRU 上限、关时无 /voice/tts、过滤一致性；全量+node --check。
提交：`feat(web): 聊天区播报开关与机身音量拆分`、`refactor(voice): 过滤同源`、`chore(tts): yinpin 忽略与 LRU`。

## 4. 任务 7 LED 保持（节点 N34）

契约：emotion 帧不改 rgb_preset_/rgb_user_override_；rgb preset 0..5=常亮保持；follow:true=恢复跟随情绪；触摸/摇晃联动仅 override=false；night_on 覆盖 5、night_off 恢复；关闭态核对。
固件：control.cpp:416-418 删清 override 两行；:1019-1022/:1036-1039 改 if(!rgb_user_override_)；:391-397 解析 follow。前端：「跟随情绪/常亮/关闭」三态（自动发 follow:true）。仿真器镜像。
测试（test_p2_sim.py 5 例）：set rgb 后 emotion 保持；follow 恢复；触摸/摇晃不冲；night 往返；关闭态。全量。
提交：`fix(firmware): emotion/触摸不冲灯色，rgb 三态`。
协调提示：与 N15/N16（HeadPet）同区 hunk，动工前 git status+重读（G3）。

## 5. 任务 8 连接对齐+清理（节点 N41/N42，含工程总验收门槛）

弹窗全项联调（/device/scan、/device/connect、/device/wifi→ack/event 与 caps 一致，无假在线）；screen.html:330-331 恒 set role=observer；git rm screen_app.js+screen.css（提交前再 grep）；memory.db 污染删除重建。R9 前置：caps 补 volume/face_target（control.cpp:226-233）+P4_CONTRACT §4.6 对齐+诊断 dump。
提交：`fix(web): observer 与弹窗对齐`、`chore: 移除孤儿资源`、`fix(firmware): caps 与诊断`、`chore(firmware): 总验收编译烧录`。
**N42 工程门槛（老板口径：阶段工程验收门槛）**：pytest 全量通过（只增不减）；joystick 8/8；screen_audit 59/59（核实真实数）；固件编译 exit 0+烧 COM3；真机浏览器实操全链路无控制台报错；真机四向听话+连续取帧达标（N06/N40/N88 真机项）。

## 6. 任务 12 对话记忆清理与精选（节点 N43）

1. 分类：remember 加 kind——fact（长留）/chatter（TTL 30 天+500 条 LRU）；写入侧规则打分（「我喜欢/我叫/记住」→fact）+可选 LLM 择要（失败降级规则）；
2. 召回防污染：recall_context fact 优先；chatter 不加权好感度；
3. 网页端记忆抽屉：facts/chatter 分页查看、单条删除、一键清空 chatter、好感度条；REST GET /memory/list?kind=、POST /memory/delete {id}、POST /memory/purge {kind: chatter}（契约先写接口表）；
4. 不破坏既有：test_p3_memory_store.py 17 例全保持绿；既有数据迁移默认 kind=fact。
测试：tests/test_p8_memory_curation.py；全量。提交：`feat(memory): 记忆分类精选与网页端管理`。

## 7. 任务 9 机载音频五阶段（节点 N44~N48，脱离电脑能听能说）

现状：audio_link.cpp 空骨架；P3_CONTRACT 帧口径已定（PCM 16kHz/mono/16bit、2KB/帧、64ms、深度 8、三方向 48KB 上限）；ES7210 双麦+参考通道契约预留；MUTE_LOCK=1。
- **9-A0 引脚验证（N44，一级必审，用户在场）**：schematic/万用表核实 ES7210 I2C 地址、I2S BCK/WS/DIN/DOUT、功放使能；更新 board_pins.h 已验证表（铁律：未验证禁写代码）；
- **9-A1 I2S 采集 bring-up（N45）**：capture 方向按帧口径采 PCM，环回自检+丢帧计数；
- **9-A2 功放播放（N46）**：TTS PCM 下行→play 方向→喇叭（验收需用户授权静音窗口）；
- **9-A3 全双工+AEC（N47）**：参考通道接入，播放同时采集不啸叫；
- **9-A4 独立听说串联（N48）**：唤醒（R12b）→ASR→LLM→TTS→机身播放；最终验收「不开电脑网页，站桌上能听能说」。
测试：audio_link 帧口径门禁；真机项标「未验证（B-5/MUTE_LOCK）」。提交按阶段拆。

## 8. T7 收口（节点 N02，本册前置）
传感器冒泡 WIP（backend/chat_service.py +65 等脏文件）hunk 级收口提交；tests/test_p7_sensor_bubble.py 纳入；17 用例绿；不整文件提交、不吞他人 hunk。

## 9. 评审关注点
- 一级必审：N40 servo_zero 契约、N44 音频 9-A0 引脚验证。
- 真机窗口依赖：N06/N40（舵机）、N46（授权静音）、N44~N48（用户在场）。
- 波段 1 收口=工程门槛 N42（§5），全过才进波段 2。
# P3 验收契约（测试先行 · 待开发对齐）

> 状态：**测试先行草稿**。P3 三个后端模块尚未落地，`tests/test_p3_*.py` 用
> `pytest.importorskip` 在模块缺失时跳过；模块一出现即自动激活为硬门禁。
> 若开发落地时认为某处接口需要调整，**先改本文件再改实现**，保持“契约唯一来源”。

模块位置（与 `backend/` 现有结构一致）：

- `backend/ai_brain.py`
- `backend/memory_store.py`
- `backend/voice_pipeline.py`

固件侧 `firmware/main/audio_link.cpp` 由模拟器/串口契约覆盖，不在本文件的 pytest 范围。

## 0. 音频链路统一口径（2026-12-04 总监定稿；取代骨架巡检轮的"建议"写法）

PCM 一律 16kHz / mono / 16bit，**2KB/帧、64ms/帧、深度 8，capture/ref/play 每方向
16KB**（PSRAM 总预算 48KB 硬上限）：

- `push/write_play` 只收恰好一帧（len == 2048）：半帧与超长一律 reject 并 `dropped++`，
  不得拆帧、不得写脏；
- 满时丢弃新写入并计数（绝不越界写、绝不覆盖未读帧）；
- `pop/read_*` 在 cap < 帧长时必须分次返回同一帧的剩余字节（保存续读偏移），
  帧完整消费后才前进游标——静默吞帧即为违规；
- `free()` 同时清零 `dropped_`，stop/start 后 stats 不带旧账；
- `state_` 必须是 atomic（barge-in 与音频任务跨核可见）；环形索引维持单写者 SPSC，
  bring-up 轮 I2S DMA 回调不得引入第二写者；
- `backend/voice_pipeline.py` 的 docstring 与本表、`audio_link.h` 常量三处必须一致，
  以本契约为准。

真机 bring-up 完成前，必须有一次采集/回采/播放三段无脏帧无丢帧的实测记录。

---

## 1. `ai_brain` — 结构化 JSON 回复

```python
async def reply(user_text: str, *, context: list[dict] | None = None,
                timeout: float = 8.0) -> dict: ...
def parse_reply(raw: str) -> dict: ...
```

**`reply` 返回结构化 dict**，必含：

| 键 | 类型 | 约束 |
|---|---|---|
| `text` | `str` | 去空白后非空；长度上限由实现决定但不为空 |
| `emotion` | `str` | ∈ `neutral/happy/surprised/sad/sleepy/dizzy/shy/love/angry/curious/proud/focused`（12 个；`thinking`/`speaking` 由链路驱动，不进 AI 白名单） |
| `action` | `str \| None` | 可选；缺省视为 `None` |

**硬性保证（破坏性边界）**：

1. **永不抛异常**：LLM 超时/报错/返回垃圾时，`reply` 必须回落为合法 dict（安全兜底）。
2. **畸形输出可修复**：JSON 带 Markdown 代码围栏、前后有解释文字、被截断、
   键名大小写/多余字段——`parse_reply` 要么规范化成合法 dict，要么抛 `ValueError`；
   但 `reply` 对外必须仍返回合法 dict。
3. **输入安全**：空串、纯空白、10 万字符、提示注入文本，`reply` 均返回合法 dict 不崩。
4. `emotion` 非法值时归一化为 `neutral`（不把非法值透传给前端）。

**LLM 注入点**（测试用）：模块需暴露可替换的 `llm_generate(prompt) -> str`
（或 `set_llm(fn)`）。测试 monkeypatch 它来模拟超时、垃圾输出、注入。

**灵魂进化补充（2026-12-08，SDD `docs/sdd/2026-12-09-expression-2-sdd.md` §5.2/§5.3）**：

1. `reply` / `reply_stream` 新增关键字参数 `mood: str | None`——调用方把心境引擎翻译好的
   一句自然语言传进来，**只在显式传参时**前置到 prompt；缺省时 prompt 逐字节不变。
2. `include_status=True` 时 `source` 取值扩为 `model` / `fallback` / `partial`：
   - `partial` = 流式首句已经通过 `on_sentence` 播出、之后超时/异常/解析失败——
     **保留已播内容**，绝不整段回落兜底再念一句无关的话（DEC-2 / BE-8 裁决）；
   - `fallback` 仍表示一个字节都没播出去，走兜底话术。
3. 兜底必须可诊断：`fallback_reason` ∈ `llm_timeout` / `missing_api_key` /
   `llm_unreachable` / `llm_error` / `parse_error`；兜底话术按原因选句并轮换，
   **不得连续复读同一句**。
4. 日常陪伴聊天禁用慢速长推理模型：`STACKCHAN_LLM_MODEL` 命中 `thinking`/`reason`/`qwq`/
   `o1|o3|o4|r1` 等标记时回落 `DEFAULT_MODEL` 并告警（否则必超 12s 回合超时）。

---

## 2. `memory_store` — SQLite 记忆 + 好感度

```python
class MemoryStore:
    def __init__(self, db_path: str | os.PathLike): ...
    def remember(self, fact: str, *, tags: list[str] | None = None) -> int: ...
    def recall(self, query: str | None = None, limit: int = 5) -> list[dict]: ...
    def get_affinity(self) -> float: ...
    def add_affinity(self, delta: float) -> float: ...
    def close(self) -> None: ...
```

`recall` 每条至少含 `fact: str`；可选 `tags`、`created_at`。

**硬性保证**：

1. **持久化**：写入后 `close()` 再以同一路径重开，事实与好感度都还在。
2. **好感度夹紧**：累加后始终落在 `[AFFINITY_MIN, AFFINITY_MAX]`（实现可导出常量，
   缺省按 `0..100`）；越界累加不得突破范围。
3. **并发写不损坏**：多线程/多协程并发 `remember` 后，重开 DB 可读且条数正确
   （SQLite `check_same_thread=False` + 锁，或每线程独立连接）。
4. **坏库不静默**：把非 SQLite 文件当 db 打开，必须抛清晰异常，不得悄悄建空库覆盖。
5. **空/超长事实**：空串拒绝（`ValueError`）或忽略；超长事实截断而非崩溃。

---

## 3. `voice_pipeline` — mock 语音与打断边界

```python
class VoicePipeline:
    def __init__(self, *, asr=None, tts=None,
                 on_text=None, on_interrupt=None): ...
    async def feed_audio(self, pcm: bytes) -> None: ...  # 模拟 ES7210 采集 → asr → on_text
    async def feed_text(self, text: str) -> None: ...    # 模拟识别结果直接进入管线
    async def speak(self, text: str) -> None: ...        # 模拟 Edge-TTS 播放（await tts 直到播完/被打断）
    def interrupt(self) -> None: ...                     # 用户插话 / ES7210 AEC barge-in
    @property
    def speaking(self) -> bool: ...
```

**硬性保证**：

1. **打断即停（barge-in）**：`speak` 进行中（`speaking is True`）调用 `interrupt()`，
   当前 TTS 播放任务被取消、`speaking` 变 `False`、`on_interrupt` **恰好触发一次**；
   `speak` 的 await 应正常返回（Cancelled 被内部吞掉），不得把取消异常抛给调用方。
2. **ASR 管道**：`feed_audio(pcm)` 调用 `asr(pcm)`（可为 async），识别出的文本经
   `on_text(text)` 回调；空白识别结果不触发 `on_text`。
3. **静默不误触发**：空串/纯空白 `feed_text` 不产生 `speak`，不触发打断。
4. **连续/极快打断不死锁**：1 秒内多次 `interrupt()` 与 `speak()` 交错，最终状态
   确定（`speaking is False`、不挂起、无未捕获异常）。
5. **超长文本**：10 万字符 `speak` 不崩溃；可截断。
6. **ASR/TTS 异常兜底**：mock 的 asr/tts 抛错时，管线记录错误但不让进程崩，
   `speaking` 回到 `False`。

---

## 4. `voice_assistant` — 语音回合集成层（`app.py` 接线）

> 2026-12-04 巡检补充（测试先行）：开发落地 `backend/voice_assistant.py` 后由
> `app.py` 装配。硬门禁 `tests/test_p3_voice_assistant.py`，模块缺失时整文件 skip。

```python
class VoiceAssistant:
    def __init__(self, *, pipeline, sender, store=None, caps_provider=lambda: set()): ...
    async def drain(self) -> None: ...
    def close(self) -> None: ...
```

**硬性保证**：

1. **回合事件流**：`feed_text` 起一回合 = `ai_brain.reply` → `emotion` 帧下发
   （仅当 `caps` 含 `emotion`）→ `action` 白名单内动作位姿序列（`cmd` 帧）→
   `pipeline.speak(reply.text)` 播放 → 事实落库 + 好感度养成。
2. **action 门禁（两道，2026-12-07 更正）**：① 通道能力门 `voice_assistant.ACTION_WHITELIST` 由注册表派生
   （全部 `type=gesture` 动作名 + `look:<dir>` 方向原语），拦 LLM 幻觉名；② 策略门 `AUTONOMOUS_ACTIONS`
   （`nod`/`tilt`/`greet`/`think`）只在用户明确指令（`ACTION_INTENT`）或 AI 自主陪伴时放行，命中 `NEGATION`
   一律不下发（详见 §6.1-7）。放行动作的位姿必须在 yaw ±123° / pitch 8..60° 执行行程内（机械 3..65°，内缩 5°）。
3. **记忆共振**：本节用户话语中的关键词命中历史事实时，命中的事实必须进入
   `ai_brain.reply` 的 `context`（prompt）；召回失败只降级不得中断回合。
   用整句当 LIKE 查询导致「说一句完整的话永远召回 0 条」视为不达标。

   **实现口径（2026-12-04 总监裁定方案 B）**：把本节话语切成候选关键词——
   先按标点/空白切分，再对中文片段取 2–3 字滑窗——逐个 LIKE 召回并按命中数排序，
   同时**兜底最近 3 条**（无命中也要有上下文），命中与最近合并去重后最多 3 条，
   命中项排在最近项之前。只做「最近 3 条兜底、不做关键词召回」同样视为不达标
   （记忆共振是情绪价值核心，不得退化为时间序）。
4. **落库与好感**：每回合至少落「用户说」与「我回应」两条事实；好感上涨只认
   **有效动作**（白名单内的 action）或非 neutral 情绪——被过滤掉的幻觉动作不得涨好感
   （否则 LLM 瞎编一个动作就能刷好感）；纯兜底回合不涨。
5. **故障兜底**：LLM/asr/设备下发/记忆写任一处抛错，回合仍要完成（兜底文本播报），
   不得让异常冒到 HTTP 层。
6. **空白不触发**：空白文本不产生回合、不下发、不播放。
7. **`app.py` 只做装配**：`POST /voice_text {"text": str}` 返回 `{ok, turn}`；
   `STACKCHAN_VOICE=0` 时返回 503 且不装配（回归环境保持纯净 P0/P2 行为）。

---

## 5. `chat_service` — 文本聊天路径的记忆接入（ChatSession）

> 2026-12-05 补（P2 缺口②）：文本聊天与语音回合共享同一长期记忆库与同一召回口径。

1. **召回口径唯一**：`memory_store` 模块导出 `keywords(text)` 与
   `recall_context(store, text, *, max_items=3)`，即 §4.3 方案 B 的实现
   （标点/空白切分 → 2/3 字滑窗 → LIKE 按命中数排序 + 最近 3 条兜底，合并去重
   ≤3，命中在前）；`voice_assistant` 与 `chat_service` 一律委托，不得各自实现。
2. **注入点**：`context = 会话短期历史(≤3) + 记忆召回(≤3)`——记忆条目排在尾部、
   紧邻当前话语（`ai_brain.reply` 只渲染 context 末 6 条，记忆必须落在窗口内）。
   视觉回合（`vision_reply`）不注入长期记忆。
3. **降级不中断**：召回或落库抛错只降级（空记忆上下文 / 跳过落库记日志），
   聊天回合必须完成。
4. **落库与好感**同 §4.4：每回合落「用户说」「我回应」两条；好感 +0.5 只认
   非 neutral 情绪或**过滤后**的有效 action（`action` 变量非 None，即已经过
   `LABELS` 白名单与 `NEGATION` 过滤），被过滤的幻觉动作不涨好感。
5. **同一存储**：默认路径解析与 `voice_assistant` 一致
   （`STACKCHAN_DATA_DIR` 或 `backend/data/memory.db`），语音与文本共用一库；
   建库失败（坏库等）必须降级为无记忆运行，不得让 WS 聊天崩掉。

---

## 6. `chat_service` — 多步组合动作（文本命令路径）

> 2026-12-05 补（P2 缺口③）：「点点头然后跳个舞」类组合指令的解析与执行口径。
> `MOTIONS` 命令集同步扩到 greet/dance/think/nap/sing（位姿早已存在于 `_move`）。

1. `parse_motions(text)`：先按连接词（然后/接着/随后/再/，/、/；/和）切子句，
   每句按 `MOTIONS` 声明顺序取首个命中，保序保留（用户说两遍就做两遍），
   上限 4 步；`NEGATION` 命中整体返回空（与单步同口径）。
2. `parse_motion` = `parse_motions` 首元素；单步行为与组合落地前完全一致。
3. **执行**：逐步 emit `chat_status(phase=moving, action=该步)` 并顺序 `_move`；
   任一步非 confirmed 立即中止剩余步，`action_status` 取该步状态；失败话术取
   **失败步**的 LABEL（模板与单步相同）；`action` 字段为组合的计划末步。
4. **回复与帧**：组合回复 = 各步 `REPLIES` 顺序拼接；`chat_result` 增加
   `action_steps`（仅组合时非 None，有序动作名列表）；组合时 `action_label`
   为各步 LABEL 以 ` → ` 连接；`source='command'`。
5. **记忆/好感**与单步同口径（§5.4）：组合回合好感只 +0.5 一次，不按步数累加。

### 6.1 2026-12-07 修订（SDD-2026-12-07 §五-1/2/3/4）

6. **动作词不再旁路大模型**：`parse_motions` 只负责提取执行指令；文案与情绪一律由
   `ai_brain` 生成（`source='model'`）。仅当大模型不可用（`source='fallback'`）时
   才回落逐动作话术并标 `source='command'`，保证指令仍然有回应。
7. **AI 自主伴随动作放行**：闲聊里 `ai_brain` 给出的动作同时满足三条才执行——
   `action_registry.is_action` 合法、未命中 `NEGATION`、且属 `AUTONOMOUS_ACTIONS`
   轻量陪伴白名单（`nod`/`tilt`/`greet`/`think`）。大动作（dance/sing/snooze/scan/stretch）
   与方向原语（look/nudge）仍必须用户明确指令。用户明确指令优先，AI 伴随动作不叠加。
7.1 **说话期系统级伴随动作**（2026-12-07）：本轮没有任何动作步（用户没下指令、模型也没选）时，
   由系统在语音播报窗口补一个轻量动作，`nod`/`tilt` 交替不重复——整条栈原本没有
   「说话 → 头部动作」触发器，表现就是「语音在播、头一动不动」。不补的三种情况：设备离线、
   本页非 controller、设备正在回放其它动作（`state.motion` 为 gesture/dance，补了也会被
   固件 `E_BAD_STATE` 拒收）；用户明确否定（`NEGATION`）时不补。该动作不进 `chat_result.action`
   （界面不出回执），失败也不改写回复文案。
8. **先出口再动**：有动作步时先 emit `chat_status(phase=replying, text, emotion)`，
   前端据此立即显示文字并开播语音；动作步随后执行（用户明确指令时与文案生成并行启动）。
   `chat_result` 仍是终态帧：`action_status` 为终值，失败归因仍改写 `text`。
   语音通路同口径：先 `speak` 再下发动作，闲聊的轻量伴随动作同样放行。

---

## 7. `chat_service` — 传感器反向触发聊天（主动冒泡）

> 2026-12-05 补（T7）：设备既有 `touch` / `imu` 事件驱动聊天主动冒泡。纯后端消费，
> **不新增 event name、不改固件**；`tests/PROTOCOL.md` 的 P2 事件表保持原样。

1. **触发映射**（只认既有事件）：
   - `event{name:touch, gesture:Press}` → 摸头；
   - `event{name:touch, gesture:SwipeForward|SwipeBackward}` → 抚摸；
   - `event{name:imu, event:shake}` → 摇晃；
   - `touch/Release`、`power` 及未知组合不触发。
2. **共享冷却**：任意两次主动冒泡间隔 ≥60s（全局一个冷却桶，不按手势分桶）；
   冷却内的命中事件只广播、不再冒泡。判定用单调时钟。
3. **冒泡帧**：后端向所有 WS 客户端（含 observer）广播一条 `chat_result`：
   `id="sensor-<递增序号>"`、`proactive=true`、`source="sensor:<name>"`、
   `text` 为该手势固定话术、`emotion` 为对应表情，**不含 action**（不驱动设备动作），
   也不发 `chat_status`；同时广播 `avatar_sync{phase:"reply", source:"sensor_bubble"}`
   供头像层复用，不改变既有 `chat_result` 字段语义。
4. **不加好感**：主动冒泡只落记忆（tags 含 `主动`），**绝不调用
   `MemoryStore.add_affinity`**——防误触/连续触摸刷好感（§5.4 只约束用户回合）。
5. **事件照常广播**：无论是否命中、是否处于冷却，原始 `event` 帧都先原样广播给
   所有客户端，行为与 P2 完全一致；冒泡是额外的增量帧。
6. **健壮性**：载荷缺字段/类型异常按不触发处理；冒泡或落库抛错只记日志，不得
   影响事件广播、设备链路与聊天链路。

---

## 与 P0/P2 的关系

P3 测试与 P0/P2 独立：`python -m pytest` 在 P3 模块缺失时全 skip，不影响现有
`72 passed / 1 skipped` 基线。模块落地后自动并入同一条 `pytest` 门禁。

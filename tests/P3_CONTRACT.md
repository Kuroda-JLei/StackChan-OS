# P3 验收契约（测试先行 · 待开发对齐）

> 状态：**测试先行草稿**。P3 三个后端模块尚未落地，`tests/test_p3_*.py` 用
> `pytest.importorskip` 在模块缺失时跳过；模块一出现即自动激活为硬门禁。
> 若开发落地时认为某处接口需要调整，**先改本文件再改实现**，保持“契约唯一来源”。

模块位置（与 `backend/` 现有结构一致）：

- `backend/ai_brain.py`
- `backend/memory_store.py`
- `backend/voice_pipeline.py`

固件侧 `firmware/main/audio_link.cpp` 由模拟器/串口契约覆盖，不在本文件的 pytest 范围。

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
| `emotion` | `str` | ∈ `neutral/happy/surprised/sad/sleepy/dizzy` |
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

## 与 P0/P2 的关系

P3 测试与 P0/P2 独立：`python -m pytest` 在 P3 模块缺失时全 skip，不影响现有
`72 passed / 1 skipped` 基线。模块落地后自动并入同一条 `pytest` 门禁。

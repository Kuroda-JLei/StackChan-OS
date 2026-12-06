# -*- coding: utf-8 -*-
"""ai_brain — StackChan 高情商大脑：结构化 JSON 回复 + 永不崩溃兜底。

契约：tests/P3_CONTRACT.md §1（唯一真源；先改契约再改实现）。

输出结构 ``{"text": str, "emotion": str, "action": str|None}``：
- emotion ∈ neutral/happy/surprised/sad/sleepy/dizzy，非法值归一化为 neutral；
- action 为动作注册表规范目标（如 shake_head / look:left）或 None（N68/N72）；
- mood/rgb 联动不在这里做：固件收到 emotion 后按 PROTOCOL §P2 自动联动灯效，
  大脑只负责给出「说什么 + 什么心情 + 要不要做动作」，保持单一真源。

LLM 端点为 OpenAI 兼容中转（默认 https://8888ok.cc/v1），Key 只从本地 .env /
环境变量读取（STACKCHAN_LLM_API_KEY / STACKCHAN_LLM_BASE_URL / STACKCHAN_LLM_MODEL），
绝不入库存明文。任何网络/解析失败都回落为合法结构，reply 对外永不抛异常。

注入点：模块属性 ``llm_generate(prompt) -> str``（sync 或 async 均可），
测试用 monkeypatch 替换它模拟超时 / 垃圾输出 / 服务异常。
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger("ai_brain")

EMOTIONS = ("neutral", "happy", "surprised", "sad", "sleepy", "dizzy")
MAX_INPUT_CHARS = 8000          # 超长输入截断（10 万字符也必须正常返回）
DEFAULT_BASE_URL = "https://8888ok.cc/v1"
DEFAULT_MODEL = "deepseek-v4.1-flash"

# 兜底话术：LLM 不可用时按输入情绪粗选，保证 text 非空、emotion 合法。
_FALLBACKS = (
    ("我在的，随时可以聊。", "neutral"),
    ("嗯，我听到了。", "neutral"),
    ("现在有点安静，要不我们说点什么？", "sleepy"),
)

# ---------- 动作注册表（N65/N68/N72）：protocol/actions.v1.json 是唯一真源 ----------
# prompt 的动作可选行与 parse_reply 的目标映射都从这里生成，禁手抄第二份清单；
# 注册表缺失/损坏时回退内嵌副本（与 JSON 同值，只保留本模块消费的字段），
# backend 绝不因注册表缺失而崩。stale 门禁：tests/test_ai_brain_actions.py。
_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "protocol" / "actions.v1.json"

_EMBEDDED_REGISTRY = {
    "naming_map": {
        "ai_brain_actions": {
            "nod": "nod",
            "shake": "shake_head",
            "left": "look:left",
            "right": "look:right",
            "up": "look:up",
            "down": "look:down",
            "center": "look:center",
            "greet": "greet",
            "dance": "dance",
            "think": "think",
            "nap": "snooze",
            "sing": "sing",
        }
    },
    "actions": [
        {"name": "greet", "label": "打招呼"},
        {"name": "nod", "label": "点头"},
        {"name": "shake_head", "label": "摇头"},
        {"name": "think", "label": "思考"},
        {"name": "sing", "label": "唱歌"},
        {"name": "snooze", "label": "打盹"},
        {"name": "dance", "label": "跳舞"},
        {"name": "look", "label": "看向"},
    ],
}


def _registry_complete(data) -> bool:
    """注册表最小完整性：naming_map.ai_brain_actions 的每个目标名都在 actions 里。"""
    if not isinstance(data, dict):
        return False
    naming = data.get("naming_map")
    actions = data.get("actions")
    if not isinstance(naming, dict) or not isinstance(actions, list):
        return False
    pairs = naming.get("ai_brain_actions")
    if not isinstance(pairs, dict) or not pairs:
        return False
    names = {a.get("name") for a in actions if isinstance(a, dict)}
    for target in pairs.values():
        if not isinstance(target, str) or target.split(":")[0] not in names:
            return False
    return True


def _load_action_registry(path=None) -> dict:
    """读动作注册表；文件缺失/坏 JSON/字段不全一律回退内嵌副本（降级不崩）。

    路径默认取 ``_REGISTRY_PATH``（backend 的上一级 / protocol/）；缺省参数也方便
    测试用 monkeypatch 指到不存在的路径验证回退。
    """
    target = Path(path) if path is not None else _REGISTRY_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:      # 文件缺失 / 编码错 / JSON 损坏
        log.warning("动作注册表不可用（%s），回退内嵌副本: %r", target, exc)
        return _EMBEDDED_REGISTRY
    if not _registry_complete(data):
        log.warning("动作注册表字段不全（%s），回退内嵌副本", target)
        return _EMBEDDED_REGISTRY
    return data


def _ai_brain_action_map(registry: dict) -> dict:
    """naming_map.ai_brain_actions -> 查找表（键归一化为小写，值保留注册表原文）。"""
    pairs = (registry.get("naming_map") or {}).get("ai_brain_actions") or {}
    out = {}
    for key, target in pairs.items():
        norm = str(key).strip().lower()
        if norm and isinstance(target, str) and target.strip():
            out[norm] = target.strip()
    return out


def _action_labels(registry: dict) -> dict:
    return {str(a["name"]): str(a["label"]) for a in registry.get("actions", [])
            if isinstance(a, dict) and a.get("name") and a.get("label")}


def _action_hint(labels: dict, target: str) -> str:
    """注册表规范目标 -> prompt 中文提示；参数型目标（look:<dir>）写成「label:dir」。

    注册表未给方向单独 label，方向名直接用参数键（与映射目标同源，不另造中文）。
    """
    base, _, param = str(target).partition(":")
    label = labels.get(base, base)
    return f"{label}:{param}" if param else label


def _action_options_line(registry: dict) -> str:
    """SYSTEM_PROMPT 的 action 可选行：由 naming_map 键序 + 注册表 label 生成。"""
    pairs = (registry.get("naming_map") or {}).get("ai_brain_actions") or {}
    labels = _action_labels(registry)
    items = "/".join(f"{key}({_action_hint(labels, target)})" for key, target in pairs.items())
    return ("action 可选值（仅用户明确指挥做动作时填写，常规聊天一律 null）："
            + items + " 或 null。")


_ACTION_REGISTRY = _load_action_registry()
_AI_BRAIN_ACTION_MAP = _ai_brain_action_map(_ACTION_REGISTRY)

_PROMPT_HEAD = (
    "你是桌面实体机器人 StackChan 的智能大脑，搭载 M5Stack CoreS3 固件（320×240 表情屏、双轴云台舵机、顶部双侧 LED 灯带、摄像头与触控传感器）。"
    "首要原则——严格区分【正常聊天】与【动作指令】："
    "1) 正常聊天/问答/打招呼/夸赞/情绪交流/要求做表情（例如“你好呀”“今天天气怎么样”“笑一个”“讲个笑话”“我好累”）时："
    "必须直接、自然、聪明地顺着用户的话回答，同时把 \"action\" 设为 null（普通聊天不要擅自附加 greet/nod/up 等舵机动作，情绪通过 text 和 emotion 表达即可）。"
    "2) 只有当用户明确指挥你转动身体或表演动作（例如“点点头”“摇头”“向左转”“抬头看看”“回正”“跳个舞”“唱首歌”“招招手打个招呼”“休息一下”），"
    "且没有“不要/别/算了”等否定时，才在 \"action\" 填入对应动作名；"
    "历史记忆仅作参考，若与当前话题无关不要生硬提起。"
    "回复风格：聪明、机灵、直接、不啰嗦，正常对话 1 句搞定（35字以内）；被明确要求唱歌时可哼唱 2~4 句轻快短歌词并配合 sing 或 dance 动作。"
    '只输出一行合法 JSON，不要任何多余文字或代码围栏：'
    '{"text":"你的回复","emotion":"neutral|happy|surprised|sad|sleepy|dizzy","action":null,"rgb":null}。'
    'emotion 必须贴合你的语气，不要总选 neutral：'
    'happy(打招呼/开心/夸赞/被摸头/笑一个/唱歌跳舞)/'
    'surprised(惊讶/好奇/发现有趣东西/反问)/'
    'sad(委屈/道歉/安慰难过/低电或失败)/'
    'sleepy(晚安/困倦/提醒休息/安静发呆)/'
    'dizzy(晕乎乎/搞怪糊涂/被摇晃)/'
    'neutral(仅用于纯客观平静回答)。'
)

_PROMPT_TAIL = (
    'rgb 可选值：0(关)/1(极光蓝)/2(暖琥珀)/3(鼠尾草绿)/4(赤陶橙)/5(月光白) 或 null；仅在用户明确要求亮灯/闪灯/换颜色时填入对应数字。'
)


def _system_prompt(registry: dict) -> str:
    """组装系统提示：动作可选行由注册表生成（N68），其余文本保持原样。"""
    return _PROMPT_HEAD + _action_options_line(registry) + _PROMPT_TAIL


SYSTEM_PROMPT = _system_prompt(_ACTION_REGISTRY)

#  ---------------------------------------------------------------------------
#  P6 人性化四层（SDD §10）：好感度阶段 · 身体状态快照 · 去客服腔 · 记忆精选
#  只在调用方显式给参数时注入，默认不改变 SYSTEM_PROMPT（既有行为逐字节不变）。
#  ---------------------------------------------------------------------------

# N52 阶段划分（一级必审，顾问裁决数值不动）：陌生 0–29 / 熟悉 30–69 / 亲密 70+。
# 默认初值 20.0（memory_store.AFFINITY_DEFAULT）必须落「陌生」，不得判为未知阶段。
AFFINITY_STAGES = ("陌生", "熟悉", "亲密")
_AFFINITY_STAGE_CUTS = (30.0, 70.0)
_AFFINITY_STAGE_STYLE = (
    "刚认识：害羞、客气、好奇，说话克制，不主动撒娇黏人，也不打听私事。",
    "已经熟了：话痨、俏皮、会接梗，敢轻轻吐槽，偶尔主动找话题。",
    "很亲密：爱撒娇、会主动求摸头求陪，黏人但不肉麻，记得对方说过的小事。",
)
# N52 迟滞（写死）：升级即时；降级需连续 3 轮且低于阈值 5 分，禁止单点跨阈来回跳。
STAGE_DEMOTE_MARGIN = 5.0
STAGE_DEMOTE_TURNS = 3


def affinity_stage(affinity: float) -> str:
    """好感度 → 阶段名（瞬时判定，不含迟滞）。"""
    value = float(affinity)
    for idx, cut in enumerate(_AFFINITY_STAGE_CUTS):
        if value < cut:
            return AFFINITY_STAGES[idx]
    return AFFINITY_STAGES[-1]


def resolve_stage(prev: str | None, affinity: float, streak: int = 0) -> tuple[str, int]:
    """N52 迟滞：升级立即生效，降级要连续 3 轮且低于阈 5 分才算。

    返回 (本轮阶段, 新的连续偏低轮数)；streak 由调用方按会话保存并在每轮回填。
    """
    raw = affinity_stage(affinity)
    if prev not in AFFINITY_STAGES:
        return raw, 0
    up, now = AFFINITY_STAGES.index(raw), AFFINITY_STAGES.index(prev)
    if up > now:
        if up - now > 1:                     # N52「禁止同一轮内风格突变」：升级同样一轮最多一级
            return AFFINITY_STAGES[now + 1], 0
        return raw, 0                       # 升级即时，清计数
    if up == now:
        return prev, 0
    cut = _AFFINITY_STAGE_CUTS[now - 1]      # 当前阶段的下沿阈值
    if float(affinity) >= cut - STAGE_DEMOTE_MARGIN:
        return prev, 0                       # 没跌够 5 分，不开始计数
    streak += 1
    if streak >= STAGE_DEMOTE_TURNS:
        return AFFINITY_STAGES[now - 1], 0   # 只降一级，避免一轮跳两级
    return prev, streak

_SERVICE_TONE_BAN = (
    "禁客服腔：绝不说「请问有什么可以帮您」「随时为您待命」「我还没联网」「作为AI」"
    "「感谢您的提问」这类话；不复述用户提问，不用「首先/其次/总之」列清单。"
    "短句、口语、带感叹词，永远第一人称小生物视角（我/我的脑袋/我的屏幕），"
    "一次只说一两句，不解释自己在执行什么流程。"
)


def _body_line(body: dict | None) -> str:
    """身体状态快照一行：电量、被摸、深夜、朝向。缺项就不写，绝不编造。"""
    if not isinstance(body, dict):
        return ""
    bits: list[str] = []
    battery = body.get("battery")
    if isinstance(battery, (int, float)) and not isinstance(battery, bool):
        if battery < 20:
            bits.append(f"电量只剩 {int(battery)}%（犯蔫，可撒娇讨充电）")
        else:
            bits.append(f"电量 {int(battery)}%")
    if body.get("charging"):
        bits.append("正在充电中")
    period = body.get("period")
    if period == "深夜":
        bits.append("现在是深夜（说话轻、短、犯困）")
    elif period == "清晨":
        bits.append("现在是清晨（刚醒，说话轻一点）")
    elif period == "傍晚":
        bits.append("现在是傍晚（天暗下来了，多陪两句）")
    elif body.get("night"):        # 兼容只给 night 布尔的旧调用（白天不主动噪点）
        bits.append("现在是深夜（说话轻、短、犯困）")
    # N55 衰减窗口（顾问裁决写死）：≤30s「刚刚」、30–300s「刚才」、>300s 不主动提。
    petted = body.get("petted_s")
    if isinstance(petted, (int, float)) and not isinstance(petted, bool):
        if petted <= 30:
            bits.append("刚刚被摸过头（黏人一点）")
        elif petted <= 300:
            bits.append("刚才被摸过头")
    shaken = body.get("shaken_s")
    if isinstance(shaken, (int, float)) and not isinstance(shaken, bool):
        if shaken <= 30:
            bits.append("刚刚被晃过（还有点晕）")
        elif shaken <= 300:
            bits.append("刚才被晃过")
    yaw, pitch = body.get("yaw"), body.get("pitch")
    if isinstance(yaw, (int, float)) and isinstance(pitch, (int, float)):
        where = "正前方" if abs(yaw) < 8 else ("偏左" if yaw > 0 else "偏右")
        tilt = "平视" if 40 <= pitch <= 55 else ("仰头" if pitch > 55 else "低头")
        bits.append(f"现在头朝{where}、{tilt}")
    emo = body.get("emotion")
    if isinstance(emo, str) and emo and emo != "neutral":
        bits.append(f"当前表情 {emo}")
    return ("我的此刻状态：" + "，".join(bits) + "。") if bits else ""


def persona_block(affinity: float | None = None, body: dict | None = None,
                  stage: str | None = None) -> str:
    """人格块：去客服腔（恒有）+ 好感度阶段 + 身体快照。

    stage 由调用方按 N52 迟滞算好传入（chat_service 每会话保存上一轮阶段）；
    不传就按 affinity 瞬时判定。两者都没有时不出现阶段行。
    """
    parts = [_SERVICE_TONE_BAN]
    numeric = isinstance(affinity, (int, float)) and not isinstance(affinity, bool)
    name = stage if stage in AFFINITY_STAGES else (affinity_stage(affinity) if numeric else None)
    if name:
        shown = f"（好感 {float(affinity):.0f}/100）" if numeric else ""
        parts.append(f"当前关系阶段【{name}】{shown}：{_AFFINITY_STAGE_STYLE[AFFINITY_STAGES.index(name)]}")
    line = _body_line(body)
    if line:
        parts.append(line)
    return chr(10).join(parts)

_ENV_KEYS = ("STACKCHAN_LLM_API_KEY", "STACKCHAN_LLM_BASE_URL", "STACKCHAN_LLM_MODEL",
             "STACKCHAN_LLM_TIMEOUT")


def _load_dotenv() -> None:
    """读取本地 .env（backend/.env 与仓库根 .env），只补齐尚未设置的环境变量。"""
    for candidate in (Path(__file__).with_name(".env"),
                      Path(__file__).parents[1] / ".env"):
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key in _ENV_KEYS and key not in os.environ and value:
                os.environ[key] = value


def parse_reply(raw: str) -> dict:
    """把 LLM 原始输出规范化为契约结构。

    容忍 Markdown 围栏、前后解释文字、键名大小写、多余字段；
    无法得到合法对象时抛 ``ValueError``（调用方 reply 负责兜底）。
    """
    if not isinstance(raw, str):
        raise ValueError("LLM 输出不是字符串")
    s = raw.strip()
    s = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", s).strip()  # 去代码围栏
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("输出中没有 JSON 对象")
    try:
        obj = json.loads(s[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败: {exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError("JSON 不是对象")

    lowered = {str(k).lower(): v for k, v in obj.items()}
    text = str(lowered.get("text", "")).strip()
    if not text:
        raise ValueError("text 为空")
    emotion = str(lowered.get("emotion", "")).strip().lower()
    if emotion not in EMOTIONS:
        emotion = "neutral"      # 非法情绪不透传，归一化
    # N72：模型给的 action 一律经注册表 naming_map 解析为规范目标（shake→shake_head、
    # left→look:left）；不在映射表的一律丢成 None——含模型直接吐规范名或臆造名，
    # 禁止透传幻觉动作；非字符串（null/数字/对象）同样 None。
    action = lowered.get("action")
    if isinstance(action, str):
        action = _AI_BRAIN_ACTION_MAP.get(action.strip().lower())
    else:
        action = None
    rgb_raw = lowered.get("rgb")
    rgb = None
    if isinstance(rgb_raw, (int, float)) and not isinstance(rgb_raw, bool):
        rgb = max(0, min(5, int(rgb_raw)))
    out = {"text": text, "emotion": emotion, "action": action}
    if rgb is not None:
        out["rgb"] = rgb
    return out


def _call_chat_completions(messages: list[dict], *, max_tokens: int = 450, temperature: float = 0.6) -> str:
    _load_dotenv()
    api_key = os.environ.get("STACKCHAN_LLM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("未配置 STACKCHAN_LLM_API_KEY（本地 .env），大脑离线兜底")
    base = os.environ.get("STACKCHAN_LLM_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get("STACKCHAN_LLM_MODEL", DEFAULT_MODEL)
    timeout = float(os.environ.get("STACKCHAN_LLM_TIMEOUT", "20"))
    body = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (https 中转端点)
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"LLM 端点异常: {exc}") from exc
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"LLM 响应缺少 choices[0].message.content: {payload!r:.200}") from exc
    if not isinstance(content, str):
        raise RuntimeError("LLM content 不是字符串")
    return content


def llm_generate(prompt: str) -> str:
    """默认 LLM 调用：stdlib urllib POST chat/completions。

    可被整体替换（测试注入点）。网络/配置错误向上抛出，由 reply 兜底。
    """
    return _call_chat_completions([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ])


# 默认实现的身份锚：vision_reply 用它区分「默认多模态路径」与「注入实现」。
# 旧写法 `gen is llm_generate` 在 monkeypatch 后恒为真（两边同一对象），else 分支永不可达。
_DEFAULT_LLM_GENERATE = llm_generate


def _llm_generate_vision(question: str, image_jpeg: bytes,
                        sys_prompt: str = SYSTEM_PROMPT) -> str:
    b64 = base64.b64encode(image_jpeg[:72 * 1024]).decode("ascii")
    return _call_chat_completions([
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": [
            {"type": "text", "text": f"[摄像头实时画面] 用户问：{question}"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]},
    ])


async def vision_reply(question: str, *, image_jpeg: bytes | None = None,
                       timeout: float = 12.0, affinity: float | None = None,
                       body: dict | None = None, stage: str | None = None) -> dict:
    """VLM 看图问答：把最新摄像头帧交给多模态端点，返回与 reply 同构结构。

    降级承诺（契约 §1 同源）：无图、未配置 Key、超时、服务异常——一律回落为
    合法 dict（text 说明看不到），永不抛异常，emotion 恒合法。
    调用纪律与 reply 完全一致：每分支恰好一次，同步实现整体进线程池。
    """
    if not image_jpeg:
        return {"text": "我现在看不到画面，等摄像头连上再问我一次。",
                "emotion": "neutral", "action": None}
    q = _normalize_user_text(question) or "描述一下你现在看到的东西"
    # N56：人格块/身体快照同样在视觉回合聚合；缺参时提示词逐字节不变。
    sys_prompt = SYSTEM_PROMPT
    if affinity is not None or body or stage:
        block = persona_block(affinity, body, stage)
        if block:
            sys_prompt = block + chr(10) + chr(10) + SYSTEM_PROMPT
    gen = globals().get("llm_generate", llm_generate)
    try:
        if gen is _DEFAULT_LLM_GENERATE:      # 默认实现：多模态消息体
            raw = await asyncio.wait_for(asyncio.to_thread(_llm_generate_vision, q, image_jpeg, sys_prompt), timeout=timeout)
        else:                                  # 注入实现（测试/自定义）：纯文本 prompt
            prompt = _vision_prompt(q, image_jpeg, sys_prompt)
            if inspect.iscoroutinefunction(gen):
                raw = await asyncio.wait_for(gen(prompt), timeout=timeout)
            else:
                raw = await asyncio.wait_for(asyncio.to_thread(gen, prompt), timeout=timeout)
                if inspect.isawaitable(raw):
                    raw = await asyncio.wait_for(raw, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - 兜底承诺同 reply
        log.warning("VLM 生成失败，使用降级回复: %r", exc)
        return {"text": "图像分析暂时不可用，稍后再试试。",
                "emotion": "neutral", "action": None}
    try:
        return parse_reply(raw)
    except ValueError as exc:
        log.warning("VLM 输出无法解析: %s", exc)
        return {"text": "我看到了一些东西，但没太看懂。",
                "emotion": "surprised", "action": None}


def _vision_prompt(question: str, image_jpeg: bytes, sys_prompt: str = SYSTEM_PROMPT) -> str:
    """图像编成 data URL 拼进 prompt；截断防中转超时（72KB 原图上限，
    base64 约 96KB），更大的帧宁可在视觉侧降级也不拖死回合。"""
    b64 = base64.b64encode(image_jpeg[:72 * 1024]).decode("ascii")
    nl = chr(10)
    return (sys_prompt + nl + nl + "[观察任务] 用户问题：" + question +
            nl + "[图像] data:image/jpeg;base64," + b64)


def _fallback() -> dict:
    import random
    text, emotion = random.choice(_FALLBACKS)
    return {"text": text, "emotion": emotion, "action": None}


def _normalize_user_text(user_text: str) -> str:
    if not isinstance(user_text, str):
        return ""
    return user_text.strip()[:MAX_INPUT_CHARS]


async def reply(user_text: str, *, context: list[dict] | None = None,
                timeout: float = 12.0, include_status: bool = False,
                affinity: float | None = None, body: dict | None = None,
                stage: str | None = None) -> dict:
    """生成一次高情商回复；**任何**内部失败都回落为合法结构，永不抛异常。

    :param user_text: 用户话语（ASR 文本；空/超长/注入文本均安全）。
    :param context: 可选的历史消息 [{"role","content"}...]，拼进 prompt。
    :param timeout: LLM 总超时（秒）；超时即兜底。
    """
    safe_text = _normalize_user_text(user_text)
    prompt = safe_text or "（用户没有说话，安静地打个招呼吧）"
    if context:
        recent = [c for c in context if isinstance(c, dict) and c.get("content")]
        if recent:
            history = "\n".join(
                f"{'用户' if c.get('role') == 'user' else '你'}: {str(c['content'])[:120]}"
                for c in recent[-6:])
            prompt = f"最近对话：\n{history}\n\n用户现在说：{prompt}"

    # P6：人格块只在此二者出现时注入，默认不改变既有提示词（逐字节等价）。
    if affinity is not None or body or stage:
        block = persona_block(affinity, body, stage)
        if block:
            prompt = block + chr(10) + chr(10) + prompt

    # 动态取模块属性，保证测试 monkeypatch llm_generate 生效。
    # 调用纪律（巡检 F3）：每个分支恰好调用一次；同步实现必须整体进线程池，
    # 绝不在事件循环线程上先执行一遍（阻塞 + 双调用都是缺陷）。
    gen = globals().get("llm_generate", llm_generate)
    try:
        if inspect.iscoroutinefunction(gen):
            raw = await asyncio.wait_for(gen(prompt), timeout=timeout)
        else:
            raw = await asyncio.wait_for(asyncio.to_thread(gen, prompt), timeout=timeout)
            if inspect.isawaitable(raw):   # 同步函数返回 awaitable 的兜底支
                raw = await asyncio.wait_for(raw, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - 兜底承诺：任何异常都不外抛
        log.warning("LLM 生成失败，使用兜底回复: %s", type(exc).__name__)
        result = _fallback()
        return {**result, "source": "fallback"} if include_status else result

    try:
        result = parse_reply(raw)
        return {**result, "source": "model"} if include_status else result
    except ValueError as exc:
        log.warning("LLM 输出无法解析: %s", type(exc).__name__)
        result = _fallback()
        return {**result, "source": "fallback"} if include_status else result

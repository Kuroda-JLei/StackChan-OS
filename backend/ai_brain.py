# -*- coding: utf-8 -*-
"""ai_brain — StackChan 高情商大脑：结构化 JSON 回复 + 永不崩溃兜底。

契约：tests/P3_CONTRACT.md §1（唯一真源；先改契约再改实现）。

输出结构 ``{"text": str, "emotion": str, "action": str|None}``：
- emotion ∈ neutral/happy/surprised/sad/sleepy/dizzy，非法值归一化为 neutral；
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

SYSTEM_PROMPT = (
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
    'action 可选值（仅用户明确指挥做动作时填写，常规聊天一律 null）：nod(点头)/shake(摇头)/left(左看)/right(右看)/up(抬头)/down(低头)/center(回正)/greet(打招呼)/dance(跳舞)/think(思考)/nap(休息)/sing(唱歌摇头) 或 null。'
    'rgb 可选值：0(关)/1(极光蓝)/2(暖琥珀)/3(鼠尾草绿)/4(赤陶橙)/5(月光白) 或 null；仅在用户明确要求亮灯/闪灯/换颜色时填入对应数字。'
)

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
    action = lowered.get("action")
    if action is not None:
        action = str(action).strip() or None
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


def _llm_generate_vision(question: str, image_jpeg: bytes) -> str:
    b64 = base64.b64encode(image_jpeg[:72 * 1024]).decode("ascii")
    return _call_chat_completions([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": [
            {"type": "text", "text": f"[摄像头实时画面] 用户问：{question}"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]},
    ])


async def vision_reply(question: str, *, image_jpeg: bytes | None = None,
                       timeout: float = 12.0) -> dict:
    """VLM 看图问答：把最新摄像头帧交给多模态端点，返回与 reply 同构结构。

    降级承诺（契约 §1 同源）：无图、未配置 Key、超时、服务异常——一律回落为
    合法 dict（text 说明看不到），永不抛异常，emotion 恒合法。
    调用纪律与 reply 完全一致：每分支恰好一次，同步实现整体进线程池。
    """
    if not image_jpeg:
        return {"text": "我现在看不到画面，等摄像头连上再问我一次。",
                "emotion": "neutral", "action": None}
    q = _normalize_user_text(question) or "描述一下你现在看到的东西"
    gen = globals().get("llm_generate", llm_generate)
    try:
        if gen is llm_generate:
            raw = await asyncio.wait_for(asyncio.to_thread(_llm_generate_vision, q, image_jpeg), timeout=timeout)
        else:
            prompt = _vision_prompt(q, image_jpeg)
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


def _vision_prompt(question: str, image_jpeg: bytes) -> str:
    """图像编成 data URL 拼进 prompt；截断防中转超时（72KB 原图上限，
    base64 约 96KB），更大的帧宁可在视觉侧降级也不拖死回合。"""
    b64 = base64.b64encode(image_jpeg[:72 * 1024]).decode("ascii")
    nl = chr(10)
    return (SYSTEM_PROMPT + nl + nl + "[观察任务] 用户问题：" + question +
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
                timeout: float = 12.0, include_status: bool = False) -> dict:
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

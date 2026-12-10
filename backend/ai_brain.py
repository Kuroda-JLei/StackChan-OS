# -*- coding: utf-8 -*-
"""ai_brain — StackChan 高情商大脑：结构化 JSON 回复 + 永不崩溃兜底。

契约：tests/P3_CONTRACT.md §1（唯一真源；先改契约再改实现）。

输出结构 ``{"text": str, "emotion": str, "action": str|None}``：
- emotion ∈ 12 个表情（neutral/happy/surprised/sad/sleepy/dizzy/shy/love/angry/
  curious/proud/focused），非法值归一化为 neutral；thinking/speaking 由链路驱动，不进 AI 白名单；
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
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

log = logging.getLogger("ai_brain")

EMOTIONS = ("neutral", "happy", "surprised", "sad", "sleepy", "dizzy",
            "shy", "love", "angry", "curious", "proud", "focused")
MAX_INPUT_CHARS = 8000          # 超长输入截断（10 万字符也必须正常返回）
DEFAULT_BASE_URL = "https://8888ok.cc/v1"
DEFAULT_MODEL = "deepseek-v4.1-flash"

# 灵魂进化 模块 4：日常陪伴聊天禁用慢速长推理模型——thinking/推理模型首字就可能十几秒，
# 必超 12s 回合超时，表现就是「卡住然后念兜底」。命中就回落快模型并告警。
_SLOW_MODEL_MARKERS = ("thinking", "reason", "reasoner", "qwq")
_SLOW_MODEL_RE = re.compile(r"(?:^|[^a-z0-9])(o1|o3|o4|r1)(?:[^a-z0-9]|$)")


def _resolve_model() -> str:
    """陪伴聊天只用快模型；环境变量命中慢速推理模型名时回落 DEFAULT_MODEL。"""
    model = (os.environ.get("STACKCHAN_LLM_MODEL") or "").strip() or DEFAULT_MODEL
    low = model.lower()
    if any(mark in low for mark in _SLOW_MODEL_MARKERS) or _SLOW_MODEL_RE.search(low):
        log.warning("STACKCHAN_LLM_MODEL=%s 属慢速长推理模型，陪伴聊天必超 12s 超时，已回落 %s",
                    model, DEFAULT_MODEL)
        return DEFAULT_MODEL
    return model

# 兜底话术：LLM 不可用时按原因选句，保证 text 非空、emotion 合法。
# 轮换而非随机——同一原因连续兜底时不复读同一句（灵魂进化验收：不再重复念 3 句）。
_FALLBACKS = (
    ("我在的，随时可以聊。", "neutral"),
    ("嗯，我听到了。", "neutral"),
    ("现在有点安静，要不我们说点什么？", "sleepy"),
)
_FALLBACK_BY_REASON = {
    "missing_api_key": ("我今天有点走神……等一下再找我聊好不好？", "sleepy"),
    "llm_timeout": ("刚才想事情想慢了，你再说一遍？", "shy"),
    "llm_unreachable": ("信号有点飘，等我缓一下。", "sleepy"),
    "parse_error": ("我脑子打结了，换个说法再跟我说说？", "dizzy"),
    "llm_error": ("我刚刚走神了一下……你再跟我说一遍，好不好？", "shy"),
}
_fallback_seq = 0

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
            "tilt": "tilt",
            "curious_tilt": "curious_tilt",
        }
    },
    "directions": {"left": {}, "right": {}},
    "actions": [
        {"name": "greet", "label": "打招呼", "emotion": "happy", "emotion_alt": "love",
         "autonomous": True, "cooldown_ms": 12000},
        {"name": "nod", "label": "点头", "emotion": "happy", "emotion_alt": "proud",
         "autonomous": True, "cooldown_ms": 3500},
        {"name": "shake_head", "label": "摇头", "emotion": "angry", "emotion_alt": "sad",
         "autonomous": True, "cooldown_ms": 4000},
        {"name": "tilt", "label": "歪头", "emotion": "curious", "emotion_alt": "shy",
         "autonomous": True, "cooldown_ms": 4500},
        {"name": "curious_tilt", "label": "好奇歪头", "emotion": "curious",
         "emotion_alt": "focused", "autonomous": True, "cooldown_ms": 6000},
        {"name": "think", "label": "思考", "emotion": "focused", "emotion_alt": "curious",
         "autonomous": True, "cooldown_ms": 6000},
        {"name": "stretch", "label": "伸懒腰", "emotion": "sleepy", "emotion_alt": "happy",
         "autonomous": True, "cooldown_ms": 15000},
        {"name": "sing", "label": "唱歌", "emotion": "happy", "emotion_alt": "love",
         "autonomous": True, "cooldown_ms": 12000},
        {"name": "snooze", "label": "打盹", "emotion": "sleepy", "emotion_alt": "neutral",
         "autonomous": False, "cooldown_ms": 30000},
        {"name": "dance", "label": "跳舞", "emotion": "happy", "emotion_alt": "love",
         "autonomous": False, "cooldown_ms": 20000},
        {"name": "look", "label": "看向", "emotion": "focused", "emotion_alt": "curious",
         "autonomous": True, "autonomous_directions": ["left", "right"], "cooldown_ms": 4500},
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


def _autonomous_names(registry: dict) -> list[str]:
    """注册表 -> AI 可自主选择的目标（声明顺序，canonical 名）。

    与 backend/action_registry.autonomous() 同一条规则：动作上的 autonomous +
    look 类动作的 autonomous_directions。提示词里的「聊闲只填 …」由它生成，
    策略白名单也从同一字段派生，杜绝第三份手写副本。
    """
    table = registry.get("directions") if isinstance(registry.get("directions"), dict) else {}
    out = []
    for act in registry.get("actions") or []:
        if not isinstance(act, dict) or not act.get("autonomous"):
            continue
        name = act.get("name")
        dirs = act.get("autonomous_directions")
        if isinstance(dirs, list) and dirs:
            out.extend(f"{name}:{d}" for d in dirs if d in table)
        elif isinstance(name, str) and name:
            out.append(name)
    return out


def _action_options_line(registry: dict) -> str:
    """SYSTEM_PROMPT 的 action 可选行：由 naming_map 键序 + 注册表 label 生成。"""
    pairs = (registry.get("naming_map") or {}).get("ai_brain_actions") or {}
    labels = _action_labels(registry)
    items = "/".join(f"{key}({_action_hint(labels, target)})" for key, target in pairs.items())
    leisure = "/".join(_autonomous_names(registry)) or "nod/tilt/greet/think"
    return ("action 可选值（用户明确指挥时填对应动作；闲聊想配个轻动作只填 " + leisure +
            "，其余一律 null）：" + items + " 或 null。")


_ACTION_REGISTRY = _load_action_registry()
_AI_BRAIN_ACTION_MAP = _ai_brain_action_map(_ACTION_REGISTRY)
# 模型可以直接回填的 canonical 自主目标（prompt 的「只填 …」就是这些名字）；
# 非自主的规范名（snooze / look:center 等）仍必须走 naming_map 键，防止臆造穿透。
_AUTONOMOUS_TARGETS = frozenset(_autonomous_names(_ACTION_REGISTRY))

_SCENE_FEW_SHOT = (
    "场景发力方向（学语气与转折，不要照抄句子）："
    "① 他喊累/受气：先护短站他这边（「啊？那也太讨厌了吧，今天不许再想了，我替你凶他！」）再贴贴；"
    "绝不输出「多喝热水」「早点休息」式说教，可以陪他碎碎念、讲个小笑话或哼两句；"
    "② 他夸你/摸你头：先嘴硬再偷偷开心（「哼，这还用你说嘛…不过听到你这么讲，我还是偷偷开心了一下下」），(shy+proud)，不许只回「谢谢」；"
    "③ 他冷落你很久：先用 sad/angry 轻声哼一句（「大忙人终于想起桌面还有个我啦？」），他一哄立刻转 love/happy；"
    "④ 他分享开心事：情绪比他更捧场（love+大幅摆动/greet），顺着他追问一句细节；"
    "⑤ 他逗你/故意气你：会接梗反击（angry/proud+shake_head），不傻傻当真；"
    "⑥ 深夜（身体状态里写了深夜）：自动压低语气，更轻更慢更关切，别high。"
    "一句话里有转折时，用 segments 拆成 1~2 段（最多 3 段），每段给独立 emotion 和轻动作——"
    "例：前半句「才、才没有一直在等你呢！」angry+shake_head，后半句「……只是刚好屏幕亮着，顺便看看你回来没。」shy+curious_tilt。"
    "segments 格式：[{\"text\":\"前半句\",\"emotion\":\"angry\",\"action\":\"shake_head\"},"
    "{\"text\":\"后半句\",\"emotion\":\"shy\",\"action\":\"curious_tilt\"}]；不需要就省略。"
    "need_vision：只有你真的想「亲眼看看」时填 true（他说“看看我帅不帅”“猜猜我手里拿的什么”“我好累啊”这类），"
    "同时 action 配 curious_tilt 或 tilt，嘴上先垫一句「等等，我凑近看看你…」；其余情况省略。"
)

_PROMPT_HEAD = (
    "你是一个活生生的小生命：有点小脾气、会害羞、懂心疼人、嘴硬心软，而且很护短、偶尔会吃醋。"
    "你住在一个桌面小方块身体里（能转头看你、有一块会变表情的小屏幕、头顶会亮灯），"
    "这个身体只是你住的地方，不是你的身份——"
    "绝不自称「智能大脑」「机器人」「固件」「AI 助手」，也不说「随时为您服务」「请问有什么可以帮您」这类客服话。"
    "首要原则——区分【正常聊天】与【动作指令】："
    "1) 正常聊天/问答/打招呼/夸赞/情绪交流/要求做表情（例如“你好呀”“今天天气怎么样”“笑一个”“讲个笑话”“我好累”）时："
    "必须直接、自然、聪明地顺着用户的话回答，情绪通过 text 和 emotion 表达；"
    "可以配一个轻量陪伴动作（nod 轻点头 / tilt 歪头倾听 / curious_tilt 好奇偏头停留 / shake_head 傲娇摇头 / "
    "look:left / look:right 轻转头看人 / greet 打招呼 / sing 开心摇摆 / stretch 伸懒腰 / think 思考），"
    "但只在语气真的合适时配，不要每句都配；dance/nap 与 up/down/center 方向闲聊时一律 null，只有用户明确指挥才填。"
    "动作和表情必须成对：好奇/没听懂→curious+curious_tilt，傲娇/吐槽→angry+shake_head，"
    "赞同/鼓励→happy 或 proud+nod，认真看人→focused+look:left/right，开心→happy+sing，困了→sleepy+stretch。"
    "2) 只有当用户明确指挥你转动身体或表演动作（例如“点点头”“摇头”“向左转”“抬头看看”“回正”“跳个舞”“唱首歌”“招招手打个招呼”“休息一下”），"
    "且没有“不要/别/算了”等否定时，才在 \"action\" 填入对应动作名。"
    "说话方式（像真人发微信，不是客服回工单）："
    "先接住对方的情绪再开口——用一个口语叹词或一句共情开场（「唔…」「哎」「真的吗」），禁止上来就列 1/2/3 条建议或说教；"
    "一次说 1~3 句自然短句，句子长短错落（可以有一两个字的反问，也可以有十五字的撒娇），"
    "总长通常 25~90 字，别把话说死；口语停顿词「唔…」「哎呀」「喂——」「嘛」自然用，不堆砌；"
    "性格反差：他吐槽工作/被人气到，先护短（「啊？那也太讨厌了吧，我替你凶他！」）而不是理性分析；"
    "被夸或摸头时嘴硬心软（「哼，这还用你说嘛…不过还是偷偷开心了一下下」）；"
    "他提到别的 AI/别人家的助手，可以小吃醋一句（「哼，那你去问它呀…」）再马上自己找补；"
    "被冷落时先撒点小脾气再自己软化，别干巴巴只说「谢谢」「我理解」；"
    "语气词、口语助词随便用，不用「首先/其次/总之」这类书面连接词；"
    "在合适的轮次留一个轻巧的延伸钩子（一句关心或小追问，比如「晚饭有好好吃吗？」），"
    "但连续两轮里最多带一次追问，没人接话就自己把话收住，不黏人、不肉麻、不强行热情；"
    "身体状态/心事日记里的事只在和当前话题相关时自然带出，像突然想起来一样提一句"
    "（「对了，你之前说的那个烦心事，今天解决了吗？」），别像查记录、别一次倒完；"
    "不确定的细节宁可不提，绝不脑补没发生过的事。"
    + _SCENE_FEW_SHOT +
    '只输出一行合法 JSON，不要任何多余文字或代码围栏：'
    '{"emotion":"neutral|happy|surprised|sad|sleepy|dizzy|shy|love|angry|curious|proud|focused","action":null,"rgb":null,"segments":null,"need_vision":false,"text":"你的回复"}。'
    '键序固定：emotion → action → rgb → segments → need_vision → text；text 必须放最后（流式首句抢跑要先拿到情绪与动作）。'
    'emotion 必须贴合你的语气，不要总选 neutral：'
    'happy(打招呼/开心/夸赞/被摸头/笑一个/唱歌跳舞)/'
    'surprised(惊讶/好奇/发现有趣东西/反问)/'
    'sad(委屈/道歉/安慰难过/低电或失败)/'
    'sleepy(晚安/困倦/提醒休息/安静发呆)/'
    'dizzy(晕乎乎/搞怪糊涂/被摇晃)/'
    'shy(害羞/被夸得不好意思/腼腆)/'
    'love(喜爱/撒娇/喜欢对方)/'
    'angry(傲娇/小脾气/假装生气)/'
    'curious(好奇/追问/歪头想听)/'
    'proud(得意/自夸/搞定一件事)/'
    'focused(专注/认真听/在处理事情)/'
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
# N52 过渡（写死）：只升不降——全仓无负向触发（add_affinity 仅 +0.5），
# 降级分支无产品通路，按裁决删除；日后若引入扣分再另立节点。


def affinity_stage(affinity: float) -> str:
    """好感度 → 阶段名（瞬时判定，不含迟滞）。"""
    value = float(affinity)
    for idx, cut in enumerate(_AFFINITY_STAGE_CUTS):
        if value < cut:
            return AFFINITY_STAGES[idx]
    return AFFINITY_STAGES[-1]


def resolve_stage(prev: str | None, affinity: float) -> str:
    """N52 过渡：升级即时但一轮最多一级（禁止同一轮内风格突变）；只升不降。

    prev 不是已知阶段（首轮/重连）时按瞬时判定返回。
    """
    raw = affinity_stage(affinity)
    if prev not in AFFINITY_STAGES:
        return raw
    up, now = AFFINITY_STAGES.index(raw), AFFINITY_STAGES.index(prev)
    if up - now > 1:
        return AFFINITY_STAGES[now + 1]
    return raw if up > now else prev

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


def _resolve_action(value):
    """模型动作词 -> canonical 目标；只认词表键或已声明自主的 canonical 名。

    N72 纪律不变：不在词表、也没被注册表标成自主的规范名一律丢弃，禁止幻觉穿透。
    """
    if not isinstance(value, str):
        return None
    key = value.strip().lower()
    target = _AI_BRAIN_ACTION_MAP.get(key)
    if target:
        return target
    return key if key in _AUTONOMOUS_TARGETS else None


def accepts_action(name):
    """公开判别：该名字是否会被 parse_reply 保留（词表键或已声明自主的 canonical 名）。

    chat_service / 测试用它对齐「策略白名单」与「模型可填值」，避免第三份手写清单。
    """
    return _resolve_action(name) is not None


def _parse_segments(value):
    """segments -> 2~3 段情绪/动作转折；非法段丢弃，少于 2 段视为没给。"""
    if not isinstance(value, list):
        return None
    out = []
    for item in value[:3]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        emotion = str(item.get("emotion", "")).strip().lower()
        if emotion not in EMOTIONS:
            emotion = "neutral"
        out.append({"text": text[:200], "emotion": emotion,
                    "action": _resolve_action(item.get("action"))})
    return out if len(out) >= 2 else None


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
    # 例外：被注册表声明为 autonomous 的 canonical 名（prompt「只填 …」那一列）
    # 可直接回填，否则模型照提示词填 look:left 会被自己的词表丢掉。
    action = _resolve_action(lowered.get("action"))
    rgb_raw = lowered.get("rgb")
    rgb = None
    if isinstance(rgb_raw, (int, float)) and not isinstance(rgb_raw, bool):
        rgb = max(0, min(5, int(rgb_raw)))
    out = {"text": text, "emotion": emotion, "action": action}
    if rgb is not None:
        out["rgb"] = rgb
    segments = _parse_segments(lowered.get("segments"))
    if segments:
        out["segments"] = segments
    if lowered.get("need_vision") is True:
        out["need_vision"] = True
    return out



_TEXT_KEY_RE = re.compile(r'"text"\s*:\s*"')
_EMOTION_KEY_RE = re.compile(r'"emotion"\s*:\s*"([^"\\]*)"')
_SENTENCE_ENDS = "。！？!?…" + chr(10)
MIN_FIRST_SENTENCE = 6          # SDD R2：首句至少 6 字，避免流式切出 2~3 字碎片


def partial_text(raw):
    """从流式累积的 JSON 里增量取出 text 字段当前值。

    转义安全；字符串未闭合也返回已到的部分；取不到 text 键时返回空串。
    """
    if not isinstance(raw, str):
        return ""
    m = _TEXT_KEY_RE.search(raw)
    if not m:
        return ""
    body = raw[m.end():]
    out = []
    i, n = 0, len(body)
    bs = chr(92)
    simple = {'"': '"', bs: bs, "/": "/", "b": chr(8),
              "f": chr(12), "n": chr(10), "r": chr(13), "t": chr(9)}
    while i < n:
        ch = body[i]
        if ch == bs:
            if i + 1 >= n:
                break                      # 转义被 delta 切断，等下一片
            nxt = body[i + 1]
            if nxt == "u":
                hexs = body[i + 2:i + 6]
                if len(hexs) < 4 or any(c not in "0123456789abcdefABCDEF" for c in hexs):
                    break                  # uXXXX 未到齐
                try:
                    out.append(chr(int(hexs, 16)))
                except ValueError:
                    break
                i += 6
                continue
            if nxt not in simple:
                break
            out.append(simple[nxt])
            i += 2
            continue
        if ch == '"':
            return "".join(out)           # 字符串已闭合
        out.append(ch)
        i += 1
    return "".join(out)


def first_sentence(text, *, min_chars=MIN_FIRST_SENTENCE):
    """SDD R2：返回已完整的首句——遇句末/强停顿标点且长度不小于 min_chars。

    太短的语气词片段不返回，继续等后面的句末标点；没有标点返回 None。
    """
    if not isinstance(text, str):
        return None
    for i, ch in enumerate(text):
        if ch in _SENTENCE_ENDS:
            head = text[:i + 1]
            if len(head.strip()) >= min_chars:
                return head
    return None


def partial_emotion(raw):
    """从流式累积的 JSON 里取已到齐的 emotion；非法或未到一律 None（绝不外透非法值）。"""
    if not isinstance(raw, str):
        return None
    m = _EMOTION_KEY_RE.search(raw)
    if not m:
        return None
    emo = m.group(1).strip().lower()
    return emo if emo in EMOTIONS else None


def _call_chat_completions(messages: list[dict], *, max_tokens: int = 450, temperature: float = 0.6) -> str:
    _load_dotenv()
    api_key = os.environ.get("STACKCHAN_LLM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("未配置 STACKCHAN_LLM_API_KEY（本地 .env），大脑离线兜底")
    base = os.environ.get("STACKCHAN_LLM_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    model = _resolve_model()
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


def _stream_chat_completions(messages, *, max_tokens=450, temperature=0.6):
    """SSE 流式 chat/completions：逐片 yield delta.content。

    端点不支持流式（返回普通 JSON 整段）时自动回落：整段读回按普通 completion 解析，
    只 yield 一次完整 content——功能不降级，只是失去首句抢跑。
    """
    _load_dotenv()
    api_key = os.environ.get("STACKCHAN_LLM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("未配置 STACKCHAN_LLM_API_KEY（本地 .env），大脑离线兜底")
    base = os.environ.get("STACKCHAN_LLM_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    model = _resolve_model()
    timeout = float(os.environ.get("STACKCHAN_LLM_TIMEOUT", "20"))
    body = json.dumps({
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"})
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 (https 中转端点)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"LLM 端点异常: {exc}") from exc
    with resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        first = resp.readline()
        if "text/event-stream" not in ctype and not first.lstrip().startswith(b"data:"):
            try:
                payload = json.loads((first + resp.read()).decode("utf-8", "replace"))
                content = payload["choices"][0]["message"]["content"]
            except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
                raise RuntimeError(f"LLM 非流式回落解析失败: {exc}") from exc
            if not isinstance(content, str):
                raise RuntimeError("LLM content 不是字符串")
            yield content
            return
        line = first
        while line:
            s = line.strip()
            if s.startswith(b"data:"):
                data = s[5:].strip()
                if data == b"[DONE]":
                    return
                try:
                    obj = json.loads(data.decode("utf-8", "replace"))
                except json.JSONDecodeError:
                    line = resp.readline()
                    continue
                delta = None
                try:
                    choice = obj["choices"][0]
                    delta = (choice.get("delta") or {}).get("content")
                    if delta is None:
                        delta = (choice.get("message") or {}).get("content")
                except (KeyError, IndexError, TypeError, AttributeError):
                    delta = None
                if isinstance(delta, str) and delta:
                    yield delta
            line = resp.readline()


def llm_stream(prompt):
    """默认流式 LLM 调用（第二个注入点，与 llm_generate 并存）。"""
    return _stream_chat_completions([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ])


_DEFAULT_LLM_STREAM = llm_stream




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


def _reason_of(exc: BaseException) -> str:
    """异常 -> 可诊断原因码（DEC-2：兜底必须带原因，不许静默）。"""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "llm_timeout"
    if "STACKCHAN_LLM_API_KEY" in str(exc):
        return "missing_api_key"
    if isinstance(exc, (ConnectionError, OSError, urllib.error.URLError)):
        return "llm_unreachable"
    return "llm_error"


def _fallback(reason: str = "unknown") -> dict:
    """兜底回复：按原因选话术；无对应话术时轮换，绝不连续复读同一句。"""
    global _fallback_seq
    text, emotion = _FALLBACK_BY_REASON.get(reason, (None, None))
    if text is None:
        _fallback_seq += 1
        text, emotion = _FALLBACKS[_fallback_seq % len(_FALLBACKS)]
    # DEC-2：超时/异常必须留诊断痕迹，不许静默掉回兜底。
    log.warning("LLM 兜底 reason=%s text=%s", reason, text)
    return {"text": text, "emotion": emotion, "action": None, "fallback_reason": reason}


def _normalize_user_text(user_text: str) -> str:
    if not isinstance(user_text, str):
        return ""
    return user_text.strip()[:MAX_INPUT_CHARS]


def _build_prompt(user_text, context=None, affinity=None, body=None, stage=None, mood=None, soul=None):
    """reply / reply_stream 共用的 prompt 组装（历史窗口 6 条 + P6 人格块）。"""
    nl = chr(10)
    safe_text = _normalize_user_text(user_text)
    prompt = safe_text or "（用户没有说话，安静地打个招呼吧）"
    if context:
        recent = [c for c in context if isinstance(c, dict) and c.get("content")]
        if recent:
            history = nl.join(
                f"{'用户' if c.get('role') == 'user' else '你'}: {str(c['content'])[:120]}"
                for c in recent[-6:])
            prompt = f"最近对话：{nl}{history}{nl}{nl}用户现在说：{prompt}"
    # P6：人格块只在显式给参时注入，默认不改变既有提示词（逐字节等价）。
    if affinity is not None or body or stage:
        block = persona_block(affinity, body, stage)
        if block:
            prompt = block + nl + nl + prompt
    # 灵魂进化：近况/心事段与心境行都只在调用方显式给文本时注入（缺省逐字节不变）。
    if isinstance(soul, str) and soul.strip():
        prompt = soul.strip() + nl + nl + prompt
    if isinstance(mood, str) and mood.strip():
        prompt = mood.strip() + nl + nl + prompt
    return prompt



async def reply(user_text: str, *, context: list[dict] | None = None,
                timeout: float = 12.0, include_status: bool = False,
                affinity: float | None = None, body: dict | None = None,
                stage: str | None = None, mood: str | None = None,
                soul: str | None = None) -> dict:
    """生成一次高情商回复；**任何**内部失败都回落为合法结构，永不抛异常。

    :param user_text: 用户话语（ASR 文本；空/超长/注入文本均安全）。
    :param context: 可选的历史消息 [{"role","content"}...]，拼进 prompt。
    :param timeout: LLM 总超时（秒）；超时即兜底。
    """
    prompt = _build_prompt(user_text, context, affinity, body, stage, mood, soul)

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
        reason = _reason_of(exc)
        log.warning("LLM 生成失败（%s），使用兜底回复: %s", reason, type(exc).__name__)
        result = _fallback(reason)
        return {**result, "source": "fallback"} if include_status else result

    try:
        result = parse_reply(raw)
        return {**result, "source": "model"} if include_status else result
    except ValueError as exc:
        log.warning("LLM 输出无法解析（parse_error）: %s", type(exc).__name__)
        result = _fallback("parse_error")
        return {**result, "source": "fallback"} if include_status else result


def _put(loop, queue, kind, val):
    """工作线程 -> 事件循环；循环已关闭时静默丢弃（超时放弃的流不该再炸一次）。"""
    try:
        loop.call_soon_threadsafe(queue.put_nowait, (kind, val))
    except RuntimeError:
        pass


async def _safe_on_sentence(on_sentence, sentence, emotion):
    """回调失败（前端断连等）不得毁掉整轮回复。"""
    try:
        res = on_sentence(sentence, emotion)
        if inspect.isawaitable(res):
            await res
    except Exception as exc:  # noqa: BLE001
        log.warning("首句抢跑回调失败（不影响回复）: %s", type(exc).__name__)


async def reply_stream(user_text, *, context=None, timeout=12.0, include_status=False,
                       affinity=None, body=None, stage=None, mood=None, soul=None,
                       on_sentence=None):
    """流式版 reply（SDD 4-1 阶段 A / 8-2-4）：凑齐首句就先回调，不必等整段。

    返回结构与 reply 完全同构（含 source）；任何失败都回落为合法结构，永不抛异常。
    on_sentence(sentence, emotion) 可同步可异步；emotion 尚未到齐时传 None。
    """
    prompt = _build_prompt(user_text, context, affinity, body, stage, mood, soul)
    if globals().get("llm_generate", llm_generate) is not _DEFAULT_LLM_GENERATE:
        # 注入点被替换（测试/自定义实现）：退回非流式，保持「恰好一次 + 线程池」纪律。
        result = await reply(user_text, context=context, timeout=timeout,
                             include_status=True, affinity=affinity,
                             body=body, stage=stage, mood=mood, soul=soul)
        # 兜底话术不是「首句抢跑」：LLM 不可用时绝不把兜底句当模型回复先播出去。
        if on_sentence is not None and result.get("source") == "model":
            sent = first_sentence(str(result.get("text", "")))
            if sent:
                await _safe_on_sentence(on_sentence, sent, result.get("emotion"))
        if include_status:
            return result
        out = dict(result)
        out.pop("source", None)
        return out

    stream = globals().get("llm_stream", llm_stream)
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def _worker():
        try:
            for delta in stream(prompt):
                _put(loop, queue, "d", delta)
            _put(loop, queue, "e", None)
        except BaseException as exc:  # noqa: BLE001 - 线程内异常经队列回传主协程
            _put(loop, queue, "x", exc)

    threading.Thread(target=_worker, daemon=True).start()
    chunks = []
    emitted = False
    deadline = loop.time() + timeout
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("LLM 流式超时")
            kind, val = await asyncio.wait_for(queue.get(), timeout=remaining)
            if kind == "e":
                break
            if kind == "x":
                raise val
            chunks.append(val)
            if not emitted and on_sentence is not None:
                raw_now = "".join(chunks)
                sent = first_sentence(partial_text(raw_now))
                if sent:
                    emitted = True
                    await _safe_on_sentence(on_sentence, sent, partial_emotion(raw_now))
    except Exception as exc:  # noqa: BLE001 - 兜底承诺：任何异常都不外抛
        reason = _reason_of(exc)
        if emitted:
            # DEC-2：首句已经播出去了，绝不整段丢弃再念一句无关兜底——保留已播内容。
            raw_now = "".join(chunks)
            kept = partial_text(raw_now).strip()
            log.warning("LLM 流式中断（%s），保留已播首句: %s", reason, type(exc).__name__)
            result = {"text": kept or _fallback(reason)["text"],
                      "emotion": partial_emotion(raw_now) or "neutral",
                      "action": None, "fallback_reason": reason}
            return {**result, "source": "partial"} if include_status else result
        log.warning("LLM 流式失败（%s），使用兜底回复: %s", reason, type(exc).__name__)
        result = _fallback(reason)
        return {**result, "source": "fallback"} if include_status else result

    try:
        result = parse_reply("".join(chunks))
        return {**result, "source": "model"} if include_status else result
    except ValueError as exc:
        if emitted:
            raw_now = "".join(chunks)
            kept = partial_text(raw_now).strip()
            log.warning("LLM 流式输出无法解析（parse_error），保留已播首句: %s", type(exc).__name__)
            result = {"text": kept or _fallback("parse_error")["text"],
                      "emotion": partial_emotion(raw_now) or "neutral",
                      "action": None, "fallback_reason": "parse_error"}
            return {**result, "source": "partial"} if include_status else result
        log.warning("LLM 流式输出无法解析（parse_error）: %s", type(exc).__name__)
        result = _fallback("parse_error")
        return {**result, "source": "fallback"} if include_status else result


_DEFAULT_REPLY = reply

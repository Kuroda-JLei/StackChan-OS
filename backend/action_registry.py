# -*- coding: utf-8 -*-
"""动作注册表后端唯一访问口（SDD-04 §5 N65/N75）。

protocol/actions.v1.json 是四端动作能力唯一真源：文本聊天（chat_service）、
语音助手（voice_assistant）、网页面板（N69）与固件（tools/gen_action_registry.py
构建期生成 firmware/main/action_registry.h）全部指向同一份，禁第二份手写清单。

本模块只做「读取 + 派生」：别名正则、方向目标角、程度副词档、通道归属、中文标签
全部从注册表算出，不内嵌任何动作表。注册表缺失/损坏时降级为空能力（不崩聊天）。
"""

import json
import re
from pathlib import Path

REGISTRY_PATH = Path(__file__).resolve().parents[1] / "protocol" / "actions.v1.json"

# 否决词（契约 §6.1）：命中即整体不执行动作。
NEGATION = re.compile(r'不要|不用|不想|别|先不|停止')
# 子句连接词（多步组合）。
CONNECTORS = re.compile(r'然后|接着|随后|再来|再|，|、|；|,|和')
# 序列步数上限（N71 写死 6）。
MAX_STEPS = 6

# 口语尾缀文法（是句法不是动作表）：让「向左转头」「点点头」「往右看看」等
# 口语变体命中别名，无需为每个变体手工登记。
_SUFFIX = r'(?:一下|一会儿|一会|一点点|一丢丢|看看|看|转头|头|转|个|一个|吧|呗|啊|呀|哦|呢|嘛|了|着)*'

_cache = {"data": None}


def load(path=None):
    """读取注册表；文件缺失/坏 JSON/结构不对返回空结构（调用方照常降级）。"""
    target = Path(path) if path is not None else REGISTRY_PATH
    if path is None and _cache["data"] is not None:
        return _cache["data"]
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("actions"), list):
        return {}
    if path is None:
        _cache["data"] = data
    return data


def actions(data=None):
    """name -> 动作定义（声明顺序保留）。"""
    return {a["name"]: a for a in (data or load()).get("actions", [])
            if isinstance(a, dict) and a.get("name")}


def directions(data=None):
    return (data or load()).get("directions", {}) or {}


def degrees(data=None):
    return (data or load()).get("degrees", {}) or {}


def naming_map(group, data=None):
    return ((data or load()).get("naming_map", {}) or {}).get(group, {}) or {}


def _allowed_directions(act, data=None):
    """该动作允许的方向词表：动作自身 params.direction 优先，缺失才回退顶层 directions。

    FE-3：nudge 只允许 left/right/up/down（注册表 params.direction），ceiling/floor/center
    没有相对偏移语义；与 intent_scheduler._compile_step 同口径。
    """
    table = directions(data)
    allowed = (act.get("params") or {}).get("direction")
    if isinstance(allowed, list) and allowed:
        return [d for d in allowed if d in table]
    return list(table)


def is_action(action, data=None):
    """canonical 动作名或 look:<dir> / nudge:<dir>:<deg> 原语是否合法。

    只有 type=look/nudge 的动作带参数；给 gesture 加参数（如 nod:left）一律非法——
    否则会被当成方向原语静默下发（N75 门禁）。方向按该动作自己的 params.direction 校验。
    """
    if not isinstance(action, str) or not action:
        return False
    parts = action.split(":")
    act = actions(data).get(parts[0])
    if not act:
        return False
    if len(parts) == 1:
        return True
    if act.get("type") not in ("look", "nudge"):
        return False
    if parts[1] not in _allowed_directions(act, data):
        return False
    if act.get("type") == "look":
        return len(parts) == 2
    return len(parts) == 3 and parts[2] in degrees(data)


def channel(action, data=None):
    """动作实际下发的帧通道：gesture->motion，look/nudge->cmd（注册表 channels）。"""
    data = data or load()
    base = str(action).split(":")[0]
    act = actions(data).get(base) or {}
    # 回退按 type 查根节点 channels；原写法在 actions 表里查 channels 永远落空。
    return act.get("channel") or (data.get("channels") or {}).get(act.get("type") or base)


def duration_ms(action, data=None):
    """动作时长；N71 单步窗口 max(2×duration, 2000ms) 的输入，未知动作返回 0。"""
    act = actions(data).get(str(action).split(":")[0]) or {}
    try:
        return int(act.get("duration_ms") or 0)
    except (TypeError, ValueError):
        return 0


def autonomous(data=None):
    """AI 可自主选择的动作目标（注册表声明顺序，canonical 名）。

    动作上的 ``autonomous: true`` 表示允许模型在闲聊里自行搭配；``look`` 这类
    参数型动作再用 ``autonomous_directions`` 限定可自主的方向，产出 ``look:left``
    这样的规范目标。策略门与提示词都从这里派生，禁第二份手写清单。
    """
    out = []
    table = directions(data)
    for name, act in actions(data).items():
        if not act.get("autonomous"):
            continue
        dirs = act.get("autonomous_directions")
        if isinstance(dirs, list) and dirs:
            out.extend("%s:%s" % (name, d) for d in dirs if d in table)
        else:
            out.append(name)
    return out


def emotion_for(action, data=None):
    """动作 -> (主表情, 备用表情)；矩阵的注册表侧真源，未登记返回 (None, None)。"""
    act = actions(data).get(str(action).split(":")[0]) or {}
    return act.get("emotion"), act.get("emotion_alt")


def cooldown_ms(action, data=None):
    """动作自主冷却（ms）：同一动作连续乱甩的节流窗口，未登记返回 0。"""
    act = actions(data).get(str(action).split(":")[0]) or {}
    try:
        return int(act.get("cooldown_ms") or 0)
    except (TypeError, ValueError):
        return 0


def label(action, data=None):
    """canonical 动作 -> 中文标签（look/nudge 带方向词与副词档）。"""
    parts = str(action).split(":")
    act = actions(data).get(parts[0]) or {}
    text = act.get("label") or parts[0]
    if len(parts) > 1:
        spec = directions(data).get(parts[1]) or {}
        word = (spec.get("words") or [parts[1]])[0]
        text = "%s·%s" % (text, word)
    if len(parts) > 2:
        text = "%s·%s" % (text, parts[2])
    return text


def direction_target(direction, data=None):
    """绝对方向 -> (yaw, pitch)；None 表示该轴保持当前值。"""
    spec = directions(data).get(direction) or {}
    return spec.get("yaw"), spec.get("pitch")


def nudge_offset(direction, degree, data=None):
    """相对偏移 -> (dyaw, dpitch)：方向单位向量 × 程度副词档（N66 ±8/±20/±40）。"""
    spec = directions(data).get(direction) or {}
    vec = spec.get("nudge") or [0, 0]
    step = degrees(data).get(degree, 0) or 0
    return vec[0] * step, vec[1] * step


def alias_table(data=None):
    """[(canonical, compiled_regex)]，注册表声明顺序（长别名优先，整句锚定）。"""
    table = []
    for name, act in actions(data).items():
        words = [w for w in [name, *act.get("aliases", [])] if isinstance(w, str) and w]
        if not words:
            continue
        alt = "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))
        table.append((name, re.compile(r'^(?:%s)%s$' % (alt, _SUFFIX))))
    return table


def _match_nudge(clause, data):
    """含程度副词 + 方向词 -> nudge 原语（N66 相对微调）。

    FE-3：方向只认 nudge 自己的 params.direction，否则会生成 nudge:center:稍微 这类
    固件不受理的原语（is_action 也会判非法，等于解析出一句永远执行不了的动作）。
    """
    hit_degree = next((d for d in degrees(data) if d in clause), None)
    if not hit_degree:
        return None
    allowed = _allowed_directions(actions(data).get("nudge") or {}, data)
    for name, spec in directions(data).items():
        if name not in allowed:
            continue
        if any(w in clause for w in (spec.get("words") or [])):
            return "nudge:%s:%s" % (name, hit_degree)
    return None


def direction_table(data=None):
    """[(direction, compiled_regex)]：方向词表（N66 look 绝对方向原语）。"""
    table = []
    for name, spec in directions(data).items():
        words = [w for w in (spec.get("words") or []) if isinstance(w, str) and w]
        if not words:
            continue
        alt = "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))
        table.append((name, re.compile(r'^(?:%s)%s$' % (alt, _SUFFIX))))
    return table


def match_clause(clause, data=None):
    """单子句 -> canonical 动作名；无命中返回 None。

    优先级：程度副词+nudge（最具体）> 方向词 look:<dir> > 动作别名。
    """
    data = data or load()
    if not clause:
        return None
    nudge = _match_nudge(clause, data)
    if nudge:
        return nudge
    for name, pattern in direction_table(data):
        if pattern.match(clause):
            return "look:%s" % name
    for name, pattern in alias_table(data):
        if pattern.match(clause):
            return name
    return None


def parse_steps(text, data=None):
    """自然语言 -> canonical 动作序列（N74 正则极速通道）。

    连接词切子句 -> 每句整句匹配别名（保序，用户说两遍就做两遍），上限 MAX_STEPS；
    命中 NEGATION 整体否决。返回空列表表示交给 LLM。
    """
    if not isinstance(text, str) or not text.strip() or NEGATION.search(text):
        return []
    data = data or load()
    steps = []
    for clause in CONNECTORS.split(text):
        hit = match_clause(clause.strip(), data)
        if hit:
            steps.append(hit)
        if len(steps) >= MAX_STEPS:
            break
    return steps

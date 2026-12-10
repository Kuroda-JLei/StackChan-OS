# -*- coding: utf-8 -*-
"""soul_panel — 相处学习的观察与纠偏口（/soul/panel）。

为什么单独一个模块：与 vision_api / voice_api 同纪律——app.py 只做装配，
渲染、入参校验、HTTP 语义都在这里。日常聊天页与桌宠页零改动。

接口面（本机后台，只读优先）::

    GET  /soul/panel          一屏 HTML（人看：偏好榜单 + 最近流水 + 相处法则）
    GET  /soul/panel.json     同数据的 JSON（机器看）
    POST /soul/panel/reset    清掉一条偏好（form 或 JSON），303 回面板
    POST /soul/panel/lock     锁死/解锁一条偏好（form 或 JSON），303 回面板

设计取舍：
- 页面零依赖、零前端构建、不用 JS 框架——表格 + 原生 form，断网也能开；
- 「锁死」= 该条分值不再被新样本拖动，但仍记流水；「清零」= 删掉这条偏好，
  流水保留可回溯。两者都不删库。
"""
from __future__ import annotations

import html
import json
import time
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

import policy_bandit
from chat_service import get_store
from reward_tracker import get_reward, readable_strategy

router = APIRouter()

_KEY_MAX = 80


def setup(app) -> None:
    app.include_router(router)


# ---------------------------------------------------------------- 数据

def snapshot_data() -> dict:
    """面板数据（永不抛异常：任何一段坏了就降级成空列表）。"""
    store = get_store()
    tracker = get_reward()
    try:
        pending = tracker.snapshot().get('pending', 0)
    except Exception:  # noqa: BLE001
        pending = 0
    # 策略器是模块常量，不查库：面板永远能展示「她手上可选的陪法」。
    explore_rate = float(policy_bandit.DEFAULT_EXPLORE_RATE)
    arms = [{'key': a.key, 'label': a.label, 'activity': a.activity}
            for a in policy_bandit.ARMS.values()]
    if store is None:
        return {'ok': False, 'reason': 'memory_store unavailable',
                'stats': [], 'recent': [], 'reflection': '', 'pending': pending,
                'window_s': 0, 'explore_rate': explore_rate, 'arms': arms}
    try:
        stats = store.rl_stats(limit=200)
    except Exception:  # noqa: BLE001
        stats = []
    try:
        recent = store.rl_events(30)
    except Exception:  # noqa: BLE001
        recent = []
    try:
        reflection = str(store.get_meta('rl_reflection') or '')
    except Exception:  # noqa: BLE001
        reflection = ''
    stats.sort(key=lambda r: (r['state'], -r['mean'], -r['n']))
    return {'ok': True, 'stats': stats, 'recent': recent,
            'reflection': reflection, 'pending': pending,
            'window_s': tracker.snapshot().get('window_s', 0),
            'explore_rate': explore_rate, 'arms': arms}


# ---------------------------------------------------------------- 路由

@router.get('/soul/panel', response_class=HTMLResponse)
async def soul_panel():
    return HTMLResponse(_render_html(snapshot_data()))


@router.get('/soul/panel.json')
async def soul_panel_json():
    return JSONResponse(snapshot_data())


@router.post('/soul/panel/reset')
async def soul_panel_reset(request: Request):
    body = await _read_body(request)
    state, strategy = _pair(body)
    if not state or not strategy:
        return _bad('state/strategy required', request, body)
    try:
        removed = get_store().reset_rl_stat(state, strategy)
    except Exception as exc:  # noqa: BLE001
        return _bad(f'reset failed: {type(exc).__name__}', request, body)
    return _done(request, body, {'ok': True, 'reset': removed, 'state': state,
                                 'strategy': strategy})


@router.post('/soul/panel/lock')
async def soul_panel_lock(request: Request):
    body = await _read_body(request)
    state, strategy = _pair(body)
    if not state or not strategy:
        return _bad('state/strategy required', request, body)
    locked = _as_bool(body.get('locked'))
    try:
        get_store().set_rl_locked(state, strategy, locked)
    except Exception as exc:  # noqa: BLE001
        return _bad(f'lock failed: {type(exc).__name__}', request, body)
    return _done(request, body, {'ok': True, 'locked': locked, 'state': state,
                                 'strategy': strategy})


# ---------------------------------------------------------------- 入参

async def _read_body(request: Request) -> dict:
    """同时接受 JSON 与 form（原生 HTML form 直接可用，无需 python-multipart）。"""
    raw = await request.body()
    ctype = request.headers.get('content-type', '')
    if 'json' in ctype:
        try:
            data = json.loads(raw.decode('utf-8', 'replace') or '{}')
        except Exception:  # noqa: BLE001
            return {}
        return data if isinstance(data, dict) else {}
    try:
        parsed = parse_qs(raw.decode('utf-8', 'replace'))
    except Exception:  # noqa: BLE001
        return {}
    return {k: v[0] for k, v in parsed.items() if v}


def _is_json_body(request: Request) -> bool:
    return 'json' in request.headers.get('content-type', '')


def _pair(body: dict) -> tuple[str, str]:
    def key(name):
        v = body.get(name)
        return v.strip()[:_KEY_MAX] if isinstance(v, str) else ''
    return key('state'), key('strategy')


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on', 'lock')
    return False


def _wants_json(body: dict) -> bool:
    return _as_bool(body.get('format'))


def _wants_json(request: Request, body: dict) -> bool:
    """JSON 请求一律回 JSON（脚本调用不必再带 format=1）；form 请求要显式 format 才回 JSON。"""
    return _is_json_body(request) or _as_bool(body.get('format'))


def _bad(reason: str, request: Request, body: dict):
    if _wants_json(request, body):
        return JSONResponse({'ok': False, 'reason': reason}, status_code=400)
    return HTMLResponse(_render_html(snapshot_data(), error=reason), status_code=400)


def _done(request: Request, body: dict, payload: dict):
    if _wants_json(request, body):
        return JSONResponse(payload)
    return RedirectResponse('/soul/panel', status_code=303)


# ---------------------------------------------------------------- 渲染

_STYLE = """
body{margin:0;padding:24px;background:#12141a;color:#e6e8ee;
     font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
h1{font-size:18px;margin:0 0 4px}
h2{font-size:15px;margin:28px 0 8px;color:#9aa3b5}
.meta{color:#7c8496;font-size:12px;margin-bottom:8px}
table{border-collapse:collapse;width:100%;max-width:1000px;margin-bottom:8px}
th,td{padding:6px 10px;border-bottom:1px solid #232734;text-align:left;
      vertical-align:top}
th{color:#8b93a7;font-weight:500;font-size:12px}
td.num{font-variant-numeric:tabular-nums}
.pos{color:#57d38c}.neg{color:#ff7a7a}.zero{color:#8b93a7}
.locked{color:#f0b429}
form{display:inline;margin:0}
button{background:#22283a;color:#cfd6e4;border:1px solid #333c52;
       border-radius:5px;padding:3px 9px;font-size:12px;cursor:pointer}
button:hover{background:#2c3550}
.err{color:#ff9a9a;margin:8px 0}
.empty{color:#7c8496}
"""


def _fmt_ts(ts) -> str:
    try:
        return time.strftime('%m-%d %H:%M', time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return '—'


def _fmt_score(v) -> tuple[str, str]:
    """分数 -> (文本, css 类)：正绿负红零灰，保留两位。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return '—', 'zero'
    cls = 'pos' if f > 0.005 else ('neg' if f < -0.005 else 'zero')
    return f'{f:+.2f}', cls


def _esc(v) -> str:
    return html.escape('' if v is None else str(v), quote=True)


def _stat_rows(stats: list[dict]) -> str:
    rows = []
    for r in stats:
        score, cls = _fmt_score(r.get('mean'))
        locked = bool(r.get('locked'))
        lock_val = '0' if locked else '1'
        lock_txt = '解锁' if locked else '锁死'
        lock_html = '<span class="locked">已锁</span>' if locked else '—'
        rows.append(
            '<tr>'
            f'<td>{_esc(r.get("state"))}</td>'
            f'<td>{_esc(r.get("strategy"))}'
            f'<br><span class="meta">{_esc(readable_strategy(r.get("strategy") or ""))}</span></td>'
            f'<td class="num">{int(r.get("n") or 0)}</td>'
            f'<td class="num {cls}">{score}</td>'
            f'<td>{lock_html}</td>'
            '<td>'
            f'<form method="post" action="/soul/panel/lock">'
            f'<input type="hidden" name="state" value="{_esc(r.get("state"))}">'
            f'<input type="hidden" name="strategy" value="{_esc(r.get("strategy"))}">'
            f'<input type="hidden" name="locked" value="{lock_val}">'
            f'<button type="submit">{lock_txt}</button></form> '
            f'<form method="post" action="/soul/panel/reset">'
            f'<input type="hidden" name="state" value="{_esc(r.get("state"))}">'
            f'<input type="hidden" name="strategy" value="{_esc(r.get("strategy"))}">'
            '<button type="submit">清零</button></form>'
            '</td>'
            '</tr>')
    return ''.join(rows)


def _event_rows(events: list[dict]) -> str:
    rows = []
    for e in events:
        score, cls = _fmt_score(e.get('reward'))
        source = str(e.get('source') or '')
        tag = '<span class="locked"> 新尝试</span>' if 'explore' in source else ''
        rows.append(
            '<tr>'
            f'<td class="num">{_fmt_ts(e.get("created_at"))}</td>'
            f'<td>{_esc(e.get("state"))}</td>'
            f'<td>{_esc(e.get("strategy"))}</td>'
            f'<td class="num {cls}">{score}</td>'
            f'<td>{_esc(source)}{tag}</td>'
            f'<td class="meta">{_esc(e.get("detail"))}</td>'
            '</tr>')
    return ''.join(rows)


def _render_html(data: dict, error: str = '') -> str:
    stats, events = data.get('stats') or [], data.get('recent') or []
    pending = int(data.get('pending') or 0)
    window = data.get('window_s') or 0
    explore = float(data.get('explore_rate') or 0) * 100
    arms = data.get('arms') or []
    law = _esc(data.get('reflection') or '（样本还不够，先陪她多聊几句）')
    err = f'<p class="err">{_esc(error)}</p>' if error else ''
    arm_line = ' · '.join(
        f'{_esc(a.get("label"))}（{_esc(a.get("key"))}）' for a in arms) or '—'
    stat_body = _stat_rows(stats) or \
        '<tr><td colspan="6" class="empty">还没有样本——先聊几句，30 秒后回来看。</td></tr>'
    event_body = _event_rows(events) or \
        '<tr><td colspan="6" class="empty">还没有流水。</td></tr>'
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>相处学习 · StackChan</title><style>{_STYLE}</style></head>
<body>
<h1>相处学习观察口</h1>
<p class="meta">归因窗口 {window:.0f}s · 未结算 {pending} 条 ·
探索率 {explore:.0f}% · 偏爱按均值排序 ·
<a href="/soul/panel" style="color:#7aa2ff">刷新</a> ·
<a href="/soul/panel.json" style="color:#7aa2ff">JSON</a></p>
{err}
<h2>她学到的偏好</h2>
<table><tr><th>情境</th><th>策略</th><th>样本</th><th>平均分</th><th>锁</th><th>操作</th></tr>
{stat_body}</table>
<p class="meta">锁死 = 这条分值不再被新样本拖动（流水照记）；清零 = 删掉这条偏好，历史流水保留。</p>
<h2>最近打分流水</h2>
<table><tr><th>时间</th><th>情境</th><th>策略</th><th>得分</th><th>来源</th><th>明细</th></tr>
{event_body}</table>
<h2>相处法则（自动提炼）</h2>
<p>{law}</p>
<p class="meta">可选陪法：{arm_line} · 冷启动（每臂不足 2 样本）时均匀试；
探索率内偶尔换一种，标「新尝试」；锁死的臂不参与探索。</p>
<p class="meta">规则：摸头 +0.8 · 10 秒内连聊 +0.5 · 打断播报 −0.6 · 关语音 −0.8 ·
吐槽 −0.5 · 窗口内无反应 0（沉默不罚）</p>
</body></html>"""

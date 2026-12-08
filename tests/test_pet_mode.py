# -*- coding: utf-8 -*-
"""桌宠模式（web/index.html?mode=pet）的静态门禁。

规格：docs/superpowers/specs/2026-12-08-sdd-soul-evolution.md「模块 5：桌面悬浮伴侣模式」。
硬约束：默认模式（URL 不含 mode=pet）必须与改造前完全一致——所以这里断言的不只是
"pet 模式能用"，更是 "pet 的类名、样式、监听都只在 pet 判定成立后才出现"。
这里只做静态断言，不起浏览器；真实合成效果由隔离端口的前端审计覆盖。
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PET_CSS = WEB / "css" / "pet.css"
PET_JS = WEB / "js" / "pet_mode.js"
INDEX = WEB / "index.html"

_STYLE_TAG = re.compile(r"<style\b[^>]*>(.*?)</style>", re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


def _css_body():
    return _COMMENT.sub("", PET_CSS.read_text(encoding="utf-8"))


def _css_rules():
    """把 pet.css 拆成 [(selectors_text, declarations), ...]；@media 块保留内部规则。"""
    body = _css_body()
    rules = []
    for match in re.finditer(r"([^{}@]+)\{([^{}]*)\}", body):
        selectors, decls = match.group(1).strip(), match.group(2)
        if not selectors:
            continue
        rules.append((selectors, decls))
    return rules


def _strip_scope(selector):
    """去掉选择器里的 .pet / html.pet 前缀后，剩下的必须仍以 .pet 开头。"""
    return selector.strip()


def test_pet_assets_exist():
    assert PET_CSS.is_file(), "缺少 web/css/pet.css"
    assert PET_JS.is_file(), "缺少 web/js/pet_mode.js"
    assert PET_CSS.stat().st_size > 0 and PET_JS.stat().st_size > 0


def test_index_references_pet_assets():
    html = INDEX.read_text(encoding="utf-8")
    assert re.search(r'<link\b[^>]*href="\./css/pet\.css[^"]*"', html), "index.html 未引用 css/pet.css"
    assert re.search(r'<script\b[^>]*type="module"[^>]*src="\./js/pet_mode\.js[^"]*"', html), \
        "index.html 未以 ES 模块方式引用 js/pet_mode.js"


def test_pet_js_only_activates_on_mode_pet():
    """默认模式不被加 pet 类：判定必须严格等于 'pet'，且加类动作在判定之后。"""
    src = PET_JS.read_text(encoding="utf-8")
    assert ".get('mode') === 'pet'" in src or '.get("mode") === "pet"' in src, \
        "pet_mode.js 的判定必须严格为 get('mode') === 'pet'（不能把含 pet 的其它值也放进来）"
    assert "new URLSearchParams" in src, "判定必须走 URLSearchParams(location.search)"
    guard = src.index("isPetMode(search)) return null")
    add_class = src.index("classList.add(PET_ROOT_CLASS)")
    assert guard < add_class, "加 pet 类必须写在 isPetMode 早退之后"
    # 默认模式下不允许提前注册任何监听 / 观察器。
    assert src.index("new MutationObserver") > guard
    assert src.index("addEventListener('click'") > guard


def test_pet_js_self_boots():
    """模块必须自启动：index.html 只加载模块，没有别的调用方，没人点火 ?mode=pet 永远不生效。"""
    src = PET_JS.read_text(encoding="utf-8")
    assert re.search(r"initPetMode\(\{", src), "pet_mode.js 必须自己调用 initPetMode（模块加载后无人调用）"
    assert src.index("initPetMode({") > src.index("export function initPetMode"), \
        "自启动调用必须写在函数定义之后，不能塞进函数体里"
    assert "document.readyState" in src, "自启动要区分 DOM 是否就绪（防动态注入时取不到节点）"


def test_pet_js_does_not_touch_existing_modules():
    """纯增量：pet_mode.js 不 import 现有渲染/协议模块，避免改变默认路径的模块图。"""
    src = PET_JS.read_text(encoding="utf-8")
    imports = re.findall(r"""^import\s.*?from\s+['"]([^'"]+)['"]""", src, re.MULTILINE)
    assert imports == [], f"pet_mode.js 不应引入依赖（实际 import：{imports}）"


def test_pet_css_rules_are_scoped_to_pet():
    rules = _css_rules()
    assert rules, "pet.css 里没有解析到任何规则"
    unscoped = []
    for selectors, _decls in rules:
        for one in selectors.split(","):
            one = one.strip()
            if not one:
                continue
            if not re.match(r"^(html\.pet|html\.pet\b|\.pet)", one):
                unscoped.append(one)
    assert not unscoped, f"以下选择器逃出了 .pet 作用域：{unscoped}"


def test_pet_css_sets_transparent_background():
    body = _css_body()
    assert re.search(r"html\.pet\s*\{[^}]*background:\s*transparent\s*!important", body), \
        "html.pet 必须把背景强制设为 transparent"
    assert re.search(r"html\.pet\s+body\s*\{[^}]*background:\s*transparent\s*!important", body), \
        "html.pet body 必须把背景强制设为 transparent"
    assert re.search(r"html\.pet\s*\{[^}]*height:\s*100%", body), \
        "html.pet 必须占满桌面壳窗口高度"
    assert "background-color: var(--bg)" not in body, "pet.css 不应再引入不透明底色"


def test_pet_css_hides_every_chrome_element():
    """顶栏 / 菜单 / 摇杆 / 面板 / 聊天输入框 / 按钮 / 状态条：一个都不能漏。"""
    body = _css_body()
    hidden_block = None
    for selectors, decls in _css_rules():
        if selectors.startswith("html.pet .topbar") and "display: none !important" in decls:
            hidden_block = selectors
    assert hidden_block, "缺少隐藏顶栏的规则块"
    required = [
        ".topbar", ".control-drawers", ".manual-control", ".expr-panel", ".fw-vision-panel",
        ".greeting", ".chat-thread", ".composer-dock", ".messages", ".control-notice",
        ".floating-notice", "dialog", "button",
    ]
    missing = [sel for sel in required if f"html.pet {sel}" not in hidden_block]
    assert not missing, f"以下外框元素没有被隐藏：{missing}"


def test_pet_css_keeps_canvas_and_bubble():
    body = _css_body()
    assert "html.pet #robotCanvas" in body, "3D 画布必须在 pet 模式下保留"
    assert re.search(r"html\.pet\s+#robotCanvas\s*\{[^}]*display:\s*block", body), \
        "#robotCanvas 不能被一并隐藏"
    assert "html.pet .pet-bubble" in body, "缺少浮动气泡样式"
    assert "display: none" not in re.search(r"html\.pet\s+#robotCanvas\s*\{[^}]*\}", body).group(0), \
        "#robotCanvas 规则里不能有 display: none"


def test_pet_css_rules_do_not_target_default_mode_elements_globally():
    """没有任何一条规则以裸元素/裸类开头（例如 body { }、.topbar { }），默认页必须保持原样。"""
    for selectors, _decls in _css_rules():
        for one in selectors.split(","):
            one = one.strip()
            assert one.startswith((".pet", "html.pet")), f"规则逃出作用域：{one}"


def test_pet_js_bubble_auto_hides():
    src = PET_JS.read_text(encoding="utf-8")
    assert re.search(r"PET_BUBBLE_VISIBLE_MS\s*=\s*(\d+)", src), "缺少气泡停留时长常量"
    ms = int(re.search(r"PET_BUBBLE_VISIBLE_MS\s*=\s*(\d+)", src).group(1))
    assert 4000 <= ms <= 8000, f"气泡停留应约 6 秒，实际 {ms}ms"
    assert "classList.remove('is-shown')" in src, "淡出必须摘掉 is-shown（CSS 负责过渡）"


def test_pet_js_has_no_input_entry():
    """规格：桌宠只保留小人与气泡——不得创建任何输入控件。"""
    src = PET_JS.read_text(encoding="utf-8")
    for forbidden in ("createElement('input')", "createElement('textarea')",
                      "createElement('form')", "createElement('button')"):
        assert forbidden not in src, f"桌宠模式下不应创建输入控件：{forbidden}"


def test_no_inline_style_hidden_in_index_for_pet():
    """index.html 里不许出现为 pet 模式预设的内联样式（避免污染默认渲染）。"""
    html = INDEX.read_text(encoding="utf-8")
    for block in _STYLE_TAG.findall(html):
        assert "pet" not in block.lower(), "index.html 不应内联 pet 样式，样式必须放在 css/pet.css"


BEHAVIOR = ROOT / "tests" / "p1" / "pet_mode_behavior.mjs"


def _pet_behavior(search: str) -> dict:
    """在最小 DOM 垫片下真 import pet_mode.js（node 不存在就跳过，不假装绿）。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("本机没有 node，跳过桌宠行为门禁")
    # 脚本输出含中文，必须按 UTF-8 解码：Windows 默认按本机 GBK 读，会在管道线程里炸掉。
    proc = subprocess.run([node, str(BEHAVIOR), search],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, f"行为门禁脚本失败：{proc.stderr[-800:]}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_pet_behavior_default_url_is_inert():
    """默认 URL：模块被加载但必须零副作用——不加类、不建气泡、不挂观察器与监听。"""
    out = _pet_behavior("")
    assert out["pet_class"] is False and out["body_pet_class"] is False
    assert out["bubble_created"] is False
    assert out["observers"] == 0 and out["observed"] == 0
    assert out["canvas_listeners"] == 0


def test_pet_behavior_pet_url_boots_and_shows_reply_body():
    """?mode=pet：自启动生效，且气泡只念回复正文（heading 与动作回执不得混进去）。"""
    out = _pet_behavior("?mode=pet")
    assert out["pet_class"] is True and out["body_pet_class"] is True
    assert out["bubble_created"] is True
    assert out["observers"] == 1 and out["observed"] == 1
    assert out["canvas_listeners"] == 1
    assert out["bubble_text"] == "你好呀"
    assert out["bubble_shown"] is True

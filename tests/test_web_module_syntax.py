# -*- coding: utf-8 -*-
"""前端 ES 模块语法门禁（P0-2）。

为什么必须有这道门：一个 `await` 落在非 async 回调里时，chat.js 作为 ES 模块解析
失败，index.html 唯一入口脚本根本不执行（整页白屏），而全部 pytest 依然全绿。
`node --check` 对 `.js` 会按 CommonJS 解析，遇到 `import` / 顶层 `await` 一律报
`Cannot use import statement outside a module` 一类错误——**合法与不合法的 ESM
同样报错，无法区分好坏**（实测表现还随 Node 版本而异），因此不能作为门禁依据。
本门禁一律把脚本复制成 `.mjs` 再 `node --check`，强制按 ES 模块解析：这类
「测试全绿但页面不可用」会立刻变红。
"""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
NODE = shutil.which("node")

_SCRIPT = re.compile(r"<script\b([^>]*)>", re.IGNORECASE)
_ATTR = re.compile(r'([\w-]+)\s*=\s*"([^"]*)"')


def _entry_modules():
    """web/*.html 里 type="module" 且带 src 的入口脚本（去掉 ?v= 缓存后缀）。"""
    found = []
    for page in sorted(WEB.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        for tag in _SCRIPT.finditer(text):
            attrs = {k.lower(): v for k, v in _ATTR.findall(tag.group(1))}
            if attrs.get("type", "").lower() == "module" and attrs.get("src"):
                found.append((page.name, attrs["src"].split("?")[0]))
    return found


def _check_as_module(path):
    if NODE is None:
        # D-3：门禁禁止静默空转——没有 node 就等于这道护栏不存在，必须变红。
        pytest.fail("node 不可用：ES 模块语法门禁无法执行（需 node 在 PATH 上）")
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.mjs"
        probe.write_bytes(path.read_bytes())
        return subprocess.run([NODE, "--check", str(probe)],
                              capture_output=True, text=True, timeout=60)


def test_entry_module_is_declared():
    """至少一个入口模块：门禁自身不能因为选择器写错而空转全绿。"""
    entries = _entry_modules()
    assert any(src.endswith("js/chat.js") for _page, src in entries), \
        f"index.html 未声明 type=module 的 chat.js 入口：{entries}"


@pytest.mark.parametrize("page,src", _entry_modules(),
                         ids=[src for _p, src in _entry_modules()])
def test_entry_module_exists_and_parses(page, src):
    path = (WEB / src).resolve()
    assert path.is_file(), f"{page} 引用的模块不存在：{src}"
    proc = _check_as_module(path)
    assert proc.returncode == 0, f"{src} 不是合法 ES 模块：\n{proc.stderr}"


def _web_js_files():
    return sorted((WEB / "js").glob("*.js"))


@pytest.mark.parametrize("path", _web_js_files(), ids=lambda p: p.name)
def test_every_web_js_parses_as_module(path):
    """web/js 下每个脚本都必须是可解析的 ES 模块（被入口 import 或被 import() 动态加载）。"""
    proc = _check_as_module(path)
    assert proc.returncode == 0, f"{path.name} 不是合法 ES 模块：\n{proc.stderr}"


def test_relative_imports_resolve():
    """入口脚本的每一处相对 import 都必须指向真实文件（防改名后静默 404）。"""
    pattern = re.compile(r'(?:from|import)\s*\(?\s*["\'](\.[^"\']+)["\']')
    for path in _web_js_files():
        text = path.read_text(encoding="utf-8")
        for spec in pattern.findall(text):
            target = (path.parent / spec.split("?")[0]).resolve()
            assert target.is_file(), f"{path.name} import 了不存在的 {spec}"


_INLINE_MODULE = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL)


def _inline_modules():
    """web/*.html 里内联 type="module" 脚本（不带 src）：返回 (page, 正文)。

    FE-4：screen.html 整个渲染器就是一段内联模块，旧门禁只收带 src 的入口，
    它语法坏了全量 pytest 照样全绿。
    """
    found = []
    for page in sorted(WEB.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        for tag in _INLINE_MODULE.finditer(text):
            attrs = {k.lower(): v for k, v in _ATTR.findall(tag.group(1))}
            if attrs.get("type", "").lower() == "module" and not attrs.get("src"):
                found.append((page.name, tag.group(2)))
    return found


def test_inline_module_is_declared():
    """至少一段内联模块：门禁自身不能因为选择器写错而空转全绿。"""
    assert _inline_modules(), "web/*.html 里没有内联 type=module 脚本，选择器可能已失效"


@pytest.mark.parametrize("page,body", _inline_modules(),
                         ids=[p for p, _b in _inline_modules()])
def test_inline_module_parses_as_module(page, body):
    if NODE is None:
        pytest.fail("node 不可用：ES 模块语法门禁无法执行（需 node 在 PATH 上）")
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.mjs"
        probe.write_text(body, encoding="utf-8")
        proc = subprocess.run([NODE, "--check", str(probe)],
                              capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"{page} 内联模块不是合法 ES 模块：\n{proc.stderr}"


def test_inline_module_relative_imports_resolve():
    """内联模块里的相对 import 按页面所在目录解析，必须指向真实文件。"""
    pattern = re.compile(r'(?:from|import)\s*\(?\s*["\'](\.[^"\']+)["\']')
    for page, body in _inline_modules():
        for spec in pattern.findall(body):
            target = ((WEB / page).parent / spec.split("?")[0]).resolve()
            assert target.is_file(), f"{page} 内联模块 import 了不存在的 {spec}"


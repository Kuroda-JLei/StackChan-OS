// 桌宠模式行为门禁：在最小 DOM 垫片下真 import web/js/pet_mode.js（不是读源码做字符串断言）。
// 断言只有 ?mode=pet 才加 pet 类、建气泡、挂监听；默认 URL 必须零副作用。
// 垫片故意给每个节点一个「返回空串的 innerText」，模拟未渲染元素上 innerText 的坏行为：
// 气泡取文本若依赖 innerText 就会取不到正文。
// 用法：node tests/p1/pet_mode_behavior.mjs "?mode=pet"   → 末行输出 JSON
// 由 tests/test_pet_mode.py 调起；本机没有 node 时 pytest 跳过，不假装绿。

const search = process.argv[2] || '';

function makeClassList(el) {
  const set = new Set();
  const sync = () => { el.className = [...set].join(' '); };
  return {
    add(c) { set.add(c); sync(); },
    remove(c) { set.delete(c); sync(); },
    contains(c) { return set.has(c); },
  };
}

function matches(el, selector) {
  const parts = selector.split('.');
  const tag = parts[0];
  if (tag && el.tagName !== tag) return false;
  return parts.slice(1).every((c) => (el.className || '').split(/\s+/).includes(c));
}

function walk(el, out) {
  for (const child of el.children) {
    out.push(child);
    walk(child, out);
  }
  return out;
}

function makeEl(tag) {
  const el = {
    tagName: tag,
    id: '',
    className: '',
    hidden: false,
    textContent: '',
    children: [],
    listeners: {},
    attributes: {},
    offsetWidth: 0,
    innerText: '',   // 见文件头：未渲染元素上 innerText 不可信，故意留空串
  };
  el.classList = makeClassList(el);
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.appendChild = (child) => { el.children.push(child); return child; };
  el.append = (...kids) => { kids.forEach((k) => el.appendChild(k)); };
  el.addEventListener = (type, cb) => { (el.listeners[type] = el.listeners[type] || []).push(cb); };
  el.querySelector = (sel) => walk(el, []).find((n) => matches(n, sel)) || null;
  el.querySelectorAll = (sel) => walk(el, []).filter((n) => matches(n, sel));
  return el;
}

const html = makeEl('html');
const body = makeEl('body');
const messages = makeEl('section');
messages.id = 'messages';
const canvas = makeEl('canvas');
canvas.id = 'robotCanvas';
body.appendChild(messages);
body.appendChild(canvas);
html.appendChild(body);

const observers = [];
class MutationObserverShim {
  constructor(cb) { this.cb = cb; this.targets = []; observers.push(this); }
  observe(target, opts) { this.targets.push({ target, opts }); }
  disconnect() { this.targets = []; }
}

const doc = {
  readyState: 'complete',
  documentElement: html,
  body,
  getElementById(id) { return walk(html, []).find((n) => n.id === id) || null; },
  createElement(tag) { return makeEl(tag); },
  addEventListener() {},
};

globalThis.document = doc;
globalThis.window = { location: { search } };
globalThis.MutationObserver = MutationObserverShim;

await import('../../web/js/pet_mode.js');

// 模拟 chat.js 渲染一条带 heading + 正文 + 动作回执的助手消息，再触发观察器。
const article = makeEl('article');
article.className = 'message assistant';
const heading = makeEl('div');
heading.className = 'assistant-heading';
heading.textContent = 'StackChan';
const content = makeEl('div');
content.className = 'message-content';
content.textContent = '你好呀';
const receipt = makeEl('div');
receipt.className = 'action-receipt';
receipt.textContent = '点头 · 设备回报到位';
article.append(heading, content, receipt);
messages.appendChild(article);
for (const obs of observers) obs.cb();

const bubble = doc.getElementById('petBubble');
const bubbleTextNode = bubble ? bubble.querySelector('.pet-bubble-text') : null;
console.log(JSON.stringify({
  search,
  pet_class: html.classList.contains('pet'),
  body_pet_class: body.classList.contains('pet'),
  bubble_created: !!bubble,
  bubble_shown: bubble ? bubble.classList.contains('is-shown') : false,
  bubble_text: bubbleTextNode ? bubbleTextNode.textContent : '',
  observers: observers.length,
  observed: observers.reduce((n, o) => n + o.targets.length, 0),
  canvas_listeners: (canvas.listeners.click || []).length,
}));

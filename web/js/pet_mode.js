/**
 * 桌宠模式的判定与气泡实现（纯增量，不改默认模式任何行为）。
 *
 * 对外只暴露 initPetMode：判定不是 ?mode=pet 时当场返回，DOM 与事件一律不碰；
 * 判定成立时给 <html>/<body> 加 `pet` 类，由 css/pet.css 的 .pet 作用域规则把
 * 顶栏 / 菜单 / 摇杆 / 面板 / 聊天输入框 / 按钮 / 状态条全部藏掉。
 *
 * 气泡不自己解析协议，也不新建消息通道：它只观察 #messages 里 chat.js 已经渲染好的
 * `article.message.assistant`，取最近一条文本上浮到小人头顶，约 6 秒淡出。
 * 点击画布重新显示上一条；不提供输入框（规格要求只保留小人与气泡）。
 */

export const PET_MODE_VALUE = 'pet';
/** 气泡停留时长：约 6 秒后自动淡出（规格「浮动气泡」）。 */
export const PET_BUBBLE_VISIBLE_MS = 6000;
/** 加在 <html>/<body> 上的类名，pet.css 全部规则的作用域。 */
export const PET_ROOT_CLASS = 'pet';

/** URL 参数 mode 是否等于 pet —— 只认这一个字面量。 */
export function isPetMode(search) {
  return new URLSearchParams(search || '').get('mode') === 'pet';
}


/** 取节点纯文本：统一走 `textContent`。
 *  桌宠模式下 `.messages` 被 pet.css 设成 display:none，未渲染元素上的 `innerText`
 *  各浏览器行为不一致（可能退化成空串），不依赖它。 */
function readText(node) {
  return ((node && node.textContent) || '').replace(/\s+/g, ' ').trim();
}

/** 最后一条非空助手回复正文；没有就返回空串。
 *  只读 `.message-content`：同一个 article 里还有 `.assistant-heading`（"StackChan"）
 *  和 `.action-receipt`（动作回执），整块取会把它们一起念进气泡。 */
export function latestAssistantText(messagesEl) {
  if (!messagesEl) return '';
  const nodes = messagesEl.querySelectorAll('article.message.assistant');
  for (let i = nodes.length - 1; i >= 0; i--) {
    const text = readText(nodes[i].querySelector('.message-content') || nodes[i]);
    if (text) return text;
  }
  return '';
}

/** 气泡节点：固定在画布上方，懒创建，默认 `is-shown` 缺席即透明不可点。 */
function ensureBubble(doc, mount) {
  const existing = doc.getElementById('petBubble');
  if (existing) return existing;
  const bubble = doc.createElement('div');
  bubble.id = 'petBubble';
  bubble.className = 'pet-bubble';
  bubble.setAttribute('role', 'status');
  bubble.setAttribute('aria-live', 'polite');
  bubble.hidden = true;
  const text = doc.createElement('p');
  text.className = 'pet-bubble-text';
  bubble.appendChild(text);
  mount.appendChild(bubble);
  return bubble;
}

function speak(bubble, text) {
  if (!bubble || !text) return;
  const node = bubble.querySelector('.pet-bubble-text');
  if (node) node.textContent = text;
  bubble.hidden = false;
  // 强制回流后再挂 is-shown，保证 CSS 过渡每次都从透明态起步（连续两次说话不会硬切）。
  void bubble.offsetWidth;
  bubble.classList.add('is-shown');
}

export function initPetMode(options = {}) {
  const { search, doc, messagesEl, robotCanvas } = options;
  if (!isPetMode(search)) return null;   // 默认模式：直接 return null，不加类、不注册监听。
  if (!doc || !messagesEl) return null;

  const root = doc.documentElement;
  root.classList.add(PET_ROOT_CLASS);
  doc.body?.classList.add(PET_ROOT_CLASS);
  const bubble = ensureBubble(doc, doc.body || root);
  let hideTimer = 0;

  const show = (text) => {
    if (!text) return;
    clearTimeout(hideTimer);
    speak(bubble, text);
    hideTimer = setTimeout(() => {
      bubble.classList.remove('is-shown');
      // 等淡出过渡结束再真正撤掉，避免读屏在淡出途中反复播报。
      hideTimer = setTimeout(() => { bubble.hidden = true; }, 420);
    }, PET_BUBBLE_VISIBLE_MS);
  };

  let lastSeen = '';
  const sync = () => {
    const text = latestAssistantText(messagesEl);
    if (!text || text === lastSeen) return;
    lastSeen = text;
    show(text);
  };

  // chat.js 的 renderProactive / finishReply 都是「改已有节点文本」而非新建节点，
  // 所以既要看子树变化（新消息）也要看文字变化（流式首句 → 终稿）。
  const observer = new MutationObserver(sync);
  observer.observe(messagesEl, { childList: true, subtree: true, characterData: true });

  robotCanvas?.addEventListener('click', () => show(lastSeen || latestAssistantText(messagesEl)));

  // 桌宠壳是无边框小窗：键盘不可达，也不需要滚动条位置记忆，统一收一下溢出。
  return { show, sync, destroy: () => { observer.disconnect(); clearTimeout(hideTimer); } };
}

// 自启动：index.html 只负责把本模块加载进来，没有别的调用方，所以模块自己点火。
// 模块脚本天然 defer（DOM 已解析）；仍按 readyState 兜一层，兼容被动态注入的场景。
// 默认 URL 下 initPetMode 当场返回 null：不加类、不建气泡、不注册任何监听。
if (typeof document !== 'undefined' && typeof window !== 'undefined') {
  const boot = () => initPetMode({
    search: window.location.search,
    doc: document,
    messagesEl: document.getElementById('messages'),
    robotCanvas: document.getElementById('robotCanvas'),
  });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
}

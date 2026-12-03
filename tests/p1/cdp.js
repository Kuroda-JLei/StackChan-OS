// 极简 Chrome DevTools Protocol 客户端。不装 puppeteer，减少依赖和版本漂移。
import { spawn } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  '/usr/bin/google-chrome',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
];

async function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

export async function launchChrome({ port = 9222, headless = true, chromePath } = {}) {
  const { existsSync } = await import('node:fs');
  const exe = chromePath || CHROME_CANDIDATES.find((p) => existsSync(p));
  if (!exe) throw new Error('找不到 Chrome/Edge，请用 --chrome 指定路径');

  const profile = await mkdtemp(path.join(os.tmpdir(), 'stackchan-cdp-'));
  const args = [
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-extensions',
    '--disable-background-networking',
    headless ? '--headless=new' : '',
    'about:blank',
  ].filter(Boolean);
  const proc = spawn(exe, args, { stdio: 'ignore', detached: false });

  let version = null;
  for (let i = 0; i < 100; i++) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) {
        version = await r.json();
        break;
      }
    } catch {
      /* 还没起来 */
    }
    await sleep(100);
  }
  if (!version) {
    proc.kill();
    throw new Error('Chrome 调试端口没起来');
  }
  return {
    proc,
    port,
    version,
    async close() {
      try {
        proc.kill();
      } catch {
        /* ignore */
      }
      await sleep(200);
      await rm(profile, { recursive: true, force: true }).catch(() => {});
    },
  };
}

export async function newPage(port, url) {
  const r = await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {
    method: 'PUT',
  });
  if (!r.ok) throw new Error(`创建标签页失败: ${r.status}`);
  return r.json();
}

export class CDP {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.listeners = new Map();
    ws.addEventListener('message', (ev) => this.#onMessage(ev.data));
  }

  static async connect(wsUrl) {
    const ws = new WebSocket(wsUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true });
      ws.addEventListener('error', () => reject(new Error('CDP 连接失败')), { once: true });
    });
    return new CDP(ws);
  }

  #onMessage(raw) {
    const msg = JSON.parse(raw);
    if (msg.id && this.pending.has(msg.id)) {
      const { resolve, reject } = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      if (msg.error) reject(new Error(`${msg.error.message} (${msg.error.code})`));
      else resolve(msg.result);
      return;
    }
    if (msg.method) {
      for (const cb of this.listeners.get(msg.method) || []) cb(msg.params);
    }
  }

  send(method, params = {}) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      setTimeout(() => {
        if (this.pending.delete(id)) reject(new Error(`${method} 超时`));
      }, 30000);
    });
  }

  once(method, timeout = 15000) {
    return new Promise((resolve, reject) => {
      const cb = (params) => {
        clearTimeout(timer);
        this.off(method, cb);
        resolve(params);
      };
      const timer = setTimeout(() => {
        this.off(method, cb);
        reject(new Error(`等待事件 ${method} 超时`));
      }, timeout);
      this.on(method, cb);
    });
  }

  on(method, cb) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(cb);
  }

  off(method, cb) {
    const list = this.listeners.get(method) || [];
    this.listeners.set(method, list.filter((f) => f !== cb));
  }

  close() {
    try {
      this.ws.close();
    } catch {
      /* ignore */
    }
  }
}

export async function openPage(port, url, { width = 1280, height = 800 } = {}) {
  const target = await newPage(port, 'about:blank');
  const cdp = await CDP.connect(target.webSocketDebuggerUrl);
  await cdp.send('Page.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Emulation.setDeviceMetricsOverride', {
    width,
    height,
    deviceScaleFactor: 1,
    mobile: false,
  });
  const loaded = cdp.once('Page.loadEventFired');
  await cdp.send('Page.navigate', { url });
  await loaded;
  return { cdp, targetId: target.id };
}

export async function evalJs(cdp, expression, { awaitPromise = true } = {}) {
  const res = await cdp.send('Runtime.evaluate', {
    expression,
    awaitPromise,
    returnByValue: true,
    userGesture: true,
  });
  if (res.exceptionDetails) {
    throw new Error(res.exceptionDetails.exception?.description || '页面脚本异常');
  }
  return res.result.value;
}

export async function sleepMs(ms) {
  await sleep(ms);
}

export const IPHONE_13 = { width: 390, height: 844, dpr: 3 };

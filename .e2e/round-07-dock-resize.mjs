import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile-resize');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9339;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-DOCK-RESIZE-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };

let ws;
let edgeProc;
let browserClosed = false;
const problems = [];

async function closeBrowser() {
  if (browserClosed) return;
  browserClosed = true;
  try { if (ws && ws.readyState === 1) ws.close(); } catch {}
  try { edgeProc?.kill(); } catch {}
  await sleep(700);
  try { await fs.rm(PROFILE, { recursive: true, force: true }); } catch {}
}

try {
  await fs.mkdir(E2E, { recursive: true });
  await fs.mkdir(DOCS, { recursive: true });
  await fs.rm(PROFILE, { recursive: true, force: true });
  const healthRes = await fetch(BASE + '/api/health');
  if (!healthRes.ok) throw new Error('学习服务不可用：' + healthRes.status);

  edgeProc = spawn(EDGE, [
    '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-extensions', '--disable-sync',
    `--remote-debugging-port=${CDP_PORT}`, `--user-data-dir=${PROFILE}`, '--window-size=1440,1000',
    BASE + '/#/knowledge',
  ], { stdio: 'ignore', windowsHide: true });

  let target = null;
  for (let i = 0; i < 150; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`, { signal: AbortSignal.timeout(1200) });
      const list = await res.json();
      target = list.find((t) => t.type === 'page' && t.url.startsWith(BASE));
      if (target?.webSocketDebuggerUrl) break;
    } catch {}
    await sleep(200);
  }
  assert(target, 'Edge CDP 页面未启动');

  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('WebSocket 连接超时')), 8000);
    ws.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
    ws.addEventListener('error', () => reject(new Error('WebSocket 连接失败')), { once: true });
  });

  let seq = 1;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {
    let msg;
    try { msg = JSON.parse(typeof ev.data === 'string' ? ev.data : Buffer.from(ev.data).toString('utf8')); } catch { return; }
    if (msg.id) {
      const p = pending.get(msg.id);
      if (p) {
        pending.delete(msg.id);
        if (msg.error) p.reject(new Error(msg.error.message || JSON.stringify(msg.error)));
        else p.resolve(msg.result);
      }
      return;
    }
    if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails;
      problems.push('PAGE EXCEPTION: ' + (d.exception?.description || d.text));
    } else if (msg.method === 'Log.entryAdded') {
      const e = msg.params.entry;
      if (e.level === 'error') problems.push(`LOG ERROR: ${e.text} ${e.url || ''}`);
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      problems.push('CONSOLE ERROR: ' + msg.params.args.map((a) => a.value ?? a.description ?? '').join(' '));
    } else if (msg.method === 'Network.responseReceived') {
      const r = msg.params.response;
      if (r.url.startsWith(BASE) && r.status >= 400) problems.push(`HTTP ${r.status}: ${r.url}`);
    }
  });

  function send(method, params = {}) {
    const id = seq++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (pending.delete(id)) reject(new Error(`CDP 超时：${method}`));
      }, 20000);
      pending.set(id, {
        resolve: (v) => { clearTimeout(timer); resolve(v); },
        reject: (e) => { clearTimeout(timer); reject(e); },
      });
      ws.send(JSON.stringify({ id, method, params }));
    });
  }

  await send('Runtime.enable');
  await send('Log.enable');
  await send('Page.enable');
  await send('Network.enable');
  await sleep(900);

  async function ev(expression) {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true, userGesture: true });
    if (r.exceptionDetails) throw new Error('页面脚本异常：' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    return r.result?.value;
  }
  async function waitFor(expression, label, timeout = 20000) {
    const started = Date.now();
    let lastErr = '';
    while (Date.now() - started < timeout) {
      try { if (await ev(`Boolean(${expression})`)) return; } catch (e) { lastErr = e.message; }
      await sleep(150);
    }
    throw new Error(`等待超时（${label}）：${expression}${lastErr ? '；' + lastErr : ''}`);
  }
  const rect = (selector) => ev(`(() => { const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height }; })()`);
  const mouse = (type, x, y, extra = {}) => send('Input.dispatchMouseEvent', { type, x, y, ...extra });
  async function dragTo(targetX, targetY) {
    const h = await rect('[data-ai-dock-resize]');
    const x = h.left + h.width / 2;
    const y = h.top + h.height / 2;
    await mouse('mouseMoved', x, y);
    await mouse('mousePressed', x, y, { button: 'left', buttons: 1, clickCount: 1 });
    await mouse('mouseMoved', (x + targetX) / 2, (y + targetY) / 2, { button: 'left', buttons: 1 });
    await sleep(60);
    await mouse('mouseMoved', targetX, targetY, { button: 'left', buttons: 1 });
    await sleep(80);
    await mouse('mouseReleased', targetX, targetY, { button: 'left', buttons: 0, clickCount: 1 });
    await sleep(220);
  }
  async function dragBy(dx, dy) {
    const h = await rect('[data-ai-dock-resize]');
    await dragTo(h.left + h.width / 2 + dx, h.top + h.height / 2 + dy);
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    const file = path.join(DOCS, name);
    await fs.writeFile(file, Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }

  await waitFor(`document.querySelector('#aiFab') && document.querySelector('#aiDock')`, 'AI 浮窗组件加载');
  await waitFor(`document.querySelector('.kp-card')`, '知识点页加载');
  await ev(`localStorage.removeItem('study.ai.dockSize'); document.querySelector('#aiFab').click()`);
  await waitFor(`!document.querySelector('#aiDock').hidden`, 'AI 小窗打开');
  await sleep(350);

  const initial = await rect('#aiDock');
  log(`初始尺寸：${initial.width.toFixed(0)} x ${initial.height.toFixed(0)}`);
  assert(Math.abs(initial.width - 410) < 2 && Math.abs(initial.height - 620) < 2, '默认尺寸应为 410 x 620');
  const handleInit = await rect('[data-ai-dock-resize]');
  assert(handleInit.width >= 20 && handleInit.height >= 20, '左上角拖拽手柄不可见');
  assert(await ev(`getComputedStyle(document.querySelector('[data-ai-dock-resize]')).cursor === 'nwse-resize'`), '手柄光标不是 nwse-resize');

  /* 真实鼠标拖拽：向左上拖动 150x95 */
  await dragBy(-150, -95);
  const expanded = await rect('#aiDock');
  log(`放大后尺寸：${expanded.width.toFixed(0)} x ${expanded.height.toFixed(0)}`);
  assert(expanded.width > initial.width + 130, '拖拽后宽度没有增大');
  assert(expanded.height > initial.height + 75, '拖拽后高度没有增大');
  assert(Math.abs(expanded.right - initial.right) < 2, '右边缘应固定（以右上角为锚点）');
  assert(Math.abs(expanded.bottom - initial.bottom) < 2, '下边缘应固定（以右上角为锚点）');
  assert(Math.abs(await ev(`Number(document.documentElement.style.getPropertyValue('--ai-dock-width').replace('px',''))`) - expanded.width) < 1, 'CSS 变量未同步宽度');

  const savedAfterDrag = await ev(`JSON.parse(localStorage.getItem('study.ai.dockSize') || 'null')`);
  assert(savedAfterDrag && Math.abs(savedAfterDrag.width - expanded.width) < 2 && Math.abs(savedAfterDrag.height - expanded.height) < 2, '拖拽尺寸未写入 localStorage');
  log('拖拽放大、锚点与 localStorage 持久化通过');

  await shot('ui-ai-dock-resize.png');

  /* 刷新后尺寸仍保留 */
  await send('Page.reload', { ignoreCache: true });
  await sleep(1300);
  await waitFor(`document.querySelector('#aiFab') && document.querySelector('#aiDock')`, '刷新后浮窗组件加载');
  await waitFor(`document.querySelector('.kp-card')`, '刷新后知识点页加载');
  await ev(`document.querySelector('#aiFab').click()`);
  await waitFor(`!document.querySelector('#aiDock').hidden`, '刷新后重新打开小窗');
  await sleep(300);
  const restored = await rect('#aiDock');
  assert(Math.abs(restored.width - expanded.width) < 2 && Math.abs(restored.height - expanded.height) < 2, '刷新后未恢复上次拖拽尺寸');
  log('刷新后尺寸持久化通过');

  /* 键盘微调与复位 */
  await ev(`document.querySelector('[data-ai-dock-resize]').focus()`);
  await ev(`document.querySelector('[data-ai-dock-resize]').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', shiftKey: true, bubbles: true, cancelable: true }))`);
  await ev(`document.querySelector('[data-ai-dock-resize]').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', shiftKey: true, bubbles: true, cancelable: true }))`);
  await sleep(120);
  const afterKey = await rect('#aiDock');
  assert(afterKey.width > restored.width + 34, '方向键微调未增大宽度');
  assert(afterKey.height > restored.height + 34, '方向键微调未增高高度');
  log('键盘方向键微调通过');
  await ev(`document.querySelector('[data-ai-dock-resize]').dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true }))`);
  await sleep(150);
  const afterHome = await rect('#aiDock');
  assert(Math.abs(afterHome.width - 410) < 2 && Math.abs(afterHome.height - 620) < 2, 'Home 未恢复默认尺寸');
  assert(await ev(`localStorage.getItem('study.ai.dockSize') === null`), 'Home 复位未清除本地尺寸缓存');
  log('Home 复位通过');

  /* 拖到超出范围：应限制在最小尺寸 320x360，且不出界 */
  await dragTo(1435, 995);
  const shrunk = await rect('#aiDock');
  log(`缩小到极限：${shrunk.width.toFixed(0)} x ${shrunk.height.toFixed(0)}`);
  assert(Math.abs(shrunk.width - 320) < 3 && Math.abs(shrunk.height - 360) < 3, '最小尺寸限制应为 320 x 360');
  assert(shrunk.left >= 0 && shrunk.top >= 0 && shrunk.right <= 1441 && shrunk.bottom <= 1001, '小窗被拖出视口');
  log('最小尺寸与视口边界限制通过');

  /* 移动端断点：清空内联尺寸并隐藏手柄 */
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await sleep(500);
  const mobile = await ev(`(() => { const d = document.querySelector('#aiDock'); const h = document.querySelector('[data-ai-dock-resize]'); const r = d.getBoundingClientRect(); return { handle: getComputedStyle(h).display, inlineWidth: d.style.width, inlineHeight: d.style.height, width: r.width, innerWidth: window.innerWidth }; })()`);
  assert(mobile.handle === 'none', '移动端应隐藏拖拽手柄');
  assert(mobile.inlineWidth === '' && mobile.inlineHeight === '', '移动端应清除内联尺寸，改用自适应布局');
  assert(mobile.width <= 390 && mobile.width > 300, '移动端小窗宽度异常');
  log('移动端自适应布局通过');
  await send('Emulation.clearDeviceMetricsOverride');
  await sleep(500);
  const desktopBack = await rect('#aiDock');
  assert(Math.abs(desktopBack.width - 320) < 3 && Math.abs(desktopBack.height - 360) < 3, '回到桌面后未恢复已保存尺寸');

  /* 双击手柄恢复默认 */
  await ev(`document.querySelector('[data-ai-dock-resize]').dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true }))`);
  await sleep(150);
  const afterDbl = await rect('#aiDock');
  assert(Math.abs(afterDbl.width - 410) < 2 && Math.abs(afterDbl.height - 620) < 2, '双击未恢复默认尺寸');
  assert(await ev(`localStorage.getItem('study.ai.dockSize') === null`), '双击复位未清除本地尺寸缓存');
  await waitFor(`document.querySelector('#toastRoot')?.innerText.includes('已恢复默认窗口大小')`, '双击复位提示');
  log('双击手柄恢复默认通过');

  const fatal = problems.filter((p) => !p.includes('favicon'));
  if (fatal.length) throw new Error('页面错误：\n' + fatal.join('\n'));
  console.log('AI_DOCK_RESIZE_E2E_RESULT=PASS');
} catch (err) {
  console.error('AI_DOCK_RESIZE_E2E_RESULT=FAIL');
  console.error(err?.stack || err);
  if (problems.length) console.error('页面错误汇总：\n' + problems.join('\n'));
  process.exitCode = 1;
} finally {
  try { await closeBrowser(); } catch {}
  log('清理完成');
}

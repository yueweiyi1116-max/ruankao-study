import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile-move');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9340;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-DOCK-MOVE-E2E] ${s}`);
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
  async function dragPointer(x0, y0, x1, y1) {
    await mouse('mouseMoved', x0, y0);
    await mouse('mousePressed', x0, y0, { button: 'left', buttons: 1, clickCount: 1 });
    await mouse('mouseMoved', (x0 + x1) / 2, (y0 + y1) / 2, { button: 'left', buttons: 1 });
    await sleep(60);
    await mouse('mouseMoved', x1, y1, { button: 'left', buttons: 1 });
    await sleep(80);
    await mouse('mouseReleased', x1, y1, { button: 'left', buttons: 0, clickCount: 1 });
    await sleep(220);
  }
  async function dragHeadingBy(dx, dy) {
    const h = await rect('.ai-dock-heading');
    await dragPointer(h.left + h.width / 2, h.top + h.height / 2, h.left + h.width / 2 + dx, h.top + h.height / 2 + dy);
  }
  async function dragHeadingTo(x1, y1) {
    const h = await rect('.ai-dock-heading');
    await dragPointer(h.left + h.width / 2, h.top + h.height / 2, x1, y1);
  }
  async function dragHandleBy(dx, dy) {
    const h = await rect('[data-ai-dock-resize]');
    await dragPointer(h.left + h.width / 2, h.top + h.height / 2, h.left + h.width / 2 + dx, h.top + h.height / 2 + dy);
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    const file = path.join(DOCS, name);
    await fs.writeFile(file, Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }

  await waitFor(`document.querySelector('#aiFab') && document.querySelector('#aiDock')`, 'AI 浮窗组件加载');
  await waitFor(`document.querySelector('.kp-card')`, '知识点页加载');
  const vw = await ev(`window.innerWidth`);
  const vh = await ev(`window.innerHeight`);
  log(`视口：${vw} x ${vh}`);
  await ev(`localStorage.removeItem('study.ai.dockSize'); localStorage.removeItem('study.ai.dockPos'); document.querySelector('#aiFab').click()`);
  await waitFor(`!document.querySelector('#aiDock').hidden`, 'AI 小窗打开');
  await sleep(350);

  const initial = await rect('#aiDock');
  log(`初始位置：left=${initial.left.toFixed(0)}, top=${initial.top.toFixed(0)}, ${initial.width.toFixed(0)}x${initial.height.toFixed(0)}`);
  assert(Math.abs((vw - initial.right) - 24) < 2 && Math.abs((vh - initial.bottom) - 86) < 2, '默认位置应为距右 24、距底 86');
  assert(await ev(`getComputedStyle(document.querySelector('.ai-dock-head')).cursor === 'grab'`), '标题栏光标不是 grab');

  /* 拖动标题栏移动小窗 */
  await dragHeadingBy(-260, -100);
  const moved = await rect('#aiDock');
  log(`拖动后位置：left=${moved.left.toFixed(0)}, top=${moved.top.toFixed(0)}, ${moved.width.toFixed(0)}x${moved.height.toFixed(0)}`);
  assert(Math.abs(moved.left - (initial.left - 260)) < 3, '拖动后水平位置不正确');
  assert(Math.abs(moved.top - (initial.top - 100)) < 3, '拖动后垂直位置不正确');
  assert(Math.abs(moved.width - initial.width) < 1 && Math.abs(moved.height - initial.height) < 1, '移动位置不应改变尺寸');
  const posAfterMove = await ev(`JSON.parse(localStorage.getItem('study.ai.dockPos') || 'null')`);
  assert(posAfterMove && Math.abs(posAfterMove.right - (vw - moved.right)) < 2 && Math.abs(posAfterMove.bottom - (vh - moved.bottom)) < 2, '移动位置未写入 localStorage');
  log('标题栏拖动与 localStorage 位置持久化通过');

  await shot('ui-ai-dock-move.png');

  /* 刷新后位置仍保留，小窗开关不重置位置 */
  await send('Page.reload', { ignoreCache: true });
  await sleep(1300);
  await waitFor(`document.querySelector('#aiFab') && document.querySelector('#aiDock')`, '刷新后浮窗组件加载');
  await waitFor(`document.querySelector('.kp-card')`, '刷新后知识点页加载');
  await ev(`document.querySelector('#aiFab').click()`);
  await waitFor(`!document.querySelector('#aiDock').hidden`, '刷新后重新打开小窗');
  await sleep(300);
  const restored = await rect('#aiDock');
  assert(Math.abs(restored.left - moved.left) < 2 && Math.abs(restored.top - moved.top) < 2, '刷新后未恢复上次位置');
  log('刷新后位置持久化通过');

  await ev(`document.querySelector('[data-ai-dock-action="close"]').click()`);
  await waitFor(`document.querySelector('#aiDock').hidden`, '点击关闭按钮收起小窗');
  const posAfterClose = await ev(`JSON.parse(localStorage.getItem('study.ai.dockPos') || 'null')`);
  assert(posAfterClose && Math.abs(posAfterClose.right - (vw - restored.right)) < 2 && Math.abs(posAfterClose.bottom - (vh - restored.bottom)) < 2, '点击标题栏按钮不应改变已保存位置');
  await ev(`document.querySelector('#aiFab').click()`);
  await waitFor(`!document.querySelector('#aiDock').hidden`, '重新打开小窗');
  await sleep(200);
  const afterReopen = await rect('#aiDock');
  assert(Math.abs(afterReopen.left - restored.left) < 2 && Math.abs(afterReopen.top - restored.top) < 2, '关闭再打开后位置不应重置');
  log('标题栏按钮点击与开关小窗不影响位置通过');

  /* 移动后仍可拖拽改大小，且右/下边缘保持锚定 */
  const beforeResize = await rect('#aiDock');
  const posBeforeResize = await ev(`JSON.parse(localStorage.getItem('study.ai.dockPos') || 'null')`);
  await dragHandleBy(-80, -50);
  const afterResize = await rect('#aiDock');
  assert(afterResize.width > beforeResize.width + 68 && afterResize.height > beforeResize.height + 38, '移动后拖拽手柄未正确放大');
  assert(Math.abs(afterResize.right - beforeResize.right) < 2 && Math.abs(afterResize.bottom - beforeResize.bottom) < 2, '移动后改大小应保持右/下边缘不动');
  const posAfterResize = await ev(`JSON.parse(localStorage.getItem('study.ai.dockPos') || 'null')`);
  assert(posAfterResize && Math.abs(posAfterResize.right - posBeforeResize.right) < 2 && Math.abs(posAfterResize.bottom - posBeforeResize.bottom) < 2, '改大小不应改变位置锚点');
  log('移动后拖拽改大小与锚点保持通过');

  /* 拖到右下、左上边界：应限制在视口内留 8px 边距 */
  await dragHeadingTo(vw - 3, vh - 3);
  const bottomRight = await rect('#aiDock');
  assert(Math.abs((vw - bottomRight.right) - 8) < 2 && Math.abs((vh - bottomRight.bottom) - 8) < 2, '拖到右下角应被限制在 8px 边距');
  const posBR = await ev(`JSON.parse(localStorage.getItem('study.ai.dockPos') || 'null')`);
  assert(posBR && Math.abs(posBR.right - 8) < 2 && Math.abs(posBR.bottom - 8) < 2, '边界位置未更新到 localStorage');
  log('右下边界限制通过');

  await dragHeadingTo(2, 2);
  const topLeft = await rect('#aiDock');
  assert(Math.abs(topLeft.left - 8) < 2 && Math.abs(topLeft.top - 8) < 2, '拖到左上角应被限制在 8px 边距');
  log('左上边界限制通过');

  /* 有保存位置时切到移动端：清空内联定位与尺寸，切回桌面恢复保存位置 */
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await sleep(500);
  const mobile = await ev(`(() => { const d = document.querySelector('#aiDock'); const r = d.getBoundingClientRect(); return { right: d.style.right, bottom: d.style.bottom, left: d.style.left, width: d.style.width, rectWidth: r.width, innerWidth: window.innerWidth }; })()`);
  assert(mobile.right === '' && mobile.bottom === '' && mobile.left === '' && mobile.width === '', '移动端应清空内联位置与宽度');
  assert(mobile.rectWidth <= 390 && mobile.rectWidth > 300, '移动端小窗宽度异常');
  await send('Emulation.clearDeviceMetricsOverride');
  await sleep(500);
  const desktopBack = await rect('#aiDock');
  assert(Math.abs(desktopBack.left - 8) < 2 && Math.abs(desktopBack.top - 8) < 2, '切回桌面后未恢复已保存位置');
  log('移动端清空内联定位与桌面恢复通过');

  const fatal = problems.filter((p) => !p.includes('favicon'));
  if (fatal.length) throw new Error('页面错误：\n' + fatal.join('\n'));
  console.log('AI_DOCK_MOVE_E2E_RESULT=PASS');
} catch (err) {
  console.error('AI_DOCK_MOVE_E2E_RESULT=FAIL');
  console.error(err?.stack || err);
  if (problems.length) console.error('页面错误汇总：\n' + problems.join('\n'));
  process.exitCode = 1;
} finally {
  try { await closeBrowser(); } catch {}
  log('清理完成');
}

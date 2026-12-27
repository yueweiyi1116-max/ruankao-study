import { spawn, spawnSync } from 'node:child_process';
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-14-ai-stream');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9346);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-STREAM-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };

async function api(p, method = 'GET', body) {
  const res = await fetch(BASE + p, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data;
  try { data = text ? JSON.parse(text) : {}; } catch { data = text; }
  if (!res.ok) throw new Error(`${method} ${p} -> ${res.status} ${text.slice(0, 300)}`);
  return data;
}

const mockLog = [];
const mock = http.createServer((req, res) => {
  let raw = '';
  req.on('data', (c) => { raw += c; });
  req.on('end', async () => {
    let payload = {};
    try { payload = JSON.parse(raw || '{}'); } catch {}
    mockLog.push(payload);
    const messages = payload.messages || [];
    const userText = [...messages].reverse().find((m) => m.role === 'user')?.content || '';
    if (userText.includes('触发流式错误')) {
      res.writeHead(500, { 'Content-Type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify({ error: { message: 'mock-ui-stream-failure' } }));
      return;
    }
    res.writeHead(200, {
      'Content-Type': 'text/event-stream; charset=utf-8',
      'Cache-Control': 'no-cache',
      'Connection': 'keep-alive',
    });
    const send = (obj) => res.write('data: ' + JSON.stringify(obj) + '\n\n');
    send({ choices: [{ index: 0, delta: { reasoning_content: '先想一想，' } }] });
    await sleep(1000);
    send({ choices: [{ index: 0, delta: { reasoning_content: '再核对公式。' } }] });
    await sleep(260);
    send({ choices: [{ index: 0, delta: { content: '### 流式回答\n\n第一段' } }] });
    await sleep(1800);
    send({ choices: [{ index: 0, delta: { content: '，第二段完成。' } }] });
    await sleep(180);
    send({ choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] });
    res.write('data: [DONE]\n\n');
    res.end();
  });
});
await new Promise((resolve) => mock.listen(0, '127.0.0.1', resolve));
const MOCK_BASE = `http://127.0.0.1:${mock.address().port}/v1`;
log('mock SSE AI: ' + MOCK_BASE);

let edgeProc;
let ws;
let browserClosed = false;
const problems = [];
const baselineConvIds = new Set();
let activeRoute = null;
let originalRoute = null;

async function closeBrowser() {
  if (browserClosed) return;
  browserClosed = true;
  try { if (ws && ws.readyState === 1) ws.close(); } catch {}
  try { if (process.platform === 'win32' && edgeProc?.pid) spawnSync('taskkill', ['/PID', String(edgeProc.pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true }); } catch {}
  try { edgeProc?.kill(); } catch {}
  await sleep(700);
  try { await fs.rm(PROFILE, { recursive: true, force: true }); } catch {}
}

try {
  await fs.mkdir(E2E, { recursive: true });
  await fs.mkdir(DOCS, { recursive: true });
  await fs.rm(PROFILE, { recursive: true, force: true });
  await api('/api/health');
  const baselineConvs = (await api('/api/ai/conversations')).items || [];
  for (const c of baselineConvs) baselineConvIds.add(c.id);
  const routeData = await api('/api/ai/routes');
  activeRoute = (routeData.items || []).find((r) => r.is_active);
  assert(activeRoute, '没有当前生效的 AI 路由');
  originalRoute = {
    base_url: activeRoute.base_url,
    model: activeRoute.model,
    temperature: activeRoute.temperature,
    max_tokens: activeRoute.max_tokens,
    retrieval_mode: activeRoute.retrieval_mode,
  };
  await api(`/api/ai/routes/${activeRoute.id}`, 'PUT', {
    base_url: MOCK_BASE, model: 'mock-ui-stream', temperature: 0.2, max_tokens: 512,
    retrieval_mode: 'auto',
  });
  log(`临时路由 #${activeRoute.id}：SSE 模拟服务，auto 模式`);

  edgeProc = spawn(EDGE, [
    '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-extensions', '--disable-sync',
    `--remote-debugging-port=${CDP_PORT}`, `--user-data-dir=${PROFILE}`, '--window-size=1440,1000', BASE,
  ], { stdio: 'ignore', windowsHide: true });

  let target = null;
  for (let i = 0; i < 100; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
      target = list.find((t) => t.type === 'page' && t.url.startsWith(BASE)) || list.find((t) => t.type === 'page');
      if (target?.webSocketDebuggerUrl) break;
    } catch {}
    await sleep(200);
  }
  assert(target, 'Edge CDP 页面未启动');

  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true });
    ws.addEventListener('error', () => reject(new Error('WebSocket 连接失败')), { once: true });
  });

  let seq = 1;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {
    let msg;
    try { msg = JSON.parse(typeof ev.data === 'string' ? ev.data : Buffer.from(ev.data).toString('utf8')); } catch { return; }
    if (msg.id) {
      const p = pending.get(msg.id);
      if (p) { pending.delete(msg.id); if (msg.error) p.reject(new Error(msg.error.message || JSON.stringify(msg.error))); else p.resolve(msg.result); }
      return;
    }
    if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails;
      problems.push('PAGE EXCEPTION: ' + (d.exception?.description || d.text));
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
      pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });
  }
  await send('Runtime.enable');
  await send('Page.enable');
  await send('Network.enable');
  await send('Page.navigate', { url: BASE });
  await sleep(1400);

  async function ev(expression) {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true, userGesture: true });
    if (r.exceptionDetails) throw new Error('页面脚本异常：' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    return r.result?.value;
  }
  async function waitFor(expression, label, timeout = 15000) {
    const started = Date.now();
    let lastErr = '';
    while (Date.now() - started < timeout) {
      try { if (await ev(`Boolean(${expression})`)) return; } catch (e) { lastErr = e.message; }
      await sleep(120);
    }
    throw new Error(`等待超时（${label}）：${expression}${lastErr ? '；' + lastErr : ''}`);
  }
  async function go(hash, readyExpr, label) {
    await ev(`location.hash = ${JSON.stringify(hash)}`);
    await waitFor(readyExpr, label || hash);
    await sleep(250);
  }
  async function setVal(selector, value) {
    const ok = await ev(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.value = ${JSON.stringify(value)}; el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
    assert(ok, '找不到输入框 ' + selector);
  }
  async function click(selector) {
    const ok = await ev(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.click(); return true; })()`);
    assert(ok, '找不到按钮 ' + selector);
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    await fs.writeFile(path.join(DOCS, name), Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }

  /* 1. 完整页面：流式增量显示 + Markdown 收尾 */
  await go('#/ai', `document.querySelector('#ai-form')`, 'AI 页面');
  await setVal('#aiInput', '流式页面测试：哈希表');
  await ev(`document.querySelector('#ai-form').requestSubmit()`);
  await waitFor(`document.querySelector('#aiMessages')?.innerText.includes('流式页面测试：哈希表')`, '页面用户消息');
  await waitFor(`document.querySelector('#aiMessages .ai-msg.streaming .ai-thinking-body')?.textContent.includes('先想一想')`, '页面思考过程首段');
  assert(await ev(`document.querySelector('#aiMessages .ai-msg.streaming .ai-thinking')?.open === true`), '流式思考过程默认未展开');
  await shot('ui-ai-thinking.png');
  await ev(`document.querySelector('#aiMessages .ai-msg.streaming .ai-thinking summary')?.click()`);
  await waitFor(`document.querySelector('#aiMessages .ai-msg.streaming .ai-thinking-body')?.textContent.includes('再核对公式')`, '页面思考过程增量');
  const pageThink = await ev(`(() => { const d = document.querySelector('#aiMessages .ai-msg.streaming .ai-thinking'); return d ? { open: d.open, body: d.querySelector('.ai-thinking-body')?.textContent || '' } : null; })()`);
  assert(pageThink && pageThink.open === false && pageThink.body.includes('先想一想') && pageThink.body.includes('再核对公式'), '折叠后思考过程仍持续更新且不自动展开');
  log('完整页面思考过程实时透传、可折叠且不抢开通过');
  await waitFor(`document.querySelector('#aiMessages .ai-msg.streaming .ai-stream-text')?.innerText.includes('第一段')`, '页面首个流式分片');
  const pagePartial = await ev(`document.querySelector('#aiMessages .ai-msg.streaming .ai-stream-text')?.innerText || ''`);
  assert(pagePartial.includes('第一段') && !pagePartial.includes('第二段完成'), '页面没有增量渲染流式分片');
  assert((await ev(`document.querySelector('#aiSendBtn')?.textContent.trim()`)) === '回答中…', '流式过程中发送按钮未禁用');
  log('完整页面流式第一段已渲染（增量）');
  await shot('ui-ai-stream.png');
  await waitFor(`document.querySelector('#aiMessages .ai-msg.assistant:not(.streaming) .ai-bubble h3')?.innerText.includes('流式回答')`, '页面最终 Markdown 渲染', 20000);
  await waitFor(`document.querySelector('#aiSendBtn')?.textContent.trim() === '发送'`, '页面流式结束');
  const pageFinal = await ev(`document.querySelector('#aiMessages .ai-msg.assistant:not(.streaming) .ai-bubble')?.innerText || ''`);
  assert(pageFinal.includes('第一段') && pageFinal.includes('第二段完成'), '页面最终回答不完整');
  assert(!pageFinal.includes('###'), '页面最终回答未把 Markdown 渲染为 HTML');
  const pageHistoryThink = await ev(`(() => { const d = document.querySelector('#aiMessages .ai-msg.assistant:not(.streaming) .ai-thinking'); return d ? { open: d.open, body: d.querySelector('.ai-thinking-body')?.textContent || '' } : null; })()`);
  assert(pageHistoryThink && pageHistoryThink.open === false && pageHistoryThink.body.includes('先想一想') && pageHistoryThink.body.includes('再核对公式'), '完整页面历史思考过程缺失或未保持折叠');
  log('完整页面流式回答与 Markdown 收尾通过');

  /* 2. 悬浮小窗：从知识点带入上下文并流式显示 */
  await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 0`, '知识点目录');
  await ev(`document.querySelector('.kp-card').click()`);
  await waitFor(`document.querySelector('#modalRoot [data-action="ask-ai-knowledge"]')`, '知识点问答入口');
  await click('#modalRoot [data-action="ask-ai-knowledge"]');
  await waitFor(`!document.querySelector('#aiDock')?.hidden && document.querySelector('#aiDock .ai-context-label')`, 'AI 小窗带上下文打开');
  await waitFor(`document.querySelector('#aiDockInput') && !document.querySelector('#aiDockInput').disabled`, 'AI 小窗输入框就绪');
  await setVal('#aiDockInput', '流式小窗测试：哈希表');
  await ev(`document.querySelector('#aiDockForm').requestSubmit()`);
  await waitFor(`document.querySelector('#aiDockMessages')?.innerText.includes('流式小窗测试：哈希表')`, '小窗用户消息');
  await waitFor(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-thinking-body')?.textContent.includes('先想一想')`, '小窗思考过程首段');
  assert(await ev(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-thinking')?.open === true`), '小窗流式思考过程默认未展开');
  await ev(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-thinking summary')?.click()`);
  await waitFor(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-thinking-body')?.textContent.includes('再核对公式')`, '小窗思考过程增量');
  const dockThink = await ev(`(() => { const d = document.querySelector('#aiDockMessages .ai-msg.streaming .ai-thinking'); return d ? { open: d.open, body: d.querySelector('.ai-thinking-body')?.textContent || '' } : null; })()`);
  assert(dockThink && dockThink.open === false && dockThink.body.includes('先想一想') && dockThink.body.includes('再核对公式'), '小窗折叠后思考过程仍持续更新且不自动展开');
  log('小窗思考过程实时透传、可折叠且不抢开通过');
  await waitFor(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-stream-text')?.innerText.includes('第一段')`, '小窗首个流式分片');
  const dockPartial = await ev(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-stream-text')?.innerText || ''`);
  assert(dockPartial.includes('第一段') && !dockPartial.includes('第二段完成'), '小窗没有增量渲染流式分片');
  assert((await ev(`document.querySelector('#aiDockSendBtn')?.textContent.trim()`)) === '回答中…', '小窗流式过程中发送按钮未禁用');
  log('小窗流式第一段已渲染（增量）');
  await waitFor(`document.querySelector('#aiDockMessages .ai-msg.assistant:not(.streaming) .ai-bubble h3')?.innerText.includes('流式回答')`, '小窗最终 Markdown 渲染', 20000);
  await waitFor(`document.querySelector('#aiDockSendBtn')?.textContent.trim() === '发送'`, '小窗流式结束');
  const dockFinal = await ev(`document.querySelector('#aiDockMessages .ai-msg.assistant:not(.streaming) .ai-bubble')?.innerText || ''`);
  assert(dockFinal.includes('第一段') && dockFinal.includes('第二段完成'), '小窗最终回答不完整');
  assert(!dockFinal.includes('###'), '小窗最终回答未把 Markdown 渲染为 HTML');
  const dockHistoryThink = await ev(`(() => { const d = document.querySelector('#aiDockMessages .ai-msg.assistant:not(.streaming) .ai-thinking'); return d ? { open: d.open, body: d.querySelector('.ai-thinking-body')?.textContent || '' } : null; })()`);
  assert(dockHistoryThink && dockHistoryThink.open === false && dockHistoryThink.body.includes('先想一想') && dockHistoryThink.body.includes('再核对公式'), '小窗历史思考过程缺失或未保持折叠');
  await shot('ui-ai-stream-dock.png');
  log('小窗流式回答与 Markdown 收尾通过');

  /* 3. 完整页面：错误事件不丢用户消息且恢复输入 */
  await go('#/ai', `document.querySelector('#ai-form')`, '返回 AI 页面');
  await ev(`document.querySelector('.ai-history [data-action="ai-new"]')?.click()`);
  await waitFor(`document.querySelector('#aiMessages') && !document.querySelector('.ai-msg.streaming')`, '新建对话');
  await setVal('#aiInput', '触发流式错误');
  await ev(`document.querySelector('#ai-form').requestSubmit()`);
  await waitFor(`document.querySelector('.ai-composer-wrap .ai-error')?.innerText.includes('HTTP 500')`, '流式错误提示');
  await waitFor(`document.querySelector('#aiSendBtn')?.textContent.trim() === '发送'`, '流式错误后按钮恢复');
  const errText = await ev(`document.querySelector('.ai-composer-wrap .ai-error')?.innerText || ''`);
  assert(errText.includes('mock-ui-stream-failure'), '流式错误信息未透传上游错误');
  const errMsgHtml = await ev(`document.querySelector('#aiMessages')?.innerText || ''`);
  assert(errMsgHtml.includes('触发流式错误'), '流式错误后用户消息丢失');
  log('流式 error 事件 UI 提示通过');

  assert(problems.length === 0, '页面存在异常：' + problems.join(' | '));
  log('AI_STREAM_E2E_RESULT=PASS');
} finally {
  try { await closeBrowser(); } catch {}
  try { mock.close(); } catch {}
  try {
    const list = await api('/api/ai/conversations');
    for (const c of (list.items || [])) {
      if (!baselineConvIds.has(c.id)) await api(`/api/ai/conversations/${c.id}`, 'DELETE');
    }
    if (activeRoute && originalRoute) {
      await api(`/api/ai/routes/${activeRoute.id}`, 'PUT', originalRoute);
      log(`已恢复路由 #${activeRoute.id} 原配置`);
    }
  } catch (e) {
    console.error('清理失败：', e.message);
  }
  log('清理完成');
}

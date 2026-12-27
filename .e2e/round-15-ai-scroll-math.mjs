import { spawn, spawnSync } from 'node:child_process';
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-15-ai-scroll-math');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9347);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-SCROLL-MATH-E2E] ${s}`);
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

const filler = (prefix) => Array.from({ length: 18 }, (_, i) => `${prefix}第 ${i + 1} 段：这里是用于验证滚动位置不会被流式增量拉到底部的较长说明文字。`).join('\n\n');
const formula = '$k$ 需满足 $2^k \\ge n + k + 1$ [1][4]';
const firstChunk = (title) => `### ${title}\n\n公式首段：${formula}\n\n$$\\frac{a+b}{c}$$\n\n${filler(title)}\n\n`;
const tailChunk = (title) => `尾段：${title} 第二段完成，公式仍为 $k$ 与 $2^k \\ge n + k + 1$。`;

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
    if (userText.includes('预置长回答')) {
      send({ choices: [{ index: 0, delta: { content: firstChunk('预置长回答') + tailChunk('预置长回答') } }] });
      send({ choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] });
      res.write('data: [DONE]\n\n');
      res.end();
      return;
    }
    send({ choices: [{ index: 0, delta: { reasoning_content: '先想一想' } }] });
    await sleep(150);
    if (userText.includes('小窗滚动公式测试')) {
      send({ choices: [{ index: 0, delta: { content: firstChunk('小窗滚动公式验证') } }] });
      await sleep(1800);
      send({ choices: [{ index: 0, delta: { content: tailChunk('小窗滚动公式验证') } }] });
    } else {
      send({ choices: [{ index: 0, delta: { content: firstChunk('滚动公式验证') } }] });
      await sleep(1800);
      send({ choices: [{ index: 0, delta: { content: tailChunk('滚动公式验证') } }] });
    }
    await sleep(100);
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
    base_url: MOCK_BASE, model: 'mock-ui-scroll-math', temperature: 0.2, max_tokens: 1024,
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

  /* 0. 直接验证 Markdown/LaTeX 渲染器 */
  const inlineSample = await ev(`mdToHtml(${JSON.stringify('$k$ 需满足 $2^k \\ge n + k + 1$ [1][4]')})`);
  assert(inlineSample.includes('mathtex') && inlineSample.includes('≥') && inlineSample.includes('<sup>k</sup>'), '行内公式未正确渲染：' + inlineSample);
  assert(!inlineSample.includes('$') && inlineSample.includes('[1][4]'), '行内公式仍残留原始美元符或引用丢失：' + inlineSample);
  const displaySample = await ev(`mdToHtml(${JSON.stringify('$$\\frac{a+b}{c} + \\sqrt{n}$$')})`);
  assert(displaySample.includes('math-block') && displaySample.includes('math-frac') && displaySample.includes('math-sqrt'), '块级公式/分式/根号未正确渲染：' + displaySample);
  const currencySample = await ev(`mdToHtml(${JSON.stringify('价格 $5 到 $10，环境变量 $HOME 与 $PATH。')})`);
  assert(!currencySample.includes('mathtex') && currencySample.includes('$5') && currencySample.includes('$HOME') && currencySample.includes('$PATH'), '货币/环境变量文本被误判为公式：' + currencySample);
  log('LaTeX 行内/块级公式渲染通过');

  /* 1. 完整页面：流式只锚定回答开头，不跟随滚动；用户上滚后保持位置 */
  await go('#/ai', `document.querySelector('#ai-form')`, 'AI 页面');
  await ev(`document.querySelector('.ai-history [data-action="ai-new"]')?.click()`);
  await waitFor(`document.querySelector('#aiMessages') && !document.querySelector('.ai-msg.streaming')`, '新建对话');
  await setVal('#aiInput', '预置长回答');
  await ev(`document.querySelector('#ai-form').requestSubmit()`);
  await waitFor(`document.querySelector('#aiMessages .ai-msg.assistant:not(.streaming) .ai-bubble h3')?.innerText.includes('预置长回答')`, '预置长回答完成', 20000);
  await waitFor(`document.querySelector('#aiSendBtn')?.textContent.trim() === '发送'`, '预置回答结束');

  await setVal('#aiInput', '滚动公式测试');
  await ev(`document.querySelector('#ai-form').requestSubmit()`);
  await waitFor(`document.querySelector('#aiMessages .ai-msg.streaming .ai-stream-text')?.innerText.includes('公式首段')`, '页面首个流式分片', 15000);
  const pageStart = await ev(`(() => { const root = document.querySelector('#aiMessages'); const pending = root.querySelector('.ai-msg.streaming'); const rr = root.getBoundingClientRect(); const pr = pending.getBoundingClientRect(); return { scrollTop: root.scrollTop, max: root.scrollHeight - root.clientHeight, answerTop: pr.top - rr.top }; })()`);
  assert(pageStart.max > 120, '测试页面内容不足以产生滚动：' + JSON.stringify(pageStart));
  assert(pageStart.scrollTop < pageStart.max - 30, '流式开始时不应直接锁死在最底部：' + JSON.stringify(pageStart));
  assert(Math.abs(pageStart.answerTop - 8) <= 2, '回答开头未贴近视口顶部：' + JSON.stringify(pageStart));
  const pageStreamMath = await ev(`(() => { const el = document.querySelector('#aiMessages .ai-msg.streaming .ai-stream-text'); return { mathtex: el.querySelectorAll('.mathtex').length, frac: el.querySelectorAll('.math-frac').length, text: el.innerText, html: el.innerHTML }; })()`);
  assert(pageStreamMath.mathtex >= 2 && pageStreamMath.frac >= 1, '流式分片中公式未渲染：' + JSON.stringify(pageStreamMath).slice(0, 500));
  assert(!pageStreamMath.text.includes('$'), '流式分片仍显示原始 $：' + pageStreamMath.text.slice(0, 200));
  log('完整页面首个分片锚定回答开头，且公式已渲染');
  await shot('ui-ai-scroll-math.png');

  await ev(`document.querySelector('#aiMessages').scrollTop = 0`);
  await waitFor(`document.querySelector('#aiMessages .ai-msg.streaming .ai-stream-text, #aiMessages .ai-msg.assistant:not(.streaming) .ai-bubble')?.innerText.includes('尾段')`, '页面第二段流式内容', 15000);
  const pageDuring = await ev(`document.querySelector('#aiMessages').scrollTop`);
  assert(Math.abs(pageDuring) <= 2, '新分片到达时页面滚动位置被改变：scrollTop=' + pageDuring);
  await waitFor(`document.querySelector('#aiSendBtn')?.textContent.trim() === '发送'`, '页面流式结束', 20000);
  const pageEnd = await ev(`(() => { const root = document.querySelector('#aiMessages'); const bubble = root.querySelector('.ai-msg.assistant:not(.streaming):last-child .ai-bubble'); return { scrollTop: root.scrollTop, mathtex: bubble?.querySelectorAll('.mathtex').length || 0, frac: bubble?.querySelectorAll('.math-frac').length || 0, text: bubble?.innerText || '', html: bubble?.innerHTML || '' }; })()`);
  assert(Math.abs(pageEnd.scrollTop) <= 2, '流式收尾重绘后滚动位置跳走：scrollTop=' + pageEnd.scrollTop);
  assert(pageEnd.mathtex >= 2 && pageEnd.frac >= 1, '最终回答公式丢失：' + JSON.stringify(pageEnd).slice(0, 500));
  assert(pageEnd.text.includes('≥') && !pageEnd.text.includes('$'), '最终回答仍显示原始 LaTeX 或缺少 ≥：' + pageEnd.text.slice(0, 300));
  assert(pageEnd.html.includes('<sup>k</sup>'), '最终回答上标未渲染：' + pageEnd.html.slice(0, 400));
  log('完整页面：用户上滚后第二段与收尾均保持滚动位置，最终公式正确');

  /* 2. 悬浮小窗：同样不抢滚动条，公式流式/最终都渲染 */
  await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 0`, '知识点目录');
  await ev(`document.querySelector('.kp-card').click()`);
  await waitFor(`document.querySelector('#modalRoot [data-action="ask-ai-knowledge"]')`, '知识点问答入口');
  await click('#modalRoot [data-action="ask-ai-knowledge"]');
  await waitFor(`!document.querySelector('#aiDock')?.hidden && document.querySelector('#aiDock .ai-context-label')`, 'AI 小窗带上下文打开');
  await waitFor(`document.querySelector('#aiDockInput') && !document.querySelector('#aiDockInput').disabled`, 'AI 小窗输入框就绪');
  await setVal('#aiDockInput', '小窗滚动公式测试');
  await ev(`document.querySelector('#aiDockForm').requestSubmit()`);
  await waitFor(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-stream-text')?.innerText.includes('公式首段')`, '小窗首个流式分片', 15000);
  const dockStart = await ev(`(() => { const root = document.querySelector('#aiDockMessages'); const pending = root.querySelector('.ai-msg.streaming'); const rr = root.getBoundingClientRect(); const pr = pending.getBoundingClientRect(); return { scrollTop: root.scrollTop, max: root.scrollHeight - root.clientHeight, answerTop: pr.top - rr.top, mathtex: pending.querySelectorAll('.mathtex').length, frac: pending.querySelectorAll('.math-frac').length, text: pending.innerText }; })()`);
  assert(dockStart.max > 60, '小窗测试内容不足以产生滚动：' + JSON.stringify(dockStart));
  assert(dockStart.scrollTop < dockStart.max - 20, '小窗流式开始时不应直接锁死底部：' + JSON.stringify(dockStart));
  assert(dockStart.mathtex >= 2 && dockStart.frac >= 1, '小窗流式分片公式未渲染：' + JSON.stringify(dockStart).slice(0, 400));
  assert(!dockStart.text.includes('$'), '小窗流式仍显示原始 $：' + dockStart.text.slice(0, 200));
  await ev(`document.querySelector('#aiDockMessages').scrollTop = 0`);
  await waitFor(`document.querySelector('#aiDockMessages .ai-msg.streaming .ai-stream-text, #aiDockMessages .ai-msg.assistant:not(.streaming) .ai-bubble')?.innerText.includes('尾段')`, '小窗第二段流式内容', 15000);
  const dockDuring = await ev(`document.querySelector('#aiDockMessages').scrollTop`);
  assert(Math.abs(dockDuring) <= 2, '新分片到达时小窗滚动位置被改变：scrollTop=' + dockDuring);
  await waitFor(`document.querySelector('#aiDockSendBtn')?.textContent.trim() === '发送'`, '小窗流式结束', 20000);
  const dockEnd = await ev(`(() => { const root = document.querySelector('#aiDockMessages'); const bubble = root.querySelector('.ai-msg.assistant:not(.streaming):last-child .ai-bubble'); return { scrollTop: root.scrollTop, mathtex: bubble?.querySelectorAll('.mathtex').length || 0, frac: bubble?.querySelectorAll('.math-frac').length || 0, text: bubble?.innerText || '' }; })()`);
  assert(Math.abs(dockEnd.scrollTop) <= 2, '小窗流式收尾后滚动位置跳走：scrollTop=' + dockEnd.scrollTop);
  assert(dockEnd.mathtex >= 2 && dockEnd.frac >= 1, '小窗最终回答公式丢失：' + JSON.stringify(dockEnd).slice(0, 400));
  assert(dockEnd.text.includes('≥') && !dockEnd.text.includes('$'), '小窗最终回答仍显示原始 LaTeX：' + dockEnd.text.slice(0, 200));
  log('小窗：锚定开头、用户上滚后保持位置、流式/最终公式均正确');
  await shot('ui-ai-scroll-math-dock.png');

  assert(problems.length === 0, '页面存在异常：' + problems.join(' | '));
  log('AI_SCROLL_MATH_E2E_RESULT=PASS');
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

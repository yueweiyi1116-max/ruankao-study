import { spawn, spawnSync } from 'node:child_process';
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-04-retrieval');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9336);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-RETRIEVAL-E2E] ${s}`);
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

/* ---------- 本地模拟 OpenAI 兼容服务（auto 模式，不需要 tools） ---------- */
const mockLog = [];
const mock = http.createServer((req, res) => {
  let raw = '';
  req.on('data', (c) => { raw += c; });
  req.on('end', () => {
    let payload = {};
    try { payload = JSON.parse(raw || '{}'); } catch {}
    mockLog.push({ path: req.url, auth: req.headers.authorization || '', payload });
    const content = Number(payload.max_tokens) <= 64
      ? '连接正常'
      : '### 检索增强回答\n\n哈希表通过哈希函数把键映射到数组下标，平均查找复杂度为 **O(1)**，装填因子过高时冲突增多、性能下降。\n\n> 以上回答基于本地学习库检索结果生成（模拟）。';
    const body = { choices: [{ message: { role: 'assistant', content } }] };
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(body));
  });
});
await new Promise((resolve) => mock.listen(0, '127.0.0.1', resolve));
const MOCK_BASE = `http://127.0.0.1:${mock.address().port}/v1`;
log('mock AI: ' + MOCK_BASE);

let originalSettings = null;
const createdConversations = [];
const baselineConversationIds = new Set();
const problems = [];
let ws;
let edgeProc;
let browserClosed = false;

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
  originalSettings = await api('/api/settings');
  const baselineConvs = (await api('/api/ai/conversations')).items || [];
  for (const c of baselineConvs) baselineConversationIds.add(c.id);
  log('当前检索模式：' + originalSettings.ai_retrieval_mode);

  edgeProc = spawn(EDGE, [
    '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-extensions', '--disable-sync',
    `--remote-debugging-port=${CDP_PORT}`, `--user-data-dir=${PROFILE}`, '--window-size=1440,1000', BASE,
  ], { stdio: 'ignore', windowsHide: true });

  let target = null;
  for (let i = 0; i < 150; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`, { signal: AbortSignal.timeout(1200) });
      const list = await res.json();
      target = list.find((t) => t.type === 'page' && t.url.startsWith(BASE)) || list.find((t) => t.type === 'page');
      if (target?.webSocketDebuggerUrl) break;
    } catch {}
    await sleep(200);
  }
  assert(target, 'Edge CDP 页面未启动');
  log('CDP 页面已就绪');

  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('WebSocket 连接超时')), 8000);
    ws.addEventListener('open', () => { clearTimeout(timer); resolve(); }, { once: true });
    ws.addEventListener('error', () => reject(new Error('WebSocket 连接失败')), { once: true });
  });
  log('WebSocket 已连接');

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
    } else if (msg.method === 'Page.javascriptDialogOpening') {
      problems.push('NATIVE DIALOG: ' + msg.params.type + ' ' + msg.params.message);
      send('Page.handleJavaScriptDialog', { accept: false }).catch(() => {});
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
  log('CDP 域已启用，准备刷新');
  await send('Page.navigate', { url: BASE });
  await sleep(1400);
  log('页面刷新完成');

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
      await sleep(150);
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
  async function toastContains(text, timeout = 12000) {
    await waitFor(`document.querySelector('#toastRoot')?.innerText.includes(${JSON.stringify(text)})`, 'toast: ' + text, timeout);
  }
  async function shot(name, fullPage = false) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: fullPage });
    const file = path.join(DOCS, name);
    await fs.writeFile(file, Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }
  async function sendDockQuestion(text, expectReply) {
    await setVal('#aiDockInput', text);
    await ev(`document.querySelector('#aiDockForm').requestSubmit()`);
    await waitFor(`document.querySelector('#aiDockMessages')?.innerText.includes(${JSON.stringify(text)})`, '小窗用户消息显示');
    await waitFor(`document.querySelector('#aiDockMessages')?.innerText.includes(${JSON.stringify(expectReply)})`, '小窗 AI 回复显示', 20000);
    await waitFor(`document.querySelector('#aiDockSendBtn')?.textContent.trim() === '发送'`, '小窗 AI 回复完成');
  }

  /* 1. 设置页：选择 auto 模式并保存 */
  log('进入设置页');
  await go('#/settings', `document.querySelector('#ai-settings-card') && document.querySelector('#set-ai-retrieval')`, '设置页 AI 配置');
  log('设置页已加载');
  const modeOptions = await ev(`[...document.querySelector('#set-ai-retrieval').options].map(o => o.value)`);
  assert(['auto', 'tools', 'off'].every((m) => modeOptions.includes(m)), '设置页缺少检索模式选项');
  await setVal('#set-ai-base-url', MOCK_BASE);
  await setVal('#set-ai-model', 'mock-retrieval-model');
  await setVal('#set-ai-temp', '0.2');
  await setVal('#set-ai-tokens', '768');
  await setVal('#set-ai-retrieval', 'auto');
  await ev(`document.querySelector('#ai-settings-form').requestSubmit()`);
  await toastContains('AI 配置已保存');
  await waitFor(`document.querySelector('#set-ai-retrieval')?.value === 'auto'`, '检索模式回显 auto');
  let saved = await api('/api/settings');
  assert(saved.ai_base_url === MOCK_BASE && saved.ai_model === 'mock-retrieval-model' && saved.ai_retrieval_mode === 'auto', '设置页保存结果未落到后端');
  log('设置页保存检索模式 auto 通过');

  /* 2. 知识点小窗提问 → 回答来源卡片 */
  await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 0`, '知识点目录');
  await ev(`document.querySelector('.kp-card').click()`);
  await waitFor(`document.querySelector('#modalRoot .modal [data-action="ask-ai-knowledge"]')`, '知识点弹窗与问 AI 按钮');
  await click('#modalRoot [data-action="ask-ai-knowledge"]');
  await waitFor(`!document.querySelector('#aiDock').hidden && document.querySelector('#aiDock .ai-dock-sub')?.innerText.includes('知识点上下文')`, '小窗打开并带入知识点上下文');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '知识点弹窗关闭');
  const cid = Number(await ev(`document.querySelector('#aiDock').dataset.convId || 0`));
  assert(cid > 0, '小窗未创建会话');
  createdConversations.push(cid);
  const mark = mockLog.length;
  await sendDockQuestion('请解释哈希表，并说说考点', '检索增强回答');
  const req = mockLog[mark];
  assert(req && req.payload.model === 'mock-retrieval-model', '对话请求未使用刚保存的模型');
  assert(!('tools' in req.payload), 'auto 模式不应向上游发送 tools 参数');
  assert(req.payload.messages.some((m) => m.role === 'system' && String(m.content || '').includes('本地学习数据库按当前问题检索到的参考条目')), 'auto 模式未把检索证据注入上游请求');
  assert(req.payload.messages.some((m) => m.role === 'system' && String(m.content || '').includes('哈希表')), '检索证据未包含问题关键词');

  await waitFor(`document.querySelectorAll('#aiDockMessages .ai-source').length > 0`, '小窗回答显示来源卡片');
  assert(await ev(`document.querySelector('#aiDockMessages .ai-sources-head').innerText.includes('参考来源')`), '来源区缺少“参考来源”标题');
  const sourceCount = await ev(`document.querySelectorAll('#aiDockMessages .ai-source').length`);
  const firstSource = await ev(`(() => { const b = document.querySelector('#aiDockMessages .ai-source'); return { type: b.dataset.aiSourceType, id: Number(b.dataset.aiSourceId), title: b.querySelector('.ai-source-title').innerText }; })()`);
  assert(firstSource.type && firstSource.id > 0 && firstSource.title, '来源卡片缺少类型/编号/标题');
  const conv = await api(`/api/ai/conversations/${cid}`);
  const last = conv.messages[conv.messages.length - 1];
  assert(last.role === 'assistant' && Array.isArray(last.sources) && last.sources.length === sourceCount, '落库来源数量与界面不一致');
  log(`回答来源展示通过（${sourceCount} 条，首条 ${firstSource.type}#${firstSource.id}）`);

  await waitFor(`!document.querySelector('#toastRoot')?.children.length`, 'toast 消失后截图', 8000);
  await ev(`(() => { const box = document.querySelector('#aiDockMessages'); if (box) box.scrollTop = box.scrollHeight; return true; })()`);
  await sleep(250);
  await shot('ui-ai-retrieval.png');

  /* 3. 点击来源 → 原文详情弹窗 */
  const sourceDetail = await api(`/api/ai/sources/${firstSource.type}/${firstSource.id}`);
  const expectedTitle = sourceDetail.source.title || sourceDetail.source.stem || sourceDetail.source.question?.stem || '';
  await click('#aiDockMessages .ai-source');
  await waitFor(`document.querySelector('#modalRoot .modal .source-detail')`, '来源详情弹窗');
  const modalTitle = await ev(`document.querySelector('#modalRoot .modal .modal-title')?.innerText || document.querySelector('#modalRoot .modal')?.innerText.split('\\n')[0] || ''`);
  const modalText = await ev(`document.querySelector('#modalRoot .modal .source-detail').innerText`);
  assert(modalText.trim().length > 10, '来源详情内容为空');
  assert(expectedTitle && modalTitle.includes(expectedTitle), '来源详情标题与接口资料不一致：' + JSON.stringify({ modalTitle, expectedTitle }));
  log('点击来源查看原文详情通过');
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭来源详情弹窗');

  /* 4. 设置页切换 tools 模式并持久化（只验证 UI 控件与保存，不调用模型） */
  await go('#/settings', `document.querySelector('#set-ai-retrieval')`, '再次进入设置页');
  await setVal('#set-ai-retrieval', 'tools');
  await ev(`document.querySelector('#ai-settings-form').requestSubmit()`);
  await toastContains('AI 配置已保存');
  await waitFor(`document.querySelector('#set-ai-retrieval').value === 'tools'`, '检索模式回显 tools');
  saved = await api('/api/settings');
  assert(saved.ai_retrieval_mode === 'tools', '设置页保存 tools 模式失败');
  log('设置页切换检索模式 tools 通过');

  /* 5. 刷新页面后设置仍为 tools，且历史对话来源仍在 */
  await send('Page.reload', { ignoreCache: true });
  await sleep(1500);
  await go('#/settings', `document.querySelector('#set-ai-retrieval')`, '刷新后设置页');
  assert(await ev(`document.querySelector('#set-ai-retrieval').value === 'tools'`), '刷新后检索模式未保持 tools');
  const detail = await api(`/api/ai/conversations/${cid}`);
  assert(Array.isArray(detail.messages[detail.messages.length - 1].sources) && detail.messages[detail.messages.length - 1].sources.length === sourceCount, '刷新后来源未持久化');
  log('刷新后设置与来源持久化通过');

  const fatal = problems.filter((p) => !p.includes('favicon'));
  if (fatal.length) throw new Error('页面错误：\n' + fatal.join('\n'));
  console.log('AI_RETRIEVAL_E2E_RESULT=PASS');
} catch (err) {
  console.error('AI_RETRIEVAL_E2E_RESULT=FAIL');
  console.error(err?.stack || err);
  if (problems.length) console.error('页面错误汇总：\n' + problems.join('\n'));
  process.exitCode = 1;
} finally {
  try { await closeBrowser(); } catch {}
  try {
    if (originalSettings) {
      await api('/api/settings', 'PUT', {
        ai_base_url: originalSettings.ai_base_url || 'https://api.deepseek.com/v1',
        ai_model: originalSettings.ai_model || 'deepseek-chat',
        ai_temperature: Number(originalSettings.ai_temperature ?? 0.3),
        ai_max_tokens: Number(originalSettings.ai_max_tokens ?? 2048),
        ai_retrieval_mode: originalSettings.ai_retrieval_mode || 'auto',
      });
    }
  } catch (e) { console.error('恢复设置失败：' + e.message); }
  try {
    const list = await api('/api/ai/conversations');
    const toDelete = new Set(createdConversations);
    for (const item of list.items || []) {
      if (!baselineConversationIds.has(item.id)) toDelete.add(item.id);
    }
    for (const cid of toDelete) {
      const res = await fetch(`${BASE}/api/ai/conversations/${cid}`, { method: 'DELETE' });
      if (!res.ok && res.status !== 404) console.error('清理会话失败：' + cid + ' ' + res.status);
    }
  } catch (e) { console.error('清理测试会话失败：' + e.message); }
  try { mock.close(); } catch {}
  log('清理完成');
}

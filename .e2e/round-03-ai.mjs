import { spawn, spawnSync } from 'node:child_process';
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-03-ai');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9335);

const SECRET = 'e2e-ui-secret-456';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-E2E] ${s}`);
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

/* ---------- 本地模拟 OpenAI 兼容服务 ---------- */
const mockLog = [];
const mock = http.createServer((req, res) => {
  let raw = '';
  req.on('data', (c) => { raw += c; });
  req.on('end', () => {
    let payload = {};
    try { payload = JSON.parse(raw || '{}'); } catch {}
    mockLog.push({ path: req.url, auth: req.headers.authorization || '', payload });
    const messages = payload.messages || [];
    const userText = [...messages].reverse().find((m) => m.role === 'user')?.content || '';
    let status = 200;
    let body;
    if (userText.includes('触发错误')) {
      status = 500;
      body = { error: { message: 'mock-ui-upstream-failure' } };
    } else if (Number(payload.max_tokens) <= 64 || userText.includes('连接正常')) {
      body = { choices: [{ message: { role: 'assistant', content: '连接正常' } }] };
    } else {
      body = {
        choices: [{
          message: {
            role: 'assistant',
            content: '### 模拟解答\n\n这道题的关键是 **先理解概念，再排除干扰项**。\n\n- 第一步：定位知识点\n- 第二步：核对参考答案\n- 第三步：说明易错点\n\n> 以上由本地模拟 AI 返回。',
          },
        }],
      };
    }
    res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(body));
  });
});
await new Promise((resolve) => mock.listen(0, '127.0.0.1', resolve));
const MOCK_BASE = `http://127.0.0.1:${mock.address().port}/v1`;
log('mock AI: ' + MOCK_BASE);

let originalSettings = null;
const createdConversations = [];
const baselineConversationIds = new Set();
let seededWrongQid = null;
let ws;
let edgeProc;
let browserClosed = false;
const problems = [];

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
  log('基线会话数：' + baselineConvs.length);
  // 全新 fixture 库默认没有错题；本脚本需要一道错题验证“问 AI”入口，测试结束清理。
  const wrongBefore = await api('/api/wrong-book');
  if (!(wrongBefore.items || []).length) {
    const qlist = (await api('/api/questions?page_size=1&question_type=single')).items || [];
    assert(qlist.length > 0, 'fixture 库缺少可用于错题 AI 入口的单选题');
    seededWrongQid = Number(qlist[0].id);
    await api('/api/wrong-book', 'POST', { question_id: seededWrongQid, reason: 'E2E 临时错题（AI 入口验证）' });
  }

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
    } else if (msg.method === 'Log.entryAdded') {
      const e = msg.params.entry;
      if (e.level === 'error') {
        const logLine = `${e.text} ${e.url || ''}`;
        const expectedUpstream = logLine.includes('502') && logLine.includes('/api/ai/conversations/') && logLine.includes('/messages');
        if (expectedUpstream) log('预期的 502 资源日志');
        else problems.push(`LOG ERROR: ${e.text} ${e.url || ''}`);
      }
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      problems.push('CONSOLE ERROR: ' + msg.params.args.map((a) => a.value ?? a.description ?? '').join(' '));
    } else if (msg.method === 'Network.responseReceived') {
      const r = msg.params.response;
      if (r.url.startsWith(BASE) && r.status >= 400) {
        if (r.url.includes('/api/ai/conversations/') && r.url.endsWith('/messages') && r.status === 502) {
          log('预期中的上游错误反馈：502 ' + r.url.replace(BASE, ''));
        } else {
          problems.push(`HTTP ${r.status}: ${r.url}`);
        }
      }
    } else if (msg.method === 'Page.javascriptDialogOpening') {
      problems.push('NATIVE DIALOG: ' + msg.params.type + ' ' + msg.params.message);
      send('Page.handleJavaScriptDialog', { accept: false }).catch(() => {});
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
  await send('Log.enable');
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
  async function sendQuestion(text, expectReply = '模拟解答') {
    await setVal('#aiInput', text);
    await ev(`document.querySelector('#ai-form').requestSubmit()`);
    await waitFor(`document.querySelector('#aiMessages')?.innerText.includes(${JSON.stringify(text)})`, '用户消息显示');
    if (expectReply) {
      await waitFor(`document.querySelector('#aiMessages')?.innerText.includes(${JSON.stringify(expectReply)})`, 'AI 回复显示', 20000);
      await waitFor(`document.querySelector('#aiSendBtn')?.textContent.trim() === '发送'`, 'AI 回复完成');
    }
  }
  async function sendDockQuestion(text, expectReply = '模拟解答') {
    await setVal('#aiDockInput', text);
    await ev(`document.querySelector('#aiDockForm').requestSubmit()`);
    await waitFor(`document.querySelector('#aiDockMessages')?.innerText.includes(${JSON.stringify(text)})`, '小窗用户消息显示');
    if (expectReply) {
      await waitFor(`document.querySelector('#aiDockMessages')?.innerText.includes(${JSON.stringify(expectReply)})`, '小窗 AI 回复显示', 20000);
      await waitFor(`document.querySelector('#aiDockSendBtn')?.textContent.trim() === '发送'`, '小窗 AI 回复完成');
    }
  }
  async function dockReady(contextPrefix) {
    await waitFor(`!document.querySelector('#aiDock')?.hidden && document.querySelector('#aiDock .ai-context-label')?.innerText.startsWith(${JSON.stringify(contextPrefix)})`, '小窗上下文会话：' + contextPrefix);
  }
  async function dockCid() {
    return Number(await ev(`document.querySelector('#aiDock')?.dataset.convId || 0`));
  }

  /* 1. 设置页：保存 AI 配置 + 测试连接 */
  await go('#/settings', `document.querySelector('#ai-settings-card') && document.querySelector('#ai-settings-form')`, '设置页 AI 配置');
  assert((await ev(`(() => { const t = document.querySelector('#ai-settings-card').innerText; return t.includes('尚未配置') || t.includes('已保存密钥') || t.includes('接口已配置'); })()`)), 'AI 配置卡片未渲染');
  await setVal('#set-ai-base-url', MOCK_BASE);
  await setVal('#set-ai-model', 'mock-ui-model');
  await setVal('#set-ai-key', SECRET);
  await setVal('#set-ai-temp', '0.2');
  await setVal('#set-ai-tokens', '704');
  await ev(`document.querySelector('#ai-settings-form').requestSubmit()`);
  await toastContains('AI 配置已保存');
  await waitFor(`document.querySelector('#ai-settings-card')?.innerText.includes('接口已配置')`, 'AI 配置保存后刷新');
  assert(await ev(`!document.documentElement.innerHTML.includes(${JSON.stringify(SECRET)})`), '页面 HTML 不应包含已保存的密钥');
  await click('[data-action="test-ai"]');
  await waitFor(`document.querySelector('#ai-test-result')?.innerText.includes('连接正常')`, 'AI 测试连接结果');
  const testReq = mockLog[mockLog.length - 1];
  assert(testReq.auth === `Bearer ${SECRET}`, '测试连接未携带 Bearer 密钥');
  assert(testReq.payload.model === 'mock-ui-model' && testReq.payload.max_tokens === 64 && testReq.payload.temperature === 0.2, '测试连接请求参数不正确');
  log('设置页保存与连接测试通过');

  /* 2. 知识点入口 → 自动带入上下文 → 对话两轮 */
  await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 0`, '知识点目录');
  const kpId = await ev(`(() => { document.querySelector('.kp-card').click(); return null; })()`);
  await waitFor(`document.querySelector('#modalRoot .modal [data-action="ask-ai-knowledge"]')`, '知识点正文弹窗与问 AI 按钮');
  const askKp = await ev(`(() => { const b = document.querySelector('#modalRoot [data-action="ask-ai-knowledge"]'); return { id: Number(b.dataset.id) }; })()`);
  const kp = await api('/api/knowledge/' + askKp.id);
  await click('#modalRoot [data-action="ask-ai-knowledge"]');
  await dockReady('知识点：');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '问 AI 后知识点弹窗关闭');
  assert(await ev(`location.hash.startsWith('#/knowledge')`), '问 AI 不应离开知识点页面');
  const kpCid = await dockCid();
  assert(kpCid > 0, '小窗未创建知识点会话');
  createdConversations.push(kpCid);
  assert(kp.title && (await ev(`document.querySelector('#aiDock .ai-context-label').innerText`)).includes(kp.title), '知识点上下文标签与标题不一致');
  assert(await ev(`document.querySelector('#aiDock .ai-dock-sub').innerText.includes('知识点上下文')`), '未显示知识点上下文提示');
  await ev(`document.querySelector('#aiDock .ai-context').open = true`);
  assert(await ev(`document.querySelector('#aiDock .ai-context-pre').innerText.includes('【正文】') && document.querySelector('#aiDock .ai-context-pre').innerText.includes(${JSON.stringify(kp.title)})`), '上下文原文未展示知识点正文');
  log('知识点入口在小窗带入上下文成功，KP=' + askKp.id + ' 会话=' + kpCid);

  await sendDockQuestion('请用通俗的话解释这个知识点，并举个例子');
  await sendDockQuestion('再举一个和实际考试相关的例子');
  const kpConv = await api(`/api/ai/conversations/${kpCid}`);
  assert(kpConv.messages.length === 4 && kpConv.messages[0].role === 'user' && kpConv.messages[3].role === 'assistant', '两轮对话未完整落库');
  const kpReq = mockLog[mockLog.length - 1];
  assert(kpReq.payload.messages[0].role === 'system' && kpReq.payload.messages.some((m) => m.role === 'system' && m.content.includes('参考上下文') && m.content.includes(kp.title)), '第二轮请求未携带知识点上下文');
  assert(kpReq.payload.messages.filter((m) => m.role === 'user').length === 2 && kpReq.payload.messages.filter((m) => m.role === 'assistant').length === 1, '第二轮请求未携带历史消息');
  assert(kpReq.payload.temperature === 0.2 && kpReq.payload.max_tokens === 704 && kpReq.auth === `Bearer ${SECRET}`, '对话请求未使用页面保存的参数');
  log('知识点对话两轮与上下文/历史携带通过');
  await waitFor(`!document.querySelector('#toastRoot')?.children.length`, 'toast 消失后截图', 8000);
  await sleep(200);
  await shot('ui-ai-chat.png');

  /* 3. 对话内错误处理与恢复 */
  await sendDockQuestion('触发错误', null);
  await waitFor(`document.querySelector('#aiDock .ai-error')?.innerText.includes('mock-ui-upstream-failure')`, 'AI 错误提示');
  await waitFor(`document.querySelector('#aiDockSendBtn')?.textContent.trim() === '发送'`, '错误后恢复可发送状态');
  assert(await ev(`document.querySelector('#aiDockMessages').innerText.includes('触发错误')`), '错误时用户提问应保留在对话中');
  const errConv = await api(`/api/ai/conversations/${kpCid}`);
  assert(errConv.messages.length === 5 && errConv.messages[4].role === 'user' && errConv.messages[4].content === '触发错误', '错误时消息落库不符合预期');
  await sendDockQuestion('继续讲讲');
  const recoveredConv = await api(`/api/ai/conversations/${kpCid}`);
  assert(recoveredConv.messages.length === 7 && recoveredConv.messages[6].role === 'assistant', '错误后继续提问未恢复落库');
  log('错误反馈、保留用户提问与恢复通过');

  /* 4. 错题入口 */
  await go('#/wrong', `document.querySelector('.wrong-card [data-action="ask-ai-wrong"]')`, '错题本');
  const wrongQid = await ev(`Number(document.querySelector('.wrong-card [data-action="ask-ai-wrong"]').dataset.qid)`);
  await click('.wrong-card [data-action="ask-ai-wrong"]');
  await dockReady('错题：');
  assert(await ev(`location.hash.startsWith('#/wrong')`), '错题提问不应离开错题页面');
  const wrongCid = await dockCid();
  createdConversations.push(wrongCid);
  assert(wrongCid > 0 && wrongCid !== kpCid, '错题提问未创建新会话');
  assert(await ev(`document.querySelector('#aiDock .ai-dock-sub').innerText.includes('错题上下文')`), '未显示错题上下文提示');
  await ev(`document.querySelector('#aiDock .ai-context').open = true`);
  assert(await ev(`document.querySelector('#aiDock .ai-context-pre').innerText.includes('【错因】') && document.querySelector('#aiDock .ai-context-pre').innerText.includes('【参考答案】')`), '错题上下文原文缺少错因/参考答案');
  await sendDockQuestion('这道错题应该怎么避免再错？');
  const wrongConv = await api(`/api/ai/conversations/${wrongCid}`);
  assert(wrongConv.messages.length === 2 && wrongConv.context_type === 'wrong' && wrongConv.context_ref === wrongQid, '错题对话未落库');
  log('错题入口与对话通过，题干=' + wrongQid);

  /* 5. 题目入口 */
  await go('#/questions', `document.querySelector('.q-card [data-action="ask-ai-question"]')`, '题库');
  await click('.q-card [data-action="ask-ai-question"]');
  await dockReady('题目：');
  assert(await ev(`location.hash.startsWith('#/questions')`), '题目提问不应离开题库页面');
  const qCid = await dockCid();
  createdConversations.push(qCid);
  assert(qCid > 0 && qCid !== wrongCid && qCid !== kpCid, '题目提问未创建新会话');
  assert(await ev(`document.querySelector('#aiDock .ai-dock-sub').innerText.includes('题目上下文')`), '未显示题目上下文提示');
  await ev(`document.querySelector('#aiDock .ai-context').open = true`);
  assert(await ev(`document.querySelector('#aiDock .ai-context-pre').innerText.includes('【参考答案】') && document.querySelector('#aiDock .ai-context-pre').innerText.includes('【解析】')`), '题目上下文原文缺少参考答案/解析');
  log('题目入口与上下文快照通过');

  /* 6. 展开为完整页面 + 历史列表 + 页面内删除确认 */
  await click('#aiDock [data-ai-dock-action="expand"]');
  await waitFor(`location.hash.startsWith('#/ai?c=') && document.querySelector('.ai-chat') && document.querySelector('.ai-context-label')?.innerText.startsWith('题目：')`, '小窗展开为完整 AI 页面');
  assert((await ev(`location.hash`)).includes(String(qCid)), '展开后未定位到当前会话');
  assert(await ev(`document.querySelector('#aiDock').hidden`), '展开后小窗应收起');
  assert(await ev(`document.querySelector('.ai-chat-sub').innerText.includes('题目上下文')`), '展开后未保留题目上下文');
  await waitFor(`document.querySelectorAll('.ai-history .ai-conv-item').length >= ${baselineConvs.length + 3}`, 'AI 历史会话列表');
  const convCount = await ev(`document.querySelectorAll('.ai-history .ai-conv-item').length`);
  assert(convCount >= baselineConvs.length + 3, '历史列表未显示全部新会话');
  await click('.ai-chat-head [data-action="ai-delete-conv"]');
  await waitFor(`document.querySelector('.confirm-layer [data-confirm-ok]')`, '删除对话确认弹窗');
  await click('.confirm-layer [data-confirm-ok]');
  await toastContains('对话已删除');
  await waitFor(`!document.querySelector('.confirm-layer')`, '删除确认关闭');
  const deletedRes = await fetch(`${BASE}/api/ai/conversations/${qCid}`);
  assert(deletedRes.status === 404, '页面删除对话未真正删除数据库记录');
  assert(await ev(`localStorage.getItem('study.ai.dockConv') === null`), '删除当前会话后未清除小窗记忆');
  log('历史列表、小窗展开与页面内删除确认通过');

  /* 7. 新对话入口 + 通用问答 */
  await go('#/ai', `document.querySelector('.ai-chat')`, 'AI 页面');
  await click('.ai-history-head [data-action="ai-new"]');
  await waitFor(`!document.querySelector('.ai-msg') && document.querySelector('.ai-welcome') && document.querySelector('#aiInput') && !document.querySelector('#aiInput').disabled`, '新建对话空欢迎页');
  await sendQuestion('通用提问：软考上午题怎么分配时间？');
  const newCid = Number((await ev(`location.hash`)).split('c=')[1]);
  createdConversations.push(newCid);
  const newConv = await api(`/api/ai/conversations/${newCid}`);
  assert(newConv.context_type === 'none' && newConv.messages.length === 2, '通用新对话未落库');
  const listRes = await api('/api/ai/conversations');
  assert((listRes.items || []).some((it) => it.id === newCid), '新对话未插入历史列表');
  assert(await ev(`document.querySelectorAll('.ai-history .ai-conv-item').length >= 3`), '侧栏历史列表未更新');
  log('新对话与通用问答通过，会话=' + newCid);

  /* 8. FAB 开关、选中文字提问、刷新恢复 */
  await go('#/dashboard', `document.querySelector('.hero')`, '概览页');
  await click('#aiFab');
  await waitFor(`!document.querySelector('#aiDock').hidden && document.querySelector('#aiDock .ai-dock-welcome')`, 'FAB 打开小窗欢迎态');
  assert(await ev(`document.querySelector('#aiFab').getAttribute('aria-expanded') === 'true'`), 'FAB 的 aria-expanded 未同步');
  await click('#aiFab');
  await waitFor(`document.querySelector('#aiDock').hidden`, 'FAB 收起小窗');
  log('FAB 开关与欢迎态通过');

  await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 0`, '知识点目录');
  await ev(`document.querySelector('.kp-card').click()`);
  await waitFor(`document.querySelector('#modalRoot .modal .md')`, '知识点正文弹窗');
  const selInfo = await ev(`(() => {
    const root = document.querySelector('#modalRoot .modal .md');
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node = null;
    while (walker.nextNode()) {
      const n = walker.currentNode;
      if ((n.textContent || '').trim().length >= 16) { node = n; break; }
    }
    if (!node) return { ok: false, reason: '正文中没有足够长的选区' };
    const text = node.textContent || '';
    const trimmed = text.trim();
    const start = Math.max(0, text.indexOf(trimmed.slice(0, 6)));
    const range = document.createRange();
    range.setStart(node, start);
    range.setEnd(node, Math.min(text.length, start + Math.max(16, Math.min(24, trimmed.length))));
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    node.parentElement.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
    return { ok: true, snippet: sel.toString().trim(), chars: sel.toString().trim().length };
  })()`);
  assert(selInfo?.ok && selInfo.chars >= 12, '未能选中知识正文文本：' + JSON.stringify(selInfo));
  await waitFor(`!document.querySelector('#aiSelBubble').hidden`, '选中文字后出现问 AI 气泡');
  await click('#aiSelBubble [data-ai-sel-ask]');
  await waitFor(`!document.querySelector('#aiDock').hidden && document.querySelector('#aiDock .ai-dock-quote-text')`, '选中文字已作为小窗引用');
  assert(await ev(`document.querySelector('#aiDock .ai-dock-quote-text').innerText.includes(${JSON.stringify(selInfo.snippet.slice(0, 8))})`), '小窗引用内容与选中文本不一致');
  assert(await ev(`document.querySelector('#aiDockInput').value.startsWith('请解释这段内容')`), '引用提问未预填提示语');
  assert(await ev(`document.querySelector('#modalRoot .modal') !== null`), '从弹窗选区提问不应关闭原弹窗');
  await sendDockQuestion('请解释这段内容，并结合软考知识点举例说明。');
  const quoteConvCid = await dockCid();
  assert(quoteConvCid > 0, '引用提问未创建会话');
  createdConversations.push(quoteConvCid);
  const quoteConv = await api('/api/ai/conversations/' + quoteConvCid);
  assert(quoteConv.context_type === 'none' && quoteConv.messages.length === 2, '引用提问会话未落库');
  assert(quoteConv.messages[0].content.includes('关于下面这段内容') && quoteConv.messages[0].content.includes(selInfo.snippet.slice(0, 8)), '引用内容未随消息发送');
  assert(await ev(`!document.querySelector('#aiDock .ai-dock-quote-text')`), '发送后引用应清空');
  log('选中文字 → 小窗引用 → 提问通过，会话=' + quoteConvCid);
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭知识点弹窗');
  await click('#aiDock [data-ai-dock-action="close"]');
  await waitFor(`document.querySelector('#aiDock').hidden`, '收起小窗');

  await send('Page.reload', { ignoreCache: true });
  await sleep(1500);
  await waitFor(`document.querySelector('#aiFab')`, '刷新后 FAB 存在');
  await click('#aiFab');
  await waitFor(`!document.querySelector('#aiDock').hidden && document.querySelector('#aiDockMessages')?.innerText.includes(${JSON.stringify('请解释这段内容，并结合软考知识点举例说明。')})`, '刷新后恢复小窗会话', 20000);
  assert(await ev(`document.querySelector('#aiDock').dataset.convId === ${JSON.stringify(String(quoteConvCid))}`), '刷新后小窗未恢复到上次会话');
  assert(await ev(`document.querySelector('#aiDockMessages').innerText.includes('模拟解答')`), '刷新后恢复的会话缺少历史回答');
  log('localStorage 记忆与刷新恢复小窗会话通过');

  /* 9. 页面安全与错误检查 */
  assert(await ev(`!document.documentElement.innerHTML.includes(${JSON.stringify(SECRET)})`), '页面 HTML 泄露密钥');
  assert(await ev(`!localStorage.getItem('study-ai') && !sessionStorage.getItem('study-ai')`), '密钥被写入 Web Storage');
  const fatal = problems.filter((p) => !p.includes('favicon'));
  if (fatal.length) throw new Error('页面错误：\n' + fatal.join('\n'));
  console.log('AI_E2E_RESULT=PASS');
} catch (err) {
  console.error('AI_E2E_RESULT=FAIL');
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
        ai_max_tokens: Number(originalSettings.ai_max_tokens ?? 2000),
        ai_retrieval_mode: originalSettings.ai_retrieval_mode || 'auto',
        ai_api_key_clear: true,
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
  if (seededWrongQid) {
    try {
      const res = await fetch(`${BASE}/api/wrong-book/${seededWrongQid}`, { method: 'DELETE' });
      if (!res.ok && res.status !== 404) console.error('清理临时错题失败：' + seededWrongQid + ' ' + res.status);
    } catch (e) { console.error('清理临时错题失败：' + e.message); }
  }
  try { mock.close(); } catch {}
  log('清理完成');
}

import { spawn, spawnSync } from 'node:child_process';
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-05-routes');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9367);

const KEY_A = 'e2e-route-key-a';
const KEY_B = 'e2e-route-key-b';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-ROUTES-E2E] ${s}`);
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

/* ---------- 本地模拟 OpenAI 兼容服务：按模型名返回不同回答 ---------- */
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
      : `路由回答-${payload.model}\n\n哈希表通过哈希函数把键映射到数组下标，平均查找复杂度为 **O(1)**。`;
    const body = { choices: [{ message: { role: 'assistant', content } }] };
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(body));
  });
});
await new Promise((resolve) => mock.listen(0, '127.0.0.1', resolve));
const MOCK_BASE = `http://127.0.0.1:${mock.address().port}/v1`;
log('mock AI: ' + MOCK_BASE);

let originalSettings = null;
let baselineRouteIds = new Set();
let originalActiveId = null;
const createdRouteIds = new Set();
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
  originalActiveId = Number(originalSettings.ai_active_route_id || 0);
  const baselineRoutes = await api('/api/ai/routes');
  baselineRouteIds = new Set((baselineRoutes.items || []).map((r) => Number(r.id)));
  assert(originalActiveId > 0 && baselineRouteIds.has(originalActiveId), '缺少原始生效路由');
  const baselineConvs = (await api('/api/ai/conversations')).items || [];
  for (const c of baselineConvs) baselineConversationIds.add(Number(c.id));
  log(`原始生效路由：${originalActiveId} / ${originalSettings.ai_active_route_name}`);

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
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    await fs.writeFile(path.join(DOCS, name), Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }
  async function sendDockQuestion(text, expectReply) {
    await setVal('#aiDockInput', text);
    await ev(`document.querySelector('#aiDockForm').requestSubmit()`);
    await waitFor(`document.querySelector('#aiDockMessages')?.innerText.includes(${JSON.stringify(expectReply)})`, '小窗 AI 回复显示', 20000);
    await waitFor(`document.querySelector('#aiDockSendBtn')?.textContent.trim() === '发送'`, '小窗 AI 回复完成');
  }
  async function askFromKnowledge(question, expectReply) {
    await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 0`, '知识点目录');
    await ev(`document.querySelector('.kp-card').click()`);
    await waitFor(`document.querySelector('#modalRoot .modal [data-action="ask-ai-knowledge"]')`, '知识点弹窗与问 AI 按钮');
    await click('#modalRoot [data-action="ask-ai-knowledge"]');
    await waitFor(`!document.querySelector('#aiDock').hidden && document.querySelector('#aiDock .ai-dock-sub')?.innerText.includes('知识点上下文')`, '小窗打开');
    const mark = mockLog.length;
    await sendDockQuestion(question, expectReply);
    const cid = Number(await ev(`document.querySelector('#aiDock').dataset.convId || 0`));
    if (cid > 0) createdConversations.push(cid);
    return { mark, cid };
  }
  async function openSettingsReady() {
    await go('#/settings', `document.querySelector('#ai-settings-card') && document.querySelector('.ai-route-manager') && document.querySelector('.ai-route-item')`, '设置页与路由列表');
  }
  async function createRoute(name, model, key, activate, thinking = 'auto') {
    await click('#ai-settings-card [data-action="ai-route-new"]');
    await waitFor(`document.querySelector('#ai-route-form')`, '新建路由弹窗');
    await setVal('#route-name', name);
    await setVal('#route-base-url', MOCK_BASE);
    await setVal('#route-model', model);
    await setVal('#route-key', key);
    await setVal('#route-temp', '0.2');
    await setVal('#route-tokens', '768');
    await setVal('#route-retrieval', 'auto');
    await setVal('#route-thinking', thinking);
    if (!activate) await ev(`document.querySelector('#route-activate').checked = false`);
    await ev(`document.querySelector('#ai-route-form').requestSubmit()`);
    await toastContains('AI 路由已创建');
    await waitFor(`document.querySelector('#ai-settings-card')`, '路由保存后回到设置页');
  }
  function findAct(routeId, needle) {
    return `[...document.querySelectorAll('#ai-settings-card .ai-route-item')].find(el => Number(el.dataset.routeId) === ${Number(routeId)})?.innerText.includes(${JSON.stringify(needle)})`;
  }

  /* 1. 新建并立即激活路由 A（保存密钥） */
  await openSettingsReady();
  await createRoute('E2E 路由 A', 'mock-route-a', KEY_A, true, 'on');
  await waitFor(`document.querySelector('#ai-settings-card .ai-route-item.active .ai-route-name')?.innerText.includes('E2E 路由 A')`, '路由 A 已激活');
  const routesA = await api('/api/ai/routes');
  const routeA = (routesA.items || []).find((r) => r.name === 'E2E 路由 A');
  assert(routeA && routeA.is_active && routeA.model === 'mock-route-a' && routeA.api_key_set && routeA.api_key_source === 'db', '路由 A 未正确创建或激活');
  assert(routeA.thinking_mode === 'on', '路由 A 的思考模式未保存为 on');
  createdRouteIds.add(Number(routeA.id));
  log(`路由 A #${routeA.id} 创建并激活通过`);

  /* 2. 测试路由 A 的连接（使用该路由自己的密钥） */
  let mark = mockLog.length;
  await click(`#ai-settings-card [data-action="ai-route-test"][data-id="${routeA.id}"]`);
  await waitFor(`document.querySelector('#ai-route-test-${routeA.id}')?.innerText.includes('连接正常')`, '路由 A 连接测试', 15000);
  let req = mockLog[mark];
  assert(req && req.payload.model === 'mock-route-a' && req.payload.max_tokens === 64, '路由 A 测试请求模型或短输出参数错误');
  assert(req.auth === `Bearer ${KEY_A}`, '路由 A 测试未携带自身密钥');
  log('路由 A 连接测试与密钥隔离通过');

  /* 3. 通过小窗对话，实际请求走路由 A */
  let asked = await askFromKnowledge('请解释哈希表，并说说考点', '路由回答-mock-route-a');
  req = mockLog[asked.mark];
  assert(req && req.payload.model === 'mock-route-a', '小窗对话未走路由 A');
  assert(req.auth === `Bearer ${KEY_A}`, '路由 A 对话未携带自身密钥');
  assert(req.payload.messages.some((m) => m.role === 'system' && String(m.content || '').includes('本地学习数据库按当前问题检索到的参考条目')), '路由 A 对话缺少自动检索证据');
  assert(req.payload.chat_template_kwargs?.enable_thinking !== false, '路由 A 思考模式为 on 时不应关闭思考');
  await waitFor(`document.querySelectorAll('#aiDockMessages .ai-source').length > 0`, '路由 A 对话来源卡片');
  log('小窗对话走路由 A 与检索来源通过');

  /* 4. 新建路由 B 但不激活 */
  await openSettingsReady();
  await createRoute('E2E 路由 B', 'mock-route-b', KEY_B, false, 'auto');
  const routesB = await api('/api/ai/routes');
  const routeB = (routesB.items || []).find((r) => r.name === 'E2E 路由 B');
  assert(routeB && !routeB.is_active && routeB.api_key_set && routeB.model === 'mock-route-b', '路由 B 未正确创建或不应激活');
  assert(routeB.thinking_mode === 'auto', '路由 B 的思考模式应为 auto');
  createdRouteIds.add(Number(routeB.id));
  const activeAfterB = await api('/api/settings');
  assert(Number(activeAfterB.ai_active_route_id) === Number(routeA.id), '新建未激活路由不应改变当前生效路由');
  log(`路由 B #${routeB.id} 创建且未激活通过`);

  /* 5. 非当前路由也可独立测试连接 */
  mark = mockLog.length;
  await waitFor(`document.querySelector('#ai-settings-card .ai-route-item[data-route-id="${routeB.id}"]')`, '路由 B 卡片出现');
  await click(`#ai-settings-card [data-action="ai-route-test"][data-id="${routeB.id}"]`);
  await waitFor(`document.querySelector('#ai-route-test-${routeB.id}')?.innerText.includes('连接正常')`, '路由 B 连接测试', 15000);
  req = mockLog[mark];
  assert(req && req.payload.model === 'mock-route-b' && req.auth === `Bearer ${KEY_B}`, '路由 B 测试未使用自身配置与密钥');
  log('非当前路由独立测试通过');

  /* 6. UI 切换生效路由为 B，新对话使用 B */
  await click(`#ai-settings-card [data-action="ai-route-activate"][data-id="${routeB.id}"]`);
  await toastContains('已切换到路由「E2E 路由 B」');
  await waitFor(`document.querySelector('#ai-settings-card .ai-route-item.active[data-route-id="${routeB.id}"]')`, '路由 B 成为激活路由');
  assert(!(await ev(`!!document.querySelector('#ai-settings-card .ai-route-item[data-route-id="${routeB.id}"] [data-action="ai-route-delete"]')`)), '当前生效路由不应出现删除按钮');
  asked = await askFromKnowledge('切换路由后请再解释一次哈希表', '路由回答-mock-route-b');
  req = mockLog[asked.mark];
  assert(req && req.payload.model === 'mock-route-b' && req.auth === `Bearer ${KEY_B}`, '切换后对话未走路由 B 或其密钥');
  log('UI 切换路由 B 并对话通过');

  /* 7. 编辑当前路由 B：改名称/模型，密钥留空应保留 */
  await openSettingsReady();
  await click(`#ai-settings-card [data-action="ai-route-edit"][data-id="${routeB.id}"]`);
  await waitFor(`document.querySelector('#ai-route-form') && Number(document.querySelector('#ai-route-form').dataset.routeId) === ${routeB.id}`, '编辑路由弹窗');
  assert(await ev(`document.querySelector('#route-key').value === ''`), '编辑路由时不应回显密钥');
  await setVal('#route-name', 'E2E 路由 B2');
  await setVal('#route-model', 'mock-route-b2');
  await setVal('#route-tokens', '1024');
  await setVal('#route-thinking', 'off');
  await ev(`document.querySelector('#ai-route-form').requestSubmit()`);
  await toastContains('AI 路由已更新');
  await waitFor(`document.querySelector('#ai-settings-card .ai-route-item.active .ai-route-name')?.innerText.includes('E2E 路由 B2')`, '路由 B 更新后回显');
  const updated = await api('/api/ai/routes');
  const routeB2 = (updated.items || []).find((r) => Number(r.id) === Number(routeB.id));
  assert(routeB2 && routeB2.name === 'E2E 路由 B2' && routeB2.model === 'mock-route-b2' && Number(routeB2.max_tokens) === 1024 && routeB2.is_active, '路由 B 编辑未保存');
  assert(routeB2.thinking_mode === 'off', '路由 B 编辑思考模式未保存');
  assert(routeB2.api_key_set && routeB2.api_key_source === 'db', '编辑留空密钥时应保留原密钥');
  log('路由编辑与密钥保留通过');

  /* 8. 设置页思考模式下拉切换并保存 */
  await waitFor(`document.querySelector('#set-ai-thinking')`, '设置页思考模式下拉');
  await setVal('#set-ai-thinking', 'on');
  await ev(`document.querySelector('#ai-settings-form').requestSubmit()`);
  await toastContains('已保存');
  await waitFor(`document.querySelector('#set-ai-thinking')?.value === 'on'`, '设置页思考模式回显 on');
  const settingsOn = await api('/api/settings');
  assert(settingsOn.ai_thinking_mode === 'on', '设置页思考模式未保存到当前路由');
  log('设置页思考模式切换通过');

  await waitFor(`!document.querySelector('#toastRoot')?.children.length`, 'toast 消失', 8000);
  await click('#aiDock [data-ai-dock-action="close"]');
  await waitFor(`document.querySelector('#aiDock').hidden`, '收起小窗后截图');
  await ev(`document.querySelector('#ai-settings-card').scrollIntoView({ block: 'start' })`);
  await sleep(300);
  await shot('ui-ai-routes.png');

  /* 8. 编辑后的模型与保留的密钥用于连接测试及新对话 */
  mark = mockLog.length;
  await waitFor(`document.querySelector('#ai-settings-card .ai-route-item[data-route-id="${routeB.id}"]')`, '编辑后路由卡片');
  await click(`#ai-settings-card [data-action="ai-route-test"][data-id="${routeB.id}"]`);
  await waitFor(`document.querySelector('#ai-route-test-${routeB.id}')?.innerText.includes('连接正常')`, '编辑后连接测试', 15000);
  req = mockLog[mark];
  assert(req && req.payload.model === 'mock-route-b2' && req.auth === `Bearer ${KEY_B}`, '编辑后测试未使用新模型或未保留原密钥');
  asked = await askFromKnowledge('编辑路由后继续解释哈希表', '路由回答-mock-route-b2');
  req = mockLog[asked.mark];
  assert(req && req.payload.model === 'mock-route-b2' && req.auth === `Bearer ${KEY_B}`, '编辑后新对话未使用新模型或未保留原密钥');
  log('编辑后新模型与保留密钥生效通过');

  /* 9. 删除非当前路由 A：走页面内确认框 */
  await openSettingsReady();
  await click(`#ai-settings-card [data-action="ai-route-delete"][data-id="${routeA.id}"]`);
  await waitFor(`document.querySelector('#confirmLayer .confirm-layer') || document.querySelector('.confirm-layer')`, '删除确认框');
  const confirmText = await ev(`document.querySelector('.confirm-layer')?.innerText || ''`);
  assert(confirmText.includes('E2E 路由 A'), '删除确认框未包含路由名');
  await click('.confirm-layer [data-confirm-ok]');
  await toastContains('AI 路由已删除');
  await waitFor(`!document.querySelector('#ai-settings-card .ai-route-item[data-route-id="${routeA.id}"]')`, '路由 A 从列表移除');
  const afterDeleteA = await api('/api/ai/routes');
  assert(!(afterDeleteA.items || []).some((r) => Number(r.id) === Number(routeA.id)), '路由 A 删除未落库');
  log('通过 UI 删除非当前路由 A 通过');

  /* 10. UI 切回原始路由，再删除临时激活路由 B2 */
  await click(`#ai-settings-card [data-action="ai-route-activate"][data-id="${originalActiveId}"]`);
  await waitFor(`document.querySelector('#ai-settings-card .ai-route-item.active[data-route-id="${originalActiveId}"]')`, '恢复原始路由为当前生效');
  await waitFor(`document.querySelector('#ai-settings-card [data-action="ai-route-delete"][data-id="${routeB.id}"]')`, '路由 B2 变为可删除');
  await click(`#ai-settings-card [data-action="ai-route-delete"][data-id="${routeB.id}"]`);
  await waitFor(`document.querySelector('.confirm-layer')`, '删除 B2 确认框');
  await click('.confirm-layer [data-confirm-ok]');
  await toastContains('AI 路由已删除');
  await waitFor(`!document.querySelector('#ai-settings-card .ai-route-item[data-route-id="${routeB.id}"]')`, '路由 B2 从列表移除');
  const finalRoutes = await api('/api/ai/routes');
  assert((finalRoutes.items || []).every((r) => baselineRouteIds.has(Number(r.id))), '测试路由未清理干净');
  const finalSettings = await api('/api/settings');
  assert(Number(finalSettings.ai_active_route_id) === originalActiveId, '原始生效路由未恢复');
  log('恢复原始路由并删除临时路由通过');

  const fatal = problems.filter((p) => !p.includes('favicon'));
  if (fatal.length) throw new Error('页面错误：\n' + fatal.join('\n'));
  console.log('AI_ROUTES_E2E_RESULT=PASS');
} catch (err) {
  console.error('AI_ROUTES_E2E_RESULT=FAIL');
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
        ai_thinking_mode: originalSettings.ai_thinking_mode || 'auto',
      });
    }
  } catch (e) { console.error('恢复设置失败：' + e.message); }
  try {
    if (originalActiveId) await api(`/api/ai/routes/${originalActiveId}/activate`, 'POST', {});
  } catch (e) { console.error('恢复原始路由失败：' + e.message); }
  try {
    const list = await api('/api/ai/routes');
    for (const r of list.items || []) {
      const id = Number(r.id);
      if (!baselineRouteIds.has(id) || createdRouteIds.has(id)) {
        try {
          await api(`/api/ai/routes/${id}`, 'DELETE');
        } catch (e) { console.error('清理测试路由失败：' + id + ' ' + e.message); }
      }
    }
  } catch (e) { console.error('清理测试路由失败：' + e.message); }
  try {
    const list = await api('/api/ai/conversations');
    const toDelete = new Set(createdConversations.map(Number));
    for (const item of list.items || []) {
      if (!baselineConversationIds.has(Number(item.id))) toDelete.add(Number(item.id));
    }
    for (const cid of toDelete) {
      const res = await fetch(`${BASE}/api/ai/conversations/${cid}`, { method: 'DELETE' });
      if (!res.ok && res.status !== 404) console.error('清理会话失败：' + cid + ' ' + res.status);
    }
  } catch (e) { console.error('清理测试会话失败：' + e.message); }
  try {
    const check = await api('/api/settings');
    log(`清理完成，当前生效：${check.ai_active_route_id} / ${check.ai_active_route_name} / ${check.ai_model}`);
  } catch {}
  try { mock.close(); } catch {}
}

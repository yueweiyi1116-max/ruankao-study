import { spawn } from 'node:child_process';
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile-evaluation');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9338;
const TITLE = 'AI 学习评价示例（模拟路由）';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[AI-EVALUATION-E2E] ${s}`);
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

const REPLY = `### 总体判断
本次作答整体发挥不稳定，部分章节仍有明显提升空间，但基础题已经能稳定得分。
### 知识薄弱点与加强点
需要加强错题所在章节的复习：先回看笔记，再完成一组针对性练习并整理错因。
### 较上一阶段的进步
结合上一阶段的成绩数据，本次得分率与客观正确率有变化，请对照上方的进步/回落提示客观看待。
### 针对性强化学习建议
1. 优先攻克薄弱的章节，安排 2 个 45 分钟的学习时段；
2. 每做完 10 道题立即复盘错题；
3. 三天后重做本次错题，检验是否真正掌握。
### 老师评语
批评：不要只追求刷题数量而忽略错因分析；鼓励：只要按计划坚持，每次订正都是在积累确定性，继续保持！`;

const failMode = { on: false };
const mockLog = [];
const mock = http.createServer((req, res) => {
  let raw = '';
  req.on('data', (c) => { raw += c; });
  req.on('end', () => {
    let payload = {};
    try { payload = JSON.parse(raw || '{}'); } catch {}
    mockLog.push({ path: req.url, auth: req.headers.authorization || '', payload });
    if (failMode.on) {
      const body = JSON.stringify({ error: { message: 'mock evaluation upstream unavailable' } });
      res.writeHead(502, { 'Content-Type': 'application/json; charset=utf-8' });
      res.end(body);
      return;
    }
    const body = JSON.stringify({ choices: [{ message: { role: 'assistant', content: REPLY } }] });
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(body);
  });
});
await new Promise((resolve) => mock.listen(0, '127.0.0.1', resolve));
const MOCK_BASE = `http://127.0.0.1:${mock.address().port}/v1`;
log('mock AI: ' + MOCK_BASE);

let originalSettings = null;
let originalActiveId = 0;
let createdRouteId = 0;
const baselineRouteIds = new Set();
const createdSessionIds = [];
const baselineWrongQids = new Set();
const problems = [];
let q1 = null;
let q2 = null;
let ws;
let edgeProc;
let browserClosed = false;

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
  await api('/api/health');
  originalSettings = await api('/api/settings');
  originalActiveId = Number(originalSettings.ai_active_route_id || 0);
  const routesBefore = await api('/api/ai/routes');
  for (const r of routesBefore.items || []) baselineRouteIds.add(Number(r.id));
  const wrongBefore = await api('/api/wrong-book');
  for (const it of wrongBefore.items || []) baselineWrongQids.add(Number(it.question?.id));
  assert(originalActiveId > 0 && baselineRouteIds.has(originalActiveId), '缺少原始生效路由');
  log(`原始生效路由：${originalActiveId} / ${originalSettings.ai_active_route_name}`);

  /* 选择两道未在错题本中的单选题，避免改动用户已有错题记录 */
  const allQ = (await api('/api/questions?limit=500')).items || [];
  const wrongSet = baselineWrongQids;
  const pool = allQ.filter((q) => q.question_type === 'single' && Array.isArray(q.options) && q.options.length >= 2 && !wrongSet.has(Number(q.id)));
  assert(pool.length >= 2, '可用单选题不足');
  q1 = pool[0];
  q2 = pool.find((q) => q.chapter_id !== q1.chapter_id) || pool[1];
  const wrongKey1 = q1.options.find((o) => !(q1.answer || []).includes(o.key))?.key;
  const correctKey2 = (q2.answer || [])[0];
  assert(wrongKey1 && correctKey2, '无法构造作答选项');

  /* 创建并启用 mock 评价路由，不改用户已有路由 */
  const routeRes = await api('/api/ai/routes', 'POST', {
    name: 'E2E 评价路由', base_url: MOCK_BASE, model: 'mock-eval-model', api_key: 'e2e-eval-key',
    temperature: 0.2, max_tokens: 900, retrieval_mode: 'auto', activate: true,
  });
  createdRouteId = Number(routeRes.route?.id || 0);
  assert(createdRouteId > 0, '创建测试路由失败');

  /* 用 API 创建本次测试会话，答题和交卷通过浏览器完成 */
  const session = await api('/api/sessions', 'POST', {
    mode: 'custom', question_ids: [q1.id, q2.id], title: TITLE,
  });
  const sid = Number(session.id);
  assert(sid > 0, '创建测试会话失败');
  createdSessionIds.push(sid);
  log(`测试会话 #${sid}：Q${q1.id}/${q2.id}`);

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
  await send('Page.reload', { ignoreCache: true });
  await sleep(1400);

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
    const file = path.join(DOCS, name);
    await fs.writeFile(file, Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }

  /* 进入测试会话并完成作答 */
  await go(`#/session/${sid}`, `document.querySelector('#quizStage .choices .choice') && document.querySelectorAll('#quizStage .choice').length >= 2`, '测试会话答题页');
  const wrongIdx1 = await ev(`(() => { const btns = [...document.querySelectorAll('#quizStage .choice')]; return btns.findIndex(b => b.dataset.key === ${JSON.stringify(wrongKey1)}); })()`);
  assert(wrongIdx1 >= 0, '找不到第 1 题错误选项');
  await ev(`document.querySelectorAll('#quizStage .choice')[${wrongIdx1}].click()`);
  await waitFor(`document.querySelectorAll('.pal-btn.answered').length === 1`, '第 1 题已保存');
  await click('[data-action="quiz-next"]');
  await waitFor(`document.querySelector('#quizInfo')?.innerText.includes('第 2 / 2 题')`, '切换到第 2 题');
  const correctIdx2 = await ev(`(() => { const btns = [...document.querySelectorAll('#quizStage .choice')]; return btns.findIndex(b => b.dataset.key === ${JSON.stringify(correctKey2)}); })()`);
  assert(correctIdx2 >= 0, '找不到第 2 题正确选项');
  await ev(`document.querySelectorAll('#quizStage .choice')[${correctIdx2}].click()`);
  await waitFor(`document.querySelectorAll('.pal-btn.answered').length === 2`, '第 2 题已保存');
  await click('[data-action="quiz-submit"]');
  await sleep(150);
  if (await ev(`Boolean(document.querySelector('.confirm-layer'))`)) {
    await click('[data-confirm-ok]');
  }
  await waitFor(`document.querySelector('.result-summary') && document.querySelector('#result-evaluation')`, '交卷结果页');
  log('交卷结果页已打开');

  /* 自动 AI 评价：mock 立刻返回 */
  await waitFor(`document.querySelector('#result-evaluation[data-eval-status="done"] .eval-md')`, '交卷后自动生成 AI 评价', 25000);
  let evalText = await ev(`document.querySelector('#result-evaluation .eval-md').innerText`);
  for (const heading of ['总体判断', '知识薄弱点与加强点', '较上一阶段的进步', '针对性强化学习建议', '老师评语']) {
    assert(evalText.includes(heading), 'AI 评价缺少部分：' + heading);
  }
  assert(await ev(`document.querySelectorAll('#result-evaluation .eval-md h3').length >= 5`), 'AI 评价 Markdown 标题未渲染');
  const weakCount = await ev(`document.querySelectorAll('#result-evaluation .eval-weak .badge').length`);
  assert(weakCount >= 1, 'AI 评价区没有显示薄弱章节');
  assert(await ev(`document.querySelector('#result-evaluation .eval-compare')?.innerText.length > 10`), 'AI 评价区缺少阶段对比');
  const evalApi = await api(`/api/sessions/${sid}`);
  assert(evalApi.evaluation_status === 'done' && evalApi.evaluation_md.includes('老师评语'), '自动评价结果未保存到数据库');
  assert(evalApi.archive?.evaluation_status === 'done' && evalApi.archive?.snapshot?.weak_chapters?.length >= 1, '考试归档快照不完整');
  assert(!!evalApi.archive?.evaluation_meta?.route_name && !!evalApi.archive?.evaluation_meta?.model, '评价元数据缺少路由/模型');
  assert(mockLog.length === 1 && mockLog[0].payload.model === 'mock-eval-model' && mockLog[0].auth === 'Bearer e2e-eval-key', '评价请求未使用当前生效路由');
  const prompt = mockLog[0].payload.messages[mockLog[0].payload.messages.length - 1].content;
  assert(prompt.includes(TITLE) && prompt.includes('错题与薄弱条目') && prompt.includes('上一阶段对比'), '评价提示缺少归档快照内容');
  log(`交卷自动评价、归档及提示词内容通过（薄弱章节 ${weakCount} 个）`);

  /* 失败重试 */
  failMode.on = true;
  await click('#result-evaluation [data-action="session-evaluate"]');
  await waitFor(`document.querySelector('#result-evaluation[data-eval-status="failed"] .eval-error')`, '评价失败状态展示');
  assert(await ev(`document.querySelector('#result-evaluation [data-action="session-evaluate"]')?.textContent.trim() === '重试生成'`), '失败后按钮未变为重试生成');
  await toastContains('AI 评价生成失败');
  await waitFor(`!document.querySelector('#result-evaluation .eval-md')`, '失败后清空旧评价');
  log('AI 评价失败状态与重试按钮通过');
  failMode.on = false;
  await click('#result-evaluation [data-action="session-evaluate"]');
  await waitFor(`document.querySelector('#result-evaluation[data-eval-status="done"] .eval-md')`, '重试评价成功');
  await toastContains('AI 评价已生成并归档');
  log('AI 评价失败重试通过');

  /* 自评分变更 → stale → 更新评价 */
  // 保持这道错题为 0 分：既要触发“评分已变更”，也要保留薄弱章节供归档查询验证。
  await ev(`(() => { const form = document.querySelector('.grade-form[data-qid="${q1.id}"]'); const input = form?.querySelector('input[name="self_score"]'); if (!input) return false; input.value = '0'; form.requestSubmit(); return true; })()`);
  await waitFor(`document.querySelector('#result-evaluation[data-eval-status="stale"]')`, '改分后评价标记待更新');
  assert(await ev(`document.querySelector('#result-evaluation .eval-head')?.innerText.includes('待更新')`), '改分后未展示待更新状态');
  assert(await ev(`document.querySelector('#result-evaluation [data-action="session-evaluate"]')?.textContent.trim() === '更新评价'`), '改分后按钮未变为更新评价');
  await click('#result-evaluation [data-action="session-evaluate"]');
  await waitFor(`document.querySelector('#result-evaluation[data-eval-status="done"] .eval-md')`, '更新评价完成');
  await toastContains('AI 评价已生成并归档');
  log('改分后 stale 状态与重新生成评价通过');

  /* 归档查询与历史页筛选 */
  const archives = await api('/api/archives?q=' + encodeURIComponent(TITLE) + '&evaluation_status=done');
  assert(archives.total === 1 && Number(archives.items[0].id) === sid, '归档接口按标题/评价状态查询失败');
  assert(archives.items[0].evaluation_has_content === true && archives.items[0].weak_chapters.length >= 1, '归档查询结果缺少评价内容或薄弱章节');
  assert(archives.items[0].comparison?.available === true, '归档查询缺少阶段对比');
  log('归档接口查询通过');

  await go('#/history', `document.querySelector('#history-filter-form')`, '答题记录页');
  await setVal('#history-q', TITLE);
  await setVal('#history-eval', 'done');
  await ev(`document.querySelector('#history-filter-form').requestSubmit()`);
  await waitFor(`document.querySelectorAll('.table-wrap tbody tr').length === 1 && document.querySelector('.table-wrap tbody').innerText.includes(${JSON.stringify(TITLE)})`, '历史页筛选出本次归档');
  assert(await ev(`document.querySelector('.table-wrap tbody').innerText.includes('AI 已评价')`), '历史页未显示 AI 已评价状态');
  assert(await ev(`Boolean(document.querySelector('.table-wrap tbody a[href="#/session/${sid}"]'))`), '历史页缺少查看结果入口');
  await click('[data-action="history-reset-filter"]');
  await waitFor(`document.querySelector('#history-q').value === '' && document.querySelector('#history-eval').value === ''`, '历史筛选重置');
  log('历史页评价状态/标题查询与查看入口通过');

  /* 最终评价截图 */
  await go(`#/session/${sid}`, `document.querySelector('#result-evaluation[data-eval-status="done"] .eval-md')`, '回到结果页准备截图');
  await ev(`(() => { const el = document.querySelector('#result-evaluation'); if (el) el.scrollIntoView({ block: 'center' }); return true; })()`);
  await waitFor(`!document.querySelector('#toastRoot')?.children.length`, 'toast 消失后截图', 9000);
  await sleep(250);
  await shot('ui-ai-evaluation.png');

  const fatal = problems.filter((p) => !p.includes('favicon') && !p.includes('mock evaluation upstream unavailable'));
  if (fatal.length) throw new Error('页面错误：\n' + fatal.join('\n'));
  console.log('AI_EVALUATION_E2E_RESULT=PASS');
} catch (err) {
  console.error('AI_EVALUATION_E2E_RESULT=FAIL');
  console.error(err?.stack || err);
  if (problems.length) console.error('页面错误汇总：\n' + problems.join('\n'));
  process.exitCode = 1;
} finally {
  try { await closeBrowser(); } catch {}
  try {
    for (const sid of createdSessionIds) {
      const res = await fetch(`${BASE}/api/sessions/${sid}`, { method: 'DELETE' });
      if (!res.ok && res.status !== 404) console.error('清理测试会话失败：' + sid + ' ' + res.status);
    }
  } catch (e) { console.error('清理测试会话异常：' + e.message); }
  try {
    for (const qid of [q1?.id, q2?.id].filter(Boolean)) {
      if (!baselineWrongQids.has(Number(qid))) {
        const res = await fetch(`${BASE}/api/wrong-book/${qid}`, { method: 'DELETE' });
        if (!res.ok && res.status !== 404) console.error('清理测试错题本失败：' + qid + ' ' + res.status);
      }
    }
  } catch (e) { console.error('清理测试错题本异常：' + e.message); }
  try {
    if (originalActiveId) await api(`/api/ai/routes/${originalActiveId}/activate`, 'POST');
    if (createdRouteId) {
      const res = await fetch(`${BASE}/api/ai/routes/${createdRouteId}`, { method: 'DELETE' });
      if (!res.ok && res.status !== 404) console.error('清理测试路由失败：' + createdRouteId + ' ' + res.status);
    }
  } catch (e) { console.error('恢复 AI 路由失败：' + e.message); }
  try { mock.close(); } catch {}
  log('清理完成');
}

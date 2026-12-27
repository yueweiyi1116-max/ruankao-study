import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9333;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[E2E] ${s}`);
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

await fs.mkdir(E2E, { recursive: true });
await fs.mkdir(DOCS, { recursive: true });
await fs.rm(PROFILE, { recursive: true, force: true });

const edgeProc = spawn(EDGE, [
  '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check',
  '--disable-background-networking', '--disable-extensions', '--disable-sync',
  `--remote-debugging-port=${CDP_PORT}`, `--user-data-dir=${PROFILE}`, '--window-size=1440,1000', BASE,
], { stdio: 'ignore', windowsHide: true });

let ws;
const problems = [];
const createdSessions = [];
const tempQStems = [];
let browserClosed = false;

async function closeBrowser() {
  if (browserClosed) return;
  browserClosed = true;
  try { if (ws && ws.readyState === 1) ws.close(); } catch {}
  try { edgeProc.kill(); } catch {}
  await sleep(600);
  try { await fs.rm(PROFILE, { recursive: true, force: true }); } catch {}
}

try {
  // 等待 CDP 页面出现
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
      pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });
  }
  await send('Runtime.enable');
  await send('Log.enable');
  await send('Page.enable');
  await send('Network.enable');
  await send('Page.reload', { ignoreCache: true });
  await sleep(1200);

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
    await sleep(200);
  }
  async function setVal(selector, value) {
    const ok = await ev(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.value = ${JSON.stringify(value)}; el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
    assert(ok, '找不到输入框 ' + selector);
  }
  async function click(selector) {
    const ok = await ev(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.click(); return true; })()`);
    assert(ok, '找不到按钮 ' + selector);
  }
  async function clickInCard(cardSelector, cardText, buttonSelector) {
    const ok = await ev(`(() => { const card = [...document.querySelectorAll(${JSON.stringify(cardSelector)})].find((c) => c.innerText.includes(${JSON.stringify(cardText)})); const el = card?.querySelector(${JSON.stringify(buttonSelector)}); if (!el) return false; el.click(); return true; })()`);
    assert(ok, `在卡片 ${cardText} 中找不到按钮 ${buttonSelector}`);
  }
  async function acceptConfirm() {
    await waitFor(`document.querySelector('.confirm-layer [data-confirm-ok]')`, '页面内确认弹窗');
    await click('.confirm-layer [data-confirm-ok]');
    await waitFor(`!document.querySelector('.confirm-layer')`, '确认弹窗关闭');
  }
  async function shot(name, fullPage = false) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true, captureBeyondViewport: fullPage });
    const file = path.join(DOCS, name);
    await fs.writeFile(file, Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }
  async function toastContains(text, timeout = 12000) {
    await waitFor(`document.querySelector('#toastRoot')?.innerText.includes(${JSON.stringify(text)})`, 'toast: ' + text, timeout);
  }
  async function waitApi(p, pred, label, timeout = 12000) {
    const started = Date.now();
    while (Date.now() - started < timeout) {
      const data = await api(p);
      if (pred(data)) return data;
      await sleep(200);
    }
    throw new Error('等待接口状态超时：' + label + ' ' + p);
  }

  // 初始状态核对
  const health0 = await api('/api/health');
  log('初始计数：' + JSON.stringify(health0.counts));

  // 1. Dashboard
  log('初始页面：' + await ev(`JSON.stringify({ href: location.href, ready: document.readyState, title: document.title, body: document.body.innerText.slice(0, 300) })`));
  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('备考概览') && document.querySelector('.hero')`, '仪表盘渲染');
  await waitFor(`document.querySelectorAll('#sidebar .nav-item').length >= 8`, '侧栏导航');
  await shot('ui-dashboard.png');
  const dash = await ev(`document.querySelector('#view').innerText.slice(0, 1200)`);
  log('仪表盘：' + dash.replace(/\s+/g, ' ').slice(0, 140));

  // 2. Papers
  await go('#/papers', `document.querySelectorAll('.paper-card').length > 0`, '套卷列表');
  const paperCount = await ev(`document.querySelectorAll('.paper-card').length`);
  log(`套卷卡片：${paperCount}`);

  // 3. Questions filtering
  await go('#/questions', `document.querySelectorAll('.q-card').length > 0`, '题库加载');
  const qTotalA = await ev(`document.querySelector('#qResults').innerText.match(/共\\s*(\\d+)\\s*题/)?.[1]`);
  log(`题库总数显示：${qTotalA}`);
  await setVal('#qSearch', 'E2E不存在题目');
  await waitFor(`document.querySelector('#qResults')?.innerText.includes('没有符合条件的题目')`, '题库筛选空状态');
  await click('[data-action="reset-q-filters"]');
  await waitFor(`document.querySelectorAll('.q-card').length > 0`, '题库重置');

  // 4. 新建题目（UI 写入）
  const tmpStem = 'E2E 临时题目：数据库写入链路验证（自动清理）';
  tempQStems.push(tmpStem);
  await click('[data-action="open-question-form"]');
  await waitFor(`document.querySelector('#question-form')`, '新建题目表单');
  await setVal('#qf-stem', tmpStem);
  await setVal('#qf-options', '选项一\n选项二\n选项三\n选项四');
  await setVal('#qf-answer', 'A');
  await setVal('#qf-explanation', '这是端到端测试解析。');
  await setVal('#qf-tags', 'E2E测试');
  await ev(`document.querySelector('#question-form').requestSubmit()`);
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '新建题目保存');
  await toastContains('题目已加入题库');
  const createdQ = await api('/api/questions?search=' + encodeURIComponent('E2E 临时题目'));
  assert(createdQ.items.length >= 1, '新建题目未写入数据库');
  log(`新建题目成功，ID=${createdQ.items[0].id}`);

  // 5. 通过 UI 开始单题练习并答题
  await setVal('#qSearch', 'E2E 临时题目');
  await waitFor(`document.querySelectorAll('.q-card').length === 1 && document.querySelector('.q-card').innerText.includes('E2E 临时题目')`, '搜索到新题');
  await click('.q-card [data-action="practice-question"]');
  await waitFor(`location.hash.startsWith('#/session/') && document.querySelector('#quizStage .choices .choice')`, '答题页面');
  const sid = Number((await ev(`location.hash`)).split('/').pop());
  createdSessions.push(sid);
  log(`答题会话 ID=${sid}`);
  await click('#quizStage .choice[data-key="A"]');
  await waitFor(`document.querySelector('#quizStage .choice.selected') && document.querySelector('#quizStage .save-status.ok')`, '答案自动保存');
  await click('#quizStage [data-action="quiz-submit"]');
  await waitFor(`document.querySelector('.result-summary') && document.querySelector('.result-q')`, '提交并显示结果');
  const resultText = await ev(`document.querySelector('.result-summary').innerText.replace(/\\s+/g, ' ').slice(0, 240)`);
  log('结果页：' + resultText);
  await shot('ui-result.png');

  // 6. 自评改分（0 分 → 触发错题本）
  const gradeForm = await ev(`(() => { const f = document.querySelector('.grade-form'); const inp = f?.querySelector('input[name="self_score"]'); if (!f || !inp) return null; inp.value = '0'; inp.dispatchEvent(new Event('input', { bubbles: true })); const com = f.querySelector('input[name="comment"]'); if (com) com.value = 'E2E 自评测试'; f.requestSubmit(); return { bid: Number(f.dataset.sid), qid: Number(f.dataset.qid) }; })()`);
  assert(gradeForm, '找不到自评表单');
  await toastContains('评分已保存');
  await waitFor(`document.querySelector('.result-summary')`, '自评后刷新结果');
  log('自评保存成功（0 分）');

  // 7. 错题本 + 编辑错因笔记
  await go('#/wrong', `document.querySelector('.wrong-card')`, '错题本');
  const wrongText = await ev(`document.querySelector('.wrong-card').innerText.replace(/\\s+/g, ' ').slice(0, 160)`);
  log('错题卡片：' + wrongText);
  await click('.wrong-card [data-action="wrong-edit"]');
  await waitFor(`document.querySelector('#wrong-note-form')`, '错因编辑表单');
  await setVal('#wn-reason', '概念不清');
  await setVal('#wn-note', 'E2E 笔记：注意区分相似概念。');
  await ev(`document.querySelector('#wrong-note-form').requestSubmit()`);
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '错因笔记保存');
  await toastContains('错因与笔记已保存');
  await waitFor(`document.querySelector('.wrong-card')?.innerText.includes('概念不清')`, '错题笔记回显');
  log('错因笔记保存并回显');
  await shot('ui-wrong.png');

  // 8. 知识点：查看 + 新建 Markdown + 删除
  await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 0`, '知识点目录');
  await click('.kp-card');
  await waitFor(`document.querySelector('#modalRoot .modal .md')`, '知识点正文弹窗');
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭知识点弹窗');
  await click('[data-action="new-knowledge"]');
  await waitFor(`document.querySelector('#kp-form')`, '新建知识点表单');
  await setVal('#kp-title', 'E2E 临时知识点');
  await setVal('#kp-summary', '端到端测试摘要');
  await setVal('#kp-content', '## 定义\n\n这是一个 **E2E** 测试知识点。\n\n- 要点一\n- 要点二');
  await setVal('#kp-tags', 'E2E测试, 临时');
  await ev(`document.querySelector('#kp-form').requestSubmit()`);
  await waitFor(`document.querySelector('#modalRoot .modal .md')?.innerText.includes('E2E')`, '新知识点查看弹窗');
  const kpList = await api('/api/knowledge?search=' + encodeURIComponent('E2E 临时知识点'));
  assert(kpList.items.length === 1, '新建知识点未写入数据库');
  log('知识点创建/查看成功，ID=' + kpList.items[0].id);
  const kpBefore = await api('/api/knowledge/' + kpList.items[0].id);
  await click('#modalRoot [data-action="set-kp-status"][data-status="mastered"]');
  const kpAfter = await waitApi('/api/knowledge/' + kpList.items[0].id, (d) => d.mastery_status === 'mastered', '知识点状态落库');
  await waitFor(`document.querySelector('#modalRoot .modal .btn.primary[data-action="set-kp-status"][data-status="mastered"]')`, '知识点状态更新后弹窗刷新');
  assert(kpAfter.mastery_status === 'mastered', '知识点掌握状态未保存');
  log('知识点掌握状态更新成功');
  await click('#modalRoot [data-action="delete-knowledge"]');
  await acceptConfirm();
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '删除知识点');
  await toastContains('知识点已删除');
  const kpGone = await api('/api/knowledge?search=' + encodeURIComponent('E2E 临时知识点'));
  assert(kpGone.items.length === 0, '知识点删除失败');
  log('知识点删除成功');

  // 9. 学习资料查看
  await go('#/documents', `document.querySelectorAll('.doc-card').length > 0`, '资料库');
  await click('.doc-card');
  await waitFor(`document.querySelector('#modalRoot .modal .md')`, '资料正文弹窗');
  const docModalTitle = await ev(`document.querySelector('#modalRoot .modal .modal-title, #modalRoot .modal h3, #modalRoot .modal-head')?.innerText || '（已打开）'`);
  log('资料查看弹窗：' + docModalTitle.replace(/\s+/g, ' ').slice(0, 80));
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭资料弹窗');

  // 10. 计划：新建临时计划 + 添加任务 + 勾选完成 + 删除
  await go('#/plans', `document.querySelectorAll('.plan-card').length >= 1`, '学习计划');
  const planCountBefore = await ev(`document.querySelectorAll('.plan-card').length`);
  await click('[data-action="new-plan"]');
  await waitFor(`document.querySelector('#plan-form')`, '新建计划表单');
  await setVal('#plan-title', 'E2E 临时计划');
  await setVal('#plan-desc', '端到端测试计划，自动清理');
  await ev(`document.querySelector('#plan-form').requestSubmit()`);
  await waitFor(`!document.querySelector('#modalRoot .modal') && document.querySelector('#view').innerText.includes('E2E 临时计划')`, '计划保存');
  await toastContains('计划已创建');
  await clickInCard('.plan-card', 'E2E 临时计划', '[data-action="new-task"]');
  await waitFor(`document.querySelector('#task-form')`, '新建任务表单');
  await setVal('#task-title', 'E2E 临时任务');
  await setVal('#task-desc', '休息调整：计划管理链路验证（手动确认任务）');
  await ev(`document.querySelector('#task-form').requestSubmit()`);
  await waitFor(`!document.querySelector('#modalRoot .modal') && document.querySelector('#view').innerText.includes('E2E 临时任务')`, '任务保存');
  await toastContains('任务已添加');
  const plansAfterAdd = await api('/api/plans');
  const tmpPlan = plansAfterAdd.items.find((p) => p.title === 'E2E 临时计划');
  assert(tmpPlan, '临时计划未入库');
  const planDetail = await api('/api/plans/' + tmpPlan.id);
  const allTasks = [...(planDetail.phases || []).flatMap((ph) => ph.tasks || []), ...(planDetail.tasks || [])];
  const tmpTask = allTasks.find((t) => t.title === 'E2E 临时任务');
  assert(tmpTask, '临时任务未入库');
  log(`计划任务创建成功：plan=${tmpPlan.id}, task=${tmpTask.id}`);
  await ev(`(() => { const card = [...document.querySelectorAll('.plan-card')].find((c) => c.innerText.includes('E2E 临时计划')); const row = [...card.querySelectorAll('.task-row')].find((r) => r.innerText.includes('E2E 临时任务')); row.querySelector('.task-check').click(); })()`);
  await waitFor(`(() => { const card = [...document.querySelectorAll('.plan-card')].find((c) => c.innerText.includes('E2E 临时计划')); const row = [...card.querySelectorAll('.task-row')].find((r) => r.innerText.includes('E2E 临时任务')); return row?.classList.contains('done'); })()`, '任务勾选完成');
  const taskDone = await api('/api/plans/' + tmpPlan.id);
  const tDone = [...(taskDone.phases || []).flatMap((ph) => ph.tasks || []), ...(taskDone.tasks || [])].find((t) => t.id === tmpTask.id);
  assert(tDone.completed === true, '任务完成状态未落库');
  log('计划任务勾选完成并落库');
  await clickInCard('.plan-card', 'E2E 临时计划', '[data-action="delete-plan"]');
  await acceptConfirm();
  await waitFor(`!document.querySelector('#view').innerText.includes('E2E 临时计划')`, '删除临时计划');
  await toastContains('计划已删除');
  const plansAfterDelete = await api('/api/plans');
  assert(!plansAfterDelete.items.some((p) => p.title === 'E2E 临时计划'), '计划删除失败');
  const planCountAfter = await ev(`document.querySelectorAll('.plan-card').length`);
  assert(planCountAfter === planCountBefore, '计划数量未恢复');
  log('计划创建/任务添加/完成/删除全部通过');

  // 11. 设置页
  await go('#/settings', `document.querySelector('#settings-form')`, '设置页');
  log('设置页已加载');
  const settingsHealth = await api('/api/health');
  log('当前计数：' + JSON.stringify(settingsHealth.counts));

  // 12. 答题记录页（此时会话仍在）
  await go('#/history', `document.querySelector('#pageEyebrow')?.innerText.includes('答题记录')`, '答题记录页');
  const historyText = await ev(`document.querySelector('#view').innerText.replace(/\\s+/g, ' ').slice(0, 260)`);
  log('答题记录：' + historyText);
  await shot('ui-history.png');

  // 13. 清理 UI 写入的临时题目（通过 UI 删除，验证删除链路）
  await go('#/questions', `document.querySelectorAll('.q-card').length > 0`, '题库');
  await setVal('#qSearch', 'E2E 临时题目');
  await waitFor(`document.querySelectorAll('.q-card').length === 1`, '搜索临时题目');
  await click('.q-card [data-action="delete-question"]');
  await acceptConfirm();
  await waitFor(`document.querySelector('#qResults')?.innerText.includes('没有符合条件的题目')`, '删除临时题目');
  await toastContains('题目已删除');
  log('临时题目删除成功');

  // 清理会话与错题（保证交付数据库为纯净初始状态）
  for (const s of createdSessions) {
    try { await api('/api/sessions/' + s, 'DELETE'); } catch {}
  }
  try { await api('/api/wrong-book/' + gradeForm.qid, 'DELETE'); } catch {}
  await sleep(500);
  const health1 = await api('/api/health');
  log('清理后计数：' + JSON.stringify(health1.counts));

  // 记录任何未处理的问题（非致命，汇总后抛错）
  const fatal = problems.filter((p) => !p.includes('favicon'));
  if (fatal.length) {
    console.error('\n[E2E] 页面错误：\n' + fatal.join('\n'));
    throw new Error(`页面出现 ${fatal.length} 个错误`);
  }
  log('全部端到端测试通过 ✅');
  console.log('E2E_RESULT=PASS');
} catch (err) {
  console.error('E2E_RESULT=FAIL');
  console.error(err?.stack || err);
  if (problems.length) console.error('页面错误汇总：\n' + problems.join('\n'));
  process.exitCode = 1;
} finally {
  try { await closeBrowser(); } catch {}
}

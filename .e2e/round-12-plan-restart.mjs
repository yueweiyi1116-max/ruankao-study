import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile-plan-restart');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9352;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[PLAN-RESTART-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };

let ws;
let edgeProc;
let browserClosed = false;
let baselineCounts = null;
let baselineStage = null;
let baselineWrongIds = new Set();
let addedWrongQid = null;
let practiceSid = null;
let baselineChapterNotes = false;
const problems = [];
let failed = null;
const TODAY_CARD = `Array.from(document.querySelectorAll('.card.card-pad')).find(c => c.querySelector('h2')?.innerText.trim() === '今日任务')`;

function apiCall(pathname, { method = 'GET', body } = {}) {
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  return fetch(BASE + pathname, init).then(async (res) => {
    const text = await res.text();
    let data;
    try { data = text ? JSON.parse(text) : {}; } catch { data = text; }
    if (!res.ok) throw new Error(`${method} ${pathname} -> HTTP ${res.status}: ${typeof data === 'string' ? data.slice(0, 200) : data?.error || 'unknown'}`);
    return data;
  });
}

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

  baselineCounts = (await apiCall('/api/health')).counts;
  const chapters = await apiCall('/api/chapters');
  const ch1 = chapters.items.find((c) => Number(c.id) === 1);
  assert(ch1, '基线缺少第 1 章');
  baselineChapterNotes = Boolean(ch1.notes_completed);
  const basePlan = await apiCall('/api/plans/1');
  assert(basePlan.task_count === 115, '基线计划任务数不是 115');
  const wrongBase = await apiCall('/api/wrong-book');
  baselineWrongIds = new Set((wrongBase.items || []).map((it) => Number(it.question.id)));
  log('基线计数：' + JSON.stringify(baselineCounts) + '，第 1 章笔记=' + baselineChapterNotes);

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
      if (e.level === 'error') problems.push(`LOG ERROR: ${e.text} ${e.url || ''}`);
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      problems.push('CONSOLE ERROR: ' + msg.params.args.map((a) => a.value ?? a.description ?? '').join(' '));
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
  await send('Page.reload', { ignoreCache: true });
  await sleep(1000);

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
  async function click(selector) {
    const ok = await ev(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.click(); return true; })()`);
    assert(ok, '找不到按钮 ' + selector);
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    await fs.writeFile(path.join(DOCS, name), Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }

  // 1. 新基线计划：今日任务应只有 12-27 重启的 2 项，且带目标、链接和进度
  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('备考概览')`, '进入首页');
  await waitFor(`${TODAY_CARD} && (${TODAY_CARD}).querySelectorAll('.task-mini-rich').length === 2`, '今日任务 2 项');
  const todayText = await ev(`Array.from((${TODAY_CARD}).querySelectorAll('.task-mini-rich')).map(e => e.innerText).join('\\n')`);
  assert(todayText.includes('重启备考：完成摸底测试（30 题）'), '今日缺少重启摸底任务');
  assert(todayText.includes('计算机系统（上）：数据表示、运算与组成'), '今日缺少计算机系统任务');
  assert(!todayText.includes('复盘已生成的 5 章资料'), '今日任务仍是旧五章复盘');
  assert(todayText.includes('72%') && todayText.includes('11%'), '今日任务未显示核验进度');
  const tonightLinks = await ev(`Array.from((${TODAY_CARD}).querySelectorAll('.task-mini-rich')).flatMap(e => Array.from(e.querySelectorAll('a')).map(a => a.getAttribute('href')))`);
  assert(tonightLinks.includes('#/papers?paper=4'), '今日任务缺少摸底套卷链接');
  assert(tonightLinks.some((href) => href.includes('#/knowledge?chapter=1') && href.includes('task=104')), '今日任务缺少学习笔记分组链接');
  assert(tonightLinks.includes('#/papers?paper=5'), '今日任务缺少章节测试链接');
  assert(await ev(`Boolean((${TODAY_CARD})?.querySelector('[data-action="open-task"][data-id="104"]'))`), '今日任务缺少任务详情入口');
  await ev(`(${TODAY_CARD}).querySelector('[data-action="open-task"][data-id="104"]').click()`);
  await waitFor(`document.querySelector('#modalRoot .task-detail-top') && document.querySelector('#modalRoot .modal').innerText.includes('章节测试')`, '任务详情弹窗');
  const detailText = await ev(`document.querySelector('#modalRoot .modal').innerText`);
  assert(detailText.includes('学习笔记') && detailText.includes('章节测试'), '任务详情缺少自动判定规则');
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭任务详情');
  await shot('ui-dashboard.png');
  log('今日任务：2 项，目标/进度/链接/详情入口均通过');

  // 2. 计划页应显示 4 阶段 115 任务的新基线
  await go('#/plans', `document.querySelector('.plan-card')`, '计划页');
  const planText = await ev(`document.querySelector('.plan-card')?.innerText || ''`);
  assert(planText.includes('2027 上半年备考计划（12-27 重启版）'), '计划标题不是重启版');
  assert(planText.includes('115'), '计划页未显示 115 任务');
  const phaseCount = await ev(`document.querySelectorAll('.plan-card details.phase').length`);
  assert(phaseCount === 4, '计划阶段数不是 4：' + phaseCount);
  log('计划页：4 阶段 / 115 任务');
  await shot('ui-plan-restart.png');
  await go('#/dashboard', `${TODAY_CARD} && (${TODAY_CARD}).querySelectorAll('.task-mini-rich').length === 2`, '返回概览');

  // 3. 章节笔记勾选 -> 自动重算任务进度，不要求交付物
  await go('#/knowledge?chapter=1', `document.querySelector('.chapter-note-check[data-chapter-id="1"]')`, '知识点章节 1');
  const beforeCh = await apiCall('/api/chapters');
  const beforeNotes = Boolean(beforeCh.items.find((c) => Number(c.id) === 1).notes_completed);
  const beforePlan = await apiCall('/api/plans/1');
  const beforePct = beforePlan.tasks.find((t) => Number(t.id) === 104).progress.percent;
  await click('.chapter-note-check[data-chapter-id="1"]');
  const targetNotes = !beforeNotes;
  await waitFor(`fetch('/api/chapters').then(r => r.json()).then(d => d.items.find(c => Number(c.id) === 1).notes_completed === ${targetNotes})`, '章节笔记状态保存');
  await sleep(300);
  const afterPlan = await apiCall('/api/plans/1');
  const afterTask = afterPlan.tasks.find((t) => Number(t.id) === 104);
  assert(afterTask.requirements.some((r) => r.code === 'notes' && r.met === targetNotes), '笔记条件未随勾选更新');
  assert(afterTask.progress.percent !== beforePct, '任务进度未随笔记状态重算');
  await go('#/dashboard', `${TODAY_CARD} && (${TODAY_CARD}).querySelectorAll('.task-mini-rich').length === 2`, '返回概览验证进度');
  const pctText = await ev(`Array.from((${TODAY_CARD}).querySelectorAll('.task-mini-rich')).find(e => e.innerText.includes('计算机系统（上）'))?.innerText || ''`);
  assert(pctText.includes(`${Math.round(afterTask.progress.percent)}%`), '概览页面未显示重算后的任务进度');
  log(`笔记勾选：${beforeNotes ? '已完成->未完成' : '未完成->已完成'}，任务进度 ${beforePct}% -> ${afterTask.progress.percent}%`);
  // 还原笔记状态并确认自动重算
  await apiCall('/api/chapters/1/notes', { method: 'PUT', body: { completed: baselineChapterNotes } });
  await sleep(250);
  const restoredPlan = await apiCall('/api/plans/1');
  const restoredTask = restoredPlan.tasks.find((t) => Number(t.id) === 104);
  assert(Boolean(restoredTask.requirements.find((r) => r.code === 'notes').met) === baselineChapterNotes, '笔记状态未被还原');
  assert(restoredTask.completed === false, '未完成测试时组合任务不应完成');

  // 4. 错题本按钮文案应为“查看”，而不是“查看 / 下一题”
  await go('#/wrong', `document.querySelector('.wrong-card [data-action="wrong-view"]')`, '错题本');
  const viewBtnTexts = await ev(`Array.from(document.querySelectorAll('.wrong-card [data-action="wrong-view"]')).map(e => e.innerText.trim())`);
  assert(viewBtnTexts.length > 0 && viewBtnTexts.every((t) => t === '查看'), '错题本按钮文案仍不是“查看”：' + JSON.stringify(viewBtnTexts.slice(0, 5)));
  log('错题本按钮文案：查看');

  // 5. 从错题本进入单题练习，提交后能回到错题本
  const qList = await apiCall('/api/questions?page_size=100&question_type=single');
  const tempQ = (qList.items || []).find((q) => !baselineWrongIds.has(Number(q.id)) && q.in_wrong_book === false && Array.isArray(q.answer) && q.answer.length === 1);
  assert(tempQ, '找不到可用于测试的未入错题本单选题');
  addedWrongQid = Number(tempQ.id);
  const correctKey = String(tempQ.answer[0]);
  await apiCall('/api/wrong-book', { method: 'POST', body: { question_id: addedWrongQid, reason: 'E2E 临时错题', note: '测试后自动清理' } });
  await go('#/dashboard', `${TODAY_CARD} && (${TODAY_CARD}).querySelectorAll('.task-mini-rich').length === 2`, '刷新概览');
  await go('#/wrong', `document.querySelector('.wrong-card [data-action="wrong-practice"][data-qid="${addedWrongQid}"]')`, '临时错题出现在错题本');
  await click(`.wrong-card [data-action="wrong-practice"][data-qid="${addedWrongQid}"]`);
  await waitFor(`location.hash.startsWith('#/session/') && document.querySelector('#quizStage .choices .choice')`, '单题练习页');
  practiceSid = Number((await ev('location.hash')).split('/').pop().split('?')[0]);
  assert(practiceSid, '单题练习会话 id 为空');
  await click(`#quizStage .choice[data-key="${correctKey}"]`);
  await waitFor(`document.querySelector('#quizStage .choice.selected') && document.querySelector('#quizStage .save-status.ok')`, '选项保存');
  await click('#quizStage [data-action="quiz-submit"]');
  await waitFor(`document.querySelector('.result-summary')`, '单题结果页');
  const backLinks = await ev(`Array.from(document.querySelectorAll('a[href="#/wrong"]')).map(e => e.innerText.trim())`);
  assert(backLinks.includes('回到错题本'), '单题练习结果页缺少“回到错题本”按钮');
  await click('.result-summary a[href="#/wrong"]');
  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('错题本') && document.querySelectorAll('.wrong-card').length > 0`, '返回错题本');
  log('单题练习结果页：返回错题本通过');

  assert(problems.length === 0, '页面出现错误：' + problems.join(' | '));
  log('PLAN_RESTART_E2E_RESULT=PASS');
} catch (err) {
  failed = err;
  console.error(err.stack || err);
} finally {
  if (practiceSid) {
    try { await apiCall(`/api/sessions/${practiceSid}`, { method: 'DELETE' }); log('已清理临时会话 #' + practiceSid); } catch (e) { log('清理会话失败：' + e.message); }
  }
  if (addedWrongQid && !baselineWrongIds.has(addedWrongQid)) {
    try { await apiCall(`/api/wrong-book/${addedWrongQid}`, { method: 'DELETE' }); log('已清理临时错题记录 #' + addedWrongQid); } catch (e) { log('清理错题失败：' + e.message); }
  }
  try {
    const chapters = await apiCall('/api/chapters');
    const ch1 = chapters.items.find((c) => Number(c.id) === 1);
    if (ch1 && Boolean(ch1.notes_completed) !== baselineChapterNotes) {
      await apiCall('/api/chapters/1/notes', { method: 'PUT', body: { completed: baselineChapterNotes } });
      log('已还原章节 1 笔记状态');
    }
  } catch (e) { log('还原章节笔记失败：' + e.message); }
  try {
    if (baselineCounts) {
      const after = (await apiCall('/api/health')).counts;
      log('清理后计数：' + JSON.stringify(after));
    }
  } catch {}
  await closeBrowser();
  if (failed) process.exitCode = 1;
}

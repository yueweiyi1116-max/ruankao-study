import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-17-task-celebrate');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9357);
const DB = DB_PATH;

const TEMP_TITLE = 'E2E 今日完成庆祝（自动清理）';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[ROUND17-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };
const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());

let ws;
let edgeProc;
let browserClosed = false;
let createdSessionId = null;
let createdTaskId = null;
const syntheticWrongIds = [];
let baselineWrongTotal = 0;
let baselineTodayIds = [];
const problems = [];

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
async function cleanup() {
  try {
    if (createdSessionId) {
      await apiCall(`/api/sessions/${createdSessionId}`, { method: 'DELETE' });
      log(`已清理测试会话 #${createdSessionId}`);
      createdSessionId = null;
    }
  } catch (err) { problems.push('cleanup session: ' + err.message); }
  for (const qid of syntheticWrongIds) {
    try {
      await apiCall(`/api/wrong-book/${qid}`, { method: 'DELETE' });
    } catch (err) { problems.push('cleanup wrong ' + qid + ': ' + err.message); }
  }
  syntheticWrongIds.length = 0;
  try {
    if (createdTaskId) {
      await apiCall(`/api/tasks/${createdTaskId}`, { method: 'DELETE' });
      log(`已清理测试任务 #${createdTaskId}`);
      createdTaskId = null;
    }
  } catch (err) { problems.push('cleanup task: ' + err.message); }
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
  await fs.mkdir(DOCS, { recursive: true });
  await fs.rm(PROFILE, { recursive: true, force: true });

  // fixture 基线计划里今日任务可能尚未全部完成；先将今日未完成任务完成，
  // 自动判定且暂不可完成的任务顺延到明天，使验收前提“今日任务已全部完成”成立。
  const dashPre = await apiCall('/api/dashboard');
  const shiftedDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date(Date.now() + 2 * 86400000));
  for (const t of dashPre.today_tasks || []) {
    if (t.completed) continue;
    try {
      await apiCall(`/api/tasks/${t.id}`, { method: 'PUT', body: { completed: true } });
      log(`前置：完成任务 #${t.id}「${t.title}」`);
    } catch (err) {
      await apiCall(`/api/tasks/${t.id}`, { method: 'PUT', body: { task_date: shiftedDate, due_date: shiftedDate } });
      log(`前置：自动任务 #${t.id}「${t.title}」暂未达标，顺延到 ${shiftedDate}（原因：${err.message}）`);
    }
  }
  const afterShift = await apiCall('/api/dashboard');
  if (!(afterShift.today_tasks || []).length) {
    // 若今日任务全部被顺延，补一个已完成的手动基线任务，保证“今日任务已全部完成”且数量 > 0。
    const prePlans = await apiCall('/api/plans');
    const prePlanId = Number(prePlans.items[0].id);
    const baseTitle = 'E2E 今日基线任务（自动清理）';
    await apiCall(`/api/plans/${prePlanId}/tasks`, {
      method: 'POST',
      body: {
        title: baseTitle,
        description: '用于验证今日任务全部完成后的庆祝提示，测试结束自动清理。',
        task_date: today,
        due_date: today,
        task_type: 'review',
        priority: 'P2',
        estimated_minutes: 5,
        rule: { kind: 'manual' },
      },
    });
    const preDash = await apiCall('/api/dashboard');
    const baseTask = (preDash.today_tasks || []).find((t) => t.title === baseTitle);
    assert(baseTask, '自建今日基线任务失败');
    await apiCall(`/api/tasks/${baseTask.id}`, { method: 'PUT', body: { completed: true } });
    log(`前置：自建并完成今日基线任务 #${baseTask.id}`);
  }
  const dash0 = await apiCall('/api/dashboard');
  const done0 = dash0.today_tasks.filter((t) => t.completed).length;
  assert(dash0.today_tasks.length > 0 && done0 === dash0.today_tasks.length, '测试要求当前今日任务已全部完成，便于验证“全部完成”庆祝');
  baselineTodayIds = dash0.today_tasks.map((t) => Number(t.id)).sort((a, b) => a - b);
  const plans = await apiCall('/api/plans');
  const planId = Number(plans.items[0].id);

  // 1. 临时添加一个今日手动任务，勾选后应出现“全部完成”庆祝与首页提示。
  await apiCall(`/api/plans/${planId}/tasks`, {
    method: 'POST',
    body: {
      title: TEMP_TITLE,
      description: '用于验证今日任务全部完成后的提示与鼓励，测试结束自动删除。',
      task_date: today,
      due_date: today,
      task_type: 'review',
      priority: 'P2',
      estimated_minutes: 5,
      rule: { kind: 'manual' },
    },
  });
  const dash1 = await apiCall('/api/dashboard');
  const tempTask = dash1.today_tasks.find((t) => t.title === TEMP_TITLE);
  assert(tempTask, '新增临时今日任务后首页未出现该任务');
  createdTaskId = Number(tempTask.id);
  assert(tempTask.completed !== true, '临时今日任务初始应为待完成');
  assert(tempTask.rule?.kind === 'manual', '临时任务应为手动任务（可勾选）');
  const totalToday = dash1.today_tasks.length;
  assert(totalToday === done0 + 1, '新增后今日任务总数应为原数量 +1');
  log(`今日任务临时任务 #${createdTaskId}，原 ${done0}/${done0} 已完成，新增后完成 ${done0}/${totalToday}`);

  // 2. 临时制造 2 道“答对且仍在错题本”的题 + 1 道普通题，验证批量移出按钮。
  const wb = await apiCall('/api/wrong-book?status=pending&limit=500');
  baselineWrongTotal = Number(wb.total);
  const inWrong = new Set((wb.items || []).map((it) => Number(it.question.id)));
  const candidates = [];
  for (let page = 1; page <= 4 && candidates.length < 3; page++) {
    const data = await apiCall(`/api/questions?limit=100&page=${page}&question_type=single`);
    for (const q of data.items || []) {
      if (!inWrong.has(Number(q.id)) && Array.isArray(q.answer) && q.answer.length && !candidates.some((x) => Number(x.id) === Number(q.id))) {
        candidates.push(q);
      }
      if (candidates.length >= 3) break;
    }
  }
  assert(candidates.length >= 3, '测试库中可用单题不足 3 道');
  for (const q of candidates.slice(0, 2)) {
    await apiCall('/api/wrong-book', { method: 'POST', body: { question_id: Number(q.id), reason: 'E2E 临时错题（自动清理）' } });
    syntheticWrongIds.push(Number(q.id));
  }
  const questionIds = candidates.slice(0, 3).map((q) => Number(q.id));
  const session = await apiCall('/api/sessions', { method: 'POST', body: { mode: 'wrong', question_ids: questionIds, title: 'E2E 错题批量移出（自动清理）' } });
  createdSessionId = Number(session.id);
  assert(Number(session.total_questions) === 3, '临时错题练习应包含 3 题');
  for (const q of candidates.slice(0, 3)) {
    await apiCall(`/api/sessions/${createdSessionId}/answer`, { method: 'POST', body: { question_id: Number(q.id), answer: q.answer } });
  }
  const submitted = await apiCall(`/api/sessions/${createdSessionId}/submit`, { method: 'POST' });
  for (const q of submitted.questions) {
    assert(q.attempt?.is_correct === true, `临时题 ${q.id} 交卷后应判为正确`);
  }
  const correctWrong = submitted.questions.filter((q) => q.in_wrong_book && q.attempt?.is_correct === true);
  assert(correctWrong.length === 2, '交卷结果应恰好有 2 道答对且仍在错题本的题');
  // 避免结果页自动调用 AI 评价；只更新临时测试会话的归档状态。
  const py = [
    'import sqlite3, sys',
    'conn = sqlite3.connect(sys.argv[1])',
    'conn.execute("UPDATE exam_archives SET evaluation_status=\'done\', evaluation_error=\'\' WHERE session_id=?", (int(sys.argv[2]),))',
    'conn.commit()',
    'conn.close()',
  ].join('\n');
  execFileSync('python', ['-c', py, DB, String(createdSessionId)], { stdio: 'ignore' });
  log(`临时错题练习 #${createdSessionId}：2 道合成错题 + 1 道普通题，全部答对`);

  // 启动浏览器。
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
  await send('Page.reload', { ignoreCache: true });
  await sleep(900);
  async function ev(expression) {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true, userGesture: true });
    if (r.exceptionDetails) throw new Error('页面脚本异常：' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    return r.result?.value;
  }
  async function waitFor(expression, label, timeout = 15000) {
    const started = Date.now();
    while (Date.now() - started < timeout) {
      try { if (await ev(`Boolean(${expression})`)) return; } catch {}
      await sleep(150);
    }
    throw new Error(`等待超时（${label}）：${expression}`);
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    await fs.writeFile(path.join(DOCS, name), Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }

  // 3. 验证今日任务全部完成：点击临时任务复选框 → 鼓励提示＋首页横幅。
  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('备考概览')`, '进入备考概览');
  await waitFor(`document.querySelector('[data-action="toggle-task"][data-task-id="${createdTaskId}"]')`, '首页出现临时今日任务');
  const beforeClick = await ev(`(() => ({
    celebration: Boolean(document.querySelector('[data-today-celebration]')),
    sub: document.querySelector('.section-title .sub')?.innerText || '',
    checkboxDisabled: document.querySelector('[data-action="toggle-task"][data-task-id="${createdTaskId}"]')?.disabled === true,
  }))()`);
  assert(beforeClick.celebration === false, '存在未完成任务时首页不应显示全部完成横幅');
  assert(beforeClick.sub.includes(`完成 ${done0}/${totalToday}`), '首页任务进度文本不正确：' + beforeClick.sub);
  assert(beforeClick.checkboxDisabled === false, '临时手动任务复选框应可点击');
  const clicked = await ev(`(() => { const cb = document.querySelector('[data-action="toggle-task"][data-task-id="${createdTaskId}"]'); cb.click(); return true; })()`);
  assert(clicked, '点击临时任务复选框失败');
  await waitFor(`document.querySelector('.toast.celebrate')?.textContent.includes('今日任务已全部完成')`, '全部完成庆祝 toast');
  const toastText = await ev(`document.querySelector('.toast.celebrate')?.textContent || ''`);
  assert(toastText.includes('全部完成') && (toastText.includes('太棒了') || toastText.includes('坚持')), '庆祝提示缺少鼓励文案：' + toastText);
  await waitFor(`document.querySelector('[data-today-celebration]')`, '首页显示全部完成横幅');
  const afterClick = await ev(`(() => ({
    banner: document.querySelector('[data-today-celebration]')?.innerText || '',
    sub: document.querySelector('.section-title .sub')?.innerText || '',
    checked: document.querySelector('[data-action="toggle-task"][data-task-id="${createdTaskId}"]')?.checked === true,
  }))()`);
  assert(afterClick.checked === true, '临时任务完成后复选框应为选中');
  assert(afterClick.banner.includes('今日任务已全部完成') && afterClick.banner.includes(`${done0 + 1}/${totalToday} 项任务全部达标`) && afterClick.banner.includes('太棒了'), '首页完成横幅缺少任务进度/鼓励：' + afterClick.banner);
  assert(afterClick.sub.includes(`完成 ${done0 + 1}/${totalToday}`) && afterClick.sub.includes('全部完成'), '首页任务标题进度未显示全部完成：' + afterClick.sub);
  await shot('ui-today-complete.png');
  log('今日任务全部完成：庆祝 toast、首页横幅、进度文本均已验证');
  // 等庆祝提示自然消失，避免后续结果页截图被全局 toast 遮挡
  await sleep(6600);

  // 4. 验证错题测试结果页批量移出。
  await ev(`location.hash = '#/session/${createdSessionId}'`);
  await waitFor(`document.querySelector('.result-summary') && document.querySelector('[data-wrong-bulk]')`, '进入错题结果页并显示批量移出区');
  const bulkBefore = await ev(`(() => ({
    box: document.querySelector('[data-wrong-bulk]')?.innerText || '',
    btn: document.querySelector('[data-action="result-wrong-remove-correct"]')?.innerText || '',
    boxes: document.querySelectorAll('.wrong-decision-box').length,
    decisionText: Array.from(document.querySelectorAll('.wrong-decision-box')).map((b) => b.innerText).join('|'),
  }))()`);
  assert(bulkBefore.box.includes('本次有 2 道答对的题仍在错题本中'), '批量区未显示 2 道答对错题：' + bulkBefore.box);
  assert(bulkBefore.btn.includes('把答对的 2 题全部移出'), '批量按钮文案/数量不正确：' + bulkBefore.btn);
  assert(bulkBefore.boxes === 2, '结果页应只对 2 道答对错题显示单题选择框');
  await shot('ui-wrong-bulk-remove.png');

  const beforeBulk = await apiCall('/api/wrong-book?status=pending&limit=500');
  const beforeBulkTotal = Number(beforeBulk.total);
  await ev(`document.querySelector('[data-action="result-wrong-remove-correct"]').click()`);
  await waitFor(`document.querySelector('.confirm-card')`, '批量移出确认弹窗');
  const confirmText = await ev(`document.querySelector('.confirm-card')?.innerText || ''`);
  assert(confirmText.includes('批量移出错题本') && confirmText.includes('2 题') && confirmText.includes('全部移出'), '批量移出确认弹窗文案不正确：' + confirmText);
  // 先取消：错题数保持不变，批量区仍可再次操作
  await ev(`document.querySelector('[data-confirm-cancel]').click()`);
  await waitFor(`!document.querySelector('.confirm-card')`, '取消后确认弹窗关闭');
  const wbAfterCancel = await apiCall('/api/wrong-book?status=pending&limit=500');
  assert(Number(wbAfterCancel.total) === beforeBulkTotal, '取消批量移出后错题总数不应变化');
  const afterCancel = await ev(`(() => ({
    bulk: document.querySelector('[data-wrong-bulk]')?.innerText || '',
    done: Boolean(document.querySelector('.wrong-bulk-box.is-done')),
    boxes: Array.from(document.querySelectorAll('.wrong-decision-box')).filter((b) => (b.innerText || '').includes('是否移出')).length,
  }))()`);
  assert(!afterCancel.done && afterCancel.bulk.includes('把答对的 2 题全部移出') && afterCancel.boxes === 2, '取消后批量区和单题选择不应改变');
  await ev(`document.querySelector('[data-action="result-wrong-remove-correct"]').click()`);
  await waitFor(`document.querySelector('.confirm-card')`, '再次打开批量移出确认弹窗');
  await ev(`document.querySelector('[data-confirm-ok]').click()`);
  await waitFor(`document.querySelector('.wrong-bulk-box.is-done')`, '批量移出完成后显示完成状态');
  await waitFor(`Array.from(document.querySelectorAll('.toast')).some((t) => (t.textContent || '').includes('已把 2 道答对的错题移出错题本'))`, '批量移出成功提示');
  const bulkAfter = await ev(`(() => ({
    box: document.querySelector('[data-wrong-bulk]')?.innerText || '',
    removedBoxes: Array.from(document.querySelectorAll('.wrong-decision-box')).filter((b) => b.innerText.includes('已从错题本移除')).length,
    decisions: Array.from(document.querySelectorAll('.wrong-decision-box')).map((b) => b.innerText),
  }))()`);
  assert(bulkAfter.box.includes('已全部移出错题本') && bulkAfter.box.includes('2 道错题'), '批量完成状态文案不正确：' + bulkAfter.box);
  assert(bulkAfter.removedBoxes === 2, '单题选择框应同步变为“已从错题本移除”');
  await shot('ui-wrong-bulk-done.png');
  const wbAfter = await apiCall('/api/wrong-book?status=pending&limit=500');
  const afterIds = new Set((wbAfter.items || []).map((it) => Number(it.question.id)));
  assert(syntheticWrongIds.every((qid) => !afterIds.has(qid)), '批量移出后合成错题仍留在错题本 API 数据中');
  assert(Number(wbAfter.total) === baselineWrongTotal, `批量移出后错题总数应回到 ${baselineWrongTotal}，实际 ${wbAfter.total}`);
  log('错题测试结果页批量移出：确认弹窗、批量按钮、单题同步、API 数据均验证通过');

  assert(problems.length === 0, '页面出现异常/控制台错误：' + problems.join(' | '));
} catch (err) {
  if (problems.length) console.error('页面问题：' + problems.join(' | '));
  console.error(err.stack || err.message || String(err));
  process.exitCode = 1;
} finally {
  await cleanup();
  await closeBrowser();
  try {
    const dash = await apiCall('/api/dashboard');
    const ids = dash.today_tasks.map((t) => Number(t.id)).sort((a, b) => a - b);
    const wb = await apiCall('/api/wrong-book?status=pending&limit=500');
    const hash1 = JSON.stringify(ids);
    const hash0 = JSON.stringify(baselineTodayIds);
    log(`清理后校验：今日任务 ${ids.length} 项（${ids.join(',')}），错题 ${wb.total}（基线 ${baselineWrongTotal}）`);
    if (hash0 !== '[]' && hash1 !== hash0) { console.error('清理后今日任务与基线不一致：' + hash1 + ' != ' + hash0); process.exitCode = 1; }
    if (baselineWrongTotal && Number(wb.total) !== baselineWrongTotal) { console.error(`清理后错题总数未恢复：${wb.total} != ${baselineWrongTotal}`); process.exitCode = 1; }
    if (problems.length) { console.error('页面问题：' + problems.join(' | ')); process.exitCode = 1; }
  } catch (err) { console.error('清理后校验失败：' + err.message); process.exitCode = 1; }
}

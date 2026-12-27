import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile-plan-progress');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9343;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[PLAN-PROGRESS-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };
const todayISO = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};

let ws;
let edgeProc;
let browserClosed = false;
let planId = null;
let phaseId = null;
let baselineCounts = null;
let baselineSessions = new Set();
let chapter4Backup = false;
const sessionIds = [];
const problems = [];
let failed = null;

async function closeBrowser() {
  if (browserClosed) return;
  browserClosed = true;
  try { if (ws && ws.readyState === 1) ws.close(); } catch {}
  try { edgeProc?.kill(); } catch {}
  await sleep(700);
  try { await fs.rm(PROFILE, { recursive: true, force: true }); } catch {}
}

async function apiCall(pathname, { method = 'GET', body } = {}) {
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const res = await fetch(BASE + pathname, init);
  let data;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) throw new Error(`${method} ${pathname} -> HTTP ${res.status}: ${data?.error || data?.message || 'unknown'}`);
  return data;
}

async function getChapter4() {
  const data = await apiCall('/api/chapters');
  return (data.items || []).find((c) => Number(c.id) === 4);
}

async function waitTask(tid, predicate, label, timeout = 20000) {
  const started = Date.now();
  let last = null;
  while (Date.now() - started < timeout) {
    last = await apiCall(`/api/tasks/${tid}`);
    if (predicate(last)) return last;
    await sleep(250);
  }
  throw new Error(`等待超时（${label}）：${JSON.stringify({ id: last?.id, completed: last?.completed, rule_status: last?.rule_status, progress: last?.progress })}`);
}

try {
  await fs.mkdir(E2E, { recursive: true });
  await fs.mkdir(DOCS, { recursive: true });
  await fs.rm(PROFILE, { recursive: true, force: true });

  const health = await apiCall('/api/health');
  baselineCounts = health.counts;
  const baselineSessionList = await apiCall('/api/sessions?limit=200');
  baselineSessions = new Set((baselineSessionList.items || []).map((s) => Number(s.id)));
  assert(health.ok !== false && baselineCounts.plan_tasks >= 65, '学习服务或数据未就绪');
  log(`基线：计划任务 ${baselineCounts.plan_tasks}，题目 ${baselineCounts.questions}，知识点 ${baselineCounts.knowledge_points}`);

  const ch4 = await getChapter4();
  chapter4Backup = Boolean(ch4.notes_completed);
  if (chapter4Backup) await apiCall('/api/chapters/4/notes', { method: 'PUT', body: { completed: false } });

  const today = todayISO();
  const titles = { notes: '演示-章节笔记与链接', test: '演示-章节测试自动判定', combo: '演示-笔记与测试组合' };
  const plan = await apiCall('/api/plans', {
    method: 'POST',
    body: {
      title: '计划自动判定验收（临时）',
      description: '验证章节笔记、任务测试、任务备注、自动勾选与阶段门禁；测试后自动清理。',
      start_date: today,
      end_date: '2099-12-31',
      phases: [{
        name: '阶段验收',
        start_date: today,
        end_date: '2099-12-31',
        goal: '笔记与测试都达标后自动完成阶段',
        criteria: { min_task_pct: 100, min_avg_score: 60 },
        tasks: [
          {
            title: titles.notes, description: '在“知识点”页勾选第 4 章学习笔记完成即可自动达标',
            task_date: today, due_date: today, task_type: 'study', chapter_id: 4, priority: 'P0', estimated_minutes: 10,
            rule: { kind: 'notes', chapter_ids: [4] },
          },
          {
            title: titles.test, description: '从任务入口完成第 1 章 5 题章节练习并达到 60%',
            task_date: today, due_date: today, task_type: 'practice', chapter_id: 1, priority: 'P0', estimated_minutes: 10,
            rule: { kind: 'test', chapter_ids: [1], min_questions: 5, min_score_pct: 60, session_mode: 'practice' },
          },
          {
            title: titles.combo, description: '第 4 章学习笔记 + 5 题章节测试都达标才自动完成',
            task_date: today, due_date: today, task_type: 'study', chapter_id: 4, priority: 'P0', estimated_minutes: 15,
            rule: { kind: 'combo', chapter_ids: [4], min_questions: 5, min_score_pct: 60, session_mode: 'practice' },
          },
        ],
      }],
    },
  });
  planId = plan.id;
  phaseId = plan.phases?.[0]?.id;
  const byTitle = (title) => plan.phases[0].tasks.find((t) => t.title === title);
  const nt = byTitle(titles.notes), tt = byTitle(titles.test), ct = byTitle(titles.combo);
  assert(planId && phaseId && nt && tt && ct, '创建临时计划失败');
  log(`临时计划 #${planId} / 阶段 #${phaseId} / 任务 #${nt.id}, #${tt.id}, #${ct.id}`);
  for (const t of plan.phases[0].tasks) {
    assert(t.rule_label && Array.isArray(t.requirements) && t.progress && t.links?.length, `任务 #${t.id} 缺少概述/规则/进度/链接`);
  }

  /* 启动 Edge 并连接 CDP */
  edgeProc = spawn(EDGE, [
    '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-extensions', '--disable-sync',
    `--remote-debugging-port=${CDP_PORT}`, `--user-data-dir=${PROFILE}`, '--window-size=1440,1000',
    BASE + '/#/dashboard',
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
  await sleep(500);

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
  async function click(selector) {
    const ok = await ev(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.scrollIntoView({ block: 'center' }); el.click(); return true; })()`);
    assert(ok, '找不到可点击元素：' + selector);
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    await fs.writeFile(path.join(DOCS, name), Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }
  async function gotoHash(hash, readyExpr, label) {
    await ev(`location.hash = ${JSON.stringify(hash)}`);
    await waitFor(readyExpr, label);
    await sleep(250);
  }
  async function answerAndSubmit(sid) {
    const detail = await apiCall(`/api/sessions/${sid}`);
    for (const q of detail.questions) {
      await apiCall(`/api/sessions/${sid}/answer`, { method: 'POST', body: { question_id: q.id, answer: q.answer } });
    }
    const submitted = await apiCall(`/api/sessions/${sid}/submit`, { method: 'POST', body: {} });
    assert(submitted.status === 'completed' && Number(submitted.total_score) > 0 && Number(submitted.earned_score) === Number(submitted.total_score), '测试提交后未满分完成');
    return submitted;
  }

  /* 1. 今日任务卡片：概述、条件、进度、详情入口 */
  await waitFor(`document.body.innerText.includes(${JSON.stringify(titles.notes)})`, '今日任务加载');
  const card = await ev(`(() => { const b = document.querySelector('[data-action="open-task"][data-id="${nt.id}"]'); const c = b?.closest('.task-mini-rich'); const cb = c?.querySelector('.task-check'); return { text: c?.innerText || '', disabled: cb?.disabled }; })()`);
  assert(card.text.includes(titles.notes) && card.text.includes('章节笔记') && card.text.includes('条件') && card.text.includes('%'), '今日任务卡片缺少概述/规则/进度');
  assert(card.disabled === true, '自动任务复选框应禁用');
  log('今日任务概述、条件进度与详情入口通过');

  /* 2. 任务备注可保存，但不影响自动判定 */
  await click(`[data-action="open-task"][data-id="${nt.id}"]`);
  await waitFor(`document.querySelector('.task-detail-title')?.innerText.includes(${JSON.stringify(titles.notes)}) && !!document.querySelector('#task-note-form')`, '任务详情打开');
  const modalText = await ev(`document.querySelector('.modal').innerText`);
  assert(modalText.includes('完成进度') && modalText.includes('无需额外提交交付物'), '任务详情缺少进度或自动判定提示');
  assert(await ev(`!!document.querySelector('.modal a[href*="#/knowledge?"][href*="task="]')`), '笔记任务缺少学习笔记分组链接');
  await ev(`(() => {
    const ta = document.querySelector('#task-note-content');
    ta.value = 'E2E 学习备注：先理解 PV 操作与信号量，再整理错题。';
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    const link = document.querySelector('#task-note-link');
    link.value = 'manual-note://chapter-4';
    link.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#task-note-form button[type="submit"]').click();
    return true;
  })()`);
  const noteTask = await waitTask(nt.id, (t) => t.deliverable?.content?.includes('E2E 学习备注'), '任务备注保存');
  assert(noteTask.completed === false && noteTask.deliverable?.link === 'manual-note://chapter-4', '保存备注不应完成任务，且备注链接应保留');
  await waitFor(`document.querySelector('.modal .task-detail-title')?.innerText.includes(${JSON.stringify(titles.notes)})`, '备注保存后详情刷新');
  log('任务备注保存（不影响自动判定）通过');

  /* 3. 从任务详情链接进入章节笔记并勾选，自动完成笔记任务 */
  await click('.modal a[href*="#/knowledge?"][href*="task="]');
  await waitFor(`location.hash.includes('/knowledge') && !!document.querySelector('.notes-panel .chapter-note-check[data-chapter-id="4"]') && !!document.querySelector('#kpResults .kp-card')`, '知识点页章节笔记面板加载');
  await click('.chapter-note-check[data-chapter-id="4"]');
  let chapterDone = false;
  for (let i = 0; i < 80; i++) {
    if ((await getChapter4()).notes_completed) { chapterDone = true; break; }
    await sleep(200);
  }
  assert(chapterDone, '章节笔记未保存为完成');
  await waitFor(`document.querySelector('.chapter-note-check[data-chapter-id="4"]')?.checked === true`, '章节笔记复选框刷新');
  const nDone = await waitTask(nt.id, (t) => t.completed === true, '笔记任务自动完成');
  assert(nDone.rule_status === 'met' && nDone.completed_at, '笔记任务缺少达标状态或完成时间');
  log('章节笔记勾选后笔记任务自动勾选通过');

  /* 4. 概览卡片自动勾选状态与链接刷新 */
  await gotoHash('#/dashboard', `document.body.innerText.includes(${JSON.stringify(titles.test)})`, '返回概览');
  const nCard = await ev(`(() => { const b = document.querySelector('[data-action="open-task"][data-id="${nt.id}"]'); const c = b?.closest('.task-mini-rich'); const cb = c?.querySelector('.task-check'); return { checked: cb?.checked, disabled: cb?.disabled }; })()`);
  assert(nCard.checked && nCard.disabled, '笔记任务自动勾选后页面未更新');
  log('概览进度随章节笔记自动刷新通过');

  /* 5. 测试任务：从任务卡片开始测试 → 完成提交 → 自动勾选 */
  await click(`[data-action="start-task-test"][data-id="${tt.id}"]`);
  await waitFor(`location.hash.startsWith('#/session/') && Number(location.hash.split('/').pop()) > 0`, '创建任务测试会话');
  const ttSessionId = Number(await ev(`Number(location.hash.split('/').pop())`));
  sessionIds.push(ttSessionId);
  const ttSession = await apiCall(`/api/sessions/${ttSessionId}`);
  assert(Number(ttSession.task_id) === Number(tt.id) && ttSession.questions.length === 5, '测试会话未关联任务或题量不是 5');
  await answerAndSubmit(ttSessionId);
  const ttDone = await waitTask(tt.id, (t) => t.completed === true, '测试任务自动完成');
  assert(Number(ttDone.test_info?.best?.score_pct) === 100, '测试任务最佳成绩未记录 100');
  log(`测试任务自动判定通过（会话 #${ttSessionId}，5 题，100%）`);

  /* 6. 组合任务：笔记已达标，完成测试后自动勾选 */
  await gotoHash('#/dashboard', `document.querySelector('[data-action="start-task-test"][data-id="${ct.id}"]')`, '返回概览等待组合任务');
  await click(`[data-action="start-task-test"][data-id="${ct.id}"]`);
  await waitFor(`location.hash.startsWith('#/session/') && Number(location.hash.split('/').pop()) > 0`, '创建组合任务测试会话');
  const ctSessionId = Number(await ev(`Number(location.hash.split('/').pop())`));
  sessionIds.push(ctSessionId);
  const ctSession = await apiCall(`/api/sessions/${ctSessionId}`);
  assert(Number(ctSession.task_id) === Number(ct.id) && ctSession.questions.length === 5, '组合任务测试会话未关联或题量不是 5');
  assert((await apiCall(`/api/tasks/${ct.id}`)).completed === false, '组合任务测试未完成时不应完成');
  await answerAndSubmit(ctSessionId);
  const ctDone = await waitTask(ct.id, (t) => t.completed === true, '组合任务自动完成');
  assert(ctDone.rule_status === 'met', '组合任务未达标');
  log('组合任务笔记+测试双条件自动判定通过');

  /* 7. 全部任务达标，阶段门禁与计划自动完成 */
  let donePlan = await apiCall(`/api/plans/${planId}`);
  let donePhase = donePlan.phases[0];
  assert(donePhase.status === 'completed' && donePhase.gate_met === true && donePhase.completed_count === 3, '阶段未按门禁自动完成');
  assert(donePlan.status === 'completed', '全部阶段达标后计划未自动完成');
  assert(donePhase.notes_done === donePhase.notes_total && donePhase.notes_total > 0, '阶段笔记进度统计错误');
  log(`阶段门禁与计划自动完成通过（均分 ${donePhase.test_avg}%，笔记 ${donePhase.notes_done}/${donePhase.notes_total} 章）`);

  /* 8. 取消笔记后任务/阶段/计划自动回退，再重新勾选恢复 */
  await gotoHash('#/knowledge?chapter=4', `!!document.querySelector('.chapter-note-check[data-chapter-id="4"]')`, '进入知识点页取消笔记');
  await click('.chapter-note-check[data-chapter-id="4"]');
  let reverted = false;
  for (let i = 0; i < 80; i++) {
    if ((await getChapter4()).notes_completed === false) { reverted = true; break; }
    await sleep(200);
  }
  assert(reverted, '章节笔记未取消完成');
  await waitTask(nt.id, (t) => t.completed === false, '取消笔记后笔记任务回退');
  await waitTask(ct.id, (t) => t.completed === false, '取消笔记后组合任务回退');
  const reopened = await apiCall(`/api/plans/${planId}`);
  assert(reopened.phases[0].status !== 'completed' && reopened.status === 'active', '取消笔记后阶段/计划应回退为进行中');
  await waitFor(`document.querySelector('.chapter-note-check[data-chapter-id="4"]')?.checked === false`, '取消勾选复选框刷新');
  await click('.chapter-note-check[data-chapter-id="4"]');
  let rechecked = false;
  for (let i = 0; i < 80; i++) {
    if ((await getChapter4()).notes_completed) { rechecked = true; break; }
    await sleep(200);
  }
  assert(rechecked, '章节笔记未重新勾选');
  await waitTask(nt.id, (t) => t.completed === true, '重新勾选后笔记任务恢复');
  await waitTask(ct.id, (t) => t.completed === true, '重新勾选后组合任务恢复');
  donePlan = await apiCall(`/api/plans/${planId}`);
  assert(donePlan.phases[0].status === 'completed' && donePlan.status === 'completed', '笔记恢复后阶段/计划未自动恢复完成');
  log('取消/恢复章节笔记后任务与阶段自动联动通过');

  /* 9. 学习计划页展示阶段门禁、自动勾选与备注入口 */
  await gotoHash('#/plans', `document.querySelector('.plan-card[data-plan-id="${planId}"]')`, '学习计划页加载');
  const planView = await ev(`(() => {
    const c = document.querySelector('.plan-card[data-plan-id="${planId}"]');
    const p = c?.querySelector('details.phase[data-phase-id="${phaseId}"]');
    return { card: c?.innerText || '', phaseOpen: p?.open || false, boxes: [...(p?.querySelectorAll('.task-check') || [])].map(x => ({ checked: x.checked, disabled: x.disabled })) };
  })()`);
  assert(planView.card.includes('3/3 个任务') && planView.phaseOpen, '计划卡片未显示阶段完成进度');
  assert(planView.boxes.length === 3 && planView.boxes.every((b) => b.checked && b.disabled), '计划页未显示自动勾选任务');
  await ev(`window.scrollTo(0, 0)`);
  for (let i = 0; i < 45; i++) {
    if (!(await ev(`document.querySelectorAll('.toast').length > 0`))) break;
    await sleep(200);
  }
  await sleep(200);
  await shot('ui-plan-progress.png');
  log('计划页阶段状态、自动勾选与进度展示通过');

  assert(problems.length === 0, '浏览器出现错误：\n' + problems.join('\n'));
  log('浏览器无异常/控制台错误/HTTP 4xx-5xx');
} catch (err) {
  failed = err;
  console.error('[PLAN-PROGRESS-E2E] FAILED:', err.stack || err);
  if (problems.length) console.error('[PLAN-PROGRESS-E2E] 浏览器问题:\n' + problems.join('\n'));
} finally {
  await closeBrowser();
  try {
    const current = await apiCall('/api/sessions?limit=200');
    for (const s of (current.items || [])) {
      if (sessionIds.includes(Number(s.id)) || (!baselineSessions.has(Number(s.id)) && String(s.title || '').includes('任务：'))) {
        try { await apiCall(`/api/sessions/${s.id}`, { method: 'DELETE' }); log(`清理会话 #${s.id}`); }
        catch (e) { log(`清理会话 #${s.id} 跳过：${e.message}`); }
      }
    }
  } catch (e) {
    failed ||= new Error('清理会话失败：' + e.message);
  }
  if (planId) {
    try { await apiCall(`/api/plans/${planId}`, { method: 'DELETE' }); } catch (e) { log(`清理计划 #${planId} 跳过：${e.message}`); }
  }
  try { await apiCall('/api/chapters/4/notes', { method: 'PUT', body: { completed: chapter4Backup } }); }
  catch (e) { failed ||= new Error('恢复第 4 章笔记状态失败：' + e.message); }
  try {
    const after = await apiCall('/api/health');
    if (baselineCounts) {
      const keys = ['questions', 'knowledge_points', 'documents', 'papers', 'study_plans', 'plan_tasks', 'wrong_book', 'attempts'];
      const diff = keys.filter((k) => after.counts?.[k] !== baselineCounts[k]);
      if (diff.length) failed ||= new Error('清理后数据未回到基线：' + diff.map((k) => `${k} ${baselineCounts[k]}→${after.counts?.[k]}`).join('，'));
      else log('清理后数据恢复到基线：' + JSON.stringify(baselineCounts));
    }
    const finalSessions = await apiCall('/api/sessions?limit=200');
    const extras = (finalSessions.items || []).filter((s) => !baselineSessions.has(Number(s.id)));
    if (extras.length) failed ||= new Error('清理后仍有新增会话：' + extras.map((s) => `#${s.id} ${s.title}`).join('、'));
    if (planId) {
      try { await apiCall(`/api/plans/${planId}`); failed ||= new Error('临时计划仍存在'); } catch {}
    }
  } catch (e) {
    failed ||= new Error('清理后健康检查失败：' + e.message);
  }
  if (failed) {
    console.error('[PLAN-PROGRESS-E2E] 清理完成，但测试失败');
    process.exitCode = 1;
  } else {
    log('清理完成');
    log('PLAN_PROGRESS_E2E_RESULT=PASS');
  }
}

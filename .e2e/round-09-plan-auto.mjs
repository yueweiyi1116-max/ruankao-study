import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile-plan');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9341;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[PLAN-AUTO-E2E] ${s}`);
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
let sessionId = null;
let baselineCounts = null;
let baselineSessionIds = new Set();
let failed = null;
const kpBackup = [];
const problems = [];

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
  const baselineSessions = await apiCall('/api/sessions?limit=200');
  baselineSessionIds = new Set((baselineSessions.items || []).map((s) => Number(s.id)));
  assert(health.ok !== false && baselineCounts.plan_tasks >= 65, '学习服务或数据未就绪');
  log(`基线：计划任务 ${baselineCounts.plan_tasks}，题目 ${baselineCounts.questions}，知识点 ${baselineCounts.knowledge_points}`);

  const kpData = await apiCall('/api/knowledge?chapter_id=4&limit=100');
  const kps = (kpData.items || []).slice(0, 2);
  assert(kps.length === 2, '第 4 章知识点不足 2 个');
  for (const kp of kps) kpBackup.push({ id: kp.id, status: kp.mastery_status });

  const today = todayISO();
  const planTitle = '计划自动判定示例（测试数据）';
  const titles = { knowledge: '掌握第 4 章知识点（示例）', test: '第 1 章章节练习（示例）', deliverable: '提交复盘交付物（示例）' };
  const plan = await apiCall('/api/plans', {
    method: 'POST',
    body: {
      title: planTitle,
      description: '验证任务概述、条件进度、知识/测试/交付物链接、自动勾选与阶段门禁；测试后自动清理。',
      start_date: today,
      end_date: '2099-12-31',
      phases: [{
        name: '阶段一：基础强化验证',
        start_date: today,
        end_date: '2099-12-31',
        goal: '知识学习、章节测试与交付物全部达标后，阶段自动完成',
        criteria: { min_task_pct: 100, min_avg_score: 60, require_deliverables: true },
        tasks: [
          {
            title: titles.knowledge, description: '标记 2 个第 4 章知识点为已掌握，掌握率达到 5%',
            task_date: today, due_date: today, task_type: 'study', chapter_id: 4, priority: 'P0', estimated_minutes: 15,
            rule: { kind: 'knowledge', chapter_id: 4, target_mastery_pct: 5 },
          },
          {
            title: titles.test, description: '完成第 1 章 5 题章节练习并达到 60%',
            task_date: today, due_date: today, task_type: 'practice', chapter_id: 1, priority: 'P0', estimated_minutes: 10,
            rule: { kind: 'test', chapter_ids: [1], min_questions: 5, min_score_pct: 60, session_mode: 'practice', deliverable_required: false },
          },
          {
            title: titles.deliverable, description: '提交本次复盘总结，验证交付物自动勾选',
            task_date: today, due_date: today, task_type: 'deliverable', priority: 'P0', estimated_minutes: 5,
            rule: { kind: 'deliverable', deliverable_required: true },
          },
        ],
      }],
    },
  });
  planId = plan.id;
  assert(planId && plan.phases?.length === 1, '创建临时计划失败');
  phaseId = plan.phases[0].id;
  const byTitle = (title) => plan.phases[0].tasks.find((t) => t.title === title);
  const kt = byTitle(titles.knowledge);
  const tt = byTitle(titles.test);
  const dt = byTitle(titles.deliverable);
  assert(kt && tt && dt, '临时任务未正确创建');
  log(`临时计划 #${planId} / 阶段 #${phaseId} / 任务 #${kt.id}, #${tt.id}, #${dt.id}`);

  const seeded = await apiCall(`/api/plans/${planId}`);
  const phase0 = seeded.phases[0];
  assert(phase0.requirement_summary, '阶段缺少完成条件摘要');
  for (const t of phase0.tasks) {
    assert(t.rule_label && Array.isArray(t.requirements) && t.progress && t.links?.length, `任务 #${t.id} 缺少概述/规则/进度/链接`);
  }
  log('计划、阶段与任务规则生成通过');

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

  await waitFor(`document.body.innerText.includes(${JSON.stringify(titles.knowledge)})`, '今日任务加载');

  /* 1. 今日任务的概述、条件、进度与链接 */
  const compactText = await ev(`(() => { const b = document.querySelector('[data-action="open-task"][data-id="${kt.id}"]'); return b ? b.closest('.task-mini-rich')?.innerText || '' : ''; })()`);
  assert(compactText.includes(titles.knowledge) && compactText.includes('标记 2 个第 4 章知识点') && compactText.includes('查看详情 / 交付物'), '概览今日任务缺少概述或详情入口');
  assert(compactText.includes('条件') && compactText.includes('%'), '概览今日任务缺少条件进度');

  await click(`[data-action="open-task"][data-id="${kt.id}"]`);
  await waitFor(`document.querySelector('.modal .task-detail-title')?.innerText.includes(${JSON.stringify(titles.knowledge)})`, '知识任务详情打开');
  const modalText = await ev(`document.querySelector('.modal').innerText`);
  assert(modalText.includes('标记 2 个第 4 章知识点为已掌握') && modalText.includes('完成进度'), '任务详情缺少概述或进度');
  assert(await ev(`!!document.querySelector('.modal .task-req-list .task-req') && !!document.querySelector('.modal .task-progress')`), '任务详情未渲染条件与进度条');
  assert(await ev(`!!document.querySelector('.modal a[href="#/knowledge?chapter=4"]')`), '知识任务缺少知识点章节链接');
  log('今日任务概述、完成条件、进度条与详情入口通过');

  await click('.modal a[href="#/knowledge?chapter=4"]');
  await waitFor(`location.hash.includes('/knowledge') && document.querySelector('#kpChapter')?.value === '4' && document.querySelector('#kpResults .kp-card')`, '知识点链接跳转并筛选第 4 章');
  if (await ev(`!!document.querySelector('.modal')`)) {
    await click('.modal [data-close-modal]');
    await waitFor(`!document.querySelector('.modal')`, '关闭残留详情弹窗');
  }
  log('知识任务链接跳转到第 4 章知识点通过');

  for (const kp of kps) {
    await waitFor(`document.querySelector('.kp-card[data-id="${kp.id}"]')`, '知识点卡片加载');
    await click(`.kp-card[data-id="${kp.id}"]`);
    await waitFor(`document.querySelector('.modal [data-action="set-kp-status"][data-status="mastered"]')`, '知识点掌握按钮加载');
    await click('.modal [data-action="set-kp-status"][data-status="mastered"]');
    const started = Date.now();
    while (Date.now() - started < 15000) {
      const cur = await apiCall(`/api/knowledge/${kp.id}`);
      if (cur.mastery_status === 'mastered') break;
      await sleep(200);
    }
    await waitFor(`document.querySelector('.modal [data-action="set-kp-status"][data-status="mastered"]')?.classList.contains('primary')`, '知识点状态刷新');
    await click('.modal [data-close-modal]');
    await waitFor(`!document.querySelector('.modal')`, '关闭知识点弹窗');
  }
  assert((await apiCall(`/api/knowledge/${kpBackup[0].id}`)).mastery_status === 'mastered' && (await apiCall(`/api/knowledge/${kpBackup[1].id}`)).mastery_status === 'mastered', '知识点未标记为已掌握');
  const ktDone = await waitTask(kt.id, (t) => t.completed === true, '知识任务自动勾选');
  assert(ktDone.completed_at && ktDone.rule_status === 'met', '知识任务缺少完成时间或达标状态');
  log('标记知识点后任务自动勾选通过');

  await gotoHash('#/dashboard', `document.body.innerText.includes(${JSON.stringify(titles.test)})`, '返回概览');
  const kCard = await ev(`(() => { const b = document.querySelector('[data-action="open-task"][data-id="${kt.id}"]'); const c = b?.closest('.task-mini-rich'); if (!c) return null; const cb = c.querySelector('.task-check'); return { checked: cb.checked, disabled: cb.disabled, text: c.innerText }; })()`);
  assert(kCard?.checked && kCard.disabled && kCard.text.includes('已达标'), '知识任务自动勾选后页面未更新');
  log('知识任务自动勾选后概览进度刷新通过');

  /* 2. 测试任务：链接创建测试 → 完成并交卷 → 自动勾选 */
  await click(`[data-action="start-task-test"][data-id="${tt.id}"]`);
  await waitFor(`location.hash.startsWith('#/session/') && Number(location.hash.split('/').pop()) > 0`, '创建任务测试会话');
  sessionId = Number(await ev(`Number(location.hash.split('/').pop())`));
  assert(Number.isFinite(sessionId) && sessionId > 0, '未获得测试会话 id');
  const detail = await apiCall(`/api/sessions/${sessionId}`);
  assert(Number(detail.task_id) === Number(tt.id), '测试会话未关联任务');
  assert(detail.questions.length === 5, '测试会话题数不是 5');
  log(`测试任务创建会话 #${sessionId}（${detail.questions.length} 题，task_id=${detail.task_id}）`);

  for (const q of detail.questions) {
    await apiCall(`/api/sessions/${sessionId}/answer`, { method: 'POST', body: { question_id: q.id, answer: q.answer } });
  }
  const submitted = await apiCall(`/api/sessions/${sessionId}/submit`, { method: 'POST', body: {} });
  assert(submitted.status === 'completed' && Number(submitted.total_score) > 0 && Number(submitted.earned_score) === Number(submitted.total_score), '测试提交后未满分完成');
  assert(Number(submitted.task_id) === Number(tt.id), '测试提交结果未保留任务关联');
  const ttDone = await waitTask(tt.id, (t) => t.completed === true, '测试任务自动勾选');
  assert(Number(ttDone.test_info?.best?.score_pct) === 100, '测试任务最佳分未记录 100');
  log('章节测试达标后任务自动勾选通过');

  await gotoHash('#/dashboard', `document.body.innerText.includes(${JSON.stringify(titles.deliverable)})`, '返回概览等待交付物');
  const tCard = await ev(`(() => { const b = document.querySelector('[data-action="open-task"][data-id="${tt.id}"]'); const c = b?.closest('.task-mini-rich'); if (!c) return null; const cb = c.querySelector('.task-check'); return { checked: cb.checked, disabled: cb.disabled }; })()`);
  assert(tCard?.checked && tCard.disabled, '测试任务自动勾选后页面未更新');
  const midPlan = await apiCall(`/api/plans/${planId}`);
  assert(midPlan.phases[0].status !== 'completed', '交付物未完成前阶段不应完成');

  /* 3. 交付物任务：保存交付物 → 自动勾选 → 阶段门禁完成 */
  await click(`[data-action="open-task"][data-id="${dt.id}"]`);
  await waitFor(`document.querySelector('.task-detail-title')?.innerText.includes(${JSON.stringify(titles.deliverable)}) && !!document.querySelector('#task-deliverable-form')`, '交付物任务详情打开');
  await ev(`(() => {
    const content = document.querySelector('#deliverable-content');
    content.value = '复盘总结：完成知识点标记、5 题章节练习并达到 60%，总结薄弱点与下一步复习安排。';
    content.dispatchEvent(new Event('input', { bubbles: true }));
    const link = document.querySelector('#deliverable-link');
    link.value = '复盘记录：本地交付物示例';
    link.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('#task-deliverable-form button[type="submit"]').click();
    return true;
  })()`);
  const dtDone = await waitTask(dt.id, (t) => t.completed === true, '交付物任务自动勾选');
  assert(dtDone.deliverable?.content?.includes('复盘总结'), '交付物内容未保存');
  await waitFor(`document.querySelector('.modal .task-detail-title')?.innerText.includes(${JSON.stringify(titles.deliverable)}) && !!document.querySelector('.modal .task-req.met')`, '交付物保存后详情刷新');
  log('交付物保存后任务自动勾选通过');
  await click('.modal [data-close-modal]');
  await waitFor(`!document.querySelector('.modal')`, '关闭交付物详情');

  const donePhase = (await apiCall(`/api/plans/${planId}`)).phases[0];
  assert(donePhase.status === 'completed' && donePhase.completed_count === 3 && donePhase.gate_met === true, '阶段未按门禁自动完成：' + JSON.stringify({ status: donePhase.status, completed: donePhase.completed_count, gate_met: donePhase.gate_met }));
  assert(donePhase.completed_at, '阶段缺少完成时间');
  log(`阶段门禁自动完成通过（均分 ${donePhase.test_avg}%，交付物 ${donePhase.deliverable_done}/${donePhase.deliverable_total}）`);

  /* 4. 计划页展示阶段完成与自动勾选 */
  await gotoHash('#/plans', `document.querySelector('.plan-card[data-plan-id="${planId}"]')`, '学习计划页加载');
  const planText = await ev(`(() => { const c = document.querySelector('.plan-card[data-plan-id="${planId}"]'); const p = c?.querySelector('.phase[data-phase-id="${phaseId}"]'); return { card: c?.innerText || '', phaseOpen: p?.open || false, boxes: [...(p?.querySelectorAll('.task-check') || [])].map(x => ({ checked: x.checked, disabled: x.disabled })) }; })()`);
  assert(planText.card.includes(planTitle) && planText.phaseOpen, '计划卡片或阶段未展开');
  assert(planText.card.includes('3/3 任务') && planText.card.includes('阶段一：基础强化验证'), '计划页未显示阶段完成进度');
  assert(planText.card.includes('阶段已完成') || planText.card.includes('已完成'), '计划页未显示阶段完成状态');
  assert(planText.boxes.length === 3 && planText.boxes.every((b) => b.checked && b.disabled), '计划页未显示三个自动勾选任务');
  await ev(`window.scrollTo(0, 0)`);
  for (let i = 0; i < 45; i++) {
    if (!(await ev(`document.querySelectorAll('.toast').length > 0`))) break;
    await sleep(200);
  }
  await sleep(200);
  await shot('ui-plan-auto.png');
  log('计划页阶段状态、任务进度与自动勾选展示通过');

  assert(problems.length === 0, '浏览器出现错误：\n' + problems.join('\n'));
  log('浏览器无异常/控制台错误/HTTP 4xx-5xx');
} catch (err) {
  failed = err;
  console.error('[PLAN-AUTO-E2E] FAILED:', err.stack || err);
  if (problems.length) console.error('[PLAN-AUTO-E2E] 浏览器问题:\n' + problems.join('\n'));
} finally {
  await closeBrowser();
  try {
    const current = await apiCall('/api/sessions?limit=200');
    for (const s of (current.items || [])) {
      const isOurs = Number(s.id) === Number(sessionId)
        || (String(s.title || '').includes('任务：第 1 章章节练习（示例）') && !baselineSessionIds.has(Number(s.id)));
      if (isOurs) {
        try { await apiCall(`/api/sessions/${s.id}`, { method: 'DELETE' }); log(`清理会话 #${s.id}`); }
        catch (e) { log(`清理会话 #${s.id} 跳过：${e.message}`); }
      }
    }
  } catch (e) {
    failed ||= new Error('清理会话查询失败：' + e.message);
  }
  if (planId) {
    try { await apiCall(`/api/plans/${planId}`, { method: 'DELETE' }); } catch (e) { log(`清理计划 #${planId} 跳过：${e.message}`); }
  }
  for (const kp of kpBackup) {
    try { await apiCall(`/api/knowledge/${kp.id}`, { method: 'PUT', body: { mastery_status: kp.status } }); }
    catch (e) { failed ||= new Error(`恢复知识点 #${kp.id} 失败：${e.message}`); }
  }
  try {
    const after = await apiCall('/api/health');
    if (baselineCounts) {
      const keys = ['questions', 'knowledge_points', 'documents', 'papers', 'study_plans', 'plan_tasks', 'wrong_book', 'attempts'];
      const diff = keys.filter((k) => after.counts?.[k] !== baselineCounts[k]);
      if (diff.length) {
        failed ||= new Error('清理后数据结构未回到基线：' + diff.map((k) => `${k} ${baselineCounts[k]}→${after.counts?.[k]}`).join('，'));
      } else {
        log('清理后数据恢复到基线：' + JSON.stringify(baselineCounts));
      }
    }
    if (planId) {
      try { await apiCall(`/api/plans/${planId}`); failed ||= new Error('临时计划仍存在'); } catch {}
    }
    const finalSessions = await apiCall('/api/sessions?limit=200');
    const extras = (finalSessions.items || []).filter((s) => !baselineSessionIds.has(Number(s.id)));
    if (extras.length) failed ||= new Error('清理后仍有新增会话：' + extras.map((s) => `#${s.id} ${s.title}`).join('、'));
  } catch (e) {
    failed ||= new Error('清理后健康检查失败：' + e.message);
  }
  if (failed) {
    console.error('[PLAN-AUTO-E2E] 清理完成，但测试失败');
    process.exitCode = 1;
  } else {
    log('清理完成');
    log('PLAN_AUTOMATION_E2E_RESULT=PASS');
  }
}

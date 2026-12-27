import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

const BASE = 'http://127.0.0.1:8765';
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const ROOT = path.resolve('E:\\deepseek-workspace\\searcher\\软考学习系统');
const E2E = path.join(ROOT, '.e2e');
const PROFILE = path.join(E2E, 'edge-profile-notes-group');
const DOCS = path.join(ROOT, 'docs');
const CDP_PORT = 9353;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[NOTES-GROUP-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };
const TODAY_CARD = `Array.from(document.querySelectorAll('.card.card-pad')).find(c => c.querySelector('h2')?.innerText.trim() === '今日任务')`;

let ws;
let edgeProc;
let browserClosed = false;
let baselineCounts = null;
let tempPlanId = null;
let tempTaskId = null;
const problems = [];
let failed = null;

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
  log('基线计数：' + JSON.stringify(baselineCounts));

  const chapters = await apiCall('/api/chapters');
  const ch1 = chapters.items.find((c) => Number(c.id) === 1);
  const ch4 = chapters.items.find((c) => Number(c.id) === 4);
  assert(ch1 && ch4, '基线缺少第 1 或第 4 章');
  const k1 = (await apiCall('/api/knowledge?chapter_id=1&page_size=200')).items || [];
  const k4 = (await apiCall('/api/knowledge?chapter_id=4&page_size=200')).items || [];
  assert(k1.length > 1 && k4.length > 1, '基线章节知识点不足');
  const expected = [...k1, ...k4];
  const total = expected.length;
  const first = expected[0];
  const second = expected[1];

  // 1. 基线计划任务 104：笔记链接应是一个任务分组链接
  const task104 = await apiCall('/api/tasks/104');
  const req104 = task104.requirements.find((r) => r.code === 'notes');
  const expected104 = '#/knowledge?chapter=1&task=104&open=first';
  assert(req104 && req104.group_href === expected104, '任务 104 缺少学习笔记分组链接');
  assert(req104.items.length === 1 && req104.items[0].href === expected104, '任务 104 笔记条目未合并到分组');
  const notesLinks104 = task104.links.filter((l) => l.kind === 'notes');
  assert(notesLinks104.length === 1 && notesLinks104[0].href === expected104, '任务 104 的 notes 链接不唯一或不是分组链接');
  assert(task104.link_label === undefined || notesLinks104[0].label.includes('计算机系统'), '任务 104 分组链接标题异常');
  log(`任务 104 链接通过：${notesLinks104[0].label}`);

  // 2. 创建临时多章节任务，验证今天任务 → 多章合并分组
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
  const tempPlan = await apiCall('/api/plans', {
    method: 'POST',
    body: {
      title: 'E2E 学习笔记分组临时计划',
      description: '验证今日任务的分组笔记链接，测试后自动清理',
      start_date: today,
      end_date: '2099-12-31',
      phases: [{ name: '分组测试阶段', start_date: today, end_date: '2099-12-31', goal: '验证分组链接', criteria: {} }],
    },
  });
  tempPlanId = Number(tempPlan.id);
  const phaseId = Number(tempPlan.phases[0].id);
  assert(tempPlanId && phaseId, '临时计划创建失败');
  const planWithTask = await apiCall(`/api/plans/${tempPlanId}/tasks`, {
    method: 'POST',
    body: {
      phase_id: phaseId,
      title: 'E2E 多章笔记分组',
      task_type: 'study',
      description: '按计划顺序查看第 1、4 章学习笔记',
      task_date: today,
      due_date: today,
      rule: { kind: 'notes', chapter_ids: [1, 4] },
    },
  });
  const tempTask = planWithTask.tasks.find((t) => t.title === 'E2E 多章笔记分组');
  assert(tempTask, '临时任务创建失败');
  tempTaskId = Number(tempTask.id);
  const notesReq = tempTask.requirements.find((r) => r.code === 'notes');
  const href = notesReq?.group_href || '';
  assert(notesReq && notesReq.items.length === 2, '临时任务未合并 2 章笔记条目');
  assert(href.startsWith('#/knowledge?chapter=1&task=' + tempTaskId) && href.endsWith('&open=first'), '临时任务分组链接格式不正确：' + href);
  assert(notesReq.items.every((it) => it.href === href), '临时任务两章未指向同一分组链接');
  const tempNotesLinks = tempTask.links.filter((l) => l.kind === 'notes');
  assert(tempNotesLinks.length === 1 && tempNotesLinks[0].label.includes('2 章分组'), '临时任务 notes 链接未合并为两章分组');
  log(`临时任务 #${tempTaskId} 分组链接：${href}`);

  // 3. 启动浏览器，从今日任务点击分组链接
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
    assert(ok, '找不到按钮 ' + selector);
  }
  async function go(hash, readyExpr, label) {
    await ev(`location.hash = ${JSON.stringify(hash)}`);
    await waitFor(readyExpr, label || hash);
    await sleep(250);
  }
  async function shot(name) {
    const r = await send('Page.captureScreenshot', { format: 'png', fromSurface: true });
    await fs.writeFile(path.join(DOCS, name), Buffer.from(r.data, 'base64'));
    log('截图已保存 docs/' + name);
  }

  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('备考概览')`, '进入概览');
  await waitFor(`${TODAY_CARD} && (${TODAY_CARD}).querySelectorAll('.task-mini-rich').length >= 3`, '今日任务加载');
  const linkInfo = await ev(`(() => {
    const card = Array.from(document.querySelectorAll('.task-mini-rich')).find((c) => c.innerText.includes('E2E 多章笔记分组'));
    const a = card ? Array.from(card.querySelectorAll('a')).find((x) => x.getAttribute('href') === ${JSON.stringify(href)}) : null;
    return a ? { text: a.innerText.trim(), href: a.getAttribute('href') } : null;
  })()`);
  assert(linkInfo && linkInfo.text === '学习笔记 · 2 章分组', '今日任务卡片没有合并后的学习笔记链接：' + JSON.stringify(linkInfo));
  log('今日任务分组链接通过：' + linkInfo.text);

  await ev(`(() => { const a = document.querySelector('a[href=${JSON.stringify(href)}]'); a.scrollIntoView({ block: 'center' }); a.click(); return true; })()`);
  await waitFor(`location.hash.includes('/knowledge') && !!document.querySelector('#modalRoot .modal .kp-nav') && !!document.querySelector('.kp-group-context')`, '分组知识点详情自动打开');

  const hash = await ev('location.hash');
  assert(hash.includes('task=' + tempTaskId) && hash.includes('chapter=1') && !hash.includes('open=first'), '进入分组后 hash 未清理 open=first：' + hash);
  const state0 = await ev(`({
    title: document.querySelector('#modalRoot .modal-head h3')?.innerText || '',
    pos: document.querySelector('#modalRoot .kp-nav-pos')?.innerText || '',
    ctx: document.querySelector('#modalRoot .kp-group-context')?.innerText || '',
    groupTotal: state.kpGroup?.total || 0,
    groupTitle: state.kpGroup?.task_title || '',
    itemCount: state.kpItems?.length || 0,
    chapterOrder: (state.kpItems || []).map((x) => Number(x.chapter_id)),
  })`);
  assert(state0.title === first.title, `首条知识点不是分组第一项：${state0.title} != ${first.title}`);
  assert(state0.pos.includes(`第 1 / ${total} 条`) && state0.pos.includes('本任务分组'), '分组导航位置文案不正确：' + state0.pos);
  assert(state0.ctx.includes('学习笔记分组') && state0.ctx.includes('E2E 多章笔记分组'), '分组上下文缺少任务标题');
  assert(state0.groupTotal === total && state0.itemCount === total, '分组条目数与两章总数不一致');
  assert(state0.chapterOrder[0] === 1 && state0.chapterOrder[k1.length] === 4, '分组章节顺序不是按计划章节 1→4 排列');
  assert(await ev(`!!document.querySelector('#modalRoot .modal .md')`), '首条知识点正文未渲染');
  log(`分组首条：${state0.title}（${state0.pos}）`);

  await click('#modalRoot .kp-nav button:last-child');
  await waitFor(`document.querySelector('#modalRoot .kp-nav-pos')?.innerText !== ${JSON.stringify(state0.pos)}`, '切换下一条知识点');
  const state1 = await ev(`({
    title: document.querySelector('#modalRoot .modal-head h3')?.innerText || '',
    pos: document.querySelector('#modalRoot .kp-nav-pos')?.innerText || '',
    itemCount: state.kpItems?.length || 0,
  })`);
  assert(state1.title === second.title, `下一条不是分组第 2 项：${state1.title} != ${second.title}`);
  assert(state1.pos.includes(`第 2 / ${total} 条`) && state1.itemCount === total, '分组下一条位置或范围错误：' + state1.pos);
  assert(await ev(`!!document.querySelector('#modalRoot .modal .md')`), '下一条知识点正文未渲染');

  await click('#modalRoot .kp-nav button:first-child');
  await waitFor(`document.querySelector('#modalRoot .kp-nav-pos')?.innerText === ${JSON.stringify(state0.pos)}`, '切换上一条知识点');
  assert(await ev(`document.querySelector('#modalRoot .modal-head h3')?.innerText === ${JSON.stringify(first.title)}`), '上一条未回到分组首项');
  await shot('ui-notes-group.png');
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭知识点弹窗');
  log('分组内上一条/下一条切换通过');

  await waitFor(`document.querySelector('.kp-group-head') && document.querySelectorAll('#kpResults .kp-card').length === ${total}`, '分组目录页');
  const pageInfo = await ev(`({
    head: document.querySelector('.kp-group-head')?.innerText || '',
    cards: document.querySelectorAll('#kpResults .kp-card').length,
    checkboxes: Array.from(document.querySelectorAll('.notes-panel .chapter-note-check')).map((x) => Number(x.dataset.chapterId)),
  })`);
  assert(pageInfo.head.includes('学习笔记分组') && pageInfo.head.includes('E2E 多章笔记分组'), '分组页标题不完整');
  assert(pageInfo.cards === total, '分组目录卡片数与组内知识点数不一致');
  assert(JSON.stringify(pageInfo.checkboxes) === JSON.stringify([1, 4]), '分组页章节笔记复选框不是 [1,4]：' + JSON.stringify(pageInfo.checkboxes));
  log('分组目录与章节勾选面板通过');

  await go('#/knowledge', `!document.querySelector('.kp-group-head') && document.querySelectorAll('#kpResults .kp-card').length > 1`, '全部知识点页');
  assert(await ev(`!state.kpGroup`), '切换到全部知识点后仍保留分组状态');
  log('返回全部知识点后分组状态已清理');

  await go('#/dashboard', `${TODAY_CARD} && (${TODAY_CARD}).querySelectorAll('.task-mini-rich').length >= 3`, '返回概览');
  const link104 = await ev(`(() => { const c = Array.from(document.querySelectorAll('.task-mini-rich')).find((x) => x.innerText.includes('计算机系统（上）')); const a = c ? Array.from(c.querySelectorAll('a')).find((x) => x.getAttribute('href') === ${JSON.stringify(expected104)}) : null; return a ? a.getAttribute('href') : ''; })()`);
  assert(link104 === expected104, '原计划今日任务 104 未显示分组链接');
  log('原计划今日任务 104 分组链接通过');

  // 清理临时计划并确认计数回到基线
  await apiCall(`/api/plans/${tempPlanId}`, { method: 'DELETE' });
  log('已清理临时计划 #' + tempPlanId);
  tempPlanId = null;
  const afterCounts = (await apiCall('/api/health')).counts;
  assert(JSON.stringify(afterCounts) === JSON.stringify(baselineCounts), '清理后计数未回到基线：' + JSON.stringify(afterCounts));

  assert(problems.length === 0, '页面出现错误：' + problems.join(' | '));
  log('NOTES_GROUP_E2E_RESULT=PASS');
} catch (err) {
  failed = err;
  console.error(err.stack || err);
} finally {
  if (tempPlanId) {
    try { await apiCall(`/api/plans/${tempPlanId}`, { method: 'DELETE' }); log('已清理临时计划 #' + tempPlanId); } catch (e) { log('清理临时计划失败：' + e.message); }
  }
  try {
    if (baselineCounts) log('清理后计数：' + JSON.stringify((await apiCall('/api/health')).counts));
  } catch {}
  await closeBrowser();
  if (failed) process.exitCode = 1;
}

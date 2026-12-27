import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-16-wrong-due');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9356);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[WRONG-DUE-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };

let ws;
let edgeProc;
let browserClosed = false;
let createdSessionId = null;
let seededWrongQid = null;
let createdTaskId = null;
const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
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

  let dash = await apiCall('/api/dashboard');
  let reviewTask = (dash.today_tasks || []).find((t) => (t.links || []).some((l) => l.kind === 'wrong_due'));
  // fixture 新库可能既没有到期错题，也没有今日错题回炉任务；用 API 自建并在结束时清理。
  if (!(Number(dash.due_wrong_count) > 0)) {
    const qlist = await apiCall('/api/questions?page_size=100&question_type=single');
    const candidate = (qlist.items || []).find((q) => q.in_wrong_book === false && q.active !== false && Array.isArray(q.answer) && q.answer.length === 1);
    assert(candidate, 'fixture 库缺少可用于到期回炉的单选题');
    seededWrongQid = Number(candidate.id);
    await apiCall('/api/wrong-book', { method: 'POST', body: { question_id: seededWrongQid, reason: 'E2E 临时到期错题' } });
    // 新加入错题的首次复习默认排在明天；重置为待到期待办，使其计入“今日到期”。
    await apiCall(`/api/wrong-book/${seededWrongQid}`, { method: 'PUT', body: { reset: true } });
    dash = await apiCall('/api/dashboard');
    reviewTask = (dash.today_tasks || []).find((t) => (t.links || []).some((l) => l.kind === 'wrong_due'));
  }
  if (!reviewTask) {
    const plans = await apiCall('/api/plans');
    assert(plans.items?.length, '缺少学习计划，无法自建今日错题回炉任务');
    const planId = plans.items[0].id;
    const title = '错题回炉（E2E 自建）';
    const plan = await apiCall(`/api/plans/${planId}/tasks`, {
      method: 'POST',
      body: {
        title,
        description: '用于验证今日到期错题回炉入口，测试后自动删除。',
        task_date: today,
        due_date: today,
        task_type: 'review',
        priority: 'P2',
        estimated_minutes: 5,
        rule: { kind: 'wrong' },
      },
    });
    const tempTask = (plan.tasks || []).filter((t) => t.title === title).at(-1);
    assert(tempTask, '自建今日错题回炉任务失败');
    createdTaskId = Number(tempTask.id);
    log('已自建今日错题回炉任务 #' + createdTaskId + '，临时到期错题 #' + seededWrongQid);
    dash = await apiCall('/api/dashboard');
    reviewTask = (dash.today_tasks || []).find((t) => Number(t.id) === createdTaskId);
  }
  assert(reviewTask, '今日首页缺少错题回炉任务');
  const dueLink = reviewTask.links.find((l) => l.kind === 'wrong_due');
  const dueCount = Number(dash.due_wrong_count);
  assert(dueCount > 0, '今日到期错题数为 0，无法测试回炉入口');
  assert(dueLink.href === '#/wrong?tab=due', '回炉任务快速链接地址不正确');
  assert(dueLink.label.includes(`${dueCount} 题`), '回炉任务链接题量未使用今日到期数');
  log(`基线：到期 ${dueCount} 题，任务 ${reviewTask.id}，链接 ${dueLink.label}`);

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
  await sleep(1000);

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

  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('备考概览')`, '进入备考概览');
  await waitFor(`document.querySelector('.task-mini-rich a[href="#/wrong?tab=due"]')`, '首页显示错题回炉快速链接');
  const homeLink = await ev(`(() => {
    const a = document.querySelector('.task-mini-rich a[href="#/wrong?tab=due"]');
    const card = a?.closest('.task-mini-rich');
    return { label: a?.innerText.trim() || '', cardText: card?.innerText || '', cls: a?.className || '' };
  })()`);
  assert(homeLink.label.includes(`${dueCount} 题`), '首页错题回炉链接未显示到期题量');
  assert(homeLink.cardText.includes('错题回炉'), '首页链接所在卡片不是错题回炉任务');
  assert(homeLink.cls.includes('primary'), '首页错题回炉快速链接未使用主按钮样式');
  await shot('ui-wrong-due-task.png');

  const clicked = await ev(`(() => { const a = document.querySelector('.task-mini-rich a[href="#/wrong?tab=due"]'); if (!a) return false; a.click(); return true; })()`);
  assert(clicked, '点击首页错题回炉快速链接失败');
  await waitFor(`location.hash === '#/wrong?tab=due'`, '跳转到今日到期错题');
  await waitFor(`document.querySelectorAll('.wrong-card').length === ${dueCount}`, '今日到期错题列表数量');
  await sleep(300);
  const duePage = await ev(`(() => {
    const cards = Array.from(document.querySelectorAll('.wrong-card'));
    const activeTab = document.querySelector('.tab.active')?.innerText.trim() || '';
    const btn = document.querySelector('[data-action="start-review"][data-mode="review"]');
    return {
      cards: cards.length,
      dueBadges: cards.filter((c) => c.innerText.includes('今日到期')).length,
      activeTab,
      button: btn?.innerText.trim() || '',
      buttonDisabled: btn?.disabled,
      eyebrow: document.querySelector('#pageEyebrow')?.innerText.trim() || '',
    };
  })()`);
  assert(duePage.eyebrow.includes('错题'), '未进入错题本页面');
  assert(duePage.activeTab === `今日到期 ${dueCount}`, '错题本未停留在今日到期页签');
  assert(duePage.dueBadges === dueCount, '今日到期列表中存在非到期题目');
  assert(duePage.button === `开始今日到期复习（${dueCount}）` && !duePage.buttonDisabled, '错题本头部开始到期复习按钮状态不正确');
  await shot('ui-wrong-due.png');

  const startClicked = await ev(`(() => { const b = document.querySelector('[data-action="start-review"][data-mode="review"]'); if (!b) return false; b.click(); return true; })()`);
  assert(startClicked, '点击开始今日到期复习失败');
  await waitFor(`location.hash.startsWith('#/session/') && document.querySelector('.quiz-layout')`, '进入到期错题练习');
  await sleep(400);
  createdSessionId = Number((await ev(`location.hash`)).split('/').pop());
  assert(Number.isFinite(createdSessionId) && createdSessionId > 0, '未获取到新复习会话 ID');
  const sessionState = await ev(`(() => ({
    hash: location.hash,
    title: document.querySelector('#pageTitle')?.innerText.trim() || '',
    info: document.querySelector('#quizInfo')?.innerText.trim() || '',
    palette: document.querySelector('#quizPaletteCount')?.innerText.trim() || '',
    total: document.querySelectorAll('.pal-btn').length,
  }))()`);
  assert(sessionState.title.includes('今日到期错题复习'), '开始复习创建的会话标题不正确');
  assert(sessionState.info.includes(`1 / ${dueCount}`), '到期复习会话起始题号或题量不正确');
  assert(sessionState.palette === `0/${dueCount}` && sessionState.total === dueCount, '到期复习会话题量不等于到期集合数量');
  log(`点击开始复习成功：会话 ${createdSessionId}，题目 ${sessionState.palette}`);

  assert(problems.length === 0, '页面出现运行时错误：' + problems.join(' | '));
  console.log('WRONG_DUE_UI_E2E=PASS');
} catch (err) {
  console.error('WRONG_DUE_UI_E2E=FAIL', err.message);
  process.exitCode = 1;
} finally {
  if (createdSessionId) {
    try { await apiCall(`/api/sessions/${createdSessionId}`, { method: 'DELETE' }); log(`已清理测试会话 ${createdSessionId}`); } catch (e) { console.error('清理会话失败：' + e.message); }
  }
  if (seededWrongQid) {
    try { await apiCall(`/api/wrong-book/${seededWrongQid}`, { method: 'DELETE' }); log(`已清理临时错题 ${seededWrongQid}`); } catch (e) { console.error('清理临时错题失败：' + e.message); }
  }
  if (createdTaskId) {
    try { await apiCall(`/api/tasks/${createdTaskId}`, { method: 'DELETE' }); log(`已清理自建任务 ${createdTaskId}`); } catch (e) { console.error('清理自建任务失败：' + e.message); }
  }
  await closeBrowser();
}

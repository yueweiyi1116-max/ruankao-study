import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, E2E_DIR, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const PROFILE = profileDir('round-19-rule-adapt');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9360);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[ROUND19-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };
const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const TITLE = 'E2E 题量严格与适配测试（自动清理）';

let ws;
let edgeProc;
const problems = [];
let createdTaskId = null;

async function apiCall(pathname, { method = 'GET', body, ok404 = false } = {}) {
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const res = await fetch(BASE + pathname, init);
  const data = await res.json().catch(() => ({}));
  if (ok404 && res.status === 404) return data;
  if (!res.ok) throw new Error(`${method} ${pathname} -> HTTP ${res.status}: ${data?.error || 'unknown'}`);
  return data;
}

async function closeBrowser() {
  try { if (ws && ws.readyState === 1) ws.close(); } catch {}
  try { edgeProc?.kill(); } catch {}
  await sleep(600);
  try { await fs.rm(PROFILE, { recursive: true, force: true }); } catch {}
}

try {
  await fs.mkdir(DOCS, { recursive: true });
  await fs.rm(PROFILE, { recursive: true, force: true });

  const plans = await apiCall('/api/plans');
  assert(plans.items?.length, '缺少学习计划');
  const planId = plans.items[0].id;
  let plan = await apiCall(`/api/plans/${planId}`);
  const bank = await apiCall('/api/questions?chapter_id=1&limit=1');
  const available = Number(bank.total || 0);
  assert(available >= 1, '第 1 章缺少可用题目，无法验证题库不足');
  const required = available + 5;
  plan = await apiCall(`/api/plans/${planId}/tasks`, {
    method: 'POST',
    body: {
      title: TITLE,
      description: '验证题库不足时严格阻塞、允许自动适配后按可用题量调整，测试后自动清理。',
      task_date: today,
      due_date: today,
      task_type: 'practice',
      priority: 'P2',
      estimated_minutes: 5,
      rule: {
        kind: 'test', paper_id: null, require_paper: false, chapter_ids: [1],
        min_questions: required, min_score_pct: 60, session_mode: 'practice', allow_auto_adapt: false,
      },
    },
  });
  const task = (plan.tasks || []).find((t) => t.title === TITLE && t.rule?.kind === 'test');
  assert(task, '创建严格题量测试任务失败');
  createdTaskId = Number(task.id);
  assert(task.rule.allow_auto_adapt === false, '新任务应默认/显式严格模式');
  assert(task.rule_status === 'blocked', '题库不足时严格任务应为 blocked');
  assert(task.blocked_label === `题库不足，待导入 ${available}/${required}`, '严格任务应给出 题库不足 N/M 标签');
  assert(task.blocked_reason.includes(`当前 ${available} 题 / 需要 ${required} 题`), '严格任务应给出可读阻塞原因');
  assert(task.test_info && task.test_info.adjusted_questions === false, '严格模式不应自动降题量');
  log(`已创建严格任务 #${createdTaskId}：${task.blocked_label}`);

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

  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('备考概览')`, '进入备考概览');
  await ev(`location.hash = '#/plans'`);
  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('学习计划')`, '进入学习计划');
  await waitFor(`document.querySelector('[data-action="open-task"][data-id="${createdTaskId}"]')`, '计划页出现临时测试任务');
  const strictRow = await ev(`(() => {
    const btn = document.querySelector('[data-action="open-task"][data-id="${createdTaskId}"]');
    const row = btn?.closest('.task-row');
    return {
      text: row?.innerText || '',
      titleLine: row?.querySelector('.task-title-line')?.innerText || '',
      disabled: row?.querySelector('.task-check')?.disabled === true,
      checked: row?.querySelector('.task-check')?.checked === true,
      hasStart: Boolean(row?.querySelector('[data-action="start-task-test"]')),
    };
  })()`);
  assert(strictRow.titleLine.includes(`题库不足，待导入 ${available}/${required}`), '任务卡应显示“题库不足，待导入 N/M”徽标');
  assert(strictRow.text.includes(`当前 ${available} 题 / 需要 ${required} 题`), '任务卡条件应显示数据库不足的具体原因');
  assert(strictRow.disabled && !strictRow.checked, '阻塞任务不应被勾选完成，且复选框为自动判定禁用');
  assert(!strictRow.hasStart, '题库不足的严格任务不应显示“开始测试”按钮');
  log('严格模式任务卡：阻塞徽标、原因、未勾选、无开始按钮均验证通过');

  await ev(`(() => {
    const btn = document.querySelector('[data-action="open-task"][data-id="${createdTaskId}"]');
    btn.scrollIntoView({ block: 'center' });
    btn.click();
  })()`);
  await waitFor(`document.querySelector('#rule-allow-auto-adapt') && document.querySelector('#modalRoot')?.innerText.includes('题库不足，待导入 ${available}/${required}')`, '打开严格任务详情');
  const strictModal = await ev(`(() => ({
    text: document.querySelector('#modalRoot')?.innerText || '',
    checked: document.querySelector('#rule-allow-auto-adapt')?.checked,
  }))()`);
  assert(strictModal.checked === false, '严格任务详情中“允许自动调整”应未勾选');
  assert(strictModal.text.includes(`题库不足，待导入 ${available}/${required}`) && strictModal.text.includes(`当前 ${available} 题 / 需要 ${required} 题`), '任务详情应显示阻塞标签与原因');
  await sleep(450);
  await shot('ui-plan-rule-strict.png');

  // 通过页面表单开启自动适配并提交。
  await ev(`(() => {
    const cb = document.querySelector('#rule-allow-auto-adapt');
    cb.checked = true;
    document.querySelector('#task-rule-form').requestSubmit();
  })()`);
  await waitFor(`document.querySelector('#rule-allow-auto-adapt')?.checked === true && document.querySelector('#modalRoot')?.innerText.includes('已按可用题量调整')`, '提交自动适配规则');
  const adaptTask = await apiCall(`/api/tasks/${createdTaskId}`);
  assert(adaptTask.rule.allow_auto_adapt === true, '提交后任务规则应保存 allow_auto_adapt=true');
  assert(adaptTask.test_info.adjusted_questions === true, '适配模式应自动调整题量');
  assert(adaptTask.test_info.min_questions === available && adaptTask.test_info.planned_min_questions === required, '适配模式题量应调整为可用题量');
  const adaptModal = await ev(`(() => ({
    text: document.querySelector('#modalRoot')?.innerText || '',
    checked: document.querySelector('#rule-allow-auto-adapt')?.checked,
  }))()`);
  assert(adaptModal.checked === true, '提交后表单复选框应保持勾选');
  assert(adaptModal.text.includes('已按可用题量调整') && adaptModal.text.includes(`当前题库可用 ${available} 题`), '任务详情应明确显示“已按可用题量调整”');
  log('适配模式任务详情：已按可用题量调整提示、5/10 题量字段与 API 规则均验证通过');
  await sleep(450);
  await shot('ui-plan-rule-adapt.png');

  // 再通过同一表单关闭自动适配，回到严格阻塞状态。
  await ev(`(() => {
    const cb = document.querySelector('#rule-allow-auto-adapt');
    cb.checked = false;
    document.querySelector('#task-rule-form').requestSubmit();
  })()`);
  await waitFor(`document.querySelector('#rule-allow-auto-adapt')?.checked === false && document.querySelector('#modalRoot')?.innerText.includes('题库不足，待导入 ${available}/${required}')`, '关闭自动适配回到严格模式');
  const strictAgain = await apiCall(`/api/tasks/${createdTaskId}`);
  assert(strictAgain.rule.allow_auto_adapt === false && strictAgain.rule_status === 'blocked', '关闭自动适配后应恢复严格阻塞');
  assert(strictAgain.blocked_label === `题库不足，待导入 ${available}/${required}`, '恢复严格模式后应显示题库不足徽标');
  log('关闭自动适配后恢复严格阻塞：徽标、状态与 API 均验证通过');
  assert(!problems.length, '浏览器出现异常：' + problems.join(' | '));
  log('RESULT=PASS');
} finally {
  await closeBrowser();
  if (createdTaskId) {
    try { await apiCall(`/api/tasks/${createdTaskId}`, { method: 'DELETE', ok404: true }); log('已清理临时任务 #' + createdTaskId); } catch (e) { console.error('清理临时任务失败：' + e.message); }
  }
}

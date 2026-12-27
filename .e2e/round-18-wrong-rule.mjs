import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-18-wrong-rule');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9358);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[ROUND18-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };

let ws;
let edgeProc;
const problems = [];
let createdTaskId = null;
const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());

async function apiCall(pathname, { method = 'GET', body, ok404 = false } = {}) {
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const res = await fetch(BASE + pathname, init);
  const data = await res.json().catch(() => ({}));
  if (ok404 && res.status === 404) return data;
  if (!res.ok) throw new Error(`GET ${pathname} -> HTTP ${res.status}: ${data?.error || 'unknown'}`);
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
  let task = (plan.tasks || []).find((t) => t.rule?.kind === 'wrong');
  if (!task) {
    // fixture 新库的计划不一定预置 wrong 规则任务；用 API 自建一条当日错题回炉任务。
    plan = await apiCall(`/api/plans/${planId}/tasks`, {
      method: 'POST',
      body: {
        title: '错题回炉（E2E 自建）',
        description: '用于验证错题回炉任务的自动达标状态与详情，测试后自动删除。',
        task_date: today,
        due_date: today,
        task_type: 'review',
        priority: 'P2',
        estimated_minutes: 5,
        rule: { kind: 'wrong' },
      },
    });
    task = (plan.tasks || []).filter((t) => t.rule?.kind === 'wrong' && t.title === '错题回炉（E2E 自建）').at(-1);
    assert(task, '自建 wrong 规则的错题回炉任务失败');
    createdTaskId = Number(task.id);
    log('已自建错题回炉任务 #' + createdTaskId);
  }
  assert(task.completed === true, '当前到期错题已清空，错题回炉任务应已自动完成');
  const req = (task.requirements || [])[0] || {};
  assert(req.code === 'wrong' && req.met === true && Number(req.due_count) === 0, '任务条件应为到期错题已清空');
  log(`错题回炉任务 #${task.id} 规则 wrong，状态 completed，进度 ${task.progress?.percent}%`);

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
  await waitFor(`document.querySelector('[data-action="open-task"][data-id="${task.id}"]')`, '计划页出现错题回炉任务');
  const row = await ev(`(() => {
    const btn = document.querySelector('[data-action="open-task"][data-id="${task.id}"]');
    const r = btn?.closest('.task-row');
    const cb = r?.querySelector('.task-check');
    return {
      disabled: cb?.disabled === true,
      checked: cb?.checked === true,
      badge: r?.querySelector('.task-title-line .badge')?.innerText || '',
      text: r?.innerText || '',
    };
  })()`);
  assert(row.disabled && row.checked, '错题回炉任务复选框应为自动判定（禁用且已勾选）');
  assert(row.badge.includes('已达标 · 自动勾选'), '任务徽标应显示已达标·自动勾选');
  assert(row.text.includes('到期错题回炉') && row.text.includes('剩余 0 题'), '任务行应显示到期错题已清空的条件进度');
  log('计划页任务行：复选框自动勾选（禁用）、已达标徽标、到期错题条件均已验证');

  await ev(`(() => {
    const btn = document.querySelector('[data-action="open-task"][data-id="${task.id}"]');
    btn.scrollIntoView({ block: 'center' });
    btn.click();
  })()`);
  await waitFor(`document.querySelector('#rule-kind')?.value === 'wrong'`, '打开错题回炉任务详情');
  const modal = await ev(`(() => {
    const box = document.querySelector('#modalRoot');
    return {
      text: box?.innerText || '',
      kind: document.querySelector('#rule-kind')?.value || '',
      kindLabel: document.querySelector('#rule-kind')?.selectedOptions?.[0]?.textContent || '',
      hint: box?.querySelector('.task-detail-hint')?.innerText || '',
    };
  })()`);
  assert(modal.kind === 'wrong', '任务详情规则下拉应选中 wrong');
  assert(modal.kindLabel === '错题回炉（清空到期）', '任务详情规则下拉应显示错题回炉（清空到期）');
  assert(modal.text.includes('到期错题回炉') && modal.text.includes('剩余 0 题'), '任务详情应显示到期错题已清空');
  assert(modal.hint.includes('当日到期的错题全部复习、标记已掌握或移出后，本任务会自动勾选'), '任务详情应显示错题回炉自动判定说明');
  assert(!modal.text.includes('当前任务设置为手动确认'), '错题回炉任务不应再显示手动确认');
  log('任务详情：规则下拉 wrong、自动判定说明与到期条件均验证');
  await shot('ui-wrong-rule.png');
  assert(!problems.length, '浏览器出现异常：' + problems.join(' | '));
} finally {
  await closeBrowser();
  if (createdTaskId) {
    try { await apiCall(`/api/tasks/${createdTaskId}`, { method: 'DELETE', ok404: true }); log('已清理自建任务 #' + createdTaskId); } catch (e) { console.error('清理自建任务失败：' + e.message); }
  }
}

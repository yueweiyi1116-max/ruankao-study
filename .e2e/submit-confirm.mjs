import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('submit-confirm');
const DOCS = SHOTS_DIR;
const PORT = await cdpPort(9335);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };
const log = (s) => console.log(`[CONFIRM] ${s}`);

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

let edge, ws, sid = null, qid = null;
const problems = [];
let nativeDialogCount = 0;

try {
  await fs.rm(PROFILE, { recursive: true, force: true });
  const stem = 'E2E 提交确认测试题（自动清理）';
  await api('/api/questions', 'POST', {
    stem, question_type: 'single', chapter_id: null,
    options: ['选项一', '选项二', '选项三', '选项四'], answer: ['A'],
    explanation: '提交确认端到端测试解析。', source_name: 'E2E测试',
    difficulty: 2, score: 1, importance: 'normal', tags: ['E2E测试'],
  });
  const qlist = await api('/api/questions?search=' + encodeURIComponent(stem));
  qid = qlist.items.find((q) => q.stem === stem)?.id;
  assert(qid, '临时题目创建失败');
  const sess = await api('/api/sessions', 'POST', {
    question_ids: [qid], mode: 'practice', title: 'E2E 提交确认测试',
  });
  sid = sess.id;
  assert(sid, '临时答题会话创建失败');
  log(`临时题目=${qid}，临时会话=${sid}`);

  edge = spawn(EDGE, [
    '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-extensions', '--disable-sync',
    `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`, '--window-size=1440,1000', `${BASE}/#/session/${sid}`,
  ], { stdio: 'ignore', windowsHide: true });

  let target;
  for (let i = 0; i < 100; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      target = list.find((t) => t.type === 'page' && t.url.startsWith(BASE + '/'));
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
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = seq++;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
  ws.addEventListener('message', (ev) => {
    let msg;
    try { msg = JSON.parse(typeof ev.data === 'string' ? ev.data : Buffer.from(ev.data).toString('utf8')); } catch { return; }
    if (msg.id) {
      const p = pending.get(msg.id);
      if (p) { pending.delete(msg.id); if (msg.error) p.reject(new Error(msg.error.message || JSON.stringify(msg.error))); else p.resolve(msg.result); }
      return;
    }
    if (msg.method === 'Runtime.exceptionThrown') {
      problems.push('PAGE EXCEPTION: ' + (msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text));
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
      problems.push('CONSOLE ERROR: ' + msg.params.args.map((a) => a.value ?? a.description ?? '').join(' '));
    } else if (msg.method === 'Page.javascriptDialogOpening') {
      nativeDialogCount++;
      problems.push('出现了原生弹窗：' + msg.params.type + ' ' + msg.params.message);
      send('Page.handleJavaScriptDialog', { accept: false }).catch(() => {});
    }
  });
  await send('Runtime.enable');
  await send('Page.enable');

  const ev = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true, userGesture: true });
    if (r.exceptionDetails) throw new Error('页面脚本异常：' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    return r.result?.value;
  };
  const waitFor = async (expression, label, timeout = 15000) => {
    const started = Date.now();
    let lastErr = '';
    while (Date.now() - started < timeout) {
      try { if (await ev(`Boolean(${expression})`)) return; } catch (e) { lastErr = e.message; }
      await sleep(120);
    }
    throw new Error(`等待超时（${label}）：${expression}${lastErr ? '；' + lastErr : ''}`);
  };

  await waitFor(`document.querySelector('#quizStage .choice[data-key="A"]')`, '答题页加载');
  assert((await api(`/api/sessions/${sid}`)).status === 'in_progress', '初始会话应为进行中');

  // 第一次点击提交：未作答，应出现页面内确认弹窗，不出现原生 dialog，也不提交
  await ev(`document.querySelector('[data-action="quiz-submit"]').click()`);
  await waitFor(`document.querySelector('.confirm-layer .confirm-text')`, '页面内确认弹窗');
  const confirmText = await ev(`document.querySelector('.confirm-layer .confirm-text').innerText`);
  log('确认框文本：' + confirmText);
  assert(confirmText.includes('还有 1 题未作答') && confirmText.includes('仍要提交吗'), '确认框提示文本不正确');
  assert(await ev(`(() => { const m = document.querySelector('.confirm-layer .modal'); const r = m.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(m).display !== 'none'; })()`), '确认框不可见');
  await sleep(350);
  assert(nativeDialogCount === 0, '不应触发浏览器原生弹窗');
  assert((await api(`/api/sessions/${sid}`)).status === 'in_progress', '确认前不应提交会话');

  // 取消：关闭弹窗，保留进行中
  await ev(`document.querySelector('.confirm-layer [data-confirm-cancel]').click()`);
  await waitFor(`!document.querySelector('.confirm-layer')`, '取消后关闭确认框');
  await sleep(350);
  assert((await api(`/api/sessions/${sid}`)).status === 'in_progress', '取消后会话仍应为进行中');
  log('取消提交：会话保持进行中');

  // Esc：同样取消
  await ev(`document.querySelector('[data-action="quiz-submit"]').click()`);
  await waitFor(`document.querySelector('.confirm-layer')`, '再次打开确认框');
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
  await waitFor(`!document.querySelector('.confirm-layer')`, 'Esc 关闭确认框');
  await sleep(350);
  assert((await api(`/api/sessions/${sid}`)).status === 'in_progress', '按 Esc 后会话仍应为进行中');
  log('Esc 取消：会话保持进行中');

  // 确认提交：真正提交并显示结果页
  await ev(`document.querySelector('[data-action="quiz-submit"]').click()`);
  await waitFor(`document.querySelector('.confirm-layer [data-confirm-ok]')`, '第三次打开确认框');
  await ev(`document.querySelector('.confirm-layer [data-confirm-ok]').click()`);
  await waitFor(`!document.querySelector('.confirm-layer') && document.querySelector('.result-summary')`, '确认后显示结果页', 20000);
  await waitFor(`document.querySelector('.result-q')`, '结果页题目明细');
  const done = await api(`/api/sessions/${sid}`);
  assert(done.status === 'completed', '确认后会话应变为 completed');
  const attempt = (done.questions || []).find((q) => q.id === qid || q.question_id === qid)?.attempt;
  assert(done.total_questions === 1, '结果页应有 1 题');
  assert(nativeDialogCount === 0, '整个流程不应出现浏览器原生弹窗');
  log('确认提交成功：状态 completed，结果页已渲染');
  if (problems.length) throw new Error('页面错误：\n' + problems.join('\n'));
  console.log('SUBMIT_CONFIRM_RESULT=PASS');
} catch (err) {
  console.error('SUBMIT_CONFIRM_RESULT=FAIL');
  console.error(err?.stack || String(err));
  if (problems.length) console.error('Problems:\n' + problems.join('\n'));
  process.exitCode = 1;
} finally {
  try { if (ws && ws.readyState === 1) ws.close(); } catch {}
  try { edge?.kill(); } catch {}
  await sleep(500);
  try { await fs.rm(PROFILE, { recursive: true, force: true }); } catch {}
  // 清理本次测试写入的会话、错题记录与临时题目，避免污染学习数据。
  try { if (sid) await api(`/api/sessions/${sid}`, 'DELETE'); } catch {}
  try { if (qid) await api(`/api/wrong-book/${qid}`, 'DELETE'); } catch {}
  try { if (qid) await api(`/api/questions/${qid}`, 'DELETE'); } catch {}
}

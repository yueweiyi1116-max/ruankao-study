import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';

import {
  BASE, BROWSER, DB_PATH, E2E_DIR, ROOT, SHOTS_DIR, cdpPort, profileDir, requireBrowser,
} from './config.mjs';

const EDGE = requireBrowser();
const E2E = E2E_DIR;
const PROFILE = profileDir('round-11-viewer-nav');
const DOCS = SHOTS_DIR;
const CDP_PORT = await cdpPort(9351);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (s) => console.log(`[VIEWER-NAV-E2E] ${s}`);
const assert = (cond, msg) => { if (!cond) throw new Error('断言失败：' + msg); };

let ws;
let edgeProc;
let browserClosed = false;
let baselineCounts = null;
let addedWrongQid = null;
let createdSid = null;
const baselineWrongIds = new Set();
const seededWrongIds = [];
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
  const baselineWrong = await apiCall('/api/wrong-book');
  for (const it of (baselineWrong.items || [])) baselineWrongIds.add(Number(it.question.id));
  log('基线计数：' + JSON.stringify(baselineCounts));
  // fixture 新库没有错题；上一条/下一条切换至少需要两道错题，测试结束清理。
  if (baselineWrongIds.size < 2) {
    const seeds = await apiCall('/api/questions?page_size=100&question_type=single');
    for (const q of (seeds.items || [])) {
      if (baselineWrongIds.size >= 2) break;
      if (baselineWrongIds.has(Number(q.id))) continue;
      if (q.in_wrong_book !== false || q.active === false) continue;
      if (!Array.isArray(q.answer) || q.answer.length !== 1) continue;
      const qid = Number(q.id);
      await apiCall('/api/wrong-book', { method: 'POST', body: { question_id: qid, reason: 'E2E 临时错题（导航验证）' } });
      baselineWrongIds.add(qid);
      seededWrongIds.push(qid);
    }
    assert(baselineWrongIds.size >= 2, '可用错题不足 2 道，无法验证错题上一条/下一条');
    log('已自建错题用于导航：' + seededWrongIds.join(','));
  }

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

  // 1. 知识点详情：上一条 / 下一条切换，弹窗保持打开
  await waitFor(`document.querySelector('#pageEyebrow')?.innerText.includes('备考概览')`, '进入首页');
  await go('#/knowledge', `document.querySelectorAll('.kp-card').length > 1`, '知识点目录');
  await click('.kp-card');
  await waitFor(`document.querySelector('#modalRoot .modal .kp-nav') && document.querySelector('#modalRoot .modal .md')`, '知识点详情导航');
  const kpTitle1 = await ev(`document.querySelector('#modalRoot .modal-head h3')?.innerText`);
  const kpPos1 = await ev(`document.querySelector('#modalRoot .kp-nav-pos')?.innerText`);
  assert(kpTitle1 && kpPos1, '知识点详情未显示标题或位置');
  await click('#modalRoot .kp-nav button:last-child');
  await waitFor(`document.querySelector('#modalRoot .kp-nav-pos') && document.querySelector('#modalRoot .kp-nav-pos').innerText !== ${JSON.stringify(kpPos1)}`, '下一个知识点');
  const kpTitle2 = await ev(`document.querySelector('#modalRoot .modal-head h3')?.innerText`);
  const kpPos2 = await ev(`document.querySelector('#modalRoot .kp-nav-pos')?.innerText`);
  assert(kpPos2 !== kpPos1, '点击下一条后位置未变化');
  assert(await ev(`Boolean(document.querySelector('#modalRoot .modal .md'))`), '切换知识点后正文未渲染');
  await shot('ui-knowledge-nav.png');
  log(`知识点切换：${kpPos1}「${kpTitle1}」→ ${kpPos2}「${kpTitle2}」`);
  await click('#modalRoot .kp-nav button:first-child');
  await waitFor(`document.querySelector('#modalRoot .kp-nav-pos')?.innerText === ${JSON.stringify(kpPos1)}`, '上一条知识点');
  assert(await ev(`document.querySelector('#modalRoot .modal-head h3')?.innerText === ${JSON.stringify(kpTitle1)}`), '上一条未回到原知识点');
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭知识点弹窗');
  log('知识点上一条/下一条切换通过');

  // 2. 错题本：查看详情并切换下一题
  await go('#/wrong', `document.querySelector('.wrong-card [data-action="wrong-view"]')`, '错题本');
  await click('.wrong-card [data-action="wrong-view"]');
  await waitFor(`document.querySelector('#modalRoot .wrong-viewer') && document.querySelector('#modalRoot .wrong-nav')`, '错题详情');
  const wrongStem1 = await ev(`document.querySelector('#modalRoot .wrong-viewer-stem')?.innerText`);
  const wrongPos1 = await ev(`document.querySelector('#modalRoot .wrong-nav-pos')?.innerText`);
  assert(wrongStem1 && wrongPos1, '错题详情未显示题干或位置');
  await click('#modalRoot .wrong-viewer .wrong-nav button:last-child');
  await waitFor(`document.querySelector('#modalRoot .wrong-nav-pos') && document.querySelector('#modalRoot .wrong-nav-pos').innerText !== ${JSON.stringify(wrongPos1)}`, '下一题错题');
  const wrongPos2 = await ev(`document.querySelector('#modalRoot .wrong-nav-pos')?.innerText`);
  assert(wrongPos2 !== wrongPos1, '错题下一题位置未变化');
  assert(await ev(`Boolean(document.querySelector('#modalRoot .wrong-viewer-stem')?.innerText)`), '错题下一题题干未渲染');
  await shot('ui-wrong-nav.png');
  log(`错题切换：${wrongPos1} → ${wrongPos2}`);
  await click('#modalRoot .wrong-viewer .wrong-nav button:first-child');
  await waitFor(`document.querySelector('#modalRoot .wrong-nav-pos')?.innerText === ${JSON.stringify(wrongPos1)}`, '上一题错题');
  await click('#modalRoot [data-close-modal]');
  await waitFor(`!document.querySelector('#modalRoot .modal')`, '关闭错题弹窗');
  log('错题本上一题/下一题切换通过');

  // 3. 用未入错题本的临时错题做正确作答，验证保留/移出选择
  const qList = await apiCall('/api/questions?page_size=100&question_type=single');
  const tempQ = (qList.items || []).find((q) => !baselineWrongIds.has(Number(q.id)) && q.in_wrong_book === false && q.active !== false && Array.isArray(q.answer) && q.answer.length === 1);
  assert(tempQ, '找不到可用于测试的未入错题本单选题');
  addedWrongQid = Number(tempQ.id);
  const correctKey = String(tempQ.answer[0]);
  await apiCall('/api/wrong-book', { method: 'POST', body: { question_id: addedWrongQid, reason: 'E2E 临时错题', note: '测试后自动清理' } });
  const wrongAfterAdd = await apiCall('/api/wrong-book');
  assert(wrongAfterAdd.items.some((it) => Number(it.question.id) === addedWrongQid), '临时错题未写入错题本');
  const session = await apiCall('/api/sessions', { method: 'POST', body: { mode: 'custom', question_ids: [addedWrongQid], title: '错题答对后的移出选择（示例）' } });
  createdSid = Number(session.id);
  assert(createdSid, '临时答题会话创建失败');

  await go(`#/session/${createdSid}`, `document.querySelector('#quizStage .choices .choice')`, '临时单题答题页');
  await click(`#quizStage .choice[data-key="${correctKey}"]`);
  await waitFor(`document.querySelector('#quizStage .choice.selected') && document.querySelector('#quizStage .save-status.ok')`, '临时题答案保存');
  await click('#quizStage [data-action="quiz-submit"]');
  await waitFor(`document.querySelector('.result-summary') && document.querySelector('.wrong-decision-box')`, '答对后的错题移出选择');
  const decisionText = await ev(`document.querySelector('.wrong-decision-box')?.innerText || ''`);
  assert(decisionText.includes('是否移出'), '答对后未提示是否移出错题本');
  await ev(`document.querySelector('.wrong-decision-box')?.scrollIntoView({ block: 'center' })`);
  await sleep(3600);
  await shot('ui-wrong-decision.png');
  await ev(`window.scrollTo(0, 0)`);
  const detail = await apiCall(`/api/sessions/${createdSid}`);
  const detailQ = (detail.questions || []).find((q) => Number(q.id) === addedWrongQid);
  assert(detailQ && detailQ.in_wrong_book === true && detailQ.wrong_book_status === 'pending', '结果接口未返回题目错题本状态');
  log('答对后出现移出询问，且结果接口带错题本状态');

  await click(`.wrong-decision-box[data-qid="${addedWrongQid}"] [data-action="result-wrong-keep"]`);
  await waitFor(`document.querySelector('.wrong-decision-box.is-kept')`, '选择保留在错题本');
  const afterKeep = await apiCall('/api/wrong-book');
  assert(afterKeep.items.some((it) => Number(it.question.id) === addedWrongQid), '选择保留后错题被错误移除');
  log('选择保留：错题仍在错题本');

  await click(`.wrong-decision-box[data-qid="${addedWrongQid}"] [data-action="result-wrong-remove"]`);
  await waitFor(`document.querySelector('.wrong-decision-box.is-removed')`, '选择移出错题本');
  const afterRemove = await apiCall('/api/wrong-book');
  assert(!afterRemove.items.some((it) => Number(it.question.id) === addedWrongQid), '移出后错题仍存在');
  log('选择移出：错题本记录已删除');

  assert(problems.length === 0, '页面出现错误：' + problems.join(' | '));
  log('VIEWER_NAV_E2E_RESULT=PASS');
} catch (err) {
  failed = err;
  console.error(err.stack || err);
} finally {
  if (createdSid) {
    try { await apiCall(`/api/sessions/${createdSid}`, { method: 'DELETE' }); log('已清理临时会话 #' + createdSid); } catch (e) { log('清理会话失败：' + e.message); }
  }
  if (addedWrongQid && !baselineWrongIds.has(addedWrongQid)) {
    try { await apiCall(`/api/wrong-book/${addedWrongQid}`, { method: 'DELETE' }); log('已清理临时错题记录 #' + addedWrongQid); } catch (e) { log('清理错题失败：' + e.message); }
  }
  for (const qid of seededWrongIds) {
    try { await apiCall(`/api/wrong-book/${qid}`, { method: 'DELETE' }); log('已清理自建错题记录 #' + qid); } catch (e) { log('清理自建错题失败：' + e.message); }
  }
  try {
    if (baselineCounts) {
      const after = (await apiCall('/api/health')).counts;
      log('清理后计数：' + JSON.stringify(after));
      if (JSON.stringify(after) !== JSON.stringify(baselineCounts)) log('WARN 计数与基线不完全一致（若仅 attempts 受历史会话影响请核查）');
    }
  } catch {}
  await closeBrowser();
  if (failed) process.exitCode = 1;
}

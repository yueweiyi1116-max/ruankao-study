'use strict';

/* =========================================================
   软考学习台 · 前端核心：工具、路由、概览、套卷
   ========================================================= */

const state = {
  settings: null,
  chapters: [],
  health: null,
  navSeq: 0,
  currentPage: 'dashboard',
  modalOnClose: null,
  qFilters: { page: 1, page_size: 12, search: '', chapter_id: '', source_type: '', question_type: '', unseen: false, in_wrong: false },
  qSeq: 0,
  wrongTab: 'pending',
  wrongChapter: '',
  wrongItems: [],
  wrongDecisions: {},
  kpFilters: { chapter_id: '', status: '', search: '' },
  kpItems: [],
  kpGroup: null,
  kpSeq: 0,
  docFilters: { doc_type: '', search: '' },
  docSeq: 0,
  quiz: null,
  plans: [],
  openPhases: new Set(),
  openPhasesInit: false,
  lastSyncStats: null,
};

const QTYPE_LABEL = { single: '单选题', multiple: '多选题', judge: '判断题', fill: '填空题', short: '主观题' };
const MODE_LABEL = {
  practice: '章节练习', daily: '日测', weekly: '周测', mock: '摸底测试', past_exam: '真题精选',
  review: '错题复习', wrong: '错题练习', custom: '自选题库', auto: '自动测试',
};
const SOURCE_LABEL = {
  daily: '日测', weekly: '周测', mock: '摸底', past_exam: '真题精选', user: '自建题库',
  practice: '练习', auto: '自动生成', exam: '模拟',
};
const DOC_TYPE_LABEL = {
  note: '学习笔记', daily: '日测', weekly: '周测', mock: '摸底测试', past_exam: '真题精选',
  weekly_summary: '每周总结', guide: '指南与计划', readme: '使用说明', other: '其他资料',
};
const DOC_TABS = [
  ['', '全部'], ['note', '学习笔记'], ['daily', '日测'], ['weekly', '周测'], ['mock', '摸底测试'],
  ['past_exam', '真题精选'], ['weekly_summary', '每周总结'], ['guide', '指南与计划'], ['readme', '使用说明'],
];
const MASTERY_LABEL = { not_started: '未学习', learning: '学习中', mastered: '已掌握' };
const IMPORTANCE_LABEL = { high: '重点', normal: '常规', low: '了解' };
const PAPER_TYPE_LABEL = { daily: '日测', weekly: '周测', mock: '摸底测试', past_exam: '真题精选', practice: '练习', exam: '模拟' };
const PLAN_STATUS_LABEL = { active: '进行中', completed: '已完成', archived: '已归档' };

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const viewEl = () => $('#view');

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function pad2(n) { return String(n).padStart(2, '0'); }
function fmtDate(v) {
  if (!v) return '—';
  const m = String(v).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return String(v);
  return `${Number(m[2])}/${Number(m[3])}`;
}
function fmtDateFull(v) {
  if (!v) return '—';
  const m = String(v).match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return String(v);
  return `${m[1]}-${m[2]}-${m[3]}`;
}
function fmtDateTime(v) {
  if (!v) return '—';
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return String(v).slice(0, 16).replace('T', ' ');
  return `${d.getMonth() + 1}/${d.getDate()} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
function todayISO() {
  const d = new Date();
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}
function fmtDuration(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  if (sec < 60) return `${sec} 秒`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  if (m < 60) return `${m} 分 ${s} 秒`;
  return `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
}
function fmtClock(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h > 0 ? `${pad2(h)}:${pad2(m)}:${pad2(s)}` : `${pad2(m)}:${pad2(s)}`;
}
function fmtScore(v) {
  if (v === null || v === undefined) return '—';
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}
function accuracyClass(v) {
  if (v === null || v === undefined) return 'muted';
  if (v >= 80) return 'score-good';
  if (v >= 60) return 'score-mid';
  return 'score-bad';
}
function sourceBadge(source) {
  const cls = { daily: 'teal', weekly: 'gold', mock: 'orange', past_exam: 'violet', user: 'green' }[source] || 'gray';
  return `<span class="badge ${cls}">${esc(SOURCE_LABEL[source] || source || '其他')}</span>`;
}
function chapterBadge(q) {
  return q.chapter_name ? `<span class="badge">${esc(q.chapter_name)}</span>` : '';
}
function debounce(fn, wait = 300) {
  let t = null;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), wait); };
}
function qs(params) {
  const sp = new URLSearchParams();
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== '' && v !== null && v !== undefined && v !== false) sp.set(k, String(v));
  });
  const s = sp.toString();
  return s ? `?${s}` : '';
}

async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: { Accept: 'application/json' } };
  if (opts.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw new Error('无法连接到本地服务，请确认启动窗口仍在运行');
  }
  const ct = res.headers.get('content-type') || '';
  let data = null;
  if (ct.includes('application/json')) data = await res.json().catch(() => null);
  else data = await res.text().catch(() => '');
  if (!res.ok) {
    const msg = (data && typeof data === 'object' && data.error) ? data.error : `请求失败（${res.status}）`;
    throw new Error(msg);
  }
  return data;
}

function toast(msg, type = 'ok', ms = 3200) {
  const root = $('#toastRoot');
  if (!root) return;
  const el = document.createElement('div');
  el.className = `toast ${type === 'error' ? 'error' : type === 'warn' ? 'warn' : type === 'celebrate' ? 'celebrate' : ''}`;
  el.textContent = msg;
  root.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transform = 'translateY(6px)'; el.style.transition = 'all .2s ease'; }, ms);
  setTimeout(() => el.remove(), ms + 260);
}

/* ---------- 今日任务完成的提示与鼓励 ---------- */
function taskCelebrationText(newly, tasks) {
  if (!newly || !newly.length) return '';
  const total = tasks.length;
  const done = tasks.filter((t) => t.completed).length;
  const allDone = total > 0 && done >= total;
  if (allDone) {
    return `🎉 今日任务已全部完成（${done}/${total}）！你今天的坚持超棒，每一步都算数。好好休息，明天继续稳稳向前！`;
  }
  if (newly.length === 1) {
    const title = newly[0].title ? `「${newly[0].title}」` : '';
    return `✅ 当前任务${title}已完成！做得很好，节奏很稳，继续加油，上岸又近了一步！`;
  }
  return `✅ 又完成 ${newly.length} 项任务！每一小步都在积累，保持这份专注和坚持，继续稳稳向前！`;
}
function celebrateTasks(newly, tasks) {
  const text = taskCelebrationText(newly, tasks);
  if (text) toast(text, 'celebrate', 6200);
}
async function snapshotTodayTasks() {
  try {
    const dash = await api('/api/dashboard');
    const tasks = Array.isArray(dash.today_tasks) ? dash.today_tasks : [];
    return { ids: new Set(tasks.filter((t) => t.completed).map((t) => Number(t.id))) };
  } catch (err) {
    return null;
  }
}
async function notifyNewlyCompletedTodayTasks(before) {
  if (!before) return;
  try {
    const dash = await api('/api/dashboard');
    const tasks = Array.isArray(dash.today_tasks) ? dash.today_tasks : [];
    const newly = tasks.filter((t) => t.completed && !before.ids.has(Number(t.id)));
    celebrateTasks(newly, tasks);
  } catch (err) { /* 庆祝提示不影响主流程 */ }
}
async function announceTaskCompleted(task) {
  if (!task) return;
  let tasks = [];
  try {
    const dash = await api('/api/dashboard');
    tasks = Array.isArray(dash.today_tasks) ? dash.today_tasks : [];
  } catch (err) { /* 离线时仍给出完成鼓励 */ }
  const todayTask = tasks.find((t) => Number(t.id) === Number(task.id));
  if (todayTask) {
    celebrateTasks([todayTask], tasks);
  } else {
    toast(`✅ 当前任务「${task.title || ''}」已完成！补上这一项很棒，继续保持这份坚持，稳稳向前！`, 'celebrate', 5800);
  }
}

/* ---------- Modal ---------- */
function openModal(title, html, opts = {}) {
  closeModal(true);
  const cls = opts.xwide ? 'xwide' : opts.wide ? 'wide' : '';
  $('#modalRoot').innerHTML = `
    <div class="modal-backdrop" data-modal-backdrop>
      <div class="modal ${cls}" role="dialog" aria-modal="true">
        <div class="modal-head">
          <h3>${esc(title)}</h3>
          <button type="button" class="modal-close" data-close-modal aria-label="关闭">×</button>
        </div>
        <div class="modal-body">${html}</div>
      </div>
    </div>`;
  state.modalOnClose = opts.onClose || null;
  document.body.style.overflow = 'hidden';
}
function closeModal(silent = false) {
  const root = $('#modalRoot');
  if (!root || !root.innerHTML) return;
  root.innerHTML = '';
  document.body.style.overflow = '';
  const cb = state.modalOnClose;
  state.modalOnClose = null;
  if (!silent && typeof cb === 'function') cb();
}

/* ---------- 页面内确认弹窗（替代浏览器原生 confirm） ---------- */
function uiConfirm(message, opts = {}) {
  const title = opts.title || '请确认';
  const okText = opts.okText || '确定';
  const cancelText = opts.cancelText || '取消';
  const danger = opts.danger === true;
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      document.removeEventListener('keydown', onKeyDown, true);
      layer.remove();
      resolve(value);
    };
    const onKeyDown = (e) => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation();
      finish(false);
    };
    const layer = document.createElement('div');
    layer.className = 'confirm-layer';
    layer.innerHTML = `
      <div class="confirm-backdrop" data-confirm-backdrop></div>
      <div class="modal confirm-modal confirm-card" role="dialog" aria-modal="true">
        <div class="modal-head">
          <h3>${esc(title)}</h3>
          <button type="button" class="modal-close" data-confirm-close aria-label="关闭">×</button>
        </div>
        <div class="modal-body">
          <div class="confirm-body">
            <div class="confirm-icon ${danger ? 'danger' : ''}" aria-hidden="true">${danger ? '!' : '?'}</div>
            <div class="confirm-text">${esc(message).replace(/\n/g, '<br>')}</div>
          </div>
          <div class="modal-actions">
            <button type="button" class="btn soft" data-confirm-cancel>${esc(cancelText)}</button>
            <button type="button" class="btn ${danger ? 'danger' : 'primary'}" data-confirm-ok>${esc(okText)}</button>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(layer);
    const okBtn = layer.querySelector('[data-confirm-ok]');
    const cancelBtn = layer.querySelector('[data-confirm-cancel]');
    const closeBtn = layer.querySelector('[data-confirm-close]');
    const backdrop = layer.querySelector('[data-confirm-backdrop]');
    if (okBtn) okBtn.addEventListener('click', () => finish(true));
    if (cancelBtn) cancelBtn.addEventListener('click', () => finish(false));
    if (closeBtn) closeBtn.addEventListener('click', () => finish(false));
    if (backdrop) backdrop.addEventListener('click', () => finish(false));
    document.addEventListener('keydown', onKeyDown, true);
    (cancelBtn || okBtn)?.focus();
  });
}

/* ---------- Markdown 渲染 ---------- */
/* 轻量 LaTeX 公式渲染：无需在线字体/CDN，覆盖软考 AI 回答中常见的上下标、分式、根号、关系符与希腊字母。 */
const MATH_SYMBOLS = {
  alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', varepsilon: 'ε', zeta: 'ζ', eta: 'η',
  theta: 'θ', vartheta: 'ϑ', iota: 'ι', kappa: 'κ', lambda: 'λ', mu: 'μ', nu: 'ν', xi: 'ξ', pi: 'π',
  rho: 'ρ', sigma: 'σ', tau: 'τ', upsilon: 'υ', phi: 'φ', varphi: 'φ', chi: 'χ', psi: 'ψ', omega: 'ω',
  Gamma: 'Γ', Delta: 'Δ', Theta: 'Θ', Lambda: 'Λ', Xi: 'Ξ', Pi: 'Π', Sigma: 'Σ', Phi: 'Φ', Psi: 'Ψ', Omega: 'Ω',
  le: '≤', leq: '≤', ge: '≥', geq: '≥', ne: '≠', neq: '≠', lt: '<', gt: '>', approx: '≈', sim: '∼',
  simeq: '≃', equiv: '≡', propto: '∝', pm: '±', mp: '∓', times: '×', cdot: '·', div: '÷', ast: '∗',
  star: '⋆', circ: '∘', bullet: '•', oplus: '⊕', otimes: '⊗', land: '∧', wedge: '∧', lor: '∨', vee: '∨',
  neg: '¬', lnot: '¬', to: '→', rightarrow: '→', leftarrow: '←', leftrightarrow: '↔',
  Rightarrow: '⇒', Leftarrow: '⇐', Leftrightarrow: '⇔', mapsto: '↦', in: '∈', notin: '∉', ni: '∋',
  subset: '⊂', subseteq: '⊆', supset: '⊃', supseteq: '⊇', cup: '∪', cap: '∩', emptyset: '∅',
  varnothing: '∅', forall: '∀', exists: '∃', infty: '∞', partial: '∂', nabla: '∇', sum: 'Σ',
  prod: 'Π', int: '∫', iint: '∬', oint: '∮', ldots: '…', dots: '…', cdots: '⋯', vdots: '⋮',
  ddots: '⋱', prime: '′', degree: '°', angle: '∠', triangle: '△', perp: '⊥', parallel: '∥',
  cong: '≅', because: '∵', therefore: '∴', langle: '⟨', rangle: '⟩', lfloor: '⌊', rfloor: '⌋',
  lceil: '⌈', rceil: '⌉', lbrace: '{', rbrace: '}', backslash: '\\', vert: '|', Vert: '‖',
};
const MATH_OPS = {
  log: 'log', ln: 'ln', lg: 'lg', sin: 'sin', cos: 'cos', tan: 'tan', cot: 'cot', sec: 'sec', csc: 'csc',
  lim: 'lim', max: 'max', min: 'min', gcd: 'gcd', lcm: 'lcm', mod: 'mod', bmod: 'mod', arcsin: 'arcsin',
  arccos: 'arccos', arctan: 'arctan', det: 'det', dim: 'dim', ker: 'ker', deg: 'deg', exp: 'exp',
};
function mathReadGroup(s, pos) {
  let i = pos;
  while (i < s.length && /\s/.test(s[i])) i++;
  if (s[i] === '{') {
    const start = i + 1;
    let depth = 0;
    for (; i < s.length; i++) {
      if (s[i] === '\\') { i++; continue; }
      if (s[i] === '{') depth++;
      else if (s[i] === '}') {
        depth--;
        if (depth === 0) return { content: s.slice(start, i), end: i + 1 };
      }
    }
    return { content: s.slice(start), end: s.length };
  }
  if (i >= s.length) return { content: '', end: i };
  if (s[i] === '\\') {
    const m = /^\\([A-Za-z]+|.)/.exec(s.slice(i));
    if (m) return { content: m[0], end: i + m[0].length };
  }
  return { content: s[i], end: i + 1 };
}
function mathParse(s) {
  let out = '';
  let i = 0;
  const arg = () => {
    const g = mathReadGroup(s, i);
    i = g.end;
    return mathParse(g.content);
  };
  while (i < s.length) {
    const ch = s[i];
    if (ch === '\\') {
      const m = /^\\([A-Za-z]+|.)/.exec(s.slice(i));
      if (!m) { i++; continue; }
      const cmd = m[1];
      i += m[0].length;
      if (cmd === 'frac' || cmd === 'dfrac' || cmd === 'tfrac') {
        const num = arg();
        const den = arg();
        out += `<span class="math-frac"><span class="math-num">${num}</span><span class="math-den">${den}</span></span>`;
      } else if (cmd === 'binom' || cmd === 'dbinom' || cmd === 'tbinom') {
        const top = arg();
        const bottom = arg();
        out += `<span class="math-binom">(<span class="math-frac"><span class="math-num">${top}</span><span class="math-den">${bottom}</span></span>)</span>`;
      } else if (cmd === 'sqrt') {
        let j = i;
        while (j < s.length && /\s/.test(s[j])) j++;
        let index = '';
        if (s[j] === '[') {
          const close = s.indexOf(']', j + 1);
          if (close !== -1) { index = mathParse(s.slice(j + 1, close)); i = close + 1; }
        }
        const radicand = arg();
        out += (index ? `<sup class="math-root-index">${index}</sup>` : '') + `<span class="math-sqrt">${radicand}</span>`;
      } else if (cmd === 'text' || cmd === 'textrm' || cmd === 'textbf' || cmd === 'mathrm' || cmd === 'operatorname' || cmd === 'mathbf' || cmd === 'mathit' || cmd === 'mathbb' || cmd === 'mathcal' || cmd === 'texttt') {
        const g = mathReadGroup(s, i);
        i = g.end;
        let inner = esc(g.content);
        if (cmd === 'textbf' || cmd === 'mathbf') inner = `<strong>${inner}</strong>`;
        else if (cmd === 'mathit') inner = `<em>${inner}</em>`;
        else if (cmd === 'operatorname') inner = `<span class="math-op">${inner}</span>`;
        out += `<span class="math-text">${inner}</span>`;
      } else if (cmd === 'overline' || cmd === 'bar' || cmd === 'vec' || cmd === 'hat' || cmd === 'tilde') {
        const inner = arg();
        const cls = cmd === 'hat' ? 'math-hat' : (cmd === 'tilde' ? 'math-tilde' : 'math-overline');
        out += `<span class="${cls}">${inner}</span>`;
      } else if (cmd === 'left' || cmd === 'right') {
        let j = i;
        while (j < s.length && /\s/.test(s[j])) j++;
        if (s[j] === '\\') {
          const dm = /^\\([A-Za-z]+|.)/.exec(s.slice(j));
          if (dm) {
            i = j + dm[0].length;
            out += MATH_SYMBOLS[dm[1]] ? esc(MATH_SYMBOLS[dm[1]]) : (dm[1] === '.' ? '' : esc(dm[1]));
          }
        } else if (s[j] && s[j] !== '.') {
          i = j + 1;
          out += esc(s[j]);
        }
      } else if (cmd === 'pmod') {
        const inner = arg();
        out += ` <span class="math-text">(mod ${inner})</span>`;
      } else if (cmd === 'begin' || cmd === 'end') {
        const g = mathReadGroup(s, i);
        i = g.end;
      } else if (cmd === 'quad') {
        out += '&emsp;';
      } else if (cmd === 'qquad') {
        out += '&emsp;&emsp;';
      } else if (cmd === ',' || cmd === ';' || cmd === ':' || cmd === ' ') {
        out += '&thinsp;';
      } else if (cmd === '!') {
        /* 负间距，忽略 */
      } else if (cmd === '\\') {
        out += '<br>';
      } else if (cmd === 'limits' || cmd === 'nolimits' || cmd === 'displaystyle' || cmd === 'textstyle' || cmd === 'scriptstyle') {
        /* 排版指令，忽略 */
      } else if (Object.prototype.hasOwnProperty.call(MATH_SYMBOLS, cmd)) {
        out += esc(MATH_SYMBOLS[cmd]);
      } else if (Object.prototype.hasOwnProperty.call(MATH_OPS, cmd)) {
        out += ` <span class="math-op">${esc(MATH_OPS[cmd])}</span> `;
      } else {
        out += `<span class="math-text">${esc(cmd)}</span>`;
      }
    } else if (ch === '^' || ch === '_') {
      const g = mathReadGroup(s, i + 1);
      i = g.end;
      const inner = mathParse(g.content);
      out += ch === '^' ? `<sup>${inner}</sup>` : `<sub>${inner}</sub>`;
    } else if (ch === '{') {
      const g = mathReadGroup(s, i);
      i = g.end;
      out += mathParse(g.content);
    } else if (ch === '}') {
      i++;
    } else if (ch === '&') {
      out += ' ';
      i++;
    } else if (/\s/.test(ch)) {
      out += ' ';
      i++;
    } else {
      out += esc(ch);
      i++;
    }
  }
  return out;
}
function mathToHtml(tex, display = false) {
  const source = String(tex ?? '').trim();
  return `<span class="mathtex${display ? ' mathtex-display' : ''}">${mathParse(source)}</span>`;
}
function inlineMd(text) {
  let s = String(text ?? '');
  const stash = [];
  const protect = (html) => `\u0001${stash.push(html) - 1}\u0001`;
  s = s.replace(/`([^`\n]+)`/g, (_, code) => protect(`<code>${esc(code)}</code>`));
  s = s.replace(/\\\[([\s\S]+?)\\\]/g, (_, tex) => protect(`<span class="math-block">${mathToHtml(tex, true)}</span>`));
  s = s.replace(/\\\(([\s\S]+?)\\\)/g, (_, tex) => protect(mathToHtml(tex)));
  s = s.replace(/\$\$([\s\S]+?)\$\$/g, (_, tex) => protect(`<span class="math-block">${mathToHtml(tex, true)}</span>`));
  /* 行内公式：$ 内侧不能贴空白，且闭合 $ 后不能紧跟字母数字，避免把 "$5 到 $10"、"$HOME/$PATH" 误当公式。 */
  s = s.replace(/\$(?!\s)([^$\n]*?[^\s$])\$(?![A-Za-z0-9_])/g, (_, tex) => protect(mathToHtml(tex)));
  s = esc(s);
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s = s.replace(/\u0001(\d+)\u0001/g, (_, idx) => stash[Number(idx)] || '');
  return s;
}
function isTableSep(line) {
  return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes('-');
}
function splitTableRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  return s.split('|').map((c) => c.trim());
}
function mdToHtml(md) {
  const lines = String(md || '').replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let i = 0;
  const isBlockStart = (line) =>
    /^\s*$/.test(line) || /^#{1,6}\s+/.test(line) || /^```/.test(line) || /^\s*>/.test(line) ||
    /^\s*([-*+]|\d+\.)\s+/.test(line) || /^\s*---+\s*$/.test(line) || /^\s*\|.*\|\s*$/.test(line);
  const isBlockStart2 = (line) => isBlockStart(line) || /^\s*\$\$/.test(line) || /^\s*\\\[/.test(line);
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*$/.test(line)) { i++; continue; }
    if (/^```/.test(line)) {
      const buf = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) { buf.push(lines[i]); i++; }
      if (i < lines.length) i++;
      out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`);
      continue;
    }
    const singleDisplay = line.match(/^\s*\$\$([\s\S]+?)\$\$\s*$/);
    if (singleDisplay) {
      out.push(`<div class="math-block">${mathToHtml(singleDisplay[1], true)}</div>`);
      i++;
      continue;
    }
    if (/^\s*\$\$/.test(line)) {
      const buf = [line.replace(/^\s*\$\$/, '')];
      i++;
      while (i < lines.length && !/\$\$\s*$/.test(lines[i])) { buf.push(lines[i]); i++; }
      if (i < lines.length) { buf.push(lines[i].replace(/\$\$\s*$/, '')); i++; }
      out.push(`<div class="math-block">${mathToHtml(buf.join('\n'), true)}</div>`);
      continue;
    }
    const singleBracket = line.match(/^\s*\\\[([\s\S]+?)\\\]\s*$/);
    if (singleBracket) {
      out.push(`<div class="math-block">${mathToHtml(singleBracket[1], true)}</div>`);
      i++;
      continue;
    }
    if (/^\s*\\\[/.test(line)) {
      const buf = [line.replace(/^\s*\\\[/, '')];
      i++;
      while (i < lines.length && !/\\\]\s*$/.test(lines[i])) { buf.push(lines[i]); i++; }
      if (i < lines.length) { buf.push(lines[i].replace(/\\\]\s*$/, '')); i++; }
      out.push(`<div class="math-block">${mathToHtml(buf.join('\n'), true)}</div>`);
      continue;
    }
    const hm = line.match(/^(#{1,6})\s+(.*)$/);
    if (hm) {
      const lv = Math.min(4, hm[1].length);
      out.push(`<h${lv}>${inlineMd(hm[2].trim())}</h${lv}>`);
      i++;
      continue;
    }
    if (/^\s*---+\s*$/.test(line)) { out.push('<hr>'); i++; continue; }
    if (/^\s*>/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) { buf.push(lines[i].replace(/^\s*>\s?/, '')); i++; }
      out.push(`<blockquote>${mdToHtml(buf.join('\n'))}</blockquote>`);
      continue;
    }
    if (line.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const header = splitTableRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
        if (isTableSep(lines[i])) { i++; continue; }
        rows.push(splitTableRow(lines[i]));
        i++;
      }
      out.push('<table><thead><tr>' + header.map((h) => `<th>${inlineMd(h)}</th>`).join('') + '</tr></thead><tbody>' +
        rows.map((r) => '<tr>' + r.map((c) => `<td>${inlineMd(c)}</td>`).join('') + '</tr>').join('') + '</tbody></table>');
      continue;
    }
    const lm = line.match(/^\s*([-*+]|\d+\.)\s+(.*)$/);
    if (lm) {
      const ordered = /\d+\./.test(lm[1]);
      const items = [];
      while (i < lines.length) {
        const m2 = lines[i].match(/^\s*([-*+]|\d+\.)\s+(.*)$/);
        if (m2) { items.push(m2[2]); i++; }
        else if (lines[i].trim() !== '' && /^\s+/.test(lines[i]) && items.length) { items[items.length - 1] += '<br>' + lines[i].trim(); i++; }
        else break;
      }
      const tag = ordered ? 'ol' : 'ul';
      out.push(`<${tag}>` + items.map((it) => `<li>${inlineMd(it)}</li>`).join('') + `</${tag}>`);
      continue;
    }
    const para = [line];
    i++;
    while (i < lines.length && !isBlockStart2(lines[i])) { para.push(lines[i]); i++; }
    out.push(`<p>${para.map((p) => inlineMd(p)).join('<br>')}</p>`);
  }
  return out.join('\n');
}

/* ---------- 页面框架 ---------- */
function setHeader(eyebrow, title, actionsHtml = '') {
  const e = $('#pageEyebrow'), t = $('#pageTitle'), a = $('#pageActions');
  if (e) e.textContent = eyebrow;
  if (t) t.textContent = title;
  if (a) a.innerHTML = actionsHtml;
}
function setActiveNav(nav) {
  $$('.nav-item').forEach((el) => el.classList.toggle('active', el.dataset.nav === nav));
}
function closeNav() {
  $('#sidebar')?.classList.remove('open');
  $('#navOverlay')?.classList.remove('show');
}
function isCurrent(seq) { return seq === state.navSeq; }
function loadingHtml(text = '正在加载学习数据…') {
  return `<div class="loading"><span class="spinner"></span> ${esc(text)}</div>`;
}
function errorPanel(err) {
  return `<div class="card card-pad"><div class="empty"><div class="empty-mark">!</div>
    <div style="font-weight:600;color:var(--ink)">加载失败</div>
    <div style="margin-top:6px">${esc(err.message || err)}</div>
    <div style="margin-top:14px"><button class="btn primary sm" onclick="location.reload()">重新加载</button></div></div></div>`;
}
function updateSidebar() {
  const st = state.settings || {};
  const daysEl = $('#sideCountdown'), dateEl = $('#sideExamDate');
  const d = st.exam_date ? new Date(`${st.exam_date}T00:00:00`) : null;
  if (d && !Number.isNaN(d.getTime())) {
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const days = Math.round((d - today) / 86400000);
    if (daysEl) daysEl.textContent = days >= 0 ? String(days) : String(Math.abs(days));
    const label = $('.countdown-label');
    if (label) label.textContent = days >= 0 ? `距 ${st.exam_name || '2027 上半年考试'}` : '距考试已过去';
    if (dateEl) dateEl.textContent = `${fmtDateFull(st.exam_date)} · ${st.exam_date_note || ''}`;
  } else {
    if (daysEl) daysEl.textContent = '—';
    if (dateEl) dateEl.textContent = '未设置考试日期';
  }
}
async function refreshWrongBadge() {
  try {
    const s = await api('/api/wrong-book/stats');
    const el = $('#navWrongBadge');
    if (!el) return;
    if (s.due > 0) { el.hidden = false; el.textContent = String(s.due); }
    else el.hidden = true;
  } catch (e) { /* 忽略角标错误 */ }
}
function parseLocation() {
  const raw = location.hash.slice(1) || '/dashboard';
  const [pathPart, queryPart] = raw.split('?');
  const segs = pathPart.split('/').filter(Boolean);
  const query = {};
  new URLSearchParams(queryPart || '').forEach((v, k) => { query[k] = v; });
  return { segs, query };
}
function navigate(path) { location.hash = path; }

/* =========================================================
   路由
   ========================================================= */
async function resolveRoute() {
  const seq = ++state.navSeq;
  closeNav();
  closeModal(true);
  stopQuizTimer();
  const { segs, query } = parseLocation();
  const page = segs[0] || 'dashboard';
  state.currentPage = page;
  if (page !== 'knowledge') state.kpGroup = null;
  state.sessionFrom = page === 'session' ? (query.from || '') : '';
  const navMap = { dashboard: 'dashboard', papers: 'papers', questions: 'questions', wrong: 'wrong', knowledge: 'knowledge', documents: 'documents', ai: 'ai', plans: 'plans', history: 'history', settings: 'settings', session: 'papers' };
  setActiveNav(navMap[page] || 'dashboard');
  setHeader('备考概览', '加载中…', '');
  viewEl().innerHTML = loadingHtml();
  try {
    if (page === 'dashboard') await renderDashboard(seq);
    else if (page === 'papers') await renderPapers(seq, query);
    else if (page === 'questions') await renderQuestions(seq, query);
    else if (page === 'wrong') await renderWrong(seq, query);
    else if (page === 'knowledge') await renderKnowledge(seq, query);
    else if (page === 'documents') await renderDocuments(seq, query);
    else if (page === 'ai') await renderAiPage(seq, query);
    else if (page === 'plans') await renderPlans(seq);
    else if (page === 'history') await renderHistory(seq);
    else if (page === 'settings') await renderSettings(seq);
    else if (page === 'session') await renderSessionPage(Number(segs[1]), seq);
    else {
      setHeader('页面不存在', '未找到页面', '');
      viewEl().innerHTML = `<div class="card card-pad"><div class="empty"><div class="empty-mark">404</div>这个页面不存在。<div style="margin-top:12px"><a class="btn primary sm" href="#/dashboard">回到概览</a></div></div></div>`;
    }
  } catch (err) {
    if (seq === state.navSeq) viewEl().innerHTML = errorPanel(err);
  }
  refreshWrongBadge();
}

/* =========================================================
   1. 备考概览
   ========================================================= */
function dashboardTaskHtml(t, compact = false) {
  const isAuto = t.rule && t.rule.kind !== 'manual';
  const links = (t.links || []).filter((l) => l.kind !== 'detail');
  const showLinks = compact ? links.slice(0, 1) : links.slice(0, 2);
  const pg = t.progress || {};
  const pct = Math.min(100, Number(pg.percent) || 0);
  const badge = t.completed ? '已达标' : t.rule_status === 'blocked' ? '待补充条件' : (t.rule_label || '进行中');
  const badgeCls = t.completed ? 'green' : t.rule_status === 'blocked' ? 'orange' : 'gold';
  const reqs = (t.requirements || []).map((r) => `${r.met ? '✓' : r.blocked ? '⚠' : '○'} ${r.text}`).join(' · ');
  const meta = [t.type_label || '', t.chapter_name || '', t.estimated_minutes ? `预计 ${t.estimated_minutes} 分钟` : '', t.task_date ? fmtDateFull(t.task_date) : ''].filter(Boolean).map((x) => esc(x)).join(' · ');
  return `<div class="task-mini task-mini-rich ${t.completed ? 'done' : ''} ${t.rule_status === 'blocked' ? 'blocked' : ''}">
    <input type="checkbox" class="task-check" ${t.completed ? 'checked' : ''} ${isAuto ? 'disabled' : ''} data-action="toggle-task" data-task-id="${t.id}" data-completed="${t.completed ? '1' : '0'}" title="${isAuto ? '自动判定任务：达标后系统会自动勾选' : '手动确认任务'}" aria-label="完成任务">
    <div class="task-mini-body">
      <div class="task-mini-top"><span class="task-mini-title">${esc(t.title)}</span><span class="badge ${badgeCls}">${esc(badge)}</span></div>
      ${t.description ? `<div class="task-mini-desc">${esc(t.description)}</div>` : ''}
      <div class="task-mini-meta">${meta}</div>
      <div class="task-mini-progress"><div class="progress"><span style="width:${pct}%"></span></div><span class="tiny muted">${pg.met_count || 0}/${pg.requirement_count || 0} 条件 · ${Math.round(pct)}%</span></div>
      ${reqs ? `<div class="task-mini-req">${esc(reqs)}</div>` : ''}
      <div class="task-mini-actions">
        ${showLinks.map((l) => `<a class="btn ${l.kind === 'wrong_due' ? 'primary' : 'ghost'} sm" href="${esc(l.href)}">${esc(l.label)}</a>`).join('')}
        ${t.rule && ['test', 'combo'].includes(t.rule.kind) && t.test_info && t.test_info.can_start ? `<button class="btn primary sm" data-action="start-task-test" data-id="${t.id}">开始测试</button>` : ''}
        <button class="btn soft sm" data-action="open-task" data-id="${t.id}">查看详情 / 备注</button>
      </div>
    </div>
  </div>`;
}

async function renderDashboard(seq) {
  const dash = await api('/api/dashboard');
  if (!isCurrent(seq)) return;
  state.settings = dash.settings;
  updateSidebar();
  const s = dash.stats;
  const now = new Date();
  const hour = now.getHours();
  const greet = hour < 6 ? '夜深了' : hour < 11 ? '早上好' : hour < 14 ? '中午好' : hour < 18 ? '下午好' : '晚上好';
  const weekdays = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const dateLabel = `${now.getMonth() + 1} 月 ${now.getDate()} 日 · ${weekdays[now.getDay()]}`;
  const coverPct = s.questions_total ? Math.round(s.questions_covered * 100 / s.questions_total) : 0;
  const kpPct = s.knowledge_total ? Math.round(s.knowledge_mastered * 100 / s.knowledge_total) : 0;
  const planPct = s.active_plan_tasks_total ? Math.round(s.active_plan_tasks_done * 100 / s.active_plan_tasks_total) : 0;
  const cd = dash.countdown || {};

  setHeader('备考概览', `${greet}，稳步向前`, `<button class="btn soft sm" data-action="sync-import">同步资料</button><button class="btn primary sm" data-action="start-practice" data-count="15">随机练 15 题</button>`);

  const todayTasks = dash.today_tasks || [];
  const todayDone = todayTasks.filter((t) => t.completed).length;
  const todayAllDone = todayTasks.length > 0 && todayDone === todayTasks.length;
  const todayTasksHtml = todayTasks.length
    ? todayTasks.map((t) => dashboardTaskHtml(t)).join('')
    : `<div class="empty" style="padding:24px 10px">今日没有待办任务。<br><a href="#/plans" style="color:var(--teal);font-weight:600">去学习计划里添加一条</a>，或者直接开始一组练习。</div>`;
  const todayCelebrationHtml = todayAllDone
    ? `<div class="today-celebration" data-today-celebration="1">
        <div class="today-celebration-mark">✓</div>
        <div>
          <strong>今日任务已全部完成，太棒了！</strong>
          <div>${todayDone}/${todayTasks.length} 项任务全部达标。认真完成的每一天都算数，给自己一点掌声；只要保持这份节奏，考试也会越来越有把握。</div>
        </div>
      </div>`
    : '';

  const upcomingHtml = (dash.upcoming_tasks || []).length ? `
    <div class="card card-pad" style="margin-top:14px">
      <div class="section-title" style="margin:0 0 8px"><h2 style="font-size:16px">接下来要做的任务</h2><span class="sub">${dash.upcoming_tasks.length} 项</span></div>
      ${dash.upcoming_tasks.map((t) => dashboardTaskHtml(t, true)).join('')}
      <div style="margin-top:8px"><a class="btn soft sm" href="#/plans">查看完整学习计划（共 ${s.active_plan_tasks_total} 个任务）</a></div>
    </div>` : '';

  const overdueHtml = (dash.overdue_tasks || []).length ? `
    <div class="card card-pad" style="margin-top:14px;border-color:#e7c5b6;background:#fffaf5">
      <div class="section-title" style="margin:0 0 8px"><h2 style="font-size:16px;color:var(--terracotta)">待补的逾期任务</h2><span class="sub">${dash.overdue_tasks.length} 项</span></div>
      ${dash.overdue_tasks.slice(0, 5).map((t) => dashboardTaskHtml(t, true)).join('')}
      <div style="margin-top:8px"><a class="btn soft sm" href="#/plans">查看全部计划任务</a></div>
    </div>` : '';

  const maxAttempts = Math.max(1, ...s.activity.map((a) => a.attempts));
  const activityHtml = s.activity.map((a) => {
    const h = a.attempts ? Math.max(4, Math.round(a.attempts / maxAttempts * 52)) : 3;
    return `<div class="activity-col" title="${a.date}：${a.attempts} 次作答，答对 ${a.correct} 次">
      <div class="activity-bar-wrap"><div class="activity-bar ${a.attempts ? '' : 'zero'}" style="height:${h}px"></div></div>
      <div class="activity-label">${a.date.slice(5)}</div></div>`;
  }).join('');

  const chaptersHtml = s.chapters.map((ch) => {
    const pClass = ch.priority === 'P0' ? 'p-0' : ch.priority === 'P1' ? 'p-1' : 'p-2';
    return `<div class="chapter-card">
      <div class="chapter-head">
        <div class="chapter-name">${esc(ch.name)}</div>
        <span class="badge ${pClass}">${esc(ch.priority)}</span>
      </div>
      <div class="chapter-meta"><span>${ch.question_count} 题 · ${ch.knowledge_count} 知识点</span><span class="${accuracyClass(ch.accuracy)}">${ch.accuracy === null ? '尚未练习' : `正确率 ${ch.accuracy}%`}</span></div>
      <div><div class="progress"><span style="width:${Math.min(100, ch.mastery_pct || 0)}%"></span></div></div>
      <div class="chapter-meta"><span>知识点掌握 ${ch.knowledge_mastered}/${ch.knowledge_count}</span><span>${ch.wrong_count ? `错题 ${ch.wrong_count}` : '错题 0'}</span></div>
      <div class="chapter-actions">
        <button class="btn soft sm" data-action="start-practice" data-count="15" data-chapter-id="${ch.id}">练习本章</button>
        <a class="btn ghost sm" href="#/knowledge?chapter=${ch.id}">看知识点</a>
      </div>
    </div>`;
  }).join('');

  const recentHtml = (dash.recent_attempts || []).length
    ? dash.recent_attempts.map((a) => `
      <div class="recent-item"><span class="recent-dot ${a.is_correct ? '' : 'wrong'}"></span>
        <div style="flex:1;min-width:0"><div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.stem)}</div>
        <div class="tiny muted">${esc(a.chapter_name || '未分类')} · ${fmtDateTime(a.answered_at)}</div></div>
        <span class="badge ${a.is_correct ? 'green' : 'red'}">${a.is_correct ? '对' : '错'}</span></div>`).join('')
    : '<div class="muted small" style="padding:10px 0">还没有作答记录，完成第一次练习后会显示在这里。</div>';

  viewEl().innerHTML = `
    <div class="hero">
      <div>
        <div class="hero-kicker">${esc(dateLabel)} · ${esc(state.settings?.exam_name || '软件设计师')}</div>
        <h2>${esc(state.settings?.exam_name || '2027 上半年软件设计师')} · 稳步向前</h2>
        <p>把今天的一小步走稳：先完成今日任务，再用一组练习巩固；错题按时复习，比盲目刷题更重要。</p>
        <div class="hero-actions">
          <button class="btn gold" data-action="start-practice" data-count="15">开始 15 题随机练习</button>
          <a class="btn" href="#/plans">查看学习计划</a>
          ${dash.due_wrong_count ? `<a class="btn" href="#/wrong?tab=due">复习到期错题（${dash.due_wrong_count}）</a>` : ''}
        </div>
      </div>
      <div class="hero-countdown">
        <div class="num">${cd.days_left === null || cd.days_left === undefined ? '—' : (cd.days_left >= 0 ? cd.days_left : Math.abs(cd.days_left))}</div>
        <div class="unit">${cd.days_left !== null && cd.days_left !== undefined && cd.days_left < 0 ? '天前已考' : '天后考试'}</div>
        <div class="exam">${esc(fmtDateFull(dash.settings.exam_date))} · ${esc(dash.settings.exam_date_note || '')}</div>
      </div>
    </div>
    <div class="kpi-grid">
      <div class="kpi"><div class="kpi-label">题库总量</div><div class="kpi-value">${s.questions_total}<small>题</small></div><div class="kpi-sub">已练 ${s.questions_covered} 题 · 覆盖 ${coverPct}%</div></div>
      <div class="kpi orange"><div class="kpi-label">累计正确率</div><div class="kpi-value">${s.overall_accuracy === null ? '—' : s.overall_accuracy}<small>%</small></div><div class="kpi-sub">作答 ${s.attempts_total} 次 · 正确 ${s.correct_total} 次</div></div>
      <div class="kpi gold"><div class="kpi-label">待复习错题</div><div class="kpi-value">${s.wrong.due}<small>题到期</small></div><div class="kpi-sub">错题本 ${s.wrong.total} 题 · 已掌握 ${s.wrong.mastered} 题</div></div>
      <div class="kpi violet"><div class="kpi-label">知识点掌握</div><div class="kpi-value">${s.knowledge_mastered}<small>/ ${s.knowledge_total}</small></div><div class="kpi-sub">学习中 ${s.knowledge_learning} · 掌握率 ${kpPct}%</div></div>
    </div>
    <div class="dash-grid">
      <div>
        <div class="card card-pad">
          <div class="section-title" style="margin:0 0 6px"><h2>今日任务</h2><span class="sub">${todayISO()} · 完成 ${todayDone}/${todayTasks.length}${todayAllDone ? ' · 全部完成' : ''}</span></div>
          ${todayCelebrationHtml}
          ${todayTasksHtml}
          <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <div class="progress" style="flex:1;min-width:120px"><span style="width:${planPct}%"></span></div>
            <span class="small muted">全计划已完成 ${s.active_plan_tasks_done}/${s.active_plan_tasks_total}（${planPct}%）</span>
            <a class="btn ghost sm" href="#/plans">查看全部任务</a>
          </div>
        </div>
        ${overdueHtml}
        ${upcomingHtml}
      </div>
      <div>
        <div class="card card-pad">
          <div class="section-title" style="margin:0 0 4px"><h2>近 14 天学习</h2><span class="sub">连续打卡 ${s.streak_days} 天</span></div>
          <div class="activity-bars">${activityHtml}</div>
          <div class="activity-summary"><span>累计作答 <b>${s.attempts_total}</b> 次</span><span>做对 <b>${s.correct_total}</b> 次</span><span>错题到期 <b>${s.wrong.due}</b> 题</span></div>
        </div>
        <div class="card card-pad" style="margin-top:14px">
          <div class="section-title" style="margin:0 0 2px"><h2 style="font-size:16px">最近作答</h2><a class="chip" href="#/history">全部记录</a></div>
          ${recentHtml}
        </div>
      </div>
    </div>
    <div class="section-title"><h2>章节掌握情况</h2><span class="sub">按优先级练习，薄弱章节优先</span></div>
    <div class="chapter-grid">${chaptersHtml}</div>
  `;
}

/* =========================================================
   3. 套卷测验
   ========================================================= */
async function renderPapers(seq, query) {
  const activeType = query.type || '';
  const data = await api('/api/papers' + qs(activeType ? { paper_type: activeType } : {}));
  if (!isCurrent(seq)) return;
  setHeader('套卷测验', '套卷与专项测试', `<button class="btn soft sm" data-action="sync-import">同步资料</button>`);
  const tabs = `<a class="tab ${activeType === '' ? 'active' : ''}" href="#/papers">全部</a>` +
    Object.entries({ daily: '日测', weekly: '周测', mock: '摸底测试', past_exam: '真题精选' })
      .map(([k, v]) => `<a class="tab ${activeType === k ? 'active' : ''}" href="#/papers?type=${k}">${v}</a>`).join('');
  const cards = data.items.map((p) => {
    const kindLabel = PAPER_TYPE_LABEL[p.paper_type] || p.paper_type;
    const badgeCls = { daily: 'teal', weekly: 'gold', mock: 'orange', past_exam: 'violet' }[p.paper_type] || 'gray';
    const inProgress = p.in_progress_session_id;
    const stats = [];
    stats.push(`<span><b>${p.question_count}</b> 题</span>`);
    stats.push(`<span>总分 <b>${fmtScore(p.total_score)}</b></span>`);
    if (p.default_minutes) stats.push(`<span>建议 <b>${p.default_minutes}</b> 分钟</span>`);
    if (p.completed_count) stats.push(`<span>已做 <b>${p.completed_count}</b> 次</span>`);
    if (p.last_accuracy !== null && p.last_accuracy !== undefined) stats.push(`<span>最近正确率 <b class="${accuracyClass(p.last_accuracy)}">${p.last_accuracy}%</b></span>`);
    if (p.best_score !== null && p.best_score !== undefined) stats.push(`<span>最高 <b>${fmtScore(p.best_score)}</b> 分</span>`);
    return `<div class="card paper-card" data-paper-id="${p.id}">
      <div class="paper-top">
        <span class="badge ${badgeCls}">${kindLabel}</span>
        <div class="btn-row">${p.chapter_name ? `<span class="badge">${esc(p.chapter_name)}</span>` : ''}${inProgress ? '<span class="badge orange">进行中</span>' : ''}</div>
      </div>
      <div class="paper-title">${esc(p.title)}</div>
      <div class="paper-stats">${stats.join('')}</div>
      <div class="paper-foot">
        <div class="btn-row">
          ${inProgress ? `<a class="btn primary sm" href="#/session/${inProgress}">继续答题</a><button class="btn soft sm" data-action="start-paper" data-id="${p.id}">重新开始</button>` : `<button class="btn primary sm" data-action="start-paper" data-id="${p.id}">开始答题</button>`}
        </div>
        ${p.last_session_id ? `<a class="btn ghost sm" href="#/session/${p.last_session_id}">上次结果</a>` : ''}
      </div>
    </div>`;
  }).join('');
  viewEl().innerHTML = `
    <div class="tabs">${tabs}</div>
    ${data.items.length ? `<div class="paper-grid">${cards}</div>` : `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>这个分类下还没有套卷。</div></div>`}
    <p class="small muted" style="margin-top:14px">做完套卷提交后会自动判分；错题会自动进入错题本，按复习节奏推进。</p>`;
  if (query.paper) {
    const target = viewEl().querySelector(`.paper-card[data-paper-id="${Number(query.paper)}"]`);
    if (target) {
      target.classList.add('paper-focus');
      requestAnimationFrame(() => target.scrollIntoView({ behavior: 'smooth', block: 'center' }));
    }
  }
}

'use strict';

/* =========================================================
   AI 答疑：对话页面、上下文入口与设置
   ========================================================= */

state.ai = { conversations: [], active: null, sending: false, error: '', pendingPrompt: '', streamingText: '', streamingReasoning: '', stage: '' };
state.aiDock = { open: false, active: null, loading: false, sending: false, error: '', draft: '', quote: '', streamingText: '', streamingReasoning: '', stage: '' };
let aiSelText = '';
let aiDockBound = false;
const AI_DOCK_STORAGE_KEY = 'study.ai.dockConv';
const AI_DOCK_SIZE_KEY = 'study.ai.dockSize';
const AI_DOCK_POS_KEY = 'study.ai.dockPos';
const AI_DOCK_DEFAULT_SIZE = { width: 410, height: 620 };
let aiDockResize = null;
let aiDockMove = null;

async function streamAiSse(url, payload, onEvent) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Accept': 'text/event-stream' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    let message = `请求失败（${res.status}）`;
    try {
      const data = await res.json();
      message = data.error || data.message || message;
    } catch (e) { /* 使用 HTTP 状态作为错误信息 */ }
    throw new Error(message);
  }
  if (!res.body) throw new Error('当前浏览器不支持流式响应');
  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  const dispatch = (block) => {
    let event = 'message';
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith('event:')) event = line.slice(6).trim();
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
    }
    if (!dataLines.length) return;
    let data;
    try { data = JSON.parse(dataLines.join('\n')); }
    catch (e) { data = { content: dataLines.join('\n') }; }
    onEvent(event, data);
  };
  const boundary = /\r?\n\r?\n/;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let match;
    while ((match = boundary.exec(buffer))) {
      const block = buffer.slice(0, match.index);
      buffer = buffer.slice(match.index + match[0].length);
      dispatch(block);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) dispatch(buffer);
}

function anchorAiStreaming(root, pending) {
  /* 只在新回答第一次出现文本时把视口定位到回答开头，之后不跟随增长，避免和用户抢滚动条。 */
  if (!root || !pending || pending.dataset.scrollAnchored) return;
  const rootRect = root.getBoundingClientRect();
  const pendingRect = pending.getBoundingClientRect();
  if (!rootRect.height && !rootRect.width) return;
  pending.dataset.scrollAnchored = '1';
  const target = root.scrollTop + pendingRect.top - rootRect.top - 8;
  root.scrollTop = Math.max(0, target);
}

function renderAiThinking(reasoning, open = false) {
  const text = reasoning || '';
  if (!text) return '';
  return `<details class="ai-thinking"${open ? ' open' : ''}><summary>思考过程</summary><div class="ai-thinking-body">${esc(text)}</div></details>`;
}

/* ---------- 流式渲染：尾部追加 + 节流 ----------
   流式事件可能非常密集（数千个 delta）。每个根容器（整页 #aiMessages / 小窗 #aiDockMessages）
   在 WeakMap 中维护一份渲染状态：
   - 正文：已闭合的 Markdown 块（顶层空行边界，且不在 ``` 围栏与 $$ / \[ 块级公式内）
     用 mdToHtml 渲染一次后追加到 .ai-stream-frozen，此后永不重建；
     尚未闭合的尾部只写入专属尾节点 .ai-stream-tail（每批仅更新这一个节点）。
   - 思考：创建可折叠 <details class="ai-thinking"> 后向专属文本节点追加增量，不重置 open 状态。
   - 视口：沿用 anchorAiStreaming，只在首段正文出现时锚定一次回答开头，之后不再改 scrollTop。
   - DOM 写入以 AI_STREAM_THROTTLE_MS 为窗口合并（leading + trailing），done/error 时同步 flush 剩余文本，
     最终排版由调用方在 done 后用 renderAiLayout/renderAiDock 全量重绘（保留滚动位置）。 */
const AI_STREAM_THROTTLE_MS = 50;
const aiStreamStates = new WeakMap();

function aiStreamNow() {
  return (typeof performance !== 'undefined' && typeof performance.now === 'function') ? performance.now() : Date.now();
}

function aiStreamTypingHtml() {
  return '<div class="ai-typing" aria-label="正在生成回答"><span></span><span></span><span></span></div>';
}

/* 返回 text 中最后一个可安全“冻结”的块边界（位于 [from, text.length]）。
   安全边界 = 顶层（不在 ``` 围栏与 $$ / \[ 块级公式内）的空行之后。
   from 必须是上一次返回的边界（或 0），因此从 from 开始扫描时围栏/公式状态必然是干净的。 */
function aiStreamFreezeBoundary(text, from = 0) {
  const len = text.length;
  if (!text || from >= len) return from;
  let inFence = false;
  let inMath = false;
  let boundary = from;
  let i = from;
  while (i <= len) {
    const nl = text.indexOf('\n', i);
    const lineEnd = nl === -1 ? len : nl;
    const trimmed = text.slice(i, lineEnd).trim();
    if (inFence) {
      if (/^```/.test(trimmed)) inFence = false;
    } else if (inMath) {
      if (trimmed.endsWith('$$') || trimmed.endsWith('\\]')) inMath = false;
    } else if (/^```/.test(trimmed)) {
      inFence = true;
    } else if (/^\$\$/.test(trimmed)) {
      if (!/^\$\$[\s\S]*\$\$\s*$/.test(trimmed)) inMath = true;
    } else if (/^\\\[/.test(trimmed)) {
      if (!/^\\\[[\s\S]*?\\\]\s*$/.test(trimmed)) inMath = true;
    }
    if (nl === -1) break;
    i = nl + 1;
    if (!inFence && !inMath && trimmed === '' && text.slice(boundary, i).trim() !== '') boundary = i;
  }
  return boundary;
}

function aiStreamState(root) {
  let st = aiStreamStates.get(root);
  if (!st) {
    st = {
      text: '', stage: '', reasoning: '',
      renderedText: '', renderedReasoning: '',
      frozenLen: 0, tailText: '',
      box: null, frozenEl: null, tailEl: null,
      timer: 0, lastFlush: -Infinity,
    };
    aiStreamStates.set(root, st);
  }
  return st;
}

function aiStreamClearTimer(st) {
  if (st.timer) { clearTimeout(st.timer); st.timer = 0; }
}

function aiStreamRenderThinking(body, bubble, st, reasoning) {
  let thinking = body.querySelector('.ai-thinking');
  if (!reasoning) {
    if (thinking) thinking.remove();
    st.renderedReasoning = '';
    return;
  }
  if (!thinking) {
    thinking = document.createElement('details');
    thinking.className = 'ai-thinking';
    thinking.open = true;
    thinking.innerHTML = '<summary>思考过程</summary><div class="ai-thinking-body"></div>';
    if (bubble && bubble.parentNode === body) body.insertBefore(thinking, bubble);
    else body.appendChild(thinking);
  }
  const thinkingBody = thinking.querySelector('.ai-thinking-body');
  if (!thinkingBody || reasoning === st.renderedReasoning) return;
  if (st.renderedReasoning && reasoning.startsWith(st.renderedReasoning)) {
    /* 仅向专属文本节点追加增量；用户手动折叠（open=false）不会被重置 */
    thinkingBody.appendChild(document.createTextNode(reasoning.slice(st.renderedReasoning.length)));
  } else if (thinkingBody.textContent !== reasoning) {
    thinkingBody.textContent = reasoning;
  }
  st.renderedReasoning = reasoning;
}

function aiStreamRenderBubble(bubble, st, text) {
  if (!text) {
    if (bubble.dataset.aiStreamMode !== 'typing') {
      bubble.innerHTML = aiStreamTypingHtml();
      bubble.dataset.aiStreamMode = 'typing';
    }
    st.box = null; st.frozenEl = null; st.tailEl = null;
    st.renderedText = ''; st.frozenLen = 0; st.tailText = '';
    return;
  }
  const box = bubble.querySelector('.ai-stream-text[data-ai-stream="1"]');
  if (!box || st.box !== box) {
    /* 首次进入正文或流式 DOM 被整体替换：只创建/接管流式容器，不重建整段消息气泡 */
    let target = box;
    if (!target) {
      bubble.innerHTML = '';
      target = document.createElement('div');
      target.className = 'ai-stream-text md';
      target.dataset.aiStream = '1';
      target.innerHTML = '<div class="ai-stream-frozen"></div><div class="ai-stream-tail"></div>';
      bubble.appendChild(target);
    }
    bubble.dataset.aiStreamMode = 'text';
    st.box = target;
    st.frozenEl = target.querySelector('.ai-stream-frozen');
    st.tailEl = target.querySelector('.ai-stream-tail');
    if (st.frozenEl) st.frozenEl.innerHTML = '';
    if (st.tailEl) st.tailEl.innerHTML = '';
    st.renderedText = '';
    st.frozenLen = 0;
    st.tailText = '';
  }
  if (text === st.renderedText || !st.frozenEl || !st.tailEl) return;
  if (!st.renderedText || !text.startsWith(st.renderedText)) {
    /* reset / 文本缩短：只清空流式容器自身的两块区域，从当前文本重新增量渲染 */
    st.frozenEl.innerHTML = '';
    st.tailEl.innerHTML = '';
    st.frozenLen = 0;
    st.tailText = '';
  }
  st.renderedText = text;
  const boundary = aiStreamFreezeBoundary(text, st.frozenLen);
  if (boundary > st.frozenLen) {
    /* 只解析并追加新闭合的块，已冻结的 DOM 节点保持不动 */
    st.frozenEl.insertAdjacentHTML('beforeend', mdToHtml(text.slice(st.frozenLen, boundary)));
    st.frozenLen = boundary;
  }
  const tailText = text.slice(st.frozenLen);
  if (tailText !== st.tailText) {
    if (tailText) st.tailEl.innerHTML = mdToHtml(tailText);
    else st.tailEl.textContent = '';
    st.tailText = tailText;
  }
}

function aiStreamApply(root, st) {
  if (!root || !root.isConnected) {
    st.box = null; st.frozenEl = null; st.tailEl = null;
    return false;
  }
  const pending = root.querySelector('.ai-msg.streaming');
  if (!pending) return false;
  st.lastFlush = aiStreamNow();
  const text = st.text;
  const reasoning = st.reasoning;
  const stage = st.stage;
  const meta = pending.querySelector('.ai-msg-meta');
  if (meta) {
    const label = 'AI 答疑 · ' + (stage || (text ? '正在生成回答' : '正在思考'));
    if (meta.textContent !== label) meta.textContent = label;
  }
  const body = pending.querySelector('.ai-msg-body');
  const bubble = pending.querySelector('.ai-bubble');
  if (body) aiStreamRenderThinking(body, bubble, st, reasoning);
  if (bubble) aiStreamRenderBubble(bubble, st, text);
  if (text) anchorAiStreaming(root, pending);
  return true;
}

function aiStreamFlush(root, st) {
  aiStreamClearTimer(st);
  aiStreamApply(root, st);
}

function aiStreamSchedule(root, st) {
  if (st.timer) return;
  const wait = AI_STREAM_THROTTLE_MS - (aiStreamNow() - st.lastFlush);
  if (wait <= 0) {
    aiStreamFlush(root, st);
    return;
  }
  st.timer = setTimeout(() => {
    st.timer = 0;
    aiStreamFlush(root, st);
  }, Math.max(1, Math.ceil(wait)));
}

function updateAiStreaming(rootSelector, text, stage, reasoning) {
  const root = document.querySelector(rootSelector);
  if (!root) return;
  const pending = root.querySelector('.ai-msg.streaming');
  if (!pending) return;
  const st = aiStreamState(root);
  st.text = text || '';
  st.stage = stage || '';
  st.reasoning = reasoning || '';
  aiStreamSchedule(root, st);
}

/* done / error：同步渲染最后一批文本并清理状态与定时器 */
function finishAiStreaming(rootSelector) {
  const root = document.querySelector(rootSelector);
  if (!root) return;
  const st = aiStreamStates.get(root);
  if (!st) return;
  aiStreamFlush(root, st);
  st.box = null; st.frozenEl = null; st.tailEl = null;
  aiStreamStates.delete(root);
}

/* 新建对话 / 切换路由 / 关闭小窗：取消待执行的合批定时器并清理状态 */
function dropAiStreaming(rootSelector) {
  const root = document.querySelector(rootSelector);
  if (!root) return;
  const st = aiStreamStates.get(root);
  if (st) {
    aiStreamClearTimer(st);
    st.box = null; st.frozenEl = null; st.tailEl = null;
  }
  aiStreamStates.delete(root);
}

function aiContextTypeLabel(type) {
  return { knowledge: '知识点', question: '题目', wrong: '错题', document: '学习资料', none: '通用' }[type] || '通用';
}
function aiSuggestions(type) {
  if (type === 'knowledge') {
    return [
      '请用通俗的话解释这个知识点',
      '这个知识点常考什么？有哪些易错点？',
      '给我一个具体例子帮助理解',
      '帮我梳理这个知识点的记忆要点',
    ];
  }
  if (type === 'wrong') {
    return [
      '为什么正确答案是它？请一步步分析',
      '我可能错在哪里？请指出我的理解误区',
      '这道题考查什么知识点？出题人怎么设置干扰项？',
      '给我一道类似题并附上答案与解析',
    ];
  }
  if (type === 'question') {
    return [
      '这道题的解题思路是什么？',
      '为什么正确答案是它？请逐个分析选项',
      '这道题考查什么知识点？有什么易错点？',
      '给我出一道类似的练习题并讲解',
    ];
  }
  return [
    '帮我梳理今天的学习重点',
    '软件设计师下午题怎么复习？',
    '如何制定本周的复习计划？',
    '解释一下 PV 操作和信号量',
  ];
}
function aiPlaceholder(type) {
  if (type === 'knowledge') return '针对这个知识点继续追问……';
  if (type === 'wrong') return '这道错题哪里没弄懂？直接问问 AI……';
  if (type === 'question') return '这道题的思路或选项有疑问？直接问……';
  return '输入你的问题，例如某个概念、某道题或复习安排……';
}

function renderAiSources(sources) {
  if (!Array.isArray(sources) || !sources.length) return '';
  const items = sources.filter((s) => s && s.type && s.id).map((s, i) => {
    const label = aiContextTypeLabel(s.type);
    return `<button type="button" class="ai-source" data-ai-source-type="${esc(s.type)}" data-ai-source-id="${esc(s.id)}" title="${esc(s.title || '')}">
      <span class="ai-source-idx">${esc(s.index || i + 1)}</span>
      <span class="ai-source-body">
        <span class="ai-source-title">${esc(s.title || '未命名资料')}</span>
        <span class="ai-source-meta">${esc(label)} · ${esc(s.chapter || '未分类')}</span>
      </span>
      <span class="ai-source-arrow" aria-hidden="true">↗</span>
    </button>`;
  }).join('');
  if (!items) return '';
  return `<div class="ai-sources" aria-label="参考来源">
    <div class="ai-sources-head"><span>参考来源</span><span class="tiny muted">${sources.length} 条 · 点击查看原文</span></div>
    <div class="ai-source-list">${items}</div>
  </div>`;
}

function renderAiMessage(m) {
  const isUser = m.role === 'user';
  const roleLabel = isUser ? '你' : 'AI 答疑';
  const content = isUser
    ? `<div class="ai-user-text">${esc(m.content)}</div>`
    : mdToHtml(m.content || '');
  const thinkingHtml = !isUser ? renderAiThinking(m.reasoning, false) : '';
  const sourcesHtml = !isUser ? renderAiSources(m.sources) : '';
  return `<div class="ai-msg ${isUser ? 'user' : 'assistant'}">
    <div class="ai-avatar">${isUser ? '你' : 'AI'}</div>
    <div class="ai-msg-body">
      <div class="ai-msg-meta">${roleLabel} · ${esc(fmtDateTime(m.created_at))}</div>
      ${thinkingHtml}
      <div class="ai-bubble ${isUser ? '' : 'md'}">${content}</div>
      ${sourcesHtml}
    </div>
  </div>`;
}

function renderAiWelcome() {
  const cards = aiSuggestions('none').map((s) =>
    `<button type="button" class="ai-suggestion" data-ai-prompt="${esc(s)}">${esc(s)}</button>`).join('');
  return `<div class="ai-welcome">
    <div class="ai-welcome-mark">答</div>
    <h2>有疑问，随时问 AI</h2>
    <p>关于软考知识点、题目解析或错题思路，都可以直接提问。也可以从知识点正文、题库题目、答题结果或错题卡片点击“问 AI”，系统会自动带上对应上下文。</p>
    <div class="ai-suggestion-grid">${cards}</div>
    <div class="ai-welcome-tip">提示：AI 回答仅作学习辅助，请结合教程、参考答案与官方大纲核对；对话只保存在本机数据库。</div>
  </div>`;
}

function renderAiContextBlock(active) {
  if (!active || !active.context_type || active.context_type === 'none' || !active.context_label) return '';
  return `<details class="ai-context">
    <summary>
      <span class="badge teal">已带入上下文</span>
      <span class="ai-context-label">${esc(active.context_label)}</span>
      <span class="tiny muted">点击展开原文</span>
    </summary>
    <div class="ai-context-body">
      <pre class="ai-context-pre">${esc(active.context_snapshot || '（无上下文快照）')}</pre>
    </div>
  </details>`;
}

function renderAiMessages(active) {
  const msgs = (active && active.messages) || [];
  if (!active) return renderAiWelcome();
  if (!msgs.length) {
    return `<div class="ai-empty-chat">
      <div class="ai-welcome-mark">AI</div>
      <h3>已带入上下文，开始提问吧</h3>
      <p>${esc(active.context_label || '随时提问')}</p>
      <p class="tiny muted">可以直接输入你的疑问，也可以点击下方快捷问题。</p>
    </div>`;
  }
  const streaming = state.ai.streamingText || '';
  const reasoning = state.ai.streamingReasoning || '';
  const streamingLabel = state.ai.stage || (streaming ? '正在生成回答' : '正在思考');
  return msgs.map(renderAiMessage).join('') + (state.ai.sending ? `<div class="ai-msg assistant streaming">
    <div class="ai-avatar">AI</div>
    <div class="ai-msg-body">
      <div class="ai-msg-meta">AI 答疑 · ${esc(streamingLabel)}</div>
      ${renderAiThinking(reasoning, true)}
      <div class="ai-bubble md">${streaming ? `<div class="ai-stream-text md">${mdToHtml(streaming)}</div>` : '<div class="ai-typing" aria-label="正在生成回答"><span></span><span></span><span></span></div>'}</div>
    </div>
  </div>` : '');
}

function renderAiComposer(active) {
  const type = active && active.context_type ? active.context_type : 'none';
  const chips = aiSuggestions(type).map((s) =>
    `<button type="button" class="ai-suggestion sm" data-ai-prompt="${esc(s)}">${esc(s)}</button>`).join('');
  const disabled = state.ai.sending ? 'disabled' : '';
  const errorHtml = state.ai.error ? `<div class="ai-error">${esc(state.ai.error)}<span class="tiny"> · 你的上一条提问已保留，可以继续追问或稍后重发。</span></div>` : '';
  return `<div class="ai-composer-wrap">
    ${errorHtml}
    <div class="ai-suggestions">${chips}</div>
    <form id="ai-form" class="ai-composer">
      <textarea id="aiInput" class="ai-input" rows="2" placeholder="${esc(aiPlaceholder(type))}" ${disabled}></textarea>
      <button type="submit" class="btn primary ai-send" id="aiSendBtn" ${disabled}>${state.ai.sending ? '回答中…' : '发送'}</button>
    </form>
    <div class="ai-composer-foot"><span>Enter 发送 · Shift+Enter 换行</span><span>回答由 AI 生成，请结合教程核对</span></div>
  </div>`;
}

function renderAiLayout(seq, opts = {}) {
  const active = state.ai.active;
  const convs = state.ai.conversations || [];
  const settings = state.settings || {};
  const convHtml = convs.length ? convs.map((c) => `
    <div class="ai-conv-item ${active && active.id === c.id ? 'active' : ''}">
      <a class="ai-conv-link" href="#/ai?c=${c.id}">
        <div class="ai-conv-name">${esc(c.title || '新对话')}</div>
        <div class="ai-conv-meta">${esc(fmtDateTime(c.updated_at))}${c.context_type && c.context_type !== 'none' ? ` · ${esc(aiContextTypeLabel(c.context_type))}` : ''}</div>
        ${c.last_message ? `<div class="ai-conv-preview">${esc(c.last_message)}</div>` : ''}
      </a>
      <button type="button" class="ai-conv-del" data-action="ai-delete-conv" data-id="${c.id}" aria-label="删除对话" title="删除对话">×</button>
    </div>`).join('') : `<div class="ai-empty-hist">还没有历史对话<br><span class="tiny muted">点击“新对话”开始提问</span></div>`;
  const notice = settings.ai_configured === false ? `<div class="ai-notice">
      <span>尚未完成 AI 配置：请先到设置页填写服务地址、模型与密钥。</span>
      <a class="btn soft sm" href="#/settings">去设置</a>
    </div>` : '';
  const title = active ? (active.title || '新对话') : '新对话';
  const sub = active && active.context_type && active.context_type !== 'none'
    ? `已带入${aiContextTypeLabel(active.context_type)}上下文 · 可继续追问`
    : '通用答疑 · 可针对知识点、错题与题目提问';
  const prevMsgBox = opts.preserveScroll ? $('#aiMessages') : null;
  const prevScrollTop = prevMsgBox ? prevMsgBox.scrollTop : null;
  viewEl().innerHTML = `<div class="ai-layout">
    <aside class="card ai-history" aria-label="历史对话">
      <div class="ai-history-head">
        <div>
          <div class="ai-history-title">历史对话</div>
          <div class="tiny muted">${convs.length} 个会话</div>
        </div>
        <button type="button" class="btn soft sm" data-action="ai-new">＋ 新对话</button>
      </div>
      <div class="ai-conv-list">${convHtml}</div>
    </aside>
    <section class="card ai-chat">
      <div class="ai-chat-head">
        <div style="min-width:0;flex:1">
          <div class="ai-chat-title">${esc(title)}</div>
          <div class="ai-chat-sub">${esc(sub)}</div>
        </div>
        ${active ? `<button type="button" class="btn danger xs" data-action="ai-delete-conv" data-id="${active.id}">删除对话</button>` : ''}
      </div>
      ${notice}
      ${renderAiContextBlock(active)}
      <div class="ai-messages" id="aiMessages">${renderAiMessages(active)}</div>
      ${renderAiComposer(active)}
    </section>
  </div>`;
  const msgBox = $('#aiMessages');
  if (msgBox) msgBox.scrollTop = prevScrollTop !== null ? prevScrollTop : msgBox.scrollHeight;
  if (opts.focusInput) {
    const input = $('#aiInput');
    if (input && !input.disabled) { input.focus(); input.setSelectionRange(input.value.length, input.value.length); }
  }
}

async function renderAiPage(seq, query) {
  setHeader('AI 答疑', '随时提问 · 围绕知识点与错题', `<button class="btn soft sm" data-action="ai-new">＋ 新对话</button>`);
  const [convData, settings] = await Promise.all([api('/api/ai/conversations'), api('/api/settings')]);
  if (!isCurrent(seq)) return;
  state.settings = settings;
  state.ai.conversations = convData.items || [];
  let active = null;
  const cid = Number(query.c);
  if (cid) {
    try {
      active = await api(`/api/ai/conversations/${cid}`);
    } catch (err) {
      if (!isCurrent(seq)) return;
      toast(err.message, 'error');
      history.replaceState(null, '', '#/ai');
    }
  } else if (query.context) {
    try {
      active = await api('/api/ai/conversations', {
        method: 'POST',
        body: { context_type: query.context, context_ref: Number(query.ref) },
      });
      history.replaceState(null, '', `#/ai?c=${active.id}`);
      state.ai.conversations = (await api('/api/ai/conversations')).items || [];
    } catch (err) {
      if (!isCurrent(seq)) return;
      toast(err.message, 'error');
      history.replaceState(null, '', '#/ai');
    }
  }
  if (!isCurrent(seq)) return;
  state.ai.active = active;
  state.ai.error = '';
  if (!state.ai.sending) {
    dropAiStreaming('#aiMessages');
    state.ai.streamingText = '';
    state.ai.streamingReasoning = '';
    state.ai.stage = '';
  }
  const pending = state.ai.pendingPrompt;
  state.ai.pendingPrompt = '';
  renderAiLayout(seq, { focusInput: !!pending });
  if (active && pending) {
    const input = $('#aiInput');
    if (input) {
      input.value = pending;
      await sendAiMessage();
    }
  }
}

async function sendAiMessage() {
  if (state.ai.sending) return;
  const input = $('#aiInput');
  if (!input) return;
  const content = input.value.trim();
  if (!content) {
    toast('请输入你的问题', 'warn');
    input.focus();
    return;
  }
  state.ai.sending = true;
  state.ai.error = '';
  state.ai.streamingText = '';
  state.ai.streamingReasoning = '';
  state.ai.stage = '';
  dropAiStreaming('#aiMessages');
  try {
    let active = state.ai.active;
    if (!active) {
      active = await api('/api/ai/conversations', { method: 'POST', body: { context_type: 'none' } });
      state.ai.active = active;
      history.replaceState(null, '', `#/ai?c=${active.id}`);
      state.ai.conversations = (await api('/api/ai/conversations')).items || [];
    }
    active.messages = active.messages || [];
    active.messages.push({ id: 'pending-user', role: 'user', content, created_at: new Date().toISOString() });
    input.value = '';
    if (state.currentPage === 'ai') renderAiLayout(state.navSeq);
    let gotDone = false;
    await streamAiSse(`/api/ai/conversations/${active.id}/messages/stream`, { content }, (event, data) => {
      if (event === 'stage') {
        state.ai.stage = data.text || '';
        updateAiStreaming('#aiMessages', state.ai.streamingText, state.ai.stage || '正在生成回答', state.ai.streamingReasoning);
      } else if (event === 'reasoning') {
        state.ai.streamingReasoning += data.content || '';
        updateAiStreaming('#aiMessages', state.ai.streamingText, state.ai.stage || '正在思考', state.ai.streamingReasoning);
      } else if (event === 'delta') {
        state.ai.streamingText += data.content || '';
        updateAiStreaming('#aiMessages', state.ai.streamingText, state.ai.stage || '正在生成回答', state.ai.streamingReasoning);
      } else if (event === 'reset') {
        state.ai.streamingText = '';
        state.ai.streamingReasoning = '';
        updateAiStreaming('#aiMessages', '', '正在整理回答…', '');
      } else if (event === 'error') {
        throw new Error(data.message || 'AI 回答生成失败');
      } else if (event === 'done') {
        gotDone = true;
        finishAiStreaming('#aiMessages');
      }
    });
    finishAiStreaming('#aiMessages');
    if (!gotDone) throw new Error('AI 回答生成中断，请重试');
    const updated = await api(`/api/ai/conversations/${active.id}`);
    if (state.ai.active && state.ai.active.id === active.id) state.ai.active = updated;
    state.ai.sending = false;
    state.ai.streamingText = '';
    state.ai.streamingReasoning = '';
    state.ai.stage = '';
    try {
      const list = await api('/api/ai/conversations');
      state.ai.conversations = list.items || [];
    } catch (e) { /* 会话列表刷新失败不影响回答展示 */ }
    if (state.currentPage === 'ai') renderAiLayout(state.navSeq, { preserveScroll: true });
  } catch (err) {
    finishAiStreaming('#aiMessages');
    state.ai.sending = false;
    state.ai.streamingText = '';
    state.ai.streamingReasoning = '';
    state.ai.stage = '';
    state.ai.error = err.message || String(err);
    const cur = state.ai.active;
    if (cur && state.currentPage === 'ai') {
      try { state.ai.active = await api(`/api/ai/conversations/${cur.id}`); } catch (e) { /* 保留当前内容 */ }
    }
    if (state.currentPage === 'ai') renderAiLayout(state.navSeq, { preserveScroll: true });
    toast(state.ai.error, 'error', 4500);
  }
}

async function startNewAiChat() {
  closeModal(true);
  dropAiStreaming('#aiMessages');
  state.ai.pendingPrompt = '';
  state.ai.error = '';
  state.ai.streamingText = '';
  state.ai.streamingReasoning = '';
  state.ai.stage = '';
  const { segs, query } = parseLocation();
  if (segs[0] === 'ai' && !query.c) {
    state.ai.active = null;
    await resolveRoute();
  } else {
    navigate('/ai');
  }
}

function startAiChat(contextType, contextRef, prompt = '') {
  closeModal(true);
  openAiDock({ contextType, contextRef, prompt: prompt || '', fresh: true });
}

async function deleteAiConversation(id) {
  if (!(await uiConfirm('确定删除这个 AI 对话吗？对话中的全部消息会一并删除，且无法恢复。', {
    title: '删除对话', okText: '确定删除', danger: true,
  }))) return;
  try {
    await api(`/api/ai/conversations/${id}`, { method: 'DELETE' });
    toast('对话已删除');
    if (state.aiDock.active && state.aiDock.active.id === id) {
      dropAiStreaming('#aiDockMessages');
      state.aiDock.active = null;
      state.aiDock.draft = '';
      state.aiDock.quote = '';
      state.aiDock.streamingText = '';
      state.aiDock.streamingReasoning = '';
      state.aiDock.stage = '';
      aiDockSaveId(null);
      if (state.aiDock.open) renderAiDock();
    }
    if (state.ai.active && state.ai.active.id === id) {
      dropAiStreaming('#aiMessages');
      state.ai.active = null;
      history.replaceState(null, '', '#/ai');
    }
    await resolveRoute();
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ---------- 设置页 AI 配置 ---------- */

function aiRetrievalModeLabel(mode) {
  if (mode === 'tools') return '工具调用';
  if (mode === 'off') return '关闭检索';
  return '自动检索';
}

function aiThinkingModeLabel(mode) {
  if (mode === 'on') return '始终开启';
  if (mode === 'off') return '始终关闭';
  return '自动判断';
}

function renderAiRouteManager(routes) {
  const items = Array.isArray(routes) ? routes : [];
  const active = items.find((r) => r.is_active);
  const rows = items.map((r) => {
    const keyBadge = r.api_key_set
      ? `<span class="badge green">${r.api_key_source === 'env' ? '环境密钥' : '已存密钥'}</span>`
      : `<span class="badge gray">无密钥</span>`;
    const configureBadge = r.configured
      ? '<span class="badge teal">可用</span>'
      : '<span class="badge orange">待完善</span>';
    return `<div class="ai-route-item ${r.is_active ? 'active' : ''}" data-route-id="${Number(r.id)}">
      <div class="ai-route-main">
        <div class="ai-route-name">
          <span>${esc(r.name || `路由 #${r.id}`)}</span>
          ${r.is_active ? '<span class="badge gold">当前生效</span>' : ''}
          ${configureBadge}${keyBadge}
        </div>
        <div class="ai-route-meta">${esc(r.base_url || '')} · <b>${esc(r.model || '')}</b> · ${esc(aiRetrievalModeLabel(r.retrieval_mode))} · 思考 ${esc(aiThinkingModeLabel(r.thinking_mode))} · 温度 ${esc(r.temperature ?? '0.3')} · 最多 ${esc(r.max_tokens ?? '2000')} tokens</div>
        <div class="ai-route-status" id="ai-route-test-${Number(r.id)}"></div>
      </div>
      <div class="btn-row ai-route-actions">
        ${r.is_active ? '' : `<button type="button" class="btn primary sm" data-action="ai-route-activate" data-id="${Number(r.id)}">设为当前</button>`}
        <button type="button" class="btn soft sm" data-action="ai-route-test" data-id="${Number(r.id)}">测试</button>
        <button type="button" class="btn soft sm" data-action="ai-route-edit" data-id="${Number(r.id)}">编辑</button>
        ${r.is_active ? '' : `<button type="button" class="btn danger sm" data-action="ai-route-delete" data-id="${Number(r.id)}">删除</button>`}
      </div>
    </div>`;
  }).join('');
  return `<div class="ai-route-manager">
    <div class="ai-route-manager-head">
      <div>
        <h3>路由预设</h3>
        <p class="small muted" style="margin:2px 0 0">可保存多套 OpenAI 兼容服务并随时切换。当前生效：<b>${esc(active ? active.name : '未配置')}</b></p>
      </div>
      <button type="button" class="btn soft sm" data-action="ai-route-new">+ 新建路由</button>
    </div>
    <div class="ai-route-list">${rows || '<p class="small muted">还没有路由，点击“新建路由”添加一套服务。</p>'}</div>
  </div>`;
}

function renderAiSettingsCard(settings, routes = []) {
  const s = settings || {};
  const keySet = !!s.ai_api_key_set;
  const sourceParts = [];
  if (s.ai_base_url_source === 'env') sourceParts.push('服务地址');
  if (s.ai_model_source === 'env') sourceParts.push('模型');
  if (s.ai_api_key_source === 'env') sourceParts.push('API Key');
  const envNote = sourceParts.length
    ? `<div class="ai-env-note">以下项当前由环境变量覆盖：${esc(sourceParts.join('、'))}（STUDY_AI_BASE_URL / STUDY_AI_MODEL / STUDY_AI_API_KEY 或 DEEPSEEK_API_KEY）。保存的值会在环境变量移除后生效。</div>`
    : '';
  const retrievalMode = ['auto', 'tools', 'off'].includes(s.ai_retrieval_mode) ? s.ai_retrieval_mode : 'auto';
  const thinkingMode = ['auto', 'on', 'off'].includes(s.ai_thinking_mode) ? s.ai_thinking_mode : 'auto';
  const keyBadge = keySet
    ? `<span class="badge green">已保存密钥${s.ai_api_key_source === 'env' ? '（环境变量）' : ''}</span>`
    : `<span class="badge gray">未设置密钥</span>`;
  const canClear = s.ai_api_key_source === 'db';
  const activeName = s.ai_active_route_name || '当前路由';
  return `<div class="card card-pad" style="margin-top:16px" id="ai-settings-card">
    <div class="section-title" style="margin:0 0 4px">
      <h2>AI 答疑</h2>
      <span class="btn-row">${keyBadge}<span class="badge ${s.ai_configured ? 'teal' : 'orange'}">${s.ai_configured ? '接口已配置' : '尚未配置'}</span></span>
    </div>
    <p class="small muted" style="margin:0 0 12px">支持任意 OpenAI 兼容的 Chat Completions 服务（默认 DeepSeek）。每个路由可独立配置地址、模型与密钥；API Key 只保存在本机 SQLite，不会回显到页面。也可用环境变量 <code>STUDY_AI_API_KEY</code>，本地模型可留空密钥。</p>
    ${renderAiRouteManager(routes)}
    <div class="ai-route-active-note">下面编辑的是当前生效路由：<b>${esc(activeName)}</b>。修改并保存后立即对新提问生效；已开始的对话会继续使用新路由。</div>
    ${envNote}
    <form id="ai-settings-form">
      <div class="form-grid">
        <div class="field span-2"><label>服务地址 Base URL</label><input class="input" id="set-ai-base-url" value="${esc(s.ai_base_url || '')}" placeholder="https://api.deepseek.com/v1"></div>
        <div class="field"><label>模型名称</label><input class="input" id="set-ai-model" value="${esc(s.ai_model || '')}" placeholder="deepseek-chat"></div>
        <div class="field"><label>API Key <small>留空表示不修改</small></label><input class="input" type="password" id="set-ai-key" autocomplete="off" placeholder="${keySet ? '已保存（留空不修改）' : 'sk-…（本地模型可留空）'}"></div>
        <div class="field"><label>回答温度 <small>0 更稳定，1 更发散</small></label><input class="input" type="number" id="set-ai-temp" min="0" max="1.5" step="0.1" value="${esc(s.ai_temperature ?? '0.3')}"></div>
        <div class="field"><label>最大输出 tokens</label><input class="input" type="number" id="set-ai-tokens" min="64" max="8192" step="64" value="${esc(s.ai_max_tokens ?? '2000')}"></div>
        <div class="field span-2">
          <label>知识库检索方式</label>
          <select class="input" id="set-ai-retrieval">
            <option value="auto" ${retrievalMode === 'auto' ? 'selected' : ''}>自动检索（推荐：一次检索本地资料后流式回答，兼容任意模型）</option>
            <option value="tools" ${retrievalMode === 'tools' ? 'selected' : ''}>工具调用（模型自主查资料，最多两轮；需要模型支持 tools）</option>
            <option value="off" ${retrievalMode === 'off' ? 'selected' : ''}>关闭检索（只使用当前上下文与对话记录）</option>
          </select>
          <div class="tiny muted" style="margin-top:5px">检索只读取本机 SQLite 中的知识点、题库、错题本与学习资料。自动模式兼容所有 OpenAI 兼容模型；工具模式在模型不支持时会自动退回普通检索。也可用环境变量 <code>STUDY_AI_RETRIEVAL_MODE</code> 覆盖。</div>
        </div>
        <div class="field span-2">
          <label>深度思考模式</label>
          <select class="input" id="set-ai-thinking">
            <option value="auto" ${thinkingMode === 'auto' ? 'selected' : ''}>自动判断（推荐：概念/常规问答关闭思考，计算/代码/算法题才深入思考）</option>
            <option value="on" ${thinkingMode === 'on' ? 'selected' : ''}>始终开启（模型支持时流式显示可折叠的思考过程）</option>
            <option value="off" ${thinkingMode === 'off' ? 'selected' : ''}>始终关闭（最快，直接生成回答）</option>
          </select>
          <div class="tiny muted" style="margin-top:5px">关闭思考时会向模型发送 <code>chat_template_kwargs.enable_thinking=false</code>（Qwen3.5 等支持）；服务不认识该参数时自动回退普通请求。也可用环境变量 <code>STUDY_AI_THINKING_MODE</code> 覆盖。</div>
        </div>
      </div>
      <div class="btn-row" style="margin-top:12px">
        <button type="submit" class="btn primary">保存 AI 配置</button>
        <button type="button" class="btn soft" data-action="test-ai">测试连接</button>
        ${canClear ? '<button type="button" class="btn ghost" data-action="clear-ai-key">清除已保存密钥</button>' : ''}
      </div>
      <div id="ai-test-result" class="ai-test-result">保存配置后可点击“测试连接”；测试会发起一次极短的模型调用，不会回显密钥。</div>
    </form>
  </div>`;
}

function openAiRouteForm(routeId) {
  const route = (state.aiRoutes || []).find((r) => Number(r.id) === Number(routeId));
  const editing = !!route;
  const r = route || { name: '', base_url: '', model: '', temperature: 0.3, max_tokens: 2000, retrieval_mode: 'auto', thinking_mode: 'auto' };
  const mode = ['auto', 'tools', 'off'].includes(r.retrieval_mode) ? r.retrieval_mode : 'auto';
  const thinkingMode = ['auto', 'on', 'off'].includes(r.thinking_mode) ? r.thinking_mode : 'auto';
  const canClear = editing && r.api_key_set && r.api_key_source === 'db';
  openModal(editing ? '编辑 AI 路由' : '新建 AI 路由', `
    <form id="ai-route-form" data-route-id="${editing ? Number(r.id) : ''}">
      <div class="form-grid">
        <div class="field span-2"><label>路由名称</label><input class="input" id="route-name" value="${esc(r.name || '')}" placeholder="例如：本机 Qwen、DeepSeek 官方、通义千问" maxlength="80"></div>
        <div class="field span-2"><label>服务地址 Base URL</label><input class="input" id="route-base-url" value="${esc(r.base_url || '')}" placeholder="https://api.deepseek.com/v1"></div>
        <div class="field"><label>模型名称</label><input class="input" id="route-model" value="${esc(r.model || '')}" placeholder="deepseek-chat / qwen3-8b"></div>
        <div class="field"><label>API Key <small>${editing && r.api_key_set ? '留空不修改' : '本地模型可留空'}</small></label><input class="input" type="password" id="route-key" autocomplete="off" placeholder="${editing && r.api_key_set ? '已保存（留空不修改）' : 'sk-…（可留空）'}"></div>
        <div class="field"><label>回答温度 <small>0 稳定，1 发散</small></label><input class="input" type="number" id="route-temp" min="0" max="1.5" step="0.1" value="${esc(r.temperature ?? '0.3')}"></div>
        <div class="field"><label>最大输出 tokens</label><input class="input" type="number" id="route-tokens" min="64" max="8192" step="64" value="${esc(r.max_tokens ?? '2000')}"></div>
        <div class="field span-2">
          <label>知识库检索方式</label>
          <select class="input" id="route-retrieval">
            <option value="auto" ${mode === 'auto' ? 'selected' : ''}>自动检索（推荐：一次检索本地资料后流式回答，兼容任意模型）</option>
            <option value="tools" ${mode === 'tools' ? 'selected' : ''}>工具调用（模型自主查资料，最多两轮；需要模型支持 tools）</option>
            <option value="off" ${mode === 'off' ? 'selected' : ''}>关闭检索（只使用当前上下文与对话记录）</option>
          </select>
        </div>
        <div class="field span-2">
          <label>深度思考模式</label>
          <select class="input" id="route-thinking">
            <option value="auto" ${thinkingMode === 'auto' ? 'selected' : ''}>自动判断（推荐：简单问题关闭思考，复杂计算/代码/算法题开启）</option>
            <option value="on" ${thinkingMode === 'on' ? 'selected' : ''}>始终开启（模型支持时显示可折叠思考过程）</option>
            <option value="off" ${thinkingMode === 'off' ? 'selected' : ''}>始终关闭（最快，直接回答）</option>
          </select>
        </div>
        ${canClear ? `<div class="field span-2"><label class="ai-check"><input type="checkbox" id="route-clear-key"> 清除此路由已保存的 API Key</label></div>` : ''}
        ${editing ? '' : `<div class="field span-2"><label class="ai-check"><input type="checkbox" id="route-activate" checked> 创建后立即设为当前生效路由</label></div>`}
      </div>
      <div class="modal-actions">
        <button type="button" class="btn soft sm" data-close-modal>取消</button>
        <button type="submit" class="btn primary sm">${editing ? '保存路由' : '创建路由'}</button>
      </div>
    </form>`);
}

async function submitAiRouteForm(form) {
  const editingId = form.dataset.routeId ? Number(form.dataset.routeId) : null;
  const payload = {
    name: $('#route-name').value.trim(),
    base_url: $('#route-base-url').value.trim(),
    model: $('#route-model').value.trim(),
    temperature: Number($('#route-temp').value || 0.3),
    max_tokens: Number($('#route-tokens').value || 2000),
    retrieval_mode: ($('#route-retrieval') && $('#route-retrieval').value) || 'auto',
    thinking_mode: ($('#route-thinking') && $('#route-thinking').value) || 'auto',
  };
  const key = $('#route-key').value.trim();
  if (key) payload.api_key = key;
  if ($('#route-clear-key') && $('#route-clear-key').checked) payload.clear_api_key = true;
  try {
    let res;
    if (editingId) {
      res = await api(`/api/ai/routes/${editingId}`, { method: 'PUT', body: payload });
    } else {
      payload.activate = $('#route-activate') ? $('#route-activate').checked : true;
      res = await api('/api/ai/routes', { method: 'POST', body: payload });
    }
    state.aiRoutes = res.items || [];
    state.settings = await api('/api/settings');
    updateSidebar();
    closeModal(true);
    toast(editingId ? 'AI 路由已更新' : 'AI 路由已创建');
    await resolveRoute();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function activateAiRoute(id) {
  try {
    const route = (state.aiRoutes || []).find((r) => Number(r.id) === Number(id));
    const res = await api(`/api/ai/routes/${id}/activate`, { method: 'POST' });
    state.aiRoutes = res.items || [];
    state.settings = await api('/api/settings');
    updateSidebar();
    toast(`已切换到路由「${route ? route.name : id}」`);
    await resolveRoute();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function deleteAiRoute(id) {
  const route = (state.aiRoutes || []).find((r) => Number(r.id) === Number(id));
  if (!(await uiConfirm(`确定删除路由「${route ? route.name : id}」吗？该路由保存的配置与密钥会一并删除，当前生效路由不能删除。`, {
    title: '删除 AI 路由', okText: '确定删除', danger: true,
  }))) return;
  try {
    const res = await api(`/api/ai/routes/${id}`, { method: 'DELETE' });
    state.aiRoutes = res.items || [];
    state.settings = await api('/api/settings');
    updateSidebar();
    toast('AI 路由已删除');
    await resolveRoute();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function testAiRoute(id, el) {
  const btn = el || $('[data-action="ai-route-test"][data-id="' + id + '"]');
  const oldText = btn ? btn.textContent : '测试';
  const box = $('#ai-route-test-' + Number(id));
  const route = (state.aiRoutes || []).find((r) => Number(r.id) === Number(id));
  if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
  if (box) { box.className = 'ai-route-status'; box.textContent = '正在联系该路由…'; }
  try {
    const res = await api(`/api/ai/routes/${id}/test`, { method: 'POST', body: {} });
    if (box) {
      box.className = 'ai-route-status ok';
      box.textContent = `连接正常（${res.latency_ms} ms，模型 ${res.model}）`;
    }
    toast(`路由「${route ? route.name : id}」连接正常（${res.latency_ms} ms）`);
  } catch (err) {
    if (box) {
      box.className = 'ai-route-status bad';
      box.textContent = `连接失败：${err.message}`;
    }
    toast(err.message, 'error', 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = oldText || '测试'; }
  }
}

async function submitAiSettingsForm(form) {
  const payload = {
    ai_base_url: $('#set-ai-base-url').value.trim(),
    ai_model: $('#set-ai-model').value.trim(),
    ai_temperature: Number($('#set-ai-temp').value || 0.3),
    ai_max_tokens: Number($('#set-ai-tokens').value || 2000),
    ai_retrieval_mode: ($('#set-ai-retrieval') && $('#set-ai-retrieval').value) || 'auto',
    ai_thinking_mode: ($('#set-ai-thinking') && $('#set-ai-thinking').value) || 'auto',
  };
  const key = $('#set-ai-key').value.trim();
  if (key) payload.ai_api_key = key;
  try {
    const res = await api('/api/settings', { method: 'PUT', body: payload });
    state.settings = res;
    updateSidebar();
    toast('AI 配置已保存');
    await resolveRoute();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function testAiConnection(el) {
  const btn = el || $('[data-action="test-ai"]');
  const oldText = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
  const box = $('#ai-test-result');
  if (box) { box.textContent = '正在连接 AI 服务…'; box.className = 'ai-test-result'; }
  try {
    const payload = {
      ai_base_url: ($('#set-ai-base-url') && $('#set-ai-base-url').value.trim()) || '',
      ai_model: ($('#set-ai-model') && $('#set-ai-model').value.trim()) || '',
      ai_temperature: Number(($('#set-ai-temp') && $('#set-ai-temp').value) || 0.3),
      ai_max_tokens: Number(($('#set-ai-tokens') && $('#set-ai-tokens').value) || 2000),
    };
    const key = $('#set-ai-key') ? $('#set-ai-key').value.trim() : '';
    if (key) payload.ai_api_key = key;
    const res = await api('/api/ai/test', { method: 'POST', body: payload });
    if (box) {
      box.className = 'ai-test-result ok';
      box.textContent = `连接正常（${res.latency_ms} ms，模型 ${res.model}）：${res.reply}`;
    }
    toast(`AI 连接正常（${res.latency_ms} ms）`);
  } catch (err) {
    if (box) {
      box.className = 'ai-test-result bad';
      box.textContent = `连接失败：${err.message}`;
    }
    toast(err.message, 'error', 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = oldText || '测试连接'; }
  }
}

async function clearAiKey() {
  if (!(await uiConfirm('确定清除已保存在本机数据库中的 AI API Key 吗？环境变量中的密钥不受影响。', {
    title: '清除 API Key', okText: '清除密钥', danger: true,
  }))) return;
  try {
    const res = await api('/api/settings', { method: 'PUT', body: { ai_api_key_clear: true } });
    state.settings = res;
    updateSidebar();
    toast('已清除保存的 API Key');
    await resolveRoute();
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ---------- 参考来源查看 ---------- */

function renderAiQuestionCard(q, wrongInfo) {
  const options = (q.options || []).map((opt, i) => {
    const key = (opt && typeof opt === 'object') ? (opt.key || String.fromCharCode(65 + i)) : String.fromCharCode(65 + i);
    const text = (opt && typeof opt === 'object') ? (opt.text ?? opt.value ?? '') : String(opt ?? '');
    return `<div class="source-q-option"><b>${esc(key)}</b><span>${esc(text)}</span></div>`;
  }).join('');
  const answer = Array.isArray(q.answer) ? q.answer.join('、') : (q.answer ?? '');
  const wrongHtml = wrongInfo ? `<div class="source-section">
      <h4>错因</h4><p>${esc(wrongInfo.reason || '（未填写）')}</p>
      <h4>我的笔记</h4><p>${esc(wrongInfo.note || '（未填写）')}</p>
    </div>` : '';
  return `<div class="source-detail">
    <div class="source-meta-row"><span class="badge teal">${wrongInfo ? '错题' : '题目'}</span><span class="tiny muted">${esc(q.chapter_name || '未分类')}</span></div>
    <div class="source-q-stem">${esc(q.stem || '')}</div>
    ${options ? `<div class="source-q-options">${options}</div>` : ''}
    <div class="source-answer"><b>参考答案</b>：${esc(answer || '（无）')}</div>
    ${q.explanation ? `<div class="source-section"><h4>解析</h4><div class="md">${mdToHtml(q.explanation)}</div></div>` : ''}
    ${wrongHtml}
  </div>`;
}

function renderAiSourceDetail(type, source) {
  if (!source) return '<div class="source-detail">来源不存在或已删除。</div>';
  if (type === 'knowledge') {
    const tags = Array.isArray(source.tags) && source.tags.length ? `<div class="source-tags">${source.tags.map((t) => `<span>${esc(t)}</span>`).join('')}</div>` : '';
    return `<div class="source-detail">
      <div class="source-meta-row"><span class="badge teal">知识点</span><span class="tiny muted">${esc(source.chapter_name || '未分类')}</span>${source.importance ? `<span class="tiny muted">· ${esc(source.importance)}</span>` : ''}</div>
      ${source.summary ? `<p class="source-summary">${esc(source.summary)}</p>` : ''}
      ${tags}
      <div class="md source-content">${mdToHtml(source.content || '')}</div>
    </div>`;
  }
  if (type === 'document') {
    return `<div class="source-detail">
      <div class="source-meta-row"><span class="badge teal">学习资料</span><span class="tiny muted">${esc(source.chapter_name || '未分类')}</span></div>
      ${source.summary ? `<p class="source-summary">${esc(source.summary)}</p>` : ''}
      <div class="md source-content">${mdToHtml(source.content_md || source.content || '')}</div>
    </div>`;
  }
  if (type === 'question') return renderAiQuestionCard(source, null);
  if (type === 'wrong') return renderAiQuestionCard(source.question || {}, source);
  return `<pre class="ai-context-pre">${esc(JSON.stringify(source, null, 2))}</pre>`;
}

async function openAiSource(type, id) {
  if (!type || !id) return;
  try {
    const data = await api(`/api/ai/sources/${encodeURIComponent(type)}/${encodeURIComponent(id)}`);
    const source = data.source || {};
    const title = source.title || source.stem || (source.question && source.question.stem) || '参考来源';
    openModal(`${aiContextTypeLabel(type)} · ${title}`, renderAiSourceDetail(type, source), { wide: true });
  } catch (err) {
    toast(err.message || '来源不存在或已删除', 'error');
  }
}

/* ---------- 输入与快捷提问事件 ---------- */
document.addEventListener('keydown', (e) => {
  const target = e.target;
  if (target && target.id === 'aiInput' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    sendAiMessage();
  }
});
document.addEventListener('submit', (e) => {
  const form = e.target;
  if (form instanceof HTMLFormElement && form.id === 'ai-form') {
    e.preventDefault();
    sendAiMessage();
  }
});
document.addEventListener('click', (e) => {
  const target = e.target instanceof Element ? e.target : null;
  if (!target) return;
  const sourceEl = target.closest('[data-ai-source-type]');
  if (sourceEl) {
    e.preventDefault();
    openAiSource(sourceEl.dataset.aiSourceType, sourceEl.dataset.aiSourceId);
    return;
  }
  const chip = target.closest('[data-ai-prompt]');
  if (chip) {
    const input = $('#aiInput');
    if (input) {
      input.value = chip.dataset.aiPrompt || '';
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
  }
});

/* =========================================================
   悬浮小窗：不离开当前页面的 AI 答疑
   ========================================================= */

function aiDockSaveId(id) {
  try {
    if (id) localStorage.setItem(AI_DOCK_STORAGE_KEY, String(id));
    else localStorage.removeItem(AI_DOCK_STORAGE_KEY);
  } catch (e) { /* 忽略本地存储不可用的情况 */ }
}

function aiDockStoredId() {
  try { return Number(localStorage.getItem(AI_DOCK_STORAGE_KEY)) || 0; } catch (e) { return 0; }
}

function aiDockSizeBounds(width, height) {
  const vw = Math.max(320, window.innerWidth || 1280);
  const vh = Math.max(320, window.innerHeight || 800);
  const maxWidth = Math.max(280, Math.min(900, vw - 48));
  const maxHeight = Math.max(240, vh - 110);
  const minWidth = Math.min(320, maxWidth);
  const minHeight = Math.min(360, maxHeight);
  const wantedWidth = Number.isFinite(width) ? width : AI_DOCK_DEFAULT_SIZE.width;
  const wantedHeight = Number.isFinite(height) ? height : AI_DOCK_DEFAULT_SIZE.height;
  return {
    width: Math.round(Math.min(maxWidth, Math.max(minWidth, wantedWidth))),
    height: Math.round(Math.min(maxHeight, Math.max(minHeight, wantedHeight))),
  };
}

function aiDockSavedSize() {
  try {
    const raw = localStorage.getItem(AI_DOCK_SIZE_KEY);
    if (!raw) return { ...AI_DOCK_DEFAULT_SIZE };
    const parsed = JSON.parse(raw);
    const width = Number(parsed && parsed.width);
    const height = Number(parsed && parsed.height);
    if (!Number.isFinite(width) || !Number.isFinite(height)) return { ...AI_DOCK_DEFAULT_SIZE };
    return { width, height };
  } catch (e) {
    return { ...AI_DOCK_DEFAULT_SIZE };
  }
}

function aiDockSaveSize(size) {
  try {
    if (!size) localStorage.removeItem(AI_DOCK_SIZE_KEY);
    else localStorage.setItem(AI_DOCK_SIZE_KEY, JSON.stringify({
      width: Math.round(size.width), height: Math.round(size.height),
    }));
  } catch (e) { /* 忽略本地存储不可用的情况 */ }
}

function aiDockSavedPos() {
  try {
    const raw = localStorage.getItem(AI_DOCK_POS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const right = Number(parsed && parsed.right);
    const bottom = Number(parsed && parsed.bottom);
    if (!Number.isFinite(right) || !Number.isFinite(bottom)) return null;
    return { right, bottom };
  } catch (e) {
    return null;
  }
}

function aiDockSavePos(pos) {
  try {
    if (!pos) localStorage.removeItem(AI_DOCK_POS_KEY);
    else localStorage.setItem(AI_DOCK_POS_KEY, JSON.stringify({
      right: Math.round(pos.right), bottom: Math.round(pos.bottom),
    }));
  } catch (e) { /* 忽略本地存储不可用的情况 */ }
}

function aiDockLayoutBox(dock) {
  const style = window.getComputedStyle(dock);
  const rect = dock.getBoundingClientRect();
  const right = Number.parseFloat(style.right);
  const bottom = Number.parseFloat(style.bottom);
  return {
    width: dock.offsetWidth || rect.width,
    height: dock.offsetHeight || rect.height,
    right: Number.isFinite(right) ? right : window.innerWidth - rect.right,
    bottom: Number.isFinite(bottom) ? bottom : window.innerHeight - rect.bottom,
  };
}

function aiDockClampPos(right, bottom, width, height) {
  const vw = Math.max(320, window.innerWidth || 1280);
  const vh = Math.max(320, window.innerHeight || 800);
  const margin = 8;
  const dockW = width || AI_DOCK_DEFAULT_SIZE.width;
  const dockH = height || AI_DOCK_DEFAULT_SIZE.height;
  const maxLeft = Math.max(margin, vw - dockW - margin);
  const maxTop = Math.max(margin, vh - dockH - margin);
  const left = Math.min(maxLeft, Math.max(margin, vw - right - dockW));
  const top = Math.min(maxTop, Math.max(margin, vh - bottom - dockH));
  return {
    right: Math.max(margin, vw - left - dockW),
    bottom: Math.max(margin, vh - top - dockH),
  };
}

function aiDockSetDisplaySize(size) {
  const dock = $('#aiDock');
  if (!dock) return;
  if (window.innerWidth <= 720) {
    dock.style.width = '';
    dock.style.height = '';
    dock.style.right = '';
    dock.style.bottom = '';
    document.documentElement.style.setProperty('--ai-dock-width', '');
    return;
  }
  const fitted = aiDockSizeBounds(size.width, size.height);
  dock.style.width = `${fitted.width}px`;
  dock.style.height = `${fitted.height}px`;
  document.documentElement.style.setProperty('--ai-dock-width', `${fitted.width}px`);
}

function aiDockApplySavedSize() {
  const size = aiDockSavedSize();
  const fitted = aiDockSizeBounds(size.width, size.height);
  aiDockSetDisplaySize(fitted);
  const dock = $('#aiDock');
  if (!dock || window.innerWidth <= 720) return;
  const savedPos = aiDockSavedPos();
  if (!savedPos) {
    dock.style.right = '';
    dock.style.bottom = '';
    return;
  }
  const clamped = aiDockClampPos(savedPos.right, savedPos.bottom, fitted.width, fitted.height);
  dock.style.right = `${clamped.right}px`;
  dock.style.bottom = `${clamped.bottom}px`;
  if (Math.abs(clamped.right - savedPos.right) > 0.5 || Math.abs(clamped.bottom - savedPos.bottom) > 0.5) {
    aiDockSavePos(clamped);
  }
}

function aiDockKeepInView(persist) {
  const dock = $('#aiDock');
  if (!dock || dock.hidden || window.innerWidth <= 720) return;
  if (dock.style.right === '' && dock.style.bottom === '') return;
  const box = aiDockLayoutBox(dock);
  const clamped = aiDockClampPos(box.right, box.bottom, box.width, box.height);
  if (Math.abs(clamped.right - box.right) > 0.5) dock.style.right = `${clamped.right}px`;
  if (Math.abs(clamped.bottom - box.bottom) > 0.5) dock.style.bottom = `${clamped.bottom}px`;
  if (persist) aiDockSavePos(clamped);
}

function aiDockResetSize() {
  aiDockSaveSize(null);
  aiDockApplySavedSize();
  const handle = $('[data-ai-dock-resize]');
  if (handle) handle.focus();
}

function aiDockStartResize(e) {
  const target = e.target instanceof Element ? e.target : null;
  const handle = target ? target.closest('[data-ai-dock-resize]') : null;
  if (!handle || e.button !== 0 || window.innerWidth <= 720) return;
  const dock = $('#aiDock');
  if (!dock || dock.hidden) return;
  const box = aiDockLayoutBox(dock);
  aiDockResize = {
    startX: e.clientX, startY: e.clientY,
    startWidth: box.width, startHeight: box.height,
    width: box.width, height: box.height,
    pointerId: e.pointerId,
  };
  try { handle.setPointerCapture(e.pointerId); } catch (err) { /* 忽略指针捕获失败 */ }
  document.body.classList.add('ai-dock-resizing');
  e.preventDefault();
}

function aiDockMoveResize(e) {
  if (!aiDockResize) return;
  if (aiDockResize.pointerId !== undefined && e.pointerId !== undefined
    && e.pointerId !== aiDockResize.pointerId) return;
  const fitted = aiDockSizeBounds(
    aiDockResize.startWidth + (aiDockResize.startX - e.clientX),
    aiDockResize.startHeight + (aiDockResize.startY - e.clientY),
  );
  aiDockResize.width = fitted.width;
  aiDockResize.height = fitted.height;
  const dock = $('#aiDock');
  if (dock) {
    dock.style.width = `${fitted.width}px`;
    dock.style.height = `${fitted.height}px`;
    document.documentElement.style.setProperty('--ai-dock-width', `${fitted.width}px`);
    aiDockKeepInView(false);
  }
  e.preventDefault();
}

function aiDockFinishResize(save) {
  if (!aiDockResize) return;
  const { width, height } = aiDockResize;
  aiDockResize = null;
  if (document.body) document.body.classList.remove('ai-dock-resizing');
  if (save && Number.isFinite(width) && Number.isFinite(height)) {
    aiDockSaveSize({ width, height });
    aiDockKeepInView(true);
  }
}

function aiDockEndResize(e) {
  if (!aiDockResize) return;
  if (e && aiDockResize.pointerId !== undefined && e.pointerId !== undefined
    && e.pointerId !== aiDockResize.pointerId) return;
  aiDockFinishResize(true);
}

function aiDockKeyResize(e) {
  const target = e.target instanceof Element ? e.target : null;
  if (!target || !target.closest('[data-ai-dock-resize]')) return false;
  const dock = $('#aiDock');
  if (!dock || dock.hidden || window.innerWidth <= 720) return false;
  if (e.key === 'Home' || e.key === '0') {
    e.preventDefault();
    aiDockResetSize();
    return true;
  }
  const step = e.shiftKey ? 40 : 20;
  let dx = 0;
  let dy = 0;
  if (e.key === 'ArrowLeft') dx = step;
  else if (e.key === 'ArrowRight') dx = -step;
  else if (e.key === 'ArrowUp') dy = step;
  else if (e.key === 'ArrowDown') dy = -step;
  else return false;
  e.preventDefault();
  const box = aiDockLayoutBox(dock);
  const fitted = aiDockSizeBounds(box.width + dx, box.height + dy);
  aiDockSetDisplaySize(fitted);
  aiDockSaveSize(fitted);
  aiDockKeepInView(true);
  return true;
}

function aiDockStartDrag(e) {
  if (e.button !== 0 || window.innerWidth <= 720) return;
  const target = e.target instanceof Element ? e.target : null;
  if (!target) return;
  const head = target.closest('.ai-dock-head');
  if (!head || target.closest('[data-ai-dock-resize], button, a, input, textarea, select, [role="button"], [data-ai-dock-action]')) return;
  const dock = $('#aiDock');
  if (!dock || dock.hidden) return;
  const box = aiDockLayoutBox(dock);
  const right = box.right;
  const bottom = box.bottom;
  aiDockMove = {
    startX: e.clientX, startY: e.clientY,
    startRight: right, startBottom: bottom,
    right, bottom,
    pointerId: e.pointerId,
  };
  try { head.setPointerCapture(e.pointerId); } catch (err) { /* 忽略指针捕获失败 */ }
  document.body.classList.add('ai-dock-dragging');
  hideAiSelectionBubble();
  e.preventDefault();
}

function aiDockDragMove(e) {
  if (!aiDockMove) return;
  if (aiDockMove.pointerId !== undefined && e.pointerId !== undefined
    && e.pointerId !== aiDockMove.pointerId) return;
  const dock = $('#aiDock');
  if (!dock) return;
  const dx = e.clientX - aiDockMove.startX;
  const dy = e.clientY - aiDockMove.startY;
  const box = aiDockLayoutBox(dock);
  const clamped = aiDockClampPos(
    aiDockMove.startRight - dx,
    aiDockMove.startBottom - dy,
    box.width, box.height,
  );
  aiDockMove.right = clamped.right;
  aiDockMove.bottom = clamped.bottom;
  dock.style.right = `${clamped.right}px`;
  dock.style.bottom = `${clamped.bottom}px`;
  e.preventDefault();
}

function aiDockFinishDrag(save) {
  if (!aiDockMove) return;
  const pos = {
    right: Number.isFinite(aiDockMove.right) ? aiDockMove.right : aiDockMove.startRight,
    bottom: Number.isFinite(aiDockMove.bottom) ? aiDockMove.bottom : aiDockMove.startBottom,
  };
  aiDockMove = null;
  if (document.body) document.body.classList.remove('ai-dock-dragging');
  const dock = $('#aiDock');
  if (dock && !dock.hidden && window.innerWidth > 720) {
    const box = aiDockLayoutBox(dock);
    const clamped = aiDockClampPos(
      pos.right,
      pos.bottom,
      box.width, box.height,
    );
    dock.style.right = `${clamped.right}px`;
    dock.style.bottom = `${clamped.bottom}px`;
    if (save) aiDockSavePos(clamped);
  } else if (save) {
    aiDockSavePos(pos);
  }
}

function aiDockEndDrag(e) {
  if (!aiDockMove) return;
  if (e && aiDockMove.pointerId !== undefined && e.pointerId !== undefined
    && e.pointerId !== aiDockMove.pointerId) return;
  aiDockFinishDrag(true);
}

function ensureAiDock() {
  if ($('#aiDock')) return;
  const holder = document.createElement('div');
  holder.innerHTML = `
    <button type="button" class="ai-fab" id="aiFab" data-ai-dock-toggle aria-controls="aiDock" aria-expanded="false" aria-label="打开 AI 答疑小窗" title="随时问 AI">
      <span class="ai-fab-mark">AI</span>
      <span class="ai-fab-text">问 AI</span>
    </button>
    <section class="ai-dock" id="aiDock" role="dialog" aria-label="AI 答疑小窗" hidden></section>
    <div class="ai-sel-bubble" id="aiSelBubble" hidden>
      <button type="button" class="ai-sel-btn" data-ai-sel-ask><span class="ai-sel-spark">✦</span>问 AI</button>
    </div>`;
  while (holder.firstElementChild) document.body.appendChild(holder.firstElementChild);
  if (!aiDockBound) {
    aiDockBound = true;
    bindAiDockEvents();
  }
  aiDockApplySavedSize();
}

function setAiDockVisible(open) {
  const dock = $('#aiDock');
  const fab = $('#aiFab');
  state.aiDock.open = !!open;
  if (dock) dock.hidden = !open;
  if (document.body) document.body.classList.toggle('ai-dock-open', !!open);
  if (fab) {
    fab.classList.toggle('open', !!open);
    fab.setAttribute('aria-expanded', open ? 'true' : 'false');
    fab.setAttribute('aria-label', open ? '收起 AI 答疑小窗' : '打开 AI 答疑小窗');
  }
  if (!open) hideAiSelectionBubble();
  if (open) aiDockApplySavedSize();
}

function closeAiDock() {
  dropAiStreaming('#aiDockMessages');
  state.aiDock.quote = '';
  setAiDockVisible(false);
}

function hideAiSelectionBubble() {
  const bubble = $('#aiSelBubble');
  if (bubble) bubble.hidden = true;
  aiSelText = '';
}

function showAiSelectionBubble() {
  const bubble = $('#aiSelBubble');
  if (!bubble) return;
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) { hideAiSelectionBubble(); return; }
  const text = sel.toString().replace(/\r\n/g, '\n').trim();
  if (text.length < 2) { hideAiSelectionBubble(); return; }
  const anchor = sel.anchorNode;
  const anchorEl = anchor && (anchor.nodeType === 1 ? anchor : anchor.parentElement);
  if (!anchorEl) { hideAiSelectionBubble(); return; }
  if (anchorEl.closest('input, textarea, [contenteditable="true"], #aiDock, #aiSelBubble')) { hideAiSelectionBubble(); return; }
  if (!anchorEl.closest('#view, #modalRoot')) { hideAiSelectionBubble(); return; }
  const range = sel.getRangeAt(0);
  const rects = range.getClientRects();
  const rect = rects.length ? rects[rects.length - 1] : range.getBoundingClientRect();
  if (!rect || (!rect.width && !rect.height)) { hideAiSelectionBubble(); return; }
  aiSelText = text.length > 2000 ? `${text.slice(0, 2000)}…` : text;
  bubble.hidden = false;
  const width = 102;
  const left = Math.min(window.innerWidth - width - 8, Math.max(8, rect.right - width));
  let top = rect.bottom + 8;
  if (top + 42 > window.innerHeight) top = Math.max(8, rect.top - 42);
  bubble.style.left = `${Math.round(left)}px`;
  bubble.style.top = `${Math.round(top)}px`;
}

function renderAiDock(opts = {}) {
  ensureAiDock();
  const dock = $('#aiDock');
  if (!dock) return;
  const prevBox = opts.preserveScroll ? $('#aiDockMessages') : null;
  const prevScrollTop = prevBox ? prevBox.scrollTop : null;
  const d = state.aiDock;
  const active = d.active;
  const type = active && active.context_type ? active.context_type : 'none';
  dock.dataset.convId = active ? String(active.id) : '';
  const sub = active && active.context_type && active.context_type !== 'none'
    ? `已带入${aiContextTypeLabel(active.context_type)}上下文`
    : '围绕知识点、题目与错题提问';
  const configured = !state.settings || state.settings.ai_configured !== false;
  const notice = !configured
    ? `<div class="ai-notice ai-dock-notice"><span>尚未配置 AI 服务，填写服务地址、模型和密钥后即可使用。</span><a class="btn soft sm" href="#/settings" data-ai-dock-nav>去设置</a></div>`
    : '';
  let body = '';
  if (d.loading) {
    body = `<div class="ai-dock-loading"><span class="spinner"></span>正在准备对话…</div>`;
  } else if (!active) {
    if (d.sending) {
      body = `<div class="ai-dock-empty"><p>正在开始对话…</p><div class="ai-typing" aria-label="正在生成回答"><span></span><span></span><span></span></div></div>`;
    } else {
      const cards = aiSuggestions('none').map((s) =>
        `<button type="button" class="ai-suggestion sm" data-ai-dock-prompt="${esc(s)}">${esc(s)}</button>`).join('');
      body = `<div class="ai-dock-welcome">
        <div class="ai-welcome-mark">答</div>
        <h3>有疑问，随时问 AI</h3>
        <p>不用离开当前页面。关于概念、题目、错题或复习安排，都可以直接问。</p>
        <div class="ai-dock-suggestions">${cards}</div>
      </div>`;
    }
  } else {
    const msgs = active.messages || [];
    const streaming = d.streamingText || '';
    const reasoning = d.streamingReasoning || '';
    const streamingLabel = d.stage || (streaming ? '正在生成回答' : '正在思考');
    const pending = d.sending ? `<div class="ai-msg assistant streaming">
      <div class="ai-avatar">AI</div>
      <div class="ai-msg-body">
        <div class="ai-msg-meta">AI 答疑 · ${esc(streamingLabel)}</div>
        ${renderAiThinking(reasoning, true)}
        <div class="ai-bubble md">${streaming ? `<div class="ai-stream-text md">${mdToHtml(streaming)}</div>` : '<div class="ai-typing" aria-label="正在生成回答"><span></span><span></span><span></span></div>'}</div>
      </div>
    </div>` : '';
    body = `${renderAiContextBlock(active)}
      ${msgs.length ? msgs.map(renderAiMessage).join('') : `<div class="ai-dock-empty"><p>${active.context_label ? `已带入上下文：${esc(active.context_label)}` : '开始提问吧'}</p><span class="tiny muted">可以直接输入，也可以点下方快捷问题。</span></div>`}
      ${pending}`;
  }
  const chips = aiSuggestions(active ? type : 'none').map((s) =>
    `<button type="button" class="ai-suggestion sm" data-ai-dock-prompt="${esc(s)}">${esc(s)}</button>`).join('');
  const errorHtml = d.error ? `<div class="ai-error">${esc(d.error)}</div>` : '';
  const quoteHtml = d.quote ? `<div class="ai-dock-quote">
    <div class="ai-dock-quote-head"><span>已引用选中内容</span><button type="button" class="ai-quote-remove" data-ai-dock-action="clear-quote" aria-label="移除引用">×</button></div>
    <div class="ai-dock-quote-text">${esc(d.quote)}</div>
  </div>` : '';
  const disabled = d.sending || d.loading ? 'disabled' : '';
  dock.innerHTML = `
    <button type="button" class="ai-dock-resize" data-ai-dock-resize title="拖动调整大小；双击恢复默认；方向键可微调" aria-label="调整 AI 小窗大小">
      <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M1 11 11 1M1 6 6 1M6 11 11 6" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>
    </button>
    <div class="ai-dock-head">
      <div class="ai-dock-heading" title="拖动标题栏移动位置">
        <div class="ai-dock-title"><span class="ai-dock-mark">AI</span><span>${esc(active && active.title ? active.title : 'AI 答疑')}</span></div>
        <div class="ai-dock-sub">${esc(sub)}</div>
      </div>
      <div class="ai-dock-actions">
        <button type="button" class="ai-dock-icon" data-ai-dock-action="expand" title="展开为完整页面" aria-label="展开为完整页面">⤢</button>
        <button type="button" class="ai-dock-icon" data-ai-dock-action="new" title="新对话" aria-label="新对话">＋</button>
        <button type="button" class="ai-dock-icon" data-ai-dock-action="close" title="收起" aria-label="收起 AI 小窗">×</button>
      </div>
    </div>
    ${notice}
    <div class="ai-dock-messages" id="aiDockMessages">${body}</div>
    <div class="ai-dock-composer-wrap">
      ${errorHtml}
      ${quoteHtml}
      <div class="ai-dock-chips">${chips}</div>
      <form id="aiDockForm" class="ai-dock-form">
        <textarea id="aiDockInput" class="ai-input ai-dock-input" rows="2" placeholder="${esc(aiPlaceholder(type))}" ${disabled}>${esc(d.draft)}</textarea>
        <button type="submit" class="btn primary ai-dock-send" id="aiDockSendBtn" ${disabled}>${d.sending ? '回答中…' : '发送'}</button>
      </form>
      <div class="ai-dock-foot"><span>Enter 发送 · Shift+Enter 换行</span><span>${configured ? '回答由 AI 生成，请结合教程核对' : '配置后可向 AI 提问'}</span></div>
    </div>`;
  const msgBox = $('#aiDockMessages');
  if (msgBox) msgBox.scrollTop = prevScrollTop !== null ? prevScrollTop : msgBox.scrollHeight;
  if (opts.focus) {
    const input = $('#aiDockInput');
    if (input && !input.disabled) {
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
  }
}

function openAiDock(opts = {}) {
  ensureAiDock();
  const d = state.aiDock;
  d.error = '';
  if (opts.fresh) {
    dropAiStreaming('#aiDockMessages');
    d.active = null;
    d.loading = false;
    d.sending = false;
    d.quote = '';
    d.draft = '';
    d.streamingText = '';
    d.streamingReasoning = '';
    d.stage = '';
    aiDockSaveId(null);
  }
  if (opts.quote) d.quote = opts.quote;
  if (opts.prefill !== undefined) d.draft = opts.prefill;
  setAiDockVisible(true);
  if (opts.contextType) {
    dropAiStreaming('#aiDockMessages');
    d.loading = true;
    d.active = null;
    d.draft = opts.prompt || '';
    d.quote = '';
    d.streamingText = '';
    d.streamingReasoning = '';
    d.stage = '';
    aiDockSaveId(null);
    renderAiDock();
    (async () => {
      try {
        const active = await api('/api/ai/conversations', {
          method: 'POST',
          body: { context_type: opts.contextType, context_ref: opts.contextRef },
        });
        d.loading = false;
        d.active = active;
        aiDockSaveId(active.id);
        renderAiDock({ focus: true });
      } catch (err) {
        d.loading = false;
        d.error = err.message || String(err);
        renderAiDock({ focus: true });
        toast(d.error, 'error');
      }
    })();
    return;
  }
  const savedId = aiDockStoredId();
  if (!d.active && savedId && !opts.fresh) {
    dropAiStreaming('#aiDockMessages');
    d.loading = true;
    d.streamingText = '';
    d.streamingReasoning = '';
    d.stage = '';
    renderAiDock();
    (async () => {
      try {
        const active = await api(`/api/ai/conversations/${savedId}`);
        d.loading = false;
        d.active = active;
        renderAiDock({ focus: true });
      } catch (err) {
        d.loading = false;
        aiDockSaveId(null);
        renderAiDock({ focus: true });
      }
    })();
  } else {
    renderAiDock({ focus: true });
  }
}

function toggleAiDock() {
  ensureAiDock();
  if (state.aiDock.open) closeAiDock();
  else openAiDock();
}

function newAiDockChat() {
  const d = state.aiDock;
  dropAiStreaming('#aiDockMessages');
  d.active = null;
  d.loading = false;
  d.sending = false;
  d.draft = '';
  d.quote = '';
  d.error = '';
  d.streamingText = '';
  d.streamingReasoning = '';
  d.stage = '';
  aiDockSaveId(null);
  renderAiDock({ focus: true });
}

async function sendAiDockMessage() {
  const d = state.aiDock;
  if (d.sending || d.loading) return;
  const input = $('#aiDockInput');
  const question = (input ? input.value : d.draft || '').trim();
  if (!question) {
    toast('请输入你的问题', 'warn');
    if (input) input.focus();
    return;
  }
  const quote = d.quote;
  const content = quote
    ? `关于下面这段内容：\n\n> ${quote.split('\n').join('\n> ')}\n\n我的问题：${question}`
    : question;
  d.sending = true;
  d.error = '';
  d.streamingText = '';
  d.streamingReasoning = '';
  d.stage = '';
  dropAiStreaming('#aiDockMessages');
  d.draft = '';
  d.quote = '';
  renderAiDock();
  let active = d.active;
  try {
    if (!active) {
      active = await api('/api/ai/conversations', { method: 'POST', body: { context_type: 'none' } });
      d.active = active;
      aiDockSaveId(active.id);
    }
    active.messages = active.messages || [];
    active.messages.push({ id: 'pending-user', role: 'user', content, created_at: new Date().toISOString() });
    renderAiDock();
    let gotDone = false;
    await streamAiSse(`/api/ai/conversations/${active.id}/messages/stream`, { content }, (event, data) => {
      if (event === 'stage') {
        d.stage = data.text || '';
        updateAiStreaming('#aiDockMessages', d.streamingText, d.stage || '正在生成回答', d.streamingReasoning);
      } else if (event === 'reasoning') {
        d.streamingReasoning += data.content || '';
        updateAiStreaming('#aiDockMessages', d.streamingText, d.stage || '正在思考', d.streamingReasoning);
      } else if (event === 'delta') {
        d.streamingText += data.content || '';
        updateAiStreaming('#aiDockMessages', d.streamingText, d.stage || '正在生成回答', d.streamingReasoning);
      } else if (event === 'reset') {
        d.streamingText = '';
        d.streamingReasoning = '';
        updateAiStreaming('#aiDockMessages', '', '正在整理回答…', '');
      } else if (event === 'error') {
        throw new Error(data.message || 'AI 回答生成失败');
      } else if (event === 'done') {
        gotDone = true;
        finishAiStreaming('#aiDockMessages');
      }
    });
    finishAiStreaming('#aiDockMessages');
    if (!gotDone) throw new Error('AI 回答生成中断，请重试');
    d.active = await api(`/api/ai/conversations/${active.id}`);
    d.sending = false;
    d.streamingText = '';
    d.streamingReasoning = '';
    d.stage = '';
    renderAiDock({ preserveScroll: true });
    try {
      const list = await api('/api/ai/conversations');
      state.ai.conversations = list.items || [];
    } catch (e) { /* 会话列表刷新失败不影响当前回答 */ }
  } catch (err) {
    finishAiStreaming('#aiDockMessages');
    d.sending = false;
    d.streamingText = '';
    d.streamingReasoning = '';
    d.stage = '';
    d.error = err.message || String(err);
    const cid = active ? active.id : (d.active ? d.active.id : null);
    if (cid) {
      try { d.active = await api(`/api/ai/conversations/${cid}`); } catch (e) { /* 保留已显示的本地消息 */ }
    }
    const stored = !!(d.active && (d.active.messages || []).some((m) => m.role === 'user' && m.content === content));
    if (!stored) {
      d.draft = question;
      d.quote = quote;
    }
    renderAiDock({ preserveScroll: true });
    toast(d.error, 'error', 4500);
  }
}

function bindAiDockEvents() {
  document.addEventListener('click', async (e) => {
    const target = e.target instanceof Element ? e.target : null;
    if (!target) return;
    if (target.closest('[data-ai-dock-toggle]')) {
      toggleAiDock();
      return;
    }
    const actionEl = target.closest('[data-ai-dock-action]');
    if (actionEl) {
      const action = actionEl.dataset.aiDockAction;
      if (action === 'close') closeAiDock();
      else if (action === 'new') newAiDockChat();
      else if (action === 'expand') {
        const id = state.aiDock.active ? state.aiDock.active.id : null;
        closeAiDock();
        navigate(id ? `/ai?c=${id}` : '/ai');
      } else if (action === 'clear-quote') {
        state.aiDock.quote = '';
        renderAiDock({ focus: true });
      }
      return;
    }
    if (target.closest('[data-ai-dock-nav]')) {
      closeAiDock();
      return;
    }
    const promptEl = target.closest('[data-ai-dock-prompt]');
    if (promptEl) {
      const input = $('#aiDockInput');
      if (input) {
        input.value = promptEl.dataset.aiDockPrompt || '';
        state.aiDock.draft = input.value;
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
      }
      return;
    }
    if (target.closest('[data-ai-sel-ask]')) {
      const text = aiSelText;
      hideAiSelectionBubble();
      try { window.getSelection()?.removeAllRanges(); } catch (err) { /* ignore */ }
      if (text) {
        openAiDock({
          quote: text,
          prefill: '请解释这段内容，并结合软考知识点举例说明。',
          fresh: true,
        });
      }
    }
  });

  document.addEventListener('mousedown', (e) => {
    const target = e.target instanceof Element ? e.target : null;
    if (target && target.closest('#aiSelBubble')) {
      e.preventDefault();
      return;
    }
    hideAiSelectionBubble();
  });

  document.addEventListener('mouseup', (e) => {
    const target = e.target instanceof Element ? e.target : null;
    if (target && target.closest('#aiSelBubble')) return;
    setTimeout(showAiSelectionBubble, 10);
  });

  window.addEventListener('scroll', hideAiSelectionBubble, true);
  window.addEventListener('resize', () => {
    hideAiSelectionBubble();
    aiDockApplySavedSize();
  });
  window.addEventListener('blur', () => {
    aiDockFinishResize(true);
    aiDockFinishDrag(true);
  });

  document.addEventListener('pointerdown', aiDockStartResize);
  document.addEventListener('pointerdown', aiDockStartDrag);
  document.addEventListener('pointermove', aiDockMoveResize);
  document.addEventListener('pointermove', aiDockDragMove);
  document.addEventListener('pointerup', aiDockEndResize);
  document.addEventListener('pointerup', aiDockEndDrag);
  document.addEventListener('pointercancel', aiDockEndResize);
  document.addEventListener('pointercancel', aiDockEndDrag);

  document.addEventListener('dblclick', (e) => {
    const target = e.target instanceof Element ? e.target : null;
    if (!target || !target.closest('[data-ai-dock-resize]')) return;
    e.preventDefault();
    aiDockResetSize();
    toast('已恢复默认窗口大小', 'ok', 1600);
  });

  document.addEventListener('input', (e) => {
    const target = e.target;
    if (target && target.id === 'aiDockInput') state.aiDock.draft = target.value;
  });

  document.addEventListener('keydown', (e) => {
    const target = e.target;
    if (aiDockKeyResize(e)) return;
    if (target && target.id === 'aiDockInput' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      sendAiDockMessage();
      return;
    }
    if (e.key === 'Escape' && state.aiDock.open) {
      if (document.querySelector('.confirm-layer') || document.querySelector('#modalRoot .modal')) return;
      closeAiDock();
    }
  });

  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (form instanceof HTMLFormElement && form.id === 'aiDockForm') {
      e.preventDefault();
      sendAiDockMessage();
    }
  });
}

ensureAiDock();

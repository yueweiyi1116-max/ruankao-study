'use strict';

/* =========================================================
   软考学习台 · 题库、答题会话、错题本
   ========================================================= */

/* =========================================================
   2. 题库管理
   ========================================================= */
async function renderQuestions(seq, query) {
  state.qSeq = seq;
  const f = state.qFilters;
  if (query && query.chapter) f.chapter_id = String(query.chapter);
  setHeader('题库管理', '题库与自建题目', `<button class="btn soft sm" data-action="start-practice" data-count="15">随机练习</button><button class="btn primary sm" data-action="open-question-form">新建题目</button>`);
  const chapterOptions = `<option value="">全部章节</option>` + state.chapters.map((c) => `<option value="${c.id}" ${String(c.id) === String(f.chapter_id) ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  const sourceOptions = `<option value="">全部来源</option>` + ['daily', 'weekly', 'mock', 'past_exam', 'user'].map((k) => `<option value="${k}" ${f.source_type === k ? 'selected' : ''}>${esc(SOURCE_LABEL[k] || k)}</option>`).join('');
  const typeOptions = `<option value="">全部题型</option>` + Object.entries(QTYPE_LABEL).map(([k, v]) => `<option value="${k}" ${f.question_type === k ? 'selected' : ''}>${v}</option>`).join('');
  viewEl().innerHTML = `
    <div class="card card-pad" style="margin-bottom:14px">
      <div class="filter-bar" style="margin-bottom:0">
        <input class="input" id="qSearch" placeholder="搜索题干、解析、来源或标签…" value="${esc(f.search)}">
        <select class="select" id="qChapter">${chapterOptions}</select>
        <select class="select" id="qSource">${sourceOptions}</select>
        <select class="select" id="qType">${typeOptions}</select>
        <label class="check-label"><input type="checkbox" id="qUnseen" ${f.unseen ? 'checked' : ''}> 只看未做</label>
        <label class="check-label"><input type="checkbox" id="qWrong" ${f.in_wrong ? 'checked' : ''}> 只看错题</label>
        <button class="btn ghost sm" data-action="reset-q-filters">重置</button>
      </div>
    </div>
    <div id="qResults">${loadingHtml('正在加载题库…')}</div>`;
  const onChange = () => {
    f.search = $('#qSearch').value;
    f.chapter_id = $('#qChapter').value;
    f.source_type = $('#qSource').value;
    f.question_type = $('#qType').value;
    f.unseen = $('#qUnseen').checked;
    f.in_wrong = $('#qWrong').checked;
    f.page = 1;
    loadQResults(seq);
  };
  $('#qSearch').addEventListener('input', debounce(onChange, 320));
  ['#qChapter', '#qSource', '#qType', '#qUnseen', '#qWrong'].forEach((sel) => $(sel).addEventListener('change', onChange));
  await loadQResults(seq);
}
async function loadQResults(seq) {
  if (seq !== state.qSeq) return;
  const f = state.qFilters;
  const params = { page: f.page, page_size: f.page_size, search: f.search, chapter_id: f.chapter_id, source_type: f.source_type, question_type: f.question_type };
  if (f.unseen) params.unseen = '1';
  if (f.in_wrong) params.in_wrong = '1';
  try {
    const data = await api('/api/questions' + qs(params));
    if (seq !== state.qSeq) return;
    const box = $('#qResults');
    if (!box) return;
    if (!data.items.length) {
      box.innerHTML = `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>没有符合条件的题目。<br>可以调整筛选条件，或新建一道题目。</div></div>`;
      return;
    }
    const cards = data.items.map((q) => {
      const opts = (q.options || []).map((o) => `<div><span class="q-option-key">${esc(o.key)}</span>${esc(o.text)}</div>`).join('');
      return `<div class="card q-card">
        <div class="q-head">
          <div class="q-stem"><span class="q-no">#${q.id}</span>${esc(q.stem)}</div>
          <div class="q-actions">
            <button class="btn soft sm" data-action="practice-question" data-qid="${q.id}">练这题</button>
            <button class="btn soft sm" data-action="ask-ai-question" data-qid="${q.id}">问 AI</button>
            <button class="btn ghost sm" data-action="edit-question" data-qid="${q.id}">编辑</button>
            <button class="btn danger xs" data-action="delete-question" data-qid="${q.id}">删除</button>
          </div>
        </div>
        <div class="q-meta">
          ${chapterBadge(q)} <span class="badge">${QTYPE_LABEL[q.question_type] || q.question_type}</span> ${sourceBadge(q.source_type)}
          <span class="badge ${q.importance === 'high' ? 'orange' : 'gray'}">${IMPORTANCE_LABEL[q.importance] || q.importance}</span>
          ${q.in_wrong_book ? '<span class="badge red">在错题本</span>' : ''}
          ${q.user_modified ? '<span class="badge gray">已编辑</span>' : ''}
          <span class="tiny muted">${q.source_name ? esc(q.source_name) : '自建'} · 已作答 ${q.attempt_count} 次 · 对 ${q.correct_count} 次</span>
        </div>
        <details class="wrong-details">
          <summary>查看选项、答案与解析</summary>
          ${opts ? `<div class="q-options">${opts}</div>` : ''}
          <div class="q-explain"><strong>参考答案：</strong>${esc((q.answer || []).join(' / ') || '未设置')}<br><strong>解析：</strong>${esc(q.explanation || '暂无解析')}</div>
        </details>
      </div>`;
    }).join('');
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    box.innerHTML = `<div class="list-stack">${cards}</div>
      <div class="pager">
        <button class="btn soft sm" data-action="q-page" data-page="${f.page - 1}" ${f.page <= 1 ? 'disabled' : ''}>上一页</button>
        <span>第 ${data.page} / ${pages} 页 · 共 ${data.total} 题</span>
        <button class="btn soft sm" data-action="q-page" data-page="${f.page + 1}" ${f.page >= pages ? 'disabled' : ''}>下一页</button>
      </div>`;
  } catch (err) {
    const box = $('#qResults');
    if (box) box.innerHTML = errorPanel(err);
  }
}
function openQuestionForm(q = null) {
  const isEdit = !!q;
  const chapterOpts = `<option value="">未分类</option>` + state.chapters.map((c) => `<option value="${c.id}" ${q && String(q.chapter_id) === String(c.id) ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  const typeOpts = Object.entries(QTYPE_LABEL).map(([k, v]) => `<option value="${k}" ${q && q.question_type === k ? 'selected' : ''}>${v}</option>`).join('');
  const answerVal = q ? (q.question_type === 'multiple' ? (q.answer || []).join('') : (q.answer || []).join(' / ')) : '';
  const optionsVal = q ? (q.options || []).map((o) => o.text).join('\n') : '';
  openModal(isEdit ? `编辑题目 #${q.id}` : '新建题目', `
    <form id="question-form" data-qid="${isEdit ? q.id : ''}">
      <div class="form-grid">
        <div class="field span-2"><label>题干</label><textarea class="textarea" id="qf-stem" required placeholder="请输入完整题干，支持换行">${esc(q?.stem || '')}</textarea></div>
        <div class="field"><label>题型</label><select class="select" id="qf-type">${typeOpts}</select></div>
        <div class="field"><label>章节</label><select class="select" id="qf-chapter">${chapterOpts}</select></div>
        <div class="field span-2"><label>选项 <small>每行一个；单选/多选按顺序自动标为 A、B、C…；判断题可留空</small></label><textarea class="textarea" id="qf-options" placeholder="A 选项内容\nB 选项内容">${esc(optionsVal)}</textarea></div>
        <div class="field span-2"><label>参考答案 <small>单选填 A；多选填 ABC；判断填 T 或 F；填空/主观题填写参考答案文本</small></label><input class="input" id="qf-answer" required value="${esc(answerVal)}"></div>
        <div class="field"><label>来源名称</label><input class="input" id="qf-source" value="${esc(q?.source_name || '我的题库')}"></div>
        <div class="field"><label>难度</label><select class="select" id="qf-difficulty">
          <option value="1" ${q && q.difficulty == 1 ? 'selected' : ''}>1 · 基础</option>
          <option value="2" ${!q || q.difficulty == 2 ? 'selected' : ''}>2 · 常规</option>
          <option value="3" ${q && q.difficulty == 3 ? 'selected' : ''}>3 · 提高</option>
        </select></div>
        <div class="field"><label>分值</label><input class="input" type="number" id="qf-score" min="0.5" step="0.5" value="${q?.score ?? 1}"></div>
        <div class="field"><label>重要度</label><select class="select" id="qf-importance">
          <option value="high" ${q && q.importance === 'high' ? 'selected' : ''}>高频重点</option>
          <option value="normal" ${!q || q.importance === 'normal' ? 'selected' : ''}>常规</option>
          <option value="low" ${q && q.importance === 'low' ? 'selected' : ''}>了解</option>
        </select></div>
        <div class="field span-2"><label>解析</label><textarea class="textarea" id="qf-explanation" placeholder="为什么选这个答案、容易错在哪里…">${esc(q?.explanation || '')}</textarea></div>
        <div class="field span-2"><label>标签 <small>用逗号分隔</small></label><input class="input" id="qf-tags" value="${esc((q?.tags || []).join(', '))}"></div>
      </div>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">${isEdit ? '保存修改' : '保存题目'}</button>
      </div>
    </form>`);
}
async function submitQuestionForm(form) {
  const qid = form.dataset.qid;
  const type = $('#qf-type').value;
  const options = $('#qf-options').value.split('\n').map((s) => s.trim()).filter(Boolean);
  const answerRaw = $('#qf-answer').value.trim();
  let answer;
  if (type === 'single' || type === 'judge') answer = [answerRaw.toUpperCase()];
  else if (type === 'multiple') answer = answerRaw.toUpperCase().replace(/[^A-Z]/g, '').split('');
  else answer = [answerRaw];
  const tags = $('#qf-tags').value.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
  const payload = {
    stem: $('#qf-stem').value.trim(),
    question_type: type,
    chapter_id: $('#qf-chapter').value ? Number($('#qf-chapter').value) : null,
    options,
    answer,
    explanation: $('#qf-explanation').value.trim(),
    source_name: $('#qf-source').value.trim(),
    difficulty: Number($('#qf-difficulty').value),
    score: Number($('#qf-score').value || 1),
    importance: $('#qf-importance').value,
    tags: tags.length ? tags : ['自建'],
  };
  try {
    if (qid) await api(`/api/questions/${qid}`, { method: 'PUT', body: payload });
    else await api('/api/questions', { method: 'POST', body: payload });
    closeModal(true);
    toast(qid ? '题目已更新' : '题目已加入题库');
    if (state.currentPage === 'questions') await loadQResults(state.qSeq);
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* =========================================================
   4. 答题会话
   ========================================================= */
function stopQuizTimer() {
  if (state.quiz && state.quiz.timer) clearInterval(state.quiz.timer);
  state.quiz = null;
}
async function renderSessionPage(id, seq) {
  if (!id) {
    setHeader('答题', '无效的答题记录', '');
    viewEl().innerHTML = errorPanel(new Error('缺少答题记录编号'));
    return;
  }
  const data = await api(`/api/sessions/${id}`);
  if (!isCurrent(seq)) return;
  if (data.status === 'completed') {
    renderSessionResult(data);
  } else {
    startQuiz(data);
  }
}
function startQuiz(data) {
  stopQuizTimer();
  let firstUnanswered = data.questions.findIndex((q) => !q.attempt);
  if (firstUnanswered < 0) firstUnanswered = 0;
  state.quiz = { sid: data.id, data, index: firstUnanswered, timer: null, drafts: {}, busy: false, pending: null };
  setHeader(`${data.mode_label || '练习'}`, data.title, `<button class="btn primary sm" data-action="quiz-submit">提交试卷</button><a class="btn soft sm" href="#/papers">返回套卷</a>`);
  viewEl().innerHTML = `
    <div class="quiz-head">
      <div><div class="quiz-sub" id="quizInfo"></div></div>
      <div class="btn-row"><span class="quiz-timer" id="quizTimer">00:00</span></div>
    </div>
    <div class="quiz-progress"><span id="quizProgressBar" style="width:0%"></span></div>
    <div class="quiz-layout">
      <aside class="card palette-card">
        <div class="palette-title"><span>题目导航</span><span id="quizPaletteCount"></span></div>
        <div class="palette" id="quizPalette"></div>
        <div class="palette-legend">
          <span><i class="legend-dot answered"></i>已答</span>
          <span><i class="legend-dot"></i>未答</span>
          <span><i class="legend-dot current"></i>当前</span>
        </div>
        <div class="palette-warning">点击题号可跳转。切换题目不会丢失已保存的作答，主观题请点击“保存作答”。</div>
        <div style="margin-top:12px"><button class="btn primary sm" style="width:100%" data-action="quiz-submit">提交试卷</button></div>
      </aside>
      <section class="card question-stage" id="quizStage"></section>
    </div>`;
  renderQuizQuestion();
  updateQuizTimer();
  state.quiz.timer = setInterval(updateQuizTimer, 1000);
}
function elapsedSeconds(startedAt) {
  if (!startedAt) return 0;
  const d = new Date(startedAt);
  if (Number.isNaN(d.getTime())) return 0;
  return Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
}
function updateQuizTimer() {
  const quiz = state.quiz;
  if (!quiz) return;
  const el = $('#quizTimer');
  if (el) el.textContent = fmtClock(elapsedSeconds(quiz.data.started_at));
}
function currentQuizQuestion() {
  const quiz = state.quiz;
  if (!quiz) return null;
  return quiz.data.questions[quiz.index];
}
function captureDraft() {
  const quiz = state.quiz;
  const q = currentQuizQuestion();
  if (!quiz || !q) return;
  if (q.question_type === 'fill' || q.question_type === 'short') {
    const ta = $('#quizTextInput');
    if (ta) quiz.drafts[q.id] = ta.value;
  }
}
function questionStemHtml(q) {
  return `<div class="q-text">${esc(q.stem)}</div>`;
}
function renderQuizQuestion() {
  const quiz = state.quiz;
  if (!quiz) return;
  const q = currentQuizQuestion();
  const total = quiz.data.questions.length;
  const answered = quiz.data.questions.filter((x) => !!x.attempt).length;
  const info = $('#quizInfo');
  if (info) info.textContent = `${quiz.data.mode_label || '练习'} · 第 ${quiz.index + 1} / ${total} 题 · 已答 ${answered} / ${total}`;
  const cEl = $('#quizPaletteCount');
  if (cEl) cEl.textContent = `${answered}/${total}`;
  const bar = $('#quizProgressBar');
  if (bar) bar.style.width = `${total ? Math.round(answered * 100 / total) : 0}%`;
  const palette = $('#quizPalette');
  if (palette) {
    palette.innerHTML = quiz.data.questions.map((x, i) => `<button class="pal-btn ${x.attempt ? 'answered' : ''} ${i === quiz.index ? 'current' : ''}" data-action="quiz-goto" data-index="${i}" title="第 ${i + 1} 题">${i + 1}</button>`).join('');
  }
  const stage = $('#quizStage');
  if (!stage || !q) return;
  const userAns = Array.isArray(q.attempt?.user_answer) ? q.attempt.user_answer : [];
  let answerArea = '';
  if (q.question_type === 'single' || q.question_type === 'multiple' || q.question_type === 'judge') {
    const chosen = new Set(userAns.map((x) => String(x)));
    const options = (q.options || []).map((o) => {
      const key = String(o.key);
      const sel = chosen.has(key) || chosen.has(key.toLowerCase()) || chosen.has(key.toUpperCase());
      return `<button type="button" class="choice ${sel ? 'selected' : ''}" data-action="quiz-choose" data-key="${esc(key)}">
        <span class="choice-key">${esc(key)}</span><span class="choice-text">${esc(o.text)}</span></button>`;
    }).join('');
    answerArea = `<div class="choices">${options}</div>
      <div class="quiz-hint">${q.question_type === 'multiple' ? '多选题：可选择多个选项，点击即保存' : '点击选项即自动保存'}</div>`;
  } else {
    const draft = quiz.drafts[q.id] !== undefined ? quiz.drafts[q.id] : userAns.join('\n');
    const isShort = q.question_type === 'short';
    answerArea = `<div class="short-input">
      ${isShort ? `<textarea class="textarea" id="quizTextInput" rows="6" placeholder="请写下你的答题要点…">${esc(draft)}</textarea>` : `<textarea class="textarea" id="quizTextInput" rows="2" placeholder="请输入答案…">${esc(draft)}</textarea>`}
      </div>
      <div class="btn-row" style="margin-bottom:14px"><button class="btn primary soft sm" type="button" data-action="quiz-save-text">保存作答</button><span class="save-status ${q.attempt ? 'ok' : ''}">${q.attempt ? '已保存' : '尚未保存'}</span></div>`;
  }
  stage.innerHTML = `
    <div class="question-stage-top">
      <span class="badge teal">第 ${quiz.index + 1} 题</span>
      <span class="badge">${QTYPE_LABEL[q.question_type] || q.question_type}</span>
      ${chapterBadge(q)}
      <span class="badge gold">${fmtScore(q.score)} 分</span>
      <span class="save-status ${q.attempt ? 'ok' : ''}" style="margin-left:auto">${q.attempt ? '已保存' : '未作答'}</span>
    </div>
    ${questionStemHtml(q)}
    ${answerArea}
    <div class="quiz-nav">
      <button class="btn soft sm" type="button" data-action="quiz-prev" ${quiz.index === 0 ? 'disabled' : ''}>← 上一题</button>
      <span class="tiny muted">${q.source_name ? esc(q.source_name) : ''}</span>
      <div class="btn-row">
        <button class="btn soft sm" type="button" data-action="quiz-next" ${quiz.index >= total - 1 ? 'disabled' : ''}>下一题 →</button>
        <button class="btn primary sm" type="button" data-action="quiz-submit">提交试卷</button>
      </div>
    </div>`;
}
async function saveQuizAnswer(q, answer) {
  const quiz = state.quiz;
  if (!quiz) return false;
  const prev = q.attempt;
  try {
    const res = await api(`/api/sessions/${quiz.sid}/answer`, { method: 'POST', body: { question_id: q.id, answer } });
    q.attempt = res.attempt;
    return true;
  } catch (err) {
    q.attempt = prev;
    toast(err.message, 'error');
    return false;
  }
}
async function quizChoose(key) {
  const quiz = state.quiz;
  if (!quiz || quiz.busy) return;
  const q = currentQuizQuestion();
  if (!q) return;
  quiz.busy = true;
  const prev = q.attempt;
  try {
    let ans;
    if (q.question_type === 'multiple') {
      const cur = new Set((q.attempt?.user_answer || []).map(String));
      if (cur.has(key)) cur.delete(key); else cur.add(key);
      ans = Array.from(cur).sort();
    } else {
      ans = [key];
    }
    q.attempt = { ...(q.attempt || {}), user_answer: ans };
    renderQuizQuestion();
    quiz.pending = saveQuizAnswer(q, ans);
    const ok = await quiz.pending;
    if (!ok) q.attempt = prev;
    renderQuizQuestion();
  } finally {
    quiz.pending = null;
    quiz.busy = false;
  }
}
async function quizSaveText() {
  const quiz = state.quiz;
  if (!quiz || quiz.busy) return;
  const q = currentQuizQuestion();
  if (!q) return;
  const ta = $('#quizTextInput');
  const text = ta ? ta.value : '';
  quiz.drafts[q.id] = text;
  quiz.busy = true;
  try {
    quiz.pending = saveQuizAnswer(q, [text]);
    const ok = await quiz.pending;
    if (ok) toast('作答已保存', 'ok', 1400);
    renderQuizQuestion();
  } finally {
    quiz.pending = null;
    quiz.busy = false;
  }
}
async function flushDrafts() {
  const quiz = state.quiz;
  if (!quiz) return;
  captureDraft();
  for (const q of quiz.data.questions) {
    if ((q.question_type === 'fill' || q.question_type === 'short') && quiz.drafts[q.id] !== undefined) {
      const draft = quiz.drafts[q.id];
      const savedText = (q.attempt?.user_answer || []).join('\n');
      if (draft !== savedText && (draft.trim() !== '' || q.attempt)) {
        await saveQuizAnswer(q, [draft]);
      }
    }
  }
}
async function goQuiz(index) {
  const quiz = state.quiz;
  if (!quiz) return;
  if (index < 0 || index >= quiz.data.questions.length) return;
  // 切题时等待正在保存的作答，避免快速点“下一题”时丢失上一题或忽略下一题点击。
  if (quiz.busy && quiz.pending) await quiz.pending;
  captureDraft();
  quiz.index = index;
  renderQuizQuestion();
}
let quizSubmitInFlight = false;
async function submitQuiz() {
  const quiz = state.quiz;
  if (!quiz || quizSubmitInFlight) return;
  quizSubmitInFlight = true;
  try {
    if (quiz.busy && quiz.pending) await quiz.pending;
    captureDraft();
    const total = quiz.data.questions.length;
    const answered = quiz.data.questions.filter((q) => q.attempt).length;
    const unsavedDrafts = quiz.data.questions.filter((q) => (q.question_type === 'fill' || q.question_type === 'short') && quiz.drafts[q.id] !== undefined && quiz.drafts[q.id].trim() !== '' && quiz.drafts[q.id] !== (q.attempt?.user_answer || []).join('\n')).length;
    const missing = total - answered;
    if (missing > 0) {
      const ok = await uiConfirm(
        `还有 ${missing} 题未作答${unsavedDrafts ? `（其中 ${unsavedDrafts} 题已输入但未保存）` : ''}，仍要提交吗？`,
        { title: '提交试卷', okText: '仍然提交', cancelText: '继续作答' }
      );
      if (!ok) return;
    }
    await flushDrafts();
    const beforeToday = quiz.data.task_id ? await snapshotTodayTasks() : null;
    const data = await api(`/api/sessions/${quiz.sid}/submit`, { method: 'POST' });
    stopQuizTimer();
    toast('试卷已提交，已自动判分并更新错题本');
    renderSessionResult(data);
    if (beforeToday) await notifyNewlyCompletedTodayTasks(beforeToday);
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    quizSubmitInFlight = false;
  }
}
function normJudgeKey(v) {
  const s = String(v ?? '').trim().toLowerCase();
  if (['t', 'true', '1', '对', '正确', '√', 'yes', '是'].includes(s)) return 'T';
  if (['f', 'false', '0', '错', '错误', '×', 'no', '否'].includes(s)) return 'F';
  return s.toUpperCase();
}
function renderChoicesReview(q) {
  const isJudge = q.question_type === 'judge';
  const norm = isJudge ? normJudgeKey : (v) => String(v ?? '').trim().toUpperCase();
  const correct = new Set((q.answer || []).map(norm));
  const user = new Set((q.attempt?.user_answer || []).map(norm));
  if (!q.options || !q.options.length) return '';
  return `<div class="choices">${q.options.map((o) => {
    const key = norm(o.key);
    const isCorrect = correct.has(key);
    const isUser = user.has(key);
    const cls = isCorrect ? 'correct' : isUser ? 'wrong' : '';
    return `<div class="choice ${cls}" style="cursor:default">
      <span class="choice-key">${esc(o.key)}</span>
      <span class="choice-text">${esc(o.text)}</span>
      ${isCorrect ? '<span class="badge green" style="margin-left:auto">正确答案</span>' : ''}
      ${isUser && !isCorrect ? '<span class="badge red" style="margin-left:auto">你的选择</span>' : ''}
    </div>`;
  }).join('')}</div>`;
}
const evaluationInFlight = new Set();
function resultPageShows(sid) {
  if (Number(state.resultSid) !== Number(sid)) return false;
  const m = String(location.hash || '').match(/^#\/session\/(\d+)/);
  return !!m && Number(m[1]) === Number(sid);
}
function evalTrendInfo(cmp) {
  if (!cmp || !cmp.available) return { label: '首次测评 · 建立基线', cls: 'teal', icon: '◎' };
  const delta = Number(cmp.delta_score_pct || 0);
  if (delta > 0) return { label: `较上一阶段有进步 ${delta > 0 ? '+' : ''}${fmtScore(delta)} 分`, cls: 'green', icon: '↑' };
  if (delta < 0) return { label: `较上一阶段回落 ${fmtScore(delta)} 分`, cls: 'red', icon: '↓' };
  return { label: '与上一阶段基本持平', cls: 'gray', icon: '→' };
}
function renderSessionEvaluation(data) {
  const sid = Number(data.id);
  const ar = data.archive || {};
  const snap = ar.snapshot || {};
  const status = data.evaluation_status || ar.evaluation_status || '';
  const md = data.evaluation_md || ar.evaluation_md || '';
  const error = data.evaluation_error || ar.evaluation_error || '';
  const meta = data.evaluation_meta || ar.evaluation_meta || {};
  const cmp = snap.comparison || {};
  const weak = snap.weak_chapters || [];
  const statusMap = {
    done: ['已生成', 'green'], pending: ['AI 生成中', 'gold'], failed: ['生成失败', 'red'],
    stale: ['评分已变更 · 待更新', 'orange'], '': ['未生成', 'gray'],
  };
  const [statusText, statusCls] = statusMap[status] || [status, 'gray'];
  const busy = status === 'pending' || evaluationInFlight.has(sid);
  const actionText = busy ? '生成中…' : status === 'done' ? '重新生成' : status === 'failed' ? '重试生成' : status === 'stale' ? '更新评价' : '生成评价';
  const prev = cmp.previous || null;
  let cmpHtml;
  if (cmp.available) {
    const t = evalTrendInfo(cmp);
    const prevAcc = prev && prev.objective_accuracy !== null && prev.objective_accuracy !== undefined ? `${fmtScore(prev.objective_accuracy)}%` : '—';
    const curAcc = cmp.current_objective_accuracy !== null && cmp.current_objective_accuracy !== undefined ? `${fmtScore(cmp.current_objective_accuracy)}%` : '—';
    const dAcc = cmp.delta_objective_accuracy === null || cmp.delta_objective_accuracy === undefined
      ? '' : `${Number(cmp.delta_objective_accuracy) > 0 ? '+' : ''}${fmtScore(cmp.delta_objective_accuracy)} 个百分点`;
    const dScore = cmp.delta_score_pct === null || cmp.delta_score_pct === undefined
      ? '' : `${Number(cmp.delta_score_pct) > 0 ? '+' : ''}${fmtScore(cmp.delta_score_pct)} 个百分点`;
    cmpHtml = `<div class="eval-compare ${cmp.improved === true ? 'up' : cmp.improved === false ? 'down' : ''}">
      <div class="eval-compare-head">
        <span class="badge ${t.cls}">${t.icon} ${esc(t.label)}</span>
        <span class="small muted">上一阶段：${esc(prev?.title || '未命名')} · ${esc(prev?.mode_label || '')} · ${fmtDateTime(prev?.completed_at)}</span>
      </div>
      <div class="eval-metrics">
        <div class="eval-metric"><span>得分率</span><b>${fmtScore(prev?.score_pct ?? 0)}% → ${fmtScore(cmp.current_score_pct ?? 0)}%</b><em>${esc(dScore)}</em></div>
        <div class="eval-metric"><span>客观正确率</span><b>${prevAcc} → ${curAcc}</b><em>${esc(dAcc)}</em></div>
      </div>
      <p class="eval-summary-text">${esc(cmp.summary || '')}</p>
    </div>`;
  } else {
    cmpHtml = `<div class="eval-compare first">
      <div class="eval-compare-head"><span class="badge teal">◎ 首次测评 · 建立基线</span></div>
      <p class="eval-summary-text">${esc(cmp.summary || '这是首次完成测评，暂无上一阶段数据可供对比。本次成绩将作为后续进步对比的基线。')}</p>
    </div>`;
  }
  const weakHtml = weak.length
    ? `<div class="eval-weak"><div class="label">知识薄弱点 / 需要加强的章节</div><div class="eval-weak-list">${weak.slice(0, 8).map((c) => {
        const acc = c.objective_accuracy === null || c.objective_accuracy === undefined ? '—' : `${fmtScore(c.objective_accuracy)}%`;
        const reasons = [];
        if (Number(c.objective_wrong) > 0) reasons.push(`错/未答 ${c.objective_wrong}`);
        if (Number(c.unanswered) > 0) reasons.push(`未作答 ${c.unanswered}`);
        if (Number(c.subjective_pending) > 0) reasons.push(`主观待自评 ${c.subjective_pending}`);
        return `<span class="badge orange">${esc(c.chapter_name || '未分类')} · 客观正确率 ${acc}${reasons.length ? ` · ${reasons.join(' / ')}` : ''}</span>`;
      }).join('')}</div></div>`
    : `<div class="eval-weak"><div class="label">知识薄弱点 / 需要加强的章节</div><div class="small muted">本次客观题没有发现明显薄弱章节${snap.weak_items?.length ? '，但仍有少量待加强条目。' : '，继续巩固即可。'}</div></div>`;
  const routeMeta = (meta.route_name || meta.model)
    ? `<span>模型：${esc(meta.route_name || '')}${meta.model ? ` · ${esc(meta.model)}` : ''}</span>` : '';
  const latencyMeta = meta.latency_ms !== undefined && meta.latency_ms !== null
    ? `<span>生成耗时 ${fmtDuration(Math.max(1, Math.round(Number(meta.latency_ms) / 1000)))}</span>` : '';
  const evalAt = data.evaluation_at || ar.evaluation_at;
  let bodyHtml;
  if (md) bodyHtml = `<div class="eval-md md">${mdToHtml(md)}</div>`;
  else if (busy) bodyHtml = `<div class="eval-wait"><span class="spinner" aria-hidden="true"></span><div><b>${status === 'pending' ? 'AI 正在阅读本次答题归档并生成评价…' : '正在生成 AI 评价…'}</b><div class="small muted">评价包含薄弱点、较上一阶段进步、强化建议与老师评语，通常需要数秒。生成期间可以先查看下方题目解析。</div></div></div>`;
  else bodyHtml = `<div class="eval-empty"><div>还没有 AI 评价。提交后系统会自动基于本次归档生成，也可以点击右上角“${actionText}”。</div></div>`;
  return `<section class="card eval-card" id="result-evaluation" data-eval-sid="${sid}" data-eval-status="${esc(status || 'empty')}">
    <div class="eval-head">
      <div>
        <div class="eyebrow">AI 学习评价 · 已归档</div>
        <h2>薄弱点诊断与阶段性反馈</h2>
      </div>
      <div class="btn-row" style="flex-shrink:0">
        <span class="badge ${statusCls}">${esc(statusText)}</span>
        <button class="btn ${status === 'done' ? 'soft' : 'primary'} sm" data-action="session-evaluate" data-id="${sid}" ${busy ? 'disabled' : ''}>${esc(actionText)}</button>
      </div>
    </div>
    ${cmpHtml}
    ${weakHtml}
    ${bodyHtml}
    ${error ? `<div class="eval-error"><b>AI 评价生成失败：</b>${esc(error)}<div class="tiny muted" style="margin-top:4px">交卷结果和归档不受影响；修复模型路由后点击右上角“重试生成”即可。</div></div>` : ''}
    <div class="eval-foot">
      ${routeMeta}${latencyMeta}${evalAt ? `<span>生成于 ${fmtDateTime(evalAt)}</span>` : ''}<span>归档于 ${fmtDateTime(ar.created_at || data.archived_at)}</span>
    </div>
  </section>`;
}
async function requestSessionEvaluation(sid, opts = {}) {
  sid = Number(sid);
  if (!sid || evaluationInFlight.has(sid)) return null;
  evaluationInFlight.add(sid);
  try {
    const res = await api(`/api/sessions/${sid}/evaluate`, { method: 'POST', body: {} });
    // 渲染完成态前先释放 in-flight 标记，否则“重新生成/重试”按钮会停留在禁用状态。
    evaluationInFlight.delete(sid);
    if (resultPageShows(sid)) renderSessionResult(res, { autoEvaluate: false });
    if (!opts.silent) {
      if (res.evaluation_status === 'done') toast('AI 评价已生成并归档');
      else toast('AI 评价生成失败，可在评价区重试', 'error');
    }
    return res;
  } catch (err) {
    evaluationInFlight.delete(sid);
    toast(err.message || 'AI 评价生成失败', 'error');
    if (resultPageShows(sid)) {
      try {
        const fresh = await api(`/api/sessions/${sid}`);
        if (resultPageShows(sid)) renderSessionResult(fresh, { autoEvaluate: false });
      } catch (e) { /* keep current view */ }
    }
    return null;
  } finally {
    evaluationInFlight.delete(sid);
  }
}
function wrongDecisionKey(sid, qid) {
  return `${sid}:${qid}`;
}
function wrongDecisionBoxHtml(sid, qid) {
  const decision = (state.wrongDecisions || {})[wrongDecisionKey(sid, qid)];
  const removeBtn = `<button type="button" class="btn soft xs" data-action="result-wrong-remove" data-sid="${sid}" data-qid="${qid}">移出错题本</button>`;
  if (decision === 'removed') {
    return `<div class="wrong-decision-box is-removed" data-wrong-decision data-sid="${sid}" data-qid="${qid}">
      <span class="wrong-decision-text">已从错题本移除，不再参与错题复习。</span>
    </div>`;
  }
  if (decision === 'kept') {
    return `<div class="wrong-decision-box is-kept" data-wrong-decision data-sid="${sid}" data-qid="${qid}">
      <span class="wrong-decision-text">已选择保留在错题本，继续按间隔复习规则巩固。</span>
      ${removeBtn}
    </div>`;
  }
  return `<div class="wrong-decision-box" data-wrong-decision data-sid="${sid}" data-qid="${qid}">
    <div class="wrong-decision-text"><strong>这道题答对了。</strong> 它目前在错题本中，是否移出？</div>
    <div class="btn-row">
      <button type="button" class="btn primary xs" data-action="result-wrong-remove" data-sid="${sid}" data-qid="${qid}">移出错题本</button>
      <button type="button" class="btn soft xs" data-action="result-wrong-keep" data-sid="${sid}" data-qid="${qid}">保留在错题本</button>
    </div>
  </div>`;
}
function refreshWrongDecisionBox(sid, qid) {
  const box = document.querySelector(`.wrong-decision-box[data-sid="${sid}"][data-qid="${qid}"]`);
  if (box) box.outerHTML = wrongDecisionBoxHtml(sid, qid);
}
function bulkWrongTargets(sid) {
  return (state.resultQuestions || []).filter((q) =>
    q.attempt && q.attempt.is_correct === true && q.in_wrong_book
    && (state.wrongDecisions || {})[wrongDecisionKey(sid, q.id)] !== 'removed'
  );
}
function wrongBulkBoxHtml(sid) {
  const correctWrong = (state.resultQuestions || []).filter((q) => q.attempt && q.attempt.is_correct === true && q.in_wrong_book);
  if (!correctWrong.length) return '';
  const targets = bulkWrongTargets(sid);
  if (!targets.length) {
    return `<div class="wrong-bulk-box is-done" data-wrong-bulk data-sid="${sid}">
      <div class="wrong-bulk-main"><strong>已全部移出错题本</strong><span>本次答对的 ${correctWrong.length} 道错题已移出；题目和答题记录仍会保留，需要时可以重新加入。</span></div>
    </div>`;
  }
  return `<div class="wrong-bulk-box" data-wrong-bulk data-sid="${sid}">
    <div class="wrong-bulk-main"><strong>答对的错题可一键移出</strong><span>本次有 ${targets.length} 道答对的题仍在错题本中。确认已经掌握后，可以把它们全部移出；题目和答题记录会保留。</span></div>
    <button type="button" class="btn primary sm" data-action="result-wrong-remove-correct" data-sid="${sid}">把答对的 ${targets.length} 题全部移出</button>
  </div>`;
}
function refreshWrongBulkBox(sid) {
  const box = document.querySelector(`.wrong-bulk-box[data-sid="${sid}"]`);
  if (box) box.outerHTML = wrongBulkBoxHtml(sid);
}
function renderSessionResult(data, options = {}) {
  const fromWrong = state.sessionFrom === 'wrong' || data.mode === 'review' || data.mode === 'wrong';
  setHeader('答题结果', data.title, `${fromWrong ? '<a class="btn soft sm" href="#/wrong">回到错题本</a>' : ''}<a class="btn soft sm" href="#/papers">返回套卷</a><a class="btn soft sm" href="#/history">答题记录</a>`);
  state.resultSid = Number(data.id);
  state.resultQuestions = data.questions || [];
  const sid = Number(data.id);
  const total = Number(data.total_score || 0);
  const earned = Number(data.earned_score || 0);
  const pct = total > 0 ? Math.round(earned * 100 / total) : 0;
  const objectiveAcc = data.objective_count ? Math.round(data.objective_correct * 100 / data.objective_count) : null;
  const questionsHtml = data.questions.map((q, idx) => {
    const att = q.attempt;
    const userAns = att?.user_answer || [];
    const isShort = q.question_type === 'short';
    let statusBadge;
    if (isShort) {
      if (!att || att.self_score === null || att.self_score === undefined) statusBadge = '<span class="badge gold">待自评</span>';
      else statusBadge = att.is_correct ? `<span class="badge green">已自评 · 满分</span>` : `<span class="badge orange">已自评 ${fmtScore(att.self_score)} / ${fmtScore(att.max_score)} 分</span>`;
    } else if (!att) {
      statusBadge = '<span class="badge gray">未作答</span>';
    } else {
      statusBadge = att.is_correct ? '<span class="badge green">答对</span>' : '<span class="badge red">答错</span>';
    }
    const userText = userAns.length ? userAns.join(q.question_type === 'multiple' ? '' : ' / ') : '未作答';
    const correctText = (q.answer || []).join(' / ') || '—';
    const choicesHtml = q.question_type === 'single' || q.question_type === 'multiple' || q.question_type === 'judge'
      ? renderChoicesReview(q) : '';
    const maxScore = Number(att?.max_score ?? q.score ?? 1);
    const currentSelf = att?.self_score !== null && att?.self_score !== undefined ? att.self_score : (isShort ? '' : (att?.score ?? 0));
    const canRemoveWrong = !!(att && att.is_correct === true && q.in_wrong_book);
    return `<div class="card result-q" data-result-qid="${q.id}">
      <div class="result-q-head">
        <div class="btn-row">
          <span class="badge teal">第 ${idx + 1} 题</span>
          <span class="badge">${QTYPE_LABEL[q.question_type] || q.question_type}</span>
          ${chapterBadge(q)}
          ${statusBadge}
        </div>
        <div class="btn-row" style="flex-shrink:0">
          <button class="btn ghost xs" data-action="ask-ai-question" data-qid="${q.id}">问 AI</button>
          <span class="small muted">得分 ${fmtScore(att?.score ?? 0)} / ${fmtScore(maxScore)}</span>
        </div>
      </div>
      ${questionStemHtml(q)}
      ${choicesHtml}
      <div class="answer-block"><span class="label">你的答案：</span>${esc(userText)}</div>
      <div class="answer-block"><span class="label">参考答案：</span>${esc(correctText)}</div>
      ${q.explanation ? `<div class="q-explain" style="margin-top:10px"><strong>解析：</strong>${esc(q.explanation)}</div>` : ''}
      ${canRemoveWrong ? wrongDecisionBoxHtml(sid, q.id) : ''}
      <details class="self-grade" ${isShort && (!att || att.self_score === null || att.self_score === undefined) ? 'open' : ''}>
        <summary>自主评分 / 改分（当前 ${fmtScore(att?.self_score ?? att?.score ?? 0)} / ${fmtScore(maxScore)} 分）</summary>
        <form class="grade-form" data-sid="${data.id}" data-qid="${q.id}">
          <div class="grade-hint">自评分范围 0–${fmtScore(maxScore)}。主观题请对照参考答案与要点自评；满分视为掌握，未满分视为待强化。</div>
          <div class="self-grade-row">
            <input class="input" type="number" name="self_score" min="0" max="${maxScore}" step="0.5" value="${currentSelf === '' ? '' : esc(currentSelf)}" placeholder="得分" required>
            <span class="small muted">/ ${fmtScore(maxScore)} 分</span>
            <input class="input comment" name="comment" placeholder="评语：漏了哪个要点？（可选）" value="${esc(att?.self_comment || '')}">
            <button class="btn primary sm" type="submit">保存评分</button>
          </div>
        </form>
      </details>
    </div>`;
  }).join('');
  viewEl().innerHTML = `
    <div class="card result-summary">
      <div class="score-ring" style="--pct:${Math.min(100, pct)}">
        <div class="score-ring-inner">${fmtScore(earned)}<small>/ ${fmtScore(total)} 分</small></div>
      </div>
      <div class="result-main">
        <h2>${esc(data.title)}</h2>
        <div class="btn-row" style="margin-bottom:8px">
          <span class="badge teal">${esc(data.mode_label || '')}</span>
          <span class="badge ${pct >= 80 ? 'green' : pct >= 60 ? 'gold' : 'red'}">得分率 ${pct}%</span>
          ${data.paper ? `<span class="badge">${esc(data.paper.title || '')}</span>` : ''}
        </div>
        <div class="result-facts">
          <span>客观题正确 <b>${data.objective_correct}</b> / ${data.objective_count}${objectiveAcc === null ? '' : `（${objectiveAcc}%）`}</span>
          <span>用时 <b>${fmtDuration(data.time_spent_seconds || data.elapsed_seconds)}</b></span>
          <span>作答 <b>${data.answered_count}</b> / ${data.questions.length} 题</span>
          <span>提交于 <b>${fmtDateTime(data.completed_at)}</b></span>
        </div>
        <div class="btn-row" style="margin-top:12px">
          ${data.paper_id ? `<button class="btn primary sm" data-action="start-paper" data-id="${data.paper_id}">再做一次</button>` : ''}
          ${fromWrong ? `<a class="btn soft sm" href="#/wrong">回到错题本</a>` : ''}
          <a class="btn soft sm" href="#/history">查看全部记录</a>
          <button class="btn soft sm" data-action="scroll-eval">查看 AI 评价 ↓</button>
        </div>
      </div>
    </div>
    ${wrongBulkBoxHtml(sid)}
    <p class="small muted" style="margin: 0 0 12px 4px">错题已自动进入错题本；答对的错题可在上方选择移出，主观题请展开下方“自主评分”填写得分与评语。</p>
    <div class="list-stack">${questionsHtml}</div>
    ${renderSessionEvaluation(data)}`;
  const evalStatus = data.evaluation_status || data.archive?.evaluation_status || '';
  if (options.autoEvaluate !== false && evalStatus === 'pending') {
    requestSessionEvaluation(data.id, { silent: false });
  }
}

/* =========================================================
   5. 错题本
   ========================================================= */
function wrongFilteredItems(data) {
  const f = state.wrongTab;
  const chapterFilter = state.wrongChapter;
  return (data.items || []).filter((it) => {
    if (f === 'pending' && it.status === 'mastered') return false;
    if (f === 'due' && !it.due) return false;
    if (f === 'mastered' && it.status !== 'mastered') return false;
    if (chapterFilter && String(it.question.chapter_id) !== String(chapterFilter)) return false;
    return true;
  });
}
async function renderWrong(seq, query) {
  if (query && query.tab) state.wrongTab = query.tab;
  const data = await api('/api/wrong-book');
  if (!isCurrent(seq)) return;
  const f = state.wrongTab;
  const chapterFilter = state.wrongChapter;
  const items = wrongFilteredItems(data);
  state.wrongItems = items.map((it) => Number(it.question.id));
  const dueReviewBtn = data.due
    ? `<button class="btn primary sm" data-action="start-review" data-mode="review">开始今日到期复习（${data.due}）</button>`
    : `<button class="btn primary sm" data-action="start-review" data-mode="review" disabled title="今天没有到期错题">开始今日到期复习（0）</button>`;
  setHeader('错题本', '错题复盘与间隔复习', `<button class="btn soft sm" data-action="start-review" data-mode="wrong">全部错题练习</button>${dueReviewBtn}`);
  const tabs = [
    ['pending', `待复习 ${data.pending}`], ['due', `今日到期 ${data.due}`], ['mastered', `已掌握 ${data.mastered}`], ['all', `全部 ${data.total}`],
  ].map(([k, label]) => `<button class="tab ${f === k ? 'active' : ''}" data-action="wrong-tab" data-tab="${k}">${label}</button>`).join('');
  const chapterOpts = `<option value="">全部章节</option>` + state.chapters.map((c) => `<option value="${c.id}" ${String(c.id) === String(chapterFilter) ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  const cards = items.map((it) => {
    const q = it.question;
    const opts = (q.options || []).map((o) => `<div><span class="q-option-key">${esc(o.key)}</span>${esc(o.text)}</div>`).join('');
    const nextText = it.status === 'mastered' ? `已掌握于 ${fmtDateTime(it.mastered_at)}` : (it.next_review_at ? `下次复习 ${fmtDateTime(it.next_review_at)}` : '可随时复习');
    return `<div class="card wrong-card">
      <div class="wrong-top">
        <div class="wrong-stem">${esc(q.stem)}</div>
        <div class="btn-row" style="flex-shrink:0">
          ${it.due && it.status !== 'mastered' ? '<span class="badge orange">今日到期</span>' : (it.status === 'mastered' ? '<span class="badge green">已掌握</span>' : '<span class="badge gold">待复习</span>')}
        </div>
      </div>
      <div class="wrong-meta">
        <span class="badge">${esc(q.chapter_name || '未分类')}</span>
        <span class="badge">${QTYPE_LABEL[q.question_type] || q.question_type}</span>
        <span class="badge gray">复习阶段 ${it.stage} / 5</span>
        <span class="tiny muted">${esc(q.source_name || '')}</span>
      </div>
      <div class="wrong-schedule">
        <span>收录 ${fmtDateTime(it.added_at)}</span><span>已复习 ${it.review_count} 次</span><span>连续答对 ${it.correct_streak} 次</span><span>${esc(nextText)}</span>
      </div>
      ${it.reason || it.note ? `<div class="wrong-note">${it.reason ? `错因：${esc(it.reason)}` : ''}${it.reason && it.note ? '\n' : ''}${it.note ? `笔记：${esc(it.note)}` : ''}</div>` : ''}
      <details class="wrong-details">
        <summary>查看选项、答案与解析</summary>
        ${opts ? `<div class="q-options">${opts}</div>` : ''}
        <div class="q-explain"><strong>参考答案：</strong>${esc((q.answer || []).join(' / ') || '—')}<br><strong>解析：</strong>${esc(q.explanation || '暂无解析')}</div>
      </details>
      <div class="wrong-actions">
        <button class="btn soft sm" data-action="wrong-view" data-qid="${q.id}">查看</button>
        <button class="btn primary sm" data-action="wrong-practice" data-qid="${q.id}" data-mastered="${it.status === 'mastered' ? '1' : '0'}">练习此题</button>
        <button class="btn soft sm" data-action="wrong-edit" data-qid="${q.id}">编辑错因 / 笔记</button>
        <button class="btn soft sm" data-action="ask-ai-wrong" data-qid="${q.id}">问 AI</button>
        ${it.status === 'mastered' ? `<button class="btn soft sm" data-action="wrong-reset" data-qid="${q.id}">重新加入复习</button>` : `<button class="btn soft sm" data-action="wrong-mastered" data-qid="${q.id}">标记已掌握</button>`}
        <button class="btn danger sm" data-action="wrong-delete" data-qid="${q.id}">移除</button>
      </div>
    </div>`;
  }).join('');
  viewEl().innerHTML = `
    <div class="mini-stats">
      <div class="card mini-stat"><div class="n">${data.pending}</div><div class="t">待掌握错题</div></div>
      <div class="card mini-stat"><div class="n" style="color:var(--terracotta)">${data.due}</div><div class="t">今日到期待复习</div></div>
      <div class="card mini-stat"><div class="n" style="color:var(--green)">${data.mastered}</div><div class="t">已掌握</div></div>
      <div class="card mini-stat"><div class="n">${data.total}</div><div class="t">累计收录</div></div>
    </div>
    <div class="filter-bar">
      <div class="tabs" style="margin:0">${tabs}</div>
      <select class="select sm" id="wrongChapter" style="margin-left:auto">${chapterOpts}</select>
    </div>
    ${items.length ? `<div class="list-stack">${cards}</div>` : `<div class="card card-pad"><div class="empty"><div class="empty-mark">✓</div>${f === 'due' ? '今天没有到期的错题，可以做一组新的练习。' : f === 'mastered' ? '还没有标记为已掌握的知识点题目。' : '这个分类下暂无错题。'}<div style="margin-top:12px"><button class="btn primary sm" data-action="start-practice" data-count="15">随机练习 15 题</button></div></div></div>`}
    <p class="small muted" style="margin-top:14px">复习规则：答对后按 1 → 3 → 7 → 14 → 30 天的间隔安排下次复习；连续答对 5 次后需再复习一轮即标记为掌握。答错则重置阶段，从 1 天后重新开始。</p>`;
  $('#wrongChapter')?.addEventListener('change', (e) => { state.wrongChapter = e.target.value; resolveRoute(); });
}
let wrongViewerSeq = 0;
async function openWrongViewer(qid) {
  const seq = ++wrongViewerSeq;
  let data;
  try { data = await api('/api/wrong-book'); } catch (err) { toast(err.message, 'error'); return; }
  if (seq !== wrongViewerSeq) return;
  let list = wrongFilteredItems(data);
  let idx = list.findIndex((it) => Number(it.question.id) === Number(qid));
  if (idx < 0) {
    list = data.items || [];
    idx = list.findIndex((it) => Number(it.question.id) === Number(qid));
  }
  state.wrongItems = list.map((it) => Number(it.question.id));
  const it = idx >= 0 ? list[idx] : null;
  if (!it) { closeModal(true); toast('该题已不在错题本中', 'warn'); return; }
  const q = it.question;
  const total = list.length;
  const prev = total > 1 ? list[(idx - 1 + total) % total] : null;
  const next = total > 1 ? list[(idx + 1) % total] : null;
  const opts = (q.options || []).map((o) => `<div><span class="q-option-key">${esc(o.key)}</span>${esc(o.text)}</div>`).join('');
  const nextText = it.status === 'mastered' ? `已掌握于 ${fmtDateTime(it.mastered_at)}` : (it.next_review_at ? `下次复习 ${fmtDateTime(it.next_review_at)}` : '可随时复习');
  const pos = `第 ${idx + 1} / ${total} 题${state.wrongChapter ? ' · 当前筛选' : ''}`;
  openModal('错题详情', `
    <div class="wrong-viewer" data-wrong-viewer="1" data-qid="${q.id}">
      <div class="wrong-nav" aria-label="错题切换">
        <button type="button" class="btn soft sm" data-action="wrong-view" data-qid="${prev ? prev.question.id : ''}" ${prev ? '' : 'disabled'}>← 上一题</button>
        <span class="wrong-nav-pos">${pos}</span>
        <button type="button" class="btn soft sm" data-action="wrong-view" data-qid="${next ? next.question.id : ''}" ${next ? '' : 'disabled'}>下一题 →</button>
      </div>
      <div class="wrong-viewer-head">
        ${it.due && it.status !== 'mastered' ? '<span class="badge orange">今日到期</span>' : (it.status === 'mastered' ? '<span class="badge green">已掌握</span>' : '<span class="badge gold">待复习</span>')}
        <span class="badge">${esc(q.chapter_name || '未分类')}</span>
        <span class="badge">${QTYPE_LABEL[q.question_type] || q.question_type}</span>
        <span class="badge gray">复习阶段 ${it.stage} / 5</span>
        <span class="tiny muted">${esc(q.source_name || '')}</span>
      </div>
      <div class="wrong-viewer-stem">${esc(q.stem)}</div>
      <div class="wrong-schedule">
        <span>收录 ${fmtDateTime(it.added_at)}</span><span>已复习 ${it.review_count} 次</span><span>连续答对 ${it.correct_streak} 次</span><span>${esc(nextText)}</span>
      </div>
      ${it.reason || it.note ? `<div class="wrong-note">${it.reason ? `错因：${esc(it.reason)}` : ''}${it.reason && it.note ? '\n' : ''}${it.note ? `笔记：${esc(it.note)}` : ''}</div>` : ''}
      ${opts ? `<div class="q-options">${opts}</div>` : ''}
      <div class="q-explain"><strong>参考答案：</strong>${esc((q.answer || []).join(' / ') || '—')}<br><strong>解析：</strong>${esc(q.explanation || '暂无解析')}</div>
      <div class="wrong-actions">
        <button class="btn primary sm" data-action="wrong-practice" data-qid="${q.id}">练习此题</button>
        <button class="btn soft sm" data-action="wrong-edit" data-qid="${q.id}">编辑错因 / 笔记</button>
        <button class="btn soft sm" data-action="ask-ai-wrong" data-qid="${q.id}">问 AI</button>
        ${it.status === 'mastered' ? `<button class="btn soft sm" data-action="wrong-reset" data-qid="${q.id}">重新加入复习</button>` : `<button class="btn soft sm" data-action="wrong-mastered" data-qid="${q.id}">标记已掌握</button>`}
        <button class="btn danger sm" data-action="wrong-delete" data-qid="${q.id}">移除</button>
      </div>
      <div class="modal-actions"><button class="btn primary sm" data-close-modal>关闭</button></div>
    </div>`, { wide: true });
}
function openWrongEdit(qid, reason, note) {
  openModal('编辑错因与笔记', `
    <form id="wrong-note-form" data-qid="${qid}">
      <div class="field"><label>错因</label><input class="input" id="wn-reason" value="${esc(reason || '')}" placeholder="例如：概念混淆 / 计算失误 / 知识点没记住"></div>
      <div class="field"><label>复盘笔记</label><textarea class="textarea" id="wn-note" placeholder="记录正确思路、关键公式、下次如何避免…">${esc(note || '')}</textarea></div>
      <div class="modal-actions"><button type="button" class="btn" data-close-modal>取消</button><button type="submit" class="btn primary">保存</button></div>
    </form>`);
}

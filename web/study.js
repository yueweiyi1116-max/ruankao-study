'use strict';

/* =========================================================
   软考学习台 · 知识点、资料、计划、记录、设置与全局交互
   ========================================================= */

/* ---------- 通用小工具 ---------- */
function chapterSelectOptions(selectedId, emptyLabel = '未分类') {
  const sel = String(selectedId ?? '');
  return `<option value="">${esc(emptyLabel)}</option>` + state.chapters.map((c) =>
    `<option value="${c.id}" ${String(c.id) === sel ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
}
function masteryBadge(status) {
  const cls = status === 'mastered' ? 'green' : status === 'learning' ? 'gold' : 'gray';
  return `<span class="badge ${cls}">${esc(MASTERY_LABEL[status] || status || '未学习')}</span>`;
}
function planStatusBadge(status) {
  const cls = status === 'active' ? 'teal' : status === 'completed' ? 'green' : 'gray';
  return `<span class="badge ${cls}">${esc(PLAN_STATUS_LABEL[status] || status)}</span>`;
}
const TASK_TYPE_LABEL = { study: '学习', knowledge: '知识学习', practice: '练习', quiz: '测验', review: '复习', exam: '模拟', summary: '总结', deliverable: '交付物', test: '测试' };
const TASK_STATUS_LABEL = { pending: '待完成', completed: '已完成', skipped: '已跳过' };
const TASK_PRIORITY_LABEL = { P0: 'P0 · 最高优先', P1: 'P1 · 重要', P2: 'P2 · 一般', high: '高优先级', normal: '普通', low: '低优先级' };
const PRIORITY_ORDER = { P0: 0, high: 0, P1: 1, normal: 1, P2: 2, low: 2 };
const PLAN_RULE_KIND_LABEL = { notes: '学习笔记完成', test: '测试达标', combo: '笔记 + 测试', wrong: '错题回炉（清空到期）', manual: '手动确认' };
const PHASE_STATUS_LABEL = { pending: '未开始', active: '进行中', overdue: '已逾期', completed: '已完成' };
function historyStatusBadge(status) {
  if (status === 'completed') return '<span class="badge green">已完成</span>';
  if (status === 'in_progress') return '<span class="badge orange">进行中</span>';
  return `<span class="badge gray">${esc(status || '未知')}</span>`;
}
function findPlan(planId) {
  return state.plans.find((p) => Number(p.id) === Number(planId)) || null;
}
function findTask(taskId) {
  for (const p of state.plans) {
    for (const t of (p.tasks || [])) {
      if (Number(t.id) === Number(taskId)) return { plan: p, task: t };
    }
  }
  return null;
}
function findPhase(planId, phaseId) {
  const plan = findPlan(planId);
  if (!plan) return null;
  return (plan.phases || []).find((ph) => Number(ph.id) === Number(phaseId)) || null;
}

/* =========================================================
   7. 知识点
   ========================================================= */
async function renderKnowledge(seq, query) {
  try {
    const chaptersRes = await api('/api/chapters');
    if (!isCurrent(seq)) return;
    state.chapters = chaptersRes.items || state.chapters || [];
  } catch (e) { /* keep cached chapters */ }
  if (query && query.task) {
    await renderKnowledgeGroup(seq, query);
    return;
  }
  state.kpGroup = null;
  if (query && query.chapter) state.kpFilters.chapter_id = String(query.chapter);
  const f = state.kpFilters;
  setHeader('知识点', '知识点与学习笔记', `<button class="btn primary sm" data-action="new-knowledge">新建知识点</button>`);
  const chapterOptions = chapterSelectOptions(f.chapter_id, '全部章节');
  const statusOptions = `<option value="">全部状态</option>` + Object.entries(MASTERY_LABEL).map(([k, v]) =>
    `<option value="${k}" ${f.status === k ? 'selected' : ''}>${v}</option>`).join('');
  const chapters = state.chapters || [];
  const notesDone = chapters.filter((c) => c.notes_completed).length;
  const notesPanel = `<div class="card card-pad notes-panel" style="margin-bottom:14px">
    <div class="section-title" style="margin:0 0 8px">
      <h2 style="font-size:16px">章节学习笔记</h2>
      <span class="sub">已完成 ${notesDone}/${chapters.length} 章 · 勾选后自动计入计划任务</span>
    </div>
    <div class="notes-grid">${chapters.map((c) => `
      <label class="notes-item ${c.notes_completed ? 'done' : ''}">
        <input type="checkbox" class="chapter-note-check" data-chapter-id="${c.id}" ${c.notes_completed ? 'checked' : ''}>
        <span class="notes-item-main">
          <span class="notes-item-name">${esc(c.name)}</span>
          <span class="tiny muted">${Number(c.note_count) || 0} 篇笔记 · ${Number(c.knowledge_count) || 0} 知识点 · ${Number(c.question_count) || 0} 题</span>
        </span>
      </label>`).join('')}</div>
  </div>`;
  viewEl().innerHTML = `
    ${notesPanel}
    <div class="card card-pad" style="margin-bottom:14px">
      <div class="filter-bar" style="margin-bottom:0">
        <input class="input" id="kpSearch" placeholder="搜索标题、摘要或正文关键词…" value="${esc(f.search || '')}">
        <select class="select" id="kpChapter">${chapterOptions}</select>
        <select class="select" id="kpStatus">${statusOptions}</select>
        <button class="btn ghost sm" data-action="reset-kp-filters">重置</button>
      </div>
    </div>
    <div id="kpResults">${loadingHtml('正在加载知识点…')}</div>`;
  const onChange = () => {
    state.kpFilters.search = $('#kpSearch').value.trim();
    state.kpFilters.chapter_id = $('#kpChapter').value;
    state.kpFilters.status = $('#kpStatus').value;
    loadKnowledgeResults(state.navSeq);
  };
  $('#kpSearch').addEventListener('input', debounce(onChange, 320));
  $('#kpChapter').addEventListener('change', onChange);
  $('#kpStatus').addEventListener('change', onChange);
  bindChapterNoteToggles();
  await loadKnowledgeResults(seq);
}
function bindChapterNoteToggles() {
  $$('.chapter-note-check', viewEl()).forEach((cb) => cb.addEventListener('change', async () => {
    const cid = Number(cb.dataset.chapterId);
    const completed = cb.checked;
    const beforeToday = completed ? await snapshotTodayTasks() : null;
    cb.disabled = true;
    try {
      await api(`/api/chapters/${cid}/notes`, { method: 'PUT', body: { completed } });
      const ch = (state.chapters || []).find((c) => Number(c.id) === cid);
      if (ch) ch.notes_completed = completed;
      toast(completed ? '已标记该章笔记完成' : '已取消该章笔记完成');
      if (beforeToday) await notifyNewlyCompletedTodayTasks(beforeToday);
      await resolveRoute();
    } catch (err) {
      cb.checked = !completed;
      cb.disabled = false;
      toast(err.message, 'error');
    }
  }));
}
function knowledgeCardsHtml(items) {
  return `<div class="kp-grid">${items.map((k) => `
    <div class="card kp-card" data-action="view-knowledge" data-id="${k.id}">
      <div class="kp-card-head">
        <div class="kp-title">${esc(k.title)}</div>
        ${masteryBadge(k.mastery_status)}
      </div>
      <div class="kp-excerpt">${esc(k.summary || (k.content || '').slice(0, 160) || '暂无摘要')}</div>
      ${(k.tags || []).length ? `<div class="chip-row">${(k.tags || []).slice(0, 4).map((t) => `<span class="chip">${esc(t)}</span>`).join('')}</div>` : ''}
      <div class="kp-foot">
        <span>${esc(k.chapter_name || '未分类')}</span>
        <span>${esc(IMPORTANCE_LABEL[k.importance] || k.importance || '')}</span>
      </div>
    </div>`).join('')}</div>`;
}
async function renderKnowledgeGroup(seq, query) {
  const taskId = Number(query.task);
  setHeader('知识点', '今日任务学习笔记', `<a class="btn ghost sm" href="#/knowledge">全部知识点</a><button class="btn primary sm" data-action="new-knowledge">新建知识点</button>`);
  if (!Number.isInteger(taskId) || taskId <= 0) {
    viewEl().innerHTML = `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>无效的任务学习笔记分组。<div style="margin-top:12px"><a class="btn primary sm" href="#/knowledge">返回全部知识点</a></div></div></div>`;
    return;
  }
  try {
    const task = await api(`/api/tasks/${taskId}`);
    if (!isCurrent(seq)) return;
    const notesReq = (task.requirements || []).find((r) => r.code === 'notes');
    const chapterItems = Array.isArray(notesReq?.items) ? notesReq.items : [];
    const chapterIds = [...new Set(chapterItems.map((it) => Number(it.chapter_id)).filter((id) => id > 0))];
    if (!chapterIds.length) {
      state.kpItems = [];
      state.kpGroup = null;
      viewEl().innerHTML = `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>「${esc(task.title || '')}」没有关联的学习笔记章节。<div style="margin-top:12px"><a class="btn primary sm" href="#/plans">查看学习计划</a></div></div></div>`;
      return;
    }
    const pages = await Promise.all(chapterIds.map((cid) => api(`/api/knowledge?chapter_id=${cid}`)));
    if (!isCurrent(seq)) return;
    const items = [];
    const seen = new Set();
    for (const page of pages) {
      for (const k of (page.items || [])) {
        const kid = Number(k.id);
        if (!seen.has(kid)) { seen.add(kid); items.push(k); }
      }
    }
    const byChapter = new Map(chapterItems.map((it) => [Number(it.chapter_id), it]));
    const groupChapters = chapterIds.map((cid) => {
      const ch = (state.chapters || []).find((c) => Number(c.id) === cid);
      const item = byChapter.get(cid) || {};
      return {
        ...(ch || {}), id: cid,
        name: (ch && ch.name) || item.name || `章节 ${cid}`,
        notes_completed: ch ? !!ch.notes_completed : !!item.completed,
      };
    });
    const notesDone = groupChapters.filter((c) => c.notes_completed).length;
    state.kpItems = items;
    state.kpGroup = {
      task_id: taskId,
      task_title: task.title || `任务 #${taskId}`,
      chapter_ids: chapterIds,
      total: items.length,
    };
    const groupTitle = task.title || `任务 #${taskId}`;
    const notesPanel = `<div class="card card-pad notes-panel kp-group-head" style="margin-bottom:14px">
      <div class="section-title" style="margin:0 0 8px">
        <h2 style="font-size:16px">学习笔记分组 · ${esc(groupTitle)}</h2>
        <span class="sub">本任务 ${items.length} 个知识点 · 已完成 ${notesDone}/${groupChapters.length} 章笔记</span>
      </div>
      <div class="kp-group-summary">对应章节：${groupChapters.map((c) => esc(c.name)).join('、')} <span class="tiny muted"> · 打开后按此顺序浏览本组知识点</span></div>
      <div class="notes-grid" style="margin-top:10px">${groupChapters.map((c) => `
        <label class="notes-item ${c.notes_completed ? 'done' : ''}">
          <input type="checkbox" class="chapter-note-check" data-chapter-id="${c.id}" ${c.notes_completed ? 'checked' : ''}>
          <span class="notes-item-main">
            <span class="notes-item-name">${esc(c.name)}</span>
            <span class="tiny muted">${Number(c.note_count) || 0} 篇笔记 · ${Number(c.knowledge_count) || 0} 知识点</span>
          </span>
        </label>`).join('')}</div>
      <div class="task-links" style="margin-top:10px">
        ${items.length ? `<button class="btn primary sm" data-action="view-knowledge" data-id="${items[0].id}">查看本组第一个知识点</button>` : ''}
        <a class="btn ghost sm" href="#/knowledge">查看全部知识点</a>
      </div>
    </div>`;
    const cards = items.length
      ? `<div class="section-title"><h2>本组知识点目录</h2><span class="sub">共 ${items.length} 条 · 按计划章节顺序排列</span></div>${knowledgeCardsHtml(items)}`
      : `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>该任务对应的章节暂时还没有收录知识点，可以先勾选章节笔记完成，或去资料页查看原文档。</div></div>`;
    viewEl().innerHTML = `${notesPanel}<div id="kpResults">${cards}</div>`;
    bindChapterNoteToggles();
    if (query.open === 'first' && items.length) {
      history.replaceState(null, '', `#/knowledge?chapter=${chapterIds[0]}&task=${taskId}`);
      await openKnowledgeViewer(items[0].id);
    }
  } catch (err) {
    if (!isCurrent(seq)) return;
    setHeader('知识点', '今日任务学习笔记', `<a class="btn ghost sm" href="#/knowledge">全部知识点</a>`);
    viewEl().innerHTML = errorPanel(err);
  }
}
async function loadKnowledgeResults(seq) {
  if (!isCurrent(seq)) return;
  try {
    const data = await api('/api/knowledge' + qs(state.kpFilters));
    if (!isCurrent(seq)) return;
    const box = $('#kpResults');
    if (!box) return;
    state.kpItems = data.items || [];
    if (!data.items.length) {
      box.innerHTML = `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>没有符合条件的知识点。<br>可以调整筛选条件，或者新建一条知识点笔记。</div></div>`;
      return;
    }
    box.innerHTML = `<div class="section-title"><h2>知识点目录</h2><span class="sub">共 ${data.total} 条 · 点击卡片查看正文</span></div>${knowledgeCardsHtml(data.items)}`;
  } catch (err) {
    const box = $('#kpResults');
    if (box) box.innerHTML = errorPanel(err);
  }
}
let kpViewerSeq = 0;
async function openKnowledgeViewer(id) {
  const seq = ++kpViewerSeq;
  const kp = await api(`/api/knowledge/${id}`);
  if (seq !== kpViewerSeq) return;
  const inGroup = !!state.kpGroup;
  let list = Array.isArray(state.kpItems) ? state.kpItems : [];
  let idx = list.findIndex((item) => Number(item.id) === Number(kp.id));
  if (idx < 0 && !inGroup) {
    try {
      const all = await api('/api/knowledge');
      if (seq !== kpViewerSeq) return;
      list = all.items || [];
      idx = list.findIndex((item) => Number(item.id) === Number(kp.id));
    } catch (e) { list = []; idx = -1; }
  }
  const total = list.length;
  const prev = total > 1 && idx >= 0 ? list[(idx - 1 + total) % total] : null;
  const next = total > 1 && idx >= 0 ? list[(idx + 1) % total] : null;
  const hasFilter = !!(state.kpFilters.search || state.kpFilters.chapter_id || state.kpFilters.status);
  const contextLabel = inGroup ? '本任务分组' : (hasFilter ? '当前筛选' : '');
  const groupContext = inGroup ? `<div class="kp-group-context">
    <span class="badge">学习笔记分组</span>
    <span class="kp-group-title">${esc(state.kpGroup.task_title || '')}</span>
    <span class="tiny muted">共 ${total} 个知识点，按计划章节顺序</span>
  </div>` : '';
  const nav = total > 0 && idx >= 0 ? `
    <div class="kp-nav" aria-label="知识点切换">
      <button type="button" class="btn soft sm" data-action="kp-nav" data-id="${prev ? prev.id : ''}" ${prev ? '' : 'disabled'} title="${prev ? esc('上一条：' + prev.title) : '没有上一条'}">← 上一条</button>
      <span class="kp-nav-pos">第 ${idx + 1} / ${total} 条${contextLabel ? ' · ' + contextLabel : ''}</span>
      <button type="button" class="btn soft sm" data-action="kp-nav" data-id="${next ? next.id : ''}" ${next ? '' : 'disabled'} title="${next ? esc('下一条：' + next.title) : '没有下一条'}">下一条 →</button>
    </div>` : '';
  api(`/api/knowledge/${id}`, { method: 'PUT', body: { mark_viewed: true } }).catch(() => {});
  const statusButtons = Object.entries(MASTERY_LABEL).map(([k, v]) =>
    `<button class="btn ${kp.mastery_status === k ? 'primary' : 'soft'} sm" data-action="set-kp-status" data-id="${kp.id}" data-status="${k}">${v}</button>`).join('');
  const body = kp.content ? mdToHtml(kp.content) : `<p class="muted">这条知识点还没有正文内容，点击“编辑”补充。</p>`;
  openModal(kp.title, `
    ${groupContext}
    ${nav}
    <div class="btn-row" style="flex-wrap:wrap;margin-bottom:10px">
      <span class="badge">${esc(kp.chapter_name || '未分类')}</span>
      ${masteryBadge(kp.mastery_status)}
      <span class="badge gray">${esc(IMPORTANCE_LABEL[kp.importance] || kp.importance || '常规')}</span>
      ${kp.user_modified ? '<span class="badge gray">已手动编辑</span>' : ''}
      <span class="tiny muted">更新 ${fmtDateTime(kp.updated_at)}</span>
    </div>
    ${(kp.tags || []).length ? `<div class="chip-row" style="margin-bottom:12px">${kp.tags.map((t) => `<span class="chip">${esc(t)}</span>`).join('')}</div>` : ''}
    <div class="btn-row" style="margin-bottom:14px;flex-wrap:wrap">${statusButtons}</div>
    ${kp.summary ? `<div class="result-box" style="margin-top:0;margin-bottom:14px"><strong>摘要：</strong>${esc(kp.summary)}</div>` : ''}
    <div class="md">${body}</div>
    <div class="modal-actions">
      <button class="btn danger sm" data-action="delete-knowledge" data-id="${kp.id}">删除</button>
      <span style="flex:1"></span>
      <button class="btn soft sm" data-action="edit-knowledge" data-id="${kp.id}">编辑正文</button>
      <button class="btn soft sm" data-action="ask-ai-knowledge" data-id="${kp.id}">问 AI</button>
      <button class="btn primary sm" data-close-modal>关闭</button>
    </div>`, { wide: true });
}
async function openKnowledgeFormById(id) {
  const kp = await api(`/api/knowledge/${id}`);
  openKnowledgeForm(kp);
}
function openKnowledgeForm(kp = null) {
  const isEdit = !!kp;
  const chapterOptions = chapterSelectOptions(kp?.chapter_id ?? '');
  const importanceOpts = Object.entries(IMPORTANCE_LABEL).map(([k, v]) =>
    `<option value="${k}" ${(kp?.importance || 'normal') === k ? 'selected' : ''}>${v}</option>`).join('');
  const statusField = isEdit ? `
      <div class="field"><label>掌握状态</label>
        <select class="select" id="kp-status">
          ${Object.entries(MASTERY_LABEL).map(([k, v]) => `<option value="${k}" ${kp.mastery_status === k ? 'selected' : ''}>${v}</option>`).join('')}
        </select>
      </div>` : '';
  openModal(isEdit ? '编辑知识点' : '新建知识点', `
    <form id="kp-form" data-id="${isEdit ? kp.id : ''}">
      <div class="form-grid">
        <div class="field span-2"><label>标题</label><input class="input" id="kp-title" required value="${esc(kp?.title || '')}" placeholder="知识点名称"></div>
        <div class="field"><label>所属章节</label><select class="select" id="kp-chapter">${chapterOptions}</select></div>
        <div class="field"><label>重要度</label><select class="select" id="kp-importance">${importanceOpts}</select></div>
        ${statusField}
        <div class="field span-2"><label>摘要 <small>显示在卡片上，留空则自动截取正文</small></label><input class="input" id="kp-summary" value="${esc(kp?.summary || '')}"></div>
        <div class="field span-2"><label>正文 <small>支持 Markdown：标题、列表、表格、代码块、引用、粗体</small></label><textarea class="textarea" id="kp-content" rows="13" placeholder="写下知识点定义、要点、例子与易错点…">${esc(kp?.content || '')}</textarea></div>
        <div class="field span-2"><label>标签 <small>用逗号分隔</small></label><input class="input" id="kp-tags" value="${esc((kp?.tags || []).join(', '))}"></div>
      </div>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">${isEdit ? '保存修改' : '保存知识点'}</button>
      </div>
    </form>`, { wide: true });
}
async function submitKnowledgeForm(form) {
  const id = form.dataset.id;
  const payload = {
    title: $('#kp-title').value.trim(),
    chapter_id: $('#kp-chapter').value ? Number($('#kp-chapter').value) : null,
    importance: $('#kp-importance').value,
    summary: $('#kp-summary').value.trim(),
    content: $('#kp-content').value,
    tags: $('#kp-tags').value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
  };
  if (id && $('#kp-status')) payload.mastery_status = $('#kp-status').value;
  try {
    let res;
    if (id) {
      res = await api(`/api/knowledge/${id}`, { method: 'PUT', body: payload });
    } else {
      res = await api('/api/knowledge', { method: 'POST', body: payload });
    }
    closeModal(true);
    toast(id ? '知识点已更新' : '知识点已保存');
    if (state.currentPage === 'knowledge') await resolveRoute();
    await openKnowledgeViewer(res.id);
  } catch (err) {
    toast(err.message, 'error');
  }
}
async function deleteKnowledge(id) {
  if (!(await uiConfirm('确定删除这条知识点吗？删除后将不再显示在知识点列表中。', { title: '删除知识点', okText: '确定删除', danger: true }))) return;
  try {
    await api(`/api/knowledge/${id}`, { method: 'DELETE' });
    closeModal(true);
    toast('知识点已删除');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function setKnowledgeStatus(id, status) {
  try {
    await api(`/api/knowledge/${id}`, { method: 'PUT', body: { mastery_status: status } });
    toast(`已标记为“${MASTERY_LABEL[status] || status}”`);
    if (state.currentPage === 'knowledge') await resolveRoute();
    await openKnowledgeViewer(id);
  } catch (err) { toast(err.message, 'error'); }
}

/* =========================================================
   8. 学习资料
   ========================================================= */
async function renderDocuments(seq, query) {
  if (!state.docFilters.chapter_id) state.docFilters.chapter_id = '';
  if (query && query.doc_type) state.docFilters.doc_type = query.doc_type;
  const f = state.docFilters;
  setHeader('学习资料', '学习资料库', `<button class="btn soft sm" data-action="sync-import">同步源资料</button>`);
  const typeOptions = DOC_TABS.map(([k, v]) => `<option value="${k}" ${f.doc_type === k ? 'selected' : ''}>${v}</option>`).join('');
  const chapterOptions = chapterSelectOptions(f.chapter_id, '全部章节');
  viewEl().innerHTML = `
    <div class="card card-pad" style="margin-bottom:14px">
      <div class="filter-bar" style="margin-bottom:0">
        <input class="input" id="docSearch" placeholder="搜索标题、摘要或正文…" value="${esc(f.search || '')}">
        <select class="select" id="docType">${typeOptions}</select>
        <select class="select" id="docChapter">${chapterOptions}</select>
        <button class="btn ghost sm" data-action="reset-doc-filters">重置</button>
      </div>
    </div>
    <div id="docResults">${loadingHtml('正在加载学习资料…')}</div>`;
  const onChange = () => {
    state.docFilters.search = $('#docSearch').value.trim();
    state.docFilters.doc_type = $('#docType').value;
    state.docFilters.chapter_id = $('#docChapter').value;
    loadDocumentResults(state.navSeq);
  };
  $('#docSearch').addEventListener('input', debounce(onChange, 320));
  $('#docType').addEventListener('change', onChange);
  $('#docChapter').addEventListener('change', onChange);
  await loadDocumentResults(seq);
}
async function loadDocumentResults(seq) {
  if (!isCurrent(seq)) return;
  try {
    const data = await api('/api/documents' + qs(state.docFilters));
    if (!isCurrent(seq)) return;
    const box = $('#docResults');
    if (!box) return;
    if (!data.items.length) {
      box.innerHTML = `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>没有符合条件的资料。</div></div>`;
      return;
    }
    const cards = data.items.map((d) => `
      <div class="card doc-card" data-action="view-document" data-id="${d.id}">
        <div class="doc-card-top">
          <span class="badge teal">${esc(DOC_TYPE_LABEL[d.doc_type] || d.doc_type)}</span>
          <span class="tiny muted">${esc(d.chapter_name || '未分类')}</span>
        </div>
        <div class="doc-title">${esc(d.title)}</div>
        <div class="doc-summary">${esc(d.summary || '暂无摘要')}</div>
        ${(d.tags || []).length ? `<div class="chip-row">${(d.tags || []).slice(0, 3).map((t) => `<span class="chip">${esc(t)}</span>`).join('')}</div>` : ''}
        <div class="doc-foot"><span>${fmtDateTime(d.updated_at)}</span><span>查看全文 →</span></div>
      </div>`).join('');
    box.innerHTML = `<div class="section-title"><h2>资料目录</h2><span class="sub">共 ${data.total} 份 · 支持 Markdown 阅读与编辑</span></div><div class="doc-grid">${cards}</div>`;
  } catch (err) {
    const box = $('#docResults');
    if (box) box.innerHTML = errorPanel(err);
  }
}
async function openDocumentViewer(id) {
  const d = await api(`/api/documents/${id}`);
  const body = d.content_md ? mdToHtml(d.content_md) : `<p class="muted">这份资料还没有正文内容。</p>`;
  openModal(d.title, `
    <div class="btn-row" style="flex-wrap:wrap;margin-bottom:10px">
      <span class="badge teal">${esc(DOC_TYPE_LABEL[d.doc_type] || d.doc_type)}</span>
      ${d.chapter_name ? `<span class="badge">${esc(d.chapter_name)}</span>` : ''}
      ${d.user_modified ? '<span class="badge gray">已手动编辑</span>' : ''}
      <span class="tiny muted">更新 ${fmtDateTime(d.updated_at)}</span>
      <span style="flex:1"></span>
      <button class="btn soft sm" data-action="edit-document" data-id="${d.id}">编辑资料</button>
    </div>
    ${(d.tags || []).length ? `<div class="chip-row" style="margin-bottom:12px">${d.tags.map((t) => `<span class="chip">${esc(t)}</span>`).join('')}</div>` : ''}
    <div class="md">${body}</div>
    <div class="modal-actions"><button class="btn primary sm" data-close-modal>关闭</button></div>`, { xwide: true });
}
async function openDocumentFormById(id) {
  const doc = await api(`/api/documents/${id}`);
  openDocumentForm(doc);
}
function openDocumentForm(doc) {
  const typeOptions = Object.entries(DOC_TYPE_LABEL).map(([k, v]) =>
    `<option value="${k}" ${doc.doc_type === k ? 'selected' : ''}>${v}</option>`).join('');
  const chapterOptions = chapterSelectOptions(doc.chapter_id ?? '');
  openModal(`编辑资料：${doc.title}`, `
    <form id="doc-form" data-id="${doc.id}">
      <div class="form-grid">
        <div class="field span-2"><label>标题</label><input class="input" id="doc-title" required value="${esc(doc.title || '')}"></div>
        <div class="field"><label>资料类型</label><select class="select" id="doc-type">${typeOptions}</select></div>
        <div class="field"><label>所属章节</label><select class="select" id="doc-chapter">${chapterOptions}</select></div>
        <div class="field span-2"><label>摘要</label><input class="input" id="doc-summary" value="${esc(doc.summary || '')}"></div>
        <div class="field span-2"><label>标签 <small>用逗号分隔</small></label><input class="input" id="doc-tags" value="${esc((doc.tags || []).join(', '))}"></div>
        <div class="field span-2"><label>正文 <small>支持 Markdown</small></label><textarea class="textarea" id="doc-content" rows="16" placeholder="资料正文…">${esc(doc.content_md || '')}</textarea></div>
      </div>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">保存资料</button>
      </div>
    </form>`, { xwide: true });
}
async function submitDocumentForm(form) {
  const id = form.dataset.id;
  const payload = {
    title: $('#doc-title').value.trim(),
    doc_type: $('#doc-type').value,
    chapter_id: $('#doc-chapter').value ? Number($('#doc-chapter').value) : null,
    summary: $('#doc-summary').value.trim(),
    tags: $('#doc-tags').value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
    content_md: $('#doc-content').value,
  };
  try {
    const res = await api(`/api/documents/${id}`, { method: 'PUT', body: payload });
    closeModal(true);
    toast('资料已保存');
    if (state.currentPage === 'documents') await resolveRoute();
    await openDocumentViewer(res.id);
  } catch (err) { toast(err.message, 'error'); }
}

/* =========================================================
   9. 学习计划
   ========================================================= */
async function renderPlans(seq) {
  const data = await api('/api/plans');
  if (!isCurrent(seq)) return;
  state.plans = data.items || [];
  if (!state.openPhasesInit) {
    state.openPhases = new Set();
    for (const p of state.plans) {
      for (const ph of (p.phases || [])) state.openPhases.add(Number(ph.id));
    }
    state.openPhasesInit = true;
  }
  setHeader('学习计划', '学习计划与阶段任务', `<button class="btn soft sm" data-action="sync-plans">刷新进度</button><button class="btn primary sm" data-action="new-plan">新建计划</button>`);
  const plans = [...state.plans].sort((a, b) => {
    const order = { active: 0, completed: 1, archived: 2 };
    return (order[a.status] ?? 3) - (order[b.status] ?? 3);
  });
  if (!plans.length) {
    viewEl().innerHTML = `<div class="card card-pad"><div class="empty"><div class="empty-mark">＋</div>还没有学习计划。<br>新建一个计划，把备考目标拆成阶段与每日任务。<div style="margin-top:12px"><button class="btn primary sm" data-action="new-plan">新建计划</button></div></div></div>`;
    return;
  }
  const cards = plans.map((p) => {
    const phases = p.phases || [];
    const unphased = (p.tasks || []).filter((t) => !t.phase_id);
    const phasesHtml = phases.map((ph, idx) => {
      const tasks = (ph.tasks || []).slice().sort((a, b) => (PRIORITY_ORDER[a.priority] ?? 1) - (PRIORITY_ORDER[b.priority] ?? 1) || String(a.task_date || '').localeCompare(String(b.task_date || '')) || Number(a.id) - Number(b.id));
      const taskHtml = tasks.length
        ? tasks.map(taskRowHtml).join('')
        : `<div class="empty" style="padding:14px">这个阶段还没有任务。</div>`;
      const criteria = ph.criteria || {};
      const phaseBadge = ph.status === 'completed' ? 'green' : ph.status === 'overdue' ? 'orange' : ph.status === 'active' ? 'teal' : 'gray';
      const criteriaBits = [`任务完成率 ≥${criteria.min_task_pct ?? 100}%`];
      if (ph.test_count) criteriaBits.push(`测试均分 ≥${criteria.min_avg_score ?? 60}%`);
      if (ph.notes_total) criteriaBits.push(`章节笔记 ${ph.notes_completed || 0}/${ph.notes_total}`);
      return `<details class="phase" data-phase-id="${ph.id}" ${state.openPhases.has(Number(ph.id)) ? 'open' : ''}>
        <summary>
          <div class="phase-left">
            <div class="phase-num">${idx + 1}</div>
            <div>
              <div class="phase-name-row"><span class="phase-name">${esc(ph.name)}</span><span class="badge ${phaseBadge}">${esc(ph.status_label || PHASE_STATUS_LABEL[ph.status] || ph.status || '未开始')}</span></div>
              ${ph.goal ? `<div class="phase-goal">${esc(ph.goal)}</div>` : ''}
              <div class="phase-progress"><div class="progress"><span style="width:${Math.min(100, Number(ph.progress) || 0)}%"></span></div><span class="tiny muted">${ph.completed_count}/${ph.task_count} 任务</span></div>
              <div class="phase-requirement"><span>${esc(ph.requirement_summary || '')}</span><span class="phase-criteria">${esc(criteriaBits.join(' · '))}</span></div>
            </div>
          </div>
          <div class="phase-dates">${fmtDateFull(ph.start_date)} ~ ${fmtDateFull(ph.end_date)}</div>
        </summary>
        <div class="phase-body">
          ${taskHtml}
          <div class="phase-add btn-row">
            <button class="btn soft sm" data-action="new-task" data-plan-id="${p.id}" data-phase-id="${ph.id}">＋ 添加任务</button>
            <button class="btn ghost sm" data-action="edit-phase" data-plan-id="${p.id}" data-phase-id="${ph.id}">编辑阶段</button>
            <button class="btn danger sm" data-action="delete-phase" data-plan-id="${p.id}" data-phase-id="${ph.id}">删除阶段</button>
          </div>
        </div>
      </details>`;
    }).join('');
    const unphasedHtml = unphased.length ? `
      <div class="phase" style="margin-top:14px">
        <div class="phase-body" style="padding:12px 12px 10px">
          <div class="tiny muted" style="padding:2px 5px 6px">未分阶段任务</div>
          ${unphased.map(taskRowHtml).join('')}
        </div>
      </div>` : '';
    return `<div class="card plan-card" data-plan-id="${p.id}">
      <div class="plan-head">
        <div>
          <div class="plan-title">${esc(p.title)}</div>
          ${p.description ? `<p class="plan-desc">${esc(p.description)}</p>` : ''}
          <div class="tiny muted" style="margin-top:6px">${fmtDateFull(p.start_date)} ~ ${fmtDateFull(p.end_date)} · 来源 ${esc(p.source || 'manual')}</div>
        </div>
        <div class="btn-row">
          ${planStatusBadge(p.status)}
          <button class="btn soft sm" data-action="edit-plan" data-id="${p.id}">编辑计划</button>
          <button class="btn danger sm" data-action="delete-plan" data-id="${p.id}">删除</button>
        </div>
      </div>
      <div class="plan-progress-row">
        <div class="progress"><span style="width:${Math.min(100, Number(p.progress) || 0)}%"></span></div>
        <span>${p.completed_count}/${p.task_count} 个任务 · ${p.progress || 0}%</span>
      </div>
      ${phasesHtml}
      ${unphasedHtml}
      <div class="btn-row" style="margin-top:14px">
        <button class="btn soft sm" data-action="new-phase" data-plan-id="${p.id}">＋ 添加阶段</button>
        <button class="btn soft sm" data-action="new-task" data-plan-id="${p.id}">＋ 添加未分阶段任务</button>
      </div>
    </div>`;
  }).join('');
  viewEl().innerHTML = cards;
  $$('.phase', viewEl()).forEach((details) => {
    if (!details.dataset.phaseId) return;
    details.addEventListener('toggle', () => {
      const id = Number(details.dataset.phaseId);
      if (details.open) state.openPhases.add(id); else state.openPhases.delete(id);
    });
  });
}
function taskRuleBadge(t) {
  if (t.completed) return '<span class="badge green">已达标 · 自动勾选</span>';
  if (t.rule_status === 'blocked') {
    const label = t.blocked_label || '待补充条件';
    return `<span class="badge orange" title="${esc(t.blocked_reason || '')}">${esc(label)}</span>`;
  }
  if (t.rule_status === 'met') return '<span class="badge green">条件已满足</span>';
  if (t.rule && t.rule.kind === 'manual') return '<span class="badge gray">手动确认</span>';
  return `<span class="badge gold">${esc(t.rule_label || '进行中')}</span>`;
}
function taskAdaptBadge(t) {
  if (t.test_info && t.test_info.adjusted_questions) {
    return '<span class="badge gold" title="题库可用题量少于原定目标，已自动降低题量要求">已按可用题量调整</span>';
  }
  return '';
}
function taskRequirementsHtml(t) {
  const reqs = t.requirements || [];
  if (!reqs.length) return '';
  return `<div class="task-req-list">${reqs.map((r) => `
    <div class="task-req ${r.met ? 'met' : r.blocked ? 'blocked' : ''}">
      <span class="task-req-mark">${r.met ? '✓' : r.blocked ? '!' : '○'}</span>
      <span class="task-req-text"><b>${esc(r.label || '')}</b>：${esc(r.text || '')}${taskReqItemsHtml(r)}<span class="task-req-detail">${esc(r.detail || '')}</span></span>
    </div>`).join('')}</div>`;
}
function taskReqItemsHtml(r) {
  const items = Array.isArray(r.items) ? r.items : [];
  if (r.code !== 'notes' || !items.length) return '';
  const groupHref = r.group_href || ((new Set(items.map((it) => it.href).filter(Boolean)).size === 1) ? (items.find((it) => it.href)?.href || '') : '');
  if (groupHref) {
    return `<span class="task-req-items">${items.map((it) => `<span class="task-req-chip ${it.completed ? 'met' : ''}">${it.completed ? '✓' : '○'} ${esc(it.name || '')}</span>`).join('')}<span class="task-req-chip"><a href="${esc(groupHref)}" data-close-on-nav="1">查看本组笔记</a></span></span>`;
  }
  return `<span class="task-req-items">${items.map((it) => `<span class="task-req-chip ${it.completed ? 'met' : ''}">${it.completed ? '✓' : '○'} ${esc(it.name || '')}${it.href ? ` <a href="${esc(it.href)}" data-close-on-nav="1">查看笔记</a>` : ''}</span>`).join('')}</span>`;
}
function taskProgressHtml(t) {
  const pg = t.progress || {};
  const pct = Math.min(100, Number(pg.percent) || 0);
  return `<div class="task-progress"><div class="progress"><span style="width:${pct}%"></span></div><span class="tiny muted">${pg.met_count || 0}/${pg.requirement_count || 0} 项条件 · ${Math.round(pct)}%</span></div>`;
}
function taskLinkButtons(t, includeStart = true) {
  let html = '';
  for (const l of (t.links || [])) {
    if (l.kind === 'detail') continue;
    html += `<a class="btn ${l.kind === 'wrong_due' ? 'primary' : 'ghost'} sm" href="${esc(l.href)}">${esc(l.label)}</a>`;
  }
  if (includeStart && t.rule && ['test', 'combo'].includes(t.rule.kind) && t.test_info && t.test_info.can_start) {
    html += `<button class="btn primary sm" data-action="start-task-test" data-id="${t.id}">开始测试</button>`;
  }
  html += `<button class="btn soft sm" data-action="open-task" data-id="${t.id}">详情 / 备注</button>`;
  return html;
}
function taskRowHtml(t) {
  const meta = [];
  meta.push(`<span class="badge gray">${fmtDateFull(t.task_date)}</span>`);
  if (t.type_label) meta.push(`<span class="badge">${esc(t.type_label)}</span>`);
  if (PRIORITY_ORDER[t.priority] === 0) meta.push('<span class="badge red">P0 最高优先</span>');
  else if (PRIORITY_ORDER[t.priority] === 2) meta.push('<span class="badge gray">P2</span>');
  if (t.chapter_name) meta.push(`<span class="badge">${esc(t.chapter_name)}</span>`);
  if (t.estimated_minutes) meta.push(`<span class="tiny muted">预计 ${t.estimated_minutes} 分钟</span>`);
  if (t.status === 'skipped') meta.push('<span class="badge orange">已跳过</span>');
  const isAuto = t.rule && t.rule.kind !== 'manual';
  return `<div class="task-row ${t.completed ? 'done' : ''}">
    <input type="checkbox" class="task-check" ${t.completed ? 'checked' : ''} ${isAuto ? 'disabled' : ''} data-action="toggle-task" data-task-id="${t.id}" data-completed="${t.completed ? '1' : '0'}" title="${isAuto ? '自动判定任务：达标后系统会自动勾选' : '手动确认任务'}" aria-label="完成任务">
    <div class="task-main">
      <div class="task-title-line"><div class="task-title">${esc(t.title)}</div>${taskRuleBadge(t)}${taskAdaptBadge(t)}</div>
      ${t.description ? `<div class="task-desc">${esc(t.description)}</div>` : ''}
      <div class="task-meta">${meta.join('')}</div>
      ${taskProgressHtml(t)}
      ${taskRequirementsHtml(t)}
      ${t.note ? `<div class="task-note-preview">备注：${esc(t.note)}</div>` : ''}
      <div class="task-links">${taskLinkButtons(t)}</div>
    </div>
    <div class="btn-row">
      <button class="btn ghost sm" data-action="edit-task" data-id="${t.id}">编辑</button>
      <button class="btn danger sm" data-action="delete-task" data-id="${t.id}">删除</button>
    </div>
  </div>`;
}
function openPlanForm(plan = null) {
  const isEdit = !!plan;
  const startDate = plan?.start_date || todayISO();
  const endDate = plan?.end_date || state.settings?.exam_date || todayISO();
  const statusOpts = isEdit ? Object.entries(PLAN_STATUS_LABEL).map(([k, v]) =>
    `<option value="${k}" ${plan.status === k ? 'selected' : ''}>${v}</option>`).join('') : '';
  openModal(isEdit ? '编辑学习计划' : '新建学习计划', `
    <form id="plan-form" data-id="${isEdit ? plan.id : ''}">
      <div class="form-grid">
        <div class="field span-2"><label>计划标题</label><input class="input" id="plan-title" required value="${esc(plan?.title || '')}" placeholder="例如：软件设计师 2027 上半年备考计划"></div>
        <div class="field span-2"><label>计划说明</label><textarea class="textarea" id="plan-desc" rows="3" placeholder="目标、范围或执行原则…">${esc(plan?.description || '')}</textarea></div>
        <div class="field"><label>开始日期</label><input class="input" type="date" id="plan-start" required value="${startDate}"></div>
        <div class="field"><label>结束日期</label><input class="input" type="date" id="plan-end" required value="${endDate}"></div>
        ${isEdit ? `<div class="field"><label>计划状态</label><select class="select" id="plan-status">${statusOpts}</select></div>` : ''}
      </div>
      <div class="grade-hint" style="margin-top:8px">创建计划后，可以继续添加阶段与任务；任务会按日期出现在“备考概览”的今日任务中。</div>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">${isEdit ? '保存修改' : '创建计划'}</button>
      </div>
    </form>`, { wide: true });
}
async function submitPlanForm(form) {
  const id = form.dataset.id;
  const payload = {
    title: $('#plan-title').value.trim(),
    description: $('#plan-desc').value.trim(),
    start_date: $('#plan-start').value,
    end_date: $('#plan-end').value,
  };
  if (id && $('#plan-status')) payload.status = $('#plan-status').value;
  try {
    if (id) await api(`/api/plans/${id}`, { method: 'PUT', body: payload });
    else await api('/api/plans', { method: 'POST', body: payload });
    closeModal(true);
    toast(id ? '计划已更新' : '计划已创建');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function deletePlan(id) {
  if (!(await uiConfirm('确定删除这个学习计划吗？其下的阶段和任务也会一并删除。', { title: '删除学习计划', okText: '确定删除', danger: true }))) return;
  try {
    await api(`/api/plans/${id}`, { method: 'DELETE' });
    toast('计划已删除');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
function openPhaseForm(planId, phaseId = null) {
  const plan = findPlan(planId);
  const phase = phaseId ? findPhase(planId, phaseId) : null;
  if (!plan) { toast('未找到所属计划', 'error'); return; }
  const isEdit = !!phase;
  const criteria = phase?.criteria || { min_task_pct: 100, min_avg_score: 60 };
  openModal(isEdit ? '编辑阶段' : '添加阶段', `
    <form id="phase-form" data-plan-id="${plan.id}" data-phase-id="${isEdit ? phase.id : ''}">
      <div class="form-grid">
        <div class="field span-2"><label>阶段名称</label><input class="input" id="phase-name" required value="${esc(phase?.name || '')}" placeholder="例如：基础夯实 · 第 1-10 周"></div>
        <div class="field"><label>开始日期</label><input class="input" type="date" id="phase-start" required value="${phase?.start_date || plan.start_date}"></div>
        <div class="field"><label>结束日期</label><input class="input" type="date" id="phase-end" required value="${phase?.end_date || plan.end_date}"></div>
        <div class="field span-2"><label>阶段目标</label><textarea class="textarea" id="phase-goal" rows="3" placeholder="这个阶段要完成什么…">${esc(phase?.goal || '')}</textarea></div>
        <div class="field"><label>最少任务完成率（%）</label><input class="input" type="number" min="0" max="100" id="phase-min-task" value="${Number(criteria.min_task_pct ?? 100)}"></div>
        <div class="field"><label>测试均分目标（%）</label><input class="input" type="number" min="0" max="100" id="phase-min-score" value="${Number(criteria.min_avg_score ?? 60)}"></div>
      </div>
      <div class="grade-hint" style="margin-top:8px">阶段按任务完成率与关联测试均分自动判定；笔记或测试达标后任务会自动勾选，阶段不依赖手动确认。</div>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">${isEdit ? '保存阶段' : '添加阶段'}</button>
      </div>
    </form>`, { wide: true });
}
async function submitPhaseForm(form) {
  const planId = Number(form.dataset.planId);
  const phaseId = form.dataset.phaseId;
  const payload = {
    name: $('#phase-name').value.trim(),
    start_date: $('#phase-start').value,
    end_date: $('#phase-end').value,
    goal: $('#phase-goal').value.trim(),
    criteria: {
      min_task_pct: Number($('#phase-min-task').value || 100),
      min_avg_score: Number($('#phase-min-score').value || 60),
    },
  };
  try {
    let res;
    if (phaseId) res = await api(`/api/phases/${phaseId}`, { method: 'PUT', body: payload });
    else res = await api(`/api/plans/${planId}/phases`, { method: 'POST', body: payload });
    for (const ph of (res.phases || [])) state.openPhases.add(Number(ph.id));
    closeModal(true);
    toast(phaseId ? '阶段已更新' : '阶段已添加');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function deletePhase(planId, phaseId) {
  if (!(await uiConfirm('确定删除这个阶段吗？阶段内的任务将保留为未分阶段任务。', { title: '删除阶段', okText: '确定删除', danger: true }))) return;
  try {
    await api(`/api/phases/${phaseId}`, { method: 'DELETE' });
    state.openPhases.delete(Number(phaseId));
    toast('阶段已删除');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function openTaskForm(planId, phaseId = '', task = null) {
  let plan = findPlan(planId);
  if (!plan) {
    try { plan = await api(`/api/plans/${planId}`); } catch (err) { toast(err.message, 'error'); return; }
  }
  const isEdit = !!task;
  const phases = plan.phases || [];
  const selectedPhase = task?.phase_id ?? phaseId ?? '';
  const phaseOptions = `<option value="">未分阶段</option>` + phases.map((ph) =>
    `<option value="${ph.id}" ${String(ph.id) === String(selectedPhase) ? 'selected' : ''}>${esc(ph.name)}</option>`).join('');
  const typeOptions = Object.entries(TASK_TYPE_LABEL).map(([k, v]) =>
    `<option value="${k}" ${(task?.task_type || 'study') === k ? 'selected' : ''}>${v}</option>`).join('');
  const priorityOptions = Object.entries(TASK_PRIORITY_LABEL).map(([k, v]) =>
    `<option value="${k}" ${(task?.priority || 'P1') === k ? 'selected' : ''}>${v}</option>`).join('');
  const statusField = isEdit ? `<div class="field"><label>任务状态</label><select class="select" id="task-status">${Object.entries(TASK_STATUS_LABEL).map(([k, v]) => `<option value="${k}" ${task.status === k ? 'selected' : ''}>${v}</option>`).join('')}</select></div>` : '';
  openModal(isEdit ? '编辑任务' : '添加任务', `
    <form id="task-form" data-plan-id="${plan.id}" data-task-id="${isEdit ? task.id : ''}">
      <div class="form-grid">
        <div class="field span-2"><label>任务标题</label><input class="input" id="task-title" required value="${esc(task?.title || '')}" placeholder="例如：完成第 11 章笔记并做 15 题"></div>
        <div class="field span-2"><label>任务说明</label><textarea class="textarea" id="task-desc" rows="2" placeholder="具体要做什么、完成标准…">${esc(task?.description || '')}</textarea></div>
        <div class="field"><label>计划日期</label><input class="input" type="date" id="task-date" required value="${task?.task_date || todayISO()}"></div>
        <div class="field"><label>截止日期</label><input class="input" type="date" id="task-due" value="${task?.due_date || task?.task_date || todayISO()}"></div>
        <div class="field"><label>任务类型</label><select class="select" id="task-type">${typeOptions}</select></div>
        <div class="field"><label>优先级</label><select class="select" id="task-priority">${priorityOptions}</select></div>
        <div class="field"><label>所属章节</label><select class="select" id="task-chapter">${chapterSelectOptions(task?.chapter_id ?? '', '不关联章节')}</select></div>
        <div class="field"><label>预计用时（分钟）</label><input class="input" type="number" min="0" id="task-minutes" value="${task?.estimated_minutes ?? 30}"></div>
        <div class="field"><label>所属阶段</label><select class="select" id="task-phase">${phaseOptions}</select></div>
        ${statusField}
      </div>
      <div class="grade-hint" style="margin-top:8px">完成任务条件会根据任务类型、标题与章节自动生成；任务详情里可以改为学习笔记完成、测试达标、笔记 + 测试、错题回炉（清空到期）或手动确认。</div>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">${isEdit ? '保存任务' : '添加任务'}</button>
      </div>
    </form>`, { wide: true });
}
async function submitTaskForm(form) {
  const planId = Number(form.dataset.planId);
  const taskId = form.dataset.taskId;
  const phaseVal = $('#task-phase').value;
  const payload = {
    title: $('#task-title').value.trim(),
    description: $('#task-desc').value.trim(),
    task_date: $('#task-date').value,
    due_date: $('#task-due').value || $('#task-date').value,
    task_type: $('#task-type').value,
    priority: $('#task-priority').value,
    chapter_id: $('#task-chapter').value ? Number($('#task-chapter').value) : null,
    estimated_minutes: Number($('#task-minutes').value || 0),
    phase_id: phaseVal ? Number(phaseVal) : null,
  };
  if (taskId && $('#task-status')) payload.status = $('#task-status').value;
  let becameCompleted = false;
  try {
    if (taskId && payload.status === 'completed') {
      try {
        const beforeTask = await api(`/api/tasks/${taskId}`);
        becameCompleted = beforeTask.completed !== true;
      } catch (err) { /* 忽略预读失败，不阻塞保存 */ }
    }
    if (taskId) {
      await api(`/api/tasks/${taskId}`, { method: 'PUT', body: payload });
      if (becameCompleted) {
        try {
          const updatedTask = await api(`/api/tasks/${taskId}`);
          await announceTaskCompleted(updatedTask);
        } catch (err) { /* 忽略庆祝提示失败 */ }
      }
    } else {
      await api(`/api/plans/${planId}/tasks`, { method: 'POST', body: payload });
    }
    if (payload.phase_id) state.openPhases.add(Number(payload.phase_id));
    closeModal(true);
    if (!becameCompleted) toast(taskId ? '任务已更新' : '任务已添加');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function deleteTask(id) {
  if (!(await uiConfirm('确定删除这个任务吗？', { title: '删除任务', okText: '确定删除', danger: true }))) return;
  try {
    await api(`/api/tasks/${id}`, { method: 'DELETE' });
    toast('任务已删除');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function toggleTask(el) {
  const id = Number(el.dataset.taskId);
  const currentlyDone = el.dataset.completed === '1';
  try {
    const task = await api(`/api/tasks/${id}`, { method: 'PUT', body: { completed: !currentlyDone } });
    if (currentlyDone) toast('任务已恢复为待完成');
    else await announceTaskCompleted(task);
    await resolveRoute();
  } catch (err) {
    el.checked = currentlyDone;
    toast(err.message, 'error');
  }
}

async function openTaskDetail(taskId) {
  let task;
  let papers = [];
  try {
    const [taskRes, papersRes] = await Promise.all([api(`/api/tasks/${taskId}`), api('/api/papers')]);
    task = taskRes;
    papers = papersRes.items || [];
  } catch (err) {
    toast(err.message, 'error');
    return;
  }
  const rule = task.rule || { kind: 'manual' };
  const kind = rule.kind || 'manual';
  const note = task.deliverable || {};
  const kindOpts = Object.entries(PLAN_RULE_KIND_LABEL).map(([k, v]) =>
    `<option value="${k}" ${kind === k ? 'selected' : ''}>${v}</option>`).join('');
  const modeOpts = Object.entries({ practice: '章节练习 / 错题 / 自定义', daily: '日测 / 周测', exam: '模拟 / 真题套卷' }).map(([k, v]) =>
    `<option value="${k}" ${(rule.session_mode || 'practice') === k ? 'selected' : ''}>${v}</option>`).join('');
  const paperOpts = `<option value="">自动选择套卷（按题量最多）</option>` + papers.map((p) =>
    `<option value="${p.id}" ${Number(rule.paper_id) === Number(p.id) ? 'selected' : ''}>${esc(p.title)} · ${p.question_count} 题</option>`).join('');
  const selectedCids = new Set((rule.chapter_ids || []).map(Number));
  const chapterChecks = state.chapters.map((c) =>
    `<label class="check-inline rule-chapter-item"><input type="checkbox" class="rule-chapter" value="${c.id}" ${selectedCids.has(Number(c.id)) ? 'checked' : ''}> ${esc(c.name)}</label>`).join('');
  const showChapters = ['notes', 'test', 'combo'].includes(kind);
  const showTest = ['test', 'combo'].includes(kind);
  const html = `
    <div class="task-detail-top">
      <div class="task-detail-title">${esc(task.title)}</div>
      <div class="btn-row">${taskRuleBadge(task)}${taskAdaptBadge(task)}<span class="badge gray">${esc(task.type_label || '')}</span>${task.chapter_name ? `<span class="badge">${esc(task.chapter_name)}</span>` : ''}</div>
    </div>
    ${task.description ? `<p class="task-detail-desc">${esc(task.description)}</p>` : ''}
    <div class="task-meta"><span class="badge gray">计划日期 ${fmtDateFull(task.task_date)}</span>${task.estimated_minutes ? `<span class="tiny muted">预计 ${task.estimated_minutes} 分钟</span>` : ''}${task.completed_at ? `<span class="tiny muted">完成于 ${fmtDateTime(task.completed_at)}</span>` : ''}</div>
    <div class="task-detail-card">
      <div class="task-detail-card-title">完成进度 <span>${Math.round(Number(task.progress?.percent) || 0)}%</span></div>
      ${taskProgressHtml(task)}
      ${taskRequirementsHtml(task)}
      <div class="task-links">${taskLinkButtons(task, false)}</div>
      <div class="task-detail-hint">${kind === 'wrong' ? '自动判定：当日到期的错题全部复习、标记已掌握或移出后，本任务会自动勾选，无需手动确认。' : '自动判定：章节学习笔记在“知识点”页逐章勾选完成；测试在交卷并达到条件后自动计入；笔记和测试都达标后任务会自动完成，无需额外提交交付物。'}${kind === 'manual' ? ' 当前任务设置为手动确认。' : ''}</div>
    </div>
    <form id="task-note-form" data-task-id="${task.id}" class="task-detail-section">
      <h4>任务备注 <span class="tiny muted">可选 · 不影响自动判定</span></h4>
      <div class="field"><label>学习记录 / 备注</label><textarea class="textarea" id="task-note-content" rows="3" placeholder="记录学习心得、疑问或补充说明…">${esc(note.content || '')}</textarea></div>
      <div class="field"><label>参考链接（可选）</label><input class="input" id="task-note-link" value="${esc(note.link || '')}" placeholder="例如学习笔记路径、题库链接或 https://..."></div>
      <div class="btn-row"><button class="btn soft sm" type="submit">保存备注</button><span class="tiny muted">备注只供自己查看，不需要作为交付物</span></div>
    </form>
    <details class="task-rule-box">
      <summary>调整自动完成条件（高级）</summary>
      <form id="task-rule-form" data-task-id="${task.id}">
        <div class="form-grid">
          <div class="field"><label>完成条件类型</label><select class="select" id="rule-kind">${kindOpts}</select></div>
        </div>
        <div data-rule-group="chapters" ${showChapters ? '' : 'style="display:none"'}>
          <div class="rule-chapters"><span class="tiny muted">选择本任务要求完成的章节笔记与测试范围；不选时按任务所属章节处理</span><div>${chapterChecks}</div></div>
        </div>
        <div data-rule-group="test" ${showTest ? '' : 'style="display:none"'}>
          <div class="form-grid" style="margin-top:10px">
            <div class="field"><label>最少完成题数</label><input class="input" type="number" min="1" max="200" id="rule-min-questions" value="${Number(rule.min_questions || 10)}"></div>
            <div class="field"><label>最低得分率（%）</label><input class="input" type="number" min="0" max="100" id="rule-min-score" value="${Number(rule.min_score_pct ?? 60)}"></div>
            <div class="field"><label>可计入测试类型</label><select class="select" id="rule-mode">${modeOpts}</select></div>
            <div class="field"><label>指定套卷（可选）</label><select class="select" id="rule-paper">${paperOpts}</select></div>
          </div>
          <label class="check-inline" style="margin-top:8px"><input type="checkbox" id="rule-require-paper" ${rule.require_paper ? 'checked' : ''}> 必须完成一张套卷（未指定时自动选最大套卷）</label>
          <label class="check-inline" style="margin-top:8px"><input type="checkbox" id="rule-allow-auto-adapt" ${rule.allow_auto_adapt ? 'checked' : ''}> 题库不足时按可用题量自动调整（关闭后题量不足将提示待导入）</label>
        </div>
        <div class="grade-hint" style="margin-top:8px">笔记：在“知识点”页逐章勾选完成；测试：任意一次满足条件即达标，以最佳成绩为准；笔记 + 测试：两个条件都达标才会自动勾选；错题回炉：清空任务日到期的错题后自动勾选。任一条件不再满足时，任务会自动恢复为未完成。</div>
        <div class="modal-actions"><button type="button" class="btn" data-close-modal>取消</button><button type="submit" class="btn primary">保存完成条件</button></div>
      </form>
    </details>`;
  openModal(`任务详情 · ${task.title}`, html, { wide: true });
  $$('[data-close-on-nav]', modalRoot).forEach((a) => a.addEventListener('click', () => closeModal(true)));
  const kindSel = $('#rule-kind');
  if (kindSel) {
    const sync = () => {
      const cur = kindSel.value;
      $$('[data-rule-group]').forEach((node) => {
        const group = node.dataset.ruleGroup;
        let show = false;
        if (group === 'chapters') show = cur === 'notes' || cur === 'test' || cur === 'combo';
        if (group === 'test') show = cur === 'test' || cur === 'combo';
        node.style.display = show ? '' : 'none';
      });
    };
    kindSel.addEventListener('change', sync);
    sync();
  }
}

async function submitTaskNoteForm(form) {
  const id = Number(form.dataset.taskId);
  const content = $('#task-note-content').value.trim();
  const link = $('#task-note-link').value.trim();
  try {
    await api(`/api/tasks/${id}/note`, { method: 'PUT', body: { content, link } });
    toast('备注已保存');
    closeModal(true);
    await resolveRoute();
    await openTaskDetail(id);
  } catch (err) { toast(err.message, 'error'); }
}

async function submitTaskRuleForm(form) {
  const id = Number(form.dataset.taskId);
  const kind = $('#rule-kind').value;
  const rule = { kind };
  const cids = $$('#task-rule-form .rule-chapter:checked').map((el) => Number(el.value));
  if (kind === 'notes') {
    rule.chapter_ids = cids;
  } else if (kind === 'test' || kind === 'combo') {
    rule.min_questions = Number($('#rule-min-questions').value || 10);
    rule.min_score_pct = Number($('#rule-min-score').value || 60);
    rule.session_mode = $('#rule-mode').value;
    const paperVal = $('#rule-paper').value;
    rule.paper_id = paperVal ? Number(paperVal) : null;
    rule.require_paper = $('#rule-require-paper').checked;
    rule.allow_auto_adapt = $('#rule-allow-auto-adapt').checked;
    rule.chapter_ids = cids;
  }
  try {
    await api(`/api/tasks/${id}`, { method: 'PUT', body: { rule } });
    toast('完成条件已更新，任务已重新判定');
    closeModal(true);
    await resolveRoute();
    await openTaskDetail(id);
  } catch (err) { toast(err.message, 'error'); }
}

/* =========================================================
   10. 答题记录
   ========================================================= */
async function renderHistory(seq) {
  const data = await api('/api/sessions?limit=200');
  if (!isCurrent(seq)) return;
  if (!state.historyTab) state.historyTab = 'all';
  if (!state.historyFilter) state.historyFilter = { q: '', evaluation_status: '' };
  const filterQ = String(state.historyFilter.q || '').trim().toLowerCase();
  const filterEval = state.historyFilter.evaluation_status || '';
  const all = data.items || [];
  const items = all.filter((s) => {
    if (state.historyTab !== 'all' && s.status !== state.historyTab) return false;
    if (filterEval) {
      if (s.status !== 'completed') return false;
      if (filterEval === 'none') { if (s.evaluation_status) return false; }
      else if (s.evaluation_status !== filterEval) return false;
    }
    if (filterQ) {
      const hay = `${s.title || ''} ${s.mode_label || ''} ${s.paper_title || ''}`.toLowerCase();
      if (!hay.includes(filterQ)) return false;
    }
    return true;
  });
  const completed = all.filter((s) => s.status === 'completed').length;
  const inProgress = all.filter((s) => s.status === 'in_progress').length;
  setHeader('答题记录', '答题记录与成绩单', `<button class="btn soft sm" data-action="start-practice" data-count="15">开始一组练习</button>`);
  const tabs = [['all', `全部 ${all.length}`], ['completed', `已完成 ${completed}`], ['in_progress', `进行中 ${inProgress}`]]
    .map(([k, v]) => `<button class="tab ${state.historyTab === k ? 'active' : ''}" data-action="history-tab" data-tab="${k}">${v}</button>`).join('');
  const evalOptions = [['', '全部评价状态'], ['done', 'AI 已评价'], ['pending', 'AI 生成中'], ['failed', '生成失败'], ['stale', '评分已变更 · 待更新'], ['none', '未生成评价']]
    .map(([v, label]) => `<option value="${v}" ${filterEval === v ? 'selected' : ''}>${label}</option>`).join('');
  const evalBadge = (s) => {
    if (s.status !== 'completed') return '<span class="small muted">—</span>';
    const map = {
      done: ['AI 已评价', 'green'], pending: ['AI 生成中', 'gold'], failed: ['生成失败', 'red'],
      stale: ['评分已变更 · 待更新', 'orange'], '': ['未生成', 'gray'],
    };
    const [label, cls] = map[s.evaluation_status || ''] || [s.evaluation_status, 'gray'];
    const when = s.evaluation_at ? `评价 ${fmtDateTime(s.evaluation_at)}` : (s.archived_at ? `归档 ${fmtDateTime(s.archived_at)}` : '');
    return `<div><span class="badge ${cls}">${escapeHtml(label)}</span>${when ? `<div class="tiny muted" style="margin-top:4px">${escapeHtml(when)}</div>` : ''}</div>`;
  };
  const rows = items.map((s) => {
    const scoreText = (s.earned_score !== null && s.earned_score !== undefined) ? `${fmtScore(s.earned_score)} / ${fmtScore(s.total_score)}` : '—';
    const acc = s.accuracy === null || s.accuracy === undefined ? '—' : `${s.accuracy}%`;
    const elapsed = s.time_spent_seconds || s.elapsed_seconds || 0;
    const missingEval = s.status === 'completed' && ['', 'failed', 'stale'].includes(s.evaluation_status || '');
    const evalBtn = missingEval
      ? `<button class="btn soft sm" data-action="history-evaluate" data-id="${s.id}">${s.evaluation_status === 'failed' ? '重试评价' : s.evaluation_status === 'stale' ? '更新评价' : '生成评价'}</button>` : '';
    const actions = s.status === 'in_progress'
      ? `<a class="btn primary sm" href="#/session/${s.id}">继续答题</a><button class="btn danger sm" data-action="delete-session" data-id="${s.id}">删除</button>`
      : `<a class="btn soft sm" href="#/session/${s.id}">查看结果</a>${evalBtn}<button class="btn danger sm" data-action="delete-session" data-id="${s.id}">删除</button>`;
    return `<tr>
      <td class="nowrap">${fmtDateTime(s.started_at)}</td>
      <td><b>${esc(s.title || '未命名')}</b><div class="tiny muted">${esc(s.mode_label || '')}${s.paper_title ? ` · ${esc(s.paper_title)}` : ''}</div></td>
      <td>${historyStatusBadge(s.status)}</td>
      <td class="nowrap">${escapeHtml(scoreText)}</td>
      <td class="${accuracyClass(s.accuracy)}">${escapeHtml(acc)}</td>
      <td class="nowrap">${fmtDuration(elapsed)}</td>
      <td>${evalBadge(s)}</td>
      <td><div class="btn-row">${actions}</div></td>
    </tr>`;
  }).join('');
  viewEl().innerHTML = `
    <div class="tabs">${tabs}</div>
    <form id="history-filter-form" class="filter-bar">
      <input class="input" id="history-q" value="${esc(state.historyFilter.q || '')}" placeholder="搜索试卷标题、套卷或模式…">
      <select class="select" id="history-eval">${evalOptions}</select>
      <button class="btn primary sm" type="submit">查询</button>
      <button class="btn ghost sm" type="button" data-action="history-reset-filter">重置</button>
    </form>
    ${items.length ? `<div class="table-wrap"><table class="table">
      <thead><tr><th>开始时间</th><th>试卷 / 模式</th><th>状态</th><th>得分</th><th>客观正确率</th><th>用时</th><th>AI 评价 / 归档</th><th>操作</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>` : `<div class="card card-pad"><div class="empty"><div class="empty-mark">∅</div>还没有${state.historyTab === 'all' && !filterQ && !filterEval ? '' : '符合条件的'}答题记录。<div style="margin-top:12px"><button class="btn primary sm" data-action="start-practice" data-count="15">开始一组练习</button></div></div></div>`}
    <p class="small muted" style="margin-top:14px">每次交卷都会归档成绩、题目作答快照与 AI 评价；可按标题和评价状态查询，点击“查看结果”回看评价并调整自评分（改分会标记评价待更新）。</p>`;
}
function escapeHtml(s) { return esc(s); }
async function deleteSession(id) {
  if (!(await uiConfirm('确定删除这条答题记录吗？该次答题的作答和得分会一并删除。', { title: '删除答题记录', okText: '确定删除', danger: true }))) return;
  try {
    await api(`/api/sessions/${id}`, { method: 'DELETE' });
    toast('答题记录已删除');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}

/* =========================================================
   11. 设置与数据
   ========================================================= */
async function renderSettings(seq) {
  const [settings, health, routes] = await Promise.all([api('/api/settings'), api('/api/health'), api('/api/ai/routes')]);
  if (!isCurrent(seq)) return;
  state.settings = settings;
  state.aiRoutes = (routes && routes.items) || [];
  updateSidebar();
  const counts = health.counts || {};
  const countLabels = { questions: '题目', knowledge_points: '知识点', documents: '资料', papers: '套卷', study_plans: '计划', plan_tasks: '计划任务', wrong_book: '错题本', attempts: '作答记录' };
  const countItems = Object.entries(counts).map(([k, v]) =>
    `<div class="mini-stat"><div class="n">${v}</div><div class="t">${esc(countLabels[k] || k)}</div></div>`).join('');
  setHeader('设置与数据', '设置与数据管理', `<button class="btn soft sm" data-action="sync-import">同步资料</button><button class="btn primary sm" data-action="backup-db">备份数据库</button>`);
  viewEl().innerHTML = `
    <div class="mini-stats" style="grid-template-columns:repeat(4,minmax(0,1fr))">${countItems}</div>
    <div class="settings-grid">
      <div class="card card-pad">
        <div class="section-title" style="margin:0 0 4px"><h2>备考设置</h2><span class="sub">影响倒计时与每日目标</span></div>
        <form id="settings-form">
          <div class="form-grid">
            <div class="field span-2"><label>考试名称</label><input class="input" id="set-exam-name" value="${esc(settings.exam_name || '')}"></div>
            <div class="field"><label>考试日期</label><input class="input" type="date" id="set-exam-date" value="${esc(settings.exam_date || '')}"></div>
            <div class="field"><label>日期说明</label><input class="input" id="set-exam-note" value="${esc(settings.exam_date_note || '')}" placeholder="以官方考试公告为准"></div>
            <div class="field"><label>工作日学习目标（分钟）</label><input class="input" type="number" min="0" id="set-weekday" value="${esc(settings.weekday_minutes ?? '')}"></div>
            <div class="field"><label>周末学习目标（分钟）</label><input class="input" type="number" min="0" id="set-weekend" value="${esc(settings.weekend_minutes ?? '')}"></div>
            <div class="field"><label>每日题量目标</label><input class="input" type="number" min="0" id="set-goal" value="${esc(settings.daily_question_goal ?? '')}"></div>
          </div>
          <div class="btn-row" style="margin-top:14px"><button type="submit" class="btn primary">保存设置</button></div>
        </form>
      </div>
      <div class="card card-pad">
        <div class="section-title" style="margin:0 0 4px"><h2>数据管理</h2><span class="sub">本地 SQLite · 单机保存</span></div>
        <div class="data-action-row">
          <div><div class="data-action-title">重新同步源资料</div><div class="data-action-desc">扫描 软件设计师备考 目录中的 Markdown 笔记与测试题，幂等写入数据库；已手动编辑的条目不会被覆盖。</div></div>
          <button class="btn soft sm" data-action="sync-import">立即同步</button>
        </div>
        <div class="data-action-row">
          <div><div class="data-action-title">导入自动化资料包</div><div class="data-action-desc">把外部任务生成的 JSON（题目、知识点、计划、资料）写入数据库。</div></div>
          <button class="btn soft sm" data-action="open-bundle-import">导入 JSON</button>
        </div>
        <div class="data-action-row">
          <div><div class="data-action-title">导出全部数据</div><div class="data-action-desc">下载 JSON 备份，包含题库、笔记、计划、作答与错题本。</div></div>
          <a class="btn soft sm" href="/api/export">导出 JSON</a>
        </div>
        <div class="data-action-row">
          <div><div class="data-action-title">备份数据库文件</div><div class="data-action-desc">在 data/backups 下生成一份 SQLite 数据库备份。</div></div>
          <button class="btn soft sm" data-action="backup-db">立即备份</button>
        </div>
        <div class="data-action-row">
          <div><div class="data-action-title">数据库位置</div><div class="data-action-desc">${esc(settings.db_path || '')}</div></div>
        </div>
        <div class="data-action-row">
          <div><div class="data-action-title">版本</div><div class="data-action-desc">${esc(settings.app_name || '')} ${esc(settings.app_version || '')}</div></div>
        </div>
      </div>
    </div>
    ${renderAiSettingsCard(settings, state.aiRoutes)}
    <div class="card card-pad" style="margin-top:16px">
      <div class="section-title" style="margin:0 0 8px"><h2>自动化入库接口</h2><span class="sub">供定时任务调用</span></div>
      <div class="code-block">POST http://127.0.0.1:8765/api/import/sync
  · 重新扫描源目录 Markdown 资料（笔记、测试题、真题精选）

POST http://127.0.0.1:8765/api/import/bundle
  · 请求体：{ "label": "auto-2026-12-27", "bundle": { "questions": [...], "knowledge_points": [...], "plans": [...], "documents": [...] } }
  · 按 uid 幂等写入，不覆盖已有作答记录

GET  http://127.0.0.1:8765/api/export
  · 导出全部学习数据 JSON</div>
      <p class="small muted" style="margin:12px 0 0">前端每次调用实时读写本地 SQLite 数据库；修改会立即反映到概览、题库、错题本与计划中。</p>
    </div>`;
}
async function submitSettingsForm(form) {
  const payload = {
    exam_name: $('#set-exam-name').value.trim(),
    exam_date: $('#set-exam-date').value,
    exam_date_note: $('#set-exam-note').value.trim(),
    weekday_minutes: Number($('#set-weekday').value || 0),
    weekend_minutes: Number($('#set-weekend').value || 0),
    daily_question_goal: Number($('#set-goal').value || 0),
  };
  try {
    const res = await api('/api/settings', { method: 'PUT', body: payload });
    state.settings = res;
    updateSidebar();
    toast('设置已保存');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function backupDatabase() {
  try {
    const res = await api('/api/backup', { method: 'POST' });
    openModal('数据库备份成功', `<p class="small">备份文件已生成：</p><div class="result-box">${esc(res.path || res.name || '')}</div><div class="modal-actions"><button class="btn primary sm" data-close-modal>知道了</button></div>`);
  } catch (err) { toast(err.message, 'error'); }
}
function openBundleImport() {
  openModal('导入自动化资料包', `
    <form id="bundle-form">
      <div class="grade-hint" style="margin-bottom:8px">粘贴 JSON 资料包。支持 questions / knowledge_points / plans / documents；按 uid 幂等写入，不会删除已有作答记录。</div>
      <textarea class="textarea" id="bundle-json" rows="14" placeholder='{"questions":[{"uid":"auto:q:1","stem":"题目","question_type":"single","answer":["A"],"options":[{"key":"A","text":"选项 A"}],"chapter_id":1,"source_type":"auto"}]}'></textarea>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">导入数据库</button>
      </div>
    </form>`, { wide: true });
}
async function submitBundleForm(form) {
  let bundle;
  try { bundle = JSON.parse($('#bundle-json').value); } catch (err) { toast('JSON 格式错误：' + err.message, 'error'); return; }
  if (!bundle || typeof bundle !== 'object') { toast('资料包应为一个 JSON 对象', 'error'); return; }
  try {
    const res = await api('/api/import/bundle', { method: 'POST', body: { bundle, label: 'manual-ui' } });
    closeModal(true);
    const errCount = (res.errors || []).length;
    toast(`导入完成：题目 ${res.questions || 0}、知识点 ${res.knowledge_points || 0}、计划 ${res.plans || 0}、任务 ${res.tasks || 0}${errCount ? `，${errCount} 个错误` : ''}`, errCount ? 'warn' : 'ok', 4500);
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function syncImport(el) {
  const oldText = el ? el.textContent : '';
  if (el) { el.disabled = true; el.textContent = '同步中…'; }
  try {
    const stats = await api('/api/import/sync', { method: 'POST' });
    state.lastSyncStats = stats;
    const errCount = (stats.errors || []).length;
    toast(`同步完成：题目 ${stats.questions || 0}（新增 ${stats.questions_created || 0}）、知识点 ${stats.knowledge_points || 0}、套卷 ${stats.papers || 0}、资料 ${stats.documents || 0}${errCount ? `，${errCount} 个错误` : ''}`, errCount ? 'warn' : 'ok', 4800);
    await resolveRoute();
  } catch (err) {
    if (el) { el.disabled = false; el.textContent = oldText; }
    toast(err.message, 'error');
  }
}

/* =========================================================
   表单提交与操作分发
   ========================================================= */
async function submitPracticeForm(form) {
  const count = Number($('#practice-count').value || 15);
  const chapterVal = $('#practice-chapter').value;
  const payload = { mode: 'practice', count };
  if (chapterVal) payload.chapter_id = Number(chapterVal);
  try {
    const res = await api('/api/sessions', { method: 'POST', body: payload });
    closeModal(true);
    navigate(`/session/${res.id}`);
  } catch (err) { toast(err.message, 'error'); }
}
function openPracticeModal(defaultCount = 15, chapterId = '') {
  const counts = [5, 10, 15, 20, 25];
  if (!counts.includes(Number(defaultCount))) counts.push(Number(defaultCount));
  const opts = counts.map((n) => `<option value="${n}" ${Number(n) === Number(defaultCount) ? 'selected' : ''}>${n} 题</option>`).join('');
  const chapters = chapterSelectOptions(chapterId, '全部章节');
  openModal('开始练习', `
    <form id="practice-form">
      <div class="form-grid">
        <div class="field"><label>题量</label><select class="select" id="practice-count">${opts}</select></div>
        <div class="field"><label>练习范围</label><select class="select" id="practice-chapter">${chapters}</select></div>
      </div>
      <div class="grade-hint" style="margin-top:10px">随机抽取题目，提交后自动判分；答错的题目会自动进入错题本，按间隔复习。</div>
      <div class="modal-actions">
        <button type="button" class="btn" data-close-modal>取消</button>
        <button type="submit" class="btn primary">开始答题</button>
      </div>
    </form>`);
}
async function submitWrongNoteForm(form) {
  const qid = form.dataset.qid;
  try {
    await api(`/api/wrong-book/${qid}`, { method: 'PUT', body: { reason: $('#wn-reason').value.trim(), note: $('#wn-note').value.trim() } });
    closeModal(true);
    toast('错因与笔记已保存');
    await resolveRoute();
  } catch (err) { toast(err.message, 'error'); }
}
async function submitGradeForm(form) {
  const sid = Number(form.dataset.sid);
  const qid = Number(form.dataset.qid);
  const fd = new FormData(form);
  try {
    const res = await api(`/api/sessions/${sid}/grade`, { method: 'POST', body: { question_id: qid, self_score: Number(fd.get('self_score')), comment: fd.get('comment') || '' } });
    renderSessionResult(res.session);
    toast('评分已保存');
    refreshWrongBadge();
  } catch (err) { toast(err.message, 'error'); }
}
async function submitHistoryFilterForm(form) {
  state.historyFilter = {
    q: String($('#history-q')?.value || '').trim(),
    evaluation_status: String($('#history-eval')?.value || ''),
  };
  await resolveRoute();
}
async function openWrongEditByQid(qid) {
  try {
    const data = await api('/api/wrong-book');
    const item = (data.items || []).find((it) => Number(it.question.id) === Number(qid));
    openWrongEdit(qid, item?.reason || '', item?.note || '');
  } catch (err) { toast(err.message, 'error'); }
}
async function handleAction(action, el) {
  switch (action) {
    case 'sync-import': await syncImport(el); break;
    case 'start-practice': openPracticeModal(Number(el.dataset.count) || 15, el.dataset.chapterId || ''); break;
    case 'start-paper': {
      const res = await api('/api/sessions', { method: 'POST', body: { paper_id: Number(el.dataset.id) } });
      navigate(`/session/${res.id}`);
      break;
    }
    case 'start-review': {
      const mode = el.dataset.mode || 'review';
      try {
        const payload = { mode };
        if (mode === 'review') {
          payload.due_date = todayISO();
          payload.title = '今日到期错题复习';
        }
        const res = await api('/api/sessions', { method: 'POST', body: payload });
        navigate(`/session/${res.id}`);
      } catch (err) { toast(err.message, 'error'); }
      break;
    }
    case 'practice-question':
    case 'wrong-practice': {
      const qid = Number(el.dataset.qid);
      const res = await api('/api/sessions', { method: 'POST', body: { mode: 'custom', question_ids: [qid], title: '单题练习' } });
      closeModal(true);
      navigate(`/session/${res.id}${action === 'wrong-practice' ? '?from=wrong' : ''}`);
      break;
    }
    case 'reset-q-filters': {
      history.replaceState(null, '', '#/questions');
      state.qFilters = { page: 1, page_size: 12, search: '', chapter_id: '', source_type: '', question_type: '', unseen: false, in_wrong: false };
      await resolveRoute();
      break;
    }
    case 'q-page': {
      state.qFilters.page = Number(el.dataset.page) || 1;
      await loadQResults(state.qSeq);
      break;
    }
    case 'open-question-form': openQuestionForm(); break;
    case 'edit-question': {
      const q = await api(`/api/questions/${el.dataset.qid}`);
      openQuestionForm(q);
      break;
    }
    case 'delete-question': {
      const qid = Number(el.dataset.qid);
      if (!(await uiConfirm('确定删除这道题吗？已产生的答题记录会保留，但题目将不再出现在题库与组卷中。', { title: '删除题目', okText: '确定删除', danger: true }))) break;
      await api(`/api/questions/${qid}`, { method: 'DELETE' });
      toast('题目已删除');
      if (state.currentPage === 'questions') await loadQResults(state.qSeq); else await resolveRoute();
      break;
    }
    case 'quiz-submit': await submitQuiz(); break;
    case 'quiz-goto': await goQuiz(Number(el.dataset.index)); break;
    case 'quiz-choose': await quizChoose(el.dataset.key); break;
    case 'quiz-save-text': await quizSaveText(); break;
    case 'quiz-prev': if (state.quiz) await goQuiz(state.quiz.index - 1); break;
    case 'quiz-next': if (state.quiz) await goQuiz(state.quiz.index + 1); break;
    case 'toggle-task': await toggleTask(el); break;
    case 'open-task': await openTaskDetail(Number(el.dataset.id)); break;
    case 'start-task-test': {
      const old = el.textContent;
      el.disabled = true;
      el.textContent = '准备测试…';
      try {
        const res = await api(`/api/tasks/${Number(el.dataset.id)}/test`, { method: 'POST', body: {} });
        closeModal(true);
        toast('已按任务条件生成测试');
        navigate(`/session/${res.id}`);
      } finally {
        if (el.isConnected) { el.disabled = false; el.textContent = old; }
      }
      break;
    }
    case 'sync-plans': {
      const old = el.textContent;
      el.disabled = true;
      el.textContent = '刷新中…';
      try {
        const res = await api('/api/plans/sync', { method: 'POST', body: {} });
        toast(`进度已刷新${res.updated ? `，更新 ${res.updated} 项` : ''}`);
        await resolveRoute();
      } finally {
        if (el.isConnected) { el.disabled = false; el.textContent = old; }
      }
      break;
    }
    case 'wrong-tab': {
      state.wrongTab = el.dataset.tab || 'pending';
      if (location.hash.includes('?tab=')) navigate('/wrong'); else await resolveRoute();
      break;
    }
    case 'wrong-edit': await openWrongEditByQid(Number(el.dataset.qid)); break;
    case 'wrong-view': await openWrongViewer(Number(el.dataset.qid)); break;
    case 'wrong-mastered': {
      const qid = Number(el.dataset.qid);
      const viewerOpen = !!document.querySelector('[data-wrong-viewer]');
      await api(`/api/wrong-book/${qid}`, { method: 'PUT', body: { status: 'mastered' } });
      toast('已标记为掌握');
      await resolveRoute();
      if (viewerOpen) await openWrongViewer(qid);
      break;
    }
    case 'wrong-reset': {
      const qid = Number(el.dataset.qid);
      const viewerOpen = !!document.querySelector('[data-wrong-viewer]');
      await api(`/api/wrong-book/${qid}`, { method: 'PUT', body: { reset: true } });
      toast('已重新加入复习');
      await resolveRoute();
      if (viewerOpen) await openWrongViewer(qid);
      break;
    }
    case 'wrong-delete': {
      const qid = Number(el.dataset.qid);
      const viewerOpen = !!document.querySelector('[data-wrong-viewer]');
      let nextId = null;
      if (viewerOpen) {
        const ids = (state.wrongItems || []).map(Number);
        const idx = ids.indexOf(qid);
        if (ids.length > 1 && idx >= 0) nextId = ids[(idx + 1) % ids.length];
      }
      if (!(await uiConfirm('确定从错题本移除这道题吗？题目本身和答题记录不会删除。', { title: '移出错题本', okText: '移出错题本', danger: true }))) break;
      await api(`/api/wrong-book/${qid}`, { method: 'DELETE' });
      toast('已从错题本移除');
      await resolveRoute();
      if (viewerOpen) {
        if (nextId) await openWrongViewer(nextId);
        else closeModal(true);
      }
      break;
    }
    case 'result-wrong-remove': {
      const sid = Number(el.dataset.sid);
      const qid = Number(el.dataset.qid);
      const old = el.textContent;
      el.disabled = true;
      el.textContent = '移除中…';
      try {
        await api(`/api/wrong-book/${qid}`, { method: 'DELETE' });
        state.wrongDecisions[wrongDecisionKey(sid, qid)] = 'removed';
        refreshWrongDecisionBox(sid, qid);
        refreshWrongBulkBox(sid);
        toast('已从错题本移除');
        refreshWrongBadge();
      } finally {
        if (el.isConnected) { el.disabled = false; el.textContent = old; }
      }
      break;
    }
    case 'result-wrong-keep': {
      const sid = Number(el.dataset.sid);
      const qid = Number(el.dataset.qid);
      state.wrongDecisions[wrongDecisionKey(sid, qid)] = 'kept';
      refreshWrongDecisionBox(sid, qid);
      refreshWrongBulkBox(sid);
      toast('已保留在错题本');
      break;
    }
    case 'result-wrong-remove-correct': {
      const sid = Number(el.dataset.sid);
      const targets = bulkWrongTargets(sid);
      if (!targets.length) { refreshWrongBulkBox(sid); break; }
      const ok = await uiConfirm(
        `确定把本次答对的 ${targets.length} 题全部移出错题本吗？题目和答题记录会保留，之后仍可重新加入。`,
        { title: '批量移出错题本', okText: `全部移出（${targets.length} 题）`, cancelText: '暂不移出' }
      );
      if (!ok) break;
      const old = el.textContent;
      el.disabled = true;
      el.textContent = '移除中…';
      try {
        const res = await api('/api/wrong-book/remove-correct', { method: 'POST', body: { session_id: sid } });
        for (const q of targets) {
          state.wrongDecisions[wrongDecisionKey(sid, q.id)] = 'removed';
          refreshWrongDecisionBox(sid, q.id);
        }
        refreshWrongBulkBox(sid);
        toast(`已把 ${res.removed ?? targets.length} 道答对的错题移出错题本`);
        refreshWrongBadge();
      } catch (err) {
        toast(err.message, 'error');
      } finally {
        if (el.isConnected) { el.disabled = false; el.textContent = old; }
      }
      break;
    }
    case 'new-knowledge': openKnowledgeForm(); break;
    case 'view-knowledge': await openKnowledgeViewer(Number(el.dataset.id)); break;
    case 'kp-nav': await openKnowledgeViewer(Number(el.dataset.id)); break;
    case 'edit-knowledge': await openKnowledgeFormById(Number(el.dataset.id)); break;
    case 'delete-knowledge': await deleteKnowledge(Number(el.dataset.id)); break;
    case 'set-kp-status': await setKnowledgeStatus(Number(el.dataset.id), el.dataset.status); break;
    case 'reset-kp-filters': {
      state.kpFilters = { chapter_id: '', status: '', search: '' };
      if (location.hash.includes('?')) history.replaceState(null, '', '#/knowledge');
      await resolveRoute();
      break;
    }
    case 'ask-ai-knowledge': startAiChat('knowledge', Number(el.dataset.id)); break;
    case 'ask-ai-question': startAiChat('question', Number(el.dataset.qid)); break;
    case 'ask-ai-wrong': startAiChat('wrong', Number(el.dataset.qid)); break;
    case 'ai-new': await startNewAiChat(); break;
    case 'ai-delete-conv': await deleteAiConversation(Number(el.dataset.id)); break;
    case 'test-ai': await testAiConnection(el); break;
    case 'clear-ai-key': await clearAiKey(); break;
    case 'ai-route-new': openAiRouteForm(); break;
    case 'ai-route-edit': openAiRouteForm(Number(el.dataset.id)); break;
    case 'ai-route-activate': await activateAiRoute(Number(el.dataset.id)); break;
    case 'ai-route-delete': await deleteAiRoute(Number(el.dataset.id)); break;
    case 'ai-route-test': await testAiRoute(Number(el.dataset.id), el); break;
    case 'view-document': await openDocumentViewer(Number(el.dataset.id)); break;
    case 'edit-document': await openDocumentFormById(Number(el.dataset.id)); break;
    case 'reset-doc-filters': {
      state.docFilters = { doc_type: '', search: '', chapter_id: '' };
      await resolveRoute();
      break;
    }
    case 'new-plan': openPlanForm(); break;
    case 'edit-plan': {
      const plan = findPlan(Number(el.dataset.id));
      if (plan) openPlanForm(plan);
      break;
    }
    case 'delete-plan': await deletePlan(Number(el.dataset.id)); break;
    case 'new-phase': openPhaseForm(Number(el.dataset.planId)); break;
    case 'edit-phase': openPhaseForm(Number(el.dataset.planId), Number(el.dataset.phaseId)); break;
    case 'delete-phase': await deletePhase(Number(el.dataset.planId), Number(el.dataset.phaseId)); break;
    case 'new-task': await openTaskForm(Number(el.dataset.planId), el.dataset.phaseId || '', null); break;
    case 'edit-task': {
      const found = findTask(Number(el.dataset.id));
      if (found) await openTaskForm(found.plan.id, found.task.phase_id || '', found.task);
      break;
    }
    case 'delete-task': await deleteTask(Number(el.dataset.id)); break;
    case 'history-tab': state.historyTab = el.dataset.tab || 'all'; await resolveRoute(); break;
    case 'history-reset-filter': {
      state.historyFilter = { q: '', evaluation_status: '' };
      await resolveRoute();
      break;
    }
    case 'history-evaluate': {
      const sid = Number(el.dataset.id);
      const old = el.textContent;
      el.disabled = true;
      el.textContent = '生成中…';
      try {
        await requestSessionEvaluation(sid, { silent: true });
        toast('当前评价状态已刷新，详情可点击“查看结果”');
        await resolveRoute();
      } finally {
        if (el.isConnected) { el.disabled = false; el.textContent = old; }
      }
      break;
    }
    case 'session-evaluate': {
      const sid = Number(el.dataset.id);
      const old = el.textContent;
      el.disabled = true;
      el.textContent = '生成中…';
      try {
        await requestSessionEvaluation(sid, { silent: false });
      } finally {
        if (el.isConnected) { el.disabled = false; el.textContent = old; }
      }
      break;
    }
    case 'scroll-eval': {
      const card = document.querySelector('#result-evaluation');
      if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
      break;
    }
    case 'delete-session': await deleteSession(Number(el.dataset.id)); break;
    case 'backup-db': await backupDatabase(); break;
    case 'open-bundle-import': openBundleImport(); break;
    default:
      console.warn('未处理的 action：', action);
  }
}

async function handleSubmit(e) {
  const form = e.target;
  if (!(form instanceof HTMLFormElement)) return;
  const id = form.id;
  if (!id && !form.classList.contains('grade-form')) return;
  e.preventDefault();
  try {
    if (id === 'question-form') await submitQuestionForm(form);
    else if (id === 'wrong-note-form') await submitWrongNoteForm(form);
    else if (form.classList.contains('grade-form')) await submitGradeForm(form);
    else if (id === 'practice-form') await submitPracticeForm(form);
    else if (id === 'kp-form') await submitKnowledgeForm(form);
    else if (id === 'doc-form') await submitDocumentForm(form);
    else if (id === 'plan-form') await submitPlanForm(form);
    else if (id === 'phase-form') await submitPhaseForm(form);
    else if (id === 'task-form') await submitTaskForm(form);
    else if (id === 'task-note-form') await submitTaskNoteForm(form);
    else if (id === 'task-rule-form') await submitTaskRuleForm(form);
    else if (id === 'settings-form') await submitSettingsForm(form);
    else if (id === 'ai-settings-form') await submitAiSettingsForm(form);
    else if (id === 'ai-route-form') await submitAiRouteForm(form);
    else if (id === 'bundle-form') await submitBundleForm(form);
    else if (id === 'history-filter-form') await submitHistoryFilterForm(form);
  } catch (err) {
    toast(err.message || String(err), 'error');
  }
}

function initShell() {
  const menuBtn = $('#menuBtn');
  const overlay = $('#navOverlay');
  if (menuBtn) menuBtn.addEventListener('click', () => {
    $('#sidebar')?.classList.toggle('open');
    overlay?.classList.toggle('show');
  });
  if (overlay) overlay.addEventListener('click', closeNav);
  $$('.nav-item').forEach((a) => a.addEventListener('click', closeNav));
  window.addEventListener('hashchange', () => resolveRoute());
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });
  document.addEventListener('click', async (e) => {
    const target = e.target instanceof Element ? e.target : null;
    if (!target) return;
    if (target.closest('[data-close-on-nav]')) { closeModal(true); return; }
    if (target.closest('[data-close-modal]')) { closeModal(); return; }
    if (target.matches('.modal-backdrop')) { closeModal(); return; }
    const el = target.closest('[data-action]');
    if (!el || el.disabled) return;
    try { await handleAction(el.dataset.action, el); }
    catch (err) { toast(err.message || String(err), 'error'); }
  });
  document.addEventListener('submit', handleSubmit);
  window.addEventListener('beforeunload', () => { try { captureDraft(); } catch (e) { /* ignore */ } });
}

async function boot() {
  initShell();
  try {
    const [settings, chapters] = await Promise.all([api('/api/settings'), api('/api/chapters')]);
    state.settings = settings;
    state.chapters = chapters.items || [];
    updateSidebar();
    await resolveRoute();
  } catch (err) {
    viewEl().innerHTML = errorPanel(err);
  }
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
else boot();

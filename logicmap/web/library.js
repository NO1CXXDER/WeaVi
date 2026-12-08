const el = id => document.getElementById(id);
const dateFormatter = new Intl.DateTimeFormat('ko-KR', {year: 'numeric', month: '2-digit', day: '2-digit'});

function timestamp(value) {
  if (!value) return NaN;
  // Older SQLite rows have a UTC timestamp without an explicit zone.
  const text = String(value).replace(' ', 'T');
  return Date.parse(/[zZ]|[+-]\d\d:\d\d$/.test(text) ? text : text + 'Z');
}

function control(className, label, click) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = className;
  button.textContent = label;
  button.addEventListener('click', click);
  return button;
}

function span(className, text) {
  const result = document.createElement('span');
  result.className = className;
  result.textContent = text;
  return result;
}

export function createLibrary({request, refresh, openDocument, openSession, newSession, requireLogin, displayError, states}) {
  let view = {documents: [], sessions: [], documentId: null, sessionId: null};
  const expanded = new Set();
  let listKey, editor = null, saving = false;
  const dialog = el('library-dialog');
  function action(className, title, handler) {
    const button = control('library-action ' + className, '⋯', handler);
    button.title = title;
    button.setAttribute('aria-label', title);
    button.setAttribute('aria-haspopup', 'dialog');
    return button;
  }

  function sessionRow(session, label = session.title) {
    const row = document.createElement('div');
    row.className = 'library-row';
    const item = control('session-option', label, () => openSession(session));
    item.dataset.sessionId = session.sessionId;
    item.title = session.title;
    if (view.sessionId === session.sessionId) item.setAttribute('aria-current', 'true');
    const more = action('session-manage', session.title + ' 대화 관리', () => edit(session));
    more.dataset.sessionId = session.sessionId;
    row.append(item, more);
    return row;
  }

  function documentRow(doc, duplicateTitle, conversations) {
    const item = control('document', '', () => openDocument(doc));
    item.dataset.documentId = doc.documentId;
    item.dataset.state = doc.state ?? '';
    if (doc.documentId === view.documentId) item.setAttribute('aria-current', 'true');
    const state = doc.draftRevision != null ? '작성 중' : doc.type === 'note' ? '노트' : states[doc.state] ?? '저장됨';
    const meta = span('document-meta', '');
    meta.append(span('document-state', duplicateTitle ? state + ' · ' + doc.documentId.slice(0, 6) : state));
    const milliseconds = timestamp(doc.createdAt);
    if (Number.isFinite(milliseconds)) {
      const date = document.createElement('time');
      date.className = 'document-date';
      date.dateTime = new Date(milliseconds).toISOString();
      date.textContent = dateFormatter.format(milliseconds);
      date.title = '생성일 ' + date.textContent;
      meta.append(date);
    }
    item.append(span('document-title', doc.title), meta);
    const group = document.createElement('div');
    const row = document.createElement('div');
    row.className = 'library-row paper-row';
    const children = document.createElement('div');
    children.className = 'paper-sessions';
    children.id = 'paper-chats-' + doc.documentId;
    children.hidden = !expanded.has(doc.documentId);
    const toggle = control('paper-toggle', '', () => {
      children.hidden = !children.hidden;
      if (children.hidden) expanded.delete(doc.documentId);
      else expanded.add(doc.documentId);
      toggle.setAttribute('aria-expanded', String(!children.hidden));
    });
    toggle.dataset.documentId = doc.documentId;
    toggle.setAttribute('aria-label', doc.title + ' 대화 목록');
    toggle.setAttribute('aria-controls', children.id);
    toggle.setAttribute('aria-expanded', String(!children.hidden));
    const create = action('session-new', doc.title + '에서 새 대화', () => newSession(doc));
    create.textContent = '+';
    create.dataset.documentId = doc.documentId;
    const remove = control('library-action paper-delete', '', async () => {
      if (!requireLogin() || !window.confirm('「' + doc.title + '」을 삭제할까요? 논문 원본과 분석 지도, 관련 대화가 함께 삭제됩니다.')) return;
      remove.disabled = true;
      const feedback = el('library-feedback');
      feedback.textContent = '';
      try {
        await request('/documents/' + encodeURIComponent(doc.documentId), {method: 'DELETE'});
        expanded.delete(doc.documentId);
        await refresh();
      } catch (error) {
        feedback.textContent = displayError(error);
      } finally {
        remove.disabled = false;
      }
    });
    remove.dataset.documentId = doc.documentId;
    remove.title = doc.title + ' 삭제';
    remove.setAttribute('aria-label', remove.title);
    remove.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2M5 6l1.2 14a1 1 0 0 0 1 1h9.6a1 1 0 0 0 1-1L19 6M10 10v7m4-7v7"/></svg>';
    row.append(toggle, item, create, remove);
    children.append(...conversations.map(session => sessionRow(session,
      session.isDefault && session.title === doc.title ? '기본 대화' : session.title)));
    if (!conversations.length) children.append(span('library-empty', '대화 없음'));
    group.append(row, children);
    return group;
  }

  function render({documents = [], sessions = [], documentId = null, sessionId = null} = {}) {
    if (documentId && (documentId !== view.documentId || sessionId !== view.sessionId)) expanded.add(documentId);
    view = {documents, sessions, documentId, sessionId};
    const key = JSON.stringify(view);
    if (key === listKey) return;
    listKey = key;
    const docs = el('documents');
    const previous = document.activeElement;
    const restoreFocus = docs.contains(previous);
    const byPaper = new Map(documents.map(doc => [doc.documentId, []]));
    for (const session of sessions) byPaper.get(session.documentId)?.push(session);
    const titles = new Set(), duplicates = new Set();
    for (const doc of documents) {
      if (titles.has(doc.title)) duplicates.add(doc.title);
      titles.add(doc.title);
    }
    el('doc-count').textContent = documents.length;
    docs.replaceChildren(...documents.map(doc => documentRow(doc, duplicates.has(doc.title), byPaper.get(doc.documentId))));
    if (!documents.length) docs.append(span('library-empty', '표시할 문서가 없습니다.'));
    if (restoreFocus) {
      const buttons = [...docs.querySelectorAll('button')];
      const replacement = buttons.find(btn => btn.className === previous.className &&
        (btn.dataset.sessionId ?? btn.dataset.documentId) ===
        (previous.dataset.sessionId ?? previous.dataset.documentId));
      (replacement && !replacement.closest('[hidden]') ? replacement : document.querySelector('.document-library > summary')).focus({preventScroll: true});
    }
  }

  function edit(session) {
    if (!requireLogin()) return;
    editor = session;
    el('library-error').textContent = '';
    el('rename-session').value = session.title;
    dialog.showModal();
    el('rename-session').select();
  }

  function setSaving(value) {
    saving = value;
    for (const field of el('library-form').querySelectorAll('input, select, button')) field.disabled = value;
  }

  async function submit(event) {
    event.preventDefault();
    if (!editor || saving) return;
    const active = editor;
    const name = el('rename-session').value.trim();
    if (!name) {
      el('library-error').textContent = '대화 이름을 입력하세요.';
      return;
    }
    setSaving(true);
    try {
      if (name !== active.title) await request('/sessions/' + encodeURIComponent(active.sessionId), {
        method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({title: name}),
      });
    } catch (error) {
      if (editor === active) el('library-error').textContent = displayError(error);
      return;
    } finally {
      if (editor === active) setSaving(false);
    }
    if (editor !== active) return;
    dialog.close();
    try {
      await refresh();
    } catch {
      el('library-feedback').textContent = '변경 사항을 저장했습니다. 목록을 새로고침하세요.';
    }
  }

  el('library-cancel').addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  dialog.addEventListener('close', () => { if (!dialog.open) editor = null; });
  el('library-form').addEventListener('submit', submit);
  function reset() {
    expanded.clear();
    editor = null;
    setSaving(false);
    if (dialog.open) dialog.close();
    el('library-feedback').textContent = '';
    render();
  }

  return {render, reset};
}

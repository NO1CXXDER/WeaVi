const el = id => document.getElementById(id);
const sortKey = 'lovis.library.sort';
const dateFormatter = new Intl.DateTimeFormat('ko-KR', {year: 'numeric', month: '2-digit', day: '2-digit'});

function readPreference(storage, key, fallback) {
  try { return window[storage].getItem(key) ?? fallback; }
  catch { return fallback; }
}

function savePreference(storage, key, value) {
  try { window[storage].setItem(key, value); }
  catch { /* Keep the current choice in memory for this visit. */ }
}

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
  let view = {documents: [], projects: [], sessions: [], documentId: null, sessionId: null};
  const expanded = new Set();
  let sort = readPreference('localStorage', sortKey, 'newest') === 'oldest' ? 'oldest' : 'newest';
  let listKey, editor = null, saving = false;
  const dialog = el('library-dialog');
  el('document-sort').value = sort;

  function sortedDocuments(items) {
    const ordered = items.slice();
    // The API supplies newest inserts first even when timestamps tie.
    if (sort === 'oldest') ordered.reverse();
    return ordered.sort((a, b) => {
      const at = timestamp(a.createdAt), bt = timestamp(b.createdAt);
      if (!Number.isFinite(at)) return Number.isFinite(bt) ? 1 : 0;
      if (!Number.isFinite(bt)) return -1;
      return sort === 'oldest' ? at - bt : bt - at;
    });
  }

  function action(className, title, handler) {
    const button = control('library-action ' + className, '⋯', handler);
    button.title = title;
    button.setAttribute('aria-label', title);
    button.setAttribute('aria-haspopup', 'dialog');
    return button;
  }

  function sessionRow(session) {
    const row = document.createElement('div');
    row.className = 'library-row';
    const item = control('session-option', session.title, () => openSession(session));
    item.dataset.sessionId = session.sessionId;
    item.title = session.title;
    if (view.sessionId === session.sessionId) item.setAttribute('aria-current', 'true');
    const more = action('session-manage', session.title + ' 대화 관리', () => edit('session', session));
    more.dataset.sessionId = session.sessionId;
    row.append(item, more);
    return row;
  }

  function projectFolder(project, sessions) {
    const folder = document.createElement('div');
    const row = document.createElement('div');
    row.className = 'library-row';
    const children = document.createElement('div');
    children.className = 'project-sessions';
    children.id = 'project-sessions-' + project.projectId;
    children.hidden = !expanded.has(project.projectId);
    const item = control('project-option', '', () => {
      children.hidden = !children.hidden;
      item.setAttribute('aria-expanded', String(!children.hidden));
      if (children.hidden) expanded.delete(project.projectId);
      else expanded.add(project.projectId);
    });
    item.dataset.projectId = project.projectId;
    item.title = project.name;
    item.setAttribute('aria-controls', children.id);
    item.setAttribute('aria-expanded', String(!children.hidden));
    const icon = span('folder-icon', '');
    icon.setAttribute('aria-hidden', 'true');
    item.append(icon, span('project-name', project.name));
    const create = action('session-new', project.name + '에서 새 대화', () => newSession(project));
    create.textContent = '+';
    create.dataset.projectId = project.projectId;
    const more = action('project-manage', project.name + ' 프로젝트 관리', () => edit('rename', project));
    more.dataset.projectId = project.projectId;
    row.append(item, create, more);
    children.append(...sessions.map(sessionRow));
    if (!sessions.length) children.append(span('library-empty', '대화 없음'));
    folder.append(row, children);
    return folder;
  }

  function documentRow(doc, duplicateTitle) {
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
    return item;
  }

  function render({documents = [], projects = [], sessions = [], documentId = null, sessionId = null} = {}) {
    projects ??= [];
    sessions ??= [];
    if (sessionId && sessionId !== view.sessionId) {
      const active = sessions.find(session => session.sessionId === sessionId);
      if (active?.projectId) expanded.add(active.projectId);
    }
    view = {documents, projects, sessions, documentId, sessionId};
    const key = JSON.stringify([view, sort]);
    if (key === listKey) return;
    listKey = key;
    const list = el('project-list'), paperSessions = el('paper-session-list'), docs = el('documents');
    const previous = document.activeElement;
    const restore = [list, paperSessions, docs].find(container => container.contains(previous));
    const folders = new Map(projects.map(project => [project.projectId, []]));
    for (const session of sessions) folders.get(session.projectId)?.push(session);
    list.replaceChildren(...projects.map(project => projectFolder(project, folders.get(project.projectId))));
    const conversations = sessions.filter(s => s.documentId === documentId);
    paperSessions.replaceChildren(...conversations.map(sessionRow));
    el('paper-sessions').hidden = !conversations.length;
    const visible = sortedDocuments(documents);
    const titles = new Set(), duplicates = new Set();
    for (const doc of visible) {
      if (titles.has(doc.title)) duplicates.add(doc.title);
      titles.add(doc.title);
    }
    el('doc-count').textContent = visible.length;
    docs.replaceChildren(...visible.map(doc => documentRow(doc, duplicates.has(doc.title))));
    if (!visible.length) docs.append(span('library-empty', '표시할 문서가 없습니다.'));
    if (restore) {
      const buttons = [...restore.querySelectorAll('button')];
      const replacement = buttons.find(btn => btn.className === previous.className &&
        (btn.dataset.sessionId ?? btn.dataset.documentId ?? btn.dataset.projectId) ===
        (previous.dataset.sessionId ?? previous.dataset.documentId ?? previous.dataset.projectId));
      (replacement && !replacement.closest('[hidden]') ? replacement : el('project-new')).focus({preventScroll: true});
    }
  }

  function edit(mode, target = null) {
    if (!requireLogin()) return;
    editor = {mode, target};
    const chat = mode === 'session', deleting = mode === 'delete', creating = mode === 'create';
    el('library-error').textContent = '';
    el('library-dialog-title').textContent = chat ? '대화 관리' : deleting ? '프로젝트 삭제' : creating ? '새 프로젝트' : '프로젝트 관리';
    el('library-save').textContent = deleting ? '삭제' : creating ? '만들기' : '저장';
    el('project-name-label').textContent = chat ? '대화 이름' : '프로젝트 이름';
    el('project-name-field').hidden = deleting;
    el('project-name').required = !deleting;
    el('project-name').value = chat ? target.title : target?.name ?? '';
    el('project-move-field').hidden = !chat;
    el('project-delete').hidden = mode !== 'rename';
    el('project-delete-message').hidden = !deleting;
    if (deleting) el('project-delete-message').textContent =
      '‘' + target.name + '’ 폴더를 삭제할까요? 대화는 각 논문의 ‘대화 목록’에서 다시 열 수 있습니다.';
    if (chat) {
      const select = el('project-destination');
      select.replaceChildren(new Option('프로젝트 밖', ''), ...view.projects.map(p => new Option(p.name, p.projectId)));
      select.value = target.projectId ?? '';
    }
    if (!dialog.open) dialog.showModal();
    if (deleting) el('library-cancel').focus();
    else el('project-name').select();
  }

  function setSaving(value) {
    saving = value;
    for (const field of el('library-form').querySelectorAll('input, select, button')) field.disabled = value;
  }

  async function submit(event) {
    event.preventDefault();
    if (!editor || saving) return;
    const active = editor;
    const {mode, target} = active;
    const name = el('project-name').value.trim();
    if (mode !== 'delete' && !name) {
      el('library-error').textContent = mode === 'session' ? '대화 이름을 입력하세요.' : '프로젝트 이름을 입력하세요.';
      el('project-name').focus();
      return;
    }
    el('library-error').textContent = '';
    setSaving(true);
    let reveal = null;
    try {
      const json = (method, body) => ({method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      if (mode === 'create') {
        const project = await request('/projects', json('POST', {name}));
        reveal = project.projectId;
      } else if (mode === 'session') {
        const destination = el('project-destination').value || null;
        const changes = {};
        if (name !== target.title) changes.title = name;
        if (destination !== (target.projectId ?? null)) changes.projectId = destination;
        if (Object.keys(changes).length) {
          await request('/sessions/' + encodeURIComponent(target.sessionId), json('PATCH', changes));
        }
        reveal = destination;
      } else {
        const path = '/projects/' + encodeURIComponent(target.projectId);
        await request(path, mode === 'delete' ? {method: 'DELETE'} : json('PATCH', {name}));
      }
    } catch (error) {
      if (editor === active) el('library-error').textContent = displayError(error);
      return;
    } finally {
      if (editor === active) setSaving(false);
    }
    if (editor !== active) return;
    dialog.close();
    if (reveal) {
      expanded.add(reveal);
      showProjects(true);
    }
    if (mode === 'delete') expanded.delete(target.projectId);
    try {
      await refresh();
    } catch {
      el('library-feedback').textContent = '변경 사항을 저장했습니다. 목록을 새로고침하세요.';
    }
  }

  function showProjects(open) {
    el('project-list').hidden = !open;
    el('projects-toggle').setAttribute('aria-expanded', String(open));
  }
  el('projects-toggle').addEventListener('click', () => showProjects(el('project-list').hidden));
  el('project-new').addEventListener('click', () => edit('create'));
  el('project-delete').addEventListener('click', () => edit('delete', editor.target));
  el('library-cancel').addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  dialog.addEventListener('close', () => { if (!dialog.open) editor = null; });
  el('library-form').addEventListener('submit', submit);
  el('document-sort').addEventListener('change', event => {
    sort = event.target.value;
    savePreference('localStorage', sortKey, sort);
    render(view);
  });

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

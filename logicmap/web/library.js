const el = id => document.getElementById(id);
const sortKey = 'lovis.library.sort';
const scopeKey = 'lovis.library.scope';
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

export function createLibrary({request, refresh, openDocument, onScopeChange, requireLogin, displayError, states}) {
  let documents = [], projects = [], currentId = null;
  let scope = readPreference('sessionStorage', scopeKey, 'all');
  let sort = readPreference('localStorage', sortKey, 'newest') === 'oldest' ? 'oldest' : 'newest';
  let listKey, editor = null, saving = false, pendingScope = null;
  const dialog = el('library-dialog');
  el('document-sort').value = sort;

  function projectId() {
    return scope === 'all' || scope === 'unassigned' ? null : scope;
  }

  function visibleDocuments(items) {
    const scoped = items.filter(doc => scope === 'all' || (doc.projectId ?? null) === projectId());
    // The API supplies newest inserts first even when timestamps tie.
    if (sort === 'oldest') scoped.reverse();
    return scoped.sort((a, b) => {
      const at = timestamp(a.createdAt), bt = timestamp(b.createdAt);
      if (!Number.isFinite(at)) return Number.isFinite(bt) ? 1 : 0;
      if (!Number.isFinite(bt)) return -1;
      return sort === 'oldest' ? at - bt : bt - at;
    });
  }

  function changeScope(value) {
    pendingScope = null;
    if (value === scope) return;
    scope = value;
    savePreference('sessionStorage', scopeKey, scope);
    el('library-feedback').textContent = '';
    render(documents, currentId, projects);
    onScopeChange();
  }

  function action(className, title, handler) {
    const button = control('library-action ' + className, '⋯', handler);
    button.title = title;
    button.setAttribute('aria-label', title);
    button.setAttribute('aria-haspopup', 'dialog');
    return button;
  }

  function projectRow(id, name, project) {
    const row = document.createElement('div');
    row.className = 'library-row';
    const item = control('project-option', '', () => changeScope(id));
    item.dataset.scope = id;
    item.title = name;
    if (scope === id) item.setAttribute('aria-current', 'true');
    if (project) {
      const icon = span('folder-icon', '');
      icon.setAttribute('aria-hidden', 'true');
      item.append(icon);
    }
    item.append(span('project-name', name));
    row.append(item);
    if (project) {
      const more = action('project-manage', name + ' 프로젝트 관리', () => edit('rename', project));
      more.dataset.projectId = id;
      row.append(more);
    }
    return row;
  }

  function documentRow(doc, duplicateTitle) {
    const row = document.createElement('div');
    row.className = 'library-row';
    const item = control('document', '', () => openDocument(doc));
    item.dataset.documentId = doc.documentId;
    item.dataset.state = doc.state ?? '';
    if (doc.documentId === currentId) item.setAttribute('aria-current', 'true');
    const state = doc.type === 'note' ? '노트' : states[doc.state] ?? '저장됨';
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
    const move = action('document-move', doc.title + ' 프로젝트 이동', () => edit('move', doc));
    move.dataset.documentId = doc.documentId;
    row.append(item, move);
    return row;
  }

  function render(items, selectedId, projectList) {
    documents = items;
    currentId = selectedId;
    projects = projectList ?? [];
    if (projectList && pendingScope) {
      const exists = projects.some(p => p.projectId === pendingScope.projectId);
      if (exists === pendingScope.shouldExist) {
        scope = exists ? pendingScope.projectId : 'unassigned';
        pendingScope = null;
        savePreference('sessionStorage', scopeKey, scope);
      }
    }
    if (projectList && projectId() && !projects.some(p => p.projectId === scope)) {
      scope = 'all';
      savePreference('sessionStorage', scopeKey, scope);
    }
    const key = JSON.stringify([documents, currentId, projects, scope, sort]);
    if (key === listKey) return;
    listKey = key;
    const list = el('project-list'), docs = el('documents'), previous = document.activeElement;
    const restore = list.contains(previous) || docs.contains(previous);
    const rows = [projectRow('all', '전체 문서'), projectRow('unassigned', '미분류')];
    for (const project of projects) rows.push(projectRow(project.projectId, project.name, project));
    list.replaceChildren(...rows);
    const visible = visibleDocuments(documents);
    const titles = new Set(), duplicates = new Set();
    for (const doc of visible) {
      if (titles.has(doc.title)) duplicates.add(doc.title);
      titles.add(doc.title);
    }
    el('library-scope-title').textContent = scope === 'all' ? '문서 보관함' : scope === 'unassigned' ? '미분류 문서' :
      (projects.find(p => p.projectId === scope)?.name ?? '프로젝트') + ' 문서';
    el('doc-count').textContent = visible.length;
    docs.replaceChildren(...visible.map(doc => documentRow(doc, duplicates.has(doc.title))));
    if (!visible.length) docs.append(span('library-empty', '표시할 문서가 없습니다.'));
    if (restore) {
      const buttons = [...list.querySelectorAll('button'), ...docs.querySelectorAll('button')];
      const replacement = buttons.find(btn => btn.className === previous.className &&
        (btn.dataset.scope ?? btn.dataset.documentId ?? btn.dataset.projectId) ===
        (previous.dataset.scope ?? previous.dataset.documentId ?? previous.dataset.projectId));
      (replacement ?? list.querySelector('[aria-current]'))?.focus({preventScroll: true});
    }
  }

  function edit(mode, target = null) {
    if (!requireLogin()) return;
    editor = {mode, target};
    const moving = mode === 'move', deleting = mode === 'delete', creating = mode === 'create';
    const naming = !moving && !deleting;
    el('library-error').textContent = '';
    el('library-dialog-title').textContent = moving ? '문서 이동' : deleting ? '프로젝트 삭제' : creating ? '새 프로젝트' : '프로젝트 관리';
    el('library-save').textContent = moving ? '이동' : deleting ? '삭제' : creating ? '만들기' : '이름 저장';
    el('project-name-field').hidden = !naming;
    el('project-name').required = naming;
    el('project-name').value = target?.name ?? '';
    el('project-move-field').hidden = !moving;
    el('project-delete').hidden = mode !== 'rename';
    el('project-delete-message').hidden = !deleting;
    if (deleting) el('project-delete-message').textContent =
      '‘' + target.name + '’ 프로젝트를 삭제할까요? 이 프로젝트의 문서와 노트는 미분류로 이동합니다.';
    if (moving) {
      const select = el('project-destination');
      select.replaceChildren(new Option('미분류', ''), ...projects.map(p => new Option(p.name, p.projectId)));
      select.value = target.projectId ?? '';
    }
    if (!dialog.open) dialog.showModal();
    const focus = deleting ? el('library-cancel') : moving ? el('project-destination') : el('project-name');
    focus.focus();
    if (naming) focus.select();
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
    if ((mode === 'create' || mode === 'rename') && !name) {
      el('library-error').textContent = '프로젝트 이름을 입력하세요.';
      el('project-name').focus();
      return;
    }
    el('library-error').textContent = '';
    setSaving(true);
    let newProject = null;
    try {
      const json = (method, body) => ({method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      if (mode === 'create') {
        newProject = await request('/projects', json('POST', {name}));
      } else if (mode === 'move') {
        const destination = el('project-destination').value || null;
        await request('/documents/' + encodeURIComponent(target.documentId) + '/project', json('PATCH', {projectId: destination}));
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
    if (newProject) {
      pendingScope = {projectId: newProject.projectId, shouldExist: true};
    } else if (mode === 'delete' && scope === target.projectId) {
      pendingScope = {projectId: target.projectId, shouldExist: false};
    }
    try {
      await refresh();
    } catch {
      el('library-feedback').textContent = '변경 사항을 저장했습니다. 목록을 새로고침하세요.';
    }
  }

  el('project-new').addEventListener('click', () => edit('create'));
  el('project-delete').addEventListener('click', () => edit('delete', editor.target));
  el('library-cancel').addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  dialog.addEventListener('close', () => { if (!dialog.open) editor = null; });
  el('library-form').addEventListener('submit', submit);
  el('document-sort').addEventListener('change', event => {
    sort = event.target.value;
    savePreference('localStorage', sortKey, sort);
    render(documents, currentId, projects);
  });

  function reset() {
    pendingScope = null;
    scope = 'all';
    savePreference('sessionStorage', scopeKey, scope);
    editor = null;
    setSaving(false);
    if (dialog.open) dialog.close();
    el('library-feedback').textContent = '';
    render([], null, []);
  }

  return {render, projectId, visibleDocuments, reset};
}

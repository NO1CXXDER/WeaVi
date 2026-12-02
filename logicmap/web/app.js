import { createComposer } from './composer.js';
import { createLibrary } from './library.js';
import { createSessionDialog } from './session-dialog.js';

const el = id => document.getElementById(id);
const states = { uploaded: '대기 중', parsing: '본문 읽는 중', extracting: '논리 추출 중', done: '완료', failed: '실패' };
const kinds = { claim: '주장', evidence: '근거', method: '방법', assumption: '가정', limitation: '한계', definition: '정의' };
const relationVerbs = { supports: '지지하는', contradicts: '반박하는', assumes: '전제하는', defines: '정의하는', cites: '인용하는' };
function connectionLabel(kind, connection) {
  const outgoing = connection.direction === 'outgoing';
  const consonant = ['claim', 'method', 'assumption'].includes(kind);
  const particle = outgoing ? (consonant ? '이' : '가') : (consonant ? '을' : '를');
  return '이 ' + kinds[kind] + particle + ' ' + relationVerbs[connection.relation] + ' ' + kinds[connection.kind];
}
const jobErrors = {
  'PDF requires a password.': '암호로 보호된 PDF입니다.',
  'PDF exceeds the extracted text limit.': 'PDF의 본문 길이가 허용 범위를 넘었습니다.',
  'PDF has no selectable text.': '선택할 수 있는 텍스트가 없는 PDF입니다.',
  'Cannot read damaged PDF.': '손상된 PDF를 읽을 수 없습니다.',
  'Could not read the saved document.': '저장된 문서를 읽을 수 없습니다.',
  'Codex extraction failed. Check CLI login, connectivity and JSON output.': '논리 추출에 실패했습니다. Codex 로그인과 연결 상태를 확인하세요.',
  'No usable graph with verified source anchors.': '원문과 일치하는 인용을 찾을 수 없습니다.',
  'Could not store the extraction result.': '추출 결과를 저장할 수 없습니다.',
  'Codex extraction timed out.': '논리 추출 시간이 초과됐습니다.',
  'Worker stopped before completing this attempt. Retry the job.': '추출이 중단됐습니다. 다시 시도하세요.',
};
const emptyGraph = () => ({ nodes: [], edges: [] });
const sessionKey = 'logicmap.session-token';

function numberNodes(nodes) {
  const counts = new Map();
  const sourceOrder = [...nodes].sort((a, b) =>
    a.anchor.page - b.anchor.page || a.anchor.charStart - b.anchor.charStart ||
    a.anchor.charEnd - b.anchor.charEnd || a.id.localeCompare(b.id));
  return sourceOrder.map(node => {
    const number = (counts.get(node.kind) ?? 0) + 1;
    counts.set(node.kind, number);
    return {...node, shortLabel: (kinds[node.kind] ?? node.kind) + ' ' + number};
  });
}

let token = '';
let documents = [];
let projects = null;
let sessions = [];
let activeSession = null;
let nodeSession = null;
let pickingNode = null;
let drag = null;
let ringTimer;
let noteEditor = null;
let injectionRequest = 0;
let injectionHover = null;
const lastSessionKey = 'lovis.active-session';
let documentId = null;
let job = null;
let graph = emptyGraph();
let graphView;
let graphVersion = '';
let savingDraft = false;
let selectedId = null;

let overviewOrigin = null;
let viewRequest = new AbortController();
let detailRequest = new AbortController();
let authRequest;
let listRevision = 0;
let syncRevision = 0;
let timer;
let uploading = false;
let loadedNoteId = null;

function message(id, text) {
  const element = el(id);
  element.textContent = text;
  element.hidden = !text;
}

function span(className, text) {
  const result = document.createElement('span');
  result.className = className;
  result.textContent = text;
  return result;
}

function button(className, click) {
  const result = document.createElement('button');
  result.type = 'button';
  result.className = className;
  result.addEventListener('click', click);
  return result;
}

async function openAuth(text = '') {
  const splash = el('brand-splash');
  if (splash.open) await new Promise(resolve => splash.addEventListener('close', resolve, {once: true}));
  message('auth-message', text);
  el('auth-cancel').hidden = !token;
  if (!el('auth-dialog').open) el('auth-dialog').showModal();
  el('token').focus();
}

function remember(value) {
  token = value;
  try {
    if (value) sessionStorage.setItem(sessionKey, value);
    else sessionStorage.removeItem(sessionKey);
  } catch { /* The active tab can still use the in-memory token. */ }
}

async function requestResponse(path, options = {}, credential = token) {
  const response = await fetch('/api' + path, {
    ...options, headers: { ...options.headers, Authorization: 'Bearer ' + credential }, cache: 'no-store',
  });
  if (!response.ok) {
    if (response.status === 401 && credential === token && token) {
      remember('');
      ++listRevision;
      clearTimeout(timer);
      documents = [];
      projects = null;
      sessions = [];
      sessionDialog.reset();
      library.reset();
      resetView(null);
      openAuth('토큰을 다시 입력하세요.');
    }
    const reasons = {
      401: '토큰이 올바르지 않습니다.', 404: '요청한 항목을 찾을 수 없습니다.',
      409: path.endsWith('/note') ? '다른 창에서 수정했어요. 입력한 내용을 복사한 뒤 노트를 다시 열어주세요.' : path.endsWith('/questions') ? '문서 본문이 준비되면 질문할 수 있어요.' : '작업 상태가 바뀌었습니다.', 413: '최대 크기 20 MiB를 초과했습니다.',
      415: 'PDF, Markdown, 텍스트 파일을 선택하세요.',
      422: path.endsWith('/questions') ? '질문은 1~2000자로 입력하세요.'
        : path.startsWith('/sessions') ? '대화 이름과 선택한 논문을 확인하세요.'
        : path.startsWith('/projects') ? '프로젝트 이름은 한 줄로 1~200자까지 입력하세요.'
        : path === '/notes' ? '제목과 본문을 확인하세요.' : '파일 형식과 내용을 확인하세요.',
      503: '서버 설정과 연결 상태를 확인하세요.',
    };
    throw new Error(reasons[response.status] ?? '요청을 처리하지 못했습니다.');
  }
  return response;
}

async function request(path, options, credential) {
  const response = await requestResponse(path, options, credential);
  return response.status === 204 ? null : response.json();
}

function displayError(error) {
  return error instanceof TypeError ? '서버에 연결할 수 없습니다.' : error.message;
}

function renderDocuments() {
  library.render({documents, projects, sessions, documentId, sessionId: activeSession?.sessionId ?? null});
}

function clearDetail() {
  detailRequest.abort();
  detailRequest = new AbortController();
  selectedId = null;
  el('inspector-title').textContent = '노드를 선택하세요';
  message('node-kind', '');
  message('node-summary', '지도나 목록에서 노드를 선택하세요.');
  el('source-meta').textContent = '';
  el('source').replaceChildren();
  el('source-expand').disabled = true;
  el('connections-heading').textContent = '연결된 노드';
  el('connections').replaceChildren();
  el('connections-count').textContent = '0';
  el('page-section').hidden = true;
}

function renderOverview(visible) {
  const diagram = el('claim-overview');
  el('inspector-heading').textContent = '논리 흐름';
  if (!visible.length) {
    diagram.textContent = graph.nodes.length ? '표시할 층을 선택하세요.' : '';
    return;
  }
  const nodes = new Map(visible.map(node => [node.id, node]));
  const incoming = new Map();
  const connected = new Set();
  for (const edge of graph.edges) {
    if (!nodes.has(edge.from) || !nodes.has(edge.to)) continue;
    if (!incoming.has(edge.to)) incoming.set(edge.to, []);
    incoming.get(edge.to).push(edge);
    connected.add(edge.from);
    connected.add(edge.to);
  }

  function nodeButton(node) {
    const item = button('overview-node', () => selectNode(node.id));
    item.dataset.nodeId = node.id;
    item.append(span('overview-meta', node.shortLabel + ' · p. ' + node.anchor.page), span('overview-text', node.text));
    item.title = node.text;
    return item;
  }

  const relations = {supports: '지지', contradicts: '반박', assumes: '전제', defines: '정의', cites: '인용'};
  const groups = [];
  for (const target of visible) {
    const edges = incoming.get(target.id);
    if (!edges) continue;
    const group = document.createElement('div');
    group.className = 'flow-group';
    const destination = nodeButton(target);
    destination.classList.add('flow-target');
    destination.style.gridRow = '1 / span ' + edges.length;
    for (const [index, edge] of edges.entries()) {
      const source = nodeButton(nodes.get(edge.from));
      source.style.gridRow = index + 1;
      const link = span('flow-link', relations[edge.relation] ?? edge.relation);
      link.style.gridRow = index + 1;
      group.append(source, link);
    }
    group.append(destination);
    groups.push(group);
  }
  const isolated = visible.filter(node => !connected.has(node.id));
  if (isolated.length) {
    const separate = document.createElement('div');
    separate.className = 'flow-isolated';
    separate.append(span('overview-meta', '현재 보기에 연결이 없는 노드'), ...isolated.map(nodeButton));
    groups.push(separate);
  }
  diagram.replaceChildren(...groups);
}

function applyFilters() {
  const levels = [...el('layers').querySelectorAll('input:checked')].map(input => Number(input.value));
  const focus = el('focus').checked && selectedId ? selectedId : null;
  graphView?.setLayers(levels);
  graphView?.setFocus(focus);
  graphView?.select(selectedId);
  const neighborhood = new Set([focus]);
  if (focus) {
    for (const edge of graph.edges) {
      if (edge.from === focus) neighborhood.add(edge.to);
      if (edge.to === focus) neighborhood.add(edge.from);
    }
  }
  const visible = graph.nodes.filter(node =>
    levels.includes(node.level) && (!focus || neighborhood.has(node.id)));
  el('node-tools').hidden = !graph.nodes.length;
  const inspecting = Boolean(selectedId);
  el('claim-overview').hidden = inspecting;
  el('overview-back').hidden = !inspecting;
  el('node-detail').hidden = !inspecting;
  if (inspecting) {
    const authored = graph.nodes.find(node => node.id === selectedId)?.status === 'user_created';
    el('inspector-heading').textContent = authored ? '작성한 노드' : '원문 검증';
    el('source-heading').textContent = authored ? '작성 내용 · 출처 메모' : '원문 페이지';
  } else {
    renderOverview(visible);
  }
  el('nodes-count').textContent = visible.length;
  const previous = document.activeElement;
  const items = visible.map(node => {
    const item = button('node-option', () => selectNode(node.id));
    item.dataset.kind = node.kind;
    item.dataset.nodeId = node.id;
    if (node.id === selectedId) item.setAttribute('aria-current', 'true');
    item.append(span('kind-dot', ''), span('node-label', node.shortLabel + ' · ' + node.text));
    return item;
  });
  el('node-list').replaceChildren(...items);
  if (previous?.classList.contains('node-option')) {
    items.find(item => item.dataset.nodeId === previous.dataset.nodeId)?.focus({ preventScroll: true });
  }
  el('focus').disabled = !selectedId;
  for (const id of ['zoom-in', 'zoom-out', 'fit']) el(id).disabled = !visible.length || !graphView?.available;
}

function highlight(text, anchor) {
  // API offsets count Unicode code points, including astral characters as one.
  const points = Array.from(text);
  const mark = document.createElement('mark');
  mark.textContent = points.slice(anchor.charStart, anchor.charEnd).join('');
  const source = el('source');
  source.replaceChildren(points.slice(0, anchor.charStart).join(''), mark, points.slice(anchor.charEnd).join(''));
  el('page-section').hidden = false;
  el('source-expand').disabled = false;
  centerSourceMark(source, mark);
}

function centerSourceMark(source, mark) {
  source.scrollTop += mark.getBoundingClientRect().top - source.getBoundingClientRect().top - source.clientHeight / 3;
}

async function selectNode(id) {
  const node = graph.nodes.find(item => item.id === id);
  if (!node) return;
  if (pickingNode) return applyNodeTool(pickingNode, id);
  const moveFocus = document.activeElement?.matches('.map-label, .overview-node, .connection');
  if (!selectedId || node.kind === 'claim') overviewOrigin = node.id;
  clearDetail();
  void openNodeChat(node);
  el('inspector-panel').scrollTop = 0;
  selectedId = id;
  const input = el('layers').querySelector('input[value="' + node.level + '"]');
  if (input) input.checked = true;
  el('inspector-title').textContent = '선택한 노드';
  message('node-kind', node.shortLabel);
  el('node-kind').dataset.kind = node.kind;
  message('node-summary', node.text);
  const related = el('related-section');
  const source = el('page-section');
  if (node.kind === 'claim') source.before(related);
  else source.after(related);
  applyFilters();
  if (moveFocus) el('inspector-heading').focus({preventScroll: true});
  const signal = detailRequest.signal;
  try {
    const detail = await request('/nodes/' + encodeURIComponent(id), { signal });
    if (signal.aborted) return;
    el('source-meta').textContent = (node.status === 'user_created' ? '작성 블록 ' : 'p. ') + detail.anchor.page + ' · ' + detail.documentTitle;
    highlight(detail.pageText, detail.anchor);
    const supportRank = c => Number(node.kind === 'claim' && c.kind === 'evidence' && c.direction === 'incoming' && c.relation === 'supports');
    const connections = [...detail.connections].sort((a, b) => supportRank(b) - supportRank(a));
    const shortLabels = new Map(graph.nodes.map(node => [node.id, node.shortLabel]));
    const labels = new Set(connections.map(c => connectionLabel(node.kind, c)));
    el('connections-heading').textContent = labels.size === 1 ? [...labels][0] : '연결된 노드';
    el('connections-count').textContent = detail.connections.length;
    el('connections').replaceChildren(...connections.map(connection => {
      const item = button('connection', () => selectNode(connection.nodeId));
      item.dataset.kind = connection.kind;
      if (labels.size > 1) item.append(span('relation', connectionLabel(node.kind, connection)));
      const label = shortLabels.get(connection.nodeId);
      item.append(span('node-label', label ? label + ' · ' + connection.text : connection.text));
      return item;
    }));
  } catch (error) {
    if (!signal.aborted) {
      el('page-section').hidden = false;
      el('source-meta').textContent = displayError(error);
    }
  }
}

function setSession(session) {
  const changed = activeSession?.sessionId !== session?.sessionId;
  activeSession = session;
  if (!changed) return;
  try {
    if (session) sessionStorage.setItem(lastSessionKey, session.sessionId);
    else sessionStorage.removeItem(lastSessionKey);
  } catch { /* Session selection is still available in memory. */ }
}

function resetView(id, session = null) {
  el('paper-sessions').open = false;
  clearInjection();
  viewRequest.abort();
  viewRequest = new AbortController();
  documentId = id;
  graphVersion = '';
  overviewOrigin = null;
  job = null;
  graph = emptyGraph();
  clearDetail();
  graphView?.setData(graph);
  el('focus').checked = false;
  el('layers').querySelectorAll('input').forEach(input => { input.checked = true; });
  const selected = documents.find(doc => doc.documentId === id);
  el('draft-add').hidden = selected?.draftRevision == null;
  el('draft-edit').hidden = selected?.draftRevision == null;
  const isNote = selected?.type === 'note';
  loadedNoteId = null;
  const analyzing = Boolean(selected && !isNote);
  el('graph-reader').classList.toggle('analyzing', analyzing);
  el('inspector-panel').hidden = el('chat-panel').hidden = !analyzing;
  el('document-chat-actions').hidden = !analyzing;
  setSession(session);
  composer.openDocument(selected, session);
  resetSourceWidth();
  el('doc-title').textContent = selected?.title ?? '문서를 선택하세요';
  el('note-content').textContent = '';
  el('note-reader').hidden = !isNote;
  el('graph-reader').hidden = isNote;
  el('start-actions').hidden = Boolean(selected);
  el('node-library').hidden = isNote;
  el('export-md').hidden = !selected;
  el('export-md').disabled = false;
  message('export-error', '');
  message('status', '');
  message('job-error', '');
  el('retry').hidden = true;
  el('graph-stats').textContent = '';
  message('graph-message', id ? '문서를 불러오는 중…' : '');
  renderDocuments();
  applyFilters();
}

async function syncDocument(doc) {
  const signal = viewRequest.signal;
  const revision = ++syncRevision;
  const current = () => !signal.aborted && revision === syncRevision;
  try {
    if (doc.type === 'note') {
      if (loadedNoteId !== doc.documentId) {
        const note = await request('/notes/' + encodeURIComponent(doc.documentId), { signal });
        if (!current()) return;
        el('note-content').textContent = note.body;
        loadedNoteId = note.documentId;
      }
      message('status', '노트');
      el('status').dataset.state = 'note';
      message('job-error', '');
      return;
    }
    const result = doc.jobId ? await request('/jobs/' + encodeURIComponent(doc.jobId), { signal }) : null;
    if (!current()) return;
    job = result;
    const state = job?.state ?? doc.state;
    message('status', doc.draftRevision != null ? '작성 중' : states[state] ?? '저장됨');
    el('status').dataset.state = state ?? '';
    message('job-error', jobErrors[job?.error] ?? job?.error ?? '');
    el('retry').hidden = state !== 'failed';
    if (state && state !== 'done' && state !== 'failed') {
      message('graph-message', '처리가 끝나면 논리 지도가 표시됩니다.');
      return;
    }

    const version = JSON.stringify([doc.documentId, state, job?.attempts, doc.draftRevision]);
    if (graphVersion === version) return;
    const data = await request('/documents/' + encodeURIComponent(doc.documentId) + '/graph', { signal });
    if (!current()) return;
    graphVersion = version;
    graph = {...data, nodes: numberNodes(data.nodes)};
    clearDetail();
    graphView?.setData(graph);
    el('graph-stats').textContent = '노드 ' + graph.nodes.length + ' · 관계 ' + graph.edges.length;
    message('graph-message', graph.nodes.length ? '' : doc.draftRevision != null ? '첫 주장을 추가해 논문 작성을 시작하세요.' : '표시할 노드가 없습니다.');
    applyFilters();
  } catch (error) {
    if (current()) message('job-error', displayError(error));
  }
}

function openDocument(doc, session = null) {
  if (doc.documentId !== documentId) {
    resetView(doc.documentId, session);
  } else {
    const changed = activeSession?.sessionId !== session?.sessionId;
    if (changed) clearInjection();
    setSession(session);
    if (!el('chat-panel').hasAttribute('data-loading')) composer.openDocument(doc, nodeSession ?? session);
    if (changed) {
      clearDetail();
      applyFilters();
      el('chat-scroll').scrollTop = 0;
    }
    renderDocuments();
  }
  return syncDocument(doc);
}

function openSession(session) {
  const picker = el('paper-sessions');
  if (picker.open) {
    picker.open = false;
    picker.querySelector('summary').focus({preventScroll: true});
  }
  clearInjection();
  clearDetail();
  applyFilters();
  const paper = documents.find(d => d.documentId === session.documentId);
  if (!paper) return;
  const opened = openDocument(paper, session);
  return opened;
}

function defaultSessionFor(doc) {
  return sessions.find(s => s.documentId === doc.documentId && s.isDefault) ?? null;
}

async function syncLibraryView() {
  const doc = documents.find(item => item.documentId === documentId)
    ?? documents.find(item => item.state === 'done') ?? documents[0];
  if (doc) await openDocument(doc, sessions.find(s => s.sessionId === activeSession?.sessionId) ?? null);
  else if (documentId !== null) resetView(null);
  else renderDocuments();
}

function fetchLibrary(options, credential) {
  return Promise.all(['/documents', '/projects', '/sessions'].map(path => request(path, options, credential))).then(([docs, folders, chats]) => {
    const papers = docs.filter(doc => doc.type !== 'note' && doc.draftRevision == null);
    const ids = new Set(papers.map(doc => doc.documentId));
    return [papers, folders, chats.filter(chat => ids.has(chat.documentId))];
  });
}

async function refresh() {
  const revision = ++listRevision;
  const result = await fetchLibrary();
  if (revision !== listRevision || !token) return;
  [documents, projects, sessions] = result;
  await syncLibraryView();
}

async function poll() {
  const credential = token;
  if (!credential) return;
  try {
    if (!savingDraft) await refresh();
  } catch (error) {
    if (credential === token) message('job-error', displayError(error));
  } finally {
    if (credential === token) {
      clearTimeout(timer);
      const pending = documents.some(doc => ['uploaded', 'parsing', 'extracting'].includes(doc.state));
      timer = setTimeout(poll, pending ? 1500 : 10000);
    }
  }
}

async function connect(credential) {
  authRequest?.abort();
  authRequest = new AbortController();
  const signal = authRequest.signal;
  const result = await fetchLibrary({ signal }, credential);
  if (signal.aborted) return;
  clearTimeout(timer);
  ++listRevision;
  remember(credential);
  [documents, projects, sessions] = result;
  let restored;
  try {
    const savedId = sessionStorage.getItem(lastSessionKey);
    restored = sessions.find(s => s.sessionId === savedId);
  } catch { /* A new tab starts on its first available document. */ }
  resetView(null);
  el('auth-dialog').close();
  el('token').value = '';
  if (restored) await openSession(restored);
  else await syncLibraryView();
  clearTimeout(timer);
  if (token === credential) timer = setTimeout(poll, 1500);
}

el('auth-form').addEventListener('submit', async event => {
  event.preventDefault();
  const credential = el('token').value.trim();
  if (!credential) return;
  const submit = el('auth-form').querySelector('button[type="submit"]');
  if (submit) submit.disabled = true;
  try {
    await connect(credential);
  } catch (error) {
    if (error.name !== 'AbortError') openAuth(displayError(error));
  } finally {
    if (submit) submit.disabled = false;
  }
});
el('account').addEventListener('click', () => openAuth());
el('auth-cancel').addEventListener('click', () => {
  if (token) { authRequest?.abort(); el('auth-dialog').close(); }
});
el('auth-dialog').addEventListener('cancel', event => {
  if (!token) event.preventDefault();
  else authRequest?.abort();
});
el('auth-dialog').addEventListener('close', () => { el('token').value = ''; });

async function uploadFile(file, analysisFocus = '', showPaper = true) {
  if (uploading) throw new Error('진행 중인 업로드가 끝나면 다시 시도하세요.');
  const credential = token;
  const signal = viewRequest.signal;
  const body = new FormData();
  body.append('file', file);
  if (analysisFocus) body.append('analysisFocus', analysisFocus);
  uploading = true;
  el('upload').disabled = true;
  message('upload-feedback', file.name + ' 업로드 중…');
  try {
    const result = await request('/documents', { method: 'POST', body });
    if (credential !== token) return;
    message('upload-feedback', file.name + ' 업로드 완료');
    // The upload response identifies the new paper even before the next list refresh.
    ++listRevision;
    const paper = {
      documentId: result.documentId, jobId: result.jobId, title: file.name,
      type: file.name.split('.').pop().toLowerCase(), state: 'uploaded',
    };
    documents = [paper, ...documents.filter(doc => doc.documentId !== paper.documentId)];
    if (showPaper && !signal.aborted) { await openDocument(paper); setSidebarFolded(true); }
    else renderDocuments();
    clearTimeout(timer);
    if (credential === token) timer = setTimeout(poll, 0);
    return paper;
  } finally {
    uploading = false;
    el('upload').disabled = false;
    el('file').value = '';
  }
}

function requireLogin() {
  if (!token) openAuth();
  return Boolean(token);
}

async function upload(file) {
  if (!file || !requireLogin()) return;
  try { await uploadFile(file); }
  catch (error) { message('upload-feedback', displayError(error)); }
}

const composer = createComposer({
  request, upload: uploadFile, requireLogin, displayError,

  onQuestionSaved: () => { clearTimeout(timer); timer = setTimeout(poll, 0); },
});

const sessionDialog = createSessionDialog({
  request, requireLogin, displayError,
  papers: () => documents.filter(doc => doc.type !== 'note'),
  selectedPaperId: () => documentId,
  upload: file => uploadFile(file, '', false),
  onCreate: session => {
    ++listRevision;
    sessions = [session, ...sessions.filter(s => s.sessionId !== session.sessionId)];
    return openSession(session);
  },
});
const library = createLibrary({
  request, refresh, openDocument: doc => openDocument(doc, defaultSessionFor(doc)),
  openSession, newSession: project => sessionDialog.open(project), requireLogin, states, displayError,
});
document.addEventListener('pointerdown', event => {
  const picker = el('paper-sessions');
  if (picker.open && !picker.contains(event.target)) picker.open = false;
});
el('paper-sessions').addEventListener('keydown', event => {
  if (event.key !== 'Escape' || !event.currentTarget.open) return;
  event.stopPropagation();
  event.currentTarget.open = false;
  event.currentTarget.querySelector('summary').focus();
});
el('new-paper-session').addEventListener('click', () => {
  sessionDialog.open(projects?.find(project => project.projectId === activeSession?.projectId));
});

el('first-upload').onclick = () => el('upload').click();
el('upload').addEventListener('click', () => el('file').click());
el('file').addEventListener('change', () => upload(el('file').files[0]));
el('dropzone').addEventListener('dragover', event => {
  event.preventDefault();
  event.currentTarget.classList.add('drag-over');
});
el('dropzone').addEventListener('dragleave', event => event.currentTarget.classList.remove('drag-over'));
el('dropzone').addEventListener('drop', event => {
  event.preventDefault();
  event.currentTarget.classList.remove('drag-over');
  upload(event.dataTransfer.files[0]);
});

async function openNodeNote(id) {
  const node = graph.nodes.find(n => n.id === id);
  if (!node || !requireLogin()) return;
  const editor = {id, revision: null};
  noteEditor = editor;
  const dialog = el('note-dialog');
  el('note-heading').textContent = node.shortLabel + ' · 노트';
  el('note-context').textContent = node.text;
  el('note-body').value = '';
  el('note-body').readOnly = el('save-note').disabled = true;
  message('note-error', '노트를 불러오는 중…');
  dialog.showModal();
  try {
    const saved = await request('/nodes/' + encodeURIComponent(id) + '/note');
    if (noteEditor !== editor) return;
    editor.revision = saved.revision;
    el('note-body').value = saved.body;
    el('note-body').readOnly = el('save-note').disabled = false;
    message('note-error', '');
    el('note-body').focus();
  } catch (error) {
    if (noteEditor === editor) message('note-error', displayError(error));
  }
}
el('cancel-note').onclick = () => el('note-dialog').close();
el('note-dialog').addEventListener('close', () => { noteEditor = null; });
el('note-dialog').addEventListener('cancel', event => {
  if (el('cancel-note').disabled) event.preventDefault();
});
el('note-form').addEventListener('submit', async event => {
  event.preventDefault();
  const editor = noteEditor;
  if (!editor || editor.revision === null || el('save-note').disabled) return;
  el('save-note').disabled = el('cancel-note').disabled = el('note-body').readOnly = true;
  message('note-error', '');
  try {
    await request('/nodes/' + encodeURIComponent(editor.id) + '/note', {
      method: 'PUT', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({revision: editor.revision, body: el('note-body').value}),
    });
    if (noteEditor === editor) el('note-dialog').close();
  } catch (error) {
    if (noteEditor === editor) message('note-error', displayError(error));
  } finally {
    el('save-note').disabled = el('cancel-note').disabled = el('note-body').readOnly = false;
  }
});

function downloadFilename(disposition, title) {
  const utf8Name = /filename\*=UTF-8''([^;]+)/i.exec(disposition)?.[1];
  let name = title.replace(/\.(pdf|txt|md)$/i, '') + '.md';
  if (utf8Name) {
    try { name = decodeURIComponent(utf8Name); } catch { /* Keep the document-based name. */ }
  }
  return name.replace(/[\/\\]/g, '_');
}

el('export-md').addEventListener('click', async () => {
  if (!documentId || el('export-md').disabled) return;
  const signal = viewRequest.signal;
  const title = el('doc-title').textContent;
  el('export-md').disabled = true;
  message('export-error', '');
  try {
    const response = await requestResponse('/documents/' + encodeURIComponent(documentId) + '/export.md', { signal });
    const blob = await response.blob();
    if (signal.aborted) return;
    const link = document.createElement('a');
    link.download = downloadFilename(response.headers.get('Content-Disposition') ?? '', title);
    const url = URL.createObjectURL(blob);
    link.href = url;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  } catch (error) {
    if (!signal.aborted) message('export-error', displayError(error));
  } finally {
    if (!signal.aborted) el('export-md').disabled = false;
  }
});

el('retry').addEventListener('click', async () => {
  if (!job || job.state !== 'failed') return;
  const signal = viewRequest.signal;
  el('retry').disabled = true;
  try {
    await request('/jobs/' + encodeURIComponent(job.jobId) + '/retry', { method: 'POST', signal });
    if (signal.aborted) return;
    await refresh();
    clearTimeout(timer);
    if (token) timer = setTimeout(poll, 1000);
  } catch (error) {
    if (!signal.aborted) message('job-error', displayError(error));
  } finally {
    el('retry').disabled = false;
  }
});

function resetSourceWidth() {
  el('graph-reader').classList.remove('source-wide');
  el('source-expand').setAttribute('aria-expanded', 'false');
  el('source-expand').textContent = '원문 넓게 보기';
}

function paperChat() {
  clearInjection();
  composer.openDocument(documents.find(d => d.documentId === documentId), activeSession);
}


el('overview-back').addEventListener('click', () => {
  paperChat();
  clearDetail();
  el('focus').checked = false;
  resetSourceWidth();
  applyFilters();
  graphView?.fit();
  const items = [...el('claim-overview').querySelectorAll('button')];
  (items.find(item => item.dataset.nodeId === overviewOrigin) ?? items[0])?.focus({preventScroll: true});
});

el('layers').addEventListener('change', event => {
  const selected = graph.nodes.find(node => node.id === selectedId);
  if (selected && !event.target.checked && selected.level === Number(event.target.value)) {
    paperChat();
    clearDetail();
    el('focus').checked = false;
    resetSourceWidth();
  }
  applyFilters();
});
el('focus').addEventListener('change', applyFilters);
el('zoom-in').addEventListener('click', () => graphView?.zoom(1.25));
el('zoom-out').addEventListener('click', () => graphView?.zoom(0.8));
el('fit').addEventListener('click', () => graphView?.fit());

resetView(null);
import('./graph.js').then(({ createGraph }) => {
  graphView = createGraph(el('graph'), selectNode, kinds, () => {
    cancelPicking();
    paperChat();
    clearDetail();
    el('focus').checked = false;
    applyFilters();
  });
  graphView.setData(graph);
  applyFilters();
}).catch(() => {
  el('graph').textContent = '3D 화면을 열 수 없습니다. 노드 목록에서 원문을 확인하세요.';
});

try { token = sessionStorage.getItem(sessionKey) ?? ''; } catch { /* Optional tab storage. */ }
if (token) connect(token).catch(error => openAuth(displayError(error)));
else openAuth();

const sidebarMedia = matchMedia('(max-width: 833px)');
const sidebarToggle = el('sidebar-toggle');
const workspace = document.querySelector('.workspace');
function setSidebarFolded(folded) {
  workspace.classList.toggle('folded', folded);
  sidebarToggle.setAttribute('aria-expanded', String(!folded));
  sidebarToggle.title = folded ? '사이드바 펼치기' : '사이드바 접기';
  sidebarToggle.setAttribute('aria-label', sidebarToggle.title);
  el('drawer-shade').hidden = folded || !sidebarMedia.matches;
}
function closeLibrary() {
  if (!workspace.classList.contains('folded')) {
    setSidebarFolded(true);
    sidebarToggle.focus({preventScroll:true});
  }
}
sidebarToggle.addEventListener('click', () => {
  const folded = !workspace.classList.contains('folded');
  setSidebarFolded(folded);

});
el('drawer-shade').addEventListener('click', closeLibrary);
el('library').addEventListener('click', event => {
  if (event.target.closest('.document, .node-option, .session-option, .menu-tools button')) closeLibrary();
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return;
  if (!workspace.classList.contains('folded')) closeLibrary();

});
sidebarMedia.addEventListener('change', () => setSidebarFolded(true));
setSidebarFolded(true);

el('source-expand').addEventListener('click', () => {
  const expanded = el('graph-reader').classList.toggle('source-wide');
  const toggle = el('source-expand');
  toggle.setAttribute('aria-expanded', String(expanded));
  toggle.textContent = expanded ? '기본 크기로' : '원문 넓게 보기';
  const source = el('source');
  const mark = source.querySelector('mark');
  if (mark) centerSourceMark(source, mark);
});

let draftEditor;
function editDraft(mode, node = null) {
  if (!requireLogin()) return;
  const doc = documents.find(d => d.documentId === documentId);
  draftEditor = {mode, node, doc};
  const creating = mode === 'new';
  el('draft-form').reset();
  el('draft-heading').textContent = creating ? '논문 작성 시작' : node ? '노드 수정' : '주장·근거 추가';
  el('draft-title-field').hidden = !creating;
  el('draft-title').required = creating;
  el('draft-fields').hidden = el('draft-fields').disabled = creating;
  el('draft-text').required = !creating;
  el('draft-text').value = node?.text ?? '';
  el('draft-source').value = node && node.anchor.quote !== node.text ? node.anchor.quote : '';
  el('draft-kind').value = node?.kind ?? 'claim';
  el('draft-kind').disabled = Boolean(node);
  const targets = el('draft-targets').querySelector('div');
  targets.replaceChildren();
  for (const claim of graph.nodes.filter(n => n.kind === 'claim')) {
    const label = document.createElement('label');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.value = claim.id;
    box.checked = graph.edges.some(e => e.from === node?.id && e.to === claim.id);
    label.append(box, claim.shortLabel + ' · ' + claim.text);
    targets.append(label);
  }
  el('draft-kind').onchange();
  el('draft-error').textContent = '';
  el('draft-dialog').showModal();
  el(creating ? 'draft-title' : 'draft-text').focus();
}
el('draft-kind').onchange = () => { el('draft-targets').hidden = el('draft-kind').value !== 'evidence'; };
el('draft-new').onclick = el('first-draft').onclick = () => editDraft('new');
el('draft-add').onclick = () => editDraft('block');
el('draft-edit').onclick = () => editDraft('block', graph.nodes.find(n => n.id === selectedId));
el('draft-cancel').onclick = () => el('draft-dialog').close();
el('draft-form').onsubmit = async event => {
  event.preventDefault();
  if (savingDraft) return;
  savingDraft = true;
  ++listRevision;
  ++syncRevision;
  const {mode, node, doc} = draftEditor;
  const submit = event.submitter;
  submit.disabled = true;
  try {
    const creating = mode === 'new';
    const kind = el('draft-kind').value;
    const payload = creating ? {title: el('draft-title').value} : {
      id: node?.id, revision: doc.draftRevision, kind, text: el('draft-text').value,
      source: el('draft-source').value, claims: kind === 'claim' ? [] :
        [...el('draft-targets').querySelectorAll('input:checked')].map(box => box.value),
    };
    const result = await request(creating ? '/drafts' : '/drafts/' + doc.documentId + '/blocks',
      {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)});
    await refresh();
    if (creating) await openDocument(documents.find(d => d.documentId === result.documentId));
    else if (documentId === doc.documentId) await selectNode(result.nodeId);
    el('draft-dialog').close();
    setSidebarFolded(true);
  } catch (error) { el('draft-error').textContent = displayError(error); }
  finally { submit.disabled = false; savingDraft = false; }
};

function cancelPicking() {
  pickingNode = null;
  clearTimeout(injectionHover);
  for (const tool of el('node-tools').children) tool.setAttribute('aria-pressed', 'false');
  if (el('graph-message').dataset.picking) {
    delete el('graph-message').dataset.picking;
    message('graph-message', '');
  }
}
function clearInjection() {
  endDrag();
  hideRing();
  if (el('note-dialog').open) el('note-dialog').close();
  ++injectionRequest;
  el('chat-panel').removeAttribute('data-loading');
  el('composer').inert = false;
  nodeSession = null;
  cancelPicking();
}
async function openNodeChat(node) {
  const id = node.id;
  const requestId = ++injectionRequest;
  cancelPicking();
  const doc = documents.find(d => d.documentId === documentId);
  el('chat-panel').setAttribute('data-loading', '');
  el('composer').inert = true;
  el('chat-heading').parentElement.hidden = false;
  el('chat-heading').textContent = node.shortLabel + ' 대화 여는 중…';
  try {
    const session = await request('/nodes/' + encodeURIComponent(id) + '/session', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({parentId: activeSession?.sessionId, title: '노드 인젝션 · ' + node.shortLabel}),
    });
    if (requestId !== injectionRequest) return;
    nodeSession = {...session, nodeLabel: node.shortLabel};
    composer.openDocument(doc, nodeSession);
    el('chat-panel').removeAttribute('data-loading');
    el('composer').inert = false;
  } catch (error) {
    if (requestId === injectionRequest) {
      el('chat-heading').textContent = node.shortLabel + ' 대화 연결 실패';
      message('job-error', displayError(error) + ' · 노드를 다시 선택하세요.');
    }
  }
}
function hideRing() {
  clearTimeout(ringTimer);
  el('injection-ring').hidden = true;
}
function pulse(id, phase) {
  hideRing();
  const point = graphView?.nodePosition(id);
  if (!point) return;
  const ring = el('injection-ring');
  ring.style.left = point.x + 'px';
  ring.style.top = point.y + 'px';
  ring.dataset.phase = phase;
  ring.hidden = false;
  if (phase === 'applied') ringTimer = setTimeout(hideRing, 480);
}
function applyNodeTool(tool, id) {
  cancelPicking();
  pulse(id, 'applied');
  if (tool === 'node-pen') {
    return openNodeNote(id);
  }
  return selectNode(id);
}
function endDrag() {
  clearTimeout(injectionHover);
  if (!drag) return;
  drag.tool.classList.remove('dragging');
  drag.tool.style.transform = '';
  drag = null;
  graphView?.select(selectedId);
  hideRing();
}
function chooseTool(tool) {
  const previous = pickingNode;
  cancelPicking();
  if (previous === tool.id) return;
  pickingNode = tool.id;
  tool.setAttribute('aria-pressed','true');
  el('graph-message').dataset.picking = 'true';
  message('graph-message', tool.id === 'node-pen' ? '노트를 열 노드를 선택하세요.' : '대화할 노드를 선택하세요.');
}
for (const tool of el('node-tools').children) {
  tool.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !event.isPrimary || drag) return;
    drag = {tool, pointerId:event.pointerId, x:event.clientX, y:event.clientY, moved:false, target:null};
    tool.setPointerCapture(event.pointerId);
  });
  tool.addEventListener('pointermove', event => {
    if (drag?.pointerId !== event.pointerId || drag.tool !== tool) return;
    const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx,dy) < 5) return;
    if (!drag.moved) cancelPicking();
    drag.moved = true;
    tool.style.transform = 'translate(' + dx + 'px,' + dy + 'px)';
    tool.classList.add('dragging');
    const target = graphView?.nodeAt(event.clientX, event.clientY);
    if (drag.target === target) return;
    clearTimeout(injectionHover);
    drag.target = target;
    graphView?.select(target ?? selectedId);
    if (!target) return hideRing();
    pulse(target, 'charging');
    injectionHover = setTimeout(() => {
      if (drag?.target === target) { endDrag(); applyNodeTool(tool.id, target); }
    }, 320);
  });
  tool.addEventListener('pointerup', event => {
    if (drag?.pointerId !== event.pointerId) return;
    const {moved} = drag;
    const target = moved && graphView?.nodeAt(event.clientX, event.clientY);
    endDrag();
    if (target) applyNodeTool(tool.id, target);
    else if (!moved) chooseTool(tool);
  });
  tool.addEventListener('lostpointercapture', endDrag);
  tool.addEventListener('pointercancel', endDrag);
  tool.addEventListener('click', event => { if (event.detail === 0) chooseTool(tool); });
}
document.addEventListener('keydown', event => { if (event.key === 'Escape') { endDrag(); cancelPicking(); } });

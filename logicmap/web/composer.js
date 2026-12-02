const el = id => document.getElementById(id);

function sourceList(sources, authored) {
  return sources.map(({page, quote}) => {
    const item = document.createElement('blockquote');
    const label = document.createElement('strong');
    label.textContent = (authored ? '작성 블록 ' : 'p. ') + page;
    item.append(label, document.createTextNode('  ' + quote));
    return item;
  });
}

function answerText(question) {
  switch (question.state) {
    case 'done': return question.answer;
    case 'failed': return '답변을 만들지 못했어요. ' + (question.error ?? '');
    case 'running': return '논문에서 근거를 확인하고 있어요…';
    default: return '답변을 기다리는 중…';
  }
}

export function createComposer({request, upload, requireLogin, displayError, onQuestionSaved}) {
  let documentId;
  let sessionId = null;
  let authored = false;
  let nodeLabel = null;
  let selectedFile = null;
  let sending = false;
  let view = new AbortController();
  let pollTimer;
  let revision = 0;
  let history = [];
  let historyKey = '';
  let historyError = false;
  const readingStates = new Map();
  let readingKey = null;
  let restoreScroll = null;

  const form = el('composer');
  const dock = form.closest('.composer-dock');
  const prompt = el('prompt');
  const picker = el('composer-file');

  function status(text) {
    el('composer-status').textContent = text;
    el('composer-status').hidden = !text;
  }

  function update() {
    prompt.placeholder = selectedFile ? '지도에서 집중할 분석 주제 (선택)' :
      nodeLabel ? nodeLabel + '의 내용과 연결 관계를 물어보세요' :
      sessionId ? '이 대화에서 논문에 대해 물어보세요' :
      documentId ? '이 논문에 대해 물어보세요' : '논문을 첨부하고 분석 주제를 입력하세요';
    prompt.disabled = sending;
    el('attach').disabled = sending;
    el('attach').hidden = Boolean(nodeLabel);
    el('remove-attachment').disabled = sending;
    el('attachment-name').hidden = el('remove-attachment').hidden = !selectedFile;
    el('attachment-name').textContent = selectedFile?.name ?? '';
    el('send-prompt').disabled = sending || (!selectedFile && !(documentId && prompt.value.trim()));
    el('send-prompt').setAttribute('aria-label', selectedFile ? '논문 분석 시작' : '질문 보내기');
  }

  function renderHistory(records) {
    const key = JSON.stringify(records);
    if (key === historyKey) return;
    historyKey = key;
    history = records;
    const [latest, ...previous] = records;
    el('answer').hidden = !latest;
    el('answer-question').textContent = latest?.prompt ?? '';
    el('answer-text').textContent = latest ? answerText(latest) : '';
    const expanded = new Set([...el('answer').querySelectorAll('details[open]')].map(item => item.dataset.questionId));
    function citations(record) {
      if (!record?.sources?.length) return [];
      const details = document.createElement('details');
      details.dataset.questionId = record.questionId;
      details.open = expanded.has(record.questionId);
      const summary = document.createElement('summary');
      summary.textContent = '출처 ' + record.sources.length + '개';
      details.append(summary, ...sourceList(record.sources, authored));
      return [details];
    }
    el('answer-sources').replaceChildren(...citations(latest));
    const historyList = el('answer-history');
    const entries = previous.reverse().map(record => {
      const entry = document.createElement('article');
      entry.className = 'chat-turn';
      const question = document.createElement('p');
      question.className = 'chat-question';
      question.textContent = record.prompt;
      const answer = document.createElement('p');
      answer.className = 'chat-answer';
      answer.textContent = answerText(record);
      entry.append(question, answer, ...citations(record));
      return entry;
    });
    historyList.replaceChildren(...entries);
  }

  function questionsPath() {
    const owner = sessionId ? '/sessions/' + encodeURIComponent(sessionId) : '/documents/' + encodeURIComponent(documentId);
    return owner + '/questions';
  }

  async function loadHistory() {
    clearTimeout(pollTimer);
    const signal = view.signal;
    const sequence = ++revision;
    if (!documentId) return;
    try {
      const records = await request(questionsPath(), {signal});
      if (signal.aborted || sequence !== revision) return;
      if (historyError) status('');
      historyError = false;
      renderHistory(records);
      if (restoreScroll !== null) {
        el('chat-scroll').scrollTop = restoreScroll;
        restoreScroll = null;
      }
      if (records.some(item => item.state === 'queued' || item.state === 'running')) {
        pollTimer = setTimeout(loadHistory, 1500);
      }
    } catch (error) {
      if (signal.aborted || sequence !== revision) return;
      historyError = true;
      status('질문 내역을 불러오지 못했어요. ' + displayError(error));
      pollTimer = setTimeout(loadHistory, 6000);
    }
  }

  function openDocument(doc, session = null) {
    authored = doc?.draftRevision != null;
    const nextDocument = doc && doc.type !== 'note' ? doc.documentId : null;
    const activeSession = nextDocument && session?.documentId === nextDocument ? session : null;
    const nextSession = activeSession?.sessionId ?? null;
    nodeLabel = activeSession?.nodeLabel ?? null;
    el('chat-panel').toggleAttribute('data-node-session', Boolean(nodeLabel));
    el('chat-heading').textContent = activeSession?.title ?? '대화';
    el('chat-heading').parentElement.hidden = !activeSession?.title || activeSession.title === doc?.title;
    el('chat-heading').title = activeSession?.title ?? '';
    el('chat-empty').textContent = activeSession ? '이 대화의 첫 질문을 입력하세요.' : '아직 이 논문에 대한 질문이 없어요.';
    if (documentId === nextDocument && sessionId === nextSession) return;
    if (readingKey) readingStates.set(readingKey, {text: prompt.value, top: restoreScroll ?? el('chat-scroll').scrollTop});
    if (!nextDocument) readingStates.clear();
    readingKey = nextDocument ? JSON.stringify([nextDocument, nextSession]) : null;
    const saved = readingStates.get(readingKey);
    restoreScroll = saved?.top ?? Number.MAX_SAFE_INTEGER;
    view.abort();
    view = new AbortController();
    clearTimeout(pollTimer);
    documentId = nextDocument;
    sessionId = nextSession;
    sending = false;
    const slot = el(documentId ? 'chat-composer-slot' : 'landing-composer-slot');
    if (dock.parentElement !== slot) slot.append(dock);
    prompt.value = saved?.text ?? '';
    selectedFile = null;
    status('');
    historyError = false;
    renderHistory([]);
    update();
    if (documentId) loadHistory();
  }

  el('attach').addEventListener('click', () => { if (requireLogin()) picker.click(); });
  function stage(file) {
    if (!file || sending || nodeLabel) return;
    if (!/\.(pdf|md|txt)$/i.test(file.name) || file.size > 20 * 1024 * 1024) {
      status('PDF, MD, TXT 파일을 20 MiB 이하로 첨부하세요.');
      return;
    }
    selectedFile = file;
    status('');
    update();
    prompt.focus();
  }
  picker.addEventListener('change', () => {
    stage(picker.files[0]);
    picker.value = '';
  });
  form.addEventListener('dragover', event => event.preventDefault());
  form.addEventListener('drop', event => {
    event.preventDefault();
    if (requireLogin()) stage(event.dataTransfer.files[0]);
  });
  el('remove-attachment').addEventListener('click', () => {
    selectedFile = null;
    status('');
    update();
    el('attach').focus();
  });
  prompt.addEventListener('input', update);
  prompt.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      if (!el('send-prompt').disabled) form.requestSubmit();
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (sending || !requireLogin()) return;
    const text = prompt.value.trim();
    if (!selectedFile && !(documentId && text)) return;
    const signal = view.signal;
    sending = true;
    update();
    try {
      if (selectedFile) {
        status('논문을 업로드하고 있어요…');
        if (!await upload(selectedFile, text)) { status(''); return; }
        if (!signal.aborted) {
          selectedFile = null;
          prompt.value = '';
          status('업로드 완료');
        }
      } else {
        status('질문을 보내고 있어요…');
        const record = await request(questionsPath(), {
          method: 'POST', signal, headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({prompt: text}),
        });
        if (signal.aborted) return;
        prompt.value = '';
        status('');
        renderHistory([record, ...history.filter(item => item.questionId !== record.questionId)]);
        const panel = el('chat-panel');
        if (!panel.hidden) {
          const top = el('answer-question').getBoundingClientRect().top;
          const thread = el('chat-scroll');
          thread.scrollTop += top - thread.getBoundingClientRect().top - 8;
        }
        await Promise.all([loadHistory(), onQuestionSaved?.()]);
      }
    } catch (error) {
      if (!signal.aborted) status(displayError(error));
    } finally {
      if (!signal.aborted) {
        sending = false;
        update();
      }
    }
  });
  return {openDocument};
}

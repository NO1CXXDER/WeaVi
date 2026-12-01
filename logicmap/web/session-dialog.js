const el = id => document.getElementById(id);

export function createSessionDialog({request, papers, selectedPaperId, upload, onCreate, requireLogin, displayError}) {
  const dialog = el('session-dialog');
  const form = el('session-form');
  const title = el('session-title');
  const select = el('session-document');
  const submit = el('session-create');
  const attach = el('session-upload');
  const feedback = el('session-error');
  const picker = document.createElement('input');
  picker.type = 'file';
  picker.accept = '.pdf,.md,.txt';
  picker.hidden = true;
  form.append(picker);

  let context;
  let busy = false;
  let projectId = null;
  let created = null;

  function showPapers(sources, selectedId) {
    const counts = new Map();
    for (const paper of sources) counts.set(paper.title, (counts.get(paper.title) ?? 0) + 1);
    select.replaceChildren(...sources.map(paper => {
      const label = counts.get(paper.title) > 1 ? paper.title + ' · ' + paper.documentId.slice(0, 6) : paper.title;
      return new Option(label, paper.documentId);
    }));
    if (sources.some(paper => paper.documentId === selectedId)) select.value = selectedId;
    if (!sources.length) select.add(new Option('먼저 논문을 업로드하세요', ''));
  }

  function update() {
    title.disabled = select.disabled = attach.disabled = busy || Boolean(created);
    submit.disabled = busy || !select.value;
    submit.textContent = created ? '대화 열기' : '시작';
    el('session-cancel').disabled = busy;
  }

  function reset() {
    context?.abort();
    context = null;
    busy = false;
    created = null;
    if (dialog.open) dialog.close();
  }

  function open(project = null) {
    if (!requireLogin() || dialog.open) return;
    reset();
    context = new AbortController();
    projectId = project?.projectId ?? null;
    el('session-dialog-title').textContent = project ? project.name + ' · 새 대화' : '새 대화';
    form.reset();
    feedback.textContent = '';
    title.setCustomValidity('');
    showPapers(papers(), selectedPaperId());
    update();
    dialog.showModal();
    title.focus();
  }

  el('session-cancel').addEventListener('click', reset);
  dialog.addEventListener('cancel', event => {
    event.preventDefault();
    if (!busy) reset();
  });
  title.addEventListener('input', () => title.setCustomValidity(''));
  attach.addEventListener('click', () => picker.click());
  picker.addEventListener('change', async () => {
    const file = picker.files[0];
    picker.value = '';
    if (!file || busy || !context || !requireLogin()) return;
    const {signal} = context;
    busy = true;
    update();
    feedback.textContent = '논문을 업로드하고 있어요…';
    try {
      const paper = await upload(file);
      if (signal.aborted) return;
      const otherPapers = papers().filter(item => item.documentId !== paper.documentId);
      showPapers([paper, ...otherPapers], paper.documentId);
      feedback.textContent = '';
    } catch (error) {
      if (!signal.aborted) feedback.textContent = displayError(error);
    } finally {
      if (!signal.aborted) {
        busy = false;
        update();
      }
    }
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !context || !requireLogin()) return;
    const name = title.value.trim();
    title.setCustomValidity(name ? '' : '대화 이름을 입력하세요.');
    if (!form.reportValidity()) return;
    const {signal} = context;
    busy = true;
    update();
    feedback.textContent = '';
    try {
      if (!created) {
        const session = await request('/sessions', {
          method: 'POST', signal, headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({title: name, documentId: select.value, projectId}),
        });
        if (signal.aborted) return;
        created = session;
      }
      await onCreate(created);
      if (!signal.aborted) reset();
    } catch (error) {
      if (!signal.aborted) feedback.textContent = displayError(error);
    } finally {
      if (!signal.aborted) {
        busy = false;
        update();
      }
    }
  });

  return {open, reset};
}

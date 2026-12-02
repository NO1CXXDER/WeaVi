const el = id => document.getElementById(id);

export function createSessionDialog({request, onCreate, requireLogin, displayError}) {
  const dialog = el('session-dialog');
  const form = el('session-form');
  const title = el('session-title');
  const submit = el('session-create');
  const feedback = el('session-error');
  let context;
  let busy = false;
  let documentId = null;
  let created = null;

  function update() {
    title.disabled = busy || Boolean(created);
    submit.disabled = busy || !documentId;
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

  function open(paper) {
    if (!paper || !requireLogin() || dialog.open) return;
    reset();
    context = new AbortController();
    documentId = paper.documentId;
    el('session-dialog-title').textContent = paper.title + ' · 새 대화';
    form.reset();
    feedback.textContent = '';
    title.setCustomValidity('');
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
          body: JSON.stringify({title: name, documentId}),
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

const relations = {supports: '지지', contradicts: '반박', assumes: '전제', defines: '정의', cites: '인용'};
let library;
let sequence = 0;

function loadMermaid() {
  if (!library) library = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = new URL('./vendor/mermaid-11.12.2.min.js', import.meta.url);
    script.onload = () => {
      const api = globalThis.mermaid;
      api.initialize({startOnLoad: false, securityLevel: 'strict', theme: 'base',
        themeVariables: {primaryColor: '#F5F5F7', primaryTextColor: '#1D1D1F', primaryBorderColor: '#A3AAAE',
          lineColor: '#62666A', edgeLabelBackground: '#FFFFFF', fontFamily: 'system-ui, sans-serif'},
        flowchart: {htmlLabels: false, useMaxWidth: false, curve: 'linear', nodeSpacing: 28, rankSpacing: 56}});
      resolve(api);
    };
    script.onerror = () => { library = null; reject(new Error('Mermaid load failed')); };
    document.head.append(script);
  });
  return library;
}

export async function renderDiagram(container, graph, select, current) {
  const mermaid = await loadMermaid();
  if (!current()) return;
  const ids = new Map();
  const lines = ['flowchart LR', 'classDef claim fill:#FFFFFF,stroke:#0066CC,stroke-width:2px'];
  graph.nodes.forEach((node, i) => {
    const id = 'n' + i;
    ids.set(node.id, id);
    // Keep document text out of Mermaid syntax. The full passage is available on selection.
    const text = node.text.replace(/\s+/g, ' ').trim();
    const preview = Array.from(text).slice(0, 38).join('').replace(/[^\p{L}\p{N} .,·%–-]/gu, c => '#' + c.codePointAt(0) + ';');
    lines.push(id + '("' + node.shortLabel + ' · p. ' + Number(node.anchor.page) + '<br/>' + preview +
      (Array.from(text).length > 38 ? '…' : '') + '")' + (node.kind === 'claim' ? ':::claim' : ''));
  });
  for (const edge of graph.edges) {
    if (ids.has(edge.from) && ids.has(edge.to))
      lines.push(ids.get(edge.from) + ' -->|' + (relations[edge.relation] ?? '연결') + '| ' + ids.get(edge.to));
  }
  const {svg} = await mermaid.render('logic-flow-' + ++sequence, lines.join('\n'));
  if (!current()) return;
  container.innerHTML = svg;
  for (const group of container.querySelectorAll('g.node')) {
    const index = group.id.match(/^flowchart-n(\d+)-/);
    if (!index) continue;
    const node = graph.nodes[Number(index[1])];
    group.setAttribute('role', 'button');
    group.setAttribute('tabindex', '0');
    group.setAttribute('aria-label', node.shortLabel + ' · ' + node.text);
    group.addEventListener('click', () => select(node.id));
    group.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(node.id); }
    });
  }
}

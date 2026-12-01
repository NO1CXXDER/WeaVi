import {layoutNodes} from './graph-layout.js';

function svgElement(tag, attributes = {}) {
  const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}

const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

export function createGraph(container, onSelect, kindNames, onClear) {
  container.classList.add('logicmap-graph');
  const svg = svgElement('svg', {class: 'logicmap-network', role: 'group', 'aria-label': '논리 지도'});
  const defs = svgElement('defs');
  const marker = svgElement('marker', {id: 'logicmap-arrow', viewBox: '0 0 8 8', refX: 7.5, refY: 4,
    markerWidth: 7, markerHeight: 7, markerUnits: 'userSpaceOnUse', orient: 'auto'});
  marker.append(svgElement('path', {d: 'M0 0 L8 4 L0 8 Z'}));
  defs.append(marker);
  const edgesLayer = svgElement('g', {'aria-hidden': 'true', class: 'map-edges'});
  const nodesLayer = svgElement('g', {class: 'map-nodes'});
  svg.append(defs, edgesLayer, nodesLayer);
  container.replaceChildren(svg);

  let nodes = [], edges = [], byId = new Map();
  let levels = new Set([1, 2, 3]), selected = null, focus = null, hovered = null;
  let width = 0, height = 0, scale = 1, fitScale = 1, offsetX = 0, offsetY = 0;
  let autoFit = true, frame = 0;
  const pointers = new Map();
  let dragging = false, skipClick = false;

  function visible(node) {
    return levels.has(node.level) && (!focus || node.id === focus || byId.get(focus)?.neighbors.has(node.id));
  }

  function fit() {
    autoFit = true;
    const shown = nodes.filter(visible);
    if (!shown.length || !width || !height) return;
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    for (const n of shown) {
      left = Math.min(left, n.x); right = Math.max(right, n.x);
      top = Math.min(top, n.y); bottom = Math.max(bottom, n.y);
    }
    const roomX = Math.max(width * .6, width - 128), roomY = Math.max(height * .55, height - 116);
    scale = fitScale = Math.min(3.5, roomX / Math.max(1, right-left), roomY / Math.max(1, bottom-top));
    offsetX = (width - scale*(left+right))/2;
    offsetY = (height - scale*(top+bottom))/2;
    schedule();
  }

  function keepOnScreen(node) {
    if (!node || !visible(node) || !width || !height) return;
    const x = offsetX + node.x * scale, y = offsetY + node.y * scale;
    const padX = Math.min(width/3, 50), padY = Math.min(height/3, 54);
    offsetX += clamp(x, padX, width-padX) - x;
    offsetY += clamp(y, padY, height-padY) - y;
  }

  function placeLabels(shown) {
    const focused = document.activeElement;
    const rank = n => n.group === focused || n.id === selected || n.id === hovered ? 3 :
      n.nearby ? 2 : n.kind === 'claim' ? 1 : 0;
    const ranked = shown.slice().sort((a,b) => rank(b)-rank(a) || b.degree-a.degree);
    const boxes = shown.map(n => ({x: n.sx-n.radius-1, y:n.sy-n.radius-1, w:2*n.radius+2, h:2*n.radius+2}));
    for (const n of ranked) {
      const w = n.labelWidth, h = 18, gap = n.radius+4;
      const placements = [[n.sx+gap,n.sy-h/2], [n.sx-gap-w,n.sy-h/2],
        [n.sx-w/2,n.sy-gap-h], [n.sx-w/2,n.sy+gap]];
      const position = placements.find(([x,y]) => x >= 2 && y >= 2 && x+w+2 <= width && y+h+2 <= height &&
        !boxes.some(b => x < b.x+b.w+1 && x+w+1 > b.x && y < b.y+b.h+1 && y+h+1 > b.y));
      const important = n.id === selected || n.group === focused || n.id === hovered;
      const show = Boolean(position) || important;
      n.label.style.display = show ? '' : 'none';
      if (!show) continue;
      const [x,y] = position || [clamp(n.sx+gap,2,width-w-2),clamp(n.sy-h/2,2,height-h-2)];
      n.label.setAttribute('x', x - n.sx);
      n.label.setAttribute('y', y - n.sy + h/2);
      boxes.push({x,y,w,h});
    }
  }

  function draw() {
    frame = 0;
    if (!width || !height) return;
    const onScreen = [];
    const selection = byId.get(selected), hover = byId.get(hovered);
    const hasHighlight = Boolean(selection || hover);
    for (const n of nodes) {
      n.shown = visible(n);
      n.sx = offsetX+n.x*scale; n.sy = offsetY+n.y*scale;
      const inside = n.shown && n.sx >= 0 && n.sy >= 0 && n.sx <= width && n.sy <= height;
      n.group.style.display = inside ? '' : 'none';
      n.nearby = selection?.neighbors.has(n.id) || hover?.neighbors.has(n.id);
      if (!inside) continue;
      const active = n.id === selected, hot = n.id === hovered;
      n.group.setAttribute('transform', 'translate('+n.sx+' '+n.sy+')');
      n.group.setAttribute('aria-pressed', String(active));
      n.group.classList.toggle('is-hovered', hot);
      n.group.classList.toggle('is-neighbor', Boolean(n.nearby));
      n.group.classList.toggle('is-muted', hasHighlight && !active && !hot && !n.nearby);
      onScreen.push(n);
    }
    for (const {a,b,el,curve} of edges) {
      const show = a.shown && b.shown && (!focus || a.id === focus || b.id === focus);
      el.style.display = show ? '' : 'none';
      if (!show) continue;
      const active = selected === a.id || selected === b.id, hot = hovered === a.id || hovered === b.id;
      el.classList.toggle('is-active', active);
      el.classList.toggle('is-hovered', hot);
      el.classList.toggle('is-muted', hasHighlight && !active && !hot);
      if (active || hot) el.setAttribute('marker-end','url(#logicmap-arrow)');
      else el.removeAttribute('marker-end');
      if (a === b) {
        const radius = a.radius + 2, reach = radius*2.8 + curve*4;
        el.setAttribute('d', 'M'+(a.sx-radius)+' '+a.sy+
          ' c'+(-reach)+' '+(-reach*1.8)+' '+(reach+2*radius)+' '+(-reach*1.8)+' '+(2*radius)+' 0');
        continue;
      }
      const dx = b.sx-a.sx, dy = b.sy-a.sy, len = Math.hypot(dx,dy) || 1;
      const bend = curve * Math.min(16, len/4);
      const cx = (a.sx+b.sx)/2 - dy/len*bend, cy = (a.sy+b.sy)/2 + dx/len*bend;
      const start = Math.hypot(cx-a.sx,cy-a.sy) || 1, end = Math.hypot(cx-b.sx,cy-b.sy) || 1;
      const ax = a.sx+(cx-a.sx)/start*(a.radius+1), ay = a.sy+(cy-a.sy)/start*(a.radius+1);
      const bx = b.sx+(cx-b.sx)/end*(b.radius+2), by = b.sy+(cy-b.sy)/end*(b.radius+2);
      el.setAttribute('d', 'M'+ax+' '+ay+' Q'+cx+' '+cy+' '+bx+' '+by);
    }
    placeLabels(onScreen);
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(draw);
  }

  function zoomAt(factor, x, y, toX = x, toY = y) {
    const next = clamp(scale*factor, Math.min(.12, fitScale*.4), Math.max(8, fitScale*4));
    const ratio = next / scale;
    offsetX = toX - (x-offsetX)*ratio;
    offsetY = toY - (y-offsetY)*ratio;
    scale = next;
    autoFit = false;
    schedule();
  }

  function pointerPosition(event) {
    const rect = svg.getBoundingClientRect();
    return {x: event.clientX-rect.left, y: event.clientY-rect.top};
  }

  function hoverNode(id) {
    if (hovered === id) return;
    hovered = id;
    schedule();
  }

  svg.addEventListener('wheel', event => {
    event.preventDefault();
    const {x,y} = pointerPosition(event);
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? height : 1;
    zoomAt(Math.exp(-clamp(event.deltaY*unit, -500, 500)*.0025), x, y);
  }, {passive:false});
  svg.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    const {x,y} = pointerPosition(event);
    const node = byId.get(event.target.closest('.map-node')?.dataset.nodeId);
    pointers.set(event.pointerId, {x,y,startX:x,startY:y,node});
    if (pointers.size === 1) dragging = skipClick = false;
    else {
      dragging = skipClick = true;
      for (const pointer of pointers.values()) pointer.node = null;
    }
    event.target.setPointerCapture(event.pointerId);
  });
  svg.addEventListener('pointermove', event => {
    const prev = pointers.get(event.pointerId);
    if (!prev) return;
    const {x,y} = pointerPosition(event);
    const other = [...pointers.values()].find(p => p !== prev);
    if (other) {
      const distance = Math.hypot(prev.x-other.x, prev.y-other.y);
      if (distance > 1) zoomAt(Math.hypot(x-other.x,y-other.y)/distance,
        (prev.x+other.x)/2, (prev.y+other.y)/2, (x+other.x)/2, (y+other.y)/2);
    } else {
      if (!dragging && Math.hypot(x-prev.startX, y-prev.startY) < 4) return;
      if (prev.node) {
        prev.node.x += (x-prev.x)/scale;
        prev.node.y += (y-prev.y)/scale;
      } else {
        offsetX += x-prev.x;
        offsetY += y-prev.y;
      }
      autoFit = false;
      schedule();
    }
    prev.x = x; prev.y = y;
    dragging = skipClick = true;
    svg.classList.add('is-panning');
    hoverNode(null);
  });
  function endPointer(event) {
    if (!pointers.delete(event.pointerId)) return;
    if (event.type === 'pointercancel') skipClick = true;
    if (!pointers.size) {
      dragging = false;
      svg.classList.remove('is-panning');
    }
  }
  svg.addEventListener('pointerup', endPointer);
  svg.addEventListener('pointercancel', endPointer);
  svg.addEventListener('lostpointercapture', endPointer);
  svg.addEventListener('pointerover', event => {
    if (!dragging && event.pointerType !== 'touch') hoverNode(event.target.closest('.map-node')?.dataset.nodeId ?? null);
  });
  svg.addEventListener('pointerout', event => {
    if (!dragging) hoverNode(event.relatedTarget?.closest?.('.map-node')?.dataset.nodeId ?? null);
  });
  svg.addEventListener('click', event => {
    if (skipClick && event.detail) return;
    const node = event.target.closest('.map-node');
    if (node) onSelect(node.dataset.nodeId);
    else onClear?.();
  });
  svg.addEventListener('keydown', event => {
    const node = event.target.closest('.map-node');
    if (node && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault();
      if (!event.repeat) onSelect(node.dataset.nodeId);
    }
  });
  svg.addEventListener('focusin', schedule);
  svg.addEventListener('focusout', schedule);

  new ResizeObserver(() => {
    const w = container.clientWidth, h = container.clientHeight;
    if (!w || !h || (w === width && h === height)) return;
    offsetX += (w-width)/2; offsetY += (h-height)/2;
    width = w; height = h;
    svg.setAttribute('viewBox','0 0 '+w+' '+h);
    if (autoFit) fit();
    keepOnScreen(byId.get(selected));
    schedule();
  }).observe(container);

  return {
    available: true,
    setData(data) {
      selected = hovered = focus = null;
      nodes = layoutNodes(data.nodes, data.edges);
      byId = new Map();
      const nodeFragment = document.createDocumentFragment();
      for (const n of nodes) {
        const text = n.shortLabel || kindNames[n.kind] || n.kind;
        n.group = svgElement('g', {class:'map-node', role:'button', tabindex:0, 'aria-label':text,
          'aria-pressed':'false', 'data-kind':n.kind, 'data-node-id':n.id});
        n.radius = (n.kind === 'claim' ? 5 : 3.8) + Math.min(3, Math.sqrt(n.degree ?? 0)*.8);
        n.neighbors = new Set();
        n.label = svgElement('text',{class:'map-label'});
        n.label.textContent = text;
        n.group.append(svgElement('circle',{class:'map-hit', r:Math.max(13,n.radius+4)}),
          svgElement('circle',{class:'map-ring',r:n.radius+3}),
          svgElement('circle',{class:'map-dot', r:n.radius}), n.label);
        byId.set(n.id,n);
        nodeFragment.append(n.group);
      }
      nodesLayer.replaceChildren(nodeFragment);
      for (const n of nodes) n.labelWidth = Math.ceil(n.label.getComputedTextLength()) || n.label.textContent.length*13;
      const edgeFragment = document.createDocumentFragment();
      const pairs = new Map();
      edges = [];
      for (const link of data.edges) {
        const a = byId.get(link.from), b = byId.get(link.to);
        if (!a || !b) continue;
        a.neighbors.add(b.id);
        b.neighbors.add(a.id);
        const el = svgElement('path',{class:'map-edge', 'data-from':a.id, 'data-to':b.id, 'data-relation':link.relation});
        const edge = {a,b,el,curve:0};
        const key = JSON.stringify([a.id,b.id].sort());
        if (!pairs.has(key)) pairs.set(key,[]);
        pairs.get(key).push(edge);
        edges.push(edge);
        edgeFragment.append(el);
      }
      for (const group of pairs.values()) group.forEach((edge,i) => {
        edge.curve = (i-(group.length-1)/2)*(edge.a.id === group[0].a.id ? 1 : -1);
      });
      edgesLayer.replaceChildren(edgeFragment);
      fit();
      schedule();
    },
    select(id) {
      if (selected === id) return;
      selected = id;
      keepOnScreen(byId.get(id));
      schedule();
    },
    setFocus(id) {
      if (focus === id) return;
      focus = id;
      if (autoFit) fit();
      schedule();
    },
    setLayers(values) {
      if (levels.size === values.length && values.every(value=>levels.has(value))) return;
      levels = new Set(values);
      if (autoFit) fit();
      schedule();
    },
    zoom(factor) {
      if (Number.isFinite(factor) && factor > 0) zoomAt(factor,width/2,height/2);
    },
    fit,
  };
}

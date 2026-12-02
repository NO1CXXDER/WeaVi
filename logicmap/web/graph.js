import "./vendor/3d-force-graph-1.80.3.min.js";

const stylesheet = document.createElement("link");
stylesheet.rel = "stylesheet";
stylesheet.href = new URL("./graph.css", import.meta.url).href;
document.head.append(stylesheet);

const layerNames = ["위층 · 주장", "가운데층 · 가정·정의", "아래층 · 근거·방법·한계"];
const levelZ = level => (2 - level) * 58;
const dashed = edge => edge.relation === "assumes" || edge.relation === "defines";
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

export function createGraph(container, onSelect, kindNames, onBackground) {
  const style = getComputedStyle(container);
  const colors = Object.fromEntries(Object.keys(kindNames).map(kind =>
    [kind, style.getPropertyValue("--" + kind).trim()]
  ));
  const highlight = style.getPropertyValue("--focus").trim();
  const neutral = style.getPropertyValue("--subtle").trim();
  const subdued = colors.method;
  const relationColors = {
    supports: style.getPropertyValue("--ink-muted").trim(),
    assumes: colors.assumption,
    contradicts: colors.claim,
    defines: colors.definition,
    cites: neutral,
  };
  const stage = document.createElement("div");
  const guides = document.createElement("canvas");
  const labels = document.createElement("div");
  stage.className = "map-renderer";
  guides.className = "map-guides";
  labels.className = "map-labels";
  guides.setAttribute("aria-hidden", "true");
  container.classList.add("logicmap-graph");
  const tags = layerNames.map(() => {
    const tag = document.createElement("span");
    tag.className = "plane-tag";
    tag.hidden = true;
    return tag;
  });
  const bubble = document.createElement("div");
  bubble.className = "map-claim-bubble";
  bubble.id = container.id + "-claim-description";
  bubble.setAttribute("role", "tooltip");
  bubble.hidden = true;
  let described = null;
  function describeClaim(node) {
    buttons.get(described)?.removeAttribute("aria-describedby");
    described = node?.kind === "claim" ? node.id : null;
    bubble.textContent = described ? node.text : "";
    bubble.hidden = !described;
    if (described) buttons.get(described)?.setAttribute("aria-describedby", bubble.id);
    repaint();
  }
  container.addEventListener("keydown", event => {
    if (event.key === "Escape" && described) {
      event.stopPropagation();
      describeClaim(null);
    }
  });
  container.replaceChildren(guides, stage, ...tags, labels, bubble);

  let graph;
  let nodes = [], links = [];
  let selected = null, focus = null, layers = new Set([1, 2, 3]);
  let frame = 0, fitOnTick = false;
  const neighbors = new Map();
  const buttons = new Map();
  const pen = guides.getContext("2d");

  function unavailable() {
    graph?.pauseAnimation();
    graph = null;
    const message = document.createElement("p");
    message.className = "map-fallback";
    message.setAttribute("role", "status");
    message.textContent = "이 브라우저에서는 3D 지도를 표시할 수 없어요. 논리 흐름에서 원문을 확인하세요.";
    container.replaceChildren(message);
  }

  function visible(node) {
    return layers.has(node.level) &&
      (!focus || node.id === focus || neighbors.get(focus)?.has(node.id));
  }

  function inSelection(node) {
    return node.id === selected || neighbors.get(selected)?.has(node.id);
  }

  function touches(link, id) {
    return link.source.id === id || link.target.id === id;
  }

  function visibleLink(link) {
    return visible(link.source) && visible(link.target) && (!focus || touches(link, focus));
  }

  function nodeColor(node) {
    if (selected && !inSelection(node)) return subdued;
    if (selected === node.id) return highlight;
    return colors[node.kind] || colors.method;
  }

  function nodeSize(node) {
    if (selected && !inSelection(node)) return 1;
    const primary = selected ? selected === node.id : node.kind === "claim";
    return (primary ? 6 : 2) + Math.min(node.degree, 8);
  }

  function linkColor(link) {
    if (selected) return touches(link, selected) ? highlight : subdued;
    return relationColors[link.relation] || neutral;
  }

  function linkWidth(link) {
    if (selected) return touches(link, selected) ? 1.8 : .55;
    return link.relation === "cites" ? .65 : 1.05;
  }

  function project(node) {
    return graph.graph2ScreenCoords(node.x, node.y, node.z);
  }

  // Orbit around the current controls target, so manual pan and zoom remain the baseline.
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const orbitToggle = document.getElementById("map-orbit");
  const orbitKey = "weavi.map.orbit";
  let orbitPreference = null;
  try { orbitPreference = localStorage.getItem(orbitKey); } catch { /* Storage is optional. */ }
  function syncOrbit() {
    orbitToggle.checked = orbitPreference === null ? !motion.matches : orbitPreference === "on";
    lastFrame = 0;
    repaint();
  }
  let interacting = false, resumeAfter = 0, lastFrame = 0;
  function glide(now) {
    const dt = lastFrame ? (now - lastFrame) / 1000 : 0;
    lastFrame = now;
    if (!dt || interacting || now < resumeAfter) return;
    const camera = graph.camera();
    const target = graph.controls().target;
    // Z is the map's vertical axis. Constant angular speed keeps all three
    // layers upright and gives foreground and background nodes different paths.
    const angle = dt * Math.PI / 32;
    camera.position.sub(target).applyAxisAngle(orbitAxis, angle).add(target);
    camera.up.applyAxisAngle(orbitAxis, angle);
    camera.lookAt(target);
    camera.updateMatrixWorld();
  }
  let orbitAxis;
  orbitToggle.addEventListener("change", () => {
    orbitPreference = orbitToggle.checked ? "on" : "off";
    try { localStorage.setItem(orbitKey, orbitPreference); } catch { /* Use in memory. */ }
    syncOrbit();
  });
  motion.addEventListener("change", syncOrbit);
  syncOrbit();
  document.addEventListener("visibilitychange", () => { lastFrame = 0; repaint(); });

  function paint(now) {
    frame = 0;
    if (!graph) return;
    const width = container.clientWidth, height = container.clientHeight;
    const shown = nodes.filter(node => visible(node) && Number.isFinite(node.x));
    if (shown.length && width && height && orbitToggle.checked && !document.hidden) {
      glide(now);
      repaint();
    } else lastFrame = 0;
    pen.clearRect(0, 0, width, height);

    const tagBoxes = [];
    tags.forEach((tag, i) => { tag.hidden = !nodes.length || !layers.has(i + 1); });
    if (nodes.length) {
      const bounds = shown.reduce((b, n) => [
        Math.min(b[0], n.x), Math.max(b[1], n.x), Math.min(b[2], n.y), Math.max(b[3], n.y),
      ], [-55, 55, -44, 44]);
      const [left, right, near, far] = bounds;
      for (const level of layers) {
        const corners = [[left-10, near-10], [right+10, near-10], [right+10, far+10], [left-10, far+10]];
        const projected = corners.map(([x,y]) => graph.graph2ScreenCoords(x, y, levelZ(level)));
        pen.beginPath();
        projected.forEach((point, i) => {
          if (i === 0) pen.moveTo(point.x, point.y);
          else pen.lineTo(point.x, point.y);
        });
        pen.closePath();
        pen.fillStyle = colors.claim;
        pen.globalAlpha = .025;
        pen.fill();
        pen.strokeStyle = neutral;
        pen.globalAlpha = .32;
        pen.stroke();
        pen.globalAlpha = 1;
        const edge = projected.reduce((left, p) => p.x < left.x ? p : left);
        const tag = tags[level - 1];
        const caption = layerNames[level - 1] + " " + shown.filter(n => n.level === level).length + "개";
        if (tag.textContent !== caption) tag.textContent = caption;
        const w = tag.offsetWidth, h = tag.offsetHeight;
        const x = Math.max(4, Math.min(width - w - 4, edge.x - w - 4));
        let y = Math.max(4, Math.min(height - h - 4, edge.y - h / 2));
        for (const box of tagBoxes) {
          if (x < box.x+box.w && x+w > box.x && y < box.y+box.h+2 && y+h > box.y-2)
            y = box.y + box.h + h + 4 < height ? box.y + box.h + 2 : box.y - h - 2;
        }
        tag.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
        tagBoxes.push({x, y, w, h});
      }
    }

    pen.setLineDash([4, 5]);
    for (const link of links) {
      if (!dashed(link) || !visibleLink(link)) continue;
      const a = project(link.source), b = project(link.target);
      pen.beginPath();
      pen.moveTo(a.x, a.y);
      pen.lineTo(b.x, b.y);
      pen.lineWidth = selected && touches(link, selected) ? 2 : 1;
      pen.strokeStyle = linkColor(link);
      pen.stroke();
    }
    pen.setLineDash([]);
    pen.lineWidth = 1;

    const boxes = tagBoxes;
    const focused = document.activeElement;
    const placed = new Set();
    function priority(node) {
      if (node.id === selected) return 4;
      if (buttons.get(node.id) === focused) return 3;
      if (neighbors.get(selected)?.has(node.id)) return 2;
      return node.kind === "claim" ? 1 : 0;
    }
    const ranked = shown.sort((a, b) => priority(b) - priority(a) || b.degree - a.degree);
    for (const node of ranked) {
      const p = project(node);
      if (p.x < 0 || p.x > width || p.y < 0 || p.y > height) continue;
      const button = buttons.get(node.id);
      const w = Math.min(width - 8, node.labelWidth);
      const h = 26;
      const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
      const positions = [
        [p.x + 12, p.y - h/2], [p.x - w - 12, p.y - h/2],
        [p.x - w/2, p.y - h - 10], [p.x - w/2, p.y + 10],
      ].map(([x, y]) => ({x: clamp(x, 4, width-w-4), y: clamp(y, 4, height-h-4), w, h}));
      const position = positions.find(pos => !boxes.some(b =>
        pos.x < b.x+b.w+3 && pos.x+w+3 > b.x && pos.y < b.y+b.h+2 && pos.y+h+2 > b.y));
      if (!position && node.id !== selected && button !== focused) continue;
      const box = position || positions[0];
      placed.add(button);
      button.style.transform = `translate(${Math.round(box.x)}px, ${Math.round(box.y)}px)`;
      button.style.width = `${w}px`;
      boxes.push(box);
      if (node.id === described) {
        bubble.hidden = false;
        const w = bubble.offsetWidth, h = bubble.offsetHeight;
        const anchor = box.x + box.w / 2;
        const x = clamp(anchor - w / 2, 5, width - w - 5);
        const below = box.y < h + 12;
        const y = clamp(below ? box.y + box.h + 8 : box.y - h - 8, 4, height - h - 4);
        bubble.dataset.side = below ? "below" : "above";
        bubble.style.setProperty("--tip", clamp(anchor - x, 10, w - 10) + "px");
        bubble.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
        boxes.push({x, y, w, h});
      }
    }
    bubble.hidden = !placed.has(buttons.get(described));
    // Only remove labels that dropped out of view; a repaint must preserve keyboard focus.
    for (const button of buttons.values()) button.hidden = !placed.has(button);
  }

  function repaint() {
    if (graph && !frame) frame = requestAnimationFrame(paint);
  }

  function fit(duration = 0) {
    if (!graph || !container.clientWidth || !container.clientHeight) return;
    const shown = nodes.filter(n => visible(n) && Number.isFinite(n.x));
    if (!shown.length) return;
    const camera = graph.camera();
    resumeAfter = performance.now() + duration;
    camera.clearViewOffset();
    camera.updateMatrixWorld();
    const right = camera.position.clone().setFromMatrixColumn(camera.matrixWorld, 0);
    const up = camera.position.clone().setFromMatrixColumn(camera.matrixWorld, 1);
    const back = camera.position.clone().setFromMatrixColumn(camera.matrixWorld, 2);
    const low = back.clone().set(Infinity, Infinity, Infinity);
    const high = back.clone().set(-Infinity, -Infinity, -Infinity);
    const points = shown.map(node => {
      const point = back.clone().set(node.x, node.y, node.z);
      point.set(point.dot(right), point.dot(up), point.dot(back));
      low.min(point);
      high.max(point);
      return point;
    });
    const mid = low.add(high).multiplyScalar(.5);
    const vertical = Math.tan(camera.fov * Math.PI / 360) * .91;
    const horizontal = vertical * container.clientWidth / container.clientHeight;
    let distance = 65;
    for (const p of points) {
      const dx = (Math.abs(p.x - mid.x) + 8) / horizontal;
      const dy = (Math.abs(p.y - mid.y) + 8) / vertical;
      distance = Math.max(distance, Math.max(dx, dy) + p.z - mid.z);
    }
    const target = right.multiplyScalar(mid.x).addScaledVector(up, mid.y).addScaledVector(back, mid.z);
    graph.cameraPosition(target.clone().addScaledVector(back, distance), target, duration);
    repaint();
  }

  try {
    if (!pen) throw new Error("Canvas unavailable");
    graph = new globalThis.ForceGraph3D(stage, {controlType: "trackball"});
    graph.backgroundColor("rgba(0,0,0,0)").showNavInfo(false).enableNodeDrag(false)
      .nodeLabel(() => "").linkLabel(() => "")
      .nodeResolution(20).nodeRelSize(4)
      .nodeVal(nodeSize)
      .nodeColor(nodeColor).nodeOpacity(1)
      .linkColor(linkColor).linkOpacity(.9)
      .linkWidth(linkWidth)
      .linkDirectionalArrowColor(linkColor).linkDirectionalArrowLength(3).linkDirectionalArrowRelPos(.8)
      // Settle the layout before the first visible fit so orbiting never triggers a second zoom.
      .warmupTicks(92).cooldownTicks(1)
      .onNodeClick(n => onSelect(n.id))
      .onBackgroundClick(() => onBackground?.())
      .onEngineTick(() => {
        if (fitOnTick) {
          fitOnTick = false;
          fit();
        }
        repaint();
      })
      .onEngineStop(repaint);
    orbitAxis = graph.camera().up.clone().set(0, 0, 1);
    graph.camera().up.set(0, 0, 1);
    graph.cameraPosition({x: 85, y: -360, z: 145}, {x: 0, y: 0, z: 0});
    graph.controls().update();
    graph.controls().addEventListener("change", repaint);
    graph.controls().addEventListener("start", () => { interacting = true; fitOnTick = false; });
    graph.controls().addEventListener("end", () => { interacting = false; resumeAfter = performance.now() + 350; });
    for (const light of graph.lights()) {
      if (light.isAmbientLight) light.intensity = 1.0;
      if (light.isDirectionalLight) {
        light.intensity = 2.0;
        light.position.set(-240, -280, 390);
      }
    }
    graph.d3Force("link").distance(100);
    graph.d3Force("charge").strength(-180);
    graph.renderer().domElement.addEventListener("webglcontextlost", unavailable, {once: true});
  } catch {
    unavailable();
  }

  const resize = new ResizeObserver(() => {
    if (!graph) return;
    const w = container.clientWidth, h = container.clientHeight;
    if (!w || !h) return;
    const oldWidth = graph.width(), oldHeight = graph.height();
    const node = selected && nodes.find(n => n.id === selected && visible(n));
    const point = node && project(node);
    const camera = graph.camera();
    let offset = 0;
    if (point && point.x >= 0 && point.x <= oldWidth && point.y >= 0 && point.y <= oldHeight) {
      // Keep a visible selection just inside the new frame without moving the orbit camera.
      const oldOffset = camera.view?.enabled ? camera.view.offsetX : 0;
      const x = w/2 + (point.x - oldWidth/2 + oldOffset) * h/oldHeight;
      const margin = Math.min(18, w/2);
      offset = x - Math.max(margin, Math.min(w - margin, x));
    }
    graph.width(w).height(h);
    if (offset) camera.setViewOffset(w, h, offset, 0, w, h);
    else if (camera.view?.enabled) camera.clearViewOffset();
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    guides.width = Math.round(w * ratio);
    guides.height = Math.round(h * ratio);
    guides.style.width = w + "px";
    guides.style.height = h + "px";
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    repaint();
  });
  resize.observe(container);

  function updateVisibility() {
    if (!graph) return;
    graph.nodeVisibility(n => visible(n))
      .linkVisibility(l => !dashed(l) && visibleLink(l));
    repaint();
  }

  return {
    nodePosition(id) {
      const node = nodes.find(n => n.id === id);
      return graph && node && visible(node) ? project(node) : null;
    },
    nodeAt(x, y) {
      if (!graph || !container.contains(document.elementFromPoint(x, y))) return null;
      const label = document.elementFromPoint(x, y)?.closest('.map-label');
      if (label) return label.dataset.nodeId;
      const rect = container.getBoundingClientRect();
      let nearest = null, distance = 18;
      for (const node of nodes.filter(visible)) {
        const p = project(node);
        const d = Math.hypot(x - rect.left - p.x, y - rect.top - p.y);
        if (d < distance) { nearest = node.id; distance = d; }
      }
      return nearest;
    },
    get available() { return Boolean(graph); },
    setData(data) {
      if (!graph) return;
      graph.camera().clearViewOffset();
      describeClaim(null);
      selected = null;
      focus = null;
      neighbors.clear();
      buttons.clear();
      labels.replaceChildren();
      nodes = data.nodes.map((n, i) => {
        neighbors.set(n.id, new Set());
        const angle = i * 2.4, radius = 30 * Math.sqrt(i + 1);
        return {...n, x: Math.cos(angle)*radius, y: Math.sin(angle)*radius,
          z: levelZ(n.level), fz: levelZ(n.level), degree: 0};
      });
      const byId = new Map(nodes.map(n => [n.id, n]));
      links = data.edges.filter(e => byId.has(e.from) && byId.has(e.to)).map(e => {
        const source = byId.get(e.from), target = byId.get(e.to);
        neighbors.get(source.id).add(target.id);
        neighbors.get(target.id).add(source.id);
        source.degree++;
        target.degree++;
        return {...e, source, target};
      });
      for (const n of nodes) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "map-label";
        button.dataset.kind = n.kind;
        button.dataset.nodeId = n.id;
        button.textContent = n.shortLabel || kindNames[n.kind] || n.kind;
        button.hidden = true;
        button.setAttribute("aria-pressed", "false");
        button.addEventListener("click", () => onSelect(n.id));
        pen.font = (n.kind === "claim" ? "600 14px " : "400 13px ") + style.fontFamily;
        n.labelWidth = Math.ceil(pen.measureText(button.textContent).width) + 16;
        labels.append(button);
        buttons.set(n.id, button);
      }
      fitOnTick = nodes.length > 0;
      graph.graphData({nodes, links});
      updateVisibility();
    },
    showClaim(id) { describeClaim(nodes.find(node => node.id === id)); },
    select(id) {
      if (selected === id) return;
      if (described) describeClaim(null);
      buttons.get(selected)?.setAttribute("aria-pressed", "false");
      selected = id;
      buttons.get(id)?.setAttribute("aria-pressed", "true");
      for (const [nodeId, button] of buttons) {
        button.toggleAttribute("data-connected", Boolean(neighbors.get(id)?.has(nodeId)));
      }
      graph?.nodeColor(nodeColor).nodeVal(nodeSize).linkColor(linkColor).linkWidth(linkWidth)
        .linkDirectionalArrowColor(linkColor);
      repaint();
    },
    zoom(factor) {
      if (!graph || !(factor > 0)) return;
      fitOnTick = false;
      const target = graph.controls().target;
      const position = graph.camera().position.clone().sub(target).divideScalar(factor).add(target);
      resumeAfter = performance.now() + 180;
      graph.cameraPosition(position, target, reducedMotion() ? 0 : 160);
      repaint();
    },
    fit() { fit(reducedMotion() ? 0 : 280); },
    setLayers(values) {
      if (layers.size === values.length && values.every(level => layers.has(level))) return;
      layers = new Set(values);
      updateVisibility();
    },
    setFocus(id) {
      if (focus === id) return;
      focus = id;
      updateVisibility();
    },
  };
}

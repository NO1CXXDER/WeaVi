import "./vendor/3d-force-graph-1.80.3.min.js";

const stylesheet = document.createElement("link");
stylesheet.rel = "stylesheet";
stylesheet.href = new URL("./graph.css", import.meta.url).href;
document.head.append(stylesheet);

const layerNames = ["위층 · 주장", "가운데층 · 가정·정의", "아래층 · 근거·방법·한계"];
const levelZ = level => (2 - level) * 58;
function planeCorners(shown) {
  const [left, right, near, far] = shown.reduce((b, n) => [
    Math.min(b[0], n.x), Math.max(b[1], n.x), Math.min(b[2], n.y), Math.max(b[3], n.y),
  ], [-55, 55, -44, 44]);
  return [[left-10, near-10], [right+10, near-10], [right+10, far+10], [left-10, far+10]];
}

function shapeCrystal(mesh, _position, node) {
  // Project the native four-sided sphere rings onto planar facets once per shared geometry.
  const geometry = mesh.geometry;
  if (!geometry.userData.crystal) {
    const points = geometry.getAttribute("position");
    const radius = geometry.parameters.radius;
    for (let i = 0; i < points.count; i++) {
      const x = points.getX(i), y = points.getY(i), z = points.getZ(i);
      const scale = radius / (Math.abs(x) + Math.abs(y) + Math.abs(z));
      points.setXYZ(i, x * scale, y * scale, z * scale);
    }
    points.needsUpdate = true;
    geometry.userData.crystal = true;
  }
  mesh.rotation.x = Math.PI / 2;
  mesh.scale.y = node.kind === "claim" ? 1.45 : node.kind === "evidence" ? .64 : 1;
  const material = mesh.material;
  if (!material.flatShading) {
    material.flatShading = true;
    material.emissive.copy(material.color);
    material.emissiveIntensity = .22;
    material.needsUpdate = true;
  }
}

const dashed = edge => edge.relation === "assumes" || edge.relation === "defines";
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

export function createGraph(container, onSelect, kindNames) {
  const style = getComputedStyle(container);
  const colors = Object.fromEntries(Object.keys(kindNames).map(kind =>
    [kind, style.getPropertyValue("--" + kind).trim()]
  ));
  const highlight = style.getPropertyValue("--hud-yellow").trim();
  const signalInk = style.getPropertyValue("--hud-ink").trim();
  const cyan = style.getPropertyValue("--hud-cyan").trim();
  const neutral = style.getPropertyValue("--hud-muted-link").trim();
  const subdued = style.getPropertyValue("--hud-line").trim();
  const relationColors = {
    supports: cyan,
    assumes: colors.assumption,
    contradicts: colors.limitation,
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
  container.replaceChildren(guides, stage, ...tags, labels);

  let graph;
  let nodes = [], links = [];
  let selected = null, focus = null, layers = new Set([1, 2, 3]);
  let frame = 0, fitOnTick = false, fitOnSettle = false;
  let autoFrame = true;
  const neighbors = new Map();
  const buttons = new Map();
  const pen = guides.getContext("2d");

  function unavailable() {
    graph?.pauseAnimation();
    graph = null;
    const message = document.createElement("p");
    message.className = "map-fallback";
    message.setAttribute("role", "status");
    message.textContent = "이 브라우저에서는 3D 지도를 표시할 수 없어요. 노드 목록에서 원문을 확인하세요.";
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
    if (selected === node.id) return signalInk;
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
    if (selected) return touches(link, selected) ? 1.5 : .35;
    return link.relation === "cites" ? .45 : .85;
  }

  function project(node) {
    return graph.graph2ScreenCoords(node.x, node.y, node.z);
  }

  function drawPlane(corners, level) {
    const projected = corners.map(([x,y]) => graph.graph2ScreenCoords(x, y, levelZ(level)));
    pen.beginPath();
    projected.forEach((point, i) => {
      if (i === 0) pen.moveTo(point.x, point.y);
      else pen.lineTo(point.x, point.y);
    });
    pen.closePath();
    pen.fillStyle = cyan;
    pen.globalAlpha = .024;
    pen.fill();
    pen.strokeStyle = cyan;
    pen.globalAlpha = .27;
    pen.stroke();

    const z = levelZ(level);
    function gridLine(x1, y1, x2, y2) {
      const a = graph.graph2ScreenCoords(x1, y1, z);
      const b = graph.graph2ScreenCoords(x2, y2, z);
      pen.moveTo(a.x, a.y);
      pen.lineTo(b.x, b.y);
    }
    pen.beginPath();
    for (let step = 1; step < 5; step++) {
      const t = step / 5;
      const x = corners[0][0] + t * (corners[1][0] - corners[0][0]);
      const y = corners[0][1] + t * (corners[3][1] - corners[0][1]);
      gridLine(x, corners[0][1], x, corners[2][1]);
      gridLine(corners[0][0], y, corners[2][0], y);
    }
    pen.globalAlpha = .08;
    pen.stroke();

    // Shorter, brighter corner strokes keep the plane perimeter legible at oblique angles.
    pen.beginPath();
    projected.forEach((p, i) => {
      for (const neighbor of [projected[(i+1)%4], projected[(i+3)%4]]) {
        const dx = neighbor.x-p.x, dy = neighbor.y-p.y;
        const t = Math.min(.15, 10 / (Math.hypot(dx, dy) || 1));
        pen.moveTo(p.x, p.y);
        pen.lineTo(p.x+t*dx, p.y+t*dy);
      }
    });
    pen.globalAlpha = .72;
    pen.stroke();
    pen.globalAlpha = 1;
    return projected;
  }

  function paint() {
    frame = 0;
    if (!graph) return;
    const width = container.clientWidth, height = container.clientHeight;
    const shown = nodes.filter(node => visible(node) && Number.isFinite(node.x));
    pen.clearRect(0, 0, width, height);

    const tagBoxes = [];
    tags.forEach((tag, i) => { tag.hidden = !nodes.length || !layers.has(i + 1); });
    if (nodes.length) {
      const corners = planeCorners(shown);
      for (const level of layers) {
        const projected = drawPlane(corners, level);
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

    for (const link of links) {
      if (!dashed(link) || !visibleLink(link)) continue;
      const a = project(link.source), b = project(link.target);
      pen.setLineDash([4, 5]);
      pen.beginPath();
      pen.moveTo(a.x, a.y);
      pen.lineTo(b.x, b.y);
      pen.lineWidth = selected && touches(link, selected) ? 2 : 1;
      pen.strokeStyle = linkColor(link);
      pen.stroke();
      pen.setLineDash([]);
      const dx = b.x-a.x, dy = b.y-a.y, length = Math.hypot(dx, dy);
      if (length < 18) continue;
      const ux = dx/length, uy = dy/length;
      const x = a.x + dx*.8, y = a.y + dy*.8;
      pen.beginPath();
      pen.moveTo(x-5*ux+2.5*uy, y-5*uy-2.5*ux);
      pen.lineTo(x, y);
      pen.lineTo(x-5*ux-2.5*uy, y-5*uy+2.5*ux);
      pen.stroke();
    }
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
    }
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
    camera.clearViewOffset();
    camera.updateMatrixWorld();
    const right = camera.position.clone().setFromMatrixColumn(camera.matrixWorld, 0);
    const up = camera.position.clone().setFromMatrixColumn(camera.matrixWorld, 1);
    const back = camera.position.clone().setFromMatrixColumn(camera.matrixWorld, 2);
    const low = back.clone().set(Infinity, Infinity, Infinity);
    const high = back.clone().set(-Infinity, -Infinity, -Infinity);
    const corners = planeCorners(shown);
    const points = [...layers].flatMap(level => corners.map(([x,y]) => {
      const point = back.clone().set(x, y, levelZ(level));
      point.set(point.dot(right), point.dot(up), point.dot(back));
      low.min(point);
      high.max(point);
      return point;
    }));
    const mid = low.add(high).multiplyScalar(.5);
    const vertical = Math.tan(camera.fov * Math.PI / 360) * .91;
    const horizontal = vertical * container.clientWidth / container.clientHeight;
    let distance = 65;
    for (const p of points) {
      const dx = Math.abs(p.x - mid.x) / horizontal;
      const dy = Math.abs(p.y - mid.y) / vertical;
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
      .nodeResolution(4).nodeRelSize(4)
      .nodePositionUpdate(shapeCrystal)
      .nodeVal(nodeSize)
      .nodeColor(nodeColor).nodeOpacity(1)
      .linkColor(linkColor).linkOpacity(.9)
      .linkWidth(linkWidth)
      .linkDirectionalArrowColor(linkColor).linkDirectionalArrowLength(4).linkDirectionalArrowRelPos(.8)
      .warmupTicks(42).cooldownTicks(50)
      .onNodeClick(n => onSelect(n.id))
      .onEngineTick(() => {
        if (fitOnTick) {
          fitOnTick = false;
          fit();
        }
        repaint();
      })
      .onEngineStop(() => {
        if (fitOnSettle) { fitOnSettle = false; fit(); }
        repaint();
      });
    graph.camera().fov = 38;
    graph.camera().updateProjectionMatrix();
    graph.camera().up.set(0, 0, 1);
    graph.cameraPosition({x: 215, y: -355, z: 210}, {x: 0, y: 0, z: 0});
    graph.controls().update();
    graph.controls().addEventListener("change", repaint);
    graph.controls().addEventListener("start", () => { autoFrame = fitOnTick = fitOnSettle = false; });
    for (const light of graph.lights()) {
      if (light.isAmbientLight) light.intensity = 1.2;
      if (light.isDirectionalLight) {
        light.intensity = 2.5;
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
    if (autoFrame && !selected && !focus) fit();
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
    get available() { return Boolean(graph); },
    setData(data) {
      if (!graph) return;
      graph.camera().clearViewOffset();
      container.classList.remove("has-selection");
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
        button.style.setProperty("--badge-color", colors[n.kind] || cyan);
        button.textContent = n.shortLabel || kindNames[n.kind] || n.kind;
        button.hidden = true;
        button.setAttribute("aria-pressed", "false");
        button.addEventListener("click", () => onSelect(n.id));
        pen.font = (n.kind === "claim" ? "600 14px " : "400 13px ") + style.fontFamily;
        n.labelWidth = Math.ceil(pen.measureText(button.textContent).width) + 16;
        labels.append(button);
        buttons.set(n.id, button);
      }
      autoFrame = true;
      fitOnSettle = fitOnTick = nodes.length > 0;
      graph.graphData({nodes, links});
      updateVisibility();
    },
    select(id) {
      if (selected === id) return;
      buttons.get(selected)?.setAttribute("aria-pressed", "false");
      selected = id;
      container.classList.toggle("has-selection", Boolean(id));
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
      autoFrame = fitOnTick = fitOnSettle = false;
      const target = graph.controls().target;
      const position = graph.camera().position.clone().sub(target).divideScalar(factor).add(target);
      graph.cameraPosition(position, target, reducedMotion() ? 0 : 160);
      repaint();
    },
    fit() {
      autoFrame = true;
      fit(reducedMotion() ? 0 : 280);
    },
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

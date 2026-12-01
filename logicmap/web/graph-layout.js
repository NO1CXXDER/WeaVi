import {
  forceCollide, forceLink, forceManyBody, forceSimulation, forceX, forceY,
} from "./vendor/d3-force-3.0.0.js";

function compareId(a, b) {
  return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
}

// Lay out each connected component separately so disconnected evidence clusters stay distinct.
function settle(group) {
  group.sort((a, b) => b.neighbors.size - a.neighbors.size || compareId(a, b));
  if (group.length === 1) {
    group[0].x = group[0].y = 0;
    return 9;
  }

  const links = [];
  for (const node of group) {
    for (const neighbor of node.neighbors) {
      if (node.id < neighbor.id) links.push({source: node, target: neighbor});
    }
  }
  links.sort((a, b) => compareId(a.source, b.source) || compareId(a.target, b.target));
  const maxDegree = group[0].neighbors.size;
  const gravity = node => .018 + .055 * node.neighbors.size / maxDegree;
  const ticks = Math.max(48, Math.min(140, Math.round(1600 / Math.sqrt(group.length))));
  forceSimulation(group).stop()
    .force("links", forceLink(links).distance(66))
    .force("charge", forceManyBody().strength(-140).distanceMax(240))
    .force("collide", forceCollide(15))
    .force("x", forceX().strength(gravity))
    .force("y", forceY().strength(gravity))
    .alphaDecay(1 - Math.pow(.004, 1 / ticks))
    .tick(ticks);

  let radius = 0;
  for (const node of group) radius = Math.max(radius, Math.hypot(node.x, node.y));
  return radius + 9;
}

export function layoutNodes(nodes, edges) {
  const vertices = nodes.map(node => ({id: node.id, neighbors: new Set()}));
  const byId = new Map();
  for (const node of vertices) {
    if (!byId.has(node.id)) byId.set(node.id, node);
  }
  // Layout degree counts distinct neighboring nodes; preserve the original directed edges for drawing.
  for (const edge of edges) {
    const a = byId.get(edge.from), b = byId.get(edge.to);
    if (!a || !b || a === b) continue;
    a.neighbors.add(b);
    b.neighbors.add(a);
  }

  const groups = [];
  const visited = new Set();
  for (const root of [...vertices].sort(compareId)) {
    if (visited.has(root)) continue;
    const group = [root];
    visited.add(root);
    for (const node of group) {
      for (const neighbor of node.neighbors) {
        if (!visited.has(neighbor)) {
          visited.add(neighbor);
          group.push(neighbor);
        }
      }
    }
    groups.push({nodes: group, radius: settle(group)});
  }
  groups.sort((a, b) => b.radius - a.radius || compareId(a.nodes[0], b.nodes[0]));

  // Keep the largest component at the origin. Pack smaller islands in nonoverlapping rings.
  const gap = 18;
  let outer = groups[0]?.radius ?? 0;
  for (let index = 1, ring = 0; index < groups.length; ring++) {
    const radius = groups[index].radius;
    const distance = outer + gap + radius;
    const capacity = Math.floor(Math.PI / Math.asin((radius + gap / 2) / distance));
    const count = Math.min(capacity, groups.length - index);
    for (let slot = 0; slot < count; slot++, index++) {
      const angle = slot * 2 * Math.PI / count + ring * 2.4;
      const x = distance * Math.cos(angle), y = distance * Math.sin(angle);
      for (const node of groups[index].nodes) {
        node.x += x;
        node.y += y;
      }
    }
    outer = distance + radius;
  }
  return vertices.map((v, i) => ({...nodes[i], x: v.x, y: v.y, degree: v.neighbors.size}));
}

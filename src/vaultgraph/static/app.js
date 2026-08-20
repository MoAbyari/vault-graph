/* Client.
 *
 * Positions arrive baked from the server, so nodes are pinned (fx/fy/fz) and the
 * simulation never runs — the graph is settled on first paint instead of
 * writhing for two seconds. The 2D mode is the same data with the same pinned
 * coordinates projected flat; it exists because a laptop on battery should not
 * have to run WebGL to read a vault.
 */

const LAYER_COLOR = {
  schema: '#f0a828',
  instance: '#47c8dd',
  dangling: '#e8577f',
  external: '#5d6580',
};
const LAYER_ORDER = ['schema', 'instance', 'external', 'dangling'];

const PREDICATE_PALETTE = [
  '#f0a828', '#47c8dd', '#9d8df1', '#5fcf8e', '#e8577f',
  '#e3a0d8', '#78b4f0', '#d4c05a', '#59c6bd', '#c98a6a',
];

const state = {
  data: { nodes: [], links: [], meta: {} },
  hiddenLayers: new Set(),
  hiddenPredicates: new Set(),
  predicateColor: new Map(),
  mode: '3d',
  labels: false,
  selected: null,
  graph: null,
};

const el = (id) => document.getElementById(id);
const stage = el('stage');

/* ── data ──────────────────────────────────────────────────────────────── */

async function loadGraph() {
  const response = await fetch('/api/graph');
  state.data = await response.json();
  state.data.meta.predicates.forEach((predicate, index) => {
    state.predicateColor.set(predicate.id, PREDICATE_PALETTE[index % PREDICATE_PALETTE.length]);
  });
  buildFilters();
  render();
}

/** Nodes and links surviving the current filters. Hiding a predicate hides its
 *  edges; hiding a layer hides its nodes and anything attached to them. */
function visible() {
  const nodes = state.data.nodes.filter((node) => !state.hiddenLayers.has(node.layer));
  const ids = new Set(nodes.map((node) => node.id));
  const links = state.data.links.filter(
    (link) =>
      !state.hiddenPredicates.has(link.predicate) &&
      ids.has(link.source.id ?? link.source) &&
      ids.has(link.target.id ?? link.target),
  );
  // Clone so the force-graph libraries can mutate source/target into object
  // references without corrupting the pristine copy we filter from.
  return {
    nodes: nodes.map((node) => ({ ...node })),
    links: links.map((link) => ({ ...link })),
  };
}

/* ── filters ───────────────────────────────────────────────────────────── */

function chip({ label, count, colorClass, color, pressed, onToggle }) {
  const button = document.createElement('button');
  button.className = `chip ${colorClass || ''}`;
  button.setAttribute('aria-pressed', String(pressed));
  if (color) button.style.color = color;
  button.innerHTML =
    `<span class="swatch"></span><span class="name"></span><span class="n">${count}</span>`;
  button.querySelector('.name').textContent = label;
  button.addEventListener('click', () => {
    const next = button.getAttribute('aria-pressed') !== 'true';
    button.setAttribute('aria-pressed', String(next));
    onToggle(next);
    render();
  });
  return button;
}

function buildFilters() {
  const layers = el('layer-filters');
  layers.replaceChildren();
  LAYER_ORDER.forEach((layer) => {
    const count = state.data.meta.layers[layer];
    if (!count) return;
    layers.append(
      chip({
        label: layer,
        count,
        colorClass: `layer-${layer}`,
        pressed: !state.hiddenLayers.has(layer),
        onToggle: (on) => (on ? state.hiddenLayers.delete(layer) : state.hiddenLayers.add(layer)),
      }),
    );
  });

  const predicates = el('predicate-filters');
  predicates.replaceChildren();
  state.data.meta.predicates.forEach((predicate) => {
    predicates.append(
      chip({
        label: predicate.label,
        count: predicate.count,
        color: state.predicateColor.get(predicate.id),
        pressed: !state.hiddenPredicates.has(predicate.id),
        onToggle: (on) =>
          on ? state.hiddenPredicates.delete(predicate.id) : state.hiddenPredicates.add(predicate.id),
      }),
    );
  });
}

/* ── rendering ─────────────────────────────────────────────────────────── */

const nodeColor = (node) =>
  state.data.meta.nodeColorBy === 'group'
    ? state.predicateColor.get(node.group) || LAYER_COLOR[node.layer]
    : LAYER_COLOR[node.layer] || LAYER_COLOR.external;

// Volume scales with degree, so a hub reads as a hub without swamping the view.
const nodeVal = (node) => 1 + (node.degree || 0) * 0.6;
// The library's default camera distance scales with node count, but our
// positions are baked to the configured layout scale — frame against the
// actual extent or a small graph starts cropped.
const frameDistance = (data) =>
  Math.max(300, 2.8 * Math.max(...data.nodes.map((n) => Math.max(Math.abs(n.x), Math.abs(n.y), Math.abs(n.z))), 1));
const nodeRadius = (node) => 2.4 + Math.sqrt(node.degree || 0) * 1.2;
const linkColor = (link) => state.predicateColor.get(link.predicate) || '#4a5268';

function tooltip(node) {
  const description = node.description ? `<div style="max-width:280px;color:#a8b0c4;margin-top:4px">${escapeHtml(node.description)}</div>` : '';
  return `<div style="font-family:'IBM Plex Mono',monospace;font-size:12px;background:#151926;border:1px solid #262c3d;padding:8px 10px;border-radius:2px">
    <b>${escapeHtml(node.label)}</b>
    <div style="color:#6f7890;font-size:11px">${escapeHtml(node.curie)}</div>${description}</div>`;
}

function render() {
  const data = visible();
  if (state.graph) {
    state.graph.graphData(data);
    return;
  }
  state.graph = state.mode === '3d' ? build3D(data) : build2D(data);
}

function rebuild() {
  stage.replaceChildren();
  state.graph = null;
  render();
}

function pin3D(node) {
  node.fx = node.x;
  node.fy = node.y;
  node.fz = node.z;
}

function build3D(data) {
  data.nodes.forEach(pin3D);
  const graph = ForceGraph3D()(stage)
    .backgroundColor('#0e1018')
    .graphData(data)
    .cooldownTicks(0) // positions are already baked; do not re-simulate
    .nodeRelSize(3)
    .nodeVal(nodeVal)
    .nodeColor(nodeColor)
    .nodeOpacity(0.95)
    .nodeLabel(tooltip)
    .linkColor(linkColor)
    .linkOpacity(0.34)
    .linkWidth(0.6)
    .linkDirectionalArrowLength(3)
    .linkDirectionalArrowRelPos(0.92)
    .linkDirectionalArrowColor(linkColor)
    .onNodeClick(selectNode)
    .onLinkHover(showTriple)
    .onNodeHover((node) => node && showTripleForNode(node));

  if (state.labels) applyLabels(graph);
  graph.cameraPosition({ x: 0, y: 0, z: frameDistance(data) });
  // Depth cue. Guarded because it needs the THREE global, and the CDN may not
  // have loaded it — the graph is still fully usable without fog.
  if (window.THREE) graph.scene().fog = new THREE.FogExp2(0x0e1018, 0.0016);
  return graph;
}

function build2D(data) {
  data.nodes.forEach((node) => {
    node.fx = node.x2;
    node.fy = node.y2;
  });
  const graph = ForceGraph()(stage)
    .backgroundColor('#0e1018')
    .graphData(data)
    .cooldownTicks(0)
    .nodeRelSize(2)
    .nodeVal(nodeVal)
    .nodeColor(nodeColor)
    .nodeLabel(tooltip)
    .linkColor(linkColor)
    .linkWidth(0.8)
    .linkDirectionalArrowLength(3)
    .linkDirectionalArrowRelPos(0.92)
    .onNodeClick(selectNode)
    .onLinkHover(showTriple)
    .onNodeHover((node) => node && showTripleForNode(node))
    .nodeCanvasObjectMode(() => (state.labels ? 'after' : undefined))
    .nodeCanvasObject((node, ctx, scale) => {
      if (!state.labels) return;
      ctx.font = `${Math.max(10 / scale, 3)}px "IBM Plex Mono", monospace`;
      ctx.fillStyle = '#a8b0c4';
      ctx.textAlign = 'center';
      ctx.fillText(node.label, node.x, node.y + nodeRadius(node) + 6 / scale);
    });
  // Baked coordinates are layout units, not pixels — fit them to the canvas or
  // the first paint lands at whatever the default zoom happens to show.
  setTimeout(() => graph.zoomToFit(0, 60), 0);
  return graph;
}

function applyLabels(graph) {
  if (typeof SpriteText === 'undefined') return;
  graph.nodeThreeObjectExtend(true).nodeThreeObject((node) => {
    if (!state.labels) return null;
    const sprite = new SpriteText(node.label);
    sprite.color = '#c3cadb';
    // Sized against the ~2.8x-extent camera distance; smaller is unreadable
    // at first paint.
    sprite.textHeight = 7;
    sprite.position.y = nodeRadius(node) + 6;
    return sprite;
  });
}

/* ── triple readout ────────────────────────────────────────────────────── */

const readout = el('readout');
const readoutBody = el('readout-body');

function showTriple(link) {
  if (!link) return resetReadout();
  const source = link.source.curie ?? link.source;
  const target = link.target.curie ?? link.target;
  readout.classList.remove('idle');
  readoutBody.innerHTML =
    `<span class="s">${escapeHtml(source)}</span>  ` +
    `<span class="p">${escapeHtml(link.predicateLabel)}</span>  ` +
    `<span class="o">${escapeHtml(target)}</span> <span class="dot">.</span>`;
}

function showTripleForNode(node) {
  readout.classList.remove('idle');
  readoutBody.innerHTML =
    `<span class="s">${escapeHtml(node.curie)}</span>  ` +
    `<span class="p">a</span>  <span class="o">${escapeHtml(node.group)}</span> ` +
    `<span class="dot">.</span>  <span class="dot">— ${node.degree} edges</span>`;
}

function resetReadout() {
  readout.classList.add('idle');
  readoutBody.innerHTML = 'Hover an edge to read its triple<span class="caret"></span>';
}

/* ── detail panel ──────────────────────────────────────────────────────── */

const detail = el('detail');

async function selectNode(node) {
  const iri = typeof node === 'string' ? node : node.id;
  state.selected = iri;
  focusOn(iri);
  const response = await fetch(`/api/node?iri=${encodeURIComponent(iri)}`);
  if (!response.ok) return;
  const data = await response.json();

  el('detail-title').textContent = data.label;
  el('detail-iri').textContent = data.id;
  el('detail-layer').textContent = data.path ? `${data.layer} · ${data.path}` : data.layer;
  el('detail-swatch').style.color = LAYER_COLOR[data.layer] || LAYER_COLOR.external;

  const body = el('detail-body');
  body.replaceChildren();
  if (data.bodyHtml) body.append(section(null, prose(data.bodyHtml)));
  if (data.outgoing.length) body.append(section('Asserts', triples(data.outgoing)));
  if (data.incoming.length) body.append(section('Referenced by', triples(data.incoming, true)));
  detail.dataset.open = 'true';
}

function section(heading, content) {
  const fragment = document.createDocumentFragment();
  if (heading) {
    const h3 = document.createElement('h3');
    h3.textContent = heading;
    fragment.append(h3);
  }
  fragment.append(content);
  return fragment;
}

function prose(html) {
  const div = document.createElement('div');
  div.className = 'prose';
  div.innerHTML = html;
  div.querySelectorAll('a.wl').forEach((anchor) =>
    anchor.addEventListener('click', (event) => {
      event.preventDefault();
      selectNode(anchor.dataset.iri);
    }),
  );
  return div;
}

function triples(rows, reverse = false) {
  const table = document.createElement('table');
  table.className = 'triples';
  rows.forEach((row) => {
    const tr = table.insertRow();
    const predicate = tr.insertCell();
    predicate.className = 'p';
    predicate.textContent = reverse ? `← ${row.predicate}` : row.predicate;
    const object = tr.insertCell();
    object.className = 'o';
    if (row.isIri) {
      const anchor = document.createElement('a');
      anchor.href = '#';
      anchor.textContent = row.value;
      anchor.addEventListener('click', (event) => {
        event.preventDefault();
        selectNode(row.iri);
      });
      object.append(anchor);
    } else {
      object.textContent = row.value;
    }
  });
  return table;
}

function focusOn(iri) {
  const node = state.graph?.graphData().nodes.find((candidate) => candidate.id === iri);
  if (!node) return;
  if (state.mode === '3d') {
    const distance = 90;
    const ratio = 1 + distance / Math.hypot(node.x, node.y, node.z || 1);
    state.graph.cameraPosition(
      { x: node.x * ratio, y: node.y * ratio, z: node.z * ratio },
      node,
      900,
    );
  } else {
    state.graph.centerAt(node.x, node.y, 700).zoom(3.5, 700);
  }
}

el('detail-close').addEventListener('click', () => {
  detail.dataset.open = 'false';
  state.selected = null;
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    detail.dataset.open = 'false';
    el('results').replaceChildren();
  }
  if (event.key === '/' && document.activeElement !== el('search')) {
    event.preventDefault();
    el('search').focus();
  }
});

/* ── search ────────────────────────────────────────────────────────────── */

let searchTimer;
el('search').addEventListener('input', (event) => {
  clearTimeout(searchTimer);
  const query = event.target.value;
  searchTimer = setTimeout(async () => {
    const results = el('results');
    if (!query.trim()) return results.replaceChildren();
    const response = await fetch(`/api/search?q=${encodeURIComponent(query)}`);
    const hits = await response.json();
    results.replaceChildren();
    hits.forEach((hit) => {
      const button = document.createElement('button');
      button.setAttribute('role', 'option');
      button.innerHTML = `<div></div><div class="curie"></div>`;
      button.children[0].textContent = hit.label;
      button.children[1].textContent = hit.curie;
      button.addEventListener('click', () => {
        selectNode(hit.id);
        results.replaceChildren();
      });
      results.append(button);
    });
  }, 140);
});

/* ── controls ──────────────────────────────────────────────────────────── */

function setMode(mode) {
  if (state.mode === mode) return;
  state.mode = mode;
  el('mode-3d').setAttribute('aria-pressed', String(mode === '3d'));
  el('mode-2d').setAttribute('aria-pressed', String(mode === '2d'));
  rebuild();
}

el('mode-3d').addEventListener('click', () => setMode('3d'));
el('mode-2d').addEventListener('click', () => setMode('2d'));

el('toggle-labels').addEventListener('click', (event) => {
  state.labels = !state.labels;
  event.currentTarget.setAttribute('aria-pressed', String(state.labels));
  rebuild();
});

el('reset-view').addEventListener('click', () => {
  state.hiddenLayers.clear();
  state.hiddenPredicates.clear();
  buildFilters();
  rebuild();
  if (state.mode === '3d') state.graph.cameraPosition({ x: 0, y: 0, z: frameDistance(visible()) }, { x: 0, y: 0, z: 0 }, 800);
  else state.graph.zoomToFit(700, 60);
});

/* ── live reload ───────────────────────────────────────────────────────── */

function notify(message) {
  const notice = el('notice');
  notice.textContent = message;
  notice.dataset.show = 'true';
  setTimeout(() => (notice.dataset.show = 'false'), 2600);
}

const events = new EventSource('/api/events');
events.onmessage = async (event) => {
  const payload = JSON.parse(event.data);
  if (payload.type === 'reload') {
    await loadGraph();
    rebuild();
    if (state.selected) selectNode(state.selected);
    notify('Vault changed — graph rebuilt');
  } else if (payload.type === 'error') {
    notify(`Ingest failed: ${payload.detail}`);
  }
};

/* ── utilities ─────────────────────────────────────────────────────────── */

function escapeHtml(value) {
  const div = document.createElement('div');
  div.textContent = value ?? '';
  return div.innerHTML;
}

window.addEventListener('resize', () => {
  state.graph?.width(window.innerWidth).height(window.innerHeight);
});

loadGraph();

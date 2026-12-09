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

// Dimmed, not hidden: the lineage reads against the rest of the graph, and the
// layer hue survives so the shape of what was dimmed stays legible.
const DIM_NODE_ALPHA = 0.1;
const DIM_LINK_COLOR = 'rgba(74, 82, 104, 0.10)';
const DIM_LABEL_OPACITY = 0.18;
const SELECTED_RING = 'rgba(227, 231, 241, 0.92)';
// Ring geometry, as fractions of the ring texture: a hairline just outside the
// sphere, so it marks the node without swallowing it.
const RING_RADIUS = 0.45;
const RING_STROKE = 0.022;
const RING_GAP = 1.28;
const LINK_OPACITY_3D = 0.34;
const LINK_OPACITY_3D_FOCUSED = 0.72;

// The pointer has to settle on a node before the tooltip and readout react, so
// sweeping across the graph does not strobe them.
const HOVER_DELAY_MS = 320;
// Both libraries treat any pointer movement during a press as a camera drag
// and drop the click, so a hand tremor loses the selection. A press that moves
// less than this is a click.
const CLICK_TOLERANCE_PX = 6;
// How far out from the selected node the camera frames when it flies in.
const FOCUS_HOPS = 2;

const state = {
  data: { nodes: [], links: [], meta: {} },
  hiddenLayers: new Set(),
  hiddenPredicates: new Set(),
  predicateColor: new Map(),
  mode: '3d',
  labels: false,
  selected: null,
  // Lineage of the selected node over the visible edges: { nodes: Set<id>, links: Set<link> }.
  highlight: null,
  hoverNode: null,
  labelSprites: new Map(),
  // The node object currently drawn on top (see xray()).
  xrayObj: null,
  ring: null,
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

const baseNodeColor = (node) =>
  state.data.meta.nodeColorBy === 'group'
    ? state.predicateColor.get(node.group) || LAYER_COLOR[node.layer]
    : LAYER_COLOR[node.layer] || LAYER_COLOR.external;

const isDimmed = (node) => Boolean(state.highlight) && !state.highlight.nodes.has(node.id);
const isLinkDimmed = (link) => Boolean(state.highlight) && !state.highlight.links.has(link);

const nodeColor = (node) =>
  isDimmed(node) ? withAlpha(baseNodeColor(node), DIM_NODE_ALPHA) : baseNodeColor(node);

// Volume scales with degree, so a hub reads as a hub without swamping the view.
const nodeVal = (node) => 1 + (node.degree || 0) * 0.6;
// The library's default camera distance scales with node count, but the baked
// extent follows edge length and vault size — frame against the actual extent
// or a small graph starts cropped (or a large one starts lost in the distance).
const frameDistance = (data) =>
  Math.max(90, 2.8 * Math.max(...data.nodes.map((n) => Math.max(Math.abs(n.x), Math.abs(n.y), Math.abs(n.z))), 1));
const nodeRadius = (node) => 2.4 + Math.sqrt(node.degree || 0) * 1.2;
// The libraries' own sphere and disc sizes: cbrt(val) * relSize in 3D,
// sqrt(val) * relSize in 2D. The selection ring has to clear them exactly.
const sphereRadius3D = (node) => Math.cbrt(nodeVal(node)) * 3;
const discRadius2D = (node) => Math.sqrt(nodeVal(node)) * 2;
const linkColor = (link) =>
  isLinkDimmed(link) ? DIM_LINK_COLOR : state.predicateColor.get(link.predicate) || '#4a5268';
const linkWidth3D = (link) => (state.highlight?.links.has(link) ? 1.1 : 0.6);
const linkWidth2D = (link) => (state.highlight?.links.has(link) ? 1.6 : 0.8);

function render() {
  const data = visible();
  if (state.graph) state.graph.graphData(data);
  else state.graph = state.mode === '3d' ? build3D(data) : build2D(data);
  paintSelection();
}

function rebuild() {
  stage.replaceChildren();
  state.graph = null;
  state.ring = null;
  state.xrayObj = null;
  state.labelSprites.clear();
  // A hover timer armed against the old graph would otherwise pop a tooltip
  // for a node the new one never reported hovering.
  hoverNode(null);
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
    // three r148's Lambert material shades per vertex, so the library's
    // default 8 segments shows every facet. Geometry is shared per size, so
    // the cost is triangles, not draw calls — trimmed only for huge vaults.
    .nodeResolution(data.nodes.length > 1500 ? 20 : 32)
    .nodeVal(nodeVal)
    .nodeColor(nodeColor)
    // Opaque, so lit nodes draw in the opaque pass with real depth; only the
    // dimmed ones (colour alpha) are transparent. See frame3D().
    .nodeOpacity(1)
    .linkColor(linkColor)
    .linkOpacity(LINK_OPACITY_3D)
    .linkWidth(linkWidth3D)
    .linkDirectionalArrowLength(3)
    .linkDirectionalArrowRelPos(0.92)
    .linkDirectionalArrowColor(linkColor)
    .onLinkHover(showTriple)
    .onNodeHover(hoverNode)
    // Links only follow a node while the engine ticks, and cooldownTicks(0)
    // stops it after one. Let it run for the length of a drag: every node is
    // pinned, so ticking redraws without moving anything.
    .onNodeDrag(() => graph.cooldownTicks(Infinity))
    .onNodeDragEnd(() => graph.cooldownTicks(0));
  // No onNodeClick: clicks are detected on the stage (see "pointer"), because
  // the library drops any click whose press moved by a single pixel.

  if (state.labels) applyLabels(graph);
  const distance = frameDistance(data);
  graph.cameraPosition({ x: 0, y: 0, z: distance });
  // Depth fade and selection ring. Guarded because both need the THREE global,
  // and the CDN may not have loaded it — the graph is still fully usable.
  if (window.THREE) {
    // Linear, and re-anchored every frame to the distance of whatever the
    // camera is looking at (frame3D): nearer than that stays at full colour,
    // beyond it fades out. Exponential fog from the camera dimmed the whole
    // overview, front included, to ~85%.
    graph.scene().fog = new THREE.Fog(0x0e1018, distance, distance * 2);
    // The library passes pi-scaled intensities and sets `useLegacyLights =
    // false` to cancel the pi — but that switch only exists from three r150.
    // On the pinned r148 intensities apply literally (measured: ambient 0.42*pi
    // rendered amber at 1.29x), so the defaults clip amber to yellow. Literal
    // values summing to 1.0 keep the lit face at the true layer colour and
    // let the far side shade to 0.7, which is what makes a sphere read round.
    graph.lights([
      new THREE.AmbientLight(0xffffff, 0.7),
      new THREE.DirectionalLight(0xffffff, 0.3),
    ]);
    state.ring = selectionRing();
    graph.scene().add(state.ring);
    requestAnimationFrame(() => frame3D(graph));
  }
  return graph;
}

// Fog starts this far in front of the focus and ends this far behind it, as
// multiples of the focus distance.
const FADE_NEAR = 0.85;
const FADE_FAR = 2.1;

/** Per-frame upkeep the library has no hook for. Stops itself when the graph
 *  it was started for is torn down. */
function frame3D(graph) {
  if (state.graph !== graph) return;
  const camera = graph.camera();
  const target = graph.controls()?.target;
  const fog = graph.scene().fog;
  if (fog && target) {
    const focus = camera.position.distanceTo(target);
    fog.near = focus * FADE_NEAR;
    fog.far = focus * FADE_FAR;
  }

  const { nodes, links } = graph.graphData();
  const selectedObj = state.selected
    ? nodes.find((node) => node.id === state.selected)?.__threeObj
    : null;

  // Transparent objects that write depth hide everything drawn after them, so
  // a faint dimmed node could erase a lit edge behind it. Only (near-)opaque
  // materials may write depth; lit nodes are opaque and draw first.
  const settle = (material) => {
    if (!material || material.__xray) return;
    const opaque = material.opacity >= 0.999;
    if (material.transparent === opaque) material.transparent = !opaque;
    const writes = material.opacity > 0.5;
    if (material.depthWrite !== writes) material.depthWrite = writes;
  };
  nodes.forEach((node) => settle(node.__threeObj?.material));
  links.forEach((link) => {
    settle(link.__lineObj?.material);
    settle(link.__arrowObj?.material);
  });

  xray(selectedObj);
  if (state.ring) {
    state.ring.visible = Boolean(selectedObj);
    // Track the object, not the data: a drag moves the object first.
    if (selectedObj) state.ring.position.copy(selectedObj.position);
  }
  requestAnimationFrame(() => frame3D(graph));
}

/** Draw the selected node over everything. A neighbour in a dense cluster can
 *  sit in front of it from any angle; the selection must never be the thing
 *  that disappears. The library only swaps a material whose colour or
 *  opacity differs, so a same-colour clone survives its updates. */
function xray(obj) {
  const previous = state.xrayObj;
  if (previous && previous !== obj) {
    if (previous.material?.__xray) {
      const original = previous.material.__original;
      previous.material.dispose();
      previous.material = original;
    }
    previous.renderOrder = 0;
    state.xrayObj = null;
  }
  if (!obj) return;
  if (!obj.material.__xray) {
    const material = obj.material.clone();
    material.depthTest = false;
    material.transparent = true; // transparent pass draws last, so it lands on top
    material.__xray = true;
    material.__original = obj.material;
    obj.material = material;
  }
  // Above the library's links, which it renders at 10 so they draw over nodes.
  obj.renderOrder = 20;
  state.xrayObj = obj;
}

/** A thin camera-facing ring hugging the sphere. A sprite billboards itself;
 *  nothing has to run per frame. Drawn large so mipmapping keeps it smooth. */
function selectionRing() {
  const size = 256;
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext('2d');
  ctx.lineWidth = size * RING_STROKE;
  ctx.strokeStyle = SELECTED_RING;
  ctx.beginPath();
  ctx.arc(size / 2, size / 2, size * RING_RADIUS, 0, Math.PI * 2);
  ctx.stroke();
  const material = new THREE.SpriteMaterial({
    map: new THREE.CanvasTexture(canvas),
    transparent: true,
    // The ring marks where you are: never fogged, never hidden behind a node.
    fog: false,
    depthTest: false,
  });
  const ring = new THREE.Sprite(material);
  ring.renderOrder = 21;
  ring.visible = false;
  return ring;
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
    .linkColor(linkColor)
    .linkWidth(linkWidth2D)
    .linkDirectionalArrowLength(3)
    .linkDirectionalArrowRelPos(0.92)
    .linkDirectionalArrowColor(linkColor)
    .onLinkHover(showTriple)
    .onNodeHover(hoverNode)
    .nodeCanvasObjectMode(() => 'after')
    .nodeCanvasObject((node, ctx, scale) => {
      if (node.id === state.selected) {
        const radius = discRadius2D(node);
        // Proportional gap, with a floor in screen pixels so it never merges
        // into the disc when zoomed out.
        ctx.lineWidth = 1.1 / scale;
        ctx.strokeStyle = SELECTED_RING;
        ctx.beginPath();
        ctx.arc(node.x, node.y, Math.max(radius * RING_GAP, radius + 1.6 / scale), 0, Math.PI * 2);
        ctx.stroke();
      }
      if (!state.labels) return;
      ctx.font = `${Math.max(10 / scale, 3)}px "IBM Plex Mono", monospace`;
      ctx.fillStyle = isDimmed(node) ? withAlpha('#a8b0c4', DIM_LABEL_OPACITY) : '#a8b0c4';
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
    // Sized against the 28-unit baked edge length: larger and neighbouring
    // labels collide, smaller and they are unreadable at first paint.
    sprite.textHeight = 4.5;
    sprite.position.y = nodeRadius(node) + 4;
    sprite.material.opacity = isDimmed(node) ? DIM_LABEL_OPACITY : 1;
    // Kept so a selection change can dim labels in place instead of making
    // the library rebuild every node object.
    state.labelSprites.set(node.id, sprite);
    return sprite;
  });
}

/* ── selection highlight ───────────────────────────────────────────────── */

const endId = (end) => (typeof end === 'object' ? end.id : end);

/** Everything on a directed path through `iri`: what it reaches by following
 *  edges forward, and what reaches it. Not the undirected component — in a
 *  vault that is usually the whole graph, and dimming nothing says nothing. */
function lineage(iri, links) {
  const forward = new Map();
  const backward = new Map();
  links.forEach((link) => {
    const source = endId(link.source);
    const target = endId(link.target);
    if (!forward.has(source)) forward.set(source, []);
    if (!backward.has(target)) backward.set(target, []);
    forward.get(source).push(target);
    backward.get(target).push(source);
  });
  const walk = (adjacency) => {
    const seen = new Set([iri]);
    const stack = [iri];
    while (stack.length) {
      (adjacency.get(stack.pop()) || []).forEach((next) => {
        if (seen.has(next)) return;
        seen.add(next);
        stack.push(next);
      });
    }
    return seen;
  };
  const downstream = walk(forward);
  const upstream = walk(backward);
  // An edge lies on such a path exactly when its source is downstream or its
  // target is upstream; edges merely between two lit nodes do not.
  return {
    nodes: new Set([...downstream, ...upstream]),
    links: new Set(
      links.filter(
        (link) => downstream.has(endId(link.source)) || upstream.has(endId(link.target)),
      ),
    ),
  };
}

/** Recompute the lineage against the visible graph and repaint. Called after
 *  every selection change and every data swap, because link objects are
 *  re-cloned by `visible()` and a filter can hide the selected node. */
function paintSelection() {
  const graph = state.graph;
  if (!graph) return;
  const { nodes, links } = graph.graphData();
  const selected = state.selected && nodes.find((node) => node.id === state.selected);
  state.highlight = selected ? lineage(selected.id, links) : null;

  graph.nodeColor(nodeColor).linkColor(linkColor).linkDirectionalArrowColor(linkColor);
  if (state.mode === '2d') {
    graph.linkWidth(linkWidth2D);
    return;
  }
  graph
    .linkWidth(linkWidth3D)
    .linkOpacity(state.highlight ? LINK_OPACITY_3D_FOCUSED : LINK_OPACITY_3D);
  state.labelSprites.forEach((sprite, id) => {
    sprite.material.opacity = state.highlight && !state.highlight.nodes.has(id) ? DIM_LABEL_OPACITY : 1;
  });
  // Position and visibility are kept by frame3D, which follows drags.
  if (state.ring && selected) {
    // Sprite size such that the ring's radius is RING_GAP x the sphere's.
    const size = (sphereRadius3D(selected) * RING_GAP) / RING_RADIUS;
    state.ring.scale.set(size, size, 1);
  }
}

function clearSelection() {
  detail.dataset.open = 'false';
  state.selected = null;
  paintSelection();
}

/* ── hover and pointer ─────────────────────────────────────────────────── */

const tip = el('tip');
const pointer = { x: 0, y: 0 };
let hoverTimer;

function hoverNode(node) {
  state.hoverNode = node || null;
  // Set inline: the library only shows a pointer cursor when it owns the
  // click handler, and it no longer does.
  const canvas = stage.querySelector('canvas');
  if (canvas) canvas.style.cursor = node ? 'pointer' : '';
  clearTimeout(hoverTimer);
  hideTip();
  if (!node) return;
  hoverTimer = setTimeout(() => {
    showTip(node);
    showTripleForNode(node);
  }, HOVER_DELAY_MS);
}

function showTip(node) {
  const description = node.description
    ? `<div class="tip-description">${escapeHtml(node.description)}</div>`
    : '';
  tip.innerHTML =
    `<b>${escapeHtml(node.label)}</b><div class="tip-curie">${escapeHtml(node.curie)}</div>${description}`;
  tip.dataset.show = 'true';
  placeTip();
}

function hideTip() {
  tip.dataset.show = 'false';
}

function placeTip() {
  if (tip.dataset.show !== 'true') return;
  const { offsetWidth: width, offsetHeight: height } = tip;
  const left = Math.min(pointer.x + 14, window.innerWidth - width - 8);
  const below = pointer.y + 20 + height < window.innerHeight - 40;
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${below ? pointer.y + 20 : pointer.y - height - 12}px`;
}

let press = null;

// Capture phase on the container: the 3D drag controls and camera controls
// sit on the canvas and must not be able to swallow these.
stage.addEventListener(
  'pointermove',
  (event) => {
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    placeTip();
  },
  true,
);

stage.addEventListener(
  'pointerdown',
  (event) => {
    cancelFlight();
    clearTimeout(hoverTimer);
    hideTip();
    if (event.button !== 0) return;
    // Remember the node now: once the press moves, 3D stops hit-testing and
    // reports hover as null until release.
    press = { x: event.clientX, y: event.clientY, node: state.hoverNode };
  },
  true,
);

stage.addEventListener(
  'pointerup',
  (event) => {
    const start = press;
    press = null;
    if (!start || event.button !== 0) return;
    if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > CLICK_TOLERANCE_PX) return;
    // A tap arrives with no hover beforehand; the libraries hit-test on the
    // next frame, so look again then.
    requestAnimationFrame(() => {
      const node = start.node || state.hoverNode;
      if (node) selectNode(node);
    });
  },
  true,
);

stage.addEventListener('pointerleave', () => {
  clearTimeout(hoverTimer);
  hideTip();
});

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

/** `keepSearch` is for selections that come from the search box itself (and
 *  live reload); any other selection empties it, so a stale query does not sit
 *  above a node it no longer describes. */
async function selectNode(node, { keepSearch = false } = {}) {
  const iri = typeof node === 'string' ? node : node.id;
  state.selected = iri;
  if (!keepSearch) el('search').value = '';
  el('results').replaceChildren();
  paintSelection();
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

/** Node ids within `hops` edges of `iri`, ignoring direction — what you need
 *  in frame to see where a node sits, as opposed to its full lineage. */
function neighbourhood(iri, links, hops) {
  const adjacent = new Map();
  links.forEach((link) => {
    const source = endId(link.source);
    const target = endId(link.target);
    if (!adjacent.has(source)) adjacent.set(source, []);
    if (!adjacent.has(target)) adjacent.set(target, []);
    adjacent.get(source).push(target);
    adjacent.get(target).push(source);
  });
  const seen = new Set([iri]);
  let frontier = [iri];
  for (let hop = 0; hop < hops && frontier.length; hop += 1) {
    frontier = frontier.flatMap((id) => (adjacent.get(id) || []).filter((next) => !seen.has(next)));
    frontier.forEach((id) => seen.add(id));
  }
  return seen;
}

/** The horizontal band of the window the detail panel leaves uncovered. The
 *  camera frames into that band, or the neighbours on the right land under
 *  the panel. Where the panel is (nearly) full-width, frame the whole window. */
function viewBand() {
  const width = window.innerWidth;
  const right = width - detail.offsetWidth;
  return right < width * 0.4 ? { left: 0, right: width } : { left: 0, right };
}

function focusOn(iri) {
  const graph = state.graph;
  const { nodes, links } = graph?.graphData() ?? { nodes: [], links: [] };
  const node = nodes.find((candidate) => candidate.id === iri);
  if (!node) return;

  const near = neighbourhood(iri, links, FOCUS_HOPS);
  const is3D = state.mode === '3d';
  let reach = 0;
  nodes.forEach((other) => {
    if (!near.has(other.id)) return;
    const distance = Math.hypot(other.x - node.x, other.y - node.y, is3D ? other.z - node.z : 0);
    reach = Math.max(reach, distance);
  });

  const height = window.innerHeight;
  const band = viewBand();
  const bandWidth = band.right - band.left;
  // Screen-space offset from the canvas centre to the centre of the band.
  const shift = (band.left + band.right) / 2 - window.innerWidth / 2;

  if (!is3D) {
    // A lone node still deserves a close-up, but not so close it fills the screen.
    const zoom = Math.min(5, Math.max(0.4, Math.min(bandWidth, height) / (2 * Math.max(reach, 12) * 1.15)));
    graph.centerAt(node.x - shift / zoom, node.y, 700).zoom(zoom, 700);
    return;
  }

  const camera = graph.camera();
  const tanV = Math.tan(((camera.fov || 40) * Math.PI) / 360);
  const tanFit = Math.min(tanV, tanV * (bandWidth / height));
  // Distance at which a sphere of radius `reach` just fits the narrower half-angle.
  const distance = Math.max(70, (Math.max(reach, 20) * 1.12) / Math.sin(Math.atan(tanFit)));

  const position = graph.cameraPosition();
  const dir = clearestView(node, nodes, distance, [position.x - node.x, position.y - node.y, position.z - node.z]);

  // Camera right vector = forward × up. Aim at a point beside the node so the
  // node lands in the centre of the band rather than the canvas.
  const up = camera.up || { x: 0, y: 1, z: 0 };
  const forward = dir.map((component) => -component);
  let right = [
    forward[1] * up.z - forward[2] * up.y,
    forward[2] * up.x - forward[0] * up.z,
    forward[0] * up.y - forward[1] * up.x,
  ];
  const rightLength = Math.hypot(...right);
  right = rightLength < 1e-6 ? [0, 0, 0] : right.map((component) => component / rightLength);
  const worldPerPixel = (2 * distance * tanV) / height;
  const target = {
    x: node.x - right[0] * shift * worldPerPixel,
    y: node.y - right[1] * shift * worldPerPixel,
    z: node.z - right[2] * shift * worldPerPixel,
  };
  flyTo([target.x, target.y, target.z], dir, distance);
}

// Candidate view directions: an even spread over the sphere (Fibonacci).
const VIEW_DIRECTIONS = Array.from({ length: 64 }, (_, i) => {
  const z = 1 - (2 * (i + 0.5)) / 64;
  const ring = Math.sqrt(1 - z * z);
  const theta = i * Math.PI * (3 - Math.sqrt(5));
  return [ring * Math.cos(theta), ring * Math.sin(theta), z];
});

/** The direction to view `node` from at `distance` with the fewest nodes in
 *  the way. "Outward from the graph's centre" is the preference — the node
 *  then comes to the front with its neighbours behind it — but inside a
 *  cluster that line often runs straight through a neighbour, so 64 even
 *  directions are scored by what sits between the camera and the node. Ties
 *  go to outward, then to the smallest turn from the current view. */
function clearestView(node, nodes, distance, current) {
  const outward = unit([node.x, node.y, node.z]);
  const now = unit(current) ?? [0, 0, 1];
  const candidates = [...(outward ? [outward] : []), now, ...VIEW_DIRECTIONS];
  const selfRadius = sphereRadius3D(node);
  let best = null;
  let bestScore = Infinity;
  candidates.forEach((dir) => {
    let blocked = 0;
    nodes.forEach((other) => {
      if (other === node) return;
      const v = [other.x - node.x, other.y - node.y, other.z - node.z];
      const along = v[0] * dir[0] + v[1] * dir[1] + v[2] * dir[2];
      if (along <= 0 || along >= distance) return; // behind the node or the camera
      const off = Math.hypot(v[0] - along * dir[0], v[1] - along * dir[1], v[2] - along * dir[2]);
      // The sight-cone onto the node narrows toward the camera.
      const cone = selfRadius * 1.6 * (1 - along / distance);
      // A lit neighbour in the way hides as much as anything; weigh near ones more.
      if (off < sphereRadius3D(other) + cone) blocked += 1 + along / distance;
    });
    const fromOutward = outward ? 1 - (outward[0] * dir[0] + outward[1] * dir[1] + outward[2] * dir[2]) : 0;
    const turn = 1 - (now[0] * dir[0] + now[1] * dir[1] + now[2] * dir[2]);
    const score = blocked * 10 + fromOutward * 0.6 + turn * 0.3;
    if (score < bestScore) {
      bestScore = score;
      best = dir;
    }
  });
  return best;
}

const unit = (vector) => {
  const length = Math.hypot(...vector);
  return length < 1e-9 ? null : vector.map((component) => component / length);
};

/** Spherical interpolation between unit vectors. */
function slerp(from, to, t) {
  const dot = Math.min(1, Math.max(-1, from[0] * to[0] + from[1] * to[1] + from[2] * to[2]));
  const omega = Math.acos(dot);
  if (omega < 1e-4) return to;
  const a = Math.sin((1 - t) * omega) / Math.sin(omega);
  const b = Math.sin(t * omega) / Math.sin(omega);
  return [0, 1, 2].map((i) => a * from[i] + b * to[i]);
}

const easeInOutCubic = (t) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);

let flight = 0;
const cancelFlight = () => {
  flight += 1;
};

/** Orbit the camera to look at `target` from `direction` at `distance`.
 *
 *  The library's own transition tweens the camera position in a straight line,
 *  which cuts through the graph when the node is on the far side. This turns
 *  the view direction about the target instead (slerp), eases the target
 *  across, and scales the distance geometrically so zooming in feels even —
 *  the graph swings round to present the node. Any pointer or wheel input
 *  cancels it, so the user is never fighting the camera. */
function flyTo(target, direction, distance, duration = 1300) {
  const graph = state.graph;
  const controls = graph.controls();
  const from = controls?.target ? [controls.target.x, controls.target.y, controls.target.z] : [0, 0, 0];
  const camera = graph.camera().position;
  const offset = [camera.x - from[0], camera.y - from[1], camera.z - from[2]];
  const startDistance = Math.max(1, Math.hypot(...offset));
  const startDirection = unit(offset) ?? direction;

  // Directly opposite directions have no unique great circle; route through a
  // perpendicular so the swing goes over the top rather than flipping.
  const dot = startDirection.reduce((sum, value, i) => sum + value * direction[i], 0);
  let via = null;
  if (dot < -0.999) {
    const up = graph.camera().up;
    via = unit([up.x, up.y, up.z].map((value, i) => value - dot * startDirection[i])) ?? [0, 1, 0];
  }

  const id = ++flight;
  const start = performance.now();
  const step = (now) => {
    if (id !== flight || !state.graph) return;
    const t = Math.min(1, (now - start) / duration);
    const e = easeInOutCubic(t);
    const facing = via
      ? e < 0.5
        ? slerp(startDirection, via, e * 2)
        : slerp(via, direction, e * 2 - 1)
      : slerp(startDirection, direction, e);
    const radius = startDistance * (distance / startDistance) ** e;
    const centre = from.map((value, i) => value + (target[i] - value) * e);
    graph.cameraPosition(
      { x: centre[0] + facing[0] * radius, y: centre[1] + facing[1] * radius, z: centre[2] + facing[2] * radius },
      { x: centre[0], y: centre[1], z: centre[2] },
    );
    if (t < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

stage.addEventListener('wheel', cancelFlight, { capture: true, passive: true });

el('detail-close').addEventListener('click', clearSelection);

/* The panel's left edge drags. Its stylesheet width is the floor; the ceiling
   leaves enough canvas to still see the graph. Held in a variable, not storage. */
const resizer = el('detail-resize');
const panelMin = () => parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--detail')) || 400;
const panelMax = () => Math.max(panelMin(), window.innerWidth * 0.85);
let panelWidth = null;

function setPanelWidth(width) {
  panelWidth = Math.round(Math.min(panelMax(), Math.max(panelMin(), width)));
  detail.style.width = `${panelWidth}px`;
  resizer.setAttribute('aria-valuenow', String(panelWidth));
}

resizer.addEventListener('pointerdown', (event) => {
  if (event.button !== 0) return;
  event.preventDefault();
  resizer.setPointerCapture(event.pointerId);
  document.body.classList.add('resizing');
});
resizer.addEventListener('pointermove', (event) => {
  if (!resizer.hasPointerCapture(event.pointerId)) return;
  setPanelWidth(window.innerWidth - event.clientX);
});
const endResize = (event) => {
  if (resizer.hasPointerCapture(event.pointerId)) resizer.releasePointerCapture(event.pointerId);
  document.body.classList.remove('resizing');
};
resizer.addEventListener('pointerup', endResize);
resizer.addEventListener('pointercancel', endResize);
resizer.addEventListener('keydown', (event) => {
  const step = event.shiftKey ? 80 : 24;
  const current = panelWidth ?? detail.offsetWidth;
  if (event.key === 'ArrowLeft') setPanelWidth(current + step);
  else if (event.key === 'ArrowRight') setPanelWidth(current - step);
  else return;
  event.preventDefault();
});
window.addEventListener('resize', () => {
  if (panelWidth !== null) setPanelWidth(panelWidth);
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    clearSelection();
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
      button.addEventListener('click', () => selectNode(hit.id, { keepSearch: true }));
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
  cancelFlight();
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
    if (state.selected) selectNode(state.selected, { keepSearch: true });
    notify('Vault changed — graph rebuilt');
  } else if (payload.type === 'error') {
    notify(`Ingest failed: ${payload.detail}`);
  }
};

/* ── utilities ─────────────────────────────────────────────────────────── */

/** '#rrggbb' → 'rgba(…)'. Both libraries honour colour alpha (3D multiplies it
 *  into the material opacity), which is what makes dimming a pure accessor. */
function withAlpha(hex, alpha) {
  const value = parseInt(hex.slice(1), 16);
  return `rgba(${(value >> 16) & 255}, ${(value >> 8) & 255}, ${value & 255}, ${alpha})`;
}

function escapeHtml(value) {
  const div = document.createElement('div');
  div.textContent = value ?? '';
  return div.innerHTML;
}

window.addEventListener('resize', () => {
  state.graph?.width(window.innerWidth).height(window.innerHeight);
});

loadGraph();

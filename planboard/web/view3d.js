'use strict';
/* 세 축에 줄 세운 3D 연결 그림 — 바깥 라이브러리 없이 SVG 로 그린다. h() · pick() 은 app.js 의 것을 쓴다.

   lattice3d({nodes, edges, dims, groups, fills, arrow, st, sel, linking, label, onSelect, redraw})
     nodes   [{id, group, title, sub, hue, shape, fill('full'|'half'|'none'), cats: {기준 이름: 값}}]
     edges   [{a, b, free}]           a 가 먼저, b 가 그것을 기다린다(화살표는 b 쪽)
     dims    {기준 이름: [값의 차례] | null}  세 축에 올릴 수 있는 기준. null 이면 가나다·숫자 차례
     groups  [[묶음 이름, 모양]]       걸러 보는 단추이자 모양 범례
     fills   [채운 것, 반쯤 채운 것, 빈 것]의 뜻 · arrow = 화살표와 점선의 뜻(범례에 적는 글)
     onSelect(id | null, near)   누른 줄과, 누른 자리에 겹쳐 있는 줄들(가까운 것부터)
     st      v3state() 가 만든, 다시 그려도 남는 상태(축 · 돌린 각 · 확대 · 숨긴 묶음)

   줄 세우기: 줄마다 세 기준의 값이 격자의 한 칸을 정한다. 비스듬히 볼 때는 3D 칸 안에서,
   앞·위·옆에서 똑바로 볼 때는 그 면의 2D 칸 안에서 겹치지 않게 다시 편다(돌리는 동안 부드럽게 섞인다).
*/
const V3_SHAPES = {
  circle: 'M1,0A1,1 0 1,1 -1,0A1,1 0 1,1 1,0Z',
  diamond: 'M0,-1.35L1.35,0L0,1.35L-1.35,0Z',
  up: 'M0,-1.3L1.25,.95L-1.25,.95Z',
  down: 'M0,1.3L1.25,-.95L-1.25,-.95Z',
  square: 'M-.95,-.95H.95V.95H-.95Z',
  hex: 'M1.25,0L.62,1.08L-.62,1.08L-1.25,0L-.62,-1.08L.62,-1.08Z',
  penta: 'M0,-1.3L1.24,-.4L.76,1.05L-.76,1.05L-1.24,-.4Z',
  star: 'M0,-1.45L.4,-.47L1.45,-.47L.6,.2L.9,1.25L0,.62L-.9,1.25L-.6,.2L-1.45,-.47L-.4,-.47Z',
};
const V3_VIEWS = [['비스듬히', -0.62, 0.42], ['앞에서(가로×세로)', 0, 0], ['위에서(가로×깊이)', 0, Math.PI / 2], ['옆에서(깊이×세로)', Math.PI / 2, 0]];
const V3_AXIS = ['가로', '세로', '깊이'];
const v3clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const v3cut = (s, n) => s.length > n ? s.slice(0, n - 1) + '…' : s;
const v3wide = s => [...s].reduce((t, ch) => t + (ch.charCodeAt(0) > 0x2E7F ? 11 : 6.3), 0);      // 글자 폭 어림(px, 11px 글씨)

function v3state(ax, more) {
  return Object.assign({ax, yaw: V3_VIEWS[0][1], pitch: V3_VIEWS[0][2], zoom: 1, pan: [0, 0], names: false, lines: true, hide: new Set()}, more || {});
}
function v3symbol(shape, hue, fill, size) {                      // 범례·단추에 넣는 작은 모양
  return h('svg', {width: size, height: size, viewBox: '-1.8 -1.8 3.6 3.6', class: `v3sym h-${hue} fill-${fill}`, 'aria-hidden': 'true'}, h('path', {class: 'm', d: V3_SHAPES[shape] || V3_SHAPES.circle}));
}

function lattice3d(o) {
  const st = o.st, names = Object.keys(o.dims);
  st.ax = st.ax.map((d, i) => names.includes(d) ? d : names[i % names.length]);
  const W = v3clamp(window.innerWidth - 40, 340, 1240), H = v3clamp(Math.round(W * 0.62), 420, 720);
  const nodes = o.nodes.filter(n => !st.hide.has(n.group)), byId = table(nodes.map(n => [n.id, n])), small = W < 620;      // small = 휴대폰: 눈금 이름을 줄이고 그림을 넓게 쓴다
  const edges = o.edges.filter(e => byId[e.a] && byId[e.b]);
  const sel = o.sel && byId[o.sel] ? o.sel : null;

  // ---- 축마다 값의 차례, 줄마다 격자의 칸
  const cats = st.ax.map(dim => {
    const seen = [...new Set(nodes.map(n => n.cats[dim]))], order = o.dims[dim];
    return order ? order.filter(c => seen.includes(c)).concat(seen.filter(c => !order.includes(c)).sort()) : seen.sort();
  });
  const LEN = [1.6, 1, 1.15], unit = cats.map((c, a) => LEN[a] / Math.max(1, c.length));   // 상자 모양은 늘 같게 — 값이 적은 축은 칸이 넓어진다
  const half = cats.map(c => Math.max(0, (c.length - 1) / 2)), lo = half.map((v, a) => -(v + 0.5) * unit[a]), hi = half.map((v, a) => (v + 0.5) * unit[a]);
  const D = Math.hypot(hi[0], hi[1], hi[2]) * 3.4;
  for (const n of nodes) { n.ijk = st.ax.map((dim, a) => cats[a].indexOf(n.cats[dim])); n.off = []; n.gap = []; }

  // ---- 칸 안에서 펴기 — 네 가지 자리: [3D 칸, 앞(가로×세로), 위(가로×깊이), 옆(깊이×세로)]
  const SPAN = 0.84, slot = (i, m) => ((i + 0.5) / m - 0.5) * SPAN;
  const spread = (key, order, ca, ra) => {                       // ca·ra = 그 면에서 칸의 가로·세로가 되는 축(없으면 3D 칸의 세 축)
    const cells = {}, axes = ca === undefined ? [0, 1, 2] : [ca, ra];
    for (const n of nodes) (cells[key(n)] = cells[key(n)] || []).push(n);
    for (const g of Object.values(cells)) {
      if (order) g.sort(order);
      const m = [1, 1, 1];                                       // 축마다 몇 줄로 펼까 — 칸이 넓은 쪽부터 늘린다
      while (axes.reduce((t, a) => t * m[a], 1) < g.length) m[axes.reduce((big, a) => unit[a] / m[a] > unit[big] / m[big] ? a : big, axes[0])]++;
      const room = Math.min(...axes.map(a => SPAN * unit[a] / m[a]));
      g.forEach((n, q) => {
        const off = [0, 0, 0];
        let rest = q;
        for (const a of axes) { off[a] = slot(rest % m[a], m[a]); rest = Math.floor(rest / m[a]); }
        n.off.push(off); n.gap.push(room);
      });
    }
  };
  spread(n => n.ijk.join(), null);
  spread(n => n.ijk[0] + ',' + n.ijk[1], (a, b) => a.ijk[2] - b.ijk[2], 0, 1);
  spread(n => n.ijk[0] + ',' + n.ijk[2], (a, b) => a.ijk[1] - b.ijk[1], 0, 2);
  spread(n => n.ijk[1] + ',' + n.ijk[2], (a, b) => a.ijk[0] - b.ijk[0], 2, 1);

  // ---- 돌리고 비추기. 똑바로 볼수록(flat → 1) 원근을 없애 면이 반듯한 표가 되게 한다
  let scale = 1, mid = [0, 0], persp = 1;
  const rot = p => {
    const cy = Math.cos(st.yaw), sy = Math.sin(st.yaw), cp = Math.cos(st.pitch), sp = Math.sin(st.pitch);
    const x1 = p[0] * cy + p[2] * sy, z1 = -p[0] * sy + p[2] * cy;
    return [x1, p[1] * cp - z1 * sp, p[1] * sp + z1 * cp];
  };
  const cast = p => { const r = rot(p), k = D / (D - r[2] * persp); return [r[0] * k, r[1] * k, r[2], k]; };
  const fit = () => {                                            // 상자의 여덟 모서리가 화면에 다 들어오게
    let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9;
    for (let c = 0; c < 8; c++) {
      const f = cast([c & 1 ? hi[0] : lo[0], c & 2 ? hi[1] : lo[1], c & 4 ? hi[2] : lo[2]]);
      x0 = Math.min(x0, f[0]); x1 = Math.max(x1, f[0]); y0 = Math.min(y0, f[1]); y1 = Math.max(y1, f[1]);
    }
    scale = Math.min((W - Math.min(230, W * 0.34)) / Math.max(0.05, x1 - x0), (H - 136) / Math.max(0.05, y1 - y0));
    mid = [(x0 + x1) / 2, (y0 + y1) / 2];
  };
  const proj = p => { const f = cast(p), s = scale * st.zoom; return [W / 2 + st.pan[0] + (f[0] - mid[0]) * s, H / 2 - 14 + st.pan[1] - (f[1] - mid[1]) * s, f[2], f[3] * s]; };
  const weights = () => {
    const cy = Math.cos(st.yaw), sy = Math.sin(st.yaw), cp = Math.cos(st.pitch), sp = Math.sin(st.pitch);
    const f = t => { const u = v3clamp((Math.abs(t) - 0.93) / 0.065, 0, 1); return u * u * (3 - 2 * u); };
    const w = [0, f(cy * cp), f(sp), f(sy * cp)];
    w[0] = 1 - w[1] - w[2] - w[3];
    return {w, toward: [-sy * cp, sp, cy * cp]};                 // toward = 보는 사람 쪽을 가리키는 방향
  };

  // ---- 그릴 것들
  const svg = h('svg', {viewBox: `0 0 ${W} ${H}`, role: 'group', 'aria-label': o.label, tabindex: 0, ...(o.linking ? {class: 'linking'} : {})},
    h('defs', {}, h('marker', {id: 'v3arrow', viewBox: '0 0 8 8', refX: 7, refY: 4, markerWidth: 7, markerHeight: 7, orient: 'auto', markerUnits: 'userSpaceOnUse'}, h('path', {class: 'arrow', d: 'M0,0.8L8,4L0,7.2Z'})),
      h('marker', {id: 'v3arrowHot', viewBox: '0 0 8 8', refX: 7, refY: 4, markerWidth: 9, markerHeight: 9, orient: 'auto', markerUnits: 'userSpaceOnUse'}, h('path', {class: 'arrow hot', d: 'M0,0.8L8,4L0,7.2Z'}))));
  const gGrid = h('g', {}), gTick = h('g', {}), gEdge = h('g', {}), gNode = h('g', {}), gLab = h('g', {});
  svg.append(gGrid, gTick, gEdge, gNode, gLab);
  const ctr = (a, i) => (a === 1 ? -1 : 1) * (i - half[a]) * unit[a], bnd = (a, i) => (a === 1 ? -1 : 1) * (i - 0.5 - half[a]) * unit[a];
  const grid = [];                                               // 뒤쪽 세 면의 칸 금: 면(w) 위에서 d 쪽으로 뻗고, t 축의 칸 경계마다 하나
  for (let w = 0; w < 3; w++) for (const d of [0, 1, 2].filter(x => x !== w)) {
    const t = 3 - w - d;
    for (let i = 0; i <= cats[t].length; i++) grid.push({w, d, t, i, el: gGrid.appendChild(h('line', {class: 'grid' + (i === 0 || i === cats[t].length ? ' rim' : '')}))});
  }
  const ticks = cats.map(list => list.map(c => gTick.appendChild(h('text', {class: 'tick'}, h('title', {}, String(c)), v3cut(String(c), small ? 8 : 16)))));
  const tickWide = cats.map(list => Math.max(0, ...list.map(c => v3wide(v3cut(String(c), small ? 8 : 16)))));
  const heads = st.ax.map((dim, a) => gTick.appendChild(h('text', {class: 'axis'}, `${V3_AXIS[a]} · ${dim}`)));
  const edgeEls = edges.map(e => gEdge.appendChild(h('line', {class: 'e' + (e.free ? ' free' : '')})));
  const near = new Set();
  if (sel) for (const e of edges) { if (e.a === sel) near.add(e.b); if (e.b === sel) near.add(e.a); }
  for (const n of nodes) {
    n.hit = h('path', {class: 'hit', d: V3_SHAPES.circle});
    n.el = h('g', {class: `n3 h-${n.hue} fill-${n.fill}` + (n.id === sel ? ' sel' : sel && !near.has(n.id) ? ' dim' : ''), tabindex: 0, role: 'button', 'data-id': n.id, 'aria-label': `${n.title} — ${n.sub}`},
      n.hit, h('path', {class: 'ring', d: V3_SHAPES.circle, transform: 'scale(2.1)'}), h('path', {class: 'm', d: V3_SHAPES[n.shape] || V3_SHAPES.circle}));
    n.lab = gLab.appendChild(h('text', {class: 'lab'}, v3cut(n.title, 22)));
    n.labW = v3wide(v3cut(n.title, 22)) * 1.05 + 4;
  }
  const tip = h('div', {class: 'tip', 'aria-hidden': 'true'}), hid = h('span', {class: 'small muted'});
  const viewBtns = [];
  let hover = null, raf = 0, stacked = '';
  const put = (el, attrs) => { for (const k in attrs) el.setAttribute(k, typeof attrs[k] === 'number' ? attrs[k].toFixed(1) : attrs[k]); };

  const draw = () => {
    const {w, toward} = weights();
    persp = w[0];
    for (const n of nodes) {
      n.p = [0, 1, 2].map(a => (n.ijk[a] - half[a] + w[0] * n.off[0][a] + w[1] * n.off[1][a] + w[2] * n.off[2][a] + w[3] * n.off[3][a]) * unit[a]);
      n.p[1] = -n.p[1];                                           // 첫 값이 위로 오게
      n.room = w[0] * n.gap[0] + w[1] * n.gap[1] + w[2] * n.gap[2] + w[3] * n.gap[3];
    }
    fit();
    // 칸 금 — 보는 쪽에서 먼 세 면에 그린다
    const wall = [0, 1, 2].map(a => toward[a] >= 0 ? lo[a] : hi[a]);
    for (const g of grid) {
      const a = [0, 0, 0], b = [0, 0, 0];
      a[g.w] = b[g.w] = wall[g.w]; a[g.t] = b[g.t] = bnd(g.t, g.i); a[g.d] = lo[g.d]; b[g.d] = hi[g.d];
      const p = proj(a), q = proj(b);
      put(g.el, {x1: p[0], y1: p[1], x2: q[0], y2: q[1]});
    }
    // 눈금 이름 — 축마다 네 모서리 가운데 가장 바깥에 보이는 모서리에 붙인다
    const c0 = proj([0, 0, 0]), fixed = [];
    for (let a = 0; a < 3; a++) {
      const [b, c] = [0, 1, 2].filter(x => x !== a);
      let best = null;
      for (const sb of [lo[b], hi[b]]) for (const sc of [lo[c], hi[c]]) {
        const m = [0, 0, 0]; m[b] = sb; m[c] = sc;
        const s = proj(m), dx = s[0] - c0[0], dy = s[1] - c0[1];
        const score = Math.hypot(dx, dy) + (a === 0 ? 0.6 * dy : a === 1 ? -0.6 * dx : 0.4 * dy + 0.2 * dx);
        if (!best || score > best.score + 0.01) best = {score, sb, sc, dx, dy};
      }
      const len = Math.hypot(best.dx, best.dy) || 1, u = [best.dx / len, best.dy / len];
      const at = v => { const p = [0, 0, 0]; p[a] = v; p[b] = best.sb; p[c] = best.sc; return proj(p); };
      const e0 = at(a === 1 ? hi[a] : lo[a]), e1 = at(a === 1 ? lo[a] : hi[a]), n = cats[a].length;   // e0 = 첫 값 쪽 끝
      const ex = Math.abs(e1[0] - e0[0]) / n, ey = Math.abs(e1[1] - e0[1]) / n, long = Math.hypot(e1[0] - e0[0], e1[1] - e0[1]);
      const anchor = u[0] < -0.4 ? 'end' : u[0] > 0.4 ? 'start' : 'middle', down = u[1] > 0.4 ? 8 : u[1] < -0.4 ? -4 : 0;
      const every = ey >= 12.5 ? 1 : Math.ceil((tickWide[a] + 8) / Math.max(ex, 0.01));
      ticks[a].forEach((el, i) => {
        const s = at(ctr(a, i)), x = s[0] + u[0] * 12, y = s[1] + u[1] * 12 + 4 + down, shown = !(long < 24 || (every > 1 && (every >= n || i % every)));
        put(el, {x, y, 'text-anchor': anchor, display: shown ? 'inline' : 'none'});
        if (shown) { const wd = v3wide(el.lastChild.data), x0 = anchor === 'start' ? x : anchor === 'end' ? x - wd : x - wd / 2; fixed.push([x0, y - 11, x0 + wd, y + 3]); }
      });
      if (long < 24) put(heads[a], {x: e0[0] + u[0] * 16, y: e0[1] + u[1] * 16 + 4 + down, 'text-anchor': anchor});
      else if (Math.abs(e1[1] - e0[1]) <= 2 * Math.abs(e1[0] - e0[0])) { const s = at(0), far = anchor === 'middle' ? 36 : 48; put(heads[a], {x: s[0] + u[0] * far, y: s[1] + u[1] * far + 4 + down, 'text-anchor': anchor}); }
      else { const top = e0[1] <= e1[1] ? e0 : e1, other = top === e0 ? e1 : e0, k = 14 / long;
        put(heads[a], {x: top[0] + u[0] * 12 + (top[0] - other[0]) * k, y: top[1] + u[1] * 12 + (top[1] - other[1]) * k - 2, 'text-anchor': anchor}); }
      const wide = v3wide(heads[a].textContent) * 1.12 + 6, x = Number(heads[a].getAttribute('x')), [left, right] = anchor === 'end' ? [wide, 0] : anchor === 'start' ? [0, wide] : [wide / 2, wide / 2];
      put(heads[a], {x: v3clamp(x, left + 4, Math.max(left + 4, W - right - 4))});            // 좁은 화면에서도 축 이름이 잘리지 않게
    }
    let zmin = 1e9, zmax = -1e9;
    const ref = scale * st.zoom, size = v3clamp(Math.min(...nodes.map(n => n.room), 1) * ref * 0.42, 3.4, 7.5);   // 가장 빽빽한 칸에 맞춘 한 가지 크기
    for (const n of nodes) { n.s = proj(n.p); n.r = v3clamp(size * n.s[3] / ref, 2.4, 9); zmin = Math.min(zmin, n.s[2]); zmax = Math.max(zmax, n.s[2]); }
    edges.forEach((e, i) => {
      const a = byId[e.a].s, b = byId[e.b].s, len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1, back = Math.min(0.9, (byId[e.b].r * 1.35 + 2) / len), hot = sel && (e.a === sel || e.b === sel);
      edgeEls[i].setAttribute('class', 'e' + (e.free ? ' free' : '') + (hot ? ' hot' : sel ? ' dim' : ''));
      put(edgeEls[i], {x1: a[0], y1: a[1], x2: b[0] - (b[0] - a[0]) * back, y2: b[1] - (b[1] - a[1]) * back, 'marker-end': `url(#${hot ? 'v3arrowHot' : 'v3arrow'})`, display: st.lines || hot ? 'inline' : 'none'});
    });
    const order = [...nodes].sort((a, b) => a.s[2] - b.s[2]), sig = order.map(n => n.id).join();
    for (const n of order) {                                      // 먼 것은 조금 옅게(똑바로 볼 때는 같게)
      n.el.setAttribute('transform', `translate(${n.s[0].toFixed(1)},${n.s[1].toFixed(1)}) scale(${n.r.toFixed(2)})`);
      n.el.setAttribute('opacity', (1 - 0.42 * persp * (zmax - n.s[2]) / Math.max(0.001, zmax - zmin)).toFixed(2));
      n.hit.setAttribute('transform', `scale(${Math.max(1.7, 7 / n.r).toFixed(2)})`);
    }
    if (sig !== stacked) {                                        // 먼 것부터 얹는다(차례가 바뀔 때만). 옮겨 얹으면 초점이 풀리니 돌려놓는다(화살표 키로 계속 돌리게)
      stacked = sig; const held = document.activeElement;
      for (const n of order) gNode.append(n.el);
      if (held && held !== document.activeElement && gNode.contains(held)) held.focus({preventScroll: true});
    }
    // 이름 — 고른 줄 · 가리킨 줄 · 이웃 차례로, 서로와 모양을 가리지 않는 자리에 놓는다. 놓을 데가 없으면 숨긴다
    const named = n => st.names || n.id === sel || near.has(n.id) || n.id === hover, first = n => n.id === sel ? 0 : n.id === hover ? 1 : near.has(n.id) ? 2 : 3;
    const taken = fixed.concat(nodes.filter(named).map(n => [n.s[0] - n.r * 1.4, n.s[1] - n.r * 1.4, n.s[0] + n.r * 1.4, n.s[1] + n.r * 1.4, n.id]));
    let out = 0;
    for (const n of [...nodes].sort((a, b) => first(a) - first(b) || a.s[1] - b.s[1])) {
      if (!named(n)) { n.lab.setAttribute('display', 'none'); continue; }
      const g = n.r * 1.5 + 3, tries = [[g, 4, 'start'], [-g, 4, 'end'], [g, -8, 'start'], [g, 16, 'start'], [-g, -8, 'end'], [-g, 16, 'end'], [0, -n.r * 1.5 - 5, 'middle'], [0, n.r * 1.5 + 14, 'middle']];
      let spot = null;
      for (const [dx, dy, anchor] of tries) {
        const x = n.s[0] + dx, y = n.s[1] + dy, x0 = anchor === 'start' ? x : anchor === 'end' ? x - n.labW : x - n.labW / 2, box = [x0, y - 11, x0 + n.labW, y + 3];
        if (box[0] < 2 || box[2] > W - 2 || box[1] < 2 || box[3] > H - 2) continue;
        if (taken.every(b => b[4] === n.id || box[2] < b[0] || box[0] > b[2] || box[3] < b[1] || box[1] > b[3])) { spot = {x, y, anchor, box}; break; }
      }
      if (!spot && first(n) < 2) spot = {x: n.s[0] + g, y: n.s[1] + 4, anchor: 'start', box: [n.s[0] + g, n.s[1] - 7, n.s[0] + g + n.labW, n.s[1] + 7]};
      if (spot) { taken.push(spot.box); put(n.lab, {x: spot.x, y: spot.y, 'text-anchor': spot.anchor, display: 'inline'}); } else { n.lab.setAttribute('display', 'none'); out++; }
    }
    hid.textContent = out ? `자리가 없어 숨긴 이름 ${out}개 — 확대하거나 돌리면 나온다` : st.names ? '' : '이름은 고른 줄과 그 이웃만 보인다';
    viewBtns.forEach((b, i) => b.setAttribute('aria-pressed', Math.abs(Math.sin((st.yaw - V3_VIEWS[i][1]) / 2)) < 0.004 && Math.abs(st.pitch - V3_VIEWS[i][2]) < 0.008 ? 'true' : 'false'));
  };
  const soon = fn => { let ran = false; const run = () => { if (!ran) { ran = true; fn(); } }; requestAnimationFrame(run); setTimeout(run, 60); return 1; };   // 화면이 가려져 있어도 멈추지 않게
  const later = () => { if (!raf) raf = soon(() => { raf = 0; draw(); }); };
  const turnTo = (yaw, pitch) => {                                // 가까운 쪽으로 부드럽게 돌아간다
    const y0 = st.yaw, p0 = st.pitch, z0 = st.zoom, pan0 = st.pan.slice(), t0 = Date.now();
    const dy = ((yaw - y0 + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches || document.visibilityState !== 'visible';
    const step = () => {
      const t = still ? 1 : Math.min(1, (Date.now() - t0) / 420), e = t * t * (3 - 2 * t);
      Object.assign(st, {yaw: t < 1 ? y0 + dy * e : yaw, pitch: p0 + (pitch - p0) * e, zoom: z0 + (1 - z0) * e, pan: [pan0[0] * (1 - e), pan0[1] * (1 - e)]});
      draw();
      if (t < 1 && svg.isConnected) soon(step);
    };
    step();
  };

  // ---- 손짓: 끌면 돈다 · Shift+끌기 = 옮기기 · Ctrl+휠 = 확대 · 두 손가락 = 확대·옮기기 · 누르면 고른다
  let drag = null, pinch = null;
  const fingers = new Map();
  const apart = () => { const [a, b] = [...fingers.values()]; return {gap: Math.max(1, Math.hypot(a[0] - b[0], a[1] - b[1])), mid: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]}; };
  const nearBy = e => {                                           // 누른 자리에 겹쳐 있는 줄들
    const r = svg.getBoundingClientRect(), k = W / Math.max(1, r.width), x = (e.clientX - r.left) * k, y = (e.clientY - r.top) * k, wide = e.pointerType === 'touch' ? 13 : 5;
    return nodes.map(n => [Math.hypot(n.s[0] - x, n.s[1] - y), n]).filter(([d, n]) => d <= Math.max(n.r * 1.35, wide)).sort((a, b) => a[0] - b[0]).map(([, n]) => n.id);
  };
  const nodeOf = e => { const g = e.target && e.target.closest ? e.target.closest('.n3') : null; return g ? g.dataset.id : null; };
  const point = id => { if (id === hover) return; hover = id; tip.textContent = id && byId[id] ? `${byId[id].title} — ${byId[id].sub}` : ''; later(); };
  svg.addEventListener('pointerdown', e => { if (e.button) return; fingers.set(e.pointerId, [e.clientX, e.clientY]); if (fingers.size > 1) { drag = null; pinch = fingers.size === 2 ? apart() : null; svg.setPointerCapture(e.pointerId); return; } drag = {x: e.clientX, y: e.clientY, id: nodeOf(e), moved: false, pan: e.shiftKey}; svg.setPointerCapture(e.pointerId); });
  svg.addEventListener('pointermove', e => {
    if (fingers.has(e.pointerId)) fingers.set(e.pointerId, [e.clientX, e.clientY]);
    if (pinch) {
      const now = apart();
      st.zoom = v3clamp(st.zoom * now.gap / pinch.gap, 0.5, 8); st.pan[0] += now.mid[0] - pinch.mid[0]; st.pan[1] += now.mid[1] - pinch.mid[1];
      pinch = now;
      return later();
    }
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true; drag.x = e.clientX; drag.y = e.clientY; svg.classList.add('drag');
    if (drag.pan) { st.pan[0] += dx; st.pan[1] += dy; } else { st.yaw += dx * 0.008; st.pitch = v3clamp(st.pitch + dy * 0.008, -Math.PI / 2, Math.PI / 2); }
    later();
  });
  const drop = e => {
    const d = drag;
    fingers.delete(e.pointerId); pinch = null; drag = null; svg.classList.remove('drag');
    if (!d || d.moved || e.type !== 'pointerup') return;
    const near = nearBy(e);
    o.onSelect(d.id || near[0] || null, near);
  };
  svg.addEventListener('pointerup', drop);
  svg.addEventListener('pointercancel', drop);
  svg.addEventListener('wheel', e => { if (!e.ctrlKey) return; e.preventDefault(); st.zoom = v3clamp(st.zoom * (e.deltaY < 0 ? 1.12 : 0.89), 0.5, 8); later(); }, {passive: false});
  svg.addEventListener('keydown', e => {
    const id = nodeOf(e), turn = {ArrowLeft: [-0.12, 0], ArrowRight: [0.12, 0], ArrowUp: [0, -0.12], ArrowDown: [0, 0.12]}[e.key];
    if (id && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); o.onSelect(id); }
    else if (turn) { e.preventDefault(); st.yaw += turn[0]; st.pitch = v3clamp(st.pitch + turn[1], -Math.PI / 2, Math.PI / 2); later(); }
    else if (e.key === '+' || e.key === '=' || e.key === '-') { st.zoom = v3clamp(st.zoom * (e.key === '-' ? 0.89 : 1.12), 0.5, 8); later(); }
  });
  gNode.addEventListener('pointerover', e => point(nodeOf(e)));
  gNode.addEventListener('pointerout', () => point(null));
  gNode.addEventListener('focusin', e => point(nodeOf(e)));
  gNode.addEventListener('focusout', () => point(null));

  // ---- 위의 단추들
  const axis = (i, name) => h('label', {class: 'row small muted', style: 'gap:4px;margin:0'}, name, pick(names.map(d => [d, d]), st.ax[i], v => { st.ax[i] = v; o.redraw(); }));
  const zoom = f => () => { st.zoom = v3clamp(st.zoom * f, 0.5, 8); draw(); };
  const check = (key, text) => h('label', {class: 'chip'}, h('input', {type: 'checkbox', checked: st[key], onchange: e => { st[key] = e.target.checked; draw(); }}), text);
  V3_VIEWS.forEach(([t, yaw, pitch]) => viewBtns.push(h('button', {class: 'btn sm', onclick: () => turnTo(yaw, pitch)}, t)));
  const controls = h('div', {class: 'row', style: 'margin-bottom:6px'}, axis(0, V3_AXIS[0]), axis(1, V3_AXIS[1]), axis(2, V3_AXIS[2]), viewBtns,
    h('button', {class: 'btn sm', 'aria-label': '확대', onclick: zoom(1.25)}, '＋'), h('button', {class: 'btn sm', 'aria-label': '축소', onclick: zoom(0.8)}, '－'),
    check('names', '이름 모두 보기'), check('lines', '연결선 모두 보기'), hid);
  const filters = h('div', {class: 'row', style: 'margin-bottom:6px'}, o.groups.map(([g, shape]) => h('button', {class: 'chip', 'aria-pressed': st.hide.has(g) ? 'false' : 'true', title: '눌러서 보이기·숨기기',
    onclick: () => { if (st.hide.has(g)) st.hide.delete(g); else st.hide.add(g); o.redraw(); }}, v3symbol(shape, '함께', 'full', 13), g, h('span', {class: 'num'}, o.nodes.filter(n => n.group === g).length))));
  draw();
  const key = (shape, hue, fill, text) => h('span', {class: 'row', style: 'gap:3px'}, v3symbol(shape, hue, fill, 12), text);
  return h('div', {}, controls, filters, nodes.length ? h('div', {class: 'v3'}, svg, tip) : h('p', {class: 'muted'}, '보일 것이 없다. 위의 단추로 종류를 켠다.'),
    h('div', {class: 'row small muted', style: 'margin-top:6px'}, '색 = 갈래', ['가상설계', '가상검정', 'MBSE'].map(t => key('circle', t, 'full', t)), key('circle', '함께', 'full', '함께·여러 갈래'),
      '· 채움', key('circle', '함께', 'full', o.fills[0]), key('circle', '함께', 'half', o.fills[1]), key('circle', '함께', 'none', o.fills[2]), '· ' + o.arrow),
    h('div', {class: 'small muted'}, '끌면 돈다 · Shift+끌기 = 옮기기 · Ctrl+휠이나 ＋/－ = 확대(휴대폰은 두 손가락) · 줄을 누르면 고르고, 고른 줄을 한 번 더 누르면 열린다 · 겹친 줄은 그림 아래에 이름이 나온다 · 화살표 키로도 돈다'));
}

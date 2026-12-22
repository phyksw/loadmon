'use strict';
/* AX 계획 작업판 화면. 자료는 모두 textContent 로만 넣는다(글이 코드로 돌지 않게). */
const S = {st: null, idx: {}, tab: 'plan', kind: '갖출 것', q: '', focus: null, open: null, drafts: [], lost: [], via: '글', pulse: '', closed: false, cardKind: ''};
const SVG = new Set(['svg', 'g', 'rect', 'path', 'text', 'title', 'line', 'circle', 'defs', 'marker']);
const $ = (s, el = document) => el.querySelector(s);
const many = x => Array.isArray(x) ? x : (x === '' || x == null ? [] : [x]);

function h(tag, attrs, ...kids) {
  const el = SVG.has(tag) ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value' && !SVG.has(tag)) el.value = v;
    else if (k === 'checked' || k === 'disabled' || k === 'readOnly') el[k] = !!v;
    else el.setAttribute(k, v === true ? 'true' : v);
  }
  for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}
function pick(options, value, onchange, blank) {
  const cur = value == null ? '' : String(value), known = !cur || options.some(([v]) => String(v) === cur);   // 목록에 없는 값이 적혀 있으면 그대로 둔다(저장할 때 사라지지 않게)
  const el = h('select', {onchange: onchange ? e => onchange(e.target.value) : null}, blank ? h('option', {value: ''}, '(고르기)') : null, options.map(([v, t]) => h('option', {value: v}, t)),
    known ? null : h('option', {value: cur}, `${cur} (목록에 없음)`));
  el.value = cur;
  return el;
}
async function api(path, body, raw) {
  const opt = body === undefined && !raw ? {} : {method: 'POST', headers: {'X-Planboard': '1', 'Content-Type': raw ? raw.type : 'application/json'}, body: raw ? raw.blob : JSON.stringify(body)};
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({'틀림': '응답을 읽지 못했다'}));
  if (!r.ok) throw new Error(j['틀림'] || ('오류 ' + r.status));
  return j;
}
let toastTimer = null;
function toast(text, bad) {
  const el = $('#toast');
  el.textContent = text; el.className = 'show' + (bad ? ' bad' : '');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { el.className = ''; }, bad ? 7000 : 3500);
}

/* ---------- 자료 ---------- */
const D = () => S.st['자료'];
const ALL_KINDS = ['갖출 것', '이을 곳', '칸', '마일스톤', '작업', '정할 것', '자리', '이번 2주', '더한 것', '담당', '문서', '이음'];
function rowsOf(kind) {
  const d = D();
  if (kind === '이을 곳') return d['이을 것']['선'];
  if (kind === '칸') return d['이을 것']['칸'];
  if (kind === '담당') return Object.entries(d['담당']).map(([k, v]) => ({...v, '번호': '담당/' + k, '줄임말': k}));
  if (kind === '문서') return [{...d['문서'], '번호': '문서'}];
  return d[kind] || [];
}
function buildIndex() { S.idx = {}; for (const kind of ALL_KINDS) for (const r of rowsOf(kind)) if (r['번호']) S.idx[r['번호']] = {kind, row: r}; }
const nameOf = (kind, row) => kind === '이음' ? `${row['앞']} → ${row['뒤']}` : String(row[S.st['틀'][kind]['이름 칸']] || '');
const label = no => S.idx[no] ? (nameOf(S.idx[no].kind, S.idx[no].row) || no) : no;
const roleName = k => (D()['담당'][k] || {})['역할'] || k;
const roles = v => many(v).map(roleName).join(', ');
const linksOf = no => ({'앞': S.st['연결'].filter(e => e['뒤'] === no), '뒤': S.st['연결'].filter(e => e['앞'] === no)});
const SCLS = {'준비됨': 's3', '정함': 's3', '이어짐': 's3', '있음': 's3', '쓰는 중': 's3', '진행 중': 's2', '자리만 있음': 's2', '만드는 중': 's2', '시작 전': 's1', '미정': 's1', '구상': 's1'};
const pill = t => t ? h('span', {class: 'pill ' + (SCLS[t] || '')}, t) : null;
const kindWord = k => k === '칸' ? '그림 상자' : k;

async function load(quiet) {
  try {
    S.st = await api('/api/state'); buildIndex();
    S.pulse = pulseKey(S.st);
    renderTop(); renderSay(); renderTabs();
    await renderMain();
  } catch (e) { $('#main').replaceChildren(h('div', {class: 'err'}, '작업판을 읽지 못했다: ' + e.message)); }
}
const pulseKey = st => JSON.stringify([st['순번'], st['제안'].length, st['풀 것'].length, st['문제']]);
async function pulse() {
  try {
    const p = await api('/api/pulse');
    if (S.st && JSON.stringify(p['열쇠']) !== S.pulse) { await load(true); toast('밖에서 바뀐 것이 있어 새로 읽었다'); }
  } catch (e) { /* 서버가 꺼졌으면 조용히 둔다 */ }
}
async function act(fn, errEl, reopen) {
  try {
    const out = await fn();
    const lines = out['글'] || (out['바뀐 것'] || []).map(c => c['무엇']);
    toast(lines.length ? lines.slice(0, 4).join('\n') + (lines.length > 4 ? `\n… 밖에 ${lines.length - 4}개` : '') : '바뀐 것이 없다');
    if (errEl) errEl.replaceChildren();
    if (!reopen) closeDrawer();
    await load(true);
    if (reopen) { if (S.idx[reopen]) await openItem(reopen); else closeDrawer(); }
    return out;
  } catch (e) { if (errEl) errEl.replaceChildren(h('div', {class: 'err'}, e.message)); else toast(e.message, true); }
}

/* ---------- 맨 위 · 말로 고치기 ---------- */
function renderTop() {
  const o = S.st['한눈'], sg = o['열린 제안'];
  $('#top').replaceChildren(...[
    h('h1', {}, 'AX 계획 작업판'), h('span', {class: 'muted small'}, `오늘 ${o['오늘']} · ${o['제목']}`),
    h('div', {class: 'chips'},
      h('button', {class: 'chip', onclick: () => go('sug')}, `열린 제안 ${sg['막힘·늦음'] + sg['확인할 것'] + sg['손볼 것']}`, sg['막힘·늦음'] ? h('span', {class: 'pill late'}, `막힘·늦음 ${sg['막힘·늦음']}`) : null),
      h('button', {class: 'chip', onclick: async () => { await go('sug'); const at = document.getElementById('notes'); if (at) at.scrollIntoView({block: 'start'}); }}, `풀 것 ${o['풀 것']}`),
      h('button', {class: 'chip', onclick: rebuild}, o['현황판이 오래됨'] ? '현황판·요청서 다시 만들기(자료보다 오래됨)' : '현황판·요청서 다시 만들기'),
      h('button', {class: 'chip', onclick: showHandoff}, '코딩 세션에 넘길 글')),
    S.st['연습'] ? h('div', {class: 'practice'}, '연습용 사본 — 여기서 고친 것은 진짜 계획 자료에 들어가지 않는다. 진짜로 쓰려면 --practice 없이 연다.') : null,
    S.st['문제'] ? h('div', {class: 'warn'}, '계획 자료 파일이 틀려서, 마지막으로 맞았던 내용을 보여 주고 있다. 파일을 바로잡기 전에는 고칠 수 없다.\n' + S.st['문제']) : null].filter(Boolean));
}
async function rebuild() {
  try { const r = await api('/api/rebuild', {}); toast(`현황판과 요청서 초안 ${r['요청서']}개를 다시 만들었다` + (r['손으로 고쳐 그대로 둔 것'].length ? `\n손으로 고친 ${r['손으로 고쳐 그대로 둔 것'].length}개는 그대로 뒀다` : '')); await load(true); }
  catch (e) { toast(e.message, true); }
}
async function showHandoff() {
  try {
    const r = await api('/api/handoff');
    openDrawer('코딩 세션에 넘길 글', h('p', {class: 'muted small'}, '코딩 에이전트(Claude Code 등)에게 붙여 주거나, MCP 가 이어져 있으면 plan_handoff 로 읽게 한다.'),
      h('button', {class: 'btn', onclick: () => navigator.clipboard.writeText(r['글']).then(() => toast('복사했다'), () => toast('복사하지 못했다', true))}, '복사'), h('pre', {}, r['글']));
  } catch (e) { toast(e.message, true); }
}
function renderSay() {
  if (!S.ta) {
    S.ta = h('textarea', {'aria-label': '말로 고치기', placeholder: '말로 고치기 — 예: 해석 PC 1대 요청했다 / 1차 점검을 1월 5일로 / 해석 PC 1대와 코일 문제 작업을 이어줘 / 메모: 다음 주 반입 경로 회의 / 새 작업 추가: 벤치 실측 계획, 1월 5일부터 1월 20일까지, 측정 담당'});
    S.sayMsg = h('span', {class: 'muted small'});
    S.recBtn = h('button', {class: 'btn', onclick: toggleRec}, '녹음');
    S.fileIn = h('input', {type: 'file', accept: 'audio/*', hidden: true, onchange: e => { if (e.target.files[0]) sendAudio(e.target.files[0]); e.target.value = ''; }});
    S.fileBtn = h('button', {class: 'btn', onclick: () => S.fileIn.click()}, '녹음 파일');
    S.draftBox = h('div', {class: 'col', style: 'margin-top:8px'});
    $('#say').append(S.ta, h('div', {class: 'row', style: 'margin-top:6px'}, h('button', {class: 'btn pri', onclick: readText}, '읽기'), S.recBtn, S.fileBtn, S.fileIn, S.sayMsg), S.draftBox);
  }
  const v = S.st['받아쓰기'];
  S.recBtn.disabled = S.fileBtn.disabled = !v['됨'];
  S.recBtn.title = S.fileBtn.title = v['됨'] ? '' : v['까닭'];
  if (!S.rec && !S.busy) S.sayMsg.textContent = v['됨'] ? '녹음한 말은 이 PC 안에서만 글로 바뀐다 · 글 칸에서 Win+H(윈도우 받아쓰기)도 된다' : v['까닭'];
  renderDrafts();
}
async function readText() {
  const text = S.ta.value.trim();
  if (!text) return;
  try {
    const r = await api('/api/read', {'글': text});
    S.drafts = r['초안']; S.lost = r['못 읽은 것']; S.via = S.viaNext || '글';
    renderDrafts();
    if (!S.drafts.length && !S.lost.length) toast('읽을 말이 없다');
  } catch (e) { toast(e.message, true); }
}
async function retry(i) {
  const d = S.drafts[i];
  try { const r = await api('/api/apply', {'일': d['일'], '해 보기': true}); d['바뀔 것'] = r['글']; delete d['안 됨']; }
  catch (e) { d['안 됨'] = e.message; delete d['바뀔 것']; }
  renderDrafts();
}
function filled(op) {
  const spec = S.st['틀'][op['종류']], nameKey = spec ? spec['이름 칸'] : '';
  return Object.entries(op['칸'] || {}).filter(([k, v]) => k !== nameKey && !(v === '' || v == null || (Array.isArray(v) && !v.length)))
    .map(([k, v]) => `${k} ${['누가', '누구에게', '맡은 이'].includes(k) ? roles(v) : many(v).join(', ')}`).join(' · ');
}
function renderDrafts() {
  const box = S.draftBox;
  box.replaceChildren();
  S.drafts.forEach((d, i) => {
    const adds = d['일'][0]['일'] === '더함' && d['일'].length === 1;
    box.append(h('div', {class: 'card draft' + (d['안 됨'] ? ' bad' : '')},
      h('div', {class: 'small muted'}, '“' + d['말'] + '”'),
      (d['바뀔 것'] || []).map(t => h('div', {class: 'chg'}, t)),
      d['일'].filter(o => o['일'] === '더함').map(o => filled(o)).filter(Boolean).map(t => h('div', {class: 'small muted'}, t)),
      d['바뀔 것'] && !d['바뀔 것'].length ? h('div', {class: 'chg muted'}, '이미 그렇게 되어 있다(바뀌는 것 없음)') : null,
      d['안 됨'] ? h('div', {class: 'err'}, d['안 됨']) : null,
      (d['알림'] || []).map(t => h('div', {class: 'note'}, t)),
      Object.entries(d['후보'] || {}).map(([no, list]) => h('div', {class: 'small muted', style: 'margin-top:4px'}, '가리킨 줄 ',
        pick(list.map(a => [a['번호'], `${a['이름']} (${a['종류']} ${a['번호']})`]), no, v => {
          d['일'] = JSON.parse(JSON.stringify(d['일']).split(JSON.stringify(no)).join(JSON.stringify(v)));
          d['후보'] = Object.fromEntries(Object.entries(d['후보']).map(([k, l]) => [k === no ? v : k, l]));
          retry(i);
        }))),
      h('div', {class: 'row', style: 'margin-top:6px'},
        h('button', {class: 'btn pri sm', disabled: !!d['안 됨'] || !(d['바뀔 것'] || []).length, onclick: () => doDraft(i)}, '하기'),
        adds ? h('button', {class: 'btn sm', onclick: () => openAdd(d['일'][0]['종류'], d['일'][0]['칸'])}, '칸을 채워서 더하기') : null,
        h('button', {class: 'btn sm', onclick: () => { S.drafts.splice(i, 1); renderDrafts(); }}, '버리기'))));
  });
  if (S.lost.length) box.append(h('div', {class: 'card'},
    h('div', {class: 'small muted'}, '규칙으로 못 읽은 말 — 풀 것에 넣어 두면 코딩 에이전트가 읽고 제안으로 돌려준다'),
    S.lost.map((t, i) => h('div', {class: 'row', style: 'margin-top:4px'}, h('span', {class: 'grow'}, t),
      h('button', {class: 'btn sm', onclick: async () => { try { await api('/api/note/add', {'글': t, '어디서': S.via}); S.lost.splice(i, 1); toast('풀 것에 넣었다'); await load(true); } catch (e) { toast(e.message, true); } }}, '풀 것에 넣기'),
      h('button', {class: 'btn sm', onclick: () => { S.lost.splice(i, 1); renderDrafts(); }}, '버리기')))));
}
async function doDraft(i) {
  const d = S.drafts[i];
  try {
    const r = await api('/api/apply', {'일': d['일'], '어디서': S.via, '까닭': d['말']});
    S.drafts.splice(i, 1);
    if (!S.drafts.length && !S.lost.length) { S.ta.value = ''; S.viaNext = null; }
    toast(r['글'].join('\n') || '바뀐 것이 없다');
    await load(true);
  } catch (e) { d['안 됨'] = e.message; renderDrafts(); }
}
async function toggleRec() {
  if (S.rec) { S.rec.stop(); return; }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio: true});
    const chunks = [], rec = new MediaRecorder(stream);
    rec.ondataavailable = e => chunks.push(e.data);
    rec.onstop = () => { stream.getTracks().forEach(t => t.stop()); S.rec = null; S.recBtn.textContent = '녹음'; sendAudio(new Blob(chunks, {type: rec.mimeType || 'audio/webm'})); };
    rec.start(); S.rec = rec; S.recBtn.textContent = '■ 멈추고 받아쓰기'; S.sayMsg.textContent = '녹음 중…';
  } catch (e) { toast('마이크를 쓸 수 없다: ' + e.message, true); }
}
async function sendAudio(blob) {
  S.busy = true; S.sayMsg.textContent = '받아쓰는 중… (이 PC 안에서만 — 처음에는 모델을 켜느라 조금 더 걸린다)';
  try {
    const {id} = await api('/api/voice', undefined, {type: (blob.type || 'audio/webm').split(';')[0], blob});
    for (let n = 0; n < 300; n++) {
      await new Promise(r => setTimeout(r, 1000));
      const j = await api('/api/voice?id=' + id);
      if (j['상태'] === '끝남') {
        S.ta.value = (S.ta.value.trim() ? S.ta.value.trim() + '\n' : '') + j['글']; S.viaNext = '음성';
        S.sayMsg.textContent = j['글'] ? `받아썼다(${j['초']}초 분량, ${j['걸린 초']}초 걸림) — 틀린 낱말을 고친 뒤 '읽기'를 누른다` : '말소리를 찾지 못했다';
        S.busy = false; return;
      }
      if (j['상태'] !== '받아쓰는 중') throw new Error(j['까닭'] || '받아쓰지 못했다');
    }
    throw new Error('받아쓰기가 너무 오래 걸린다');
  } catch (e) { S.busy = false; S.sayMsg.textContent = ''; toast(e.message, true); }
}

/* ---------- 탭 ---------- */
const TABS = [['plan', '계획'], ['graph', '연결'], ['chg', '바뀐 것'], ['sug', '제안'], ['arch', '아카이브'], ['act', '활동']];
function renderTabs() {
  $('#tabs').replaceChildren(...TABS.map(([k, t]) => h('button', {'aria-selected': S.tab === k ? 'true' : 'false', onclick: () => go(k)}, t,
    k === 'sug' && S.st['제안'].length ? h('span', {class: 'n'}, S.st['제안'].length) : null)));
}
async function go(tab) { S.tab = tab; renderTabs(); await renderMain(); }
async function renderMain() {
  const main = $('#main');
  try {
    const view = await ({plan: planTab, graph: graphTab, chg: changesTab, sug: sugTab, arch: archTab, act: actTab}[S.tab])();
    const had = main.contains(document.activeElement) ? document.activeElement.getAttribute('aria-label') : null;
    main.replaceChildren(...[view].flat(Infinity).filter(Boolean));
    if (had) { const again = [...main.querySelectorAll('[aria-label]')].find(e => e.getAttribute('aria-label') === had); if (again) again.focus(); }
  } catch (e) { main.replaceChildren(h('div', {class: 'err'}, e.message)); }
}

/* ---------- 계획 ---------- */
const PLAN_KINDS = ['갖출 것', '이을 곳', '마일스톤', '작업', '정할 것', '이번 2주', '자리', '더한 것', '담당', '칸'];
function planTab() {
  const list = h('div', {class: 'list'}), count = h('span', {class: 'muted small'});
  const fill = () => {
    const q = S.q.trim().toLowerCase(), rows = rowsOf(S.kind).filter(r => !q || JSON.stringify(r).toLowerCase().includes(q));
    let group = null;
    list.replaceChildren();
    for (const r of rows) {
      if (S.kind === '갖출 것' && r['묶음'] !== group) { group = r['묶음']; list.append(h('div', {class: 'grp'}, group)); }
      list.append(rowView(S.kind, r));
    }
    if (!rows.length) list.append(h('p', {class: 'muted'}, S.kind === '더한 것' ? '아직 더한 것이 없다. 메모·agent·도구처럼 틀에 없는 것을 여기에 더하고 다른 줄과 잇는다.' : '맞는 줄이 없다'));
    count.textContent = `${rows.length}줄`;
  };
  fill();
  return [
    h('div', {class: 'row'}, PLAN_KINDS.map(k => h('button', {class: 'chip', 'aria-pressed': S.kind === k ? 'true' : 'false', onclick: () => { S.kind = k; renderMain(); }}, kindWord(k), h('span', {class: 'muted num'}, rowsOf(k).length))),
      h('button', {class: 'chip', onclick: () => openItem('문서')}, '문서 글')),
    h('div', {class: 'row', style: 'margin:10px 0'}, h('input', {type: 'search', placeholder: '찾기', 'aria-label': '찾기', value: S.q, oninput: e => { S.q = e.target.value; fill(); }}),
      h('button', {class: 'btn pri', onclick: () => openAdd(S.kind)}, `+ ${kindWord(S.kind)} 더하기`), count),
    list];
}
function rowView(kind, r) {
  const no = r['번호'], L = linksOf(no), flag = S.st['깃발'][no];
  const sub = ({
    '갖출 것': () => `${roles(r['누구에게'])}${r['필요한 날'] ? ' · 필요 ' + r['필요한 날'] : ''}`,
    '이을 곳': () => `${label(r['앞'])} → ${label(r['뒤'])}${r['목표일'] ? ' · 목표 ' + r['목표일'] : ''}`,
    '마일스톤': () => `${r['날짜']} · ${r['종류']}`,
    '작업': () => `${r['시작']} ~ ${r['끝']} · ${roles(r['누가'])}`,
    '정할 것': () => `${roles(r['누가'])}${r['언제까지'] ? ' · ' + r['언제까지'] + '까지' : ''}`,
    '이번 2주': () => `${r['언제']} · ${roles(r['누가'])}`,
    '자리': () => r['둘 수 있는 자료'] || '',
    '더한 것': () => `${r['종류'] || ''}${r['날짜'] ? ' · ' + r['날짜'] : ''}`,
    '담당': () => `${r['줄임말']} · ${r['이름'] || '(이름 빈칸)'} · ${r['소속'] || '(소속 빈칸)'}`,
    '칸': () => `${r['갈래']} · 왼쪽부터 ${r['열']} · 위에서 ${r['행']}`})[kind]();
  return h('button', {class: 'item' + (S.open === no ? ' on' : ''), onclick: () => openItem(no)},
    h('span', {class: 'row'}, many(r['갈래']).map(t => h('span', {class: 'dot t-' + t, title: t})), pill(r['상태'])),
    h('span', {}, h('div', {class: 'name'}, nameOf(kind, r)), h('div', {class: 'sub'}, sub)),
    h('span', {class: 'right'}, flag ? h('span', {class: 'pill ' + (flag[0] >= 2 ? 'late' : 'soon')}, flag[1]) : null,
      L['앞'].length ? h('span', {class: 'pill plain', title: '이 줄이 기다리는 것'}, `← ${L['앞'].length}`) : null,
      L['뒤'].length ? h('span', {class: 'pill plain', title: '이 줄을 기다리는 것'}, `→ ${L['뒤'].length}`) : null,
      h('span', {class: 'muted small num'}, no)));
}

/* ---------- 옆 칸(자세히 · 고치기 · 잇기) ---------- */
function openDrawer(title, ...kids) {
  const el = $('#drawer');
  el.replaceChildren(h('div', {class: 'row'}, h('h2', {class: 'grow'}, title), h('button', {class: 'btn', onclick: () => { closeDrawer(); renderMain(); }}, '닫기')), ...kids.flat(Infinity).filter(Boolean));
  el.hidden = false; el.scrollTop = 0;
}
function closeDrawer() { $('#drawer').hidden = true; S.open = null; }
function field(f, value) {
  const shape = f['꼴'];
  let el, get;
  if (shape === '긴글') { el = h('textarea', {value: value || ''}); get = () => el.value; }
  else if (shape === '고름') { el = pick(f['고를 것'].map(o => [o, o]), value, null, true); get = () => el.value; }
  else if (shape === '여럿' || shape === '담당') {
    const opts = shape === '담당' ? Object.keys(D()['담당']).map(k => [k, roleName(k)]) : f['고를 것'].map(o => [o, o]), cur = new Set(many(value));
    el = h('div', {class: 'checks'}, opts.map(([v, t]) => h('label', {class: 'chip'}, h('input', {type: 'checkbox', checked: cur.has(v), 'data-v': v}), t)));
    get = () => [...el.querySelectorAll('input:checked')].map(c => c.dataset.v);
  }
  else if (shape === '칸') { el = pick(rowsOf('칸').map(b => [b['번호'], `${b['이름']} (${b['번호']})`]), value, null, true); get = () => el.value; }
  else if (shape === '수') { el = h('input', {type: 'number', step: 'any', value: value == null ? '' : value}); get = () => el.value === '' ? '' : Number(el.value); }
  else if (shape === '표') { el = h('textarea', {value: JSON.stringify(value || [], null, 1)}); get = () => JSON.parse(el.value || '[]'); }
  else {
    const hint = shape === '날' ? '2027-01-15 또는 달만 2027-01' : shape === '달' ? '2027-01' : (f['고를 것'] || []).length ? f['고를 것'].join(' · ') + ' …' : '';
    el = h('input', {type: 'text', value: value == null ? '' : value, placeholder: hint}); get = () => el.value;
  }
  return {el, get, shape};
}
const same = (v, was, shape) => ['여럿', '담당', '표'].includes(shape) ? JSON.stringify(shape === '표' ? v : many(v)) === JSON.stringify(shape === '표' ? (was || []) : many(was)) : String(v == null ? '' : v) === String(was == null ? '' : was);
function formFor(kind, row) {
  const spec = S.st['틀'][kind], fields = {}, el = h('div', {});
  const known = new Set(spec['칸'].map(f => f['열쇠']).concat(['번호', '필요', '딸린 것', '줄임말']));
  const named = (x, name) => { x.el.setAttribute('aria-label', name); if (x.el.tagName === 'DIV') x.el.setAttribute('role', 'group'); return x; };
  for (const f of spec['칸']) { const x = named(field(f, row[f['열쇠']]), f['이름']); fields[f['열쇠']] = {...x, was: row[f['열쇠']]}; el.append(h('label', {class: f['꼭'] ? 'need' : ''}, f['이름']), x.el); }
  for (const k of Object.keys(row)) if (!known.has(k) && typeof row[k] !== 'object') { const x = named(field({'꼴': '글'}, row[k]), k); fields[k] = {...x, was: row[k]}; el.append(h('label', {}, k + ' (더한 칸)'), x.el); }
  const nk = h('input', {type: 'text', 'aria-label': '새 칸 이름', placeholder: '새 칸 이름(틀에 없는 칸도 둘 수 있다)'}), nv = h('input', {type: 'text', 'aria-label': '새 칸 값', placeholder: '값'});
  if (kind !== '문서' && kind !== '담당') el.append(h('label', {}, '칸 더하기'), h('div', {class: 'row'}, nk, nv));
  const read = all => {
    const out = {};
    for (const [k, f] of Object.entries(fields)) { const v = f.get(); if (all ? !(v === '' || (Array.isArray(v) && !v.length)) : !same(v, f.was, f.shape)) out[k] = v; }
    if (nk.value.trim()) out[nk.value.trim()] = nv.value;
    return out;
  };
  return {el, read};
}
async function openItem(no) {
  const it = S.idx[no];
  if (!it) return toast('그 줄이 지금은 없다', true);
  S.open = no;
  let extra = null;
  if (it.kind !== '문서') { try { extra = await api('/api/item?id=' + encodeURIComponent(no)); } catch (e) { toast(e.message, true); } }
  const {kind, row} = it, form = formFor(kind, row), err = h('div', {}), L = linksOf(no), C = S.st['상수'];
  const save = () => {
    let changed;
    try { changed = form.read(false); } catch (e) { return err.replaceChildren(h('div', {class: 'err'}, '표 칸의 JSON 이 틀렸다')); }
    if (!Object.keys(changed).length) return toast('바뀐 칸이 없다');
    act(() => api('/api/apply', {'일': [{'일': '고침', '번호': no, '칸': changed}]}), err, no);
  };
  const linkRow = (e, other) => h('div', {class: 'row', style: 'margin-top:4px'},
    h('button', {class: 'chip', onclick: () => openItem(other)}, label(other), h('span', {class: 'muted small'}, `${(S.idx[other] || {}).kind || ''} ${other}`)),
    h('span', {class: 'via'}, e['어디'] === '이음' ? (e['뜻'] || '관련') : e['어디'] === '필요' ? '기다림' : '딸린 것'),
    h('button', {class: 'btn sm', onclick: () => act(() => api('/api/apply', {'일': [e['번호'] ? {'일': '끊음', '번호': e['번호']} : {'일': '끊음', '앞': e['앞'], '뒤': e['뒤'], '어디': e['어디']}]}), err, no)}, '끊기'));
  const q = h('input', {type: 'search', placeholder: '이을 줄 찾기(이름·번호)', 'aria-label': '이을 줄 찾기'}), found = h('div', {class: 'list'});
  const dir = pick([['in', '고른 줄이 먼저 → 이 줄이 기다린다'], ['out', '이 줄이 먼저 → 고른 줄이 기다린다']], C['기다림']['뒤'].includes(kind) ? 'in' : 'out');
  const mean = h('input', {type: 'text', placeholder: '뜻 — 비우면 기다림, 적으면 자유 이음(관련 · 참고 · 메모 …)'});
  const join = n => act(() => api('/api/apply', {'일': [dir.value === 'out' ? {'일': '이음', '앞': no, '뒤': n, '뜻': mean.value.trim()} : {'일': '이음', '앞': n, '뒤': no, '뜻': mean.value.trim()}]}), err, no);
  q.oninput = () => {
    const t = q.value.trim().toLowerCase();
    found.replaceChildren();
    if (!t) return;
    Object.entries(S.idx).filter(([n, x]) => n !== no && !['문서', '이음'].includes(x.kind) && (n + ' ' + nameOf(x.kind, x.row)).toLowerCase().includes(t)).slice(0, 8)
      .forEach(([n, x]) => found.append(h('button', {class: 'item', onclick: () => join(n)}, h('span', {class: 'pill plain'}, kindWord(x.kind)), h('span', {class: 'name'}, nameOf(x.kind, x.row)), h('span', {class: 'muted small'}, n))));
  };
  const others = Object.keys(D()['담당']).filter(k => '담당/' + k !== no);
  const instead = pick(others.map(k => [k, roleName(k)]), '', null, true), withLines = h('input', {type: 'checkbox'});
  const del = h('button', {class: 'btn danger', onclick: () => {
    if (del.dataset.sure !== '1') { del.dataset.sure = '1'; del.textContent = '정말 지우기(되돌릴 수 있다)'; return; }
    act(() => api('/api/apply', {'일': [{'일': '지움', '번호': no, '대신': instead.value || undefined, '함께': withLines.checked}]}), err, null);
  }}, '지우기');
  const hit = extra ? extra['닿는 곳'] : null;
  openDrawer(`${kindWord(kind)} · ${nameOf(kind, row) || no}`,
    h('div', {class: 'row muted small'}, no, pill(row['상태']), kind !== '문서' && kind !== '담당' && kind !== '칸' ? h('button', {class: 'btn sm', onclick: () => { S.focus = no; closeDrawer(); go('graph'); }}, '연결 그림에서 보기') : null),
    form.el, err, h('div', {class: 'row', style: 'margin-top:10px'}, h('button', {class: 'btn pri', onclick: save}, '고친 것 저장')),
    kind === '문서' || kind === '담당' || kind === '칸' ? null : [
      h('h3', {style: 'margin-top:16px'}, `먼저 있어야 하는 것 ${L['앞'].length}`), L['앞'].map(e => linkRow(e, e['앞'])),
      h('h3', {style: 'margin-top:12px'}, `이 줄을 기다리는 것 ${L['뒤'].length}`), L['뒤'].map(e => linkRow(e, e['뒤'])),
      h('h3', {style: 'margin-top:12px'}, '잇기'), h('div', {class: 'col'}, q, h('div', {class: 'row'}, dir), mean, found)],
    hit && hit['닿는 곳'].length ? [h('h3', {style: 'margin-top:16px'}, '이 줄이 바뀌면 닿는 곳'),
      h('div', {class: 'row'}, Object.entries(hit['종류별 수']).map(([k, n]) => h('span', {class: 'pill plain'}, `${k} ${n}`)),
        hit['요청서를 다시 볼 역할'].map(r => h('span', {class: 'pill soon'}, `요청서: ${r['역할']}`))),
      h('div', {class: 'small muted'}, hit['닿는 곳'].slice(0, 6).map(r => `${r['종류']} '${r['이름']}'`).join(' · '))] : null,
    extra && extra['지난 일'].length ? [h('h3', {style: 'margin-top:16px'}, '지난 일'), extra['지난 일'].map(r => h('div', {class: 'small', style: 'margin-top:4px'},
      h('span', {class: 'muted'}, `${String(r['때']).slice(0, 16).replace('T', ' ')} · ${r['누가']} · ${r['어디서']}`), r['글'].map(t => h('div', {class: 'chg'}, t))))] : null,
    kind === '문서' ? null : h('div', {class: 'row', style: 'margin-top:20px'}, del,
      kind === '담당' ? h('span', {class: 'small muted'}, '쓰는 곳이 있으면 대신 맡을 담당 ', instead) : null,
      kind === '칸' ? h('label', {class: 'small muted', style: 'display:inline-flex;gap:4px;margin:0'}, withLines, '닿은 선도 함께') : null));
}
function openAdd(kind, preset) {
  const form = formFor(kind, preset || {}), err = h('div', {}), key = h('input', {type: 'text', placeholder: '줄임말(예: 구매)'});
  const save = () => {
    let values;
    try { values = form.read(true); } catch (e) { return err.replaceChildren(h('div', {class: 'err'}, '표 칸의 JSON 이 틀렸다')); }
    act(() => api('/api/apply', {'일': [{'일': '더함', '종류': kind, '칸': values, '열쇠': kind === '담당' ? key.value.trim() : undefined}]}), err, null)
      .then(out => { if (out && out['새 번호'] && out['새 번호'][0]) { S.kind = kind; renderMain().then(() => openItem(out['새 번호'][0])); } });
  };
  openDrawer(`${kindWord(kind)} 더하기`, h('p', {class: 'muted small'}, '* 표시는 꼭 있어야 하는 칸. 글로 된 칸은 비워 두면 “아직 적지 않음”으로 들어가고, 제안에서 채우라고 알려 준다.'),
    kind === '담당' ? [h('label', {class: 'need'}, '줄임말'), key] : null, form.el, err, h('div', {class: 'row', style: 'margin-top:10px'}, h('button', {class: 'btn pri', onclick: save}, '더하기')));
}

/* ---------- 연결 그림 ---------- */
const TRACK_VAR = {'가상설계': '--dsn', '가상검정': '--chk', 'MBSE': '--mbs', '함께': '--all'};
function drawLayers(layers, edges, onClick, heads) {
  const W = 196, H = 44, GX = 64, GY = 10, top = heads ? 24 : 6, pos = {};
  const rows = Math.max(1, ...layers.map(l => l.length)), width = layers.length * (W + GX) - GX + 12, height = top + rows * (H + GY) + 6;
  const svg = h('svg', {width, height, viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': '연결 그림'});
  layers.forEach((layer, c) => layer.forEach((n, r) => { pos[n.id] = {x: 6 + c * (W + GX), y: top + r * (H + GY)}; }));
  for (const e of edges) {
    const a = pos[e.a], b = pos[e.b];
    if (!a || !b) continue;
    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, bend = Math.max(24, (x2 - x1) / 2);
    svg.append(h('path', {class: 'edge' + (e.free ? ' free' : '') + (e.hot ? ' hot' : ''), d: `M${x1} ${y1} C${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}`}, e.label ? h('title', {}, e.label) : null));
  }
  if (heads) heads.forEach((t, c) => t && svg.append(h('text', {class: 'sub', x: 6 + c * (W + GX), y: 14}, t)));
  layers.forEach(layer => layer.forEach(n => {
    const p = pos[n.id], cut = (s, k) => s.length > k ? s.slice(0, k - 1) + '…' : s;
    svg.append(h('g', {class: 'node' + (n.on ? ' on' : ''), tabindex: n.more ? null : 0, onclick: () => !n.more && onClick(n.id), onkeydown: e => { if (e.key === 'Enter' && !n.more) onClick(n.id); }},
      h('title', {}, n.tip || n.title), h('rect', {x: p.x, y: p.y, width: W, height: H, rx: 8, 'stroke-dasharray': n.ghost ? '4 3' : null}),
      n.more ? null : h('rect', {x: p.x, y: p.y, width: 5, height: H, rx: 2, style: `fill:var(${TRACK_VAR[n.track] || '--all'});stroke:none`}),
      h('text', {x: p.x + 12, y: p.y + 18}, cut(n.title, 15)), h('text', {class: 'sub', x: p.x + 12, y: p.y + 34}, cut(n.sub || '', 22))));
  }));
  return h('div', {class: 'graph'}, svg);
}
const KIND_SHAPE = {'갖출 것': 'circle', '이을 곳': 'diamond', '마일스톤': 'up', '작업': 'square', '정할 것': 'hex', '이번 2주': 'down', '자리': 'penta', '더한 것': 'star'};
const MAIN_DATE = {'갖출 것': '필요한 날', '이을 곳': '목표일', '마일스톤': '날짜', '작업': '시작', '정할 것': '언제까지', '이번 2주': '언제', '더한 것': '날짜'};
const DONE = ['준비됨', '정함', '이어짐'], DOING = ['진행 중', '자리만 있음'];
const hueOf = tracks => tracks.length === 1 && TRACK_VAR[tracks[0]] ? tracks[0] : '함께';
const fillOf = status => DONE.includes(status) ? 'full' : DOING.includes(status) ? 'half' : 'none';
const trackCat = tracks => tracks.length === 1 ? tracks[0] : tracks.length ? '여러 갈래' : '갈래 없음';
const TRACK_ORDER = ['가상설계', '가상검정', 'MBSE', '함께', '여러 갈래', '갈래 없음', '계획의 줄'];
function waitDepth(pairs) {                                       // 줄마다 앞에 몇 겹을 기다리나
  const pre = {}, depth = {};
  for (const [a, b] of pairs) (pre[b] = pre[b] || []).push(a);
  const dep = n => depth[n] !== undefined ? depth[n] : (depth[n] = 0, depth[n] = 1 + Math.max(-1, ...(pre[n] || []).map(dep)));
  return dep;
}
function planLattice() {
  const kinds = Object.keys(KIND_SHAPE), nodes = [], dep = waitDepth(S.st['연결'].filter(e => S.idx[e['앞']] && S.idx[e['뒤']]).map(e => [e['앞'], e['뒤']]));
  for (const kind of kinds) for (const r of rowsOf(kind)) {
    const tr = many(r['갈래']), date = String(r[MAIN_DATE[kind]] || ''), who = many(r['누구에게'] || r['누가'])[0];
    nodes.push({id: r['번호'], group: kindWord(kind), title: nameOf(kind, r) || r['번호'], sub: `${kindWord(kind)} ${r['번호']}${r['상태'] ? ' · ' + r['상태'] : ''}${date ? ' · ' + date : ''}`,
      hue: hueOf(tr), shape: KIND_SHAPE[kind], fill: fillOf(r['상태']),
      cats: {'때': /^\d{4}-\d{2}/.test(date) ? date.slice(2, 7) : '날짜 없음', '갈래': trackCat(tr), '종류': kindWord(kind), '상태': r['상태'] || '상태 없음',
        '맡은 쪽': who ? roleName(who) : '맡은 쪽 없음', '묶음': r['묶음'] || kindWord(kind), '기다림 겹': dep(r['번호'])}});
  }
  const deep = [...new Set(nodes.map(n => n.cats['기다림 겹']))].sort((a, b) => a - b).map(d => `${d}겹`);
  for (const n of nodes) n.cats['기다림 겹'] = `${n.cats['기다림 겹']}겹`;
  return {nodes, edges: S.st['연결'].map(e => ({a: e['앞'], b: e['뒤'], free: e['어디'] === '이음'})), groups: kinds.map(k => [kindWord(k), KIND_SHAPE[k]]),
    dims: {'때': null, '갈래': TRACK_ORDER, '종류': kinds.map(kindWord), '상태': DONE.concat(DOING, ['시작 전', '미정', '모름', '결과 모름', '상태 없음']), '맡은 쪽': null,
      '묶음': S.st['상수']['묶음'].concat(kinds.map(kindWord)), '기다림 겹': deep}, fills: ['갖춰짐', '진행 중', '아직']};
}
function graphTab() {
  const out = {};
  for (const e of S.st['연결']) (out[e['앞']] = out[e['앞']] || []).push(e);
  const reach = no => { const seen = new Set(), q = [no]; while (q.length) for (const e of out[q.pop()] || []) if (!seen.has(e['뒤'])) { seen.add(e['뒤']); q.push(e['뒤']); } return seen.size; };
  const block = Object.entries(S.idx).filter(([, x]) => ['갖출 것', '정할 것', '자리'].includes(x.kind) && !['준비됨', '정함'].includes(x.row['상태']))
    .map(([n]) => [n, reach(n)]).filter(x => x[1]).sort((a, b) => b[1] - a[1]).slice(0, 10);
  if (S.focus && !S.idx[S.focus]) S.focus = null;
  S.v3 = S.v3 || v3state(['때', '갈래', '종류'], {hide: new Set(['이번 2주']), link: null});
  const f = S.focus, v = S.v3, g = planLattice(), err = h('div', {});
  if (v.link && !S.idx[v.link.from]) v.link = null;
  const choose = id => {
    if (v.link && id && id !== v.link.from) {                     // 잇는 중: 누른 줄과 잇는다
      const a = v.link.from, mean = v.link.mean.trim(), op = v.link.dir === 'in' ? {'일': '이음', '앞': id, '뒤': a, '뜻': mean} : {'일': '이음', '앞': a, '뒤': id, '뜻': mean};
      v.link = null; S.focus = a;
      return act(() => api('/api/apply', {'일': [op]}), null, null);
    }
    if (id === null) { if (!v.link && S.focus) { S.focus = null; renderMain(); } return; }
    if (id === S.focus && !v.link) return openItem(id);
    S.focus = id; renderMain();
  };
  const view = lattice3d({...g, st: v, sel: f, label: '세 축에 줄 세운 연결 그림', onSelect: choose, redraw: renderMain, linking: !!v.link, arrow: '화살표 = 기다리는 쪽 · 점선 = 자유 이음'});
  // ---- 고른 줄: 잇기·끊기
  let panel = h('div', {class: 'card', style: 'margin-top:8px'}, h('span', {class: 'muted'}, '그림에서 줄을 누르면 여기에서 잇고 끊는다. 아래 순위의 이름을 눌러도 된다.'));
  if (f) {
    const it = S.idx[f], L = linksOf(f);
    const chip = (e, other) => h('span', {class: 'row', style: 'gap:2px'}, h('button', {class: 'chip', onclick: () => { S.focus = other; renderMain(); }}, v3symbol(KIND_SHAPE[(S.idx[other] || {}).kind] || 'circle', '함께', 'full', 11), label(other)),
      h('button', {class: 'btn sm', title: '이 연결을 끊는다', onclick: () => act(() => api('/api/apply', {'일': [e['번호'] ? {'일': '끊음', '번호': e['번호']} : {'일': '끊음', '앞': e['앞'], '뒤': e['뒤'], '어디': e['어디']}]}), err, null)}, '끊기'));
    const dir = v.link ? pick([['out', '고른 줄이 먼저 → 누를 줄이 기다린다'], ['in', '누를 줄이 먼저 → 고른 줄이 기다린다']], v.link.dir, x => { v.link.dir = x; }) : null;
    const mean = v.link ? h('input', {type: 'text', 'aria-label': '이음의 뜻', value: v.link.mean, placeholder: '뜻 — 비우면 기다림, 적으면 자유 이음(관련·참고 …)', oninput: e => { v.link.mean = e.target.value; }}) : null;
    panel = h('div', {class: 'card', style: 'margin-top:8px'},
      h('div', {class: 'row'}, h('span', {class: 'pill plain'}, kindWord(it.kind)), h('b', {style: 'color:var(--ink)'}, nameOf(it.kind, it.row) || f), h('span', {class: 'muted small num'}, f), pill(it.row['상태']), h('span', {class: 'grow'}),
        h('button', {class: 'btn sm', onclick: () => openItem(f)}, '열어서 고치기'),
        v.link ? h('button', {class: 'btn sm', onclick: () => { v.link = null; renderMain(); }}, '잇기 그만') : h('button', {class: 'btn pri sm', onclick: () => { v.link = {from: f, dir: S.st['상수']['기다림']['뒤'].includes(it.kind) ? 'in' : 'out', mean: ''}; renderMain(); }}, '이 줄에서 잇기')),
      v.link ? h('div', {class: 'note row', style: 'margin-top:6px'}, '이을 줄을 그림에서 누른다 →', dir, mean) : null,
      h('div', {class: 'row', style: 'margin-top:8px;align-items:flex-start'}, h('span', {class: 'small muted', style: 'min-width:150px'}, `먼저 있어야 하는 것 ${L['앞'].length}`), h('div', {class: 'row grow'}, L['앞'].map(e => chip(e, e['앞'])))),
      h('div', {class: 'row', style: 'margin-top:6px;align-items:flex-start'}, h('span', {class: 'small muted', style: 'min-width:150px'}, `이 줄을 기다리는 것 ${L['뒤'].length}`), h('div', {class: 'row grow'}, L['뒤'].map(e => chip(e, e['뒤'])))), err);
  }
  // ---- 고른 줄의 앞뒤를 펼친 그림
  let flat = null;
  if (f) {
    const inn = {}, CAP = 9, layers = [[], [], [f], [], []], seen = new Set([f]), edges = [];
    for (const e of S.st['연결']) (inn[e['뒤']] = inn[e['뒤']] || []).push(e);
    const grow = (from, map, key, col) => { for (const n of from) for (const e of map[n] || []) { const o = e[key]; if (S.idx[o] && !seen.has(o)) { seen.add(o); layers[col].push(o); } } };
    grow([f], inn, '앞', 1); grow(layers[1], inn, '앞', 0); grow([f], out, '뒤', 3); grow(layers[3], out, '뒤', 4);
    const node = no => { const x = S.idx[no], r = x.row, d = r[MAIN_DATE[x.kind]]; return {id: no, title: nameOf(x.kind, r) || no, tip: `${nameOf(x.kind, r)} (${kindWord(x.kind)} ${no})`, track: many(r['갈래'])[0],
      sub: `${kindWord(x.kind)}${r['상태'] ? ' · ' + r['상태'] : ''}${d ? ' · ' + d : ''}`, on: no === f}; };
    const shown = layers.map((l, c) => l.length > CAP ? l.slice(0, CAP - 1).map(node).concat([{id: 'more' + c, title: `밖에 ${l.length - CAP + 1}개`, sub: '고른 줄을 바꾸면 보인다', more: true, ghost: true}]) : l.map(node));
    const vis = new Set(shown.flat().map(n => n.id));
    for (const e of S.st['연결']) if (vis.has(e['앞']) && vis.has(e['뒤'])) edges.push({a: e['앞'], b: e['뒤'], free: e['어디'] === '이음', hot: e['앞'] === f || e['뒤'] === f, label: e['어디'] === '이음' ? (e['뜻'] || '관련') : e['어디'] === '필요' ? '기다림' : '딸린 것'});
    const keep = shown.map((l, c) => l.length || c === 2), heads = ['두 걸음 앞', '먼저 있어야 하는 것', '고른 줄(한 번 더 누르면 열린다)', '이것을 기다리는 것', '두 걸음 뒤'];
    flat = [h('h2', {style: 'margin-top:18px'}, '고른 줄의 앞뒤(펼친 그림)'), h('p', {class: 'muted small'}, '왼쪽 = 먼저 있어야 하는 것, 오른쪽 = 기다리는 것 · 점선 = 자유 이음'),
      drawLayers(shown.filter((l, c) => keep[c]), edges, id => { if (id === f) openItem(id); else { S.focus = id; renderMain(); } }, heads.filter((t, c) => keep[c]))];
  }
  const max = block.length ? block[0][1] : 1;
  return [
    h('h2', {}, '연결 — 세 축에 줄 세운 3D 그림'), h('p', {class: 'muted small'}, '계획의 줄을 세 가지 기준(가로·세로·깊이)에 맞춰 줄 세우고, 그 사이의 연결을 본다. 기준은 바꿀 수 있다. 줄을 고른 뒤 ‘이 줄에서 잇기’를 누르고 다른 줄을 누르면 이어진다.'),
    view, panel,
    h('h2', {style: 'margin-top:18px'}, '가장 많은 일을 막고 있는 것'), h('p', {class: 'muted small'}, '아직 갖추지 못한 것 가운데, 연결을 따라 기다리는 일이 많은 순서. 누르면 위 그림에서 고른다.'),
    h('div', {class: 'card bars'}, block.length ? block.map(([n, c]) => [h('button', {class: 'btn sm', style: 'text-align:left;white-space:normal', onclick: () => { S.focus = n; renderMain(); }}, label(n)),
      h('div', {}, h('div', {class: 'bar', style: `width:${Math.round(100 * c / max)}%`})), h('span', {class: 'small num'}, `${c}곳이 기다림`)]) : h('span', {class: 'muted'}, '막고 있는 것이 없다')),
    flat];
}

/* ---------- 바뀐 것 ---------- */
async function changesTab() {
  const r = await api('/api/changes?limit=80'), err = h('div', {});
  return [h('h2', {}, '바뀐 것'), h('p', {class: 'muted small'}, '화면·글·음성으로 고친 것, 제안을 받아들인 것, 파일을 직접 고친 것(손으로 또는 코딩 에이전트가)이 모두 남는다. 묶음마다 되돌릴 수 있다.'), err,
    r['묶음'].length ? r['묶음'].map(b => h('div', {class: 'card', style: 'margin-top:8px'},
      h('div', {class: 'row'}, h('span', {class: 'num'}, String(b['때']).slice(0, 16).replace('T', ' ')), h('span', {}, b['누가']), h('span', {class: 'via'}, b['어디서']),
        b['되돌려짐'] ? h('span', {class: 'pill plain'}, '되돌려짐') : null, h('span', {class: 'grow'}),
        b['되돌려짐'] ? null : h('button', {class: 'btn sm', onclick: () => act(() => api('/api/undo', {'묶음': b['묶음']}), err, null)}, '되돌리기')),
      b['까닭'] ? h('div', {class: 'small muted'}, b['까닭']) : null, b['글'].map(t => h('div', {class: 'chg'}, t)),
      Object.keys(b['피드백']['닿는 곳']).length || b['피드백']['요청서를 다시 볼 역할'].length ? h('div', {class: 'row small', style: 'margin-top:6px'}, h('span', {class: 'muted'}, '닿는 곳'),
        Object.entries(b['피드백']['닿는 곳']).map(([k, n]) => h('span', {class: 'pill plain'}, `${k} ${n}`)), b['피드백']['요청서를 다시 볼 역할'].map(x => h('span', {class: 'pill soon'}, `요청서: ${x}`))) : null))
      : h('p', {class: 'muted'}, '아직 바뀐 것이 없다')];
}

/* ---------- 제안 · 풀 것 ---------- */
async function sugTab() {
  const items = S.closed ? (await api('/api/suggestions?closed=1'))['제안'] : S.st['제안'], err = h('div', {});
  const peek = (s, box) => async () => {
    if (box.childNodes.length) { box.replaceChildren(); return; }
    try { const r = await api('/api/apply', {'일': s['할 일'], '해 보기': true}), lines = r['글'] || [];
      box.replaceChildren(...(lines.length ? lines.map(t => h('div', {class: 'chg'}, t)) : [h('div', {class: 'chg muted'}, '이미 그렇게 되어 있다(바뀌는 것 없음)')])); }
    catch (e) { box.replaceChildren(h('div', {class: 'err'}, e.message)); }
  };
  const one = s => { const box = h('div', {style: 'margin-top:6px'}); return h('div', {class: 'card', style: 'margin-top:6px'},
    h('div', {class: 'row'}, h('span', {class: 'pill ' + (s['세기'] === 3 ? 'late' : s['세기'] === 2 ? 'soon' : 'plain')}, s['규칙']), h('span', {class: 'via'}, s['낸 곳']),
      s['바뀐 것과 닿음'] ? h('span', {class: 'pill s2'}, '방금 바뀐 것과 닿음') : null, s['상태'] !== '열림' ? h('span', {class: 'pill plain'}, s['상태']) : null),
    h('div', {style: 'margin-top:4px;color:var(--ink)'}, s['글']), s['까닭'] ? h('div', {class: 'small muted'}, s['까닭']) : null,
    h('div', {class: 'row', style: 'margin-top:6px'}, (s['대상'] || []).slice(0, 6).map(n => h('button', {class: 'chip', onclick: () => openItem(n)}, label(n))), (s['대상'] || []).length > 6 ? h('span', {class: 'small muted'}, `밖에 ${s['대상'].length - 6}개`) : null),
    h('div', {class: 'row', style: 'margin-top:8px'},
      s['상태'] === '열림' && s['할 일 이름'] ? h('button', {class: 'btn pri sm', onclick: () => act(() => api('/api/suggest/accept', {'열쇠': s['열쇠']}), err, null)}, s['할 일 이름']) : null,
      s['상태'] === '열림' && (s['할 일'] || []).length ? h('button', {class: 'btn sm', onclick: peek(s, box)}, '바뀔 것 보기') : null,
      s['상태'] === '열림' ? h('button', {class: 'btn sm', onclick: () => act(() => api('/api/suggest/dismiss', {'열쇠': s['열쇠']}), err, null)}, '넘김') : h('button', {class: 'btn sm', onclick: () => act(() => api('/api/suggest/reopen', {'열쇠': s['열쇠']}), err, null)}, '다시 열기')), box); };
  const groups = [[3, '막힘·늦음'], [2, '확인할 것'], [1, '손볼 것']].map(([lv, t]) => [t, items.filter(s => s['세기'] === lv)]).filter(g => g[1].length);
  const notes = S.st['풀 것'];
  return [h('div', {class: 'row'}, h('h2', {class: 'grow'}, `제안 ${items.length}`), h('label', {class: 'chip'}, h('input', {type: 'checkbox', checked: S.closed, onchange: e => { S.closed = e.target.checked; renderMain(); }}), '넘긴 것·받아들인 것도 보기')),
    h('p', {class: 'muted small'}, '규칙이 자료에서 찾은 것과 코딩 에이전트가 보낸 것. 제안은 제안일 뿐이고, 버튼을 눌러야 자료가 바뀐다.'), err,
    groups.length ? groups.map(([t, list]) => [h('div', {class: 'grp'}, `${t} ${list.length}`), list.map(one)]) : h('p', {class: 'muted'}, '열린 제안이 없다'),
    h('h2', {id: 'notes', style: 'margin-top:20px;scroll-margin-top:60px'}, `풀 것 ${notes.length}`), h('p', {class: 'muted small'}, '규칙이 못 읽은 말. 코딩 에이전트가 읽고 제안으로 돌려준다(MCP: plan_notes → plan_suggest → plan_note_done).'),
    notes.length ? notes.map(n => h('div', {class: 'card row', style: 'margin-top:6px'}, h('span', {class: 'grow'}, n['글'], h('div', {class: 'small muted'}, `${n['번호']} · ${String(n['때']).slice(0, 16).replace('T', ' ')} · ${n['누가']} · ${n['어디서']}`)),
      h('button', {class: 'btn sm', onclick: async () => { try { await api('/api/note/done', {'번호': n['번호'], '어떻게': '화면에서 닫음'}); await load(true); } catch (e) { toast(e.message, true); } }}, '닫기'))) : h('p', {class: 'muted'}, '풀 것이 없다')];
}

/* ---------- 아카이브 ---------- */
async function archTab() {
  const a = await api('/api/archive'), cards = a['카드'], T = a['카드 틀'], err = h('div', {});
  S.arch = a;
  const shown = cards.filter(c => !S.cardKind || c['종류'] === S.cardKind), byName = Object.fromEntries(cards.map(c => [c['이름'], c]));
  const tile = c => h('button', {class: 'card', style: 'text-align:left;cursor:pointer', onclick: () => openCard(c['이름'])},
    h('div', {class: 'row'}, h('span', {class: 'pill plain'}, c['종류']), pill(c['실제']), h('span', {class: 'small muted'}, c['상태'])),
    h('div', {class: 'name', style: 'color:var(--ink);font-weight:600;margin-top:4px'}, c['제목']), h('div', {class: 'small muted num'}, `${c['이름']} · 판 ${c['판']} · ${c['판 목록'].length}판`),
    h('div', {class: 'small', style: 'margin-top:4px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden'}, c['설명']),
    c['쓰는 것'].length ? h('div', {class: 'small muted'}, '쓰는 것: ' + c['쓰는 것'].join(', ')) : null, c['이은 줄'].length ? h('div', {class: 'small muted'}, '이은 줄: ' + c['이은 줄'].map(label).join(', ')) : null);
  // 카드 연결 그림(3D): 계획의 줄 → 그 줄에 쓰는 카드 → 그 카드를 쓰는 카드
  const CARD_SHAPE = {'agent': 'star', '도구': 'diamond', '프로그램': 'square', '일의 흐름': 'hex', '계획의 줄': 'circle'};
  const pairs = cards.flatMap(c => c['쓰는 것'].filter(u => byName[u]).map(u => ['card:' + u, 'card:' + c['이름']]));
  const dep = waitDepth(pairs), extraKeys = {};
  for (const c of cards) for (const [k, val] of Object.entries(c['그 밖'] || {})) (extraKeys[k] = extraKeys[k] || []).push(val);
  // 축으로 쓸 만한 칸: 카드 3장 넘게 적었고, 값이 모두 짧은 글이며, 서로 다른 값이 2~8가지인 것
  const extra = Object.keys(extraKeys).filter(k => { const v = extraKeys[k], kinds = new Set(v).size; return v.length >= 3 && kinds >= 2 && kinds <= 8 && v.every(x => typeof x === 'string' && x && x.length <= 16); });
  const cnodes = cards.map(c => ({id: 'card:' + c['이름'], group: c['종류'], title: c['제목'], sub: `${c['종류']} · ${c['실제']} · ${c['상태']}`, hue: hueOf(c['갈래']), shape: CARD_SHAPE[c['종류']],
    fill: c['실제'] === '있음' ? 'full' : c['실제'] === '자리만 있음' ? 'half' : 'none',
    cats: {'종류': c['종류'], '실제': c['실제'], '상태': c['상태'], '갈래': trackCat(c['갈래']), '쓰는 겹': `${dep('card:' + c['이름'])}겹`, ...Object.fromEntries(extra.map(k => [k, (c['그 밖'] || {})[k] || '적지 않음']))}}));
  const planIds = [...new Set(cards.flatMap(c => c['이은 줄']))].filter(n => S.idx[n]);
  for (const n of planIds) { const x = S.idx[n], tr = many(x.row['갈래']), by = cards.filter(c => c['이은 줄'].includes(n));
    const vote = k => { const count = {}; for (const c of by) { const val = (c['그 밖'] || {})[k]; if (typeof val === 'string' && val) count[val] = (count[val] || 0) + 1; }
      return Object.keys(count).sort((a, b) => count[b] - count[a] || a.localeCompare(b))[0] || '계획의 줄'; };   // 그 줄을 쓰는 카드들에서 가장 많은 값
    cnodes.push({id: n, group: '계획의 줄', title: label(n), sub: `${kindWord(x.kind)} ${n}${x.row['상태'] ? ' · ' + x.row['상태'] : ''}`, hue: hueOf(tr), shape: 'circle', fill: fillOf(x.row['상태']),
      cats: {'종류': '계획의 줄', '실제': '계획의 줄', '상태': '계획의 줄', '갈래': trackCat(tr), '쓰는 겹': '계획', ...Object.fromEntries(extra.map(k => [k, k === '층' ? '0 계획의 줄' : vote(k)]))}}); }
  const cedges = pairs.map(([a, b]) => ({a, b})).concat(cards.flatMap(c => c['이은 줄'].filter(n => S.idx[n]).map(n => ({a: n, b: 'card:' + c['이름'], free: true}))));
  const depths = [...new Set(cards.map(c => dep('card:' + c['이름'])))].sort((a, b) => a - b).map(d => `${d}겹`);
  const prefer = (key, other) => extra.includes(key) ? key : other;                 // 카드에 '층 · 분야 · 쓸 차례' 칸이 있으면 그것으로 줄 세운다
  S.v3c = S.v3c || v3state([prefer('층', '쓰는 겹'), prefer('분야', '갈래'), prefer('쓸 차례', '종류')], {names: cards.length <= 16, sel: null, link: false});
  const vc = S.v3c;
  if (vc.sel && !cnodes.some(n => n.id === vc.sel)) vc.sel = null;
  const relate = async (card, key, value, add) => {                 // 카드의 '쓰는 것'·'이은 줄'에 넣거나 뺀다(새 판으로 저장)
    try {
      const c = await api('/api/card?name=' + encodeURIComponent(card));
      c[key] = add ? [...new Set(c[key].concat([value]))] : c[key].filter(x => x !== value);
      const r = await api('/api/card/save', {'카드': c, '메모': `그림에서 ${add ? '이음' : '끊음'}: ${value}`});
      toast(`'${r['제목']}' 판 ${r['판']} — ${key} ${add ? '에 넣음' : '에서 뺌'}`); vc.link = false; await renderMain();
    } catch (e) { toast(e.message, true); }
  };
  const chooseCard = id => {
    if (vc.link && id && vc.sel && id !== vc.sel) {
      if (vc.sel.startsWith('card:')) return relate(vc.sel.slice(5), id.startsWith('card:') ? '쓰는 것' : '이은 줄', id.startsWith('card:') ? id.slice(5) : id, true);
      return id.startsWith('card:') ? relate(id.slice(5), '이은 줄', vc.sel, true) : toast('계획의 줄끼리는 ‘연결’ 탭에서 잇는다', true);
    }
    if (id === null) { if (!vc.link && vc.sel) { vc.sel = null; renderMain(); } return; }
    if (id === vc.sel && !vc.link) return id.startsWith('card:') ? openCard(id.slice(5)) : openItem(id);
    vc.sel = id; renderMain();
  };
  const cview = lattice3d({nodes: cnodes, edges: cedges, groups: T['종류'].concat(['계획의 줄']).map(k => [k, CARD_SHAPE[k]]), st: vc, sel: vc.sel, label: '설계 카드 연결 그림', onSelect: chooseCard, redraw: renderMain, linking: !!vc.link, arrow: '화살표 = 쓰는 쪽 · 점선 = 계획의 줄에 이음',
    dims: {'쓰는 겹': ['계획'].concat(depths), '종류': ['계획의 줄'].concat(T['종류']), '실제': ['계획의 줄'].concat(T['실제']), '상태': ['계획의 줄'].concat(T['상태']), '갈래': TRACK_ORDER, ...Object.fromEntries(extra.map(k => [k, null]))},
    fills: ['실제로 있음', '자리만 있음', '아직 없음']});
  let cpanel = h('div', {class: 'card', style: 'margin-top:8px'}, h('span', {class: 'muted'}, '그림에서 카드를 누르면 여기에서 잇고 끊는다. 한 번 더 누르면 카드가 열린다.'));
  if (vc.sel) {
    const isCard = vc.sel.startsWith('card:'), c = isCard ? byName[vc.sel.slice(5)] : null, name = isCard ? c['제목'] : label(vc.sel);
    const usedBy = isCard ? cards.filter(o => o['쓰는 것'].includes(c['이름'])) : cards.filter(o => o['이은 줄'].includes(vc.sel));
    const rel = (text, onpick, oncut) => h('span', {class: 'row', style: 'gap:2px'}, h('button', {class: 'chip', onclick: onpick}, text), oncut ? h('button', {class: 'btn sm', onclick: oncut}, '끊기') : null);
    cpanel = h('div', {class: 'card', style: 'margin-top:8px'},
      h('div', {class: 'row'}, h('span', {class: 'pill plain'}, isCard ? c['종류'] : '계획의 줄'), h('b', {style: 'color:var(--ink)'}, name), isCard ? pill(c['실제']) : null, h('span', {class: 'grow'}),
        h('button', {class: 'btn sm', onclick: () => isCard ? openCard(c['이름']) : openItem(vc.sel)}, '열어서 고치기'),
        vc.link ? h('button', {class: 'btn sm', onclick: () => { vc.link = false; renderMain(); }}, '잇기 그만') : h('button', {class: 'btn pri sm', onclick: () => { vc.link = true; renderMain(); }}, isCard ? '이 카드에서 잇기' : '이 줄에 카드 잇기')),
      vc.link ? h('div', {class: 'note', style: 'margin-top:6px'}, isCard ? '이 카드가 쓰는 다른 카드, 또는 이 카드를 쓸 계획의 줄을 그림에서 누른다' : '이 줄에 쓸 카드를 그림에서 누른다') : null,
      isCard ? h('div', {class: 'row', style: 'margin-top:8px'}, h('span', {class: 'small muted', style: 'min-width:120px'}, `쓰는 것 ${c['쓰는 것'].length}`),
        c['쓰는 것'].map(u => rel(byName[u] ? byName[u]['제목'] : u, () => { vc.sel = 'card:' + u; renderMain(); }, () => relate(c['이름'], '쓰는 것', u, false)))) : null,
      isCard ? h('div', {class: 'row', style: 'margin-top:6px'}, h('span', {class: 'small muted', style: 'min-width:120px'}, `이은 줄 ${c['이은 줄'].length}`),
        c['이은 줄'].map(n => rel(label(n), () => { vc.sel = n; renderMain(); }, () => relate(c['이름'], '이은 줄', n, false)))) : null,
      h('div', {class: 'row', style: 'margin-top:6px'}, h('span', {class: 'small muted', style: 'min-width:120px'}, `${isCard ? '이것을 쓰는 카드' : '이 줄에 쓰는 카드'} ${usedBy.length}`),
        usedBy.map(o => rel(o['제목'], () => { vc.sel = 'card:' + o['이름']; renderMain(); }, null))));
  }
  const snapName = h('input', {type: 'text', placeholder: '사진 이름(예: 1차 점검 전)'}), snapNote = h('input', {type: 'text', placeholder: '메모'});
  const cmp = h('div', {});
  return [h('div', {class: 'row'}, h('h2', {class: 'grow'}, `설계 카드 ${cards.length}`), h('button', {class: 'btn pri', onclick: () => openCard(null)}, '+ 카드 더하기')),
    h('p', {class: 'muted small'}, '일에 실제로 쓸 agent · 도구(MCP 등) · 프로그램 · 일의 흐름을 적어 두는 곳. 칸을 자유롭게 더할 수 있고, 저장할 때마다 새 판이 남아 예전 판을 다시 불러올 수 있다.'),
    h('div', {class: 'row', style: 'margin:6px 0 10px'}, [''].concat(T['종류']).map(k => h('button', {class: 'chip', 'aria-pressed': S.cardKind === k ? 'true' : 'false', onclick: () => { S.cardKind = k; renderMain(); }}, k || '모두', h('span', {class: 'muted num'}, cards.filter(c => !k || c['종류'] === k).length)))),
    h('div', {class: 'cards'}, shown.map(tile)), err,
    h('h2', {style: 'margin-top:20px'}, '카드 연결 — 세 축에 줄 세운 3D 그림'), h('p', {class: 'muted small'}, '카드와, 카드가 쓰이는 계획의 줄을 세 기준에 줄 세워 본다. 화살표는 쓰이는 것 → 쓰는 것. 카드의 ‘그 밖’에 같은 이름의 칸을 두 장 넘게 적으면 그 칸도 기준으로 고를 수 있다.'),
    cview, cpanel,
    h('h2', {style: 'margin-top:20px'}, `계획 사진 ${a['사진'].length}`), h('p', {class: 'muted small'}, '지금 계획 전체를 이름 붙여 저장해 두고, 나중에 견주거나 그때로 되돌린다. 불러오기 전에 지금 것을 자동으로 저장한다.'),
    h('div', {class: 'row'}, snapName, snapNote, h('button', {class: 'btn pri', onclick: async () => { try { await api('/api/snap/save', {'이름': snapName.value, '메모': snapNote.value}); toast('계획 사진을 찍었다'); renderMain(); } catch (e) { toast(e.message, true); } }}, '지금 계획 사진 찍기')), cmp,
    h('div', {class: 'tablewrap'}, h('table', {}, h('tr', {}, ['때', '이름', '누가', '줄 수', ''].map(t => h('th', {}, t))), a['사진'].map(s => h('tr', {},
      h('td', {class: 'num'}, String(s['때']).slice(0, 16).replace('T', ' ')), h('td', {}, s['이름'], s['자동'] ? h('span', {class: 'pill plain', style: 'margin-left:6px'}, '자동') : null, s['메모'] ? h('div', {class: 'small muted'}, s['메모']) : null),
      h('td', {}, s['누가']), h('td', {class: 'small num'}, `갖출 것 ${s['수']['갖출 것']} · 작업 ${s['수']['작업']} · 이음 ${s['수']['이음']}`),
      h('td', {}, h('div', {class: 'row'}, h('button', {class: 'btn sm', onclick: async () => { try { const r = await api('/api/snap/compare?key=' + encodeURIComponent(s['열쇠'])); cmp.replaceChildren(h('div', {class: 'card', style: 'margin:8px 0'}, h('div', {class: 'small muted'}, `'${s['이름']}' 뒤로 바뀐 것 ${r['글'].length}개`), r['글'].slice(0, 40).map(t => h('div', {class: 'chg'}, t)))); } catch (e) { toast(e.message, true); } }}, '지금과 견주기'),
        h('button', {class: 'btn sm', onclick: e => { const b = e.target; if (b.dataset.sure !== '1') { b.dataset.sure = '1'; b.textContent = '정말 불러오기'; return; } act(() => api('/api/snap/load', {'열쇠': s['열쇠']}), err, null); }}, '불러오기'),
        h('button', {class: 'btn sm', onclick: async () => { try { await api('/api/snap/remove', {'열쇠': s['열쇠']}); renderMain(); } catch (e) { toast(e.message, true); } }}, '휴지통')))))))];
}
async function openCard(name, version) {
  const T = S.arch['카드 틀'];
  let c = {'종류': 'agent', '상태': '구상', '실제': '없음', '갈래': [], '쓰는 것': [], '이은 줄': [], '그 밖': {}, '판 목록': []};
  if (name) { try { c = await api(`/api/card?name=${encodeURIComponent(name)}${version ? '&version=' + encodeURIComponent(version) : ''}`); } catch (e) { return toast(e.message, true); } }
  const F = {}, err = h('div', {}), el = h('div', {});
  const add = (key, node, get, lab, need) => { F[key] = get; el.append(h('label', {class: need ? 'need' : ''}, lab || key), node); };
  const text = (key, lab, need, ph) => { const i = h('input', {type: 'text', value: c[key] || '', placeholder: ph || '', readOnly: key === '이름' && !!name}); add(key, i, () => i.value, lab, need); };
  const area = (key, lab, val) => { const i = h('textarea', {value: val !== undefined ? val : (c[key] || '')}); add(key, i, () => i.value, lab); return i; };
  const sel = (key, opts, blank, need) => { const i = pick(opts.map(o => [o, o]), c[key] || '', null, blank); add(key, i, () => i.value, key, need); };
  text('이름', '이름(영문 소문자·숫자·붙임표)', true, 'rfq-reader'); text('제목', '제목', true); sel('종류', T['종류'], false, true); sel('상태', T['상태'], false, true); sel('실제', T['실제'], false, true);
  area('설명');
  const tr = field({'꼴': '여럿', '고를 것': S.st['상수']['갈래']}, c['갈래']); add('갈래', tr.el, tr.get);
  const owner = pick(Object.keys(D()['담당']).map(k => [k, roleName(k)]), c['맡은 이'] || '', null, true); add('맡은 이', owner, () => owner.value);
  sel('자료 등급', T['자료 등급'], true);
  const uses = h('input', {type: 'text', value: (c['쓰는 것'] || []).join(', '), placeholder: '다른 카드 이름을 쉼표로(예: planboard-mcp, rfq-loop)'}); add('쓰는 것', uses, () => uses.value.split(',').map(s => s.trim()).filter(Boolean), '쓰는 것(다른 카드)');
  const lines = h('input', {type: 'text', value: (c['이은 줄'] || []).join(', '), placeholder: '계획 줄 번호를 쉼표로(예: 장비-1, 작업-6)'}); add('이은 줄', lines, () => lines.value.split(',').map(s => s.trim()).filter(Boolean), '이은 줄(계획의 번호)');
  text('부르는 법'); text('사람이 승인할 곳'); text('있는 곳'); area('메모');
  const tables = ['입력', '출력', '단계', '도구 목록'].map(k => [k, area(k, `${k} (JSON 줄 목록 — 예: [{"이름":"rfq","꼴":"string","꼭":"Y","설명":"…"}])`, JSON.stringify(c[k] || [], null, 1))]);
  const extra = area('그 밖', "그 밖의 칸 — 한 줄에 '칸 이름: 값' (자유롭게 더한다)", Object.entries(c['그 밖'] || {}).map(([k, v]) => `${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`).join('\n'));
  const note = h('input', {type: 'text', placeholder: '이번 판에서 바꾼 것(판 메모)'});
  const read = () => {
    const card = Object.fromEntries(Object.entries(F).map(([k, get]) => [k, get()]));
    for (const [k] of tables) card[k] = JSON.parse(card[k] || '[]');
    card['그 밖'] = Object.fromEntries(extra.value.split('\n').map(l => l.split(/:(.*)/s)).filter(p => p[0].trim()).map(p => [p[0].trim(), (p[1] || '').trim()]));
    return card;
  };
  const save = async () => {
    let card;
    try { card = read(); } catch (e) { return err.replaceChildren(h('div', {class: 'err'}, '입력·출력·단계·도구 목록 칸의 JSON 이 틀렸다')); }
    try { const r = await api('/api/card/save', {'카드': card, '메모': note.value}); toast(`'${r['제목']}' 판 ${r['판']} 으로 저장했다`); await renderMain(); await openCard(r['이름']); }
    catch (e) { err.replaceChildren(h('div', {class: 'err'}, e.message)); }
  };
  openDrawer(name ? `카드 · ${c['제목']}` : '카드 더하기',
    name ? h('div', {class: 'row small muted'}, `판 ${c['판']}`, c['저장한 때'] ? ` · ${String(c['저장한 때']).slice(0, 16).replace('T', ' ')} · ${c['저장한 이'] || ''}` : '', c['판 메모'] ? ` · ${c['판 메모']}` : '',
      c['판 목록'].length > 1 ? h('span', {class: 'row'}, '다른 판 불러오기', pick(c['판 목록'].map(v => [v, v]), c['판'], v => openCard(name, v))) : null) : null,
    el, h('label', {}, '판 메모'), note, err,
    h('div', {class: 'row', style: 'margin-top:10px'}, h('button', {class: 'btn pri', onclick: save}, name ? '새 판으로 저장' : '저장'),
      name ? h('button', {class: 'btn', onclick: async () => { try { const r = await api('/api/card/export', {'이름': name}); err.replaceChildren(h('div', {class: 'note'}, 'registry 양식으로 작업판 폴더 안에 썼다(진짜 registry/ 로 옮기는 것은 직접):\n' + r['쓴 파일'].join('\n'))); } catch (e) { toast(e.message, true); } }}, 'registry 양식으로 내보내기') : null,
      name ? h('button', {class: 'btn danger', onclick: async e => { const b = e.target; if (b.dataset.sure !== '1') { b.dataset.sure = '1'; b.textContent = '정말 휴지통으로'; return; } try { await api('/api/card/remove', {'이름': name}); closeDrawer(); renderMain(); } catch (x) { toast(x.message, true); } }}, '휴지통으로') : null));
}

/* ---------- 활동 ---------- */
/* 주고받은 글이 JSON(잘린 것도)이면 맨 위 칸 이름과 짧은 값만 보인다 — 글은 60자까지, 목록은 개수로 */
function briefJson(text) {
  const t = String(text), n = t.length;
  let i = t.search(/\S/);
  if (i < 0 || t[i] !== '{') return t;
  i++;
  const out = [], ws = () => { while (i < n && /\s/.test(t[i])) i++; };
  const str = () => { let s = ''; i++; while (i < n && t[i] !== '"') { if (t[i] === '\\' && i + 1 < n) { i++; s += t[i] === 'n' ? ' ' : t[i]; } else s += t[i]; i++; } i++; return s; };
  const nested = () => {
    const open = t[i]; let d = 0, items = 0, any = false;
    for (; i < n; i++) {
      const c = t[i];
      if (c === '"') { str(); i--; any = true; }
      else if (c === '{' || c === '[') { if (++d > 1) any = true; }
      else if (c === '}' || c === ']') { if (!--d) { i++; return [true, any ? items + 1 : 0, open]; } }
      else if (c === ',' && d === 1) items++;
      else if (!/\s/.test(c)) any = true;
    }
    return [false, 0, open];
  };
  let more = false, shut = false;
  while (i < n) {
    ws();
    if (i >= n) break;
    if (t[i] === '}') { shut = true; break; }
    if (t[i] === ',') { i++; continue; }
    if (t[i] !== '"') return t;
    if (out.length === 5) { more = true; break; }
    const key = str(); ws();
    if (t[i] !== ':') { more = true; break; }
    i++; ws();
    if (i >= n) { more = true; break; }
    let val;
    if (t[i] === '"') { const s = str(); val = s.length > 60 ? s.slice(0, 60) + '…' : s || '(빈칸)'; }
    else if (t[i] === '{' || t[i] === '[') { const [closed, cnt, open] = nested(); val = !closed ? '…' : open === '[' ? `${cnt}개` : `칸 ${cnt}개`; }
    else { const m = /^[^,}\s]+/.exec(t.slice(i)); val = m ? m[0] : ''; i += val.length; }
    out.push(`${key}: ${val}`);
  }
  if (!shut && !more && out.length && !out[out.length - 1].endsWith('…')) more = true;   /* 잘린 글 */
  return out.length ? out.join(' · ') + (more ? ' · …' : '') : shut ? '(빈 것)' : t;
}
async function actTab() {
  const a = await api('/api/activity'), name = a['상태 이름'];
  const port = location.port, snippet = JSON.stringify({mcpServers: {planboard: {command: 'python', args: ['-X', 'utf8', '-m', 'planboard', 'mcp']}}}, null, 1);
  return [h('h2', {}, 'agent 활동'), h('p', {class: 'muted small'}, '누가 누구에게 무엇을 시켰고 어떻게 끝났나. 코딩 에이전트가 작업판의 MCP 를 부를 때마다 남고, 에이전트끼리 주고받은 일도 알려 주면(agent_log) 남는다. A2A 로 들어온 말도 여기에 남는다.'),
    h('div', {class: 'tablewrap card'}, h('table', {}, h('tr', {}, ['보낸 쪽', '받은 쪽', '길', '횟수', '실패', '마지막'].map(t => h('th', {}, t))),
      a['요약'].length ? a['요약'].map(p => h('tr', {}, h('td', {}, p['보낸 쪽']), h('td', {}, p['받은 쪽']), h('td', {}, h('span', {class: 'via'}, p['길'])), h('td', {class: 'num'}, p['횟수']),
        h('td', {class: 'num'}, p['실패'] ? h('span', {class: 'pill late'}, p['실패']) : '0'), h('td', {class: 'num small'}, String(p['마지막']).slice(0, 16).replace('T', ' ')))) : h('tr', {}, h('td', {colspan: 6, class: 'muted'}, '아직 활동이 없다')))),
    h('h3', {style: 'margin-top:16px'}, '최근'), h('div', {class: 'list'}, a['최근'].slice(0, 60).map(t => { const m = t['metadata'], st = t['status']['state']; return h('div', {class: 'item', style: 'cursor:default'},
      h('span', {class: 'pill ' + (st === 'TASK_STATE_COMPLETED' ? 's3' : st === 'TASK_STATE_FAILED' || st === 'TASK_STATE_REJECTED' ? 'late' : 's2')}, name[st] || st),
      h('span', {}, h('div', {class: 'name'}, `${m['보낸 쪽']} → ${m['받은 쪽']} · ${m['한 일']}`), h('div', {class: 'sub'}, (t['history'] || []).map(x => briefJson(x['parts'][0]['text'])).join('  ⇒  ').slice(0, 300))),
      h('span', {class: 'right small muted num'}, h('span', {class: 'via'}, m['길']), m['걸린 ms'] != null ? `${m['걸린 ms']} ms` : '', String(t['status']['timestamp']).slice(5, 16).replace('T', ' '))); })),
    h('h3', {style: 'margin-top:18px'}, '코딩 에이전트에 잇는 법'), h('p', {class: 'muted small'}, '프로젝트 폴더의 .mcp.json 에 아래가 들어 있으면 Claude Code 가 이 작업판을 도구로 쓴다(처음 한 번 허락을 묻는다).'), h('pre', {}, snippet),
    h('p', {class: 'muted small'}, `A2A 로 말을 보내는 주소: http://127.0.0.1:${port}/a2a · 카드: http://127.0.0.1:${port}/.well-known/agent-card.json (이 PC 안에서만 열린다)`)];
}

load();
setInterval(pulse, 6000);

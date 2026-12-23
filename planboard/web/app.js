'use strict';
/* AX 계획 작업판 화면. 자료는 모두 textContent 로만 넣는다(글이 코드로 돌지 않게). */
const S = {st: null, idx: Object.create(null), tab: 'plan', kind: '갖출 것', q: '', focus: null, open: null, drafts: [], lost: [], via: '글', pulse: '', closed: false, cardKind: ''};
const SVG = new Set(['svg', 'g', 'rect', 'path', 'text', 'title', 'line', 'circle', 'defs', 'marker']);
const $ = (s, el = document) => el.querySelector(s);
const many = x => Array.isArray(x) ? x : (x === '' || x == null ? [] : [x]);
const table = pairs => Object.assign(Object.create(null), Object.fromEntries(pairs || []));      // 이름이 constructor 여도 엉뚱한 것이 나오지 않는 묶음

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
function twice(text, again, run, cls, more) {                      // 두 번 눌러야 하는 단추: 처음 누르면 되묻고, 5초가 지나거나 다른 곳으로 가면 처음 글로 돌아간다
  let timer = null;
  const calm = () => { clearTimeout(timer); b.dataset.sure = ''; b.textContent = text; };
  const b = h('button', {class: cls || 'btn sm', ...(more || {}), onblur: () => { clearTimeout(timer); timer = setTimeout(calm, 300); }, onclick: () => {      // 곧바로 줄이면 옆 단추가 움직여, 누르던 것이 빗나간다
    if (b.dataset.sure === '1') { calm(); return run(b); }
    b.dataset.sure = '1'; b.textContent = again; timer = setTimeout(calm, 5000);
  }}, text);
  return b;
}
async function api(path, body, raw) {
  if (window.PLANBOARD_LOCAL) return window.PLANBOARD_LOCAL(path, body, raw);     // 한 파일 판: 서버 없이 이 창 안에서 한다(web/local.js)
  const opt = body === undefined && !raw ? {} : {method: 'POST', headers: {'X-Planboard': '1', 'Content-Type': raw ? raw.type : 'application/json'}, body: raw ? raw.blob : JSON.stringify(body)};
  const r = await fetch(path, opt).catch(() => { throw new Error('작업판 프로그램이 꺼진 것 같다 — 다시 켠 뒤(AX_계획작업판_실행.bat) 한 번 더 누른다'); });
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
  return Array.isArray(d[kind]) ? d[kind] : [];
}
function buildIndex() { S.idx = table(); for (const kind of ALL_KINDS) for (const r of rowsOf(kind)) if (r['번호']) S.idx[r['번호']] = {kind, row: r}; }
const nameOf = (kind, row) => kind === '이음' ? `${row['앞']} → ${row['뒤']}` : String(row[S.st['틀'][kind]['이름 칸']] || '');
const label = no => S.idx[no] ? (nameOf(S.idx[no].kind, S.idx[no].row) || no) : no;
const roleName = k => (D()['담당'][k] || {})['역할'] || k;
const roles = v => many(v).map(roleName).join(', ');
const waits = e => e['어디'] !== '이음' || e['뜻'] === '기다림';      // 자유 이음은 뜻이 '기다림'일 때만 기다리는 연결이다(graph.py 와 같다)
const linksOf = no => ({'앞': S.st['연결'].filter(e => e['뒤'] === no), '뒤': S.st['연결'].filter(e => e['앞'] === no)});
const SCLS = {'준비됨': 's3', '정함': 's3', '이어짐': 's3', '있음': 's3', '쓰는 중': 's3', '진행 중': 's2', '자리만 있음': 's2', '만드는 중': 's2', '시작 전': 's1', '미정': 's1', '구상': 's1'};
const pill = t => t ? h('span', {class: 'pill ' + (SCLS[t] || '')}, t) : null;
const kindWord = k => k === '칸' ? '그림 상자' : k;
const askWord = () => S.st['한 파일'] ? '알릴 곳' : '요청서';          // 바뀐 것을 다시 알려야 하는 담당(한 파일 판에는 요청서 초안이 없다)
const clockOf = t => String(t || '').slice(0, 16).replace('T', ' ');

async function load(quiet) {
  try {
    S.st = await api('/api/state'); buildIndex();
    S.pulse = pulseKey(S.st);
    renderTop(); renderSay(); renderTabs();
    await renderMain();
  } catch (e) { $('#main').replaceChildren(h('div', {class: 'err'}, '작업판을 읽지 못했다: ' + e.message), ...(window.PLANBOARD_LOCAL ? [rescue()] : [])); }
}
function rescue() {                                                // 한 파일 판: 저장해 둔 것이 깨져 열리지 않을 때 받아 두고 처음으로
  const err = h('div', {style: 'flex-basis:100%'}), old = h('span', {});
  api('/local/look').then(r => { if (r['지우기 전']) old.replaceChildren(twice('지우기 전으로', '정말 지우기 전으로(지금 것과 맞바꾼다)', () => api('/local/unreset', {}).then(() => location.reload(), e => toast(e.message, true)), 'btn')); }, () => {});
  return h('div', {class: 'row', style: 'margin-top:10px'}, h('button', {class: 'btn', onclick: () => api('/local/all', {}).then(r => toast(r['글'][0]), e => toast(e.message, true))}, '내 작업 모두 내려받기'), old,
    twice('처음 상태로 돌려 열기', '정말 처음으로(먼저 내려받아 둔다)', () => startOver(err, () => location.reload()), 'btn danger'), err);
}
const forget = () => {                                             // 계획이 통째로 바뀌었다: 앞의 계획을 두고 읽은 초안과 고른 줄은 버린다
  S.drafts = []; S.lost = []; S.focus = null; S.open = null;
  if (S.v3) Object.assign(S.v3, {link: null, near: []});
  if (S.v3c) Object.assign(S.v3c, {sel: null, link: false, near: []});
};
async function startOver(err, then) {                              // 처음 상태로. 자리가 모자라 지우기 전 것을 남기지 못하면, 남기지 않고 할지 묻는다
  const reset = body => api('/local/reset', body).then(r => { forget(); toast(r['글'][0]); return then(); });
  try { await reset({}); }
  catch (e) {
    const last = h('button', {class: 'btn sm danger', onclick: () => reset({'남기지 않음': true}).catch(x => err.replaceChildren(h('div', {class: 'err'}, x.message)))}, '남기지 않고 처음으로');
    err.replaceChildren(h('div', {class: 'err row'}, h('span', {class: 'grow'}, e.message), last));
  }
}
const pulseKey = st => JSON.stringify([st['순번'], st['제안'].length, st['풀 것'].length, st['문제'], st['한눈']['오늘']]);
async function pulse() {
  try {
    const p = await api('/api/pulse');
    if (S.st && JSON.stringify(p['열쇠']) !== S.pulse) {
      const was = JSON.parse(S.pulse), now = p['열쇠'], day = was[4] !== now[4] && [0, 2, 3].every(i => was[i] === now[i]);      // 자정이 지나 날짜만 바뀐 것
      await load(true);
      toast(day ? '날짜가 바뀌어 새로 셈했다' : S.st['한 파일'] ? '다른 창에서 고친 것이 있어 새로 읽었다' : '밖에서 바뀐 것이 있어 새로 읽었다');
    }
  } catch (e) { /* 서버가 꺼졌으면 조용히 둔다 */ }
}
async function act(fn, errEl, reopen, asked) {                     // asked = 버려도 되는지 이미 물었다
  if (!asked && !$('#drawer').contains(errEl || null) && !mayLeave()) return;      // 본 화면의 단추: 끝나면 옆 칸이 닫히니, 적던 것이 있으면 먼저 묻는다
  try {
    const out = await fn();
    const lines = out['글'] || (out['바뀐 것'] || []).map(c => c['무엇']);
    $('#drawer').dataset.edited = '';
    toast(lines.length ? lines.slice(0, 4).join('\n') + (lines.length > 4 ? `\n… 밖에 ${lines.length - 4}개` : '') : '바뀐 것이 없다');
    if (errEl) errEl.replaceChildren();
    if (!reopen) closeDrawer();
    await load(true);
    if (reopen) { if (S.idx[reopen]) await openItem(reopen); else closeDrawer(); }
    return out;
  } catch (e) { if (errEl) { errEl.replaceChildren(h('div', {class: 'err'}, e.message)); errEl.scrollIntoView({block: 'nearest'}); } else toast(e.message, true); }
}

/* ---------- 맨 위 · 말로 고치기 ---------- */
function renderTop() {
  const o = S.st['한눈'], sg = o['열린 제안'];
  $('#top').replaceChildren(...[
    h('h1', {}, 'AX 계획 작업판'), h('span', {class: 'muted small'}, `오늘 ${o['오늘']} · ${o['제목']}`),
    h('div', {class: 'chips'},
      h('button', {class: 'chip', onclick: () => go('sug')}, `열린 제안 ${sg['막힘·늦음'] + sg['확인할 것'] + sg['손볼 것']}`, sg['막힘·늦음'] ? h('span', {class: 'pill late'}, `막힘·늦음 ${sg['막힘·늦음']}`) : null),
      h('button', {class: 'chip', onclick: async () => { await go('sug'); const at = document.getElementById('notes'); if (at) at.scrollIntoView({block: 'start'}); }}, `풀 것 ${o['풀 것']}`),
      S.st['한 파일'] ? null : h('button', {class: 'chip', onclick: rebuild}, o['현황판이 오래됨'] ? '현황판·요청서 다시 만들기(자료보다 오래됨)' : '현황판·요청서 다시 만들기'),
      h('button', {class: 'chip', onclick: showHandoff}, '코딩 세션에 넘길 글')),
    S.st['한 파일'] ? fileBand(S.st['한 파일']) : null,
    S.st['연습'] ? h('div', {class: 'practice'}, '연습용 사본 — 여기서 고친 것은 진짜 계획 자료에 들어가지 않는다. 진짜로 쓰려면 --practice 없이 연다.') : null,
    S.st['문제'] ? h('div', {class: 'warn'}, '계획 자료 파일이 틀려서, 마지막으로 맞았던 내용을 보여 주고 있다. 파일을 바로잡기 전에는 고칠 수 없다.\n' + S.st['문제']) : null].filter(Boolean));
}
function fileBand(one) {                                          // 한 파일 판: 저장되는 곳을 알리고, 내려받기·불러오기·처음으로를 둔다
  const err = h('div', {style: 'flex-basis:100%'});
  const run = path => act(() => api(path, {}), err);
  const swap = (path, body, asked) => act(async () => { const r = await api(path, body || {}); forget(); return r; }, err, null, asked);      // 계획이 통째로 바뀌는 일
  const save = path => api(path, {}).then(r => toast(r['글'].join('\n')), e => toast(e.message, true));                     // 내려받기는 열어 둔 칸을 건드리지 않는다
  const lose = one['덮음'] ? '(앞서 남겨 둔 것은 사라진다)' : '';      // 남겨 두는 자리는 하나다
  const again = twice('처음으로', '정말 처음으로' + lose, () => mayLeave() && startOver(err, () => { closeDrawer(); return load(true); }));
  const back = twice('지우기 전으로', '정말 지우기 전으로(지금 것과 맞바꾼다)', () => swap('/local/unreset'), 'btn sm', {title: '처음으로를 누르거나 파일을 불러오기 전에 하던 것과 맞바꾼다'});
  const file = h('input', {type: 'file', accept: '.json,application/json', hidden: true, 'aria-label': '불러올 파일', onchange: async e => { const f = e.target.files[0], text = f ? await f.text() : ''; e.target.value = ''; if (f) swap('/local/take', {'글': text}, true); }});
  const choose = () => { if (mayLeave()) file.click(); }, hint = {title: '내려받아 둔 계획 파일이나 내 작업 파일'};
  return h('div', {class: 'local'},
    h('span', {class: 'grow'}, h('b', {}, '설치 없이 여는 판'), ' — 세 갈래를 시작하는 데 갖출 것 · 이을 곳 · 날짜 · 작업을 고쳐 보는 곳. 진짜 계획은 바뀌지 않으니 마음껏 눌러 본다. 고친 것은 이 브라우저에만 남는다(같은 브라우저로 여는 다른 HTML 파일도 읽을 수 있으니 이름 · 사내 기밀은 적지 않는다). 담긴 계획은 ', h('span', {class: 'num'}, one['만든 날']), ' 것.'),
    h('button', {class: 'btn sm', onclick: () => save('/local/plan'), title: `준비_자료.json — 완전한 판의 계획 파일과 같은 꼴. 바꿔 넣으면 ${one['만든 날']} 뒤에 완전한 판에서 고친 것은 사라진다`}, '계획 파일 내려받기'),
    h('button', {class: 'btn sm', onclick: () => save('/local/all'), title: '기록·제안·카드·계획 사진까지. 다른 PC에서 이어서 하려면 이것을 불러온다'}, '내 작업 모두 내려받기'),
    lose ? twice('불러오기', '정말 불러오기(내 작업 파일이면 앞서 남겨 둔 것은 사라진다)', choose, 'btn sm', hint) : h('button', {class: 'btn sm', onclick: choose, ...hint}, '불러오기'), file,
    again, one['지우기 전'] ? back : null,
    one['저장됨'] ? null : h('div', {class: 'warn'}, '이 창에서는 저장이 되지 않는다(미리보기 창이거나, 브라우저 설정으로 막혔거나, 저장 자리가 가득 찼다). 창을 닫으면 고친 것이 사라지니, 남기려면 내려받는다.'),
    one['가득 참'] ? h('div', {class: 'warn'}, '이 브라우저의 저장 자리가 가득 차서 더 고쳐도 저장되지 않는다. ‘내 작업 모두 내려받기’로 받아 둔 뒤, 아카이브에서 오래된 계획 사진을 휴지통으로 옮기고 휴지통을 비운다.') : null,
    one['새 계획'] ? h('div', {class: 'note row', style: 'flex-basis:100%'}, `이 파일에는 전에 열었던 것과 다른 계획(${one['만든 날']})이 들어 있다. 지금 보이는 것은 전에 고치던 계획이다.`,
      h('button', {class: 'btn sm', onclick: () => swap('/local/adopt')}, '새 계획으로 바꾸기(지금 것은 계획 사진으로 남김)'), h('button', {class: 'btn sm', onclick: () => run('/local/stay')}, '고치던 것 그대로')) : null, err);
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); }
  catch (e) {                                                      // 클립보드가 막힌 창: 숨은 글 칸에 넣고 고른 뒤 베낀다
    const t = h('textarea', {value: text, readOnly: true, style: 'position:fixed;left:-9999px'});
    document.body.append(t); t.select();
    const ok = document.execCommand('copy');
    t.remove();
    if (!ok) return toast('복사하지 못했다 — 글을 끌어서 고른 뒤 Ctrl+C 를 누른다', true);
  }
  toast('복사했다');
}
async function rebuild() {
  try {
    const r = await api('/api/rebuild', {}), kept = r['손으로 고쳐 그대로 둔 것'].length, why = r['설치 없이 여는 판을 못 만든 까닭'];
    toast([`현황판과 요청서 초안 ${r['요청서']}개를 다시 만들었다`, kept ? `손으로 고친 ${kept}개는 그대로 뒀다` : '', r['설치 없이 여는 판'] ? '설치 없이 여는 HTML 에도 지금 계획을 담았다' : '', why ? '설치 없이 여는 HTML 은 새로 담지 못했다: ' + why : ''].filter(Boolean).join('\n'), !!why);
    await load(true);
  } catch (e) { toast(e.message, true); }
}
async function showHandoff() {
  if (!mayLeave()) return;
  try {
    const r = await api('/api/handoff');
    openDrawer('코딩 세션에 넘길 글', h('p', {class: 'muted small'}, S.st['한 파일'] ? '코딩 에이전트(Claude Code 등)에게 붙여 준다. 고친 계획은 이 브라우저에만 있으니, 맨 위의 ‘계획 파일 내려받기’로 받은 파일도 같이 준다.' : '코딩 에이전트(Claude Code 등)에게 붙여 주거나, MCP 가 이어져 있으면 plan_handoff 로 읽게 한다.'),
      h('button', {class: 'btn', onclick: () => copyText(r['글'])}, '복사'), h('pre', {}, r['글']));
  } catch (e) { toast(e.message, true); }
}
function renderSay() {
  if (!S.ta) {
    S.ta = h('textarea', {'aria-label': '말로 고치기', placeholder: '말로 고치기 — 예: 해석 PC 1대 요청했다 / 1차 점검을 일주일 미뤄줘 / 저장장치 100 TB와 답을 아는 코일 문제를 이어줘 / 메모: 다음 주 반입 경로 회의 / 새 작업 추가: 벤치 실측 계획, 1월 5일부터 1월 20일까지, 측정 담당'});
    S.sayMsg = h('span', {class: 'muted small'});
    S.recBtn = h('button', {class: 'btn', onclick: toggleRec}, '녹음');
    S.fileIn = h('input', {type: 'file', accept: 'audio/*', hidden: true, onchange: e => { if (e.target.files[0]) sendAudio(e.target.files[0]); e.target.value = ''; }});
    S.fileBtn = h('button', {class: 'btn', onclick: () => S.fileIn.click()}, '녹음 파일');
    S.draftBox = h('div', {class: 'col', style: 'margin-top:8px'});
    S.tryBox = h('div', {class: 'row small', style: 'margin-top:8px'});
    $('#say').append(S.ta, h('div', {class: 'row', style: 'margin-top:6px'}, h('button', {class: 'btn pri', onclick: readText}, '읽기'), S.recBtn, S.fileBtn, S.fileIn, S.sayMsg), S.tryBox, S.draftBox);
  }
  const v = S.st['받아쓰기'];
  S.recBtn.disabled = S.fileBtn.disabled = !v['됨'];
  S.recBtn.title = S.fileBtn.title = v['됨'] ? '' : v['까닭'];
  S.recBtn.hidden = S.fileBtn.hidden = !!S.st['한 파일'];
  if (!S.rec && !S.busy) S.sayMsg.textContent = S.st['한 파일'] ? "'읽기'를 누르면 바뀔 것이 먼저 보이고, '하기'를 눌러야 바뀐다" : v['됨'] ? '녹음한 말은 이 PC 안에서만 글로 바뀐다' : v['까닭'];
  S.sayMsg.title = S.st['한 파일'] ? v['까닭'] : '';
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
async function retry(list) {                                      // 초안들이 지금 계획에서 무엇을 바꿀지 다시 본다
  for (const d of list) {
    try { const r = await api('/api/apply', {'일': d['일'], '해 보기': true}); d['바뀔 것'] = r['글']; delete d['안 됨']; }
    catch (e) { d['안 됨'] = e.message; delete d['바뀔 것']; }
  }
  renderDrafts();
}
function filled(op) {
  const spec = S.st['틀'][op['종류']], nameKey = spec ? spec['이름 칸'] : '';
  return Object.entries(op['칸'] || {}).filter(([k, v]) => k !== nameKey && !(v === '' || v == null || (Array.isArray(v) && !v.length)))
    .map(([k, v]) => `${k} ${['누가', '누구에게', '맡은 이'].includes(k) ? roles(v) : many(v).join(', ')}`).join(' · ');
}
const TRY = [['해석 PC 1대 요청했다', '해석 PC 1대'], ['1차 점검을 일주일 미뤄줘', '1차 점검'], ['저장장치 100 TB와 답을 아는 코일 문제를 이어줘', '저장장치 100 TB', '답을 아는 코일 문제']];
function renderTry() {                                             // 한 파일 판: 처음 여는 사람이 눌러 볼 말. 지금 계획에 그 줄이 있는 것만
  const names = new Set(Object.values(S.idx).map(x => nameOf(x.kind, x.row))), said = TRY.filter(([, ...need]) => need.every(n => names.has(n)));
  S.tryBox.hidden = !S.st['한 파일'] || !said.length || S.drafts.length + S.lost.length > 0;
  S.tryBox.replaceChildren(h('span', {class: 'muted'}, '눌러 보기'), ...said.map(([t]) => h('button', {class: 'chip', onclick: () => { S.ta.value = t; readText(); }}, t)));
}
function renderDrafts() {
  const box = S.draftBox;
  renderTry();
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
          retry([d]);
        }))),
      h('div', {class: 'row', style: 'margin-top:6px'},
        h('button', {class: 'btn pri sm', disabled: !!d['안 됨'] || !(d['바뀔 것'] || []).length, onclick: () => doDraft(i)}, '하기'),
        adds ? h('button', {class: 'btn sm', onclick: () => openAdd(d['일'][0]['종류'], d['일'][0]['칸'], () => { const at = S.drafts.indexOf(d); if (at >= 0) { S.drafts.splice(at, 1); allSaid(); renderDrafts(); } })}, '칸을 채워서 더하기') : null,
        h('button', {class: 'btn sm', onclick: () => { S.drafts.splice(i, 1); allSaid(); renderDrafts(); }}, '버리기'))));
  });
  if (S.lost.length) box.append(h('div', {class: 'card'},
    h('div', {class: 'small muted'}, S.st['한 파일'] ? '규칙으로 못 읽은 말 — 풀 것에 넣어 두면 ‘코딩 세션에 넘길 글’에 담긴다' : '규칙으로 못 읽은 말 — 풀 것에 넣어 두면 코딩 에이전트가 읽고 제안으로 돌려준다'),
    S.lost.map((t, i) => h('div', {class: 'row', style: 'margin-top:4px'}, h('span', {class: 'grow'}, t),
      h('button', {class: 'btn sm', onclick: async () => { try { await api('/api/note/add', {'글': t, '어디서': S.via}); S.lost.splice(i, 1); allSaid(); toast('풀 것에 넣었다'); await load(true); } catch (e) { toast(e.message, true); } }}, '풀 것에 넣기'),
      h('button', {class: 'btn sm', onclick: () => { S.lost.splice(i, 1); allSaid(); renderDrafts(); }}, '버리기')))));
}
function allSaid() { if (!S.drafts.length && !S.lost.length) { S.ta.value = ''; S.viaNext = null; } }      // 읽은 말을 모두 다뤘으면 글 칸을 비운다
async function doDraft(i) {
  const d = S.drafts[i];
  try {
    const r = await api('/api/apply', {'일': d['일'], '어디서': S.via, '까닭': d['말']});
    S.drafts.splice(i, 1);
    allSaid();
    toast(r['글'].join('\n') || '바뀐 것이 없다');
    await load(true);
    if (S.drafts.length) await retry(S.drafts);                    // 남은 초안은 방금 바뀐 계획으로 다시 본다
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
  $('#tabs').replaceChildren(...TABS.filter(([k]) => k !== 'act' || !S.st['한 파일']).map(([k, t]) => h('button', {'aria-selected': S.tab === k ? 'true' : 'false', onclick: () => go(k)}, t,
    k === 'sug' && S.st['제안'].length ? h('span', {class: 'n'}, S.st['제안'].length) : null)));
}
async function go(tab) {
  const moved = tab !== S.tab;
  S.tab = tab; renderTabs(); await renderMain();
  const top = $('#main').offsetTop - $('#tabs').offsetHeight;
  if (moved && window.scrollY > top) window.scrollTo(0, top);      // 앞 탭에서 내려가 있었으면 이 탭의 처음으로
}
const focusName = e => e.getAttribute('aria-label') || e.getAttribute('data-id') || e.textContent;
function keepFocus(box) {                                          // 다시 그린 뒤 같은 것(같은 꼴·같은 이름의 몇 번째)에 초점을 돌려준다
  const el = document.activeElement;
  if (!el || el === box || !box.contains(el)) return () => {};
  const tag = el.tagName, name = focusName(el), alike = () => [...box.querySelectorAll(tag)].filter(e => focusName(e) === name), nth = alike().indexOf(el);
  return () => { const list = alike(), again = list[nth] || list[0]; if (again) again.focus({preventScroll: true}); };
}
async function renderMain() {
  const main = $('#main');
  try {
    const view = await ({plan: planTab, graph: graphTab, chg: changesTab, sug: sugTab, arch: archTab, act: actTab}[S.tab])();
    const back = keepFocus(main);
    main.replaceChildren(...[view].flat(Infinity).filter(Boolean));
    back();
  } catch (e) { main.replaceChildren(h('div', {class: 'err'}, e.message), ...(window.PLANBOARD_LOCAL ? [rescue()] : [])); }
}

/* ---------- 계획 ---------- */
const PLAN_KINDS = ['갖출 것', '이을 곳', '마일스톤', '작업', '정할 것', '이번 2주', '자리', '더한 것', '담당', '칸'];
function wordsOf(kind, r) {                                      // '찾기'가 보는 글: 화면에 나오는 값과 이름(칸 이름이나 기호는 빼고)
  const flat = x => x && typeof x === 'object' ? Object.values(x).map(flat).join(' ') : String(x == null ? '' : x), flag = S.st['깃발'][r['번호']];
  const own = Object.entries(r).filter(([k]) => !['필요', '딸린 것'].includes(k)).map(([, v]) => flat(v));
  const people = ['누가', '누구에게', '챙길 사람'].map(k => roles(r[k])), ends = kind === '이을 곳' ? [label(r['앞']), label(r['뒤'])] : [];
  return [...own, ...people, ...ends, flag ? flag[1] : ''].join(' ').toLowerCase();
}
function planTab() {
  const list = h('div', {class: 'list'}), count = h('span', {class: 'muted small'});
  const fill = () => {
    const q = S.q.trim().toLowerCase(), rows = rowsOf(S.kind).filter(r => !q || wordsOf(S.kind, r).includes(q));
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
    h('div', {class: 'row small muted', style: 'gap:4px 14px'}, h('span', {}, '줄을 누르면 오른쪽에 열린다'), h('span', {}, '← 이 줄이 기다리는 것'), h('span', {}, '→ 이 줄을 기다리는 것'),
      h('span', {class: 'row', style: 'gap:4px 10px'}, S.st['상수']['갈래'].map(t => h('span', {style: 'white-space:nowrap'}, h('span', {class: 'dot t-' + t}), ' ' + t)))),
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
  return h('button', {class: 'item' + (S.open === no ? ' on' : ''), 'data-id': no, onclick: () => openItem(no)},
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
  if (el.hidden) { const on = document.activeElement; S.from = on && on !== document.body ? {el: on, tag: on.tagName, name: focusName(on)} : null; }
  el.replaceChildren(h('div', {class: 'row'}, h('h2', {class: 'grow'}, title), h('button', {class: 'btn', title: 'Esc', onclick: shutDrawer}, '닫기')), ...kids.flat(Infinity).filter(Boolean));
  el.hidden = false; el.scrollTop = 0; el.dataset.edited = ''; el.tabIndex = -1; el.setAttribute('role', 'dialog'); el.setAttribute('aria-label', title);
  el.focus({preventScroll: true});
}
function closeDrawer() { $('#drawer').hidden = true; S.open = null; }
const edited = () => { $('#drawer').dataset.edited = '1'; };
function mayLeave() {                                              // 옆 칸에 저장하지 않은 것이 있으면 버리기 전에 한 번 되묻는다
  const el = $('#drawer');
  if (el.hidden || el.dataset.edited !== '1') return true;
  el.dataset.edited = 'asked';
  setTimeout(() => { if (el.dataset.edited === 'asked') el.dataset.edited = '1'; }, 7000);      // 알림이 사라지면 다시 묻는다
  toast('고치던 것을 아직 저장하지 않았다 — 버리려면 한 번 더 누른다', true);
  return false;
}
function shutDrawer() {                                            // 닫고 열었던 자리로 돌아간다
  if (!mayLeave()) return;
  const from = S.from;
  closeDrawer(); S.from = null;
  return renderMain().then(() => { const again = !from ? null : from.el.isConnected ? from.el : [...document.querySelectorAll(from.tag)].find(e => focusName(e) === from.name); if (again) again.focus({preventScroll: true}); });
}
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape' || e.isComposing) return;
  if (!$('#drawer').hidden) { e.preventDefault(); shutDrawer(); }
  else if (S.tab === 'graph' && S.v3 && S.v3.link) { S.v3.link = null; renderMain(); }
  else if (S.tab === 'arch' && S.v3c && S.v3c.link) { S.v3c.link = false; renderMain(); }
});
function field(f, value) {
  const shape = f['꼴'];
  let el, get;
  if (shape === '긴글') { el = h('textarea', {value: value || ''}); get = () => el.value; }
  else if (shape === '고름') { el = pick(f['고를 것'].map(o => [o, o]), value, null, true); get = () => el.value; }
  else if (shape === '담당' && f['하나']) { el = pick(Object.keys(D()['담당']).map(k => [k, roleName(k)]), many(value)[0] || '', null, true); get = () => el.value; return {el, get, shape: '고름'}; }
  else if (shape === '여럿' || shape === '담당') {
    const opts = shape === '담당' ? Object.keys(D()['담당']).map(k => [k, roleName(k)]) : f['고를 것'].map(o => [o, o]), cur = new Set(many(value));
    el = h('div', {class: 'checks'}, opts.map(([v, t]) => h('label', {class: 'chip'}, h('input', {type: 'checkbox', checked: cur.has(v), 'data-v': v}), t)));
    get = () => [...el.querySelectorAll('input:checked')].map(c => c.dataset.v);
  }
  else if (shape === '칸') { el = pick(rowsOf('칸').map(b => [b['번호'], `${b['이름']} (${b['번호']})`]), value, null, true); get = () => el.value; }
  else if (shape === '수') { el = h('input', {type: 'number', step: 'any', value: value == null ? '' : value}); get = () => { if (el.validity.badInput) throw new Error(`'${f['이름']}'에는 숫자 하나만 적는다(예: 3 또는 2.5)`); return el.value === '' ? '' : Number(el.value); }; }      // '2-3' 은 브라우저가 빈칸으로 준다
  else if (shape === '표') { el = h('textarea', {value: JSON.stringify(value || [], null, 1)}); get = () => JSON.parse(el.value || '[]'); }
  else {
    const hint = shape === '날' ? '2027-01-15 또는 달만 2027-01' : shape === '달' ? '2027-01' : (f['고를 것'] || []).length ? f['고를 것'].join(' · ') + ' …' : '';
    el = h('input', {type: 'text', value: value == null ? '' : value, placeholder: hint}); get = () => el.value;
  }
  return {el, get, shape};
}
const same = (v, was, shape) => shape === '표' ? JSON.stringify(v) === JSON.stringify(was || []) : ['여럿', '담당'].includes(shape) ? JSON.stringify([...many(v)].sort()) === JSON.stringify([...many(was)].sort()) : String(v == null ? '' : v) === String(was == null ? '' : was);
const badField = e => e instanceof SyntaxError ? '표 칸의 JSON 이 틀렸다' : e.message;
function formFor(kind, row) {
  const spec = S.st['틀'][kind], fields = {}, el = h('div', {oninput: edited});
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
  if (!mayLeave()) return;
  S.open = no;
  let extra = null;
  if (it.kind !== '문서') { try { extra = await api('/api/item?id=' + encodeURIComponent(no)); } catch (e) { toast(e.message, true); } }
  const {kind, row} = it, form = formFor(kind, row), err = h('div', {}), L = linksOf(no), C = S.st['상수'];
  const save = () => {
    let changed;
    try { changed = form.read(false); } catch (e) { return err.replaceChildren(h('div', {class: 'err'}, badField(e))); }
    if (!Object.keys(changed).length) return toast('바뀐 칸이 없다');
    act(() => api('/api/apply', {'일': [{'일': '고침', '번호': no, '칸': changed}]}), err, no);
  };
  const linkRow = (e, other) => h('div', {class: 'row', style: 'margin-top:4px'},
    h('button', {class: 'chip', onclick: () => openItem(other)}, label(other), h('span', {class: 'muted small'}, `${(S.idx[other] || {}).kind || ''} ${other}`)),
    h('span', {class: 'via'}, e['어디'] === '이음' ? (e['뜻'] || '관련') : e['어디'] === '필요' ? '기다림' : '딸린 것'),
    h('button', {class: 'btn sm', onclick: () => mayLeave() && act(() => api('/api/apply', {'일': [e['번호'] ? {'일': '끊음', '번호': e['번호']} : {'일': '끊음', '앞': e['앞'], '뒤': e['뒤'], '어디': e['어디']}]}), err, no)}, '끊기'));
  const q = h('input', {type: 'search', placeholder: '이을 줄 찾기(이름·번호)', 'aria-label': '이을 줄 찾기'}), found = h('div', {class: 'list'});
  const dir = pick([['in', '고른 줄이 먼저 → 이 줄이 기다린다'], ['out', '이 줄이 먼저 → 고른 줄이 기다린다']], C['기다림']['뒤'].includes(kind) ? 'in' : 'out');
  const mean = h('input', {type: 'text', 'aria-label': '이음의 뜻', placeholder: '뜻 — 비우면 기다림, 적으면 자유 이음(관련 · 참고 · 메모 …)'});
  const short = h('input', {type: 'text', class: 'grow', 'aria-label': '줄임말', value: row['줄임말'] || ''});
  const rename = () => mayLeave() && act(() => api('/api/apply', {'일': [{'일': '열쇠 바꿈', '번호': no, '새 열쇠': short.value.trim()}]}), err, '담당/' + short.value.trim());
  const join = n => mayLeave() && act(() => api('/api/apply', {'일': [dir.value === 'out' ? {'일': '이음', '앞': no, '뒤': n, '뜻': mean.value.trim()} : {'일': '이음', '앞': n, '뒤': no, '뜻': mean.value.trim()}]}), err, no);
  q.oninput = () => {
    const t = q.value.trim().toLowerCase();
    found.replaceChildren();
    if (!t) return;
    Object.entries(S.idx).filter(([n, x]) => n !== no && !['문서', '이음'].includes(x.kind) && (n + ' ' + nameOf(x.kind, x.row)).toLowerCase().includes(t)).slice(0, 8)
      .forEach(([n, x]) => found.append(h('button', {class: 'item', onclick: () => join(n)}, h('span', {class: 'pill plain'}, kindWord(x.kind)), h('span', {class: 'name'}, nameOf(x.kind, x.row)), h('span', {class: 'muted small'}, n))));
  };
  const others = Object.keys(D()['담당']).filter(k => '담당/' + k !== no);
  const instead = pick(others.map(k => [k, roleName(k)]), '', null, true), withLines = h('input', {type: 'checkbox'});
  const del = twice('지우기', '정말 지우기(되돌릴 수 있다)', () => act(() => api('/api/apply', {'일': [{'일': '지움', '번호': no, '대신': instead.value || undefined, '함께': withLines.checked}]}), err, null), 'btn danger');
  const hit = extra ? extra['닿는 곳'] : null;
  openDrawer(`${kindWord(kind)} · ${nameOf(kind, row) || no}`,
    h('div', {class: 'row muted small'}, no, pill(row['상태']), kind !== '문서' && kind !== '담당' && kind !== '칸' ? h('button', {class: 'btn sm', onclick: () => { if (!mayLeave()) return; S.focus = no; const v = planView(); v.link = null; v.hide.delete(kindWord(kind)); closeDrawer(); go('graph'); }}, '연결 그림에서 보기') : null),
    form.el, h('div', {class: 'savebar'}, err, h('button', {class: 'btn pri', onclick: save}, '고친 것 저장')),
    kind === '담당' ? [h('h3', {style: 'margin-top:16px'}, '줄임말 바꾸기'), h('p', {class: 'small muted', style: 'margin:0 0 6px'}, '이 담당을 적은 곳이 모두 새 줄임말로 바뀐다.'), h('div', {class: 'row'}, short, h('button', {class: 'btn', onclick: rename}, '줄임말 바꾸기'))] : null,
    kind === '문서' || kind === '담당' || kind === '칸' ? null : [
      h('h3', {style: 'margin-top:16px'}, `먼저 있어야 하는 것 ${L['앞'].length}`), L['앞'].map(e => linkRow(e, e['앞'])),
      h('h3', {style: 'margin-top:12px'}, `이 줄을 기다리는 것 ${L['뒤'].length}`), L['뒤'].map(e => linkRow(e, e['뒤'])),
      h('h3', {style: 'margin-top:12px'}, '잇기'), h('div', {class: 'col'}, q, h('div', {class: 'row'}, dir), mean, found)],
    hit && hit['닿는 곳'].length ? [h('h3', {style: 'margin-top:16px'}, '이 줄이 바뀌면 닿는 곳'),
      h('div', {class: 'row'}, Object.entries(hit['종류별 수']).map(([k, n]) => h('span', {class: 'pill plain'}, `${kindWord(k)} ${n}`)),
        hit['요청서를 다시 볼 역할'].map(r => h('span', {class: 'pill soon'}, `${askWord()}: ${r['역할']}`))),
      h('div', {class: 'small muted'}, hit['닿는 곳'].slice(0, 6).map(r => `${kindWord(r['종류'])} '${r['이름']}'`).join(' · '))] : null,
    extra && extra['지난 일'].length ? [h('h3', {style: 'margin-top:16px'}, '지난 일'), extra['지난 일'].map(r => h('div', {class: 'small', style: 'margin-top:4px'},
      h('span', {class: 'muted'}, `${String(r['때']).slice(0, 16).replace('T', ' ')} · ${r['누가']} · ${r['어디서']}`), r['글'].map(t => h('div', {class: 'chg'}, t))))] : null,
    kind === '문서' ? null : h('div', {class: 'row', style: 'margin-top:20px'}, del,
      kind === '담당' ? h('span', {class: 'small muted'}, '쓰는 곳이 있으면 대신 맡을 담당 ', instead) : null,
      kind === '칸' ? h('label', {class: 'small muted', style: 'display:inline-flex;gap:4px;margin:0'}, withLines, '닿은 선도 함께') : null));
}
function openAdd(kind, preset, after) {
  if (!mayLeave()) return;
  const form = formFor(kind, preset || {}), err = h('div', {}), key = h('input', {type: 'text', placeholder: '줄임말(예: 구매)'});
  const save = () => {
    let values;
    try { values = form.read(true); } catch (e) { return err.replaceChildren(h('div', {class: 'err'}, badField(e))); }
    act(() => api('/api/apply', {'일': [{'일': '더함', '종류': kind, '칸': values, '열쇠': kind === '담당' ? key.value.trim() : undefined}]}), err, null)
      .then(out => { if (out && out['새 번호'] && out['새 번호'][0]) { if (after) after(); S.kind = kind; renderMain().then(() => openItem(out['새 번호'][0])); } });
  };
  openDrawer(`${kindWord(kind)} 더하기`, h('p', {class: 'muted small'}, '* 표시는 꼭 있어야 하는 칸. 글로 된 칸은 비워 두면 “아직 적지 않음”으로 들어가고, 제안에서 채우라고 알려 준다.'),
    kind === '담당' ? [h('label', {class: 'need'}, '줄임말'), key] : null, form.el, err, h('div', {class: 'row', style: 'margin-top:10px'}, h('button', {class: 'btn pri', onclick: save}, '더하기')));
}

/* ---------- 연결 그림 ---------- */
const TRACK_VAR = {'가상설계': '--dsn', '가상검정': '--chk', 'MBSE': '--mbs', '함께': '--all'};
function drawLayers(layers, edges, onClick, heads) {
  const W = 196, H = 44, GX = 64, GY = 10, top = heads ? 24 : 6, pos = table();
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
  const pre = table(), depth = table();
  for (const [a, b] of pairs) (pre[b] = pre[b] || []).push(a);
  const dep = n => depth[n] !== undefined ? depth[n] : (depth[n] = 0, depth[n] = 1 + Math.max(-1, ...(pre[n] || []).map(dep)));
  return dep;
}
function planLattice() {
  const kinds = Object.keys(KIND_SHAPE), nodes = [], dep = waitDepth(S.st['연결'].filter(e => waits(e) && S.idx[e['앞']] && S.idx[e['뒤']]).map(e => [e['앞'], e['뒤']]));
  for (const kind of kinds) for (const r of rowsOf(kind)) {
    const tr = many(r['갈래']), date = String(r[MAIN_DATE[kind]] || ''), who = many(r['누구에게'] || r['누가'])[0];
    nodes.push({id: r['번호'], group: kindWord(kind), title: nameOf(kind, r) || r['번호'], sub: `${kindWord(kind)} ${r['번호']}${r['상태'] ? ' · ' + r['상태'] : ''}${date ? ' · ' + date : ''}`,
      hue: hueOf(tr), shape: KIND_SHAPE[kind], fill: fillOf(r['상태']),
      cats: {'때': /^\d{4}-\d{2}/.test(date) ? date.slice(2, 7) : '날짜 없음', '갈래': trackCat(tr), '종류': kindWord(kind), '상태': r['상태'] || '상태 없음',
        '맡은 쪽': who ? roleName(who) : '맡은 쪽 없음', '묶음': r['묶음'] || kindWord(kind), '기다림 겹': dep(r['번호'])}});
  }
  const deep = [...new Set(nodes.map(n => n.cats['기다림 겹']))].sort((a, b) => a - b).map(d => `${d}겹`);
  for (const n of nodes) n.cats['기다림 겹'] = `${n.cats['기다림 겹']}겹`;
  return {nodes, edges: S.st['연결'].map(e => ({a: e['앞'], b: e['뒤'], free: !waits(e)})), groups: kinds.map(k => [kindWord(k), KIND_SHAPE[k]]),
    dims: {'때': null, '갈래': TRACK_ORDER, '종류': kinds.map(kindWord), '상태': DONE.concat(DOING, ['시작 전', '미정', '모름', '결과 모름', '상태 없음']), '맡은 쪽': null,
      '묶음': S.st['상수']['묶음'].concat(kinds.map(kindWord)), '기다림 겹': deep}, fills: ['갖춰짐', '진행 중', '아직']};
}
const planView = () => S.v3 || (S.v3 = v3state(['때', '갈래', '종류'], {hide: new Set(['이번 2주']), link: null}));
function graphTab() {
  const out = table();
  for (const e of S.st['연결']) (out[e['앞']] = out[e['앞']] || []).push(e);
  const reach = no => { const seen = new Set([no]), q = [no]; while (q.length) for (const e of out[q.pop()] || []) if (waits(e) && !seen.has(e['뒤'])) { seen.add(e['뒤']); q.push(e['뒤']); } return seen.size - 1; };
  const block = Object.entries(S.idx).filter(([, x]) => ['갖출 것', '정할 것', '자리'].includes(x.kind) && !['준비됨', '정함'].includes(x.row['상태']))
    .map(([n]) => [n, reach(n)]).filter(x => x[1]).sort((a, b) => b[1] - a[1]).slice(0, 10);
  if (S.focus && !S.idx[S.focus]) S.focus = null;
  const f = S.focus, v = planView(), g = planLattice(), err = h('div', {});
  if (v.link && !S.idx[v.link.from]) v.link = null;
  const choose = (id, near) => {                                  // near = 누른 자리에 겹쳐 있는 줄들
    v.near = near && near.length > 1 ? near : !near && (v.near || []).includes(id) ? v.near : [];
    if (v.link && near && near.filter(n => n !== v.link.from).length > 1) return renderMain();     // 겹쳐 있으면 어느 줄인지 고르게 한다
    if (v.link && id && id !== v.link.from) {                     // 잇는 중: 누른 줄과 잇는다
      if (!mayLeave()) return;
      const a = v.link.from, mean = v.link.mean.trim(), op = v.link.dir === 'in' ? {'일': '이음', '앞': id, '뒤': a, '뜻': mean} : {'일': '이음', '앞': a, '뒤': id, '뜻': mean};
      v.link = null; v.near = []; S.focus = a;
      return act(() => api('/api/apply', {'일': [op]}), null, null);
    }
    if (id === null) { if (!v.link && S.focus) { S.focus = null; renderMain(); } return; }
    if (id === S.focus && !v.link) return openItem(id);
    S.focus = id; renderMain();
  };
  const view = lattice3d({...g, st: v, sel: f, label: '세 축에 줄 세운 연결 그림', onSelect: choose, redraw: renderMain, linking: !!v.link, arrow: '화살표 = 기다리는 쪽 · 점선 = 자유 이음'});
  const around = (v.near || []).filter(n => S.idx[n] && n !== (v.link ? v.link.from : f));
  const nearRow = around.length ? h('div', {class: 'row small', style: 'margin-top:8px'}, h('span', {class: 'muted'}, v.link ? '겹쳐 있다 — 이을 줄을 고른다' : '같은 자리에 겹친 줄'),
    around.map(n => h('button', {class: 'chip', onclick: () => choose(n)}, v3symbol(KIND_SHAPE[S.idx[n].kind] || 'circle', '함께', 'full', 11), label(n)))) : null;
  // ---- 고른 줄: 잇기·끊기
  let panel = h('div', {class: 'card', style: 'margin-top:8px'}, h('span', {class: 'muted'}, '그림에서 줄을 누르면 여기에서 잇고 끊는다. 아래 순위의 이름을 눌러도 된다.'));
  if (f) {
    const it = S.idx[f], L = linksOf(f);
    const chip = (e, other) => h('span', {class: 'row', style: 'gap:2px'}, h('button', {class: 'chip', onclick: () => choose(other)}, v3symbol(KIND_SHAPE[(S.idx[other] || {}).kind] || 'circle', '함께', 'full', 11), label(other)),
      h('button', {class: 'btn sm', title: '이 연결을 끊는다', onclick: () => act(() => api('/api/apply', {'일': [e['번호'] ? {'일': '끊음', '번호': e['번호']} : {'일': '끊음', '앞': e['앞'], '뒤': e['뒤'], '어디': e['어디']}]}), err, null)}, '끊기'));
    const dir = v.link ? pick([['out', '고른 줄이 먼저 → 누를 줄이 기다린다'], ['in', '누를 줄이 먼저 → 고른 줄이 기다린다']], v.link.dir, x => { v.link.dir = x; }) : null;
    const mean = v.link ? h('input', {type: 'text', class: 'grow', style: 'min-width:220px', 'aria-label': '이음의 뜻', value: v.link.mean, placeholder: '뜻 — 비우면 기다림, 적으면 자유 이음(관련·참고 …)', oninput: e => { v.link.mean = e.target.value; }}) : null;
    panel = h('div', {class: 'card', style: 'margin-top:8px'},
      h('div', {class: 'row'}, h('span', {class: 'pill plain'}, kindWord(it.kind)), h('b', {style: 'color:var(--ink)'}, nameOf(it.kind, it.row) || f), h('span', {class: 'muted small num'}, f), pill(it.row['상태']), h('span', {class: 'grow'}),
        h('button', {class: 'btn sm', onclick: () => openItem(f)}, '열어서 고치기'),
        v.link ? h('button', {class: 'btn sm', onclick: () => { v.link = null; renderMain(); }}, '잇기 그만') : h('button', {class: 'btn pri sm', onclick: () => { v.link = {from: f, dir: S.st['상수']['기다림']['뒤'].includes(it.kind) ? 'in' : 'out', mean: ''}; renderMain(); }}, '이 줄에서 잇기')),
      v.link ? h('div', {class: 'note row', style: 'margin-top:6px'}, '이을 줄을 누른다(그림이나 아래 순위에서) →', dir, mean) : null,
      h('div', {class: 'row', style: 'margin-top:8px;align-items:flex-start'}, h('span', {class: 'small muted lead', style: 'min-width:150px'}, `먼저 있어야 하는 것 ${L['앞'].length}`), h('div', {class: 'row grow'}, L['앞'].map(e => chip(e, e['앞'])))),
      h('div', {class: 'row', style: 'margin-top:6px;align-items:flex-start'}, h('span', {class: 'small muted lead', style: 'min-width:150px'}, `이 줄을 기다리는 것 ${L['뒤'].length}`), h('div', {class: 'row grow'}, L['뒤'].map(e => chip(e, e['뒤'])))), err);
  }
  // ---- 고른 줄의 앞뒤를 펼친 그림
  let flat = null;
  if (f) {
    const inn = table(), CAP = 9, layers = [[], [], [f], [], []], seen = new Set([f]), edges = [];
    for (const e of S.st['연결']) (inn[e['뒤']] = inn[e['뒤']] || []).push(e);
    const grow = (from, map, key, col) => { for (const n of from) for (const e of map[n] || []) { const o = e[key]; if (S.idx[o] && !seen.has(o)) { seen.add(o); layers[col].push(o); } } };
    grow([f], inn, '앞', 1); grow(layers[1], inn, '앞', 0); grow([f], out, '뒤', 3); grow(layers[3], out, '뒤', 4);
    const node = no => { const x = S.idx[no], r = x.row, d = r[MAIN_DATE[x.kind]]; return {id: no, title: nameOf(x.kind, r) || no, tip: `${nameOf(x.kind, r)} (${kindWord(x.kind)} ${no})`, track: many(r['갈래'])[0],
      sub: `${kindWord(x.kind)}${r['상태'] ? ' · ' + r['상태'] : ''}${d ? ' · ' + d : ''}`, on: no === f}; };
    const shown = layers.map((l, c) => l.length > CAP ? l.slice(0, CAP - 1).map(node).concat([{id: 'more' + c, title: `밖에 ${l.length - CAP + 1}개`, sub: '고른 줄을 바꾸면 보인다', more: true, ghost: true}]) : l.map(node));
    const vis = new Set(shown.flat().map(n => n.id));
    for (const e of S.st['연결']) if (vis.has(e['앞']) && vis.has(e['뒤'])) edges.push({a: e['앞'], b: e['뒤'], free: !waits(e), hot: e['앞'] === f || e['뒤'] === f, label: e['어디'] === '이음' ? (e['뜻'] || '관련') : e['어디'] === '필요' ? '기다림' : '딸린 것'});
    const keep = shown.map((l, c) => l.length || c === 2), heads = ['두 걸음 앞', '먼저 있어야 하는 것', '고른 줄(한 번 더 누르면 열린다)', '이것을 기다리는 것', '두 걸음 뒤'];
    flat = [h('h2', {style: 'margin-top:18px'}, '고른 줄의 앞뒤(펼친 그림)'), h('p', {class: 'muted small'}, '왼쪽 = 먼저 있어야 하는 것, 오른쪽 = 기다리는 것 · 점선 = 자유 이음'),
      drawLayers(shown.filter((l, c) => keep[c]), edges, choose, heads.filter((t, c) => keep[c]))];
  }
  const max = block.length ? block[0][1] : 1;
  return [
    h('h2', {}, '연결 — 세 축에 줄 세운 3D 그림'), h('p', {class: 'muted small'}, '계획의 줄을 세 가지 기준(가로·세로·깊이)에 맞춰 줄 세우고, 그 사이의 연결을 본다. 기준은 바꿀 수 있다. 줄을 고른 뒤 ‘이 줄에서 잇기’를 누르고 다른 줄을 누르면 이어진다.'),
    view, nearRow, panel,
    h('h2', {style: 'margin-top:18px'}, '가장 많은 일을 막고 있는 것'), h('p', {class: 'muted small'}, '아직 갖추지 못한 것 가운데, 연결을 따라 기다리는 일이 많은 순서. 누르면 위 그림에서 고른다.'),
    h('div', {class: 'card bars'}, block.length ? block.map(([n, c]) => [h('button', {class: 'btn sm', style: 'text-align:left;white-space:normal', onclick: () => choose(n)}, label(n)),
      h('div', {}, h('div', {class: 'bar', style: `width:${Math.round(100 * c / max)}%`})), h('span', {class: 'small num'}, `${c}곳이 기다림`)]) : h('span', {class: 'muted'}, '막고 있는 것이 없다')),
    flat];
}

/* ---------- 바뀐 것 ---------- */
async function changesTab() {
  const r = await api('/api/changes?limit=' + (S.most || 80)), err = h('div', {}), left = r['모두'] - r['묶음'].length;
  const half = new Set(r['묶음'].filter(b => many(b['건너뜀']).length && !b['되돌려짐']).map(b => b['되돌린 묶음']));      // 되돌렸지만 다 되돌리지는 못한 묶음
  return [h('h2', {}, '바뀐 것'), h('p', {class: 'muted small'}, S.st['한 파일'] ? '화면·글로 고친 것, 제안을 받아들인 것, 파일을 불러와 바뀐 것이 모두 남는다. 묶음마다 되돌릴 수 있다.' : '화면·글·음성으로 고친 것, 제안을 받아들인 것, 파일을 직접 고친 것(손으로 또는 코딩 에이전트가)이 모두 남는다. 묶음마다 되돌릴 수 있다.'), err,
    r['묶음'].length ? r['묶음'].map(b => h('div', {class: 'card', style: 'margin-top:8px'},
      h('div', {class: 'row'}, h('span', {class: 'num'}, String(b['때']).slice(0, 16).replace('T', ' ')), h('span', {}, b['누가']), h('span', {class: 'via'}, b['어디서']),
        b['되돌려짐'] ? h('span', {class: 'pill plain'}, '되돌려짐') : half.has(b['묶음']) ? h('span', {class: 'pill soon'}, '일부만 되돌림') : null, h('span', {class: 'grow'}),
        b['되돌려짐'] ? null : h('button', {class: 'btn sm', onclick: () => act(() => api('/api/undo', {'묶음': b['묶음']}), err, null)}, '되돌리기')),
      b['까닭'] ? h('div', {class: 'small muted'}, b['까닭']) : null, many(b['건너뜀']).map(t => h('div', {class: 'note', style: 'margin:4px 0'}, '되돌리지 못한 것 — ' + t)), b['글'].map(t => h('div', {class: 'chg'}, t)),
      Object.keys(b['피드백']['닿는 곳']).length || b['피드백']['요청서를 다시 볼 역할'].length ? h('div', {class: 'row small', style: 'margin-top:6px'}, h('span', {class: 'muted'}, '닿는 곳'),
        Object.entries(b['피드백']['닿는 곳']).map(([k, n]) => h('span', {class: 'pill plain'}, `${kindWord(k)} ${n}`)), b['피드백']['요청서를 다시 볼 역할'].map(x => h('span', {class: 'pill soon'}, `${askWord()}: ${x}`))) : null))
      : h('p', {class: 'muted'}, '아직 바뀐 것이 없다'),
    left > 0 ? h('button', {class: 'btn', style: 'margin-top:10px', onclick: () => { S.most = (S.most || 80) + 80; renderMain(); }}, `더 보기(남은 ${left}묶음)`) : null];
}

/* ---------- 제안 · 풀 것 ---------- */
async function sugTab() {
  const all = S.closed ? await api('/api/suggestions?closed=1') : null, items = all ? all['제안'] : S.st['제안'], err = h('div', {}), open = items.filter(s => s['상태'] === '열림').length;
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
      s['상태'] === '열림' ? h('button', {class: 'btn sm', onclick: () => act(() => api('/api/suggest/dismiss', {'열쇠': s['열쇠']}), err, null)}, '넘김')
        : s['상태'] === '받아들임' && s['규칙'] !== '에이전트 제안' ? h('span', {class: 'small muted'}, '되돌리려면 ‘바뀐 것’ 탭에서 그 묶음을 되돌린다') : h('button', {class: 'btn sm', onclick: () => act(() => api('/api/suggest/reopen', {'열쇠': s['열쇠']}), err, null)}, '다시 열기')), box); };
  const groups = [[3, '막힘·늦음'], [2, '확인할 것'], [1, '손볼 것']].map(([lv, t]) => [t, items.filter(s => s['세기'] === lv)]).filter(g => g[1].length);
  const notes = all ? all['풀 것'] : S.st['풀 것'], waiting = notes.filter(n => n['상태'] === '열림').length;
  return [h('div', {class: 'row'}, h('h2', {class: 'grow'}, `제안 ${open}`, items.length > open ? h('span', {class: 'small muted'}, ` · 끝난 것 ${items.length - open}`) : null), h('label', {class: 'chip'}, h('input', {type: 'checkbox', checked: S.closed, onchange: e => { S.closed = e.target.checked; renderMain(); }}), '끝난 것도 보기')),
    h('p', {class: 'muted small'}, `${S.st['한 파일'] ? '규칙이 자료에서 찾은 것.' : '규칙이 자료에서 찾은 것과 코딩 에이전트가 보낸 것.'} 제안은 제안일 뿐이고, 버튼을 눌러야 자료가 바뀐다.`), err,
    groups.length ? groups.map(([t, list]) => [h('div', {class: 'grp'}, `${t} ${list.length}`), list.map(one)]) : h('p', {class: 'muted'}, '열린 제안이 없다'),
    h('h2', {id: 'notes', style: 'margin-top:20px;scroll-margin-top:60px'}, `풀 것 ${waiting}`, notes.length > waiting ? h('span', {class: 'small muted'}, ` · 닫은 것 ${notes.length - waiting}`) : null), h('p', {class: 'muted small'}, S.st['한 파일'] ? '규칙이 못 읽은 말. ‘코딩 세션에 넘길 글’에 담아 코딩 에이전트에게 준다.' : '규칙이 못 읽은 말. 코딩 에이전트가 읽고 제안으로 돌려준다(MCP: plan_notes → plan_suggest → plan_note_done).'),
    notes.length ? notes.map(n => h('div', {class: 'card row', style: 'margin-top:6px'}, h('span', {class: 'grow'}, n['글'], h('div', {class: 'small muted'}, `${n['번호']} · ${clockOf(n['때'])} · ${n['누가']} · ${n['어디서']}${n['상태'] === '열림' ? '' : ` · ${n['상태']}${n['어떻게'] ? ' — ' + n['어떻게'] : ''}`}`)),
      n['상태'] === '열림' ? twice('닫기', '정말 닫기', async () => { try { await api('/api/note/done', {'번호': n['번호'], '어떻게': '화면에서 닫음'}); toast(`${n['번호']} 을 닫았다(‘끝난 것도 보기’에서 다시 열 수 있다)`); await load(true); } catch (x) { toast(x.message, true); } })
        : h('button', {class: 'btn sm', onclick: async () => { try { await api('/api/note/reopen', {'번호': n['번호']}); toast(`${n['번호']} 을 다시 열었다`); await load(true); } catch (x) { toast(x.message, true); } }}, '다시 열기'))) : h('p', {class: 'muted'}, '풀 것이 없다')];
}

/* ---------- 아카이브 ---------- */
const binWord = () => S.st['한 파일'] ? '휴지통으로 옮겼다 — 아카이브 맨 아래에서 되살릴 수 있다' : '휴지통으로 옮겼다 — 작업판 자료 폴더의 아카이브/휴지통 에 파일로 남는다';
async function archTab() {
  const a = await api('/api/archive'), cards = a['카드'], T = a['카드 틀'], err = h('div', {}), binned = binWord();
  S.arch = a;
  const shown = cards.filter(c => !S.cardKind || c['종류'] === S.cardKind), byName = table(cards.map(c => [c['이름'], c]));
  const tile = c => h('button', {class: 'card', style: 'text-align:left;cursor:pointer', onclick: () => openCard(c['이름'])},
    h('div', {class: 'row'}, h('span', {class: 'pill plain'}, c['종류']), pill(c['실제']), h('span', {class: 'small muted'}, c['상태']), c['깨진 판'] ? h('span', {class: 'pill late'}, `파일이 깨짐(판 ${c['깨진 판'].join(', ')})`) : null),
    h('div', {class: 'name', style: 'color:var(--ink);font-weight:600;margin-top:4px'}, c['제목']), h('div', {class: 'small muted num'}, `${c['이름']} · 판 ${c['판']} · ${c['판 목록'].length}판`),
    h('div', {class: 'small', style: 'margin-top:4px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden'}, c['설명']),
    c['쓰는 것'].length ? h('div', {class: 'small muted'}, '쓰는 것: ' + c['쓰는 것'].join(', ')) : null, c['이은 줄'].length ? h('div', {class: 'small muted'}, '이은 줄: ' + c['이은 줄'].map(label).join(', ')) : null);
  // 카드 연결 그림(3D): 계획의 줄 → 그 줄에 쓰는 카드 → 그 카드를 쓰는 카드
  const CARD_SHAPE = {'agent': 'star', '도구': 'diamond', '프로그램': 'square', '일의 흐름': 'hex', '계획의 줄': 'circle'};
  const pairs = cards.flatMap(c => c['쓰는 것'].filter(u => byName[u]).map(u => ['card:' + u, 'card:' + c['이름']]));
  const dep = waitDepth(pairs), extraKeys = table();
  for (const c of cards) for (const [k, val] of Object.entries(c['그 밖'] || {})) (extraKeys[k] = extraKeys[k] || []).push(val);
  // 축으로 쓸 만한 칸: 카드 3장 넘게 적었고, 값이 모두 짧은 글이며, 서로 다른 값이 2~8가지인 것
  const extra = Object.keys(extraKeys).filter(k => { const v = extraKeys[k], kinds = new Set(v).size; return v.length >= 3 && kinds >= 2 && kinds <= 8 && v.every(x => typeof x === 'string' && x && x.length <= 16); });
  const cnodes = cards.map(c => ({id: 'card:' + c['이름'], group: c['종류'], title: c['제목'], sub: `${c['종류']} · ${c['실제']} · ${c['상태']}`, hue: hueOf(c['갈래']), shape: CARD_SHAPE[c['종류']],
    fill: c['실제'] === '있음' ? 'full' : c['실제'] === '자리만 있음' ? 'half' : 'none',
    cats: {'종류': c['종류'], '실제': c['실제'], '상태': c['상태'], '갈래': trackCat(c['갈래']), '쓰는 겹': `${dep('card:' + c['이름'])}겹`, ...Object.fromEntries(extra.map(k => [k, (c['그 밖'] || {})[k] || '적지 않음']))}}));
  const planIds = [...new Set(cards.flatMap(c => c['이은 줄']))].filter(n => S.idx[n]);
  for (const n of planIds) { const x = S.idx[n], tr = many(x.row['갈래']), by = cards.filter(c => c['이은 줄'].includes(n));
    const vote = k => { const count = table(); for (const c of by) { const val = (c['그 밖'] || {})[k]; if (typeof val === 'string' && val) count[val] = (count[val] || 0) + 1; }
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
    if (!mayLeave()) return;
    closeDrawer();                                                 // 열어 둔 카드는 앞의 판이라, 그대로 저장하면 지금 이은 것이 사라진다
    try {
      const c = await api('/api/card?name=' + encodeURIComponent(card));
      if (add && c[key].includes(value)) { vc.link = false; vc.near = []; toast('이미 이어져 있다'); return renderMain(); }
      c[key] = add ? [...new Set(c[key].concat([value]))] : c[key].filter(x => x !== value);
      const r = await api('/api/card/save', {'카드': c, '메모': `그림에서 ${add ? '이음' : '끊음'}: ${value}`});
      toast(`'${r['제목']}' 판 ${r['판']} — ‘${key}’${add ? '에 넣었다' : '에서 뺐다'}`); vc.link = false; vc.near = []; await renderMain();
    } catch (e) { toast(e.message, true); }
  };
  const chooseCard = (id, near) => {
    vc.near = near && near.length > 1 ? near : !near && (vc.near || []).includes(id) ? vc.near : [];
    if (vc.link && vc.sel && near && near.filter(n => n !== vc.sel).length > 1) return renderMain();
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
  const caround = (vc.near || []).filter(n => n !== vc.sel).map(n => cnodes.find(x => x.id === n)).filter(Boolean);
  const cnear = caround.length ? h('div', {class: 'row small', style: 'margin-top:8px'}, h('span', {class: 'muted'}, vc.link ? '겹쳐 있다 — 이을 것을 고른다' : '같은 자리에 겹친 것'),
    caround.map(n => h('button', {class: 'chip', onclick: () => chooseCard(n.id)}, v3symbol(n.shape, '함께', 'full', 11), n.title))) : null;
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
      isCard ? h('div', {class: 'row', style: 'margin-top:8px'}, h('span', {class: 'small muted lead', style: 'min-width:120px'}, `쓰는 것 ${c['쓰는 것'].length}`),
        c['쓰는 것'].map(u => rel(byName[u] ? byName[u]['제목'] : u, () => byName[u] ? chooseCard('card:' + u) : toast(`'${u}' 카드는 아직 없다`), () => relate(c['이름'], '쓰는 것', u, false)))) : null,
      isCard ? h('div', {class: 'row', style: 'margin-top:6px'}, h('span', {class: 'small muted lead', style: 'min-width:120px'}, `이은 줄 ${c['이은 줄'].length}`),
        c['이은 줄'].map(n => rel(label(n), () => chooseCard(n), () => relate(c['이름'], '이은 줄', n, false)))) : null,
      h('div', {class: 'row', style: 'margin-top:6px'}, h('span', {class: 'small muted lead', style: 'min-width:120px'}, `${isCard ? '이것을 쓰는 카드' : '이 줄에 쓰는 카드'} ${usedBy.length}`),
        usedBy.map(o => rel(o['제목'], () => chooseCard('card:' + o['이름']), null))));
  }
  const snapName = h('input', {type: 'text', placeholder: '사진 이름(예: 1차 점검 전)'}), snapNote = h('input', {type: 'text', placeholder: '메모'});
  const cmp = h('div', {});
  return [h('div', {class: 'row'}, h('h2', {class: 'grow'}, `설계 카드 ${cards.length}`), h('button', {class: 'btn pri', onclick: () => openCard(null)}, '+ 카드 더하기')),
    h('p', {class: 'muted small'}, '일에 실제로 쓸 agent · 도구(MCP 등) · 프로그램 · 일의 흐름을 적어 두는 곳. 칸을 자유롭게 더할 수 있고, 저장할 때마다 새 판이 남아 예전 판을 다시 불러올 수 있다.'),
    h('div', {class: 'row', style: 'margin:6px 0 10px'}, [''].concat(T['종류']).map(k => h('button', {class: 'chip', 'aria-pressed': S.cardKind === k ? 'true' : 'false', onclick: () => { S.cardKind = k; renderMain(); }}, k || '모두', h('span', {class: 'muted num'}, cards.filter(c => !k || c['종류'] === k).length)))),
    h('div', {class: 'cards'}, shown.map(tile)), err,
    h('h2', {style: 'margin-top:20px'}, '카드 연결 — 세 축에 줄 세운 3D 그림'), h('p', {class: 'muted small'}, '카드와, 카드가 쓰이는 계획의 줄을 세 기준에 줄 세워 본다. 화살표는 쓰이는 것 → 쓰는 것. 카드의 ‘그 밖’에 같은 이름의 칸을 두 장 넘게 적으면 그 칸도 기준으로 고를 수 있다.'),
    cview, cnear, cpanel,
    h('h2', {style: 'margin-top:20px'}, `계획 사진 ${a['사진'].length}`), h('p', {class: 'muted small'}, '지금 계획 전체를 이름 붙여 저장해 두고, 나중에 견주거나 그때로 되돌린다. 불러오기 전에 지금 것을 자동으로 저장한다.'),
    h('div', {class: 'row'}, snapName, snapNote, h('button', {class: 'btn pri', onclick: async () => { try { await api('/api/snap/save', {'이름': snapName.value, '메모': snapNote.value}); toast('계획 사진을 찍었다'); renderMain(); } catch (e) { toast(e.message, true); } }}, '지금 계획 사진 찍기')), cmp,
    h('div', {class: 'tablewrap'}, h('table', {}, h('tr', {}, ['때', '이름', '누가', '줄 수', ''].map(t => h('th', {}, t))), a['사진'].map(s => h('tr', {},
      h('td', {class: 'num'}, String(s['때']).slice(0, 16).replace('T', ' ')), h('td', {}, s['이름'], s['자동'] ? h('span', {class: 'pill plain', style: 'margin-left:6px'}, '자동') : null, s['메모'] ? h('div', {class: 'small muted'}, s['메모']) : null),
      h('td', {}, s['누가']), h('td', {class: 'small num'}, ['갖출 것', '작업', '연결'].filter(k => k in s['수']).map(k => `${k} ${s['수'][k]}`).join(' · ')),
      h('td', {}, h('div', {class: 'row'}, h('button', {class: 'btn sm', onclick: async () => { try { const r = await api('/api/snap/compare?key=' + encodeURIComponent(s['열쇠'])); cmp.replaceChildren(h('div', {class: 'card', style: 'margin:8px 0'}, h('div', {class: 'small muted'}, `'${s['이름']}' 뒤로 바뀐 것 ${r['글'].length}개`), r['글'].slice(0, 40).map(t => h('div', {class: 'chg'}, t)))); } catch (e) { toast(e.message, true); } }}, '지금과 견주기'),
        twice('불러오기', '정말 불러오기', () => act(async () => { const r = await api('/api/snap/load', {'열쇠': s['열쇠']}); forget(); return r; }, err, null)),
        twice('휴지통', '정말 휴지통으로', async () => { try { await api('/api/snap/remove', {'열쇠': s['열쇠']}); toast(binned); renderMain(); } catch (x) { toast(x.message, true); } }))))))),
    S.st['한 파일'] && S.st['한 파일']['지우기 전'] ? [h('h2', {style: 'margin-top:20px'}, '지우기 전 것'), h('div', {class: 'card row', style: 'margin-top:6px'}, h('span', {class: 'grow'}, "'처음으로'를 누르거나 파일을 불러오기 전에 하던 것. 맨 위의 ‘지우기 전으로’를 누르면 되살아난다."),
      twice('버리기', '정말 버리기(되살릴 수 없다)', () => act(() => api('/local/forget', {}), err), 'btn sm danger'))] : null,
    a['휴지통'] && a['휴지통'].length ? [h('h2', {style: 'margin-top:20px'}, `휴지통 ${a['휴지통'].length}`),
      a['휴지통'].map(t => h('div', {class: 'card row', style: 'margin-top:6px'}, h('span', {class: 'pill plain'}, t['무엇']), h('span', {class: 'grow'}, t['이름'], h('span', {class: 'small muted'}, ` · ${String(t['때']).slice(0, 16).replace('T', ' ')}`)),
        h('button', {class: 'btn sm', onclick: () => act(() => api('/local/revive', {'열쇠': t['열쇠']}), err)}, '되살리기'))),
      h('div', {class: 'row', style: 'margin-top:6px'}, twice('휴지통 비우기', '정말 비우기(되살릴 수 없다)', () => act(() => api('/local/empty', {}), err), 'btn sm danger'))] : null];
}
async function openCard(name, version) {
  const T = S.arch['카드 틀'];
  if (!version && !mayLeave()) return;
  S.open = null;
  let c = {'종류': 'agent', '상태': '구상', '실제': '없음', '갈래': [], '쓰는 것': [], '이은 줄': [], '그 밖': {}, '판 목록': []};
  if (name) { try { c = await api(`/api/card?name=${encodeURIComponent(name)}${version ? '&version=' + encodeURIComponent(version) : ''}`); } catch (e) { return toast(e.message, true); } }
  const F = {}, err = h('div', {}), el = h('div', {oninput: edited}), plain = v => typeof v === 'string' && !v.includes('\n') ? v : JSON.stringify(v);
  const add = (key, node, get, lab, need) => { F[key] = {get, was: JSON.stringify(get())}; el.append(h('label', {class: need ? 'need' : ''}, lab || key), node); };
  const text = (key, lab, need, ph) => { const i = h(String(c[key] || '').includes('\n') ? 'textarea' : 'input', {type: 'text', value: c[key] || '', placeholder: ph || '', readOnly: key === '이름' && !!name}); add(key, i, () => i.value, lab, need); };      // 줄바꿈이 든 값은 긴 칸으로(한 줄 칸은 줄바꿈을 지운다)
  const area = (key, lab, val) => { const i = h('textarea', {value: val !== undefined ? val : (c[key] || '')}); add(key, i, () => i.value, lab); return i; };
  const sel = (key, opts, blank, need, lab) => { const i = pick(opts.map(o => [o, o]), c[key] || '', null, blank); add(key, i, () => i.value, lab || key, need); };
  text('이름', '이름(영문 소문자·숫자·붙임표)', true, 'rfq-reader'); text('제목', '제목', true); sel('종류', T['종류'], false, true); sel('상태', T['상태'], false, true); sel('실제', T['실제'], false, true);
  area('설명');
  const tr = field({'꼴': '여럿', '고를 것': S.st['상수']['갈래']}, c['갈래']); add('갈래', tr.el, tr.get);
  const owner = pick(Object.keys(D()['담당']).map(k => [k, roleName(k)]), c['맡은 이'] || '', null, true); add('맡은 이', owner, () => owner.value);
  sel('자료 등급', T['자료 등급'], true, false, '다루는 자료의 등급(이 카드가 아니라, 쓸 때 넣고 받는 자료)');
  const uses = h('input', {type: 'text', value: (c['쓰는 것'] || []).join(', '), placeholder: '다른 카드 이름을 쉼표로(예: planboard-mcp, rfq-loop)'}); add('쓰는 것', uses, () => uses.value.split(',').map(s => s.trim()).filter(Boolean), '쓰는 것(다른 카드)');
  const lines = h('input', {type: 'text', value: (c['이은 줄'] || []).join(', '), placeholder: '계획 줄 번호를 쉼표로(예: 장비-1, 작업-6)'}); add('이은 줄', lines, () => lines.value.split(',').map(s => s.trim()).filter(Boolean), '이은 줄(계획의 번호)');
  text('부르는 법'); text('사람이 승인할 곳'); text('있는 곳'); area('메모');
  const tables = ['입력', '출력', '단계', '도구 목록'].map(k => [k, area(k, `${k} (JSON 줄 목록 — 예: [{"이름":"rfq","꼴":"string","꼭":"Y","설명":"…"}])`, JSON.stringify(c[k] || [], null, 1))]);
  const extra = area('그 밖', "그 밖의 칸 — 한 줄에 '칸 이름: 값' (자유롭게 더한다)", Object.entries(c['그 밖'] || {}).map(([k, v]) => `${k}: ${plain(v)}`).join('\n'));
  const note = h('input', {type: 'text', placeholder: '이번 판에서 바꾼 것(판 메모)'});
  const read = () => {
    const kept = k => name && JSON.stringify(F[k].get()) === F[k].was && k in c;      // 건드리지 않은 칸은 있던 값 그대로 보낸다(꼴이 바뀌지 않게)
    const card = Object.fromEntries(Object.entries(F).map(([k, f]) => [k, kept(k) ? c[k] : f.get()]));
    for (const [k] of tables) if (!kept(k)) card[k] = JSON.parse(card[k] || '[]');
    if (!kept('그 밖')) card['그 밖'] = Object.fromEntries(extra.value.split('\n').map(l => l.split(/:(.*)/s)).filter(p => p[0].trim()).map(p => {
      const k = p[0].trim(), v = (p[1] || '').trim(), old = Object.hasOwn(c['그 밖'], k) ? c['그 밖'][k] : undefined;
      return [k, old === undefined ? v : plain(old) === v ? old : plain(old) !== old ? JSON.parse(v) : v];      // 글이 아니던 값(목록·수)은 고친 뒤에도 그 꼴로
    }));
    return card;
  };
  const save = async () => {
    let card;
    const fail = text => { err.replaceChildren(h('div', {class: 'err'}, text)); err.scrollIntoView({block: 'nearest'}); };
    try { card = read(); } catch (e) { return fail('입력·출력·단계·도구 목록 칸이나, 목록·수를 적어 둔 ‘그 밖의 칸’의 JSON 이 틀렸다'); }
    if (!name && S.arch['카드'].some(o => o['이름'] === String(card['이름']).trim())) return fail(`'${card['이름'].trim()}' 카드가 이미 있다 — 그 카드를 열어 고치거나 다른 이름을 쓴다`);
    try {
      const last = name ? (await api('/api/card?name=' + encodeURIComponent(name)))['판 목록'] : [];
      if (last.length > c['판 목록'].length) return fail(`이 카드에 그 사이 새 판(${last[last.length - 1]})이 저장됐다 — 적은 것을 복사해 두고, 카드를 다시 열어 고친다`);
      const r = await api('/api/card/save', {'카드': card, '메모': note.value}); toast(`'${r['제목']}' 판 ${r['판']} 으로 저장했다`); $('#drawer').dataset.edited = ''; await renderMain(); await openCard(r['이름']);
    } catch (e) { fail(e.message); }
  };
  const other = c['판 목록'].length > 1 ? pick(c['판 목록'].map(v => [v, v]), c['판'], v => { if (mayLeave()) openCard(name, v); else other.value = c['판']; }) : null;
  openDrawer(name ? `카드 · ${c['제목']}` : '카드 더하기',
    name ? h('div', {class: 'row small muted'}, `판 ${c['판']}`, c['저장한 때'] ? ` · ${String(c['저장한 때']).slice(0, 16).replace('T', ' ')} · ${c['저장한 이'] || ''}` : '', c['판 메모'] ? ` · ${c['판 메모']}` : '',
      other ? h('span', {class: 'row'}, '다른 판 불러오기', other) : null) : null,
    el, h('label', {}, '판 메모'), note, err,
    h('div', {class: 'savebar row'}, h('button', {class: 'btn pri', onclick: save}, name ? '새 판으로 저장' : '저장'),
      name ? h('button', {class: 'btn', onclick: async () => { try { const r = await api('/api/card/export', {'이름': name});
        err.replaceChildren(...(r['내용'] ? r['내용'].map(([file, text]) => h('div', {class: 'card', style: 'margin-top:8px'}, h('div', {class: 'row'}, h('b', {class: 'grow'}, file), h('button', {class: 'btn sm', onclick: async () => { try { toast((await api('/local/save', {'이름': file, '글': text}))['글'].join('\n')); } catch (e) { toast(e.message, true); } }}, '내려받기'), h('button', {class: 'btn sm', onclick: () => copyText(text)}, '복사')), h('pre', {}, text)))
          : [h('div', {class: 'note'}, 'registry 양식으로 작업판 폴더 안에 썼다(진짜 registry/ 로 옮기는 것은 직접):\n' + r['쓴 파일'].join('\n'))])); err.scrollIntoView({block: 'nearest'}); } catch (e) { toast(e.message, true); } }}, 'registry 양식으로 내보내기') : null,
      name ? twice('휴지통으로', '정말 휴지통으로', async () => { try { await api('/api/card/remove', {'이름': name}); toast(binWord()); closeDrawer(); renderMain(); } catch (x) { toast(x.message, true); } }, 'btn danger') : null));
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

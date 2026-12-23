'use strict';
/* 한 파일 판(HTML 하나)의 뒤쪽 — 파이썬 서버가 하던 일을 브라우저 안에서 그대로 한다.
   검사 · 고치기 · 앞뒤 견주기 · 되돌리기 · 글 읽기 · 제안 · 설계 카드 · 계획 사진.

   · 표(종류 · 칸 · 상태 말 · 글 읽기 낱말과 식)는 만들 때 파이썬에서 넣어 준다(seed['표']). 여기에는 셈만 있다.
     셈을 고칠 때는 파이썬과 여기를 같이 고친다 — 둘이 같은지는 tests/test_onefile.py 가 같은 일을 시켜 견준다.
   · 고친 것은 이 브라우저의 저장 자리(localStorage)에만 둔다. 밖으로 보내는 길은 HTML 머리의 규칙(CSP)이 막는다.
   · 함수 이름은 파이썬 쪽을 따른다: store.do → doOne · store.diff → diff · parse.one → one …

   planboardLocal(env) → (주소, 몸통) => 답      app.js 의 api() 가 fetch 대신 이것을 부른다
     env = {seed, storage: {get, set, del}, kept(저장되나), now()(Date), hex(글자 수), save(이름, 글, 꼴)} */
function planboardLocal(env) {
  const T = env.seed['표'], K = T['틀'], P = T['글'], C = T['카드'];
  const KINDS = Object.keys(K), LINK_KEYS = T['연결 칸'], TRACKS = T['갈래'];
  const OPEN = '열림', DONE = '받아들임', PASSED = '넘김', OLD = '낡음';

  /* ---------------------------------------------------------------- 파이썬과 같은 셈 */
  class Wrong extends Error {}                                     // 고칠 사람이 읽는 틀림(화면에 그대로 보인다)
  class Odd extends Error {}                                       // 자료의 꼴이 틀림(파이썬의 KeyError · TypeError …)
  const isList = Array.isArray, isDict = x => x !== null && typeof x === 'object' && !isList(x), isNum = x => typeof x === 'number';
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const dict = o => { if (!isDict(o)) throw new Odd('묶음({ })이어야 할 자리에 다른 것이 있다'); return o; };
  const at = (o, k) => has(dict(o), k) && o[k] !== undefined ? o[k] : null;                          // 없으면 null
  const must = (o, k) => { if (!has(dict(o), k)) throw new Odd(`'${k}'가 없다`); return o[k]; };     // 없으면 틀림
  const put = (o, k, v) => { if (k === '__proto__') Object.defineProperty(o, k, {value: v, enumerable: true, configurable: true, writable: true}); else o[k] = v; };
  const yes = x => isList(x) ? x.length > 0 : isDict(x) ? Object.keys(x).length > 0 : !!x;           // 파이썬에서 참인가(빈 목록·빈 묶음은 거짓)
  const blank = x => x === null || x === undefined || x === '' || (isList(x) && !x.length);          // x in ("", None, [])
  const copy = x => x === undefined ? undefined : JSON.parse(JSON.stringify(x));
  function same(a, b) {                                            // 값이 같은가(묶음은 칸의 차례를 보지 않는다)
    if (a === b || (a == null && b == null)) return true;
    if (isList(a)) return isList(b) && a.length === b.length && a.every((v, i) => same(v, b[i]));
    if (!isDict(a) || !isDict(b)) return false;
    const ka = Object.keys(a), kb = Object.keys(b);
    return ka.length === kb.length && ka.every(k => has(b, k) && same(a[k], b[k]));
  }
  const repr = x => typeof x === 'string' ? (x.includes("'") && !x.includes('"') ? `"${x}"` : `'${x.replace(/\\/g, '\\\\').replace(/'/g, "\\'")}'`)
    : isList(x) ? `[${x.map(repr).join(', ')}]` : isDict(x) ? `{${Object.entries(x).map(([k, v]) => `${repr(k)}: ${repr(v)}`).join(', ')}}` : str(x);
  const str = x => typeof x === 'string' ? x : x === null || x === undefined ? 'None' : x === true ? 'True' : x === false ? 'False' : isNum(x) ? String(x) : repr(x);
  const text = x => yes(x) ? str(x) : '';                          // str(x or "")
  const many = x => {
    if (typeof x === 'string') return [x];
    if (!yes(x)) return [];
    if (typeof x === 'number' || x === true) return [x];           // 파일에 손으로 적은 수·참 거짓도 낱값으로 본다
    if (isList(x)) return x.slice();
    if (isDict(x)) return Object.keys(x);
    throw new Odd('목록이어야 할 자리에 다른 것이 있다');
  };
  const less = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  const by = (...keys) => (a, b) => { for (const k of keys) { const d = less(k(a), k(b)); if (d) return d; } return 0; };
  const clip = (s, n) => { const a = [...s]; return a.length > n ? a.slice(0, n).join('') : s; };    // s[:n] — 글자 수로
  const uniq = list => [...new Set(list)];

  /* 글자 종류를 파이썬의 유니코드 정규식과 맞춘다: \w = 글자·숫자·밑줄(한글 포함), \d = 온갖 숫자, \s = 파이썬이 빈칸으로 보는 것 */
  const CLS = {w: '\\p{L}\\p{N}_', d: '\\p{Nd}', s: ' \\t\\n\\r\\f\\v\\x1c-\\x1f\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000'};
  const made_re = new Map();
  function R(src, flags = '') {                                    // 파이썬 정규식 글 → 같은 뜻의 자바스크립트 정규식([ ] 안의 \W·\S 는 쓰지 않는다)
    const key = flags + '/' + src;
    let rx = made_re.get(key);
    if (!rx) {
      let out = '', inside = false;
      for (let i = 0; i < src.length; i++) {
        const c = src[i];
        if (c === '\\') {
          const n = src[++i], low = n.toLowerCase();
          if (has(CLS, low)) out += n !== low ? `[^${CLS[low]}]` : inside ? CLS[low] : `[${CLS[low]}]`;
          else out += /[A-Za-z0-9^$\\.*+?()[\]{}|/]/.test(n) || (inside && n === '-') ? c + n : n;    // 파이썬의 re.escape 는 빈칸도 가린다
          continue;
        }
        if (c === '[' && !inside) inside = true;
        else if (c === ']' && inside) inside = false;
        else if (!inside && c === '.') { out += '[^\\n]'; continue; }                                // 파이썬의 점은 \n 만 뺀 모든 글자
        else if (!inside && c === '$') { out += '(?=\\n?$)'; continue; }                             // 파이썬의 $ 는 맨 끝의 줄바꿈 앞에서도 맞는다
        out += c;
      }
      made_re.set(key, rx = new RegExp(out.replace(/\(\?P</g, '(?<'), 'u' + flags));
    }
    rx.lastIndex = 0;
    return rx;
  }
  const find = (src, s, flags) => R(src, flags).exec(s);           // re.search
  const start = (src, s, flags) => R(`^(?:${src})`, flags).exec(s);                                  // re.match
  const each = (src, s, flags = '') => [...s.matchAll(R(src, 'g' + flags))];                         // re.finditer
  const end = m => m.index + m[0].length;
  const LEFT = new RegExp(`^[${CLS.s}]+`, 'u'), RIGHT = new RegExp(`[${CLS.s}]+$`, 'u');
  function strip(s, chars) {
    if (chars === undefined) return s.replace(LEFT, '').replace(RIGHT, '');
    let a = 0, b = s.length;
    while (a < b && chars.includes(s[a])) a++;
    while (b > a && chars.includes(s[b - 1])) b--;
    return s.slice(a, b);
  }
  const ascii = s => s.replace(/\p{Nd}/gu, ch => {                 // 온갖 숫자 → 0~9 (유니코드의 숫자는 0부터 9까지 열 자씩 붙어 있다)
    if (/[0-9]/.test(ch)) return ch;
    const c = ch.codePointAt(0);
    if (c >= 0x1D7CE && c <= 0x1D7FF) return String((c - 0x1D7CE) % 10);      // 수학 글꼴의 숫자는 다섯 벌이 빈틈없이 붙어 있다
    let n = 0;
    while (n < 9 && /\p{Nd}/u.test(String.fromCodePoint(c - n - 1))) n++;
    return String(n);
  });
  const pint = s => {                                              // int(글)
    const t = strip(str(s));
    if (!/^[+-]?\p{Nd}+(_\p{Nd}+)*$/u.test(t)) throw new Odd(`'${t}'는 정수가 아니다`);
    return Number(ascii(t).replace(/_/g, ''));
  };
  const round = x => { const f = Math.floor(x), d = x - f; return d < 0.5 ? f : d > 0.5 ? f + 1 : f % 2 ? f + 1 : f; };          // 반은 짝수 쪽으로

  /* ---------------------------------------------------------------- 날짜: 1970-01-01 부터 센 날수 하나로 다룬다 */
  const DAY = 86400000, pad = (n, w = 2) => String(n).padStart(w, '0');
  function ymd(y, m, d) {
    if (!(y >= 1 && y <= 9999 && m >= 1 && m <= 12 && d >= 1 && d <= 31)) return null;
    const t = new Date(0);
    t.setUTCFullYear(y, m - 1, d);
    return t.getUTCMonth() === m - 1 ? t.getTime() / DAY : null;
  }
  const FIRST = ymd(1, 1, 1), LAST = ymd(9999, 12, 31);
  const part = n => { const t = new Date(n * DAY); return {y: t.getUTCFullYear(), m: t.getUTCMonth() + 1, d: t.getUTCDate()}; };
  const iso = n => { const p = part(n); return `${pad(p.y, 4)}-${pad(p.m)}-${pad(p.d)}`; };
  const later = (n, days) => { const got = n + days; if (!(got >= FIRST && got <= LAST)) throw new Odd('날짜가 너무 멀다'); return got; };
  const weekday = n => (((n + 3) % 7) + 7) % 7;                    // 월요일 = 0
  const monthEnd = (y, m) => m === 12 ? 31 : part(ymd(y, m + 1, 1) - 1).d;
  function day(value, where = '') {                                // '2027-01-15' → {n, month: false} · '2027-03' → {그 달 마지막 날, month: true} · 빈 글 → null
    if (value === '' || value === null || value === undefined) return null;
    const p = str(value).split('-');
    try {
      const v = p.map(pint);
      if (v.length === 3) { const n = ymd(v[0], v[1], v[2]); if (n !== null) return {n, month: false}; }
      if (v.length === 2 && ymd(v[0], v[1], 1) !== null) return {n: ymd(v[0], v[1], monthEnd(v[0], v[1])), month: true};
    } catch (e) { if (!(e instanceof Odd)) throw e; }
    throw new Wrong(`${where ? where + ': ' : ''}날짜 '${str(value)}'를 읽지 못했다. 2027-01-15, 또는 달만 2027-01 로 적는다`);
  }
  const clock = () => { const t = env.now(); return {y: t.getFullYear(), m: t.getMonth() + 1, d: t.getDate(), H: t.getHours(), M: t.getMinutes(), S: t.getSeconds(), off: -t.getTimezoneOffset(), t}; };
  const today = () => { const c = clock(); return ymd(c.y, c.m, c.d); };
  const isoTime = c => `${pad(c.y, 4)}-${pad(c.m)}-${pad(c.d)}T${pad(c.H)}:${pad(c.M)}:${pad(c.S)}${c.off < 0 ? '-' : '+'}${pad(Math.floor(Math.abs(c.off) / 60))}:${pad(Math.abs(c.off) % 60)}`;
  const stamp = () => isoTime(clock());
  const secs = () => { const c = clock(); return `${pad(c.y, 4)}${pad(c.m)}${pad(c.d)}-${pad(c.H)}${pad(c.M)}${pad(c.S)}`; };

  /* ---------------------------------------------------------------- 자료의 틀(model.py) */
  function rowsOf(data, kind) {
    if (kind === '이을 곳') return must(must(data, '이을 것'), '선');
    if (kind === '칸') return must(must(data, '이을 것'), '칸');
    if (kind === '문서') return [must(data, '문서')];
    if (kind === '담당') return Object.values(dict(must(data, '담당')));
    const got = at(data, K[kind]['줄']);
    return yes(got) ? got : [];
  }
  const LISTED = KINDS.filter(k => k !== '문서' && k !== '담당');
  function index(data) {                                           // 번호 → {kind, row}
    const out = new Map([['문서', {kind: '문서', row: must(data, '문서')}]]);
    for (const [key, row] of Object.entries(dict(must(data, '담당')))) out.set('담당/' + key, {kind: '담당', row});
    for (const kind of LISTED) for (const row of rowsOf(data, kind)) if (yes(at(row, '번호'))) out.set(row['번호'], {kind, row});
    return out;
  }
  const nameOf = (kind, row) => kind === '이음' ? `${str(at(row, '앞'))} → ${str(at(row, '뒤'))}` : text(at(row, K[kind]['이름 칸']));
  const label = (no, idx) => idx.has(no) ? nameOf(idx.get(no).kind, idx.get(no).row) || str(no) : str(no);
  const slot = (a, b) => T['기다리는 종류'].includes(b) && T['기다려지는 종류'].includes(a) ? '필요' : a === '정할 것' && T['딸리는 종류'].includes(b) ? '딸린 것' : '이음';
  const listOr = x => yes(x) ? x : [];
  function edges(data) {
    const out = [];
    for (const kind of T['기다리는 종류']) for (const row of rowsOf(data, kind)) for (const a of listOr(at(row, '필요'))) out.push({'앞': a, '뒤': must(row, '번호'), '어디': '필요'});
    for (const row of must(data, '정할 것')) for (const b of listOr(at(row, '딸린 것'))) out.push({'앞': must(row, '번호'), '뒤': b, '어디': '딸린 것'});
    for (const e of listOr(at(data, '이음'))) out.push({'앞': at(e, '앞'), '뒤': at(e, '뒤'), '어디': '이음', '번호': at(e, '번호'), '뜻': yes(at(e, '뜻')) ? e['뜻'] : '', '메모': yes(at(e, '메모')) ? e['메모'] : ''});
    return out;
  }
  function nextId(data, head, taken = []) {
    let n = 0n;
    for (const no of [...index(data).keys(), ...taken]) {
      const m = /^(.*)-(\p{Nd}+)$/u.exec(str(no));
      if (m && m[1] === head && /^[0-9]+$/.test(m[2])) { const v = BigInt(m[2]); if (v > n) n = v; }
    }
    return `${head}-${n + 1n}`;
  }
  function headOf(kind, values) {
    if (kind !== '갖출 것') return K[kind]['머리'];
    const group = at(values, '묶음');
    if (!has(T['묶음 머리'], group)) throw new Wrong(`묶음 '${str(group)}'는 ${T['묶음'].join(' · ')} 가운데 하나여야 한다`);
    return T['묶음 머리'][group];
  }
  function newRow(kind, values, no) {
    const row = {};
    for (const key of K[kind]['차례']) {
      if (key === '번호') row['번호'] = no;
      else if (LINK_KEYS.includes(key)) row[key] = [];
      else if (has(values, key)) row[key] = values[key];
      else if (kind === '갖출 것' && ['내용', '필요한 날', '마지막 날', '걸리는 주', '메모', '근거'].includes(key)) row[key] = '';
    }
    for (const [key, value] of Object.entries(values)) if (!has(row, key) && !LINK_KEYS.includes(key) && key !== '번호') put(row, key, value);
    return row;
  }

  /* ---------------------------------------------------------------- 자료 검사(build_prep.check + model.extra_check). 틀린 곳을 모두 모아 한 번에 */
  const HALF = /\p{Cs}/u, half = x => typeof x === 'string' ? HALF.test(x) : isList(x) ? x.some(half) : isDict(x) ? Object.entries(x).some(([k, v]) => HALF.test(k) || half(v)) : false;
  function shapeCheck(data) {                                      // 줄이 목록이 아니거나 번호·담당이 글이 아니면 화면이 열리지 않는다. 다른 검사보다 먼저 본다
    const bad = [], parts = KINDS.filter(k => !['문서', '담당', '이을 곳', '칸'].includes(k)).map(k => [k, at(data, K[k]['줄'])]), inner = at(data, '이을 것');
    if (isDict(inner)) parts.push(['이을 것의 칸', at(inner, '칸')], ['이을 것의 선', at(inner, '선')]);
    else if (inner !== null) bad.push("'이을 것'은 '칸'과 '선'의 묶음({ })이어야 한다");
    for (const [name, got] of parts) {
      if (got === null) continue;
      if (!isList(got) || got.some(r => !isDict(r))) { bad.push(`'${name}'은(는) 줄({ })의 목록([ ])이어야 한다`); continue; }
      got.forEach((row, i) => {
        if (at(row, '번호') !== null && typeof row['번호'] !== 'string') bad.push(`${name} ${i + 1}번째: '번호'는 글이어야 한다(따옴표 안에 적는다)`);
        for (const key of LINK_KEYS) if (yes(at(row, key)) && !isList(row[key])) bad.push(`${name} ${i + 1}번째: '${key}'는 번호의 목록([ ])이어야 한다`);
        for (const key of ['누가', '누구에게', '챙길 사람']) {
          const who = at(row, key);
          if (who !== null && typeof who !== 'string' && !(isList(who) && who.every(w => typeof w === 'string'))) bad.push(`${name} ${i + 1}번째: '${key}'는 담당의 줄임말(글)이거나 그 목록이어야 한다`);
        }
      });
    }
    for (const [key, row] of isDict(at(data, '담당')) ? Object.entries(data['담당']) : []) if (isDict(row) && at(row, '역할') !== null && typeof row['역할'] !== 'string') bad.push(`담당 '${key}': '역할'은 글이어야 한다(따옴표 안에 적는다)`);
    if (bad.length) throw new Wrong(bad.join('\n'));
  }
  function checkPlan(data) {
    if (!isDict(data)) throw new Wrong('자료의 맨 위는 묶음({ })이어야 한다');
    if (half(data)) throw new Wrong('깨진 글자(반쪽만 남은 그림 글자)가 있다. 그 글자를 지운다');
    shapeCheck(data);
    const bad = [];
    for (const key of T['맨 위']) if (!has(data, key)) bad.push(`맨 위에 '${key}' 묶음이 없다`);
    if (bad.length) throw new Wrong(bad.join('\n'));
    const doc = data['문서'], who = dict(data['담당']), roles = new Map(), people = Object.keys(who).join(', ');
    for (const key of T['문서 칸']) if (blank(at(doc, key))) bad.push(`문서: '${key}'가 비었다`);
    for (const [k, v] of Object.entries(who)) {
      if (!isDict(v) || !yes(at(v, '역할'))) bad.push(`담당 '${k}': '역할'이 비었다`);
      else if (roles.has(v['역할'])) bad.push(`담당 '${k}': 역할 '${str(v['역할'])}'이 '${roles.get(v['역할'])}'와 같다(요청서 파일 이름이 겹친다)`);
      else roles.set(v['역할'], k);
    }
    if (yes(at(doc, '보내는 쪽')) && !has(who, doc['보내는 쪽'])) bad.push(`문서: 보내는 쪽 '${str(doc['보내는 쪽'])}'가 '담당'에 없다(있는 것: ${people})`);
    const need = (row, where, keys) => { for (const k of keys) if (blank(at(row, k))) bad.push(`${where}: '${k}'가 비었다`); };
    const person = (row, where, key) => { for (const name of many(at(row, key))) if (!has(who, name)) bad.push(`${where}: ${key} '${str(name)}'가 '담당'에 없다(있는 것: ${people})`); };
    const tracks = (row, where) => { for (const t of many(at(row, '갈래'))) if (!TRACKS.includes(t)) bad.push(`${where}: 갈래 '${str(t)}'는 ${TRACKS.join(' · ')} 가운데 하나여야 한다`); };
    const dates_ = (row, where, keys) => {
      for (const k of keys) { try { day(at(row, k)); } catch (e) { if (!(e instanceof Wrong)) throw e; bad.push(`${where} '${k}': 날짜 '${str(row[k])}'를 읽을 수 없다. 2027-01-15 또는 2027-03(달만) 꼴로 적는다`); } }
    };
    const word = (row, where, words) => { if (!words.includes(at(row, '상태'))) bad.push(`${where}: 상태 '${str(at(row, '상태'))}'는 ${words.join(' · ')} 가운데 하나여야 한다`); };
    const seen = new Map();
    const number = (row, where) => {
      const no = at(row, '번호');
      if (!yes(no)) bad.push(`${where}: '번호'가 없다`);
      else if (seen.has(no)) bad.push(`번호 '${str(no)}'가 두 번 나온다(${seen.get(no)}, ${where})`);
      else seen.set(no, where);
    };
    const tag = (row, ...keys) => { for (const k of keys) if (yes(at(row, k))) return str(row[k]); return '?'; };
    const kind_ = (row, where, words, key) => { if (!words.includes(at(row, key))) bad.push(`${where}: ${key} '${str(at(row, key))}'는 ${words.join(' · ')} 가운데 하나여야 한다`); };
    for (const key of ['그림 시작', '그림 끝', '작업 시작', '작업 끝']) {
      const t = text(at(doc, key));
      if (t && t.split('-').length !== 2) bad.push(`문서 '${key}': 달만 2026-11 꼴로 적는다`);
      dates_(doc, '문서', [key]);
    }
    for (const [a, b] of [['그림 시작', '그림 끝'], ['작업 시작', '작업 끝']]) {
      let x = null, y = null;
      try { x = day(at(doc, a)); y = day(at(doc, b)); } catch (e) { if (!(e instanceof Wrong)) throw e; }
      if (x && y && part(y.n).y - part(x.n).y > 20) bad.push(`문서: '${a}'에서 '${b}'까지가 20년을 넘는다`);
    }
    listOr(at(doc, '길')).forEach((row, i) => need(row, `문서의 길 ${i + 1}번째`, ['앞', '뒤', '무엇']));
    data['자리'].forEach((row, i) => {
      const where = `자리 ${i + 1}번째(${tag(row, '번호')})`;
      number(row, where); need(row, where, ['이름', '하는 일', '둘 수 있는 자료', '상태']); word(row, where, T['갖춘 말']);
    });
    data['갖출 것'].forEach((row, i) => {
      const where = `갖출 것 ${i + 1}번째(${tag(row, '번호', '이름')})`;
      number(row, where); need(row, where, ['묶음', '이름', '갈래', '왜', '누구에게', '상태', '늦으면']);
      kind_(row, where, T['묶음'], '묶음'); word(row, where, T['갖춘 말']); tracks(row, where); person(row, where, '누구에게'); person(row, where, '챙길 사람');
      dates_(row, where, ['시작한 날', '필요한 날', '마지막 날']);
      const weeks = at(row, '걸리는 주');
      if (weeks !== '' && weeks !== null && (!isNum(weeks) || !(weeks >= 0 && weeks < Infinity))) bad.push(`${where}: '걸리는 주'는 0 이상의 숫자여야 한다(따옴표 없이)`);
      if (at(row, '상태') === '진행 중' && !yes(at(row, '시작한 날'))) bad.push(`${where}: 상태가 '진행 중'이면 '시작한 날'(요청했거나 만들기 시작한 날)을 적는다`);
    });
    const link = isDict(data['이을 것']) ? data['이을 것'] : {}, nodes = listOr(at(link, '칸')), lines = listOr(at(link, '선'));
    if (!nodes.length || !lines.length) bad.push("이을 것: '칸'(그림의 상자)과 '선'(잇는 곳)이 있어야 한다");
    const spots = new Map();
    nodes.forEach((row, i) => {
      const where = `이을 것의 칸 ${i + 1}번째(${tag(row, '번호')})`;
      number(row, where); need(row, where, ['이름', '갈래']); tracks(row, where);
      for (const k of ['열', '행']) if (!Number.isInteger(at(row, k)) || row[k] < 0) bad.push(`${where}: '${k}'은 0부터 세는 정수여야 한다(그림에서 왼쪽부터 몇째 칸·위에서 몇째 줄)`);
      const pair = [at(row, '열'), at(row, '행')], spot = JSON.stringify(pair.map(v => typeof v === 'boolean' ? Number(v) : v));
      if (spots.has(spot)) bad.push(`${where}: '${str(spots.get(spot))}'와 그림의 같은 자리(열 ${pair.map(str).join(', 행 ')})에 있다`);
      spots.set(spot, at(row, '번호'));
    });
    const names = new Set(nodes.map(r => at(r, '번호')));
    lines.forEach((row, i) => {
      const where = `이을 것의 선 ${i + 1}번째(${tag(row, '번호')})`;
      number(row, where); need(row, where, ['이름', '앞', '뒤', '상태', '지금', '이어졌다는 기준']); word(row, where, T['이은 말']); person(row, where, '누가'); dates_(row, where, ['목표일']);
      for (const k of ['앞', '뒤']) if (yes(at(row, k)) && !names.has(row[k])) bad.push(`${where}: ${k} '${str(row[k])}'가 '칸'의 번호에 없다`);
      if (yes(at(row, '앞')) && row['앞'] === at(row, '뒤')) bad.push(`${where}: 앞과 뒤가 같은 칸이다`);
    });
    data['마일스톤'].forEach((row, i) => {
      const where = `마일스톤 ${i + 1}번째(${tag(row, '이름')})`;
      number(row, where); need(row, where, ['날짜', '이름', '갈래', '종류', '보는 것']); kind_(row, where, T['날 종류'], '종류'); tracks(row, where); dates_(row, where, ['날짜']);
    });
    data['작업'].forEach((row, i) => {
      const where = `작업 ${i + 1}번째(${tag(row, '이름')})`;
      number(row, where); need(row, where, ['갈래', '이름', '시작', '끝', '누가', '끝난 모습']);
      if (typeof at(row, '갈래') !== 'string') bad.push(`${where}: 작업의 갈래는 하나만 적는다`);
      tracks(row, where); person(row, where, '누가'); dates_(row, where, ['시작', '끝']);
      try {
        const a = day(at(row, '시작')), b = day(at(row, '끝'));
        if (a && b && b.n < a.n) bad.push(`${where}: 끝(${str(row['끝'])})이 시작(${str(row['시작'])})보다 앞이다`);
      } catch (e) { if (!(e instanceof Wrong)) throw e; }
    });
    data['이번 2주'].forEach((row, i) => {
      const where = `이번 2주 ${i + 1}번째`;
      need(row, where, ['언제', '누가', '할 일', '끝난 모습']); person(row, where, '누가'); dates_(row, where, ['언제']);
    });
    data['정할 것'].forEach((row, i) => {
      const where = `정할 것 ${i + 1}번째(${tag(row, '이름')})`;
      number(row, where); need(row, where, ['이름', '내용', '누가', '답이 없으면', '상태']); word(row, where, T['정한 말']); person(row, where, '누가'); dates_(row, where, ['언제까지']);
    });
    const ids = (...keys) => new Set(keys.flatMap(k => data[k].map(r => at(r, '번호')))), things = ids('갖출 것', '자리'), ready = ids('갖출 것', '정할 것', '자리');
    for (const row of data['정할 것']) for (const no of listOr(at(row, '딸린 것'))) if (!things.has(no)) bad.push(`정할 것 '${str(at(row, '번호'))}': 딸린 것 '${str(no)}'가 '갖출 것'·'자리'의 번호에 없다`);
    for (const [key, rows] of [['이을 것의 선', lines], ['마일스톤', data['마일스톤']], ['작업', data['작업']]])
      for (const row of rows) for (const no of listOr(at(row, '필요'))) if (!ready.has(no)) bad.push(`${key} '${str(at(row, '번호'))}': 필요 '${str(no)}'가 '갖출 것'·'정할 것'·'자리'의 번호에 없다`);
    if (bad.length) throw new Wrong(bad.join('\n'));
    extraCheck(data);
  }
  function extraCheck(data) {                                      // 이번 2주의 번호 · 더한 것 · 자유 이음
    const bad = [], seen = index(data), count = new Map(), who = data['담당'];
    for (const kind of LISTED) for (const row of rowsOf(data, kind)) if (yes(at(row, '번호'))) count.set(row['번호'], (count.get(row['번호']) || 0) + 1);
    for (const [no, n] of count) if (n > 1) bad.push(`번호 '${str(no)}'가 ${n}번 나온다`);
    listOr(at(data, '더한 것')).forEach((row, i) => {
      const where = `더한 것 ${i + 1}번째(${str(yes(at(row, '번호')) ? row['번호'] : yes(at(row, '이름')) ? row['이름'] : '?')})`;
      for (const key of ['번호', '이름', '종류']) if (!yes(at(row, key))) bad.push(`${where}: '${key}'가 비었다`);
      for (const t of many(at(row, '갈래'))) if (!TRACKS.includes(t)) bad.push(`${where}: 갈래 '${str(t)}'는 ${TRACKS.join(' · ')} 가운데 하나여야 한다`);
      for (const name of many(at(row, '누가'))) if (!has(who, name)) bad.push(`${where}: 누가 '${str(name)}'가 '담당'에 없다`);
      try { day(at(row, '날짜'), `${where} '날짜'`); } catch (e) { if (!(e instanceof Wrong)) throw e; bad.push(e.message); }
    });
    const pairs = new Set();
    listOr(at(data, '이음')).forEach((row, i) => {
      const where = `이음 ${i + 1}번째(${yes(at(row, '번호')) ? str(row['번호']) : '?'})`;
      if (!yes(at(row, '번호'))) bad.push(`${where}: '번호'가 없다`);
      for (const key of ['앞', '뒤']) if (!seen.has(at(row, key)) || row[key] === '문서') bad.push(`${where}: ${key} '${str(at(row, key))}'가 자료에 없다`);
      if (at(row, '앞') === at(row, '뒤')) bad.push(`${where}: 앞과 뒤가 같다`);
      const pair = JSON.stringify([at(row, '앞'), at(row, '뒤'), yes(at(row, '뜻')) ? row['뜻'] : '']);
      if (pairs.has(pair)) bad.push(`${where}: 같은 이음이 두 번 있다`);
      pairs.add(pair);
    });
    if (bad.length) throw new Wrong(bad.join('\n'));
  }
  const met = row => ['준비됨', '정함'].includes(at(row, '상태'));
  function flag(row, now) {                                        // 갖출 것 한 줄의 경고 [세기, 글](build_prep.flag)
    if (met(row)) return [0, ''];
    const unknown = at(row, '상태') === '모름', want = day(at(row, '필요한 날')), last = day(at(row, '마지막 날')) || want;
    if (last && last.n < now) return unknown ? [2, `기한 ${now - last.n}일 지남, 됐는지 확인`] : [3, `기한 지남(${now - last.n}일)`];
    if (['시작 전', '모름'].includes(at(row, '상태'))) {
      const weeks = at(row, '걸리는 주'), when = want && weeks !== '' && weeks !== null ? Math.max(FIRST, want.n - round(weeks * 7)) : null;
      if (when !== null) {
        const n = when - now;
        if (n < 0) return unknown ? [2, `안 했으면 ${-n}일 늦음`] : [3, `지금 시작해도 ${-n}일 늦음`];
        if (n <= T['곧 경고']) return [1, n === 0 ? '오늘 시작' : `${n}일 안에 시작`];
      } else if (want && want.n - now <= T['곧 경고']) {
        const n = want.n - now;
        return [1, n < 0 ? `필요한 날 ${-n}일 지남` : n === 0 ? '오늘 필요' : `${n}일 뒤 필요`];
      }
    }
    return [0, ''];
  }

  /* ---------------------------------------------------------------- 고치는 일 하나씩(store.py) */
  function clean(kind, key, value) {
    const spec = K[kind]['칸'].find(f => f['열쇠'] === key), shape = spec ? spec['꼴'] : null;
    if (typeof value === 'string') value = strip(value);
    if (value === null || value === undefined) value = '';
    const words = () => many(value).map(v => strip(str(v))).filter(Boolean);
    if (shape === '여럿') return words();
    if (shape === '담당' || (!spec && T['사람 칸'].includes(key))) { const names = words(); return names.length === 1 ? names[0] : names.length ? names : ''; }
    if (shape === '수') {
      if (value === '') return '';
      const said = typeof value === 'string' ? ascii(value) : '';
      const num = isNum(value) ? value : /^[+-]?(\d+(_\d+)*(\.(\d+(_\d+)*)?)?|\.\d+(_\d+)*)([eE][+-]?\d+(_\d+)*)?$/.test(said) ? Number(said.replace(/_/g, '')) : NaN;
      if (!Number.isFinite(num)) throw new Wrong(`'${key}'는 숫자로 적는다`);
      if (Math.abs(num) >= 1e9) throw new Wrong(`'${key}'에 적은 수가 너무 크다`);
      return num || 0;                                             // -0 은 0 으로
    }
    if (shape === '날' || shape === '달') {
      if (value === '') return '';
      day(value, key);
      if (shape === '달' && str(value).split('-').length !== 2) throw new Wrong(`'${key}'는 달만 2027-01 꼴로 적는다`);
      return str(value);
    }
    if (shape === '표') {
      if (!isList(value) || value.some(v => !isDict(v))) throw new Wrong(`'${key}'는 줄의 목록이어야 한다`);
      return value;
    }
    if (isDict(value) || (isList(value) && value.some(v => isDict(v) || isList(v)))) throw new Wrong(`'${key}'에는 글·숫자·낱값 목록만 넣는다`);
    return value;
  }
  function box(data, kind) {
    if (kind === '이을 곳') return must(must(data, '이을 것'), '선');
    if (kind === '칸') return must(must(data, '이을 것'), '칸');
    const key = K[kind]['줄'];
    if (!has(data, key)) data[key] = [];
    if (!isList(data[key])) throw new Odd(`'${key}'가 목록이 아니다`);
    return data[key];
  }
  function usesOf(data, key) {                                     // 담당 줄임말을 쓰는 곳
    const out = [];
    if (at(data['문서'], '보내는 쪽') === key) out.push(['문서', '보내는 쪽']);
    for (const [no, {kind, row}] of index(data)) if (kind !== '문서' && kind !== '담당') for (const k of T['사람 칸']) if (many(at(row, k)).includes(key)) out.push([no, k]);
    return out;
  }
  function swapPerson(data, old, now) {
    if (at(data['문서'], '보내는 쪽') === old) data['문서']['보내는 쪽'] = now;
    for (const {kind, row} of index(data).values()) {
      if (kind === '문서' || kind === '담당') continue;
      for (const k of T['사람 칸']) {
        const v = at(row, k);
        if (typeof v === 'string' && v === old) row[k] = now;
        else if (isList(v) && v.includes(old)) { const list = uniq(v.map(x => x === old ? now : x)); row[k] = list.length === 1 ? list[0] : list; }
      }
    }
  }
  const plainName = (name, what, example) => { if (/^[0-9]+$/.test(str(name))) throw new Wrong(`숫자만으로 된 ${what}은 쓰지 않는다(예: ${example})`); };
  function doOne(data, op, made, spent = () => []) {               // 자료(data)에 일 하나. made = 이번 묶음에서 새로 만든 번호들('@1' 로 가리킨다). spent = 예전에 쓴 번호들(지운 줄의 번호를 다시 주지 않는다)
    if (!isDict(op)) throw new Wrong('고칠 일은 묶음({ })으로 적는다');
    const ref = x => {
      const t = strip(text(x));
      if (!/^@\p{Nd}+$/u.test(t)) return t;
      const n = pint(t.slice(1));
      if (!(n >= 1 && n <= made.length)) throw new Wrong(`'${t}'가 가리키는 새 줄이 없다`);
      return made[n - 1];
    };
    const get = no => { const got = index(data).get(no); if (!got) throw new Wrong(`번호 '${str(no)}'가 자료에 없다`); return got; };
    const what = at(op, '일');
    if (what === '고침') {
      const no = ref(at(op, '번호')), {kind, row} = get(no), given = at(op, '칸'), more = at(op, '덧붙임'), values = {};
      if (more !== null && (!isDict(more) || Object.values(more).some(v => typeof v !== 'string'))) throw new Wrong("'덧붙임'은 '칸 이름: 글' 묶음으로 적는다");
      if ((!isDict(given) && !(given === null && yes(more))) || !(yes(given) || yes(more))) throw new Wrong('고칠 칸이 없다');
      for (const [key, value] of Object.entries(given || {})) put(values, key, value);
      for (const [key, said] of Object.entries(more || {})) {      // 지금 글 뒤에 잇는다
        const now = has(values, key) ? values[key] : at(row, key), there = now !== '' && now !== null && now !== undefined;
        if (there && (isList(now) || isDict(now))) throw new Wrong(`'${key}'에는 글을 덧붙일 수 없다`);
        put(values, key, there && strip(said) ? `${str(now)} / ${strip(said)}` : there ? now : strip(said));
      }
      for (const key of Object.keys(values)) if (!has(row, key) && !K[kind]['차례'].includes(key)) plainName(key, '칸 이름', '2027년');
      for (const [key, given] of Object.entries(values)) {
        if (key === '번호' || (kind === '이음' && (key === '앞' || key === '뒤'))) throw new Wrong(`'${key}'는 바꾸지 않는다(지우고 새로 만든다)`);
        if (LINK_KEYS.includes(key)) throw new Wrong("연결은 '이음'·'끊음'으로 고친다");
        const value = clean(kind, key, given);
        if ((value === '' || (isList(value) && !value.length)) && !K[kind]['차례'].includes(key) && kind !== '문서') delete row[key];
        else put(row, key, value);
      }
      if (kind === '갖출 것' && at(row, '상태') === '진행 중' && !yes(at(row, '시작한 날'))) row['시작한 날'] = iso(today());     // 진행 중 = 요청했거나 만들기 시작함
      return no;
    }
    if (what === '더함') {
      if (at(op, '칸') !== null && !isDict(op['칸'])) throw new Wrong("'칸'은 '칸 이름: 값' 묶음으로 적는다");
      const kind = at(op, '종류'), values = yes(at(op, '칸')) ? {...op['칸']} : {};
      if (kind === '이음') return doOne(data, {'일': '이음', '앞': at(values, '앞'), '뒤': at(values, '뒤'), '뜻': yes(at(values, '뜻')) ? values['뜻'] : '관련', '메모': at(values, '메모')}, made, spent);
      if (typeof kind !== 'string' || !has(K, kind) || kind === '문서') throw new Wrong(`'${str(kind)}'는 더할 수 없는 종류다`);
      if (kind === '담당') {
        let key = at(op, '열쇠');
        if (!yes(key)) { key = at(values, '열쇠'); delete values['열쇠']; }
        key = strip(text(key));
        if (!key || key.includes('/')) throw new Wrong("담당의 줄임말(예: 구매)을 적는다. '/'는 쓰지 않는다");
        plainName(key, '줄임말', '구매2');
        if (has(data['담당'], key)) throw new Wrong(`담당 '${key}'가 이미 있다`);
        put(data['담당'], key, Object.fromEntries(['역할', '이름', '소속', '하는 일'].map(k => [k, clean(kind, k, has(values, k) ? values[k] : '')])));
        made.push('담당/' + key);
        return made[made.length - 1];
      }
      for (const f of K[kind]['칸']) {
        const k = f['열쇠'];
        if (has(values, k)) values[k] = clean(kind, k, values[k]);
        if (!f['꼭'] || !blank(at(values, k))) continue;
        if (kind === '칸' && (k === '열' || k === '행')) continue;
        if (f['꼴'] === '글' || f['꼴'] === '긴글') values[k] = k !== '종류' ? T['빈칸 말'] : '메모';
        else if (k === '상태') values[k] = kind === '정할 것' ? '미정' : '시작 전';
        else if (k === '갈래') values[k] = f['꼴'] === '여럿' ? ['함께'] : '함께';
        else if (k === '종류') values[k] = '점검';
        else throw new Wrong(`${kind}: '${f['이름']}' 칸을 채워야 더할 수 있다`);
      }
      if (kind === '칸') {
        const no_col = values['열'] === undefined || values['열'] === '', no_row = values['행'] === undefined || values['행'] === '';
        if (no_col || no_row) {
          const taken = rowsOf(data, '칸'), col = no_col ? Math.max(0, ...taken.map(r => at(r, '열')).filter(Number.isInteger)) : values['열'];
          let line = 0;
          while (line < 100 && taken.some(r => at(r, '열') === col && at(r, '행') === line)) line++;
          if (line === 100) throw new Wrong('그 열에 빈 자리가 없다. 행을 적어 준다');
          values['열'] = col;
          if (no_row) values['행'] = line;
        }
      }
      for (const key of Object.keys(values)) if (!K[kind]['차례'].includes(key)) plainName(key, '칸 이름', '2027년');
      if (kind === '갖출 것' && at(values, '상태') === '진행 중' && !yes(at(values, '시작한 날'))) values['시작한 날'] = iso(today());
      const no = strip(text(at(op, '번호'))) || nextId(data, headOf(kind, values), spent());
      if (index(data).has(no)) throw new Wrong(`번호 '${no}'가 이미 있다`);
      const rows = box(data, kind), row = newRow(kind, values, no);
      let spot = rows.length;
      if (kind === '갖출 것') rows.forEach((r, i) => { if (at(r, '묶음') === at(row, '묶음')) spot = i + 1; });
      rows.splice(kind === '갖출 것' && rows.some(r => at(r, '묶음') === at(row, '묶음')) ? spot : rows.length, 0, row);
      made.push(no);
      return no;
    }
    if (what === '지움') {
      const no = ref(at(op, '번호')), {kind, row} = get(no);
      if (kind === '문서') throw new Wrong('문서 줄은 지우지 않는다');
      if (kind === '담당') {
        const key = no.slice(no.indexOf('/') + 1), used = usesOf(data, key), other = at(op, '대신');
        if (other !== null && typeof other !== 'string') throw new Wrong('대신 맡을 담당은 줄임말 하나로 적는다');
        if (used.length && !yes(other)) throw new Wrong(`담당 '${key}'를 ${used.length}곳에서 쓰고 있다: ${used.slice(0, 6).map(([n, k]) => `${str(n)}(${k})`).join(', ')}${used.length > 6 ? ' …' : ''}. 대신 맡을 담당을 고르거나 먼저 그 줄들을 바꾼다`);
        if (used.length) {
          if (!has(data['담당'], other) || other === key) throw new Wrong(`대신 맡을 담당 '${str(other)}'가 없다`);
          swapPerson(data, key, other);
        }
        delete data['담당'][key];
      } else {
        if (kind === '칸') {
          const touching = rowsOf(data, '이을 곳').filter(r => at(r, '앞') === no || at(r, '뒤') === no);
          if (touching.length && !yes(at(op, '함께'))) throw new Wrong(`선 ${touching.length}개가 이 상자에 닿아 있다: ${touching.map(r => must(r, '번호')).join(', ')}. 그 선도 함께 지우거나 먼저 다른 상자로 옮긴다`);
          for (const r of touching) doOne(data, {'일': '지움', '번호': must(r, '번호')}, made, spent);
        }
        const rows = box(data, kind), spot = rows.indexOf(row);
        if (spot >= 0) rows.splice(spot, 1);
      }
      for (const {row: other} of index(data).values()) for (const k of LINK_KEYS) if (isList(at(other, k)) && other[k].includes(no)) other[k] = other[k].filter(x => x !== no);     // 이 번호를 가리키던 연결도 함께
      if (yes(at(data, '이음'))) data['이음'] = data['이음'].filter(e => at(e, '앞') !== no && at(e, '뒤') !== no);
      return no;
    }
    if (what === '이음' || what === '끊음') {
      if (what === '끊음' && yes(at(op, '번호'))) {
        const no = ref(op['번호']);
        if (get(no).kind !== '이음') throw new Wrong(`'${no}'는 자유 이음의 번호가 아니다`);
        data['이음'] = data['이음'].filter(e => at(e, '번호') !== no);
        return no;
      }
      const a = ref(at(op, '앞')), b = ref(at(op, '뒤')), A = get(a), B = get(b);
      if (a === b) throw new Wrong('자기 자신과는 잇지 않는다');
      if ([A.kind, B.kind].some(k => k === '문서' || k === '이음')) throw new Wrong('문서 줄·이음 줄은 이을 수 없다');
      let mean = strip(text(at(op, '뜻')));
      const where = yes(at(op, '어디')) ? op['어디'] : mean ? '이음' : slot(A.kind, B.kind);
      if (LINK_KEYS.includes(where) && slot(A.kind, B.kind) !== where) throw new Wrong(`${A.kind} → ${B.kind} 는 '${where}' 자리에 적을 수 없다`);
      const listIn = (row, k) => { if (!has(row, k)) row[k] = []; if (!isList(row[k])) throw new Odd(`'${k}'가 목록이 아니다`); return row[k]; };
      if (what === '이음') {
        if (where === '필요') { const list = listIn(B.row, '필요'); if (!list.includes(a)) list.push(a); }
        else if (where === '딸린 것') { const list = listIn(A.row, '딸린 것'); if (!list.includes(b)) list.push(b); }
        else {
          mean = mean || '기다림';                                 // 뜻을 비우면 기다림이다
          const rows = listIn(data, '이음');
          if (!rows.some(e => at(e, '앞') === a && at(e, '뒤') === b && (yes(at(e, '뜻')) ? e['뜻'] : '') === mean))
            rows.push({'번호': nextId(data, '이음', spent()), '앞': a, '뒤': b, '뜻': mean, '메모': strip(text(at(op, '메모')))});
        }
        return `${a}→${b}`;
      }
      let cut = 0;
      const said = at(op, '어디');
      for (const [x, y, X, Y] of [[a, b, A, B]].concat(yes(at(op, '양쪽')) ? [[b, a, B, A]] : [])) {
        if ((said === null || said === '필요') && listOr(at(Y.row, '필요')).includes(x) && !mean) { Y.row['필요'] = Y.row['필요'].filter(n => n !== x); cut++; }
        if ((said === null || said === '딸린 것') && X.kind === '정할 것' && listOr(at(X.row, '딸린 것')).includes(y) && !mean) { X.row['딸린 것'] = X.row['딸린 것'].filter(n => n !== y); cut++; }
        if (said === null || said === '이음') {
          const all = listOr(at(data, '이음')), keep = all.filter(e => !(at(e, '앞') === x && at(e, '뒤') === y && (!mean || at(e, '뜻') === mean)));
          cut += all.length - keep.length;
          if (has(data, '이음')) data['이음'] = keep;
        }
      }
      if (!cut) throw new Wrong(`'${a}'와 '${b}'는 이어져 있지 않다`);
      return `${a}→${b}`;
    }
    if (what === '열쇠 바꿈') {
      const no = ref(at(op, '번호')), now = strip(text(at(op, '새 열쇠')));
      if (get(no).kind !== '담당' || !now || now.includes('/')) throw new Wrong("담당의 줄임말만 바꾼다. 새 줄임말에 '/'는 쓰지 않는다");
      const old = no.slice(no.indexOf('/') + 1);
      plainName(now, '줄임말', '구매2');
      if (now !== old && has(data['담당'], now)) throw new Wrong(`담당 '${now}'가 이미 있다`);
      const next = {};
      for (const [k, v] of Object.entries(data['담당'])) put(next, k === old ? now : k, v);
      data['담당'] = next;
      swapPerson(data, old, now);
      for (const e of listOr(at(data, '이음'))) for (const k of ['앞', '뒤']) if (at(e, k) === no) e[k] = '담당/' + now;
      return '담당/' + now;
    }
    if (what === '통째') {
      if (!isDict(at(op, '자료'))) throw new Wrong('통째로 바꿀 자료가 없다');
      const next = copy(op['자료']);
      for (const k of Object.keys(data)) delete data[k];
      Object.assign(data, next);
      return '통째';
    }
    throw new Wrong(`'${str(what)}'은(는) 모르는 일이다(고침·더함·지움·이음·끊음 가운데 하나)`);
  }
  function publicOps(ops) {                                        // 화면·글이 시킬 수 있는 일만
    if (isDict(ops)) ops = [ops];
    if (!isList(ops) || !ops.length) throw new Wrong('할 일이 없다');
    for (const op of ops) if (!isDict(op) || !T['시킬 일'].includes(at(op, '일'))) throw new Wrong(`할 수 있는 일은 ${T['시킬 일'].join(' · ')} 이다`);
    return ops;
  }

  /* ---------------------------------------------------------------- 앞뒤 견주기 · 되돌리기 */
  function diff(old, now) {
    const io = index(old), inew = index(now), changes = [], rows = [], place = [new Map(), new Map()];
    [old, now].forEach((data, side) => {
      for (const kind of LISTED) rowsOf(data, kind).forEach((row, i) => { const no = at(row, '번호'); if (!place[side].has(no)) place[side].set(no, i); });
      Object.keys(data['담당'] || {}).forEach((key, i) => place[side].set('담당/' + key, i));
    });
    const name = no => { for (const idx of [inew, io]) if (idx.has(no)) return nameOf(idx.get(no).kind, idx.get(no).row) || no; return no; };
    const link = (what, a, b, where, mean = '') => changes.push({'무엇': what, '앞': a, '뒤': b, '어디': where, '앞 이름': name(a), '뒤 이름': name(b), ...(yes(mean) ? {'뜻': mean} : {})});
    for (const no of [...io.keys(), ...[...inew.keys()].filter(n => !io.has(n))]) {
      const a = io.get(no), b = inew.get(no);
      if (a && b && same(a.row, b.row)) continue;
      const kind = (b || a).kind, ra = a ? a.row : null, rb = b ? b.row : null, row = yes(rb) ? rb : ra;
      rows.push({'번호': no, '종류': kind, '앞줄': copy(ra), '뒤줄': copy(rb), '자리': (rb !== null ? place[1] : place[0]).get(no) || 0});
      if (kind === '이음' && (ra === null || rb === null)) { link(yes(rb) ? '이음' : '끊음', at(row, '앞'), at(row, '뒤'), '이음', yes(at(row, '뜻')) ? row['뜻'] : ''); continue; }
      const head = {'번호': no, '종류': kind, '이름': nameOf(kind, row) || no};
      if (ra === null || rb === null) changes.push({'무엇': yes(rb) ? '더함' : '지움', ...head});
      const A = ra || {}, B = rb || {};
      for (const key of [...Object.keys(A), ...Object.keys(B).filter(k => !has(A, k))]) {
        const x = at(A, key), y = at(B, key);
        if (key === '번호' || same(x, y)) continue;
        if (LINK_KEYS.includes(key)) {
          if (rb === null) continue;
          const ends = n => key === '필요' ? [n, no] : [no, n];
          for (const n of listOr(y).filter(n => !listOr(x).includes(n))) link('이음', ...ends(n), key);
          for (const n of listOr(x).filter(n => !listOr(y).includes(n))) link('끊음', ...ends(n), key);
        } else if (ra !== null && rb !== null) changes.push({'무엇': '고침', ...head, '칸': key, '앞': copy(x), '뒤': copy(y)});
      }
    }
    changes.sort(by(c => T['바뀜 차례'].indexOf(c['무엇'])));
    return {changes, rows};
  }
  function undoFields(now, before, after) {                        // 줄 하나를 칸마다 되돌린다. 연결은 그때 더하고 뺀 것만. 그 뒤에 다시 바뀐 칸은 두고 그 이름을 낸다
    const kept = [], like = (x, y, key) => has(x, key) === has(y, key) && (!has(x, key) || same(x[key], y[key]));
    for (const key of [...Object.keys(after), ...Object.keys(before).filter(k => !has(after, k))]) {
      if (like(after, before, key) || like(now, before, key)) continue;
      if (LINK_KEYS.includes(key) && [before, after, now].every(x => !has(x, key) || isList(x[key]))) {
        const b = has(before, key) ? before[key] : [], a = has(after, key) ? after[key] : [], list = (has(now, key) ? now[key] : []).filter(n => b.includes(n) || !a.includes(n));
        b.forEach((n, i) => { if (!a.includes(n) && !list.includes(n)) list.splice(Math.min(i, list.length), 0, n); });
        now[key] = list;
      } else if (like(now, after, key)) { if (has(before, key)) put(now, key, copy(before[key])); else delete now[key]; }
      else kept.push(key);
    }
    return kept;
  }
  function restore(data, rows, skipped) {                          // 줄들을 '앞줄'로. 그 뒤에 다시 바뀐 칸은 그대로 두고, 무엇을 못 되돌렸는지 skipped 에 글로 적는다
    const skip = (rec, why) => skipped.push(`'${nameOf(rec['종류'], yes(rec['앞줄']) ? rec['앞줄'] : rec['뒤줄']) || str(rec['번호'])}'(${str(rec['번호'])}): ${why}`);
    const back = [], person = (no, spot, before) => {
      const items = Object.entries(data['담당']).filter(([k]) => '담당/' + k !== no);
      if (before !== null) items.splice(Math.min(spot === null ? items.length : spot, items.length), 0, [no.slice(no.indexOf('/') + 1), copy(before)]);
      const next = {};
      for (const [k, v] of items) put(next, k, v);
      data['담당'] = next;
    };
    for (const rec of rows.slice().reverse()) {
      const no = rec['번호'], kind = rec['종류'], before = rec['앞줄'], after = rec['뒤줄'], got = index(data).get(no), now = got ? got.row : null;
      if (!same(now, after)) {
        if (same(now, before)) continue;                           // 이미 그렇게 되어 있다
        if (after === null) throw new Wrong(`되돌리지 못했다 — 지운 줄의 번호 '${str(no)}'를 지금 다른 줄('${nameOf(got.kind, got.row)}')이 쓰고 있다`);
        if (before === null || now === null) { skip(rec, now !== null ? '그 뒤에 고친 줄이라 지우지 않았다' : '그 뒤에 지운 줄이다'); continue; }
        const kept = undoFields(now, before, after);
        if (kept.length) skip(rec, `그 뒤에 다시 바뀐 칸은 그대로 뒀다 — ${kept.join(', ')}`);
        continue;
      }
      if (kind === '문서') data['문서'] = copy(before);
      else if (after === null && before !== null) back.push(rec);
      else if (kind === '담당') person(no, at(rec, '자리'), before);
      else {
        const list = box(data, kind), i = list.findIndex(r => at(r, '번호') === no);
        if (before === null) { if (i < 0) throw new Odd('되돌릴 줄이 없다'); list.splice(i, 1); } else if (i < 0) list.splice(Math.min(at(rec, '자리') || 0, list.length), 0, copy(before)); else list[i] = copy(before);
      }
    }
    for (const rec of back.sort(by(r => at(r, '자리') || 0))) {    // 지워졌던 줄은 예전 자리가 앞선 것부터 넣는다
      if (rec['종류'] === '담당') person(rec['번호'], at(rec, '자리'), rec['앞줄']);
      else { const list = box(data, rec['종류']); list.splice(Math.min(at(rec, '자리') || 0, list.length), 0, copy(rec['앞줄'])); }
    }
    const idx = index(data);
    for (const rec of rows) {                                      // 되살린 연결의 저쪽 끝이 그 사이에 지워졌으면 그 연결만 뺀다
      const got = idx.get(rec['번호']);
      if (got && !['문서', '담당', '이음'].includes(got.kind)) for (const k of LINK_KEYS) {
        const lost = listOr(at(got.row, k)).filter(n => !idx.has(n));
        if (lost.length) { got.row[k] = got.row[k].filter(n => idx.has(n)); skip(rec, `이어져 있던 ${lost.map(str).join(', ')} 줄이 지금은 없다`); }
      }
      if (got && got.kind === '이음') {
        const tie = e => ['앞', '뒤', '뜻'].map(k => yes(at(e, k)) ? e[k] : ''), mine = tie(got.row);
        const why = !(idx.has(mine[0]) && idx.has(mine[1])) ? '이어져 있던 줄이 지금은 없다' : data['이음'].some(e => e !== got.row && same(tie(e), mine)) ? '같은 이음이 이미 있다' : '';
        if (why) { data['이음'] = data['이음'].filter(e => e !== got.row); skip(rec, why); }
      }
    }
    return data;
  }
  function adoptIds(old, now, spent = []) {                                    // 번호가 없는 '이번 2주' 줄에 번호를 붙인다(같은 할 일이 있으면 그 번호를 물려준다)
    const spare = new Map(), rows = listOr(at(now, '이번 2주'));
    for (const row of listOr(old ? at(old, '이번 2주') : null)) { const k = at(row, '할 일'); if (!spare.has(k)) spare.set(k, []); spare.get(k).push(at(row, '번호')); }
    const taken = new Set(rows.map(r => at(r, '번호')).filter(yes)), kept = [...spare.values()].flat().filter(yes);
    rows.forEach((row, i) => {
      if (yes(at(row, '번호'))) return;
      const again = (spare.get(at(row, '할 일')) || []).filter(n => yes(n) && !taken.has(n)), no = again.length ? again[0] : nextId(now, '주', [...taken, ...kept, ...spent]);
      taken.add(no);
      const {'번호': _none, ...rest} = row;
      rows[i] = {'번호': no, ...rest};
    });
  }

  /* ---------------------------------------------------------------- 저장 자리(이 브라우저 안) */
  const EMPTY = {'계획': null, '바탕': null, '기록': [], '제안': {}, '풀 것': {}, '활동': [], '설정': {}, '카드': {}, '넣어 둔 카드': [], '사진': {}, '휴지통': {}, '지우기 전': null};
  const PARTS = Object.keys(EMPTY).filter(k => k !== '지우기 전');
  const FULL = "이 브라우저의 저장 자리가 찼다 — 이번 것은 저장하지 않았다. '내 작업 모두 내려받기'로 받아 둔 뒤, 아카이브에서 오래된 계획 사진을 휴지통으로 옮기고 휴지통을 비운다('지우기 전 것'은 그 파일에 들어가지 않는다 — 필요 없을 때만 거기서 버린다)";
  const NO_ROOM = "저장 자리가 모자라 지우기 전 것을 남겨 둘 수 없다. 남길 것이 있으면 '내 작업 모두 내려받기'로 받아 둔 뒤 '남기지 않고 처음으로'를 누른다";
  const slotKey = name => 'planboard.v1.' + name;
  function load(name) {
    const raw = env.storage.get(slotKey(name));
    if (raw === null || raw === undefined) return copy(EMPTY[name]);
    try { return JSON.parse(raw); } catch (e) { return copy(EMPTY[name]); }
  }
  function keep(parts) {                                           // 여러 자리를 한 번에 쓴다. 하나라도 못 쓰면 모두 처음대로
    const last = '지우기 전', list = Object.entries(parts).sort((a, b) => (a[0] === last) - (b[0] === last)), was = list.map(([name]) => [name, env.storage.get(slotKey(name))]);
    try {
      for (const [name, value] of list) if (value === null || name === last) env.storage.del(slotKey(name));      // 비울 것을 먼저 비워 자리를 낸다
      for (const [name, value] of list) if (value !== null) env.storage.set(slotKey(name), JSON.stringify(value));
    } catch (e) {
      for (const [name] of was) env.storage.del(slotKey(name));      // 먼저 비워야 처음 것이 들어갈 자리가 난다
      for (const [name, raw] of was) if (raw !== null && raw !== undefined) env.storage.set(slotKey(name), raw);
      throw new Wrong(FULL);
    }
  }
  const plan = () => load('계획');
  const usedIds = () => new Set(load('기록').flatMap(r => listOr(at(r, '줄'))).filter(isDict).map(r => str(at(r, '번호'))));      // 한 번이라도 쓴 번호들
  const lastSeq = log => (log || load('기록')).reduce((n, r) => Math.max(n, at(r, '순번') || 0), 0);
  const record = (log, rec) => ({'순번': lastSeq(log) + 1, '묶음': `b-${secs()}-${env.hex(4)}`, '때': stamp(), ...rec});

  /* 일 여러 개를 한 묶음으로 한다. 하나라도 틀리면 아무것도 쓰지 않는다. dry = 해 보기만. also = 함께 쓸 다른 자리(묶음 번호를 받아 만드는 함수여도 된다). 바뀐 것이 없어도 also 는 쓴다 */
  function apply(ops, who = '', via = '화면', why = '', {undoOf = null, dry = false, also = {}} = {}) {
    if (isDict(ops)) ops = [ops];
    if (!isList(ops) || !ops.length) throw new Wrong('할 일이 없다');
    const old = plan(), now = copy(old), made = [], skipped = [];
    let used = null;
    const spent = () => used || (used = usedIds());
    ops.forEach((op, i) => {
      try {
        if (isDict(op) && at(op, '일') === '되돌림') restore(now, listOr(at(op, '줄')), skipped);
        else doOne(now, op, made, spent);
      } catch (e) {
        if (e instanceof Wrong) throw new Wrong(ops.length > 1 ? `${i + 1}번째 일: ${e.message}` : e.message);
        throw new Wrong(`${i + 1}번째 일을 읽지 못했다(${e.message})`);
      }
    });
    for (const key of T['비면 지우는 목록']) if (isList(at(now, key)) && !now[key].length) delete now[key];
    try { checkPlan(now); } catch (e) { if (e instanceof Wrong) throw e; throw new Wrong(`고친 뒤 자료의 꼴이 틀렸다(${e.message})`); }
    const {changes, rows} = diff(old, now), out = {'바뀐 것': changes, '새 번호': made, '건너뜀': skipped, '묶음': null}, more = no => typeof also === 'function' ? also(no) : also;
    if (dry) return out;
    if (!changes.length) {                                         // 통째로 받은 계획이 줄의 차례나 작업판이 보지 않는 칸만 다르면 기록할 것은 없어도 받은 대로 쓴다
      const moved = ops.some(op => isDict(op) && at(op, '일') === '통째') && JSON.stringify(now) !== JSON.stringify(old), rest = {...(moved ? {'계획': now} : {}), ...more(null)};
      if (Object.keys(rest).length) keep(rest);
      if (moved) out['그대로 씀'] = true;
      return out;
    }
    const log = load('기록'), rec = record(log, {'누가': clip(yes(who) ? str(who) : '이름 없음', 60), '어디서': via, '까닭': clip(text(why), 400), '바뀐 것': changes, '줄': rows, ...(undoOf ? {'되돌린 묶음': undoOf} : {}), ...(skipped.length ? {'건너뜀': skipped} : {})});
    keep({'계획': now, '기록': log.concat([rec]), ...more(rec['묶음'])});
    out['묶음'] = rec['묶음'];
    return out;
  }
  function undo(batch, who) {
    const rec = load('기록').find(r => at(r, '묶음') === batch);
    if (!rec) throw new Wrong(`묶음 '${str(batch)}'가 기록에 없다`);
    if (!yes(at(rec, '줄'))) throw new Wrong('이 묶음에는 되돌릴 것이 없다');
    const out = apply([{'일': '되돌림', '줄': rec['줄']}], who, '되돌림', `${clip(text(at(rec, '때')), 16).replace('T', ' ')} ${text(at(rec, '누가'))}의 바뀜을 되돌림`, {undoOf: batch});
    if (!out['바뀐 것'].length) throw new Wrong('그 뒤에 다시 바뀌어서 되돌릴 것이 없다' + out['건너뜀'].map(t => '\n' + t).join(''));
    return out;
  }
  function undone(recs) {                                          // 되돌려진 묶음들. 되돌린 것을 다시 되돌렸거나 일부만 되돌렸으면 처음 것은 되돌려진 것이 아니다
    const back = new Map(), gone = new Set();
    for (const r of recs) if (yes(at(r, '되돌린 묶음')) && !yes(at(r, '건너뜀'))) back.set(r['되돌린 묶음'], [...(back.get(r['되돌린 묶음']) || []), at(r, '묶음')]);
    for (const r of recs.slice().reverse()) if ((back.get(at(r, '묶음')) || []).some(b => !gone.has(b))) gone.add(r['묶음']);
    return gone;
  }
  function changesSince(since, limit) {                            // since(순번 또는 때) 뒤의 묶음들, 새 것부터
    const recs = load('기록'), gone = undone(recs), out = [];
    if (since !== null && since !== undefined && !isNum(since)) {   // 읽지 못하는 말이면 '바뀐 것이 없다'고 하지 않는다
      const t = strip(str(since));
      if (/^[0-9]{1,9}$/.test(t)) since = Number(t);
      else if (t && !/^[0-9]{4}-[0-9]{2}-[0-9]{2}([T ][0-9]{2}:[0-9]{2}(:[0-9]{2})?([+-][0-9]{2}:[0-9]{2}|Z)?)?$/.test(t)) throw new Wrong(`언제부터인지 읽지 못했다: '${clip(t, 60)}'. 순번(예: 12)이나 날짜(2026-12-22, 2026-12-22T09:00)로 적는다`);
      else since = t.replace(' ', 'T');
    }
    for (const r of recs) {
      if (isNum(since) && (at(r, '순번') || 0) <= since) continue;
      if (typeof since === 'string' && since && text(at(r, '때')) < since) continue;
      if (!yes(at(r, '바뀐 것'))) continue;
      const {'줄': _rows, ...item} = r;
      out.push({...item, '되돌려짐': gone.has(at(r, '묶음'))});
    }
    out.reverse();
    return limit ? out.slice(0, limit) : out;
  }

  /* ---------------------------------------------------------------- 연결 따라가기(graph.py) */
  function brief(no, idx) {
    const {kind, row} = idx.get(no), out = {'번호': no, '종류': kind, '이름': nameOf(kind, row) || no};
    if (yes(at(row, '상태'))) out['상태'] = row['상태'];
    for (const key of T['날짜 칸'][kind] || []) if (yes(at(row, key))) out[key] = row[key];
    return out;
  }
  function linksOf(data, no, idx) {
    const out = {'앞': [], '뒤': []};
    const one_ = (n, e) => ({...brief(n, idx), '어디': e['어디'], '뜻': has(e, '뜻') ? e['뜻'] : '', '이음 번호': at(e, '번호')});
    for (const e of edges(data)) {
      if (e['뒤'] === no && idx.has(e['앞'])) out['앞'].push(one_(e['앞'], e));
      if (e['앞'] === no && idx.has(e['뒤'])) out['뒤'].push(one_(e['뒤'], e));
    }
    return out;
  }
  const waits = e => e['어디'] !== '이음' || at(e, '뜻') === '기다림';      // 자유 이음은 뜻이 '기다림'일 때만 기다리는 연결이다
  function steps(data, only) {
    const step = new Map();
    for (const e of only ? edges(data).filter(only) : edges(data)) { if (!step.has(e['앞'])) step.set(e['앞'], []); step.get(e['앞']).push(e['뒤']); }
    return step;
  }
  function impact(data, ids) {                                     // 이 줄들이 바뀌면 닿는 곳(가까운 것부터)과 요청서를 다시 볼 역할
    const idx = index(data), step = steps(data), seen = new Map(), who = data['담당'], roles = [], count = {};
    ids = ids.filter(n => idx.has(n));
    const first = new Set(ids);
    for (let wave = ids, n = 1; wave.length; n++) {
      const next = [];
      for (const a of wave) for (const b of step.get(a) || []) if (!seen.has(b) && !first.has(b)) { seen.set(b, n); next.push(b); }
      wave = next;
    }
    const hit = [...seen].filter(([no]) => idx.has(no)).map(([no, n]) => ({...brief(no, idx), '걸음': n})).sort(by(r => r['걸음'], r => r['번호']));
    for (const no of ids) for (const k of ['누구에게', '누가', '챙길 사람']) for (const p of many(at(idx.get(no).row, k))) if (has(who, p) && !roles.includes(p)) roles.push(p);
    for (const r of hit) count[r['종류']] = (count[r['종류']] || 0) + 1;
    return {'닿는 곳': hit, '종류별 수': count, '요청서를 다시 볼 역할': roles.map(p => ({'줄임말': p, '역할': has(who[p], '역할') ? who[p]['역할'] : p}))};
  }
  function cycles(data) {                                          // 돌고 도는 연결. 깊이 우선으로 한 번씩만
    const step = steps(data, waits), state = new Map(), found = [];
    for (const from of step.keys()) {
      if (state.has(from)) continue;
      const stack = [[from, 0]], path = [from];
      state.set(from, 1);
      while (stack.length) {
        const top = stack[stack.length - 1], list = step.get(top[0]) || [];
        if (top[1] >= list.length) { state.set(top[0], 2); stack.pop(); path.pop(); continue; }
        const next = list[top[1]++];
        if (state.get(next) === 1) found.push([...path.slice(path.indexOf(next)), next]);
        else if (!state.has(next)) { state.set(next, 1); path.push(next); stack.push([next, 0]); }
      }
    }
    return found;
  }

  /* ---------------------------------------------------------------- 글 읽기(parse.py). 식은 파이썬 것을 그대로 쓴다 */
  const RX = P['식'], WEEK = '월화수목금토일';
  const digits = s => s.replace(R(RX['몇 주일'], 'g'), (m, n) => n + '주').replace(R(RX['기간 말'], 'g'), m => P['기간'][m.replace(R('\\s', 'g'), '')])
    .replace(R(RX['세는 말'], 'g'), (m, a, b) => String('한두세네'.indexOf(a) + 1) + b);
  const NOTWORD = /[^\p{L}\p{N}]/u, norm = s => str(s).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
  function normMap(s) {                                            // 붙여 쓴 글자들과, 글자마다 원래 자리
    const chars = [], where = [];
    let i = 0;
    for (const ch of s.toLowerCase()) { if (!NOTWORD.test(ch)) for (let k = 0; k < ch.length; k++) { chars.push(ch[k]); where.push(i + k); } i += ch.length; }
    return {chars, where};
  }
  function lcs(a, b) {                                             // 함께 가진 가장 긴 조각 [길이, a 에서의 자리]
    let best = 0, spot = -1, prev = new Array(b.length + 1).fill(0);
    for (let i = 1; i <= a.length; i++) {
      const cur = new Array(b.length + 1).fill(0);
      for (let j = 1; j <= b.length; j++) if (a[i - 1] === b[j - 1] && a[i - 1] !== '\x00') { cur[j] = prev[j - 1] + 1; if (cur[j] > best) { best = cur[j]; spot = i - cur[j]; } }
      prev = cur;
    }
    return [best, spot];
  }
  function shorts(name) {                                          // 이름에서 말할 때 흔히 빼는 끝(괄호, 그다음 수량)을 뗀 것들, 긴 것부터. 너무 짧아지면 쓰지 않는다
    const bare = str(name).replace(R(RX['이름 끝 괄호']), '');
    return [...new Set([norm(bare), norm(bare.replace(R(RX['이름 끝 수량'], 'i'), ''))])].filter(w => w.length >= 4 && w.length < norm(name).length);
  }
  function picks(said, data, limit = 3) {                          // 글에 나온 줄들(나온 차례대로). 점수 100 이상 = 이름이나 번호를 그대로, 99 = 끝의 괄호·수량만 빼고 말함
    const idx = index(data), found = [], forms = new Map(), masked = said.split(''), buying = find(RX['물건에 하는 말'], said), spell = find(RX['기간의 말'], said);
    for (const m of each('담당/[\\w]+|[가-힣A-Za-z]+-\\d+', said)) if (idx.has(m[0])) {
      const {kind, row} = idx.get(m[0]);
      found.push({'번호': m[0], '종류': kind, '이름': nameOf(kind, row), '점수': 1000, '자리': m.index, '끝': end(m), '비슷한 것': []});
      masked.fill(' ', m.index, end(m));
    }
    const {chars, where} = normMap(masked.join('')), first = new Set(found.map(f => f['번호']));
    const pool = [...idx].filter(([no, x]) => P['찾는 종류'].includes(x.kind) && !first.has(no)).map(([no, x]) => [no, x.kind, norm(nameOf(x.kind, x.row)), shorts(nameOf(x.kind, x.row))]);
    while (found.length < limit) {
      const now = chars.join(''), scored = [];
      for (const [no, kind, name, brief_] of pool) {
        const size = name.length;
        if (size < 2 || found.some(f => f['번호'] === no)) continue;
        let form = name, spot = now.indexOf(name), plus = buying && kind === '자리' ? 0 : 2, cover = 100;      // 이름이 통째로 나왔다
        const cut = spot < 0 ? brief_.find(w => now.includes(w)) : undefined;
        if (cut !== undefined) { form = cut; spot = now.indexOf(cut); plus = 1; cover = 99; }
        if (spell && kind === '작업') plus += 2;
        let got = form.length;
        if (spot < 0) { [got, spot] = lcs(now, name); if (got < 3 || (got < 5 && got * 2 < size)) continue; form = name; plus = 0; cover = Math.min(98, round(100 * got / size)); }
        const next = now.slice(spot + got, spot + got + 4), prior = now.slice(Math.max(0, spot - 4), spot);
        const told = P['종류 말'].some(([w, k]) => k === kind && (next.startsWith(w) || prior.endsWith(w)));
        scored.push([got + (told ? 3 : 0) + plus, cover, spot, got, no, kind, name, form]);
      }
      if (!scored.length) break;
      scored.sort(by(s => -s[0], s => -s[1]));
      const [rank, cover, spot, got, no, kind, , form] = scored[0], thing = s => ({'번호': s[4], '종류': s[5], '이름': nameOf(s[5], idx.get(s[4]).row)});
      const near = scored.slice(1).filter(s => (s[0] >= rank - 1 && s[2] < spot + got && s[2] + s[3] > spot && !(s[2] >= spot && s[2] + s[3] <= spot + got && s[3] < got)) || (cover >= 99 && s[6].includes(form))).slice(0, 3);
      found.push({'번호': no, '종류': kind, '이름': nameOf(kind, idx.get(no).row), '점수': cover, '자리': where[spot], '끝': where[spot + got - 1] + 1, '비슷한 것': near.map(thing)});
      chars.fill('\x00', spot, spot + got);
      forms.set(no, form);
    }
    // '해석 PC 새 파이썬 환경'(이름은 '해석 PC의 새 파이썬 환경')에서 앞의 '해석 PC'는 따로 말한 줄이 아니다
    const part_ = f => found.some(g => g['점수'] < 99 && f['끝'] <= g['자리'] && !strip(said.slice(f['끝'], g['자리'])) && norm(g['이름']).includes(forms.has(f['번호']) ? forms.get(f['번호']) : '\x00'));
    return found.filter(f => !part_(f)).sort(by(f => f['자리']));
  }
  const guess = (m, d, now, past) => { const y = part(now).y; if (past) for (const yy of [y, y - 1]) { const got = ymd(yy, m, d); if (got !== null && now - got >= 0 && now - got <= 200) return got; } for (const yy of [y, y + 1]) { const got = ymd(yy, m, d); if (got !== null && got >= later(now, -45)) return got; } return ymd(y + 1, m, d); };
  function month(m, now, y, past) {
    if (!(m >= 1 && m <= 12)) return null;
    const p = part(now);
    if (past && (p.m - m + 12) % 12 <= 6) return `${pad(p.y - (m > p.m ? 1 : 0), 4)}-${pad(m)}`;       // '10월에 요청했다'
    return `${pad(y ? y : m >= p.m - 1 ? p.y : p.y + 1, 4)}-${pad(m)}`;
  }
  function onWeekday(now, name, weeks) {
    const want = WEEK.indexOf(name), today_ = weekday(now);
    if (weeks === undefined) return later(now, (((want - today_) % 7) + 7) % 7 || 7);                 // 다가오는 그 요일(오늘은 빼고)
    return later(now, 7 * weeks + want - today_);
  }
  function dates(said, now) {                                      // 글 속의 날짜들 [값, 시작, 끝, 덧말] — 나온 차례대로
    const out = [], used = new Array(said.length).fill(false), p = part(now);
    const add = (m, value, note = '') => {
      if (value === null || used.slice(m.index, end(m)).some(Boolean)) return;
      out.push([isNum(value) ? iso(value) : value, m.index, end(m), note]);
      used.fill(true, m.index, end(m));
    };
    const past = m => { const tail = said.slice(end(m)); return Boolean(find(RX['지난 일'], tail)) && !start(RX['앞으로'], tail); };       // '화요일에 받았다'의 화요일은 지난 화요일이다
    for (const m of each('(?<!\\d)(20\\d\\d)\\s*(?:[-./]|년)\\s*(\\d{1,2})\\s*(?:[-./]|월)\\s*(\\d{1,2})\\s*일?', said)) add(m, ymd(pint(m[1]), pint(m[2]), pint(m[3])));
    for (const m of each('(?<!\\d)(20\\d\\d)\\s*(?:-|년)\\s*(\\d{1,2})\\s*월?\\s*(?:말|중순|안)?', said)) add(m, month(pint(m[2]), now, pint(m[1])));
    for (const m of each('내년\\s*(\\d{1,2})\\s*월(?:\\s*(\\d{1,2})\\s*일)?', said)) add(m, m[2] ? ymd(p.y + 1, pint(m[1]), pint(m[2])) : month(pint(m[1]), now, p.y + 1));
    for (const m of each('(?:지난|저번)\\s*달(?:\\s*(\\d{1,2})\\s*일)?', said)) { const y = p.m === 1 ? p.y - 1 : p.y, mo = p.m === 1 ? 12 : p.m - 1; add(m, m[1] ? ymd(y, mo, pint(m[1])) : `${pad(y, 4)}-${pad(mo)}`); }
    for (const m of each('다음\\s*달\\s*(\\d{1,2})\\s*일', said)) add(m, ymd(p.m === 12 ? p.y + 1 : p.y, p.m === 12 ? 1 : p.m + 1, pint(m[1])));
    for (const m of each('(?<!\\d)(\\d{1,2})\\s*월\\s*(\\d{1,2})\\s*일', said)) add(m, guess(pint(m[1]), pint(m[2]), now, past(m)));
    for (const m of each('(?<![\\w/.-])(\\d{1,2})[/-](\\d{1,2})(?![\\d/.-])(?!\\s*(?:개|명|대|건|주|단계|번|배|%))', said)) add(m, guess(pint(m[1]), pint(m[2]), now, past(m)));
    for (const m of each('(?<!\\d)(\\d{1,2})\\s*월\\s*(?:말|중순|안)?(?!\\s*\\d)', said)) add(m, month(pint(m[1]), now, undefined, past(m)));
    for (const m of each('다음\\s*달|이번\\s*달\\s*말?|월말|연말', said)) {
      const word = m[0].replace(R('\\s', 'g'), '');
      if (word === '연말') add(m, ymd(p.y, 12, 31));
      else if (word.startsWith('다음')) add(m, month(p.m === 12 ? 1 : p.m + 1, now, p.y + (p.m === 12 ? 1 : 0)));
      else add(m, `${pad(p.y, 4)}-${pad(p.m)}`);
    }
    for (const m of each('(다음|이번|지난|저번)\\s*주\\s*(?:([월화수목금토일])요일)?', said)) add(m, onWeekday(now, m[2] || '금', m[1] === '다음' ? 1 : m[1] === '이번' ? 0 : -1), m[2] ? '' : `'${strip(m[0])}'는 그 주 금요일로 읽음`);
    for (const m of each('((?:지난|저번)\\s*)?(?<![가-힣])([월화수목금토일])요일', said)) add(m, m[1] || past(m) ? later(now, -((((weekday(now) - WEEK.indexOf(m[2])) % 7) + 7) % 7 || 7)) : onWeekday(now, m[2]));
    for (const m of each('(\\d+)\\s*(일|주|달|개월)\\s*전(?=에|\\s|$)', said)) if (past(m)) add(m, m[2] === '일' || m[2] === '주' ? later(now, -pint(m[1]) * (m[2] === '주' ? 7 : 1)) : shift(iso(now), 0, -pint(m[1])));
    for (const m of each('어제|엊그제|그저께|그제', said)) add(m, later(now, m[0] === '어제' ? -1 : -2));
    for (const m of each('(\\d+)\\s*(일|주)\\s*(뒤|후)(?!로)', said)) add(m, later(now, pint(m[1]) * (m[2] === '주' ? 7 : 1)));
    for (const m of each('오늘|내일|모레|글피', said)) add(m, later(now, ['오늘', '내일', '모레', '글피'].indexOf(m[0])));
    return out.sort(by(d => d[1]));
  }
  function shift(value, days, months) {                            // 날짜 글을 밀거나 당긴다. 달만 적힌 값은 달로만 밀고, 날로 밀면 그 달 마지막 날에서 민다
    const got = day(value);
    if (!got) return null;
    if (months) {
      const p = part(got.n), n = p.y * 12 + p.m - 1 + months, y = Math.floor(n / 12), m = n - y * 12 + 1;
      if (got.month) return `${y < 0 ? '-' + pad(-y, 3) : pad(y, 4)}-${pad(m)}`;
      if (!(y >= 1 && y <= 9999)) throw new Odd('날짜가 너무 멀다');
      return iso(ymd(y, m, Math.min(p.d, monthEnd(y, m))));
    }
    return iso(later(got.n, days));
  }
  const cutSpans = (s, spans) => { for (const [a, b] of spans.slice().sort((x, y) => y[0] - x[0] || y[1] - x[1])) s = s.slice(0, a) + ' ' + s.slice(b); return s; };
  const tidy = s => strip(s.replace(R('\\s+', 'g'), ' '), ' \t,.:：;·-~∼–—');
  const escape_ = ch => ch.replace(/[\\^$.*+?()[\]{}|/]/g, '\\$&');
  function rolesIn(said, data) {                                   // 글에 나온 담당들 [[줄임말, 시작, 끝]] — 자료에 적힌 차례대로
    const out = [];
    for (const [key, row] of Object.entries(data['담당'])) {
      const name = has(row, '역할') ? row['역할'] : '';
      for (const form of new Set([key, name, strip(name.replace(R('\\(.*?\\)|\\s*담당', 'g'), '')), has(row, '이름') ? row['이름'] : ''])) {
        const flat = form.replace(R('\\s+', 'g'), '');
        if (flat.length < 2) continue;
        for (const m of said.matchAll(new RegExp([...flat].map(escape_).join(`[${CLS.s}]*`), 'giu'))) out.push([key, m.index, end(m)]);
      }
    }
    return out;
  }
  function roleNear(said, data) {                                  // 담당을 가리키는 말 가장 가까이에 나온 담당 [줄임말, [시작, 끝]]
    const cue = find(RX['맡는 말'], said);
    if (!cue) return [null, null];
    const all = rolesIn(said, data);
    const old = all.map(([, a, b]) => [a, start(RX['앞사람'], said.slice(b)), b]).filter(([, m]) => m).map(([a, m, b]) => [a, b + m[0].length]).filter(([, b]) => all.some(([, c]) => c >= b)).sort(by(x => x[0], x => x[1]))[0];
    if (old) {                                                     // '구매 담당에서 측정 담당으로' 는 앞사람을 빼고 읽는다
      const [key, span] = roleNear(said.slice(0, old[0]) + said.slice(old[1]), data);
      return [key, span && span.map(n => n + (n >= old[0] ? old[1] - old[0] : 0))];
    }
    let best = null;
    for (const [key, a, b] of all) {
      const gap = a <= cue.index && cue.index < b ? 0 : Math.min(Math.abs(cue.index - b), Math.abs(a - end(cue)));
      if (!best || gap < best.gap || (gap === best.gap && a - b < best.size)) best = {gap, size: a - b, key, span: [a, b]};
    }
    return best && best.gap <= 12 ? [best.key, best.span] : [null, null];
  }
  const TAIL = s => s.replace(R(RX['더함 꼬리'], 'g'), '');
  const whole = (src, s) => R(`^(?:${src})(?![^])`).exec(s);       // re.fullmatch
  function ready(flat, words, until = false) {                     // 상태를 뜻하는 말이 끝에 가장 가까이 나온 것 [끝 자리, 길이, 상태]. '완료 예정 · 받았는지'처럼 아직인 말은 뺀다. until = '언제까지'가 있는 말
    const hits = words.flatMap(([word, list]) => list.filter(s => flat.includes(s)).map(s => [flat.lastIndexOf(s) + s.length, s.length, word]))
      .filter(h => h[2] === '모름' || !(start(RX['아직인 말'], flat.slice(h[0])) || (until && start(RX['맨 이름씨'], flat.slice(h[0] - h[1])))));
    return hits.length ? hits.reduce((x, y) => (less(y[0], x[0]) || less(y[1], x[1]) || less(y[2], x[2])) > 0 ? y : x) : null;
  }
  function several(raw, rows, data, now) {                         // 줄 여럿을 한 번에 말했을 때 → [[줄, 초안 또는 null]]. 저마다 할 말이 있으면 따로, 나란히 적고 한 번만 말했으면 모두에게. 그렇게 읽을 수 없으면 null
    const between = rows.slice(1).map((b, i) => raw.slice(rows[i]['끝'], b['자리'])), after = raw.slice(rows[rows.length - 1]['끝']);
    const ids = rows.map(r => { const s = str(r['번호']), cut = s.lastIndexOf('-'); return cut < 0 ? ['', s] : [s.slice(0, cut), s.slice(cut + 1)]; });
    if (rows.length === 2 && strip(between[0]) === '부터' && start('\\s*까지', after)) {      // '이용권-1부터 이용권-3까지'
      if (ids[0][0] !== ids[1][0] || ids.some(i => !/^[0-9]{1,6}$/.test(i[1])) || !raw.slice(rows[0]['자리']).startsWith(str(rows[0]['번호']))) return null;
      const idx = index(data), rest = after.replace(R('^\\s*까지'), ''), out = [], from = Number(ids[0][1]);
      for (let n = from; n <= Math.min(Number(ids[1][1]), from + 200); n++) { const no = `${ids[0][0]}-${n}`; if (idx.has(no)) out.push([{'번호': no, '이름': nameOf(idx.get(no).kind, idx.get(no).row)}, one(no + rest, data, now, null, true)]); }
      return out;
    }
    const cuts = [0, ...rows.slice(1).map(r => r['자리']), raw.length], got = rows.map((_r, i) => one(raw.slice(cuts[i], cuts[i + 1]), data, now, null, true));
    if (got.every(Boolean)) return rows.map((r, i) => [r, got[i]]);
    if (between.every(t => whole(RX['나란히'], t))) {
      const lead = raw.slice(0, rows[0]['자리']), alike = rows.map(r => one(`${lead} ${r['번호']}${after}`, data, now, null, true));
      return alike.some(Boolean) ? rows.map((r, i) => [r, alike[i]]) : null;
    }
    return got.some(Boolean) && (got[0] || !whole(RX['임자말'], between[0])) ? rows.map((r, i) => [r, got[i]]) : null;
  }
  function one(said, data, now, last, alone = false) {             // 한 마디 → 초안 또는 null(못 읽음). last = 앞 마디에서 다룬 줄. alone = 줄 하나만 본다
    const raw = digits(strip(said)), line = norm(raw), when = dates(raw, now), idx = index(data), found = picks(raw, data);
    const draft = {'말': strip(said), '일': [], '알림': [], '날짜 덧말': when.filter(d => d[3]).map(d => [d[0], d[3]]), '후보': {}, '대상': null};
    for (const f of found) if (f['비슷한 것'].length) draft['후보'][f['번호']] = [{'번호': f['번호'], '종류': f['종류'], '이름': f['이름']}, ...f['비슷한 것']];
    const cutting = P['끊는 말'].some(w => line.includes(w)), linking = cutting || P['잇는 말'].some(w => line.includes(w));
    const head = start(RX['더함 머리'], raw, 'i'), own = find(RX['적은 글'], raw), typed = Boolean(own || (head && head.groups.colon));       // '새 작업: …' · '메모: …' 의 뒤는 적은 글이라 줄 이름이나 물음이 나와도 그대로 둔다
    const asked = !typed && find(RX['묻는 말'], raw) && !find(RX['부탁하는 말'], raw), called = r => r['이름'] || r['번호'];
    const restOf = chosen => {                                     // 초안에 넣지 않은 줄이 있으면 알린다. 담당 이름의 한 조각이 줄 이름과 겹친 것은 뺀다
      const who = rolesIn(raw, data);
      return found.filter(r => !chosen.includes(r['번호']) && !who.some(([, a, b]) => r['점수'] < 99 ? a < r['끝'] && r['자리'] < b : a <= r['자리'] && r['끝'] <= b)).map(r => `'${called(r)}'도 나왔지만 이 초안에는 넣지 않았다 — 한 줄에 하나씩 나눠 적는다`);
    };
    const link = ([a, b]) => {
      if (find(RX['하지 말라는 말'], raw)) return null;             // '끊지 마 · 잇지 말자'
      if (cutting) draft['일'] = [{'일': '끊음', '앞': a['번호'], '뒤': b['번호'], '양쪽': true}];
      else {
        const m = find('있어야|필요하|필요해|필요로|기다린|기다려', raw);
        let first = a, second = b;
        if (m) {                                                   // 그 말 바로 앞에 나온 것이 '먼저 있어야 하는 것'
          const before = [a, b].filter(f => f['자리'] < m.index);
          first = before.length ? before.reduce((x, y) => y['자리'] > x['자리'] ? y : x) : a;
          second = first === a ? b : a;
        } else if (slot(a['종류'], b['종류']) === '이음' && slot(b['종류'], a['종류']) !== '이음') [first, second] = [b, a];
        const loose = !m && slot(first['종류'], second['종류']) === '이음';      // '이어줘'만으로는 기다리는 사이인지 알 수 없다
        draft['일'] = [{'일': '이음', '앞': first['번호'], '뒤': second['번호'], ...(loose ? {'뜻': '관련'} : {})}];
      }
      draft['대상'] = b['번호'];
      draft['알림'].push(...restOf([a['번호'], b['번호']]));
      return draft;
    };
    const sure = found.filter(f => f['점수'] >= 100), known = found.filter(f => f['점수'] >= 99);
    if (linking && known.length >= 2 && !typed && !asked) return known.length === 2 ? link(known) : null;      // 셋이 넘으면 어느 둘을 말하는지 알 수 없다
    // ---- 메모
    let m = find('메모(?!\\s*[가이]\\s)\\s*(?:를|을|는|은)?\\s*(?:(?:추가|남겨|적어)(?:\\s*해)?(?:\\s*(?:줘|주세요|둬|놔))?)?\\s*[:：,]?\\s*', raw);
    if (m) {
      const lead = raw.slice(0, m.index), body = strip(TAIL(raw.slice(end(m))), ' .,:：'), about = strip(lead) ? picks(lead, data, 1) : [];
      if (body && start(RX['메모 비움'], body)) {                    // '메모를 지워줘' 는 새 메모가 아니다
        if (find(RX['하지 말라는 말'], body) || !about.length || about[0]['종류'] !== '갖출 것') return null;
        draft['일'] = [{'일': '고침', '번호': about[0]['번호'], '칸': {'메모': ''}}];
        draft['대상'] = about[0]['번호'];
        return draft;
      }
      if (body) {
        if (about.length && about[0]['종류'] === '갖출 것') {      // 지금 메모 뒤에 덧붙인다(통째로 바꾸면 그 사이에 적은 것이 사라진다)
          const p = part(now);
          draft['일'] = [{'일': '고침', '번호': about[0]['번호'], '덧붙임': {'메모': `${p.m}-${p.d} ${body}`}}];
        } else {
          draft['일'] = [{'일': '더함', '종류': '더한 것', '칸': {'종류': '메모', '이름': clip(body, 30), '내용': body, '날짜': iso(now)}}];
          if (about.length) draft['일'].push({'일': '이음', '앞': '@1', '뒤': about[0]['번호'], '뜻': '메모'});
        }
        draft['대상'] = about.length ? about[0]['번호'] : null;
        return draft;
      }
    }
    // ---- 더함
    let word = null, rest = '';
    if (head && (head.groups.colon || head.groups.verb || find(RX['더함 꼬리'], raw) || (head.groups.new && !sure.length))) {
      word = P['더함 말'].find(w => w[0].toLowerCase() === head.groups.kind.toLowerCase());
      rest = TAIL(raw.slice(end(head)));
    } else if (find(RX['더함 꼬리'], raw) && !(linking && found.length >= 2)) {
      word = P['더함 말'].find(w => raw.includes(w[0])) || null;
      rest = TAIL(raw);
    }
    if (word) {
      const [, kind, sub] = word;
      let [who, span] = roleNear(rest, data);
      if (who && start('\\s*(?:담당자?)?\\s*(?:에게|한테|께)', rest.slice(span[1])) && !(kind === '갖출 것' && rest.slice(span[1]).includes('받'))) who = null;     // '…에게 요청'은 맡는 사람이 아니라 받는 쪽이다
      if (who) {
        const tail = start('\\s*(?:담당자?)?\\s*(?:이|가|에게|한테)?\\s*(?:맡\\S*|받\\S*)?', rest.slice(span[1])), lead = find('(?:누가|누구에게|담당자?(?:는|은)?)\\s*$', rest.slice(0, span[0]));
        rest = rest.slice(0, lead ? lead.index : span[0]) + ' ' + rest.slice(span[1] + tail[0].length);
      }
      const spans = [], named = {};
      for (const [value, a, b] of dates(rest, now)) {              // ', 시작 1월 5일'처럼 이름표가 붙은 날짜는 이름표까지 뗀다
        const tag = find(RX['날짜 이름표'], rest.slice(0, a));
        spans.push([tag ? tag.index : a, b]);
        if (tag) { const k = tag[1].replace(R('\\s', 'g'), ''); if (!has(named, k)) named[k] = value; }
      }
      rest = cutSpans(rest, spans);
      rest = rest.replace(R(spans.length ? '(?<=\\s)(부터|까지|[~∼–—])(?=\\s|,|$)' : '(?<=\\s)(부터|까지)(?=\\s|,|$)', 'g'), ' ');
      const tracks = ['가상설계', '가상검정', 'MBSE'].filter(t => norm(rest).includes(norm(t))), name = tidy(rest);
      if (!name) return null;
      let values = {'이름': name};
      const first = when.length ? when[0][0] : null;
      if (kind === '갖출 것') { if (sub) values['묶음'] = sub; if (who) values['누구에게'] = who; if (first) values['필요한 날'] = first; }
      else if (kind === '작업') {
        if (has(named, '시작') || has(named, '끝')) {
          for (const k of ['시작', '끝']) if (has(named, k)) values[k] = named[k];
          const left = when.map(d => d[0]).filter(d => !Object.values(named).includes(d));
          if (left.length && Object.keys(values).length === 2) values[has(named, '시작') ? '끝' : '시작'] = left[0];
        } else if (when.length >= 2) { values['시작'] = first; values['끝'] = when[1][0]; } else if (first) values['끝'] = first;
        if (who) values['누가'] = who;
      } else if (kind === '마일스톤') { values['종류'] = sub; if (first) values['날짜'] = first; }
      else if (kind === '정할 것') { if (who) values['누가'] = who; if (first) values['언제까지'] = first; }
      else if (kind === '이번 2주') {
        values = {'할 일': name};
        if (first) values['언제'] = first;
        values['누가'] = who || text(at(data['문서'], '보내는 쪽'));
        if (!who && values['누가']) draft['알림'].push(`누가 할지 말하지 않아 '${at(at(data['담당'], values['누가']) || {}, '역할') || values['누가']}'(으)로 둠`);
      } else { values = {'이름': clip(name, 30), '종류': sub, '내용': name}; if (first) values['날짜'] = first; }
      if (tracks.length && kind !== '이번 2주') {
        values['갈래'] = kind === '작업' ? tracks[0] : tracks;
        if (kind === '작업' && tracks.length > 1) draft['알림'].push(`작업의 갈래는 하나만 넣을 수 있어 '${tracks[0]}'(으)로 둠`);
      }
      draft['일'] = [{'일': '더함', '종류': kind, '칸': values}];
      return draft;
    }
    if (asked) return null;                                        // '지워도 될까? · 받았나?' 는 시킨 것이 아니다
    if (linking && found.length >= 2 && !typed) return link(found);
    if (!alone && known.length >= 2 && !own) {                     // ---- 줄 여럿을 한 번에
      const rows = found.length >= 3 ? picks(raw, data, 12).filter(f => f['점수'] >= 99) : known, got = several(raw, rows, data, now);
      if (got && got.length) {
        for (const [r, p] of got) {
          if (!p) { draft['알림'].push(`'${called(r)}'에 할 일은 읽지 못했다 — 한 줄에 하나씩 나눠 적는다`); continue; }
          draft['일'].push(...p['일']);
          for (const t of p['알림']) if (!draft['알림'].includes(t)) draft['알림'].push(t);
          Object.assign(draft['후보'], p['후보']);
        }
        return draft;
      }
    }
    let target = known[0] || found[0] || null;
    if (!target && last && idx.has(last) && start(RX['이어 말함'], raw)) target = {'번호': last, '종류': idx.get(last).kind, '자리': -1, '끝': -1};
    if (!target) return null;
    const no = target['번호'], kind = target['종류'], row = idx.get(no).row, fields = new Set(K[kind]['칸'].map(f => f['열쇠']));
    draft['대상'] = no;
    const outside = target['자리'] >= 0 ? cutSpans(raw, [[target['자리'], target['끝']]]) : raw, flat = norm(outside), values = {}, main = P['대표 날짜'][kind];
    if (!alone && !own && !find(RX['바꿔 적기'], outside)) draft['알림'].push(...restOf([no]));
    if (find(RX['그만두는 말'], outside)) return null;
    // ---- 지움: 줄 이름 바로 뒤의 '지워줘'만 줄을 지운다. 칸 이름이 앞에 있으면 그 칸을 비우고, 다른 말이 섞였으면 못 읽은 것으로 둔다
    if (P['지우는 말'].some(w => flat.includes(w))) {
      const wipe = find(RX['비우는 말'], outside);
      if (find(RX['하지 말라는 말'], outside) || !wipe) return null;
      const before = outside.slice(0, wipe.index);
      if (whole(RX['이름뿐'], target['자리'] < 0 ? before.replace(R(RX['이어 말함']), '') : before)) { draft['일'] = [{'일': '지움', '번호': no}]; return draft; }
      const free = K[kind]['칸'].filter(f => !f['꼭'] && f['꼴'] !== '표').map(f => f['열쇠']).concat(kind === '갖출 것' ? ['챙길 사람'] : []).sort((a, b) => [...b].length - [...a].length);
      const key = free.find(k => find([...k].map(ch => ch === ' ' ? '\\s*' : escape_(ch)).join('') + '\\s*칸?\\s*(?:을|를|은|는|만|도)?\\s*(?:다|전부|모두)?\\s*$', before));
      if (!key) return null;
      draft['일'] = [{'일': '고침', '번호': no, '칸': {[key]: ''}}];
      return draft;
    }
    // ---- 고침
    m = find('(\\d+)\\s*(일|주|달|개월)\\s*(?:씩|만|정도)?\\s*(미뤄|미루|늦춰|늦추|연기|뒤로|당겨|당기|앞당)', outside);
    if (m && find(RX['하지 말라는 말'], outside)) return null;       // '2주 미루지 말자 · 미루면 안 된다'
    if (m) {
      const n = pint(m[1]) * (['당겨', '당기', '앞당'].includes(m[3]) ? -1 : 1), monthly = m[2] === '달' || m[2] === '개월';
      const keys = kind === '작업' ? (flat.includes('시작') && !flat.includes('끝') ? ['시작'] : flat.includes('끝') && !flat.includes('시작') ? ['끝'] : ['시작', '끝']) : [kind === '갖출 것' && flat.includes('마지막') ? '마지막 날' : main];
      for (const key of keys) {
        if (key && yes(at(row, key))) values[key] = shift(row[key], monthly ? 0 : n * (m[2] === '주' ? 7 : 1), monthly ? n : 0);
        else if (key) draft['알림'].push(`'${key}'가 비어 있어 밀지 못함`);
      }
    }
    const negative = find(RX['아니라는 말'], outside);
    let status = null;
    if (has(P['상태 말'], kind) && !negative) {
      const hit = ready(flat, P['상태 말'][kind], dates(outside, now).some(d => start('\\s*까지', outside.slice(d[2]))));
      if (hit) status = hit[2];
    } else if (kind === '이번 2주' && !negative && (ready(flat, P['끝낸 말']) || whole(RX['했다뿐'], flat))) {
      draft['일'] = [{'일': '지움', '번호': no}];
      draft['알림'].push('끝낸 할 일은 목록에서 지움(기록에는 남는다)');
      return draft;
    }
    if (status) { values['상태'] = status; if (at(row, '상태') === status) draft['알림'].push(`이미 '${status}'(으)로 되어 있다`); }
    const [told, was] = renewed(dates(outside, now), outside, row, kind);
    if (told.length && !m) {
      const until = start('\\s*까지', outside.slice(told[0][2]));
      if (kind === '작업') {
        if (told.length > 2) return null;                          // 날짜 셋을 어디에 넣을지 알 수 없다
        if (told.length === 2) { values['시작'] = told[0][0]; values['끝'] = told[1][0]; }
        else values[['시작', '끝'].find(k => was && at(row, k) === was) || (find('부터|시작', outside) ? '시작' : '끝')] = told[0][0];
      } else {
        let key = main;
        if (kind === '갖출 것') {
          if (flat.includes('마지막')) key = '마지막 날';
          else if (!until && (status === '진행 중' || (at(row, '상태') === '진행 중' && find('요청|신청|시작', outside)))) key = '시작한 날';
        }
        if (key && P['된 말'].includes(status) && !until && !flat.includes(norm(key)) && !flat.includes('마지막')) draft['알림'].push(`'${key}'은(는) 그대로 뒀다 — 말한 날(${told[0][0]})은 '${status}'이(가) 된 날로 읽었다`);
        else if (key) values[key] = told[0][0];
        for (const d of told.slice(1)) draft['알림'].push(`날짜 '${d[0]}'도 나왔지만 넣지 않았다`);
      }
    }
    const [who] = roleNear(outside, data);
    if (who) {
      const key = outside.includes('챙길') && kind === '갖출 것' ? '챙길 사람' : kind === '갖출 것' ? '누구에게' : '누가';
      if (fields.has(key) || key === '챙길 사람') values[key] = who;
    }
    const w = find('(\\d+(?:\\.\\d+)?)\\s*주\\s*(?:가|나|쯤|정도)?\\s*(?:걸|소요)', outside) || find('걸리는\\s*주\\s*(?:는|은|를|을)?\\s*[:：]?\\s*(\\d+(?:\\.\\d+)?)', outside);
    if (w && kind === '갖출 것') values['걸리는 주'] = Number(ascii(w[1]));
    for (const [key, options] of [['갈래', TRACKS], ['묶음', T['묶음']], ['종류', T['날 종류']]]) if (outside.includes(key) && fields.has(key)) {
      const pick = options.filter(o => norm(outside.slice(outside.indexOf(key) + key.length)).includes(norm(o)));
      if (!pick.length) continue;
      values[key] = key === '갈래' && ['갖출 것', '마일스톤', '더한 것'].includes(kind) ? pick : pick[0];
      if (key === '갈래' && pick.length > 1 && !isList(values[key])) draft['알림'].push(`${kind}의 갈래는 하나만 넣을 수 있어 '${pick[0]}'(으)로 둠`);
    }
    const f = find(RX['적은 글'], outside) || find(RX['바꿔 적기'], outside);
    if (f && fields.has(f[1])) values[f[1]] = strip(f[2], ' .');
    if (!yes(values)) return null;
    draft['일'] = [{'일': '고침', '번호': no, '칸': values}];
    return draft;
  }
  function renewed(said, text_, row, kind) {                       // '1월 5일에서 1월 8일로 · 1월 5일 말고 1월 8일'의 앞 날짜는 지금 값이니 뺀다 → [남은 날짜들, 맨 앞에서 뺀 값 또는 null]
    const left = [], mine = Object.values(row).filter(v => typeof v === 'string');
    let was = null;
    for (let i = 0; i < said.length; i++) {
      if (i + 1 < said.length) {
        const gap = text_.slice(said[i][2], said[i + 1][1]), tail = text_.slice(said[i + 1][2]);
        const to = start('\\s*(?:으로|로)', tail);
        if (start(RX['말고'], gap) || (to && (start('\\s*에서', gap) || (mine.includes(said[i][0]) && whole(RX['곁들인 값'], gap)))) || (start(RX['화살표'], gap) && (kind !== '작업' || [at(row, '시작'), at(row, '끝')].includes(said[i][0])))) { if (!left.length) was = said[i][0]; i++; }
      }
      left.push(said[i]);
    }
    return [left, was];
  }
  function apart(said) {                                           // '…했다, …' · '…미뤄줘 / …'처럼 한 줄에 이어 적은 말을 나눈다. 뒤에 제 할 말이 없으면 한 마디로 둔다. 메모와 쌍점 뒤는 적은 글이라 나누지 않는다
    const cuts = each(RX['끝난 마디'], said), out = [];
    let from = 0;
    for (const [i, m] of cuts.entries()) {
      if (find('[:：]|메모', said.slice(from, m.index))) break;
      const after = said.slice(end(m), i + 1 < cuts.length ? cuts[i + 1].index : said.length);
      if (start(RX['이어 말함'], after) || find(RX['제 할 말'], after)) { out.push(said.slice(from, m.index)); from = end(m); }
    }
    return [...out, said.slice(from)];
  }
  function splitText(said) {                                       // 말을 마디로: 줄바꿈, 마침표·물음표·느낌표, '그리고', '…했다,'
    return str(said).split(R('[\\r\\n]+|(?<=[.!?。])\\s+|\\s+그리고\\s+|\\s*;\\s*|(?<=[했됐였았었])고\\s+')).flatMap(apart).map(p => strip(p.replace(R('^\\s*(그리고|또한|또)\\s+'), ''))).filter(p => norm(p).length >= 2);
  }
  const usedIn = ops => new Set(ops.flatMap(op => ['번호', '앞', '뒤'].map(k => at(op, k)).filter(yes).map(str)));
  function read(said, data, now) {                                 // 글 → {'초안', '못 읽은 것'}
    const drafts = [], lost = [];
    let last = null;
    for (const p of splitText(said)) {
      let draft = null;
      try { draft = one(p, data, now, last); } catch (e) { draft = null; }
      if (!draft || !draft['일'].length) { lost.push(p); last = null; continue; }
      const {'대상': target, '날짜 덧말': notes, ...rest} = draft, used = usedIn(rest['일']), done = JSON.stringify(rest['일']);
      last = target;                                               // 줄을 더했거나 여럿을 다뤘으면 '그거'가 무엇인지 알 수 없다
      rest['후보'] = Object.fromEntries(Object.entries(rest['후보']).filter(([no]) => used.has(no)));
      rest['알림'] = rest['알림'].concat(notes.filter(([value, note]) => done.includes(value) && !rest['알림'].includes(note)).map(n => n[1]));
      drafts.push(rest);
    }
    return {'초안': drafts, '못 읽은 것': lost};
  }

  /* ---------------------------------------------------------------- 제안(suggest.py). 제안은 제안일 뿐 — 자료를 바꾸는 것은 사람이 눌렀을 때 */
  const dateOf = x => { try { const got = day(x); return got ? got.n : null; } catch (e) { if (e instanceof Wrong) return null; throw e; } };
  const listNames = (rows, limit = 4) => rows.slice(0, limit).map(r => str(['이름', '할 일', '역할'].map(k => at(r, k)).find(yes) || at(r, '번호'))).join(', ') + (rows.length > limit ? ` 밖에 ${rows.length - limit}개` : '');
  function rules(data, now) {
    const idx = index(data), out = [], SOON = T['곧 제안'];
    const add = (key, rule, level, words, ids, ops = [], act = '') => out.push({'열쇠': key, '규칙': rule, '세기': level, '글': words, '대상': ids, '할 일': ops, '할 일 이름': act, '누름': '', '낸 곳': '규칙'});
    const edit = (no, values) => [{'일': '고침', '번호': no, '칸': values}], N = r => str(must(r, '이름'));
    const soon = [];
    for (const row of data['갖출 것']) {                           // 기한
      const [level, words] = flag(row, now);
      const doing = at(row, '상태') === '진행 중', due = ['마지막 날', '필요한 날'].map(k => at(row, k)).find(yes);
      if (level >= 2) add(`기한:${row['번호']}:${level}:${due === undefined ? '' : str(due)}`, '기한', level, `'${N(row)}' — ${words}`, [row['번호']], edit(row['번호'], {'상태': doing ? '준비됨' : '진행 중'}), doing ? "받았으면 '준비됨'으로" : "요청했으면 '진행 중'으로");
      else if (level === 1) soon.push(row);
    }
    if (soon.length) add('곧:' + soon.map(r => r['번호']).join(','), '곧 챙길 것', 1, `${SOON}일 안에 시작(요청)하거나 받아야 하는 것 ${soon.length}개: ${listNames(soon)}`, soon.map(r => r['번호']));
    for (const [kind, key, word, josa] of [['작업', '시작', '시작', '이'], ['마일스톤', '날짜', '날짜', '가'], ['이을 곳', '목표일', '목표일', '이']]) for (const row of rowsOf(data, kind)) {     // 막힘 — 기다리는 것이 아직 없다
      const lack = listOr(at(row, '필요')).filter(n => idx.has(n) && !met(idx.get(n).row)).map(n => idx.get(n).row), when = dateOf(at(row, key));
      if (!lack.length) {
        if (kind === '이을 곳' && when !== null && when < now && at(row, '상태') !== '이어짐')      // 기다리는 것은 없는데 아직 안 이었다
          add(`지남:${row['번호']}:${str(row[key])}`, '지난 날', 2, `이을 곳 '${N(row)}' — 잇기로 한 날(${str(row[key])})이 ${now - when}일 지났다(지금 '${text(at(row, '상태'))}')`, [row['번호']], edit(row['번호'], {'상태': '이어짐'}), "이었으면 '이어짐'으로");
        continue;
      }
      const no = row['번호'], ids = [no, ...lack.map(r => r['번호'])], tail = `기다리는 것 ${lack.length}개가 아직 없다: ${listNames(lack)}`;
      if (kind === '이을 곳' && at(row, '상태') === '이어짐') add(`막힘:${no}:이어짐`, '상태가 어긋남', 2, `이을 곳 '${N(row)}' — 이어졌다고 적었는데 ${tail}`, ids);
      else if (when !== null && when - now <= SOON) {
        const left = when - now, level = left > 0 ? 2 : 3, said = left > 0 ? `${word}까지 ${left}일 남았는데` : `${word}(${str(row[key])})${josa} ${left ? '지났는데' : '오늘인데'}`;
        add(`막힘:${no}:${level}:${str(row[key])}:${lack.length}`, '막힘', level, `${kind} '${N(row)}' — ${said} ${tail}`, ids);
      }
    }
    for (const [kind, key, word] of [['작업', '끝', '끝나는 날'], ['마일스톤', '날짜', '날짜'], ['이을 곳', '목표일', '목표일']]) for (const row of rowsOf(data, kind)) {     // 날짜가 어긋남
      const limit = dateOf(at(row, key));
      for (const no of listOr(at(row, '필요'))) {
        const x = idx.get(no), field = x ? {'갖출 것': '필요한 날', '정할 것': '언제까지'}[x.kind] : undefined, have = field ? dateOf(at(x.row, field)) : null, said = field === '언제까지' ? '정하기로 한 날' : field;
        if (limit !== null && have !== null && have > limit && !met(x.row))
          add(`날짜:${no}:${str(x.row[field])}:${row['번호']}:${str(row[key])}`, '날짜가 어긋남', 2, `'${N(x.row)}'의 ${said}(${str(x.row[field])})이 이것을 기다리는 ${kind} '${N(row)}'의 ${word}(${str(row[key])})보다 늦다`,
            [no, row['번호']], limit >= now ? edit(no, {[field]: row[key]}) : [], limit >= now ? `${said}을 ${str(row[key])} 로 당기기` : '');
      }
    }
    for (const row of data['이번 2주']) {                          // 지난 날
      const when = dateOf(at(row, '언제'));
      if (when !== null && when < now && yes(at(row, '번호'))) add(`지남:${row['번호']}:${str(row['언제'])}`, '지난 날', 2, `이번 2주 '${clip(str(row['할 일']), 40)}' — 하기로 한 날(${str(row['언제'])})이 ${now - when}일 지났다`, [row['번호']], [{'일': '지움', '번호': row['번호']}], '끝냈으면 지우기');
    }
    for (const row of data['정할 것']) {
      const when = dateOf(at(row, '언제까지'));
      if (when !== null && when < now && !met(row)) add(`지남:${row['번호']}:${str(row['언제까지'])}`, '지난 날', 2, `정할 것 '${N(row)}' — 정하기로 한 날(${str(row['언제까지'])})이 ${now - when}일 지났다(지금 '${str(row['상태'])}')`, [row['번호']], edit(row['번호'], {'상태': '정함'}), "정했으면 '정함'으로");
    }
    for (const loop of cycles(data)) add('돌기:' + loop.join('>'), '돌고 도는 연결', 2, '서로를 기다리며 돈다: ' + loop.map(n => label(n, idx)).join(' → '), loop.slice(0, -1));
    const empty = new Map();
    for (const [no, {kind, row}] of idx) {                         // 채울 것
      const keys = Object.keys(row).filter(k => row[k] === T['빈칸 말']);
      if (keys.length) add(`빈칸:${no}:${keys.join(',')}`, '채울 것', 1, `${kind} '${nameOf(kind, row)}' — 아직 적지 않은 칸: ${keys.join(' · ')}`, [no]);
      if (kind === '담당' && (!yes(at(row, '이름')) || !yes(at(row, '소속'))) && usesOf(data, no.slice(no.indexOf('/') + 1)).length) empty.set(no, row);
    }
    if (empty.size) add('담당빈칸:' + [...empty.keys()].join(','), '채울 것', 1, `이름·소속이 빈 담당 ${empty.size}곳: ${listNames([...empty.values()])}`, [...empty.keys()]);
    const touched_ = new Set(edges(data).flatMap(e => [e['앞'], e['뒤']])), alone = new Map();
    for (const [no, {kind}] of idx) if (['갖출 것', '정할 것', '작업', '마일스톤', '더한 것'].includes(kind) && !touched_.has(no)) { if (!alone.has(kind)) alone.set(kind, []); alone.get(kind).push(no); }
    for (const [kind, ids] of alone) {                             // 어디에도 이어지지 않은 것
      const tip = {'갖출 것': '어떤 일이 기다리는지 잇거나, 쓸 곳이 없으면 지운다', '작업': '무엇이 있어야 시작하는지 잇는다', '마일스톤': '무엇이 갖춰져야 하는지 잇는다', '정할 것': '이 결정에 딸린 것을 잇는다'}[kind] || '닿는 것과 잇는다';
      add(`외톨이:${kind}:${ids.join(',')}`, '이어지지 않은 것', 1, `아무것과도 이어지지 않은 ${kind} ${ids.length}개: ${listNames(ids.map(n => idx.get(n).row))} — ${tip}`, ids);
    }
    return out.sort(by(s => -s['세기']));
  }
  const sentBox = () => { const b = load('제안'); return {'상태': b['상태'] || {}, '보낸 것': b['보낸 것'] || [], '순번': b['순번'] || 0}; };
  function suggestions(data, closed) {                             // 지금의 제안(센 것부터). closed = 넘긴 것·받아들인 것도
    const b = sentBox(), idx = index(data), fresh = new Set(), past = new Date(env.now().getTime() - T['방금 날수'] * DAY);
    const since = isoTime({y: past.getFullYear(), m: past.getMonth() + 1, d: past.getDate(), H: past.getHours(), M: past.getMinutes(), S: past.getSeconds(), off: -past.getTimezoneOffset()});
    for (const rec of changesSince(since)) for (const c of rec['바뀐 것']) for (const x of ['이음', '끊음'].includes(c['무엇']) ? [c['앞'], c['뒤'], at(c, '번호')] : [at(c, '번호')]) if (yes(x)) fresh.add(x);
    const items = rules(data, today());
    for (const item of items) item['상태'] = has(b['상태'], item['열쇠']) && at(b['상태'][item['열쇠']], '상태') === PASSED ? PASSED : OPEN;      // 규칙이 낸 것은 '넘김'만 닫는다
    const gone = undone(load('기록'));
    for (const sent of b['보낸 것']) {
      const item = {...sent, '열쇠': sent['번호'], '규칙': '에이전트 제안', '누름': ''};
      if (item['상태'] === DONE && gone.has(at(item, '묶음'))) item['상태'] = OPEN;      // 받아들인 것을 되돌렸으면 다시 연다
      if (item['상태'] === OPEN && listOr(at(item, '대상')).some(t => !idx.has(t))) item['상태'] = OLD;
      items.push(item);
    }
    if (closed) {                                                  // 받아들여서 더는 찾히지 않는 규칙 제안 — 받아들일 때 적어 둔 글로 낸다
      const live = new Set(items.map(i => i['열쇠']));
      for (const [key, note] of Object.entries(b['상태'])) if (at(note, '상태') === DONE && !live.has(key) && isDict(at(note, '제안')) && !gone.has(at(note, '묶음'))) items.push({...note['제안'], '열쇠': key, '낸 곳': '규칙', '할 일': [], '할 일 이름': '', '누름': '', '상태': DONE});
    }
    for (const item of items) { item['바뀐 것과 닿음'] = listOr(at(item, '대상')).some(t => fresh.has(t)); item['세기 이름'] = T['세기 이름'][item['세기']] || ''; }
    items.sort(by(s => s['상태'] !== OPEN, s => -s['세기'], s => !s['바뀐 것과 닿음']));
    return closed ? items : items.filter(s => s['상태'] === OPEN);
  }
  const suggestion = key => { const got = suggestions(plan(), true).find(s => s['열쇠'] === key); if (!got) throw new Wrong(`제안 '${str(key)}'가 없다(자료가 바뀌어 사라졌을 수 있다)`); return got; };
  function marked(key, status, who, extra) {                       // 상태를 적은 새 제안함(쓰는 것은 부르는 쪽)
    const b = sentBox(), note = {'상태': status, '때': stamp(), '누가': clip(text(who), 60), ...(extra || {})}, sent = b['보낸 것'].find(s => s['번호'] === key);
    if (sent) Object.assign(sent, note); else b['상태'][key] = note;
    return b;
  }

  /* ---------------------------------------------------------------- 글로 간추리기(brief.py) */
  const called = kind => has(T['부르는 이름'], kind) ? T['부르는 이름'][kind] : kind;
  const shown = x => blank(x) ? '(빈칸)' : isList(x) ? x.map(str).join(', ') : str(x);
  function describe(c) {
    const what = at(c, '무엇');
    if (what === '이음' || what === '끊음') return `${what} · '${str(at(c, '앞 이름'))}' → '${str(at(c, '뒤 이름'))}' (${{'필요': '기다림', '딸린 것': '딸린 것'}[c['어디']] || (yes(at(c, '뜻')) ? c['뜻'] : '관련')})`;
    return `${what} · ${str(called(at(c, '종류')))} '${str(at(c, '이름'))}'(${str(at(c, '번호'))})` + (what === '고침' ? ` · ${str(at(c, '칸'))}: ${shown(at(c, '앞'))} → ${shown(at(c, '뒤'))}` : '');
  }
  const touched = changes => uniq(changes.flatMap(c => (['이음', '끊음'].includes(at(c, '무엇')) ? ['앞', '뒤'] : ['번호']).map(k => at(c, k)).filter(yes)));
  function feedback(data, rec) {
    const hit = impact(data, touched(listOr(at(rec, '바뀐 것'))));
    return {'닿는 곳': hit['종류별 수'], '가까운 것': hit['닿는 곳'].slice(0, 5).map(r => `${called(r['종류'])} '${r['이름']}'`), '요청서를 다시 볼 역할': hit['요청서를 다시 볼 역할'].map(r => r['역할'])};
  }
  function digest(recs, data, limit) {
    const lines = [];
    for (const rec of recs.slice(0, limit)) {
      lines.push(`[${str(at(rec, '순번'))}] ${clip(text(at(rec, '때')), 16).replace('T', ' ')} · ${str(at(rec, '누가'))} · ${str(at(rec, '어디서'))}${rec['되돌려짐'] ? ' (되돌려짐)' : ''}${yes(at(rec, '까닭')) ? ` · ${rec['까닭']}` : ''}`);
      for (const c of listOr(at(rec, '바뀐 것'))) lines.push('    ' + describe(c));
      const fb = feedback(data, rec), again = fb['요청서를 다시 볼 역할'];
      if (yes(fb['닿는 곳'])) lines.push('    ↳ 닿는 곳: ' + Object.entries(fb['닿는 곳']).map(([k, v]) => `${k} ${v}`).join(', ') + (again.length ? ` · 요청서 다시 볼 역할: ${again.join(', ')}` : ''));
    }
    if (recs.length > limit) lines.push(`… 밖에 ${recs.length - limit}묶음`);
    return lines.join('\n') || '바뀐 것이 없다';
  }
  function upcoming(data, now) {                                   // 다가오는 날(지난 것 포함해 가까운 순)
    const out = [];
    for (const [kind, key] of [['마일스톤', '날짜'], ['작업', '시작'], ['작업', '끝'], ['갖출 것', '필요한 날'], ['정할 것', '언제까지'], ['이번 2주', '언제'], ['이을 곳', '목표일']]) for (const row of rowsOf(data, kind)) {
      const when = dateOf(at(row, key));
      if (when === null || ['준비됨', '정함', '이어짐'].includes(at(row, '상태'))) continue;
      const left = when - now;
      if (left >= -30 && left <= 30) out.push({'번호': at(row, '번호'), '종류': kind, '이름': nameOf(kind, row), '무슨 날': key, '날': row[key], '남은 날': left});
    }
    out.sort(by(r => r['남은 날']));
    return [...out.filter(r => r['남은 날'] < 0).slice(-4), ...out.filter(r => r['남은 날'] >= 0)];      // 지난 것은 가까운 넷만
  }
  const notesBox = () => { const b = load('풀 것'); return {'순번': b['순번'] || 0, '줄': b['줄'] || []}; };
  const openNotes = () => notesBox()['줄'].filter(n => n['상태'] === OPEN).reverse();
  function overview(data, items) {
    const now = today(), count = {};
    for (const kind of T['한눈 차례']) { const rows = rowsOf(data, kind), words = K[kind]['상태 말']; count[kind] = {'모두': rows.length, ...Object.fromEntries((words || []).map(w => [w, rows.filter(r => at(r, '상태') === w).length]))}; }
    return {'오늘': iso(now), '자료 파일': WHERE, '문제': '', '제목': text(at(data['문서'], '제목')), '수': count, '연결 수': edges(data).length, '담당 수': Object.keys(data['담당']).length,
      '열린 제안': Object.fromEntries([3, 2, 1].map(lv => [T['세기 이름'][lv], items.filter(i => i['세기'] === lv).length])), '풀 것': openNotes().length, '마지막 순번': lastSeq(), '현황판이 오래됨': false, '다가오는 날': upcoming(data, now).slice(0, 12)};
  }
  const WHERE = '이 브라우저(설치 없이 여는 판)';
  function handoff() {                                             // 코딩 세션에 넘길 글
    const data = plan(), recs = changesSince(0), items = suggestions(data), todo = openNotes(), c = clock();
    return [`# 계획 작업판(설치 없이 여는 판)에서 넘기는 글 (${pad(c.y, 4)}-${pad(c.m)}-${pad(c.d)} ${pad(c.H)}:${pad(c.M)})`, '',
      "- 이 글은 브라우저에서 도는 '설치 없이 여는 판'이 냈다. 고친 계획은 그 브라우저에만 있고, 파일로는 '계획 파일 내려받기'로 받은 준비_자료.json 이다.",
      '- 지킬 것: 계획을 바로 고치지 말고, 어느 줄(번호)의 어느 칸을 무엇으로 바꾸면 좋을지 제안으로 답한다. 고치는 것은 화면에서 사람이 한다.', '',
      `## 바뀐 것 (${recs.length}묶음)`, digest(recs, data, 20), '', `## 열린 제안 (${items.length}개 가운데 센 것부터)`,
      ...(items.length ? items.slice(0, 12).map(i => `- [${i['세기 이름']}] ${i['글']}`) : ['- 없음']), '',
      `## 풀 것 (${todo.length}개) — 규칙이 못 읽은 말. 무엇을 고치라는 뜻인지 풀어서 제안한다`, ...(todo.length ? todo.slice(0, 20).map(n => `- ${n['번호']}: ${n['글']}`) : ['- 없음'])].join('\n') + '\n';
  }

  /* ---------------------------------------------------------------- 아카이브(archive.py): 설계 카드와 계획 사진 */
  const SLUG = /^[a-z0-9]+(-[a-z0-9]+)*$/, SEMVER = /^(\d+)\.(\d+)\.(\d+)$/;
  const vkey = v => (SEMVER.exec(str(v)) || [0, 0, 0, 0]).slice(1).map(Number), byVersion = by(v => vkey(v)[0], v => vkey(v)[1], v => vkey(v)[2]);
  const bump = v => { const m = SEMVER.exec(text(v)); return m ? `${m[1]}.${m[2]}.${Number(m[3]) + 1}` : '0.1.0'; };
  function tidyCard(card) {                                        // 카드의 꼴을 맞춘다. 틀린 곳은 모아서 한 번에
    if (!isDict(card)) throw new Wrong('카드는 묶음({ })이어야 한다');
    const bad = [], out = {}, one_of = words => `${words.join(' · ')} 가운데 하나`;
    if (!SLUG.test(strip(text(at(card, '이름'))))) bad.push("이름: 영문 소문자·숫자·붙임표(-)로 적는다(예: rfq-reader). 한글 이름은 '제목'에 적는다");
    if (!C['종류'].includes(at(card, '종류'))) bad.push(`종류: ${one_of(C['종류'])}`);
    if (!strip(text(at(card, '제목')))) bad.push('제목이 비었다');
    for (const key of ['상태', '실제']) if (!C[key].includes(at(card, key))) bad.push(`${key}: ${one_of(C[key])}`);
    if (!['', null, ...C['자료 등급']].includes(at(card, '자료 등급'))) bad.push(`자료 등급: ${one_of(C['자료 등급'])}(모르면 비운다)`);
    if (at(card, '판') !== '' && at(card, '판') !== null && !SEMVER.test(str(card['판']))) bad.push('판: 0.1.0 꼴로 적는다');
    for (const key of C['칸']) {
      let value = at(card, key);
      if (C['목록 칸'].includes(key)) value = many(value).map(v => strip(str(v))).filter(Boolean);
      else if (C['표 칸'].includes(key)) {
        if (value === '' || value === null) value = [];
        if (!isList(value) || value.some(r => !isDict(r))) { bad.push(`${key}: 줄의 목록이어야 한다`); value = []; }
        value = value.filter(r => Object.values(r).some(v => strip(str(v))));
      } else if (key === '그 밖') {
        if (value === '' || value === null) value = {};
        if (!isDict(value)) { bad.push("그 밖: '칸 이름: 값' 묶음이어야 한다"); value = {}; }
        value = Object.fromEntries(Object.entries(value).map(([k, v]) => [strip(k), v]).filter(([k]) => k));
      } else value = value === null ? '' : typeof value === 'string' ? strip(value) : value;
      out[key] = value;
    }
    for (const t of out['갈래']) if (!TRACKS.includes(t)) bad.push(`갈래 '${t}'는 ${one_of(TRACKS)}`);
    if (bad.length) throw new Wrong(bad.join('\n'));
    return out;
  }
  const versions = (all, name) => typeof name === 'string' && SLUG.test(name) && has(all, name) ? Object.keys(all[name]).sort(byVersion) : [];
  function card(name, version, all = load('카드')) {
    const found = versions(all, name);
    if (!found.length || (version && !found.includes(version))) throw new Wrong(`카드 '${str(name)}'${version ? `의 판 ${version}` : ''}가 아카이브에 없다`);
    return {...copy(all[name][version || found[found.length - 1]]), '판 목록': found};
  }
  const cards = () => { const all = load('카드'), order = k => C['종류'].includes(k) ? C['종류'].indexOf(k) : 9; return Object.keys(all).sort(less).filter(n => versions(all, n).length).map(n => card(n, null, all)).sort(by(c => order(c['종류']), c => c['이름'])); };
  function newVersion(all, given, who, note, data) {               // all 에 새 판을 넣는다(쓰는 것은 부르는 쪽)
    const c = tidyCard(given), found = versions(all, c['이름']), idx = index(data);
    if (!yes(c['판']) || found.includes(c['판'])) c['판'] = found.length ? bump(found[found.length - 1]) : '0.1.0';
    const was = found.length ? card(c['이름'], null, all)['이은 줄'] : [], lost = c['이은 줄'].filter(n => !idx.has(n) && !was.includes(n));      // 이어 둔 뒤에 계획에서 지운 줄은 그대로 둔다
    if (lost.length) throw new Wrong(`이은 줄이 계획에 없다: ${lost.join(', ')}`);
    Object.assign(c, {'저장한 때': stamp(), '저장한 이': clip(text(who), 60), '판 메모': clip(text(note), 300)});
    all[c['이름']] = {...(all[c['이름']] || {}), [c['판']]: c};
    return c['이름'];
  }
  const table = (rows, heads) => [`| ${heads.join(' | ')} |`, '|' + '---|'.repeat(heads.length), ...rows.map(r => `| ${heads.map(h => str(has(r, h) ? r[h] : '').replace(/\|/g, '/').replace(/\n/g, ' ')).join(' | ')} |`)].join('\n');
  const front = lines => lines.map(line => line.replace(R('\\s*[\\r\\n]+\\s*', 'g'), ' '));         // 머리(--- 사이)의 칸은 한 줄이어야 한다
  function toRegistry(c) {                                         // [registry 안의 자리, 내용]
    const name = c['이름'], uses = c['쓰는 것'], more = c['그 밖'], grade = C['등급 기호'][c['자료 등급']] || '', status = C['상태 기호'][c['상태']] || 'draft';
    const extra = (k, other = '') => has(more, k) ? str(more[k]) : other;
    if (c['종류'] === '도구') {
      const tools = c['도구 목록'].map(t => ({name: has(t, '이름') ? str(t['이름']) : '', description: has(t, '설명') ? str(t['설명']) : '', inputSchema: isDict(at(t, '입력 틀')) ? t['입력 틀'] : {type: 'object', properties: {}}}));
      return [`mcp/${name}.json`, JSON.stringify({name, version: c['판'], owner: c['맡은 이'], status, description: c['설명'], transport: yes(at(more, '전송')) ? more['전송'] : 'stdio', auth: yes(at(more, '인증')) ? more['인증'] : '', systems: many(at(more, '닿는 시스템')), tools}, null, 2) + '\n'];
    }
    const head = ['---', `name: ${name}`], skills = many(at(more, 'skills')).join(', ');
    if (c['종류'] === '일의 흐름') {
      head.push(...front([`description: ${c['설명']}`, `task: ${extra('과제')}`, `version: ${c['판']}`, `owner: ${c['맡은 이']}`, `status: ${status}`, `skills: ${skills}`, `mcp: ${uses.join(', ')}`, `gates: ${extra('승인 단계')}`]), '---', '',
        table(c['단계'], ['단계', '시점', '등급', '내용', '사용']), '', '등급: 상 = Agent 가 실행 · 중 = 초안 생성 후 사람 확인 · 하 = 사람 몫', '');
      return [`workflows/${name}.md`, head.join('\n')];
    }
    const rows = key => c[key].map(r => ({'필드': has(r, '이름') ? r['이름'] : '', '타입': has(r, '꼴') ? r['꼴'] : 'string', '필수': [true, 1, 'Y', 'y', '예'].includes(at(r, '꼭')) ? 'Y' : 'N', '개념': has(r, '개념') ? r['개념'] : '', '설명': has(r, '설명') ? r['설명'] : ''}));
    const F = ['필드', '타입', '필수', '개념', '설명'], gate = c['사람이 승인할 곳'];
    head.push(...front([`title: ${c['제목']}`, `description: ${c['설명']}`, `version: ${c['판']}`, `owner: ${c['맡은 이']}`, `task: ${extra('과제')}`, `status: ${status}`, `role: ${extra('role', 'sub')}`, `catalog: ${extra('catalog')}`, `skills: ${skills}`, `mcp: ${uses.join(', ')}`,
      `data_class: ${grade}`, `hitl: ${extra('hitl', yes(gate) ? 'before' : 'none')}`, `trigger: ${extra('trigger', 'manual')}`, `connector: ${extra('connector')}`, `expose_a2a: ${[true, 1, 'true', '예'].includes(at(more, 'expose_a2a'))}`, `model: ${extra('model')}`, `tools: ${uses.join(', ')}`]),
      '---', '', `# ${name}`, '', '## 역할', `- ${c['설명']}`, '', '## 입력', table(rows('입력'), F), '', '## 출력', table(rows('출력'), F), '', '## 호출', '```', text(c['부르는 법']), '```', '', '## 승인 게이트', `- ${yes(gate) ? gate : '(없음)'}`, '',
      '## A2A 노출', '- 팀 밖에서 호출될 때만 Agent Card 를 발행한다.', '');
    return [`${c['종류'] === 'agent' ? 'agents' : 'programs'}/${name}.md`, head.join('\n')];
  }
  const toA2a = c => ({name: c['제목'] || c['이름'], description: c['설명'], version: c['판'], supportedInterfaces: [{url: has(c['그 밖'], '주소') ? c['그 밖']['주소'] : '', protocolBinding: 'JSONRPC', protocolVersion: '1.0'}],
    capabilities: {streaming: false, pushNotifications: false}, defaultInputModes: ['text/plain'], defaultOutputModes: ['text/plain'], skills: [{id: c['이름'], name: c['제목'] || c['이름'], description: c['설명'], tags: c['갈래'].length ? c['갈래'] : ['AX']}]});
  const bare = snap => { const {'자료': _data, ...rest} = snap; return rest; };
  function snapOf(name, note, who, auto, shots, data) {            // 지금 계획의 사진 하나(쓰는 것은 부르는 쪽)
    const said = strip(text(name)), safe = strip(clip(said.replace(R('[^\\w가-힣-]+', 'g'), '_'), 40), '_') || '이름없음', stem = `${secs()}_${safe}`;
    let key = stem;
    for (let n = 2; has(shots, key); n++) key = `${stem}-${n}`;    // 같은 초에 같은 이름으로 또 찍어도 앞의 것을 덮어쓰지 않는다
    return {'열쇠': key, '이름': said || safe, '메모': clip(text(note), 400), '때': stamp(), '누가': clip(text(who), 60), '자동': !!auto, '기록 순번': lastSeq(),
      '수': {...Object.fromEntries(['갖출 것', '이을 곳', '마일스톤', '작업', '정할 것', '이번 2주', '더한 것'].map(k => [k, rowsOf(data, k).length])), '연결': edges(data).length}, '자료': data};
  }
  function shot(key) {
    const shots = load('사진');
    if (!R('^[\\w가-힣.-]+$').test(str(key)) || str(key).includes('..')) throw new Wrong('사진 이름이 틀렸다');
    if (!has(shots, key)) throw new Wrong(`계획 사진 '${str(key)}'가 없다`);
    return shots[key];
  }

  /* ---------------------------------------------------------------- 사람이 고치기 쉬운 JSON 꼴(jsonfmt.py) — 내려받은 파일이 원본과 같은 꼴이 되게 */
  function pretty(x, level = 0) {
    const gap = '  '.repeat(level), flat = v => !isDict(v) && !isList(v), q = JSON.stringify;
    if (isDict(x)) {
      const items = Object.entries(x);
      if (!items.length) return '{}';
      if (items.every(([, v]) => flat(v))) { const line = `{${items.map(([k, v]) => `${q(k)}: ${q(v)}`).join(', ')}}`; if ([...line].length <= T['한 줄 너비']) return line; }
      return `{\n${items.map(([k, v]) => `${gap}  ${q(k)}: ${pretty(v, level + 1)}`).join(',\n')}\n${gap}}`;
    }
    if (isList(x)) return x.every(flat) ? `[${x.map(v => q(v)).join(', ')}]` : `[\n${x.map(v => `${gap}  ${pretty(v, level + 1)}`).join(',\n')}\n${gap}]`;
    return q(x);
  }

  /* ---------------------------------------------------------------- 처음 열 때 */
  function putSeeds(all, done, data) {                             // 처음 넣어 둘 카드. 카드마다 한 번만 — 지운 카드는 되살리지 않는다
    const idx = index(data), put_ = [];
    for (const c of env.seed['카드']) {
      if (done.includes(c['이름'])) continue;
      if (versions(all, c['이름']).length) { put_.push(c['이름']); continue; }                       // 이미 있으면(사람이 만든 것) 표시만 한다
      try { put_.push(newVersion(all, {...copy(c), '이은 줄': many(at(c, '이은 줄')).filter(n => idx.has(n))}, '작업판', '처음 넣어 둔 카드 — 사실과 다르면 고친다', data)); } catch (e) { if (!(e instanceof Wrong)) throw e; }
    }
    return uniq(done.concat(put_)).sort(less);
  }
  function newSeeds(all, data) {                                   // 이 파일의 카드가 달라졌으면, 여기서 한 번도 고치지 않은 카드만 새것으로 바꾼다 → 바꾼 수
    const idx = index(data), same_ = (a, b) => JSON.stringify({...a, '판': ''}) === JSON.stringify({...b, '판': ''});
    let n = 0;
    for (const c of env.seed['카드']) {
      const had = Object.values(all[c['이름']] || {}), next = {...copy(c), '이은 줄': many(at(c, '이은 줄')).filter(no => idx.has(no))};
      if (!had.length || had.some(v => at(v, '저장한 이') !== '작업판')) continue;
      const {'저장한 때': _t, '저장한 이': _w, '판 메모': _n, '판 목록': _l, ...now} = card(c['이름'], null, all);
      try { if (same_(now, tidyCard(next))) continue; } catch (e) { if (!(e instanceof Wrong)) throw e; continue; }
      delete all[c['이름']];
      newVersion(all, next, '작업판', '처음 넣어 둔 카드 — 사실과 다르면 고친다', data);
      n++;
    }
    return n;
  }
  const BASE = {'해시': env.seed['해시'], '만든 날': env.seed['만든 날'], '카드 해시': at(env.seed, '카드 해시')};
  function fresh() {                                               // 처음 상태: 이 파일에 든 계획 · 처음 넣어 둔 카드
    const data = copy(env.seed['계획']), all = {}, done = putSeeds(all, [], data);
    return {...Object.fromEntries(PARTS.map(k => [k, null])), '계획': data, '바탕': BASE, '카드': all, '넣어 둔 카드': done,
      '기록': [record([], {'누가': '작업판', '어디서': '파일', '까닭': '작업판이 이 자료를 처음 읽음', '바뀐 것': [], '줄': []})]};
  }
  let newer = false;                                               // 이 파일에 든 계획이, 이 브라우저에 저장된 것의 바탕과 다르다
  let broken = '';                                                 // 저장해 둔 것이 깨져 화면을 열 수 없는 까닭. 비었으면 멀쩡하다
  function look() {                                                // 화면이 부르는 답을 모두 내 본다. 하나라도 못 내면 저장해 둔 것이 깨진 것이다
    broken = '';
    try {
      for (const k of PARTS) { const raw = env.storage.get(slotKey(k)); if (raw !== null && raw !== undefined) try { JSON.parse(raw); } catch (e) { throw new Wrong(`'${k}' 자리의 글이 끊겼다`); } }
      checkPlan(plan());
      const none = new URLSearchParams();
      for (const path of ['/api/state', '/api/pulse', '/api/changes', '/api/archive', '/api/handoff']) GET[path](none);
      GET['/api/suggestions'](new URLSearchParams('closed=1'));
    } catch (e) { broken = `저장해 둔 것이 깨져 있다(${e.message})`; }
    return broken;
  }
  function open() {
    const raw = env.storage.get(slotKey('계획')), base = load('바탕') || {};
    if ((raw === null || raw === undefined) && !PARTS.some(k => !['', null, undefined].includes(env.storage.get(slotKey(k))))) { keep(fresh()); return; }      // 처음 연다(다른 자리에는 있는데 계획만 없으면 깨진 것이다). 자리가 없으면 여기서 멈추고, 저장하지 않는 창으로 다시 연다(planboardBrowser)
    if (look()) return;                                            // 깨졌다: 건드리지 않는다. 화면에서 받아 두고 처음으로 돌린다
    const data = plan();
    try {
      if (base['해시'] !== BASE['해시']) {
        if (same(data, env.seed['계획'])) keep({'바탕': BASE});
        else if (!load('기록').some(r => yes(at(r, '바뀐 것')))) keep({'계획': copy(env.seed['계획']), '바탕': BASE});   // 고친 적이 없으면 새 계획으로 바로 바꾼다
        else newer = true;                                         // 고친 것이 있으면 사람이 고른다(화면의 띠)
      }
      const all = load('카드'), had = load('넣어 둔 카드'), done = putSeeds(all, had, plan()), other = at(load('바탕') || {}, '카드 해시') !== BASE['카드 해시'], fixed = other ? newSeeds(all, plan()) : 0;
      if (done.length !== had.length || fixed) keep({'카드': all, '넣어 둔 카드': done});
      if (other) keep({'바탕': {...(load('바탕') || {}), '카드 해시': BASE['카드 해시']}});
    } catch (e) { /* 자리가 없다: 저장해 둔 것을 그대로 쓴다 */ }
  }
  function worked() {                                              // 처음 상태에서 달라진 것이 있나 — 있으면 지우기 전에 남겨 둘 만하다
    if (broken) return true;
    const cards_ = all => JSON.stringify(Object.entries(all).map(([name, had]) => [name, Object.keys(had).sort()]).sort((a, b) => less(a[0], b[0])));
    return !same(plan(), env.seed['계획']) || load('기록').some(r => yes(at(r, '바뀐 것'))) || ['제안', '풀 것', '사진', '휴지통'].some(k => yes(load(k))) || cards_(load('카드')) !== cards_(fresh()['카드']);
  }
  const spare = () => (broken && load('지우기 전')) || (worked() ? bundle() : load('지우기 전'));     // '지우기 전'에 남길 것. 그 뒤로 한 일이 없거나 지금 것이 깨졌으면 먼저 남겨 둔 것을 덮어쓰지 않는다
  function bundle() {
    const out = {'작업판 묶음': 1, '때': stamp(), '자료': Object.fromEntries(PARTS.map(k => [k, load(k)]))}, torn = {};
    for (const k of PARTS) { const raw = env.storage.get(slotKey(k)); if (raw !== null && raw !== undefined) try { JSON.parse(raw); } catch (e) { torn[k] = raw; } }
    return yes(torn) ? {...out, '끊긴 글': torn} : out;            // 읽지 못한 자리는 글 그대로 담는다
  }
  /* 불러올 묶음의 꼴을 맞춘다. 화면과 셈이 쓰는 칸만 본다. 틀린 곳이 하나라도 있으면 받지 않는다 */
  function fit(parts) {
    const bad = (where, what) => { throw new Wrong(`작업판 묶음의 꼴이 틀렸다 — ${where}: ${what}`); };
    const flat = x => x === null || ['string', 'number', 'boolean'].includes(typeof x);
    const row = (where, r, words = [], nums = [], lists = []) => {
      if (!isDict(r)) bad(where, '묶음({ })이 아니다');
      for (const k of words) if (!flat(at(r, k))) bad(where, `'${k}'에 글이 아닌 것이 있다`);
      for (const k of nums) if (at(r, k) !== null && !isNum(r[k])) bad(where, `'${k}'가 수가 아니다`);
      for (const k of lists) if (at(r, k) !== null && !isList(r[k])) bad(where, `'${k}'가 목록이 아니다`);
      return r;
    };
    const cardOf = (where, name, all) => Object.fromEntries(Object.entries(row(where, all)).map(([v, c]) => {
      let tidy;
      try { tidy = tidyCard(c); } catch (e) { bad(`${where} ${v}`, e.message); }
      if (tidy['이름'] !== name || !SEMVER.test(v)) bad(`${where} ${v}`, '카드의 이름이나 판이 맞지 않는다');
      return [v, {...tidy, '판': v, '저장한 때': text(at(c, '저장한 때')), '저장한 이': text(at(c, '저장한 이')), '판 메모': text(at(c, '판 메모'))}];
    }));
    const snap = (where, s) => {
      row(where, s, ['열쇠', '이름', '메모', '때', '누가', '자동'], ['기록 순번']);
      if (at(s, '수') !== null) row(where, s['수'], Object.keys(dict(s['수'])));
      try { diff(dict(at(s, '자료')), parts['계획']); } catch (e) { bad(where, `담긴 계획을 읽지 못했다(${e.message})`); }
      return s;
    };
    const out = {...parts};
    for (const [i, r] of (parts['기록'] || []).entries()) {
      const where = `기록 ${i + 1}번째`;
      row(where, r, ['묶음', '때', '누가', '어디서', '까닭', '되돌린 묶음'], ['순번']);
      if (at(r, '건너뜀') !== null && !(isList(r['건너뜀']) && r['건너뜀'].every(flat))) bad(where, "'건너뜀'이 글의 목록이 아니다");
      for (const k of ['바뀐 것', '줄']) { if (!isList(at(r, k))) bad(where, `'${k}'가 목록이 아니다`); for (const c of r[k]) row(where, c, ['무엇', '종류', '번호', '이름', '칸']); }
    }
    const sent = parts['제안'] || {}, notes = parts['풀 것'] || {};
    row('제안', sent, [], ['순번'], ['보낸 것']);
    if (at(sent, '상태') !== null) for (const [k, v] of Object.entries(row('제안', sent['상태']))) {
      row(`제안 '${k}'`, v, ['상태', '때', '누가', '까닭', '묶음']);
      if (at(v, '제안') !== null) row(`제안 '${k}'의 글`, v['제안'], ['규칙', '글'], ['세기'], ['대상']);
    }
    for (const s of at(sent, '보낸 것') || []) row('보낸 제안', s, ['번호', '글', '까닭', '상태', '때', '누가'], ['세기'], ['대상', '할 일']);
    row('풀 것', notes, [], ['순번'], ['줄']);
    for (const n of at(notes, '줄') || []) row('풀 것', n, ['번호', '글', '때', '누가', '어디서', '상태', '어떻게', '푼 이', '푼 때']);
    row('설정', parts['설정'] || {}, Object.keys(T['설정']));
    if ((parts['넣어 둔 카드'] || []).some(n => typeof n !== 'string')) bad('넣어 둔 카드', '글이 아닌 것이 있다');
    out['카드'] = Object.fromEntries(Object.entries(parts['카드'] || {}).map(([name, all]) => [name, cardOf(`카드 '${name}'`, name, all)]));
    for (const [k, s] of Object.entries(parts['사진'] || {})) if (snap(`계획 사진 '${k}'`, s)['열쇠'] !== k) bad(`계획 사진 '${k}'`, '열쇠가 맞지 않는다');
    out['휴지통'] = Object.fromEntries(Object.entries(parts['휴지통'] || {}).map(([k, it]) => {
      const where = `휴지통 '${k}'`;
      row(where, it, ['무엇', '이름', '때']);
      if (it['무엇'] === '계획 사진') return [k, {...it, '자료': snap(where, at(it, '자료'))}];
      const first = it['무엇'] === '카드' && isDict(at(it, '자료')) ? Object.values(it['자료'])[0] : null;
      if (!isDict(first)) bad(where, '카드도 계획 사진도 아니다');
      return [k, {...it, '자료': cardOf(where, at(first, '이름'), it['자료'])}];
    }));
    return out;
  }
  function tryOut(parts) {                                         // 따로 띄운 작업판에 넣어 화면이 다 열리는지 본다. 여기 것은 그대로다
    const box = new Map(Object.entries(parts).filter(([, v]) => v !== null).map(([k, v]) => [slotKey(k), JSON.stringify(v)]));
    const other = planboardLocal({...env, kept: false, save: () => {}, storage: {get: k => box.has(k) ? box.get(k) : null, set: (k, v) => box.set(k, v), del: k => box.delete(k)}});
    if (other.broken()) throw new Wrong(`이 파일로는 작업판이 열리지 않는다 — ${other.broken()}`);
  }
  function takeIn(raw, who) {                                      // 내려받았던 파일을 불러온다: 내 작업 묶음이면 통째로, 계획 파일이면 계획만
    let got;
    try { got = JSON.parse(str(raw).replace(/^\ufeff/, ''), (_k, v) => { if (typeof v === 'number' && !Number.isFinite(v)) throw new Error('너무 큰 수가 있다'); return v; }); } catch (e) { throw new Wrong(`JSON 파일이 아니거나 문법이 틀렸다(${e.message})`); }
    if (isDict(got) && has(got, '작업판 묶음')) {
      const had = at(got, '자료'), fits = (k, v) => v === null || (isList(EMPTY[k]) ? isList(v) : isDict(v));
      if (got['작업판 묶음'] !== 1) throw new Wrong('더 새로 나온 판에서 내려받은 파일이다. 새 HTML 로 연다');
      if (!isDict(had) || !isDict(at(had, '계획')) || PARTS.some(k => !fits(k, at(had, k)))) throw new Wrong('작업판 묶음의 꼴이 틀렸다');
      checked(had['계획']);
      const parts = fit({...Object.fromEntries(PARTS.map(k => [k, at(had, k)])), '바탕': isDict(at(had, '바탕')) && typeof at(had['바탕'], '해시') === 'string' ? had['바탕'] : BASE});
      tryOut(parts);
      const left = spare();
      keep({...parts, '지우기 전': left});
      broken = '';
      newer = load('바탕')['해시'] !== BASE['해시'] && !same(plan(), env.seed['계획']);
      return {'글': ['내 작업을 통째로 불러왔다' + (left ? "(불러오기 전 것은 '지우기 전으로'를 누르면 되살아난다)" : '')]};
    }
    checked(got);
    adoptIds(plan(), got, usedIds());
    const out = apply([{'일': '통째', '자료': got}], who, '파일', '계획 파일을 불러옴');
    return {...out, '글': out['바뀐 것'].length ? [`계획 파일을 불러왔다 · 바뀐 것 ${out['바뀐 것'].length}개('바뀐 것' 탭에서 되돌릴 수 있다)`, ...out['바뀐 것'].slice(0, 3).map(describe)] : [out['그대로 씀'] ? '계획 파일을 불러왔다 · 줄의 차례나 작업판이 보지 않는 칸만 달랐다' : '불러온 계획이 지금 것과 같다']};
  }
  function checked(data) { try { checkPlan(data); } catch (e) { if (e instanceof Wrong) throw e; throw new Wrong(`자료의 꼴이 틀렸다(${e.message})`); } }

  /* ---------------------------------------------------------------- 화면이 부르는 주소(server.py 의 Ctx) */
  const settings = () => ({...T['설정'], ...Object.fromEntries(Object.entries(load('설정')).filter(([k]) => has(T['설정'], k)))});
  const whoIs = b => {
    const role = () => { try { const data = plan(); return text(at(at(data['담당'], at(data['문서'], '보내는 쪽')) || {}, '역할')); } catch (e) { return ''; } };      // 계획이 깨졌어도 '처음으로'는 되어야 한다
    return clip(text(at(b, '누가')) || text(settings()['누가']) || role() || '작업판 쓰는 이', 60);
  };
  const told = out => ({...out, '글': out['바뀐 것'].map(describe)});
  const spec = Object.fromEntries(Object.entries(K).map(([k, v]) => [k, {'칸': v['칸'], '이름 칸': v['이름 칸'], '상태 말': v['상태 말'], '연결 칸': v['연결 칸']}]));
  const GET = {
    '/api/state': () => {
      if (broken) throw new Wrong(broken);
      const data = plan(), now = today(), items = suggestions(data), flags = {};
      for (const row of data['갖출 것']) { const f = flag(row, now); if (f[0]) flags[row['번호']] = f; }
      return {'자료': data, '틀': spec, '상수': {'갈래': TRACKS, '묶음': T['묶음'], '빈칸 말': T['빈칸 말'], '더한 것 종류': T['더한 것 종류'], '기다림': {'앞': T['기다려지는 종류'], '뒤': T['기다리는 종류']}, '딸림': T['딸리는 종류']},
        '한눈': overview(data, items), '제안': items, '풀 것': openNotes(), '깃발': flags, '문제': '', '순번': lastSeq(), '받아쓰기': {'됨': false, '까닭': T['받아쓰기 까닭'], '모델': []}, '설정': settings(),
        '연결': edges(data), '연습': false, '자료 파일': WHERE, '한 파일': {'만든 날': env.seed['만든 날'], '저장됨': !!env.kept, '가득 참': !!env.full, '새 계획': newer, '지우기 전': load('지우기 전') !== null, '덮음': load('지우기 전') !== null && worked()}};
    },
    '/api/pulse': () => ({'열쇠': [lastSeq(), suggestions(plan()).length, openNotes().length, '', iso(today())]}),
    '/api/suggestions': q => ({'제안': suggestions(plan(), !!q.get('closed')), '풀 것': q.get('closed') ? notesBox()['줄'].slice().reverse() : openNotes()}),
    '/api/changes': q => { const data = plan(), recs = changesSince(q.get('since') || null); return {'묶음': recs.slice(0, Number(q.get('limit')) || 60).map(r => ({...r, '글': r['바뀐 것'].map(describe), '피드백': feedback(data, r)})), '모두': recs.length, '순번': lastSeq()}; },
    '/api/item': q => {
      const data = plan(), idx = index(data), no = q.get('id');
      if (!idx.has(no)) throw new Wrong(`번호 '${str(no)}'가 자료에 없다`);
      const hist = changesSince(null).filter(r => touched(r['바뀐 것']).includes(no)).slice(0, 15).map(r => ({...Object.fromEntries(['순번', '때', '누가', '어디서', '묶음', '되돌려짐'].map(k => [k, at(r, k)])), '글': r['바뀐 것'].filter(c => touched([c]).includes(no)).map(describe)}));
      return {'연결': linksOf(data, no, idx), '닿는 곳': impact(data, [no]), '지난 일': hist};
    },
    '/api/archive': () => ({'카드': cards(), '사진': Object.values(load('사진')).filter(s => isDict(s['자료'])).sort((a, b) => less(b['열쇠'], a['열쇠'])).map(bare), '카드 틀': {'종류': C['종류'], '상태': C['상태'], '실제': C['실제'], '자료 등급': C['자료 등급']},
      '휴지통': Object.entries(load('휴지통')).map(([k, v]) => ({'열쇠': k, '무엇': v['무엇'], '이름': v['이름'], '때': v['때']})).reverse()}),
    '/api/card': q => card(q.get('name') || '', q.get('version') || null),
    '/api/snap/compare': q => ({'글': diff(shot(q.get('key') || '')['자료'], plan()).changes.map(describe)}),
    '/api/activity': () => ({'요약': [], '최근': [], '상태 이름': T['활동 상태']}),
    '/api/handoff': () => ({'글': handoff()}),
    '/local/look': () => ({'깨짐': broken, '지우기 전': load('지우기 전') !== null}),
  };
  const drop = (name, value, what, title) => { const bin = load('휴지통'); let key = `${secs()}_${name}`; for (let n = 2; has(bin, key); n++) key = `${secs()}_${name}-${n}`; bin[key] = {'무엇': what, '이름': title, '때': stamp(), '자료': value}; return bin; };
  const POST = {
    '/api/apply': (b, who) => told(apply(publicOps(at(b, '일')), who, text(at(b, '어디서')) || '화면', text(at(b, '까닭')), {dry: yes(at(b, '해 보기'))})),
    '/api/undo': (b, who) => { const out = told(undo(at(b, '묶음'), who)); return {...out, '글': [...out['건너뜀'].map(t => `되돌리지 못한 것 — ${t}`), ...out['글']]}; },
    '/api/read': b => {
      const got = read(text(at(b, '글')), plan(), today());
      for (const d of got['초안']) { try { d['바뀔 것'] = apply(publicOps(d['일']), '', '화면', '', {dry: true})['바뀐 것'].map(describe); } catch (e) { if (!(e instanceof Wrong)) throw e; d['안 됨'] = e.message; } }
      return got;
    },
    '/api/suggest/accept': (b, who) => {
      const item = suggestion(at(b, '열쇠'));
      if (item['상태'] !== OPEN) throw new Wrong(`이 제안은 이미 '${item['상태']}' 이다`);
      if (!yes(at(item, '할 일'))) throw new Wrong('이 제안에는 눌러서 할 일이 없다. 줄을 직접 고친 뒤 넘긴다');
      const words = item['규칙'] === '에이전트 제안' ? {} : {'제안': Object.fromEntries(['규칙', '세기', '글', '대상'].map(k => [k, at(item, k)]))};
      return told(apply(publicOps(item['할 일']), who, '제안', `제안 받아들임: ${clip(item['글'], 200)}`, {also: no => ({'제안': marked(item['열쇠'], DONE, who, {'묶음': no, ...words})})}));      // 계획과 표시를 한 번에 쓴다
    },
    '/api/suggest/dismiss': (b, who) => { const key = suggestion(at(b, '열쇠'))['열쇠']; keep({'제안': marked(key, PASSED, who, yes(at(b, '까닭')) ? {'까닭': clip(str(b['까닭']), 300)} : null)}); return {'열쇠': key, '상태': PASSED, '글': ["제안을 넘겼다(제안 탭의 '끝난 것도 보기'에서 다시 열 수 있다)"]}; },
    '/api/suggest/reopen': (b, who) => { const key = suggestion(at(b, '열쇠'))['열쇠']; keep({'제안': marked(key, OPEN, who)}); return {'열쇠': key, '상태': OPEN, '글': ['제안을 다시 열었다']}; },
    '/api/note/add': (b, who) => {
      const said = strip(text(at(b, '글'))), notes = notesBox();
      if (!said) throw new Wrong('풀 것의 글이 비었다');
      const note = {'번호': `풀것-${++notes['순번']}`, '글': clip(said, 1000), '때': stamp(), '누가': clip(who, 60), '어디서': text(at(b, '어디서')) || '글', '상태': OPEN};
      notes['줄'].push(note);
      keep({'풀 것': notes});
      return note;
    },
    '/api/note/done': (b, who) => {
      const notes = notesBox(), note = notes['줄'].find(n => n['번호'] === at(b, '번호'));
      if (!note) throw new Wrong(`풀 것 '${str(at(b, '번호'))}'가 없다`);
      Object.assign(note, {'상태': '풀림', '어떻게': clip(text(at(b, '어떻게')), 400), '푼 이': clip(who, 60), '푼 때': stamp()});
      keep({'풀 것': notes});
      return note;
    },
    '/api/note/reopen': b => {
      const notes = notesBox(), note = notes['줄'].find(n => n['번호'] === at(b, '번호'));
      if (!note) throw new Wrong(`풀 것 '${str(at(b, '번호'))}'가 없다`);
      for (const k of ['어떻게', '푼 이', '푼 때']) delete note[k];
      note['상태'] = OPEN;
      keep({'풀 것': notes});
      return note;
    },
    '/api/card/save': (b, who) => { const all = load('카드'), name = newVersion(all, at(b, '카드'), who, text(at(b, '메모')), plan()); keep({'카드': all}); return card(name); },
    '/api/card/remove': b => {
      const all = load('카드'), name = text(at(b, '이름'));
      if (!versions(all, name).length) throw new Wrong(`카드 '${name}'가 아카이브에 없다`);
      const bin = drop(name, all[name], '카드', card(name, null, all)['제목']);
      delete all[name];
      keep({'카드': all, '휴지통': bin});
      return {'이름': name, '옮긴 곳': '휴지통'};
    },
    '/api/card/export': b => {
      const c = card(text(at(b, '이름'))), [rel, body] = toRegistry(c), files = [[rel.split('/').pop(), body]];
      if (c['종류'] === 'agent') files.push([`${c['이름']}.agent-card.json`, JSON.stringify(toA2a(c), null, 2)]);
      return {'쓴 파일': files.map(f => f[0]), '내용': files};
    },
    '/api/snap/save': (b, who) => { const shots = load('사진'), s = snapOf(at(b, '이름'), at(b, '메모'), who, false, shots, plan()); shots[s['열쇠']] = s; keep({'사진': shots}); return bare(s); },
    '/api/snap/load': (b, who) => {
      const s = shot(at(b, '열쇠')), title = yes(at(s, '이름')) ? s['이름'] : s['열쇠'], shots = load('사진');
      const kept = snapOf(`불러오기 전(${title})`, '불러오기 전에 자동으로 저장함', who, true, shots, plan());
      shots[kept['열쇠']] = kept;
      const out = apply([{'일': '통째', '자료': s['자료']}], who, '아카이브', `계획 사진 '${title}'(${clip(text(at(s, '때')), 16).replace('T', ' ')})을 불러옴`, {also: {'사진': shots}});
      return {'불러온 것': title, '자동 저장': kept['열쇠'], '바뀐 것': out['바뀐 것'], '묶음': out['묶음'],
        '글': [`계획 사진 '${title}'(으)로 되돌렸다 · 바뀐 것 ${out['바뀐 것'].length}개 · 되돌리기 전 것은 자동으로 저장해 두었다`, ...out['바뀐 것'].slice(0, 3).map(describe)]};
    },
    '/api/snap/remove': b => { const s = shot(at(b, '열쇠')), shots = load('사진'), bin = drop(s['열쇠'], s, '계획 사진', s['이름']); delete shots[s['열쇠']]; keep({'사진': shots, '휴지통': bin}); return {'열쇠': s['열쇠'], '옮긴 곳': '휴지통'}; },
    '/api/settings': b => { const conf = {...settings(), ...Object.fromEntries(Object.entries(b).filter(([k]) => has(T['설정'], k)))}; keep({'설정': conf}); return conf; },
    /* ---- 한 파일 판에만 있는 것: 내려받기 · 불러오기 · 처음으로 · 휴지통에서 되살리기 */
    '/local/plan': () => { env.save('준비_자료.json', pretty(plan()) + '\n', 'application/json'); return {'글': [`계획 파일(준비_자료.json)을 내려받았다 — 완전한 판의 계획과 바꿔 넣으면, 이 HTML 을 만든 날(${env.seed['만든 날']}) 뒤에 거기서 고친 것은 사라진다`]}; },
    '/local/all': () => {
      const name = `AX_계획작업판_내작업_${secs()}.json`;
      env.save(name, JSON.stringify(bundle()), 'application/json');
      return {'글': [`내 작업을 모두 담은 파일(${name})을 내려받았다`, ...(load('지우기 전') ? ["'지우기 전 것'은 들어 있지 않다 — 그것도 남기려면 '지우기 전으로'를 눌러 바꾼 뒤 한 번 더 내려받는다"] : [])]};
    },
    '/local/save': b => { env.save(str(at(b, '이름')), str(at(b, '글')), 'text/plain'); return {'글': [`${str(at(b, '이름'))} 을(를) 내려받았다`]}; },
    '/local/take': (b, who) => takeIn(at(b, '글'), who),
    '/local/adopt': (b, who) => {                                   // 이 파일에 새로 든 계획으로 바꾼다. 지금 것은 계획 사진으로 남긴다
      const shots = load('사진'), kept = snapOf('새 계획으로 바꾸기 전', '새 파일의 계획으로 바꾸기 전에 자동으로 저장함', who, true, shots, plan());
      shots[kept['열쇠']] = kept;
      const out = apply([{'일': '통째', '자료': env.seed['계획']}], who, '파일', `새 파일(${env.seed['만든 날']})에 든 계획으로 바꿈`, {also: {'사진': shots, '바탕': BASE}});
      newer = false;
      return {...out, '글': [`새 파일의 계획으로 바꿨다 · 바뀐 것 ${out['바뀐 것'].length}개 · 바꾸기 전 것은 아카이브의 계획 사진에 있다`]};
    },
    '/local/stay': () => { keep({'바탕': BASE}); newer = false; return {'글': ['지금 고치던 계획을 그대로 쓴다']}; },
    '/local/reset': b => {
      const left = yes(at(b, '남기지 않음')) ? null : spare();
      try { keep({...fresh(), '지우기 전': left}); } catch (e) { throw new Wrong(left ? NO_ROOM : e.message); }
      newer = false; broken = '';
      return {'글': [left ? "처음 상태로 돌렸다('지우기 전으로'를 누르면 되살아난다)" : '처음 상태로 돌렸다']};
    },
    '/local/unreset': () => {                                       // 지금 것과 맞바꾼다 — 그 사이에 한 일도 사라지지 않는다
      const was = load('지우기 전');
      if (!was) throw new Wrong('되살릴 것이 없다');
      const now = worked() ? bundle() : null;
      keep({...Object.fromEntries(PARTS.map(k => [k, at(was['자료'], k)])), '지우기 전': now});
      if (look()) return {'글': ['지우기 전 것을 되살렸지만, 그것이 깨져 있다']};
      newer = load('바탕')['해시'] !== BASE['해시'] && !same(plan(), env.seed['계획']);
      return {'글': ['지우기 전 것을 되살렸다' + (now ? "(방금까지의 것과 맞바꿨다 — '지우기 전으로'를 또 누르면 돌아간다)" : '')]};
    },
    '/local/empty': () => { keep({'휴지통': null}); return {'글': ['휴지통을 비웠다']}; },
    '/local/forget': () => { keep({'지우기 전': null}); return {'글': ['지우기 전 것을 버렸다']}; },
    '/local/revive': b => {
      const bin = load('휴지통'), key = at(b, '열쇠'), it = has(bin, key) ? bin[key] : null;
      if (!it) throw new Wrong('휴지통에 그것이 없다');
      delete bin[key];
      if (it['무엇'] === '카드') {
        const all = load('카드'), name = Object.values(it['자료'])[0]['이름'];
        if (versions(all, name).length) throw new Wrong(`같은 이름의 카드 '${name}'가 이미 있다. 그 카드를 먼저 휴지통으로 옮긴다`);
        all[name] = it['자료'];
        keep({'카드': all, '휴지통': bin});
      } else { const shots = load('사진'); shots[it['자료']['열쇠']] = it['자료']; keep({'사진': shots, '휴지통': bin}); }
      return {'글': [`'${it['이름']}'을(를) 되살렸다`]};
    },
  };

  open();
  const call = async (path, body, raw) => {                        // 서버와 같은 약속: 틀리면 Error(글). 주고받는 것은 늘 사본이다
    const [name, query] = path.split('?');
    if (raw) throw new Error(T['받아쓰기 까닭']);
    const run = body === undefined ? GET[name] : POST[name];
    if (!run) throw new Error(body !== undefined && name === '/api/rebuild' ? '설치 없이 여는 판에서는 현황판을 만들지 않는다' : '그런 주소가 없다');
    const given = body === undefined ? new URLSearchParams(query || '') : copy(body);
    return copy(body === undefined ? run(given) : run(given, whoIs(given)));
  };
  call.broken = () => broken;
  call.parts = {Wrong, read, apply, undo, diff, rules, flag, checkPlan, pretty, plan, picks, dates, impact, cycles, toRegistry, toA2a, bundle};      // 시험이 쓴다
  return call;
}

/* 브라우저에서: HTML 에 넣어 둔 자료로 시작한다. 저장이 막힌 곳(보안 설정 · 미리보기 창)에서는 창을 닫을 때까지만 기억한다 */
function planboardBrowser() {
  const seed = JSON.parse(document.getElementById('planboard-seed').textContent), memory = new Map();
  const start = (storage, kept, full) => planboardLocal({seed, storage, kept, full, now: () => new Date(),
    hex: n => [...crypto.getRandomValues(new Uint8Array(Math.ceil(n / 2)))].map(b => b.toString(16).padStart(2, '0')).join('').slice(0, n),
    save: (name, body, type) => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([body], {type: type + ';charset=utf-8'})); a.download = name;
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    }});
  const slots = () => { const real = window.localStorage; return {get: k => real.getItem(k), set: (k, v) => real.setItem(k, v), del: k => real.removeItem(k)}; };
  try {
    const real = slots(), probe = 'planboard.probe';
    real.set(probe, '1'); real.del(probe);
    return start(real, true);
  } catch (e) {                                                    // 저장할 자리가 없거나(막힘) 다른 것으로 가득 찼다
    try { const real = slots(); if (real.get('planboard.v1.계획') !== null) return start(real, true, true); } catch (x) { /* 읽는 것도 막혔다 */ }      // 가득 찼어도 하던 것은 보인다
    return start({get: k => memory.has(k) ? memory.get(k) : null, set: (k, v) => memory.set(k, v), del: k => memory.delete(k)}, false);
  }
}
if (typeof module !== 'undefined' && module.exports) module.exports = planboardLocal;                  // 시험(node)
else if (document.getElementById('planboard-seed')) window.PLANBOARD_LOCAL = planboardBrowser();

'use strict';
/* 한 파일 판의 뒤쪽(web/local.js)을 node 에서 돌린다 — test_onefile.py 가 부른다.
   표준 입력  {"자료": HTML 에 넣는 자료, "때": "2026-12-22T09:00:00", "저장": {처음 저장된 것}, "한도": 글자 수, "일": [[주소, 몸통], …]}
   표준 출력  {"답": [[맞음, 답 또는 까닭], …], "저장": {…}, "내려받음": [[이름, 글], …]}
   "검사" [계획, …] 이 있으면 계획마다 checkPlan 이 낸 글(맞으면 '')만 "검사"로 돌려준다
   몸통 안의 {"$": [몇 번째 일, "칸"]} 은 앞에서 한 일의 답에서 가져온다(묶음 번호·사진 열쇠처럼 돌 때마다 다른 값) */
const make = require('../web/local.js');
let text = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', d => { text += d; }).on('end', async () => {
  const job = JSON.parse(text), kept = new Map(Object.entries(job['저장'] || {})), out = [], saved = [], limit = job['한도'] || Infinity;
  let tick = 0, serial = 0;
  const size = () => [...kept].reduce((n, [k, v]) => n + k.length + v.length, 0);
  const env = {
    seed: job['자료'], kept: true,
    storage: {get: k => kept.has(k) ? kept.get(k) : null, del: k => kept.delete(k),
      set: (k, v) => { const was = kept.get(k); kept.set(k, v); if (size() > limit) { if (was === undefined) kept.delete(k); else kept.set(k, was); throw new Error('QuotaExceededError'); } }},
    now: () => new Date(Date.parse(job['때']) + 1000 * tick), hex: n => String(serial++).padStart(n, '0').slice(-n), save: (name, body) => saved.push([name, body])};
  const fill = x => Array.isArray(x) ? x.map(fill) : x && typeof x === 'object' ? (Array.isArray(x.$) ? (out[x.$[0]][1] || {})[x.$[1]] : Object.fromEntries(Object.entries(x).map(([k, v]) => [k, fill(v)]))) : x;
  const call = make(env);
  if (job['검사']) return process.stdout.write(JSON.stringify({'검사': job['검사'].map(plan => { try { call.parts.checkPlan(plan); return ''; } catch (e) { return e instanceof call.parts.Wrong ? e.message : '!!' + e.message; } })}));
  for (const [path, body] of job['일']) {
    tick++;
    try { out.push([true, await call(path, body === null ? undefined : fill(body))]); } catch (e) { out.push([false, e.message]); }
  }
  process.stdout.write(JSON.stringify({'답': out, '저장': Object.fromEntries(kept), '내려받음': saved}));
});

# -*- coding: utf-8 -*-
"""계획 작업판을 MCP 서버로 — 코딩 에이전트(Claude Code 등)가 계획의 바뀐 것을 읽고, 영향과 제안을 돌려주는 길.

  python -X utf8 -m planboard mcp          stdio · 한 줄 = JSON-RPC 1개(UTF-8). stdout 에는 MCP 메시지만, 로그는 stderr.

· 두 세대를 모두 받는다. 2026-07-28: server/discover + 매 요청 params._meta 의 protocolVersion(모르는 판이면 -32022).
  2025-11-25 이전: initialize → notifications/initialized.
· 에이전트는 계획을 바로 고치지 못한다. 제안(plan_suggest)만 보내고, 받아들이는 것은 화면에서 사람이 한다.
  설계 카드 저장(archive_save)과 계획 사진 찍기는 된다 — 계획 자료를 바꾸지 않는 일이기 때문이다.
· 부를 때마다 agent 활동 기록에 한 줄 남는다(누가 무엇을 불렀고 어떻게 끝났나).
"""
import json
import logging
import sys
import time

from . import __version__, archive, brief, graph, model, monitor, parse, suggest
from . import store as st
from .model import Wrong

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
META_VER = "io.modelcontextprotocol/protocolVersion"
SERVER_INFO = {"name": "planboard", "title": "AX 계획 작업판", "version": __version__}
INSTRUCTIONS = ("AX 계획 작업판 — 세 갈래(가상설계·가상검정·MBSE) 준비 계획과 설계 아카이브. 먼저 plan_changes 로 지난번 본 뒤 바뀐 것을 읽는다. "
                "계획은 바로 고치지 않는다: plan_try 로 해 보고 plan_suggest 로 제안하면 사람이 화면에서 받아들인다. "
                "번호는 '장비-1'·'작업-3' 같은 꼴이고 plan_find 로 찾는다. 사람·회사 이름, 고객 자료는 밖으로 보내지 않는다.")
TEXT_MAX = 14000
_S, _B, _I = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}
_OPS = {"type": "array", "items": {"type": "object"}, "description": (
    "고칠 일 목록. 하나씩: {\"일\":\"고침\",\"번호\":\"장비-1\",\"칸\":{\"상태\":\"진행 중\"}}(지금 글 뒤에 잇기만 하려면 '칸' 대신 '덧붙임':{\"메모\":\"…\"}) · {\"일\":\"더함\",\"종류\":\"작업\",\"칸\":{…}} · "
    "{\"일\":\"지움\",\"번호\":…} · {\"일\":\"이음\",\"앞\":먼저 있어야 하는 것,\"뒤\":그것을 기다리는 것,\"뜻\":(자유 이음일 때)} · {\"일\":\"끊음\",\"앞\":…,\"뒤\":…}. "
    "같은 목록에서 방금 더한 줄은 '@1'(첫째로 더한 것)처럼 가리킨다.")}
_RO = {"readOnlyHint": True, "openWorldHint": False}
_WR = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}


def _tool(name, title, text, props=None, need=(), write=False):
    return {"name": name, "title": title, "description": text,
            "inputSchema": {"type": "object", "properties": props or {}, **({"required": list(need)} if need else {})}, "annotations": _WR if write else _RO}


TOOL_DEFS = [
    _tool("plan_overview", "계획 한눈 보기", "종류별 수와 상태, 다가오는 날, 열린 제안·풀 것의 수, 자료 파일 위치, 파일에 문제가 있으면 그 까닭."),
    _tool("plan_changes", "바뀐 것 읽기", "지난번 본 뒤로(또는 since 뒤로) 바뀐 묶음: 언제·누가·어디서·무엇이 어떻게, 그리고 그 바뀜이 닿는 곳. mark=true 면 여기까지 본 것으로 적는다.",
          {"since": {"type": "string", "description": "순번(예: 12) 또는 때(2026-12-22 · 2026-12-22T09:00). 비우면 지난번 본 곳부터"}, "limit": _I, "mark": _B}),
    _tool("plan_find", "줄 찾기", "이름·번호·내용의 말로 계획의 줄을 찾는다.", {"q": _S, "kinds": {"type": "array", "items": _S, "description": "종류로 좁힘: 갖출 것 · 이을 곳 · 마일스톤 · 작업 · 정할 것 · 이번 2주 · 자리 · 더한 것 · 담당"},
                                                                 "limit": _I}, ("q",)),
    _tool("plan_item", "줄 하나 자세히", "번호 하나의 모든 칸, 닿은 연결(기다리는 것 · 이것을 기다리는 것), 바뀌면 닿는 곳, 이 줄에 걸린 제안.", {"id": _S}, ("id",)),
    _tool("plan_impact", "영향 범위", "이 줄들이 바뀌면 닿는 곳(가까운 것부터)과 요청서를 다시 볼 역할.", {"ids": {"type": "array", "items": _S}}, ("ids",)),
    _tool("plan_suggestions", "제안 목록", "지금 열린 제안(규칙이 찾은 것 + 에이전트가 보낸 것). closed=true 면 넘긴 것·받아들인 것도.", {"closed": _B}),
    _tool("plan_try", "해 보기", "고칠 일을 해 보기만 한다(쓰지 않는다). 무엇이 바뀔지, 틀리면 어디가 틀렸는지 돌려준다.", {"ops": _OPS}, ("ops",)),
    _tool("plan_suggest", "제안 보내기", "사람에게 제안을 보낸다. ops 를 붙이면 사람이 한 번 눌러 받아들일 수 있다(해 보기에서 통과해야 들어간다). 계획은 사람이 받아들일 때 바뀐다.",
          {"text": {"type": "string", "description": "무엇을 왜 — 사람이 읽는 한두 문장"}, "targets": {"type": "array", "items": _S, "description": "관련 줄 번호"},
           "ops": _OPS, "why": _S, "level": {"type": "integer", "enum": [1, 2, 3], "description": "3 막힘·늦음 · 2 확인할 것 · 1 손볼 것"}}, ("text",), True),
    _tool("plan_read_text", "글 읽어 보기", "한국어 글을 규칙으로 읽어 고칠 일 초안으로 바꿔 본다(쓰지 않는다). 못 읽은 마디도 알려 준다.", {"text": _S}, ("text",)),
    _tool("plan_notes", "풀 것 목록", "규칙이 못 읽어서 사람이 넘겨 둔 말. 읽고 plan_suggest 로 제안한 뒤 plan_note_done 으로 닫는다.", {"closed": _B}),
    _tool("plan_note_done", "풀 것 닫기", "풀 것 하나를 어떻게 풀었는지 적고 닫는다.", {"id": _S, "how": _S}, ("id",), True),
    _tool("plan_snapshot", "계획 사진", "action=list 목록 · save 지금 계획을 이름 붙여 저장 · compare 그 사진에서 지금까지 바뀐 것. (불러오기는 화면에서 사람이 한다)",
          {"action": {"type": "string", "enum": ["list", "save", "compare"]}, "name": _S, "note": _S, "key": _S}, ("action",), True),
    _tool("archive_list", "설계 카드 목록", "아카이브의 설계 카드(agent · 도구 · 프로그램 · 일의 흐름)를 가장 새 판으로.", {"kind": _S}),
    _tool("archive_get", "설계 카드 하나", "카드의 모든 칸과 판 목록. version 을 주면 그 판.", {"name": _S, "version": _S}, ("name",)),
    _tool("archive_save", "설계 카드 저장", "카드를 새 판으로 저장한다(예전 판은 남는다). 꼭 있어야 하는 칸: 이름(영문 소문자-숫자-붙임표) · 제목 · 종류 · 상태(구상·만드는 중·쓰는 중·멈춤) · "
          "실제(있음·자리만 있음·없음). 그 밖의 칸은 자유(설명 · 갈래 · 입력 · 출력 · 쓰는 것 · 부르는 법 · 사람이 승인할 곳 · 이은 줄 · 있는 곳 · 메모 · 그 밖).",
          {"card": {"type": "object"}, "note": _S}, ("card",), True),
    _tool("agent_log", "agent 활동 알리기", "에이전트끼리 주고받은 일을 활동 기록에 남긴다(누가 누구에게 무엇을, 어떻게 끝났나).",
          {"to": _S, "what": _S, "state": {"type": "string", "enum": list(monitor.STATES)}, "asked": _S, "answer": _S, "context": _S, "from": _S}, ("to", "what"), True),
    _tool("agent_activity", "agent 활동 보기", "최근 활동과, 누가 누구에게 몇 번 불렀는지(실패 수 포함).", {"limit": _I}),
    _tool("plan_handoff", "넘기는 글", "코딩 세션이 시작할 때 읽는 글: 자료 위치, 지킬 것, 지난번 본 뒤 바뀐 것, 열린 제안, 풀 것."),
]
TOOLS = tuple(t["name"] for t in TOOL_DEFS)
SPEC = {t["name"]: t["inputSchema"] for t in TOOL_DEFS}


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.data = code, data


class McpServer:
    def __init__(self, store=None, caller=None):
        self.store = store or st.Store()
        self.box, self.notes, self.mon = suggest.Box(self.store), monitor.Notes(self.store), monitor.Monitor(self.store)
        self.cards, self.snaps = archive.Cards(self.store), archive.Snaps(self.store)
        self.caller, self.client, self.era = caller, {}, None

    # ---- 프로토콜
    def handle(self, msg):
        """JSON-RPC 메시지 1개 → 응답 dict | None(알림·응답)"""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or ("method" not in msg and "id" not in msg):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        if "method" not in msg:
            return None
        mid, method, note = msg.get("id"), msg.get("method"), "id" not in msg
        params = msg.get("params") if msg.get("params") is not None else {}
        try:
            if not isinstance(method, str):
                raise RpcError(-32600, "Invalid Request")
            if not isinstance(params, dict):
                raise RpcError(-32602, "params 는 객체")
            if method.startswith("notifications/"):
                return None
            modern = self._check_version(method, params)
            result = self._dispatch(method, params)
            if modern:
                result.setdefault("resultType", "complete")
        except RpcError as e:
            if note:
                return None
            err = {"code": e.code, "message": str(e)}
            if e.data is not None:
                err["data"] = e.data
            return {"jsonrpc": "2.0", "id": mid, "error": err}
        except Exception as e:  # noqa — 서버가 죽지 않게
            logging.exception("mcp %s", method)
            return None if note else {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"Internal error: {type(e).__name__}"}}
        return None if note else {"jsonrpc": "2.0", "id": mid, "result": result}

    def _check_version(self, method, params):
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        v = meta.get(META_VER)
        if v is None or method == "initialize":
            return False
        if v not in MODERN:
            raise RpcError(-32022, "Unsupported protocol version", {"supported": list(MODERN), "requested": v})
        self.era = "modern"
        return True

    def _dispatch(self, method, params):
        if method == "server/discover":
            self.era = "modern"
            return {"supportedVersions": list(MODERN), "capabilities": {"tools": {}}, "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
                    "instructions": INSTRUCTIONS, "ttlMs": 3600000, "cacheScope": "public"}
        if method == "initialize":
            req, self.era = params.get("protocolVersion"), "legacy"
            self.client = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            return {"protocolVersion": req if req in LEGACY else LEGACY[0], "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
        if method in ("ping", "logging/setLevel"):
            return {}
        if method == "tools/list":
            return {"tools": TOOL_DEFS, "ttlMs": 3600000, "cacheScope": "public"}
        if method == "tools/call":
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            info = meta.get("io.modelcontextprotocol/clientInfo")
            if isinstance(info, dict):
                self.client = info
            return self.call_tool(params.get("name"), params.get("arguments"))
        raise RpcError(-32601, f"Method not found: {method}")

    def who(self):
        return (self.caller or (self.client or {}).get("name") or "코딩 에이전트")[:40]

    # ---- 도구
    def call_tool(self, name, args):
        if name not in TOOLS:
            raise RpcError(-32602, f"Unknown tool: {name}")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise RpcError(-32602, "arguments 는 객체")
        began, failed = time.time(), False
        spec = SPEC[name]
        lacking = [k for k in spec.get("required", ()) if args.get(k) in (None, "")]
        extra = [str(k) for k in args if k not in spec["properties"]]
        try:
            if lacking or extra:                       # 틀린 인자를 말없이 흘리지 않는다 — 에이전트가 읽고 고치게
                say = ([f"꼭 있어야 하는 인자가 없다: {', '.join(lacking)}"] if lacking else []) + ([f"모르는 인자: {', '.join(extra)}"] if extra else [])
                raise Wrong("인자 오류: " + " · ".join(say) + f". 이 도구의 인자: {', '.join(spec['properties']) or '없음'}")
            obj = getattr(self, "_t_" + name)(args)
        except Wrong as e:
            obj, failed = {"error": str(e)}, True
        except (KeyError, ValueError, TypeError, AttributeError) as e:      # 인자 모양이 틀린 것 — 에이전트가 읽고 고치게 도구 오류로
            obj, failed = {"error": f"인자 오류: {type(e).__name__}: {e}"}, True
        if not isinstance(obj, dict):
            obj = {"items": obj}
        text = json.dumps(obj, ensure_ascii=False)
        if name not in ("agent_log", "agent_activity"):
            try:
                self.mon.record(self.who(), "계획 작업판", name, "TASK_STATE_FAILED" if failed else "TASK_STATE_COMPLETED", "MCP",
                                json.dumps(args, ensure_ascii=False) if args else "", text[:600], round((time.time() - began) * 1000))
            except (Wrong, OSError):
                logging.warning("활동 기록을 남기지 못함: %s", name)
        if len(text) > TEXT_MAX:
            text = text[:TEXT_MAX] + " …(잘림 — structuredContent 에 전체)"
        return {"content": [{"type": "text", "text": text}], "structuredContent": obj, "isError": failed}

    def _t_plan_overview(self, a):
        return brief.overview(self.store, self.box, self.notes)

    def _t_plan_changes(self, a):
        reader = self.who()
        since = a.get("since") if a.get("since") not in ("", None) else self.store.seen(reader)
        recs = self.store.changes(since=since, limit=int(a.get("limit") or 30))
        data = self.store.data()
        out = {"지난번 본 순번": self.store.seen(reader), "지금 순번": self.store.last_seq(), "묶음 수": len(recs),
               "묶음": [dict(r, 글=[brief.describe(c) for c in r["바뀐 것"]], 피드백=brief.feedback(data, r)) for r in recs]}
        if a.get("mark"):
            out["본 곳으로 적음"] = self.store.mark_seen(reader)
        return out

    def _t_plan_find(self, a):
        q, data = str(a["q"]).strip(), self.store.data()
        idx, kinds = model.index(data), a.get("kinds") or None
        pool = [k for k in parse.MATCH_KINDS + ("담당",) if not kinds or k in kinds]
        hits = [f["번호"] for f in parse.picks(q, data, pool, limit=5)]
        low = parse.norm(q)
        for no, (kind, row) in idx.items():                         # 이름에 못 미친 말은 내용에서 찾는다
            if kind in pool and no not in hits and low and low in parse.norm(json.dumps(row, ensure_ascii=False)):
                hits.append(no)
        return {"찾은 것": [graph.brief(no, idx) for no in hits[:int(a.get("limit") or 15)]]}

    def _t_plan_item(self, a):
        data = self.store.data()
        idx = model.index(data)
        if a["id"] not in idx:
            raise Wrong(f"번호 '{a['id']}'가 자료에 없다(plan_find 로 찾는다)")
        kind, row = idx[a["id"]]
        return {"번호": a["id"], "종류": kind, "줄": row, "연결": graph.links_of(data, a["id"], idx), "바뀌면 닿는 곳": graph.impact(data, [a["id"]]),
                "걸린 제안": [{"열쇠": i["열쇠"], "글": i["글"]} for i in self.box.all(data) if a["id"] in (i.get("대상") or [])]}

    def _t_plan_impact(self, a):
        data, ids = self.store.data(), [str(x) for x in model.many(a["ids"])]
        idx = model.index(data)
        lost = [n for n in ids if n not in idx]
        if lost:
            raise Wrong(f"번호가 자료에 없다: {', '.join(lost)}(plan_find 로 찾는다)")
        return graph.impact(data, ids)

    def _t_plan_suggestions(self, a):
        return {"제안": [{k: v for k, v in i.items() if k not in ("누름",)} for i in self.box.all(closed=bool(a.get("closed")))]}

    def _t_plan_try(self, a):
        out = self.store.apply(st.public(a["ops"]), dry=True)
        return {"바뀔 것": out["바뀐 것"], "글": [brief.describe(c) for c in out["바뀐 것"]], "새 번호": out["새 번호"]}

    def _t_plan_suggest(self, a):
        item = self.box.add(a["text"], a.get("targets") or [], st.public(a["ops"]) if a.get("ops") else [], "MCP:" + self.who(), a.get("why") or "", a.get("level") or 2)
        return {"넣음": item["번호"], "알림": "사람이 화면에서 받아들여야 계획이 바뀐다"}

    def _t_plan_read_text(self, a):
        got = parse.read(a["text"], self.store.data(), st.today())
        for d in got["초안"]:
            try:
                d["바뀔 것"] = [brief.describe(c) for c in self.store.apply(st.public(d["일"]), dry=True)["바뀐 것"]]
            except Wrong as e:
                d["안 됨"] = str(e)
        return got

    def _t_plan_notes(self, a):
        return {"풀 것": self.notes.list(bool(a.get("closed")))}

    def _t_plan_note_done(self, a):
        return self.notes.resolve(a["id"], a.get("how") or "", self.who())

    def _t_plan_snapshot(self, a):
        if a["action"] == "save":
            return self.snaps.save(a.get("name") or "에이전트가 찍음", a.get("note") or "", self.who())
        if a["action"] == "compare":
            changes = self.snaps.compare(a["key"])
            return {"바뀐 것": changes, "글": [brief.describe(c) for c in changes]}
        return {"사진": self.snaps.list()}

    def _t_archive_list(self, a):
        keys = ("이름", "제목", "종류", "판", "상태", "실제", "설명", "갈래", "쓰는 것", "이은 줄", "있는 곳")
        return {"카드": [{k: c.get(k) for k in keys} for c in self.cards.list() if not a.get("kind") or c["종류"] == a["kind"]]}

    def _t_archive_get(self, a):
        return self.cards.get(a["name"], a.get("version") or None)

    def _t_archive_save(self, a):
        card = self.cards.save(a["card"], self.who(), a.get("note") or "")
        return {"저장함": card["이름"], "판": card["판"], "판 목록": card["판 목록"]}

    def _t_agent_log(self, a):
        task = self.mon.record(a.get("from") or self.who(), a["to"], a["what"], a.get("state") or "TASK_STATE_COMPLETED", "알림",
                               a.get("asked") or "", a.get("answer") or "", context=a.get("context"))
        return {"적음": task["id"], "contextId": task["contextId"]}

    def _t_agent_activity(self, a):
        tasks = self.mon.list(int(a.get("limit") or 30))
        return {"요약": self.mon.summary(), "최근": [{"때": t["status"]["timestamp"], "상태": monitor.STATE_NAME.get(t["status"]["state"], t["status"]["state"]),
                                                  **{k: t["metadata"].get(k) for k in ("보낸 쪽", "받은 쪽", "길", "한 일", "걸린 ms")}} for t in tasks]}

    def _t_plan_handoff(self, a):
        return {"글": brief.handoff(self.store, self.box, self.notes, self.who())}


def serve_stdio(srv, inp, out):
    """한 줄씩 읽어 처리한다. 입력이 끝나면 곧 끝낸다."""
    for raw in inp:
        line = raw.decode("utf-8", errors="replace").strip() if isinstance(raw, bytes) else str(raw).strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            answers = [{"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}]
        else:
            answers = [srv.handle(m) for m in (msg if isinstance(msg, list) else [msg])]
        for obj in answers:
            if obj is not None:
                out.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                out.flush()
    return 0


def main(caller=None):
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="planboard-mcp %(levelname)s %(message)s")
    try:
        srv = McpServer(caller=caller)
    except (Wrong, OSError) as e:
        sys.stderr.write(f"planboard-mcp: {e}\n")
        return 2
    try:                                              # 화면을 한 번도 열지 않았어도 처음 넣어 두는 카드가 보이게(카드마다 한 번만)
        srv.store.data()
        if not srv.store.problem:
            srv.cards.seed()
    except (Wrong, OSError) as e:                     # 자료 파일이 틀렸어도 서버는 뜬다 — 까닭은 도구가 알려 준다
        logging.warning("처음 넣어 두는 카드를 넣지 못함: %s", e)
    return serve_stdio(srv, sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    sys.exit(main())

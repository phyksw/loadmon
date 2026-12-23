# -*- coding: utf-8 -*-
"""agent 활동 기록(모니터링)과 '풀 것', 그리고 A2A 로 들어오는 말 받기.

· 활동 한 줄 = A2A v1.0 의 Task 꼴(id · contextId · status.state · history · metadata). 누가 누구에게 무엇을 시켰고 어떻게 끝났나.
  작업판의 MCP 를 부를 때마다 저절로 남고, 에이전트가 자기들끼리 주고받은 것도 알려 주면 남는다.
· 풀 것 = 규칙이 못 읽은 말. 코딩 에이전트가 읽고 제안으로 돌려준다.
· A2A 로 들어온 말은 자료를 바로 바꾸지 않는다. 읽은 것은 '제안'으로, 못 읽은 것은 '풀 것'으로 들어간다.
"""
import contextlib
import json
import secrets

from . import parse
from . import store as st
from .model import Wrong

STATES = ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING", "TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_CANCELED",
          "TASK_STATE_REJECTED", "TASK_STATE_INPUT_REQUIRED", "TASK_STATE_AUTH_REQUIRED")
STATE_NAME = {"TASK_STATE_SUBMITTED": "맡김", "TASK_STATE_WORKING": "하는 중", "TASK_STATE_COMPLETED": "끝남", "TASK_STATE_FAILED": "실패",
              "TASK_STATE_CANCELED": "그만둠", "TASK_STATE_REJECTED": "거절", "TASK_STATE_INPUT_REQUIRED": "사람 답 기다림",
              "TASK_STATE_AUTH_REQUIRED": "인증 기다림"}
CLIP = 1500


def _clip(x):
    text = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    return text if len(text) <= CLIP else text[:CLIP] + " …(줄임)"


class Monitor:
    def __init__(self, store):
        self.store = store
        self.path = store.dir / "활동.jsonl"

    def record(self, sender, receiver, what, state="TASK_STATE_COMPLETED", via="MCP", asked="", answer="", ms=None, context=None, note=""):
        """활동 한 줄을 적는다 → Task 꼴"""
        if state not in STATES:
            state = "TASK_STATE_COMPLETED"
        now = st.stamp()
        task = {"id": "t-" + secrets.token_hex(6), "contextId": str(context or "c-" + secrets.token_hex(4)),
                "status": {"state": state, "timestamp": now},
                "history": [m for m in ({"messageId": "m-" + secrets.token_hex(4), "role": "ROLE_USER", "parts": [{"text": _clip(asked)}]} if asked else None,
                                        {"messageId": "m-" + secrets.token_hex(4), "role": "ROLE_AGENT", "parts": [{"text": _clip(answer)}]} if answer else None) if m],
                "metadata": {"보낸 쪽": str(sender)[:60], "받은 쪽": str(receiver)[:60], "길": via, "한 일": str(what)[:120],
                             "걸린 ms": ms, "요약": str(note)[:300]}}
        with self.store.locked(), open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(task, ensure_ascii=False) + "\n")
        return task

    def list(self, limit=200):
        """새 것부터"""
        out = []
        with contextlib.suppress(OSError), open(self.path, encoding="utf-8") as f:
            for line in f:
                with contextlib.suppress(ValueError):
                    out.append(json.loads(line))
        out.reverse()
        return out[:limit] if limit else out

    def get(self, task_id):
        return next((t for t in self.list(0) if t.get("id") == task_id), None)

    def summary(self):
        """누가 누구에게 몇 번, 그 가운데 실패 몇 번, 마지막은 언제"""
        pairs = {}
        for t in self.list(0):
            meta = t.get("metadata") or {}
            key = (meta.get("보낸 쪽", "?"), meta.get("받은 쪽", "?"), meta.get("길", "?"))
            p = pairs.setdefault(key, {"보낸 쪽": key[0], "받은 쪽": key[1], "길": key[2], "횟수": 0, "실패": 0, "마지막": ""})
            p["횟수"] += 1
            p["실패"] += t.get("status", {}).get("state") in ("TASK_STATE_FAILED", "TASK_STATE_REJECTED")
            p["마지막"] = max(p["마지막"], t.get("status", {}).get("timestamp", ""))
        return sorted(pairs.values(), key=lambda p: p["마지막"], reverse=True)


class Notes:
    """풀 것: 규칙이 못 읽은 말을 모아 둔다."""

    def __init__(self, store):
        self.store = store
        self.path = store.dir / "풀 것.json"

    def _read(self):
        box = st.read_json(self.path, {})
        return {"순번": box.get("순번") or 0, "줄": box.get("줄") or []}

    def add(self, text, who="", via="글"):
        text = str(text or "").strip()
        if not text:
            raise Wrong("풀 것의 글이 비었다")
        with self.store.locked():
            box = self._read()
            box["순번"] += 1
            note = {"번호": f"풀것-{box['순번']}", "글": text[:1000], "때": st.stamp(), "누가": str(who or "")[:60], "어디서": via, "상태": "열림"}
            box["줄"].append(note)
            st.write_text(self.path, json.dumps(box, ensure_ascii=False, indent=1))
        return note

    def list(self, closed=False):
        rows = self._read()["줄"]
        return list(reversed(rows if closed else [n for n in rows if n["상태"] == "열림"]))

    def resolve(self, key, how="", who=""):
        with self.store.locked():
            box = self._read()
            note = next((n for n in box["줄"] if n["번호"] == key), None)
            if note is None:
                raise Wrong(f"풀 것 '{key}'가 없다")
            note.update({"상태": "풀림", "어떻게": str(how or "")[:400], "푼 이": str(who or "")[:60], "푼 때": st.stamp()})
            st.write_text(self.path, json.dumps(box, ensure_ascii=False, indent=1))
        return note

    def reopen(self, key):
        """닫은 것을 다시 연다(어떻게 닫았는지 적은 것은 지운다)."""
        with self.store.locked():
            box = self._read()
            note = next((n for n in box["줄"] if n["번호"] == key), None)
            if note is None:
                raise Wrong(f"풀 것 '{key}'가 없다")
            for k in ("어떻게", "푼 이", "푼 때"):
                note.pop(k, None)
            note["상태"] = "열림"
            st.write_text(self.path, json.dumps(box, ensure_ascii=False, indent=1))
        return note


def take_note(text, sender, store, box, notes, via="A2A"):
    """밖에서 들어온 말을 읽어 제안과 풀 것으로 나눠 넣는다 → {'제안': [번호], '풀 것': [번호], '못 넣은 것': [...]}"""
    got = parse.read(text, store.data(), st.today())
    out = {"제안": [], "풀 것": [], "못 넣은 것": []}
    for draft in got["초안"]:
        try:
            targets = [n for n in parse.used(draft["일"]) if not n.startswith("@")]
            item = box.add(f"'{draft['말']}' — 이렇게 읽음", targets, draft["일"], f"{via}:{sender}", "들어온 말을 규칙으로 읽은 초안")
            out["제안"].append(item["번호"])
        except Wrong as e:
            out["풀 것"].append(notes.add(f"{draft['말']} (읽었지만 넣지 못함: {str(e).splitlines()[0]})", sender, via)["번호"])
    for part in got["못 읽은 것"]:
        out["풀 것"].append(notes.add(part, sender, via)["번호"])
    return out


def agent_card(url):
    """이 작업판의 A2A v1.0 Agent Card"""
    from . import __version__
    return {"name": "AX 계획 작업판", "version": __version__,
            "description": "세 갈래 준비 계획(갖출 것·이을 곳·마일스톤·작업·정할 것)을 맡는다. 보낸 말은 제안으로 쌓이고, 사람이 받아들여야 계획이 바뀐다.",
            "supportedInterfaces": [{"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
            "capabilities": {"streaming": False, "pushNotifications": False},
            "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
            "skills": [{"id": "plan-note", "name": "계획에 적을 말 받기", "tags": ["계획", "제안"],
                        "description": "예: '해석 PC 1대 요청했다', '1차 점검을 1월 5일로'. 읽은 것은 제안으로, 못 읽은 것은 풀 것으로 넣는다."}]}


def a2a(msg, store, box, notes, mon):
    """A2A JSON-RPC 한 건 → 응답. SendMessage · GetTask · ListTasks · CancelTask 만 받는다."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    mid, method, params = msg.get("id"), msg["method"], msg.get("params") if isinstance(msg.get("params"), dict) else {}

    def fail(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if method == "SendMessage":
        message = params.get("message") if isinstance(params.get("message"), dict) else {}
        text = " ".join(str(p.get("text", "")) for p in message.get("parts") or [] if isinstance(p, dict)).strip()
        sender = str((params.get("metadata") or {}).get("sender") or (message.get("metadata") or {}).get("sender") or "이름 모를 agent")[:40]
        if not text:
            return fail(-32602, "message.parts 에 text 가 있어야 한다")
        try:
            got = take_note(text, sender, store, box, notes)
        except Wrong as e:
            task = mon.record(sender, "계획 작업판", "말 보냄", "TASK_STATE_FAILED", "A2A", text, str(e), context=message.get("contextId"))
            return {"jsonrpc": "2.0", "id": mid, "result": {"task": task}}
        answer = f"제안 {len(got['제안'])}개, 풀 것 {len(got['풀 것'])}개로 넣음. 계획은 사람이 받아들인 뒤에 바뀐다."
        task = mon.record(sender, "계획 작업판", "말 보냄", "TASK_STATE_COMPLETED", "A2A", text, answer, context=message.get("contextId"),
                          note=", ".join(got["제안"] + got["풀 것"]))
        task["artifacts"] = [{"artifactId": "a-" + secrets.token_hex(4), "name": "넣은 것", "parts": [{"data": got}]}]
        return {"jsonrpc": "2.0", "id": mid, "result": {"task": task}}
    if method == "GetTask":
        task = mon.get(params.get("id"))
        return {"jsonrpc": "2.0", "id": mid, "result": task} if task else fail(-32001, "Task not found")
    if method == "ListTasks":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tasks": mon.list(int(params.get("pageSize") or 50)), "nextPageToken": ""}}
    if method == "CancelTask":
        return fail(-32002, "Task cannot be canceled")
    return fail(-32601, f"Method not found: {method}")

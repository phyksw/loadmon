# -*- coding: utf-8 -*-
"""작업판의 화면과 그 뒤의 API. 이 PC 안(127.0.0.1)에서만 열린다.

지키는 것: 127.0.0.1 에만 묶는다 · Host 머리말이 이 서버가 아니면 거절 · 쓰는 요청은 JSON 과 X-Planboard 머리말이 있어야 한다
(다른 웹 페이지가 몰래 부르지 못하게) · 다른 페이지 안에 끼워 넣지 못한다 · 다른 곳에서 부르도록 허락하는 머리말(CORS)을 내지 않는다 · 크기 한도 · 파일 이름은 서버가 짓는다.
"""
import contextlib
import hashlib
import socket
import json
import os
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import archive, brief, graph, model, monitor, parse, paths, suggest, voice
from . import store as st
from .model import Wrong

STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/view3d.js": ("view3d.js", "text/javascript; charset=utf-8"), "/app.css": ("app.css", "text/css; charset=utf-8")}
AUDIO = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/mp4": ".m4a", "audio/mpeg": ".mp3"}
JSON_MAX, AUDIO_MAX = 2 * 1024 * 1024, 25 * 1024 * 1024
DRAIN_MAX = AUDIO_MAX                                # 거절할 때 읽어 버리는 몸통의 한도(이보다 큰 것은 답이 가기 전에 끊길 수 있다)
CODE = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(paths.HERE.glob("*.py")))).hexdigest()[:12]      # 켜져 있는 것이 고치기 전의 것인지 알아보는 표
SETTINGS = {"누가": "", "받아쓰기 모델": "small", "받아쓰기 장치": "cpu", "녹음 남김": False}


class Ctx:
    """서버가 쓰는 것들을 한데 묶음"""

    def __init__(self, store=None):
        self.store = store or st.Store()
        self.box, self.notes, self.mon = suggest.Box(self.store), monitor.Notes(self.store), monitor.Monitor(self.store)
        self.cards, self.snaps = archive.Cards(self.store), archive.Snaps(self.store)
        self.jobs = {}
        self.port = 0

    def settings(self):
        return {**SETTINGS, **{k: v for k, v in st.read_json(self.store.dir / "설정.json", {}).items() if k in SETTINGS}}

    def who(self, body):
        data = self.store.data()
        sender = data["문서"].get("보내는 쪽")
        return str(body.get("누가") or self.settings()["누가"] or data["담당"].get(sender, {}).get("역할") or "작업판 쓰는 이")[:60]

    # ---- 읽기
    def state(self):
        data, mod, now = self.store.data(), st.prep(), st.today()
        flags = {}
        for row in data["갖출 것"]:
            level, text = mod.flag(row, now) if mod else (0, "")
            if level:
                flags[row["번호"]] = [level, text]
        spec = {k: {"칸": v["칸"], "이름 칸": v["이름 칸"], "상태 말": v["상태 말"], "연결 칸": v["연결 칸"]} for k, v in model.KINDS.items()}
        return {"자료": data, "틀": spec, "상수": {"갈래": model.TRACKS, "묶음": model.GROUPS, "빈칸 말": model.BLANK, "더한 것 종류": model.ADDED_KINDS,
                                              "기다림": {"앞": model.NEEDABLE, "뒤": model.NEEDS}, "딸림": model.FOLLOWABLE},
                "한눈": brief.overview(self.store, self.box, self.notes), "제안": self.box.all(data), "풀 것": self.notes.list(), "깃발": flags,
                "문제": self.store.problem, "순번": self.store.last_seq(), "받아쓰기": voice.status(), "설정": self.settings(),
                "연결": model.edges(data), "연습": paths.practice(), "자료 파일": str(self.store.plan), "프로그램 판": CODE}

    def whoami(self):
        """어느 계획을 연 작업판인가(두 번 눌러 켰을 때 알아보는 곳). 잠금을 기다리지 않는다"""
        return {"자료 파일": str(self.store.plan), "프로그램 판": CODE}

    def pulse(self):
        """밖에서 바뀐 것이 있는지 화면이 가볍게 묻는 곳(파일을 직접 고친 것, 에이전트가 보낸 제안)"""
        data = self.store.data()
        return {"열쇠": [self.store.last_seq(), len(self.box.all(data)), len(self.notes.list()), self.store.problem, model.iso(st.today())]}

    def changes(self, q):
        data = self.store.data()
        recs = self.store.changes(since=q.get("since") or None)
        return {"묶음": [dict(r, 글=[brief.describe(c) for c in r["바뀐 것"]], 피드백=brief.feedback(data, r)) for r in recs[:int(q.get("limit") or 60)]], "모두": len(recs),
                "순번": self.store.last_seq()}

    def item(self, q):
        data = self.store.data()
        idx = model.index(data)
        if q.get("id") not in idx:
            raise Wrong(f"번호 '{q.get('id')}'가 자료에 없다")
        hist = [dict(r, 글=[brief.describe(c) for c in r["바뀐 것"] if q["id"] in brief.touched([c])]) for r in self.store.changes()
                if q["id"] in brief.touched(r["바뀐 것"])][:15]
        return {"연결": graph.links_of(data, q["id"], idx), "닿는 곳": graph.impact(data, [q["id"]]),
                "지난 일": [{k: r.get(k) for k in ("순번", "때", "누가", "어디서", "글", "묶음", "되돌려짐")} for r in hist]}

    def archive(self, q):
        return {"카드": self.cards.list(), "사진": self.snaps.list(),
                "카드 틀": {"종류": archive.CARD_KINDS, "상태": archive.STAGES, "실제": archive.REAL, "자료 등급": archive.GRADES}}

    def activity(self, q):
        return {"요약": self.mon.summary(), "최근": self.mon.list(120), "상태 이름": monitor.STATE_NAME}

    # ---- 쓰기
    def apply(self, b):
        out = self.store.apply(st.public(b.get("일")), self.who(b), b.get("어디서") or "화면", b.get("까닭") or "", dry=bool(b.get("해 보기")))
        return dict(out, 글=[brief.describe(c) for c in out["바뀐 것"]])

    def read(self, b):
        got = parse.read(b.get("글") or "", self.store.data(), st.today())
        for d in got["초안"]:
            try:
                out = self.store.apply(st.public(d["일"]), dry=True)
                d["바뀔 것"] = [brief.describe(c) for c in out["바뀐 것"]]
            except Wrong as e:
                d["안 됨"] = str(e)
        return got

    def voice_start(self, raw, ctype):
        if not voice.status()["됨"]:
            raise Wrong(voice.status()["까닭"])
        job = secrets.token_hex(6)
        folder = self.store.dir / "녹음"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (job + AUDIO.get(ctype.split(";")[0].strip().lower(), ".webm"))
        path.write_bytes(raw)
        conf, hint = self.settings(), voice.hint(self.store.data())
        self.jobs[job] = {"상태": "받아쓰는 중"}

        def work():
            try:
                self.jobs[job] = {"상태": "끝남", **voice.transcribe(path, conf["받아쓰기 모델"], conf["받아쓰기 장치"], hint)}
            except Exception as e:  # noqa — 받아쓰기가 죽어도 서버는 산다
                self.jobs[job] = {"상태": "실패", "까닭": f"{type(e).__name__}: {e}"[:300]}
            if not conf["녹음 남김"]:
                with contextlib.suppress(OSError):
                    path.unlink()

        threading.Thread(target=work, daemon=True).start()
        return {"id": job}

    def post(self, path, b):
        if path == "/api/apply":
            return self.apply(b)
        if path == "/api/undo":
            out = self.store.undo(b.get("묶음"), self.who(b))
            return dict(out, 글=[*(f"되돌리지 못한 것 — {t}" for t in out["건너뜀"]), *(brief.describe(c) for c in out["바뀐 것"])])
        if path == "/api/read":
            return self.read(b)
        if path in ("/api/suggest/accept", "/api/suggest/dismiss", "/api/suggest/reopen"):
            how = path.rsplit("/", 1)[1]
            if how == "accept":
                out = self.box.accept(b.get("열쇠"), self.who(b))
                return dict(out, 글=[brief.describe(c) for c in out["바뀐 것"]] if "바뀐 것" in out else ["현황판과 요청서 초안을 다시 만들었다"])
            if how == "dismiss":
                return dict(self.box.dismiss(b.get("열쇠"), self.who(b), b.get("까닭") or ""), 글=["제안을 넘겼다(제안 탭의 '끝난 것도 보기'에서 다시 열 수 있다)"])
            return dict(self.box.reopen(b.get("열쇠"), self.who(b)), 글=["제안을 다시 열었다"])
        if path == "/api/note/add":
            return self.notes.add(b.get("글"), self.who(b), b.get("어디서") or "글")
        if path == "/api/note/done":
            return self.notes.resolve(b.get("번호"), b.get("어떻게") or "", self.who(b))
        if path == "/api/note/reopen":
            return self.notes.reopen(b.get("번호"))
        if path == "/api/rebuild":
            return self.store.rebuild()
        if path == "/api/card/save":
            return self.cards.save(b.get("카드"), self.who(b), b.get("메모") or "")
        if path == "/api/card/remove":
            return self.cards.remove(str(b.get("이름") or ""))
        if path == "/api/card/export":
            return {"쓴 파일": self.cards.export(str(b.get("이름") or ""))}
        if path == "/api/snap/save":
            return self.snaps.save(b.get("이름") or "", b.get("메모") or "", self.who(b))
        if path == "/api/snap/load":
            out = self.snaps.load(b.get("열쇠"), self.who(b))
            return dict(out, 글=[f"계획 사진 '{out['불러온 것']}'(으)로 되돌렸다 · 바뀐 것 {len(out['바뀐 것'])}개 · 되돌리기 전 것은 자동으로 저장해 두었다"]
                        + [brief.describe(c) for c in out["바뀐 것"][:3]])
        if path == "/api/snap/remove":
            return self.snaps.remove(b.get("열쇠"))
        if path == "/api/settings":
            conf = {**self.settings(), **{k: v for k, v in b.items() if k in SETTINGS}}
            if conf["받아쓰기 모델"] not in voice.SIZES or conf["받아쓰기 장치"] not in ("cpu", "cuda"):
                raise Wrong("받아쓰기 모델·장치 값이 틀렸다")
            st.write_text(self.store.dir / "설정.json", json.dumps(conf, ensure_ascii=False, indent=1))
            return conf
        raise LookupError(path)


class Handler(BaseHTTPRequestHandler):
    ctx = None
    protocol_version = "HTTP/1.1"
    server_version = "planboard"
    timeout = 60                                     # 보내다 만 요청이 줄을 붙잡고 있지 않게

    def log_message(self, *_):                       # 콘솔을 어지럽히지 않는다
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", close=False):
        raw = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, allow_nan=False)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")                              # 다른 페이지가 이 화면을 몰래 끼워 넣고 누르게 하지 못하게
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(raw)

    def _refuse(self, code, text, size=0):
        """몸통을 읽기 전에 거절한다. 보낸 몸통을 (한도까지) 읽어 버리고 답한 뒤 연결을 닫는다 —
        읽지 않은 것이 남은 채로 닫으면 윈도우에서는 답이 가기 전에 연결이 끊겨 보인다."""
        known = size >= 0                                # 길이 머리말이 틀렸으면 몸통이 얼마인지 모른다 → 잠깐 기다리며 온 만큼만 읽는다
        left, end = (min(size, DRAIN_MAX) if known else DRAIN_MAX), time.monotonic() + 2
        with contextlib.suppress(OSError, ValueError):
            if not known:
                self.connection.settimeout(0.2)
            while left > 0 and (known or time.monotonic() < end):
                chunk = self.rfile.read(min(left, 65536)) if known else self.rfile.read1(65536)
                if not chunk:
                    break
                left -= len(chunk)
        with contextlib.suppress(OSError):
            self.connection.settimeout(self.timeout)
        self._send(code, {"틀림": text}, close=True)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.ctx.port}", f"localhost:{self.ctx.port}")

    def _run(self, fn):
        try:
            self._send(200, fn())
        except Wrong as e:
            self._send(400, {"틀림": str(e)})
        except LookupError:
            self._send(404, {"틀림": "그런 주소가 없다"})
        except Exception as e:  # noqa — 한 요청이 틀려도 서버는 산다
            self._send(500, {"틀림": f"서버 안에서 틀림: {type(e).__name__}: {e}"})

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"틀림": "이 PC 안에서만 연다"})
        url = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if url.path in STATIC:
            name, ctype = STATIC[url.path]
            try:
                return self._send(200, (paths.WEB / name).read_bytes(), ctype)
            except OSError:
                return self._send(404, {"틀림": name + " 이 없다"})
        ctx = self.ctx
        routes = {"/api/state": ctx.state, "/api/who": ctx.whoami, "/api/pulse": ctx.pulse, "/api/suggestions": lambda: {"제안": ctx.box.all(closed=bool(q.get("closed"))), "풀 것": ctx.notes.list(bool(q.get("closed")))},
                  "/api/changes": lambda: ctx.changes(q), "/api/item": lambda: ctx.item(q), "/api/archive": lambda: ctx.archive(q),
                  "/api/card": lambda: ctx.cards.get(q.get("name", ""), q.get("version") or None),
                  "/api/snap/compare": lambda: {"글": [brief.describe(c) for c in ctx.snaps.compare(q.get("key", ""))]},
                  "/api/activity": lambda: ctx.activity(q), "/api/handoff": lambda: {"글": brief.handoff(ctx.store, ctx.box, ctx.notes, "화면")},
                  "/api/voice": lambda: ctx.jobs.get(q.get("id"), {"상태": "없음"}),
                  "/.well-known/agent-card.json": lambda: monitor.agent_card(f"http://127.0.0.1:{ctx.port}/a2a")}
        if url.path not in routes:
            return self._send(404, {"틀림": "그런 주소가 없다"})
        self._run(routes[url.path])

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if not self._host_ok():
            return self._refuse(403, "이 PC 안에서만 연다", size)
        path = urllib.parse.urlsplit(self.path).path
        ctype = (self.headers.get("Content-Type") or "").lower()
        voice_up = path == "/api/voice"
        if size < 0 or size > (AUDIO_MAX if voice_up else JSON_MAX):
            return self._refuse(413, "보낸 것이 너무 크다", size)
        if path != "/a2a" and self.headers.get("X-Planboard") != "1":
            return self._refuse(403, "작업판 화면에서 보낸 요청이 아니다", size)
        raw = self.rfile.read(size)
        if voice_up:
            return self._run(lambda: self.ctx.voice_start(raw, ctype))
        if not ctype.startswith("application/json"):
            return self._send(415, {"틀림": "JSON 으로 보낸다"})
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {"틀림": "JSON 을 읽지 못했다"})
        if path == "/a2a":
            ctx = self.ctx
            return self._run(lambda: monitor.a2a(body, ctx.store, ctx.box, ctx.notes, ctx.mon))
        if not isinstance(body, dict):
            return self._send(400, {"틀림": "묶음({ })으로 보낸다"})
        self._run(lambda: self.ctx.post(path, body))


class Httpd(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"            # 윈도우에서 이 값이 참이면 두 프로그램이 같은 포트를 함께 잡아 버린다


def prepare(store=None):
    """포트를 열기 전에 할 일: 계획을 읽고, 처음 넣을 카드를 넣고, 생성기를 읽어 둔다. 파일을 못 읽거나 못 쓰면 그 까닭이 여기서 난다."""
    ctx = Ctx(store)
    ctx.store.data()
    ctx.cards.seed()
    st.prep()
    return ctx


def listen(ctx, port):
    """포트를 연다(아직 돌리지 않는다). port=0 이면 빈 포트를 고른다."""
    httpd = Httpd(("127.0.0.1", port), type("PlanboardHandler", (Handler,), {"ctx": ctx}))
    ctx.port = httpd.server_address[1]
    return httpd


def make(port=9410, store=None):
    ctx = prepare(store)
    return listen(ctx, port), ctx


def ask(port, path, wait):
    """그 포트에 물어 본 답(JSON). 받는 곳이 없으면 ConnectionError, wait 초 안에 읽을 수 있는 답이 없으면 None.
    답을 끝없이 흘리는 프로그램이 있어도 멈춰 있지 않게, 기다리는 시간과 받는 크기에 끝을 둔다."""
    end, got = time.monotonic() + wait, b""
    try:
        con = socket.create_connection(("127.0.0.1", port), timeout=0.3)
    except OSError:
        raise ConnectionError(port)
    with con, contextlib.suppress(OSError, ValueError):
        con.sendall(f"GET {path} HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode("ascii"))
        while len(got) < 16 * 1024 * 1024 and time.monotonic() < end:
            con.settimeout(max(0.05, end - time.monotonic()))
            piece = con.recv(65536)
            if not piece:
                return json.loads(got.partition(b"\r\n\r\n")[2].decode("utf-8"))
            got += piece
    return None


def knock(port, plan, wait=3.0):
    """그 포트에 말을 걸어 본다 → (받는 것이 있나, 이 계획을 연 작업판이면 그 프로그램 판 · 아니면 None).
    0.0.0.0 으로 연 다른 프로그램은 포트를 잡아 봐도 드러나지 않아서 먼저 말을 걸어 본다."""
    try:
        for path in ("/api/who", "/api/state"):                      # 앞의 주소가 없던 판도 알아본다
            got = ask(port, path, wait)
            if isinstance(got, dict) and "자료 파일" in got:
                return True, str(got.get("프로그램 판") or "") if got["자료 파일"] == str(plan) else None
            if not isinstance(got, dict):                            # 작업판의 답이 아니다
                break
        return True, None
    except ConnectionError:
        return False, None


OLDER = 3                                              # 켜져 있던 것이 고치기 전의 작업판이라는 끝값 — 실행 파일이 창을 닫지 않고 알림을 보여 준다


def serve(port=9410, open_browser=True, fixed=False):
    """화면을 연다. 이 계획을 연 작업판이 이미 켜져 있으면 브라우저만 연다(0, 고치기 전의 것이면 OLDER). 다른 것이 그 포트를 쓰고 있으면 빈 포트로 연다(fixed 면 멈춘다)."""
    import webbrowser
    ctx = prepare()
    plan, note = ctx.store.plan, ctx.store.dir / "켜진 곳.json"      # 빈 포트로 열었을 때 다음에 찾아갈 자리
    was = st.read_json(note, {})
    was = was.get("포트") if isinstance(was, dict) else None

    def there(n):
        """n 에 이 계획의 작업판이 켜져 있으면 알리고 연다 → (받는 것이 있나, 끝값. 켜져 있지 않으면 None)"""
        taken, running = knock(n, plan)
        if running is None:
            return taken, None
        url = f"http://127.0.0.1:{n}/"
        print(f"이미 켜져 있다: {url}" + ("" if running == CODE else "\n  켜져 있는 것은 고치기 전의 작업판이다 — 그 창을 닫고 다시 켜면 새것으로 열린다"), flush=True)
        if open_browser:
            webbrowser.open(url)
        return taken, 0 if running == CODE else OLDER

    taken, done = there(port)
    if done is None and not fixed and isinstance(was, int) and 0 < was < 65536 and was != port:
        done = there(was)[1]
    if done is not None:
        return done
    try:
        if taken:
            raise OSError(port)
        httpd = listen(ctx, port)
    except OSError:
        done = None if taken else there(port)[1]                     # 묻고 여는 사이에 켜졌다(두 번 눌렀을 때)
        if done is not None:
            return done
        if fixed:
            raise Wrong(f"{port} 포트를 다른 프로그램이 쓰고 있다. --port 로 다른 번호를 준다")
        httpd = listen(ctx, 0)
    url = f"http://127.0.0.1:{ctx.port}/"
    with contextlib.suppress(OSError, Wrong):
        st.write_text(note, json.dumps({"포트": ctx.port, "때": st.stamp()}, ensure_ascii=False))
    print(f"AX 계획 작업판: {url}\n  자료 {plan}\n  끝내려면 이 창을 닫거나 Ctrl+C 를 누른다", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        with contextlib.suppress(OSError):
            note.unlink()
    return 0

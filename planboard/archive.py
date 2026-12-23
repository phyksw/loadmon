# -*- coding: utf-8 -*-
"""아카이브.
(1) 설계 카드 — agent · 도구(MCP 등) · 프로그램 · 일의 흐름을 칸을 자유롭게 더해 가며 적는다.
    저장할 때마다 새 판이 생기고, 예전 판을 다시 불러올 수 있다.
(2) 계획 사진 — 계획 자료 전체를 이름 붙여 저장하고, 지금과 견주고, 다시 불러온다(불러오기 전에 지금 것을 자동 저장).
내보내기는 AXBoard 의 registry/ 양식과 A2A Agent Card 꼴로 '작업판 폴더 안에만' 쓴다 — 진짜 registry/ 로 옮기는 것은 사람."""
import contextlib
import datetime
import json
import re
import shutil

from . import model
from . import paths
from . import store as st
from .model import Wrong

CARD_KINDS = ("agent", "도구", "프로그램", "일의 흐름")
STAGES = ("구상", "만드는 중", "쓰는 중", "멈춤")
REAL = ("있음", "자리만 있음", "없음")
GRADES = ("공개", "사내 일반", "사내 기밀", "반출 금지 자료")
GRADE_CODE = dict(zip(GRADES, ("C0", "C1", "C2", "C3")))          # registry 파일에만 쓰는 기호
STAGE_CODE = {"구상": "draft", "만드는 중": "draft", "쓰는 중": "active", "멈춤": "paused"}
KEPT = ("저장한 때", "저장한 이", "판 메모")                          # 판마다 따로 적히는 것
SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
LISTS = ("갈래", "쓰는 것", "이은 줄")
TABLES = ("입력", "출력", "단계", "도구 목록")
CORE = ("이름", "제목", "종류", "판", "상태", "실제", "설명", "갈래", "맡은 이", "자료 등급", "입력", "출력", "쓰는 것", "부르는 법",
        "사람이 승인할 곳", "이은 줄", "있는 곳", "메모", "단계", "도구 목록", "그 밖")


def bump(version):
    m = SEMVER.match(str(version or ""))
    return f"{m.group(1)}.{m.group(2)}.{int(m.group(3)) + 1}" if m else "0.1.0"


def vkey(version):
    m = SEMVER.match(str(version))
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def tidy(card):
    """카드의 꼴을 맞춘다. 틀린 곳은 모아서 한 번에 알려 준다."""
    if not isinstance(card, dict):
        raise Wrong("카드는 묶음({ })이어야 한다")
    bad, out = [], {}
    name = str(card.get("이름") or "").strip()
    if not SLUG.fullmatch(name):
        bad.append("이름: 영문 소문자·숫자·붙임표(-)로 적는다(예: rfq-reader). 한글 이름은 '제목'에 적는다")
    if card.get("종류") not in CARD_KINDS:
        bad.append(f"종류: {' · '.join(CARD_KINDS)} 가운데 하나")
    if not str(card.get("제목") or "").strip():
        bad.append("제목이 비었다")
    for key, words in (("상태", STAGES), ("실제", REAL)):
        if card.get(key) not in words:
            bad.append(f"{key}: {' · '.join(words)} 가운데 하나")
    if card.get("자료 등급") not in ("", None) + GRADES:
        bad.append(f"자료 등급: {' · '.join(GRADES)} 가운데 하나(모르면 비운다)")
    if card.get("판") not in ("", None) and not SEMVER.match(str(card["판"])):
        bad.append("판: 0.1.0 꼴로 적는다")
    for key in CORE:
        value = card.get(key)
        if key in LISTS:
            value = [str(v).strip() for v in model.many(value) if str(v).strip()]
        elif key in TABLES:
            if value in ("", None):
                value = []
            if not isinstance(value, list) or any(not isinstance(r, dict) for r in value):
                bad.append(f"{key}: 줄의 목록이어야 한다")
                value = []
            value = [{str(k): v for k, v in r.items()} for r in value if any(str(v).strip() for v in r.values())]
        elif key == "그 밖":
            if value in ("", None):
                value = {}
            if not isinstance(value, dict):
                bad.append("그 밖: '칸 이름: 값' 묶음이어야 한다")
                value = {}
            value = {str(k).strip(): v for k, v in value.items() if str(k).strip()}
        else:
            value = "" if value is None else (value.strip() if isinstance(value, str) else value)
        out[key] = value
    for bad_track in [t for t in out["갈래"] if t not in model.TRACKS]:
        bad.append(f"갈래 '{bad_track}'는 {' · '.join(model.TRACKS)} 가운데 하나")
    if bad:
        raise Wrong("\n".join(bad))
    return out


class Cards:
    def __init__(self, store):
        self.store = store
        self.dir = store.dir / "아카이브" / "카드"
        self.bin = store.dir / "아카이브" / "휴지통"

    def versions(self, name):
        if not isinstance(name, str) or not SLUG.fullmatch(name):    # 이름의 꼴이 아니면 없는 카드다(다른 폴더를 가리키지 못하게)
            return []
        folder = self.dir / name
        return sorted((p.stem for p in folder.glob("*.json")), key=vkey) if folder.is_dir() else []

    def _read(self, name, version):
        """판 하나. 파일이 끊겼거나 꼴이 틀렸으면 None"""
        card = st.read_json(self.dir / name / f"{version}.json", None)
        try:
            return {**tidy(card), "판": version, **{k: str(card.get(k) or "") for k in KEPT}} if card["이름"] == name else None
        except (Wrong, KeyError, TypeError):
            return None

    def get(self, name, version=None):
        """카드 하나. 판을 주지 않으면 가장 새 판 — 그 파일이 깨졌으면 읽히는 판까지 거슬러 가고 '깨진 판'에 적는다."""
        found, torn = self.versions(name), []
        if not found or (version and version not in found):
            raise Wrong(f"카드 '{name}'" + (f"의 판 {version}" if version else "") + "가 아카이브에 없다")
        for v in [version] if version else reversed(found):
            card = self._read(name, v)
            if card:
                return {**card, "판 목록": found, **({"깨진 판": torn} if torn else {})}
            torn.append(v)
        raise Wrong(f"카드 '{name}'의 파일이 깨져 읽지 못했다(판 {', '.join(torn)}): {self.dir / name}")

    def list(self):
        """카드마다 가장 새 판(종류·이름 차례). 파일이 깨진 카드가 있어도 나머지는 낸다."""
        out = []
        if self.dir.is_dir():
            for folder in sorted(self.dir.iterdir()):
                found = self.versions(folder.name) if folder.is_dir() else []
                if found:
                    try:
                        out.append(self.get(folder.name))
                    except Wrong as e:                               # 읽히는 판이 하나도 없다: 이름만 남긴다('판'이 비어 있다)
                        out.append({**tidy({"이름": folder.name, "제목": folder.name, "종류": "도구", "상태": "멈춤", "실제": "없음", "설명": str(e)}),
                                    "판": "", "판 목록": found, "깨진 판": found})
        return sorted(out, key=lambda c: (CARD_KINDS.index(c["종류"]) if c.get("종류") in CARD_KINDS else 9, c["이름"]))

    def save(self, card, who="", note=""):
        """새 판으로 저장한다(예전 판은 그대로 남는다). 판을 적지 않으면 마지막 판에서 하나 올린다."""
        card = tidy(card)
        with self.store.locked():
            found = self.versions(card["이름"])
            if not card["판"] or card["판"] in found:
                card["판"] = bump(found[-1]) if found else "0.1.0"
            idx, was = model.index(self.store.data()), []
            if found:
                with contextlib.suppress(Wrong):
                    was = self.get(card["이름"])["이은 줄"]
            lost = [n for n in card["이은 줄"] if n not in idx and n not in was]      # 이어 둔 뒤에 계획에서 지운 줄은 그대로 둔다(그것 때문에 카드를 못 고치면 안 된다)
            if lost:
                raise Wrong(f"이은 줄이 계획에 없다: {', '.join(lost)}")
            card.update({"저장한 때": st.stamp(), "저장한 이": str(who or "")[:60], "판 메모": str(note or "")[:300]})
            st.write_text(self.dir / card["이름"] / f"{card['판']}.json", json.dumps(card, ensure_ascii=False, indent=1))
        return self.get(card["이름"])

    def remove(self, name):
        """카드를 휴지통으로 옮긴다(지우지 않는다)."""
        with self.store.locked():
            if not self.versions(name):
                raise Wrong(f"카드 '{name}'가 아카이브에 없다")
            self.bin.mkdir(parents=True, exist_ok=True)
            shutil.move(str(self.dir / name), str(self.bin / f"{datetime.datetime.now():%Y%m%d-%H%M%S}_{name}"))
        return {"이름": name, "옮긴 곳": "휴지통"}

    def export(self, name, version=None):
        """registry 양식(과 agent 는 A2A Agent Card)으로 작업판 폴더 안에 쓴다 → [쓴 파일 경로]"""
        card = self.get(name, version)
        out = self.store.dir / "내보냄"
        rel, text = to_registry(card)
        st.write_text(out / "registry" / rel, text)
        files = [out / "registry" / rel]
        if card["종류"] == "agent":
            st.write_text(out / "a2a" / f"{name}.agent-card.json", json.dumps(to_a2a(card), ensure_ascii=False, indent=2))
            files.append(out / "a2a" / f"{name}.agent-card.json")
        return [str(f) for f in files]

    def seed(self):
        """지금 실제로 있는 것과 조사해 둔 도구를 카드로 넣어 둔다. 카드마다 한 번만 — 사람이 지운 카드를 다시 살리지 않는다.
        계획에서 없어진 줄은 '이은 줄'에서 빼고 넣는다."""
        mark, put = self.dir.parent / "넣어 둔 카드.json", 0
        with self.store.locked():                                # 두 번 눌러 켜도 하나씩 — 표시도 이 안에서 읽는다
            had = st.read_json(mark, [])
            done = {n for n in had if isinstance(n, str)} if isinstance(had, list) else set()
            names, idx = set(done), model.index(self.store.data())
            for card in seed_cards():
                name = card.get("이름")
                if name in done:
                    continue
                if not self.versions(name):                      # 이미 있으면(도중에 꺼졌거나 사람이 만든 것) 표시만 한다
                    card["이은 줄"] = [n for n in model.many(card.get("이은 줄")) if n in idx]
                    try:
                        self.save(card, "작업판", "처음 넣어 둔 카드 — 사실과 다르면 고친다")
                    except Wrong:
                        continue                                 # 꼴이 틀린 카드는 건너뛴다(다음에 다시 본다)
                    put += 1
                names.add(name)
            if sorted(names) != had:
                st.write_text(mark, json.dumps(sorted(names), ensure_ascii=False))
        return put


def _table(rows, heads):
    lines = ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
    for r in rows:
        lines.append("| " + " | ".join(str(r.get(h, "")).replace("|", "/").replace("\n", " ") for h in heads) + " |")
    return "\n".join(lines)


def _front(lines):
    """머리(--- 사이)의 칸은 한 줄이어야 한다. 값에 든 줄바꿈은 빈칸으로"""
    return [re.sub(r"\s*[\r\n]+\s*", " ", line) for line in lines]


def to_registry(card):
    """(registry 안의 상대 경로, 파일 내용). AXBoard registry/_templates 와 같은 꼴"""
    name, uses = card["이름"], card["쓰는 것"]
    grade = GRADE_CODE.get(card["자료 등급"], "")
    status = STAGE_CODE.get(card["상태"], "draft")
    if card["종류"] == "도구":
        tools = [{"name": str(t.get("이름", "")), "description": str(t.get("설명", "")),
                  "inputSchema": t.get("입력 틀") if isinstance(t.get("입력 틀"), dict) else {"type": "object", "properties": {}}} for t in card["도구 목록"]]
        body = {"name": name, "version": card["판"], "owner": card["맡은 이"], "status": status, "description": card["설명"],
                "transport": (card["그 밖"].get("전송") or "stdio"), "auth": card["그 밖"].get("인증") or "", "systems": model.many(card["그 밖"].get("닿는 시스템")),
                "tools": tools}
        return f"mcp/{name}.json", json.dumps(body, ensure_ascii=False, indent=2) + "\n"
    head = ["---", f"name: {name}"]
    if card["종류"] == "일의 흐름":
        head += [*_front([f"description: {card['설명']}", f"task: {card['그 밖'].get('과제', '')}", f"version: {card['판']}", f"owner: {card['맡은 이']}", f"status: {status}",
                          f"skills: {', '.join(model.many(card['그 밖'].get('skills')))}", f"mcp: {', '.join(uses)}", f"gates: {card['그 밖'].get('승인 단계', '')}"]), "---", "",
                 _table(card["단계"], ["단계", "시점", "등급", "내용", "사용"]), "", "등급: 상 = Agent 가 실행 · 중 = 초안 생성 후 사람 확인 · 하 = 사람 몫", ""]
        return f"workflows/{name}.md", "\n".join(head)
    rows = lambda key: [{"필드": r.get("이름", ""), "타입": r.get("꼴", "string"), "필수": "Y" if r.get("꼭") in (True, "Y", "y", "예") else "N",
                         "개념": r.get("개념", ""), "설명": r.get("설명", "")} for r in card[key]]          # noqa: E731
    head += [*_front([f"title: {card['제목']}", f"description: {card['설명']}", f"version: {card['판']}", f"owner: {card['맡은 이']}",
             f"task: {card['그 밖'].get('과제', '')}", f"status: {status}", f"role: {card['그 밖'].get('role', 'sub')}", f"catalog: {card['그 밖'].get('catalog', '')}",
             f"skills: {', '.join(model.many(card['그 밖'].get('skills')))}", f"mcp: {', '.join(uses)}", f"data_class: {grade}",
             f"hitl: {card['그 밖'].get('hitl', 'before' if card['사람이 승인할 곳'] else 'none')}", f"trigger: {card['그 밖'].get('trigger', 'manual')}",
             f"connector: {card['그 밖'].get('connector', '')}", f"expose_a2a: {'true' if card['그 밖'].get('expose_a2a') in (True, 'true', '예') else 'false'}",
             f"model: {card['그 밖'].get('model', '')}", f"tools: {', '.join(uses)}"]), "---", "", f"# {name}", "", "## 역할", f"- {card['설명']}", "",
             "## 입력", _table(rows("입력"), ["필드", "타입", "필수", "개념", "설명"]), "", "## 출력", _table(rows("출력"), ["필드", "타입", "필수", "개념", "설명"]), "",
             "## 호출", "```", str(card["부르는 법"] or ""), "```", "", "## 승인 게이트", f"- {card['사람이 승인할 곳'] or '(없음)'}", "", "## A2A 노출",
             "- 팀 밖에서 호출될 때만 Agent Card 를 발행한다.", ""]
    folder = "agents" if card["종류"] == "agent" else "programs"          # programs 는 AXBoard 가 읽지 않는 자리(설계 기록용)
    return f"{folder}/{name}.md", "\n".join(head)


def to_a2a(card, url=""):
    """A2A v1.0 Agent Card 꼴(주소는 아직 없으면 빈 칸)"""
    return {"name": card["제목"] or card["이름"], "description": card["설명"], "version": card["판"],
            "supportedInterfaces": [{"url": url or card["그 밖"].get("주소", ""), "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
            "capabilities": {"streaming": False, "pushNotifications": False},
            "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
            "skills": [{"id": card["이름"], "name": card["제목"] or card["이름"], "description": card["설명"], "tags": card["갈래"] or ["AX"]}]}


class Snaps:
    """계획 사진"""

    def __init__(self, store):
        self.store = store
        self.dir = store.dir / "아카이브" / "계획"
        self.bin = store.dir / "아카이브" / "휴지통"

    def _path(self, key):
        if not re.match(r"^[\w가-힣.-]+$", str(key)) or ".." in str(key):
            raise Wrong("사진 이름이 틀렸다")
        path = self.dir / f"{key}.json"
        if not path.exists():
            raise Wrong(f"계획 사진 '{key}'가 없다")
        return path

    def save(self, name, note="", who="", auto=False):
        data = self.store.data()
        safe = re.sub(r"[^\w가-힣-]+", "_", str(name or "").strip())[:40].strip("_") or "이름없음"
        stem = f"{datetime.datetime.now():%Y%m%d-%H%M%S}_{safe}"
        count = {k: len(model.rows(data, k)) for k in ("갖출 것", "이을 곳", "마일스톤", "작업", "정할 것", "이번 2주", "더한 것")}
        count["연결"] = len(model.edges(data))
        with self.store.locked():
            key, n = stem, 1
            while (self.dir / f"{key}.json").exists():               # 같은 초에 같은 이름으로 또 찍어도 앞의 것을 덮어쓰지 않는다
                n += 1
                key = f"{stem}-{n}"
            snap = {"열쇠": key, "이름": str(name or "").strip() or safe, "메모": str(note or "")[:400], "때": st.stamp(), "누가": str(who or "")[:60],
                    "자동": bool(auto), "기록 순번": self.store.last_seq(), "수": count, "자료": data}
            st.write_text(self.dir / f"{key}.json", json.dumps(snap, ensure_ascii=False))
        return {k: v for k, v in snap.items() if k != "자료"}

    def list(self):
        out = []
        if self.dir.is_dir():
            for path in sorted(self.dir.glob("*.json"), reverse=True):
                snap = st.read_json(path, None)
                if isinstance(snap, dict) and isinstance(snap.get("자료"), dict):
                    out.append({k: v for k, v in snap.items() if k != "자료"})
        return out

    def get(self, key):
        return st.read_json(self._path(key), {})

    def compare(self, key):
        """그 사진에서 지금까지 바뀐 것"""
        changes, _rows = st.diff(self.get(key)["자료"], self.store.data())
        return changes

    def load(self, key, who=""):
        """그 사진으로 되돌린다. 먼저 지금 것을 자동 저장한다."""
        snap = self.get(key)
        with self.store.locked():
            kept = self.save(f"불러오기 전({snap.get('이름', key)})", "불러오기 전에 자동으로 저장함", who, auto=True)
            out = self.store.apply([{"일": "통째", "자료": snap["자료"]}], who, "아카이브", f"계획 사진 '{snap.get('이름', key)}'({str(snap.get('때') or '')[:16].replace('T', ' ')})을 불러옴")
        return {"불러온 것": snap.get("이름", key), "자동 저장": kept["열쇠"], "바뀐 것": out["바뀐 것"], "묶음": out["묶음"]}

    def remove(self, key):
        path = self._path(key)
        self.bin.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(self.bin / path.name))
        return {"열쇠": key, "옮긴 곳": "휴지통"}


def _card(name, title, kind, real, stage, text, where, call="", tracks=(), grade="사내 일반", uses=(), tools=(), memo="", gate="", links=(), extra=None):
    return {"이름": name, "제목": title, "종류": kind, "상태": stage, "실제": real, "설명": text, "갈래": list(tracks), "맡은 이": "AX", "자료 등급": grade,
            "쓰는 것": list(uses), "부르는 법": call, "사람이 승인할 곳": gate, "있는 곳": where, "메모": memo, "도구 목록": list(tools), "이은 줄": list(links),
            "그 밖": dict(extra or {})}


def _ours(field, first="1 먼저"):
    return {"층": "5 우리 것", "분야": field, "쓸 차례": first}


def _tools(text):
    return tuple({"이름": a.strip(), "설명": b.strip()} for a, b in (line.split("—", 1) for line in text.strip().splitlines()))


SEED = (
    _card("rfq-loop", "RFQ 한 건을 판정까지 보내는 뼈대", "프로그램", "있음", "만드는 중",
          "RFQ 한 건을 요구 카드 → 가상설계 → 가상검정 → 판정까지 한 바퀴 보내는 세 갈래 관통 뼈대. 합성 자료와 간이식으로 돈다.",
          "rfq_loop/", "rfq_loop 폴더에서: python -X utf8 -m unittest discover -s tests -t .", ("가상설계", "가상검정", "MBSE"),
          uses=("ansys-aedt-mcp", "maxwell-harness"), links=("환경-1", "환경-2", "선-7", "선-9", "선-13"), extra=_ours("잇기·훑기"),
          memo="실제 라이다 엔진과 Ansys 는 아직 이어지지 않았다 — 공식 전자기 MCP와 예시 하네스는 '쓸 자리'만 있다. 고객 RFQ·도면은 반출 금지 자료라 합성 자료만 쓴다."),
    _card("maxwell-harness", "예시 하네스(로컬 모델로 Maxwell 기본 설정)", "프로그램", "있음", "만드는 중",
          "로컬 모델이 Maxwell 해석의 기본 설정을 채우는 예시 프로젝트. 채운 설정을 뼈대가 받아 푸는 쪽으로 잇는다.",
          "(이 저장소에 없는 폴더)", "", ("가상설계",), grade="사내 기밀",
          uses=("pyaedt",), links=("환경-5", "선-9", "작업-6"), extra=_ours("전자기"),
          memo="pyaedt 0.24.1 기준이다 — 지금 공식 판(1.12.0)으로 옮길 때 걸리는 곳은 R1 노트 9절. 이 PC에는 AEDT가 없어 실제 적용은 해석 PC에서 본다."),
    _card("prep-board", "준비 현황판 생성기", "프로그램", "있음", "쓰는 중",
          "준비_자료.json 을 읽어 준비 현황판(HTML)과 역할별 요청서 초안을 만든다. 자료 검사 규칙도 여기에 있다.",
          "_plan/tracks3/prep/build_prep.py", "_plan/tracks3/prep 에서: python -X utf8 build_prep.py", ("함께",), extra=_ours("결과·공통")),
    _card("kickoff-doc", "세 갈래 착수 설계 문서 생성기", "프로그램", "있음", "쓰는 중",
          "세 갈래(가상설계·가상검정·MBSE) 확정 설계를 한 문서(HTML)로 만든다.", "_plan/tracks3/build_doc.py",
          "_plan/tracks3 에서: python -X utf8 build_doc.py", ("함께",), extra=_ours("결과·공통", "2 다음")),
    _card("planboard-mcp", "계획 작업판 MCP", "도구", "있음", "쓰는 중",
          "코딩 에이전트가 계획의 바뀐 것을 읽고, 영향 범위를 보고, 제안을 보내고, 설계 카드를 저장·불러오는 길. 자료를 바로 고치지는 못한다(제안만).",
          "planboard/mcp_server.py", "python -X utf8 -m planboard mcp", ("함께",), uses=("prep-board",), extra=dict(_ours("결과·공통"), 전송="stdio"),
          tools=_tools("""
plan_overview — 계획 한눈에(수 · 급한 것 · 막힌 것)
plan_changes — 지난번 본 뒤로 바뀐 것
plan_find — 이름이나 글로 줄 찾기
plan_item — 줄 하나의 내용 · 연결 · 내력
plan_impact — 그 줄을 고치면 닿는 곳
plan_suggestions — 열린 제안 보기
plan_try — 고침을 해 보기만(자료는 그대로)
plan_suggest — 제안 보내기(받아들이는 것은 사람)
plan_read_text — 글을 고침 초안으로 읽기
plan_notes — 풀 것 보기
plan_note_done — 풀 것 닫기
plan_snapshot — 계획 사진 목록 · 저장 · 견주기
archive_list — 설계 카드 목록
archive_get — 설계 카드 읽기
archive_save — 설계 카드 저장(새 판)
agent_log — agent 사이에 주고받은 일 적기
agent_activity — 활동 기록 보기
plan_handoff — 코딩 세션에 넘길 글
"""),
          gate="제안을 받아들일지는 화면에서 사람이 정한다"),
    _card("axboard-mcp", "AXBoard 컨트롤 타워 MCP", "도구", "있음", "쓰는 중",
          "AXBoard(AX 과제 관제 프로그램)를 MCP 로 여는 길. 과제·Agent 원장 검색과 실행·연결·기록이 컨트롤 타워를 거친다.",
          "axboard/mcp_server.py", "python -m axboard mcp (AXBoard 가 켜져 있을 때)", ("함께",), links=("선-15",), extra=dict(_ours("결과·공통", "2 다음"), 전송="stdio"),
          memo="작업판은 AXBoard 코드와 DB를 건드리지 않는다. 끝난 결과만 사람이 옮긴다."),
)


def seed_cards():
    """처음 넣어 둘 카드: 위의 SEED + seed/ 폴더의 자료 파일({"기본": {...}, "카드": [...]})"""
    out = [dict(card) for card in SEED]
    folder = paths.HERE / "seed"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        doc = st.read_json(path, None)
        if not isinstance(doc, dict):
            continue
        base = doc.get("기본") if isinstance(doc.get("기본"), dict) else {}
        for card in doc.get("카드") or []:
            if isinstance(card, dict):
                out.append({**base, **card, "그 밖": {**(base.get("그 밖") or {}), **(card.get("그 밖") or {})}})
    return out

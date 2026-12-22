# -*- coding: utf-8 -*-
"""계획 자료를 읽고, 고치고, 바뀐 것을 적는다.

· 자료는 준비_자료.json 하나다. 화면·글·음성·코딩 에이전트(MCP)가 고치는 길은 모두 여기 apply() 를 지난다.
· 고친 뒤에는 준비 현황판의 검사를 그대로 돌린다. 틀리면 아무것도 쓰지 않는다.
· 파일을 직접 고친 것(손으로, 또는 코딩 에이전트가)도 다음에 읽을 때 알아채서 기록에 남긴다.
· 기록 한 줄 = 한 번에 바뀐 묶음. 묶음마다 되돌릴 수 있다(그 뒤에 또 바뀐 줄은 건너뛴다).
"""
import contextlib
import copy
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import secrets
import threading
import time

from . import jsonfmt, model, paths
from .model import Wrong

TOP = ("문서", "담당", "자리", "갖출 것", "이을 것", "마일스톤", "작업", "이번 2주", "정할 것")
PEOPLE_KEYS = ("누가", "누구에게", "챙길 사람")
PUBLIC = ("고침", "더함", "지움", "이음", "끊음", "열쇠 바꿈")      # 화면·글·음성·에이전트가 시킬 수 있는 일
ODD = (KeyError, TypeError, AttributeError, ValueError, IndexError)
ORDER = ("더함", "지움", "고침", "이음", "끊음")
_prep = None


def prep():
    """준비 현황판 생성기(검사·경고·현황판·요청서). 그 폴더가 없으면 None"""
    global _prep
    if _prep is None:
        path = paths.PREP / "build_prep.py"
        if path.exists():
            spec = importlib.util.spec_from_file_location("planboard_build_prep", path)
            _prep = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_prep)
        else:
            _prep = False
    return _prep or None


def today():
    text = os.environ.get("PLANBOARD_TODAY") or os.environ.get("PREP_TODAY")
    return model.day(text)[0] if text else datetime.date.today()


def stamp():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def check(data):
    """준비 현황판의 검사 + 작업판이 더한 것의 검사. 틀리면 Wrong(고칠 곳을 모두 적은 글)"""
    if not isinstance(data, dict):
        raise Wrong("자료의 맨 위는 묶음({ })이어야 한다")
    mod = prep()
    if mod:
        try:
            mod.check(data)
        except mod.Wrong as e:
            raise Wrong(str(e))
    else:
        lost = [k for k in TOP if k not in data]
        if lost:
            raise Wrong("\n".join(f"맨 위에 '{k}' 묶음이 없다" for k in lost))
    model.extra_check(data)


class Lock:
    """프로그램끼리도 서로 기다리는 잠금(잠금 파일). 30초 넘게 남은 잠금은 죽은 것으로 보고 치운다."""

    def __init__(self, path, wait=10.0, stale=30.0):
        self.path, self.wait, self.stale = str(path), wait, stale

    def __enter__(self):
        end = time.monotonic() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except (FileExistsError, PermissionError):
                with contextlib.suppress(OSError):
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.unlink(self.path)
                        continue
                if time.monotonic() > end:
                    raise Wrong("다른 곳에서 자료를 쓰는 중이다. 잠시 뒤 다시 한다")
                time.sleep(0.05)

    def __exit__(self, *_):
        with contextlib.suppress(OSError):
            os.unlink(self.path)


def write_text(path, text):
    """다 쓴 뒤에 이름을 바꿔 넣는다(쓰다 멈춰도 원래 파일이 남는다)."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".쓰는중")
    tmp.write_bytes(text.encode("utf-8"))
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.1)
    with contextlib.suppress(OSError):
        tmp.unlink()
    raise Wrong(f"{path.name} 을 쓰지 못했다. 다른 프로그램에서 열려 있으면 닫고 다시 한다")


def read_json(path, default):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- 낱값 다듬기
def clean(kind, key, value):
    spec = next((f for f in model.KINDS[kind]["칸"] if f["열쇠"] == key), None)
    shape = spec["꼴"] if spec else None
    if isinstance(value, str):
        value = value.strip()
    if value is None:
        value = ""
    if shape == "여럿":
        return [str(v).strip() for v in model.many(value) if str(v).strip()]
    if shape == "담당":
        names = [str(v).strip() for v in model.many(value) if str(v).strip()]
        return names[0] if len(names) == 1 else names or ""
    if shape == "수":
        if value == "":
            return ""
        try:
            if isinstance(value, bool):
                raise ValueError
            num = float(value)
        except (TypeError, ValueError):
            raise Wrong(f"'{key}'는 숫자로 적는다")
        return int(num) if num.is_integer() else num
    if shape in ("날", "달"):
        if value == "":
            return ""
        model.day(value, key)
        if shape == "달" and len(str(value).split("-")) != 2:
            raise Wrong(f"'{key}'는 달만 2027-01 꼴로 적는다")
        return str(value)
    if shape == "표":
        if not isinstance(value, list) or any(not isinstance(v, dict) for v in value):
            raise Wrong(f"'{key}'는 줄의 목록이어야 한다")
        return value
    if isinstance(value, dict) or (isinstance(value, list) and any(isinstance(v, (dict, list)) for v in value)):
        raise Wrong(f"'{key}'에는 글·숫자·낱값 목록만 넣는다")
    return value


def box(data, kind):
    """그 종류의 줄이 들어 있는 목록"""
    if kind == "이을 곳":
        return data["이을 것"]["선"]
    if kind == "칸":
        return data["이을 것"]["칸"]
    return data.setdefault(model.KINDS[kind]["줄"], [])


def uses_of(data, key):
    """담당 줄임말을 쓰는 곳: [(번호, 종류, 칸)]"""
    out = []
    if data["문서"].get("보내는 쪽") == key:
        out.append(("문서", "문서", "보내는 쪽"))
    for no, (kind, row) in model.index(data).items():
        if kind in ("문서", "담당"):
            continue
        for k in PEOPLE_KEYS:
            if key in model.many(row.get(k)):
                out.append((no, kind, k))
    return out


def swap_person(data, old, new):
    if data["문서"].get("보내는 쪽") == old:
        data["문서"]["보내는 쪽"] = new
    for _no, (kind, row) in model.index(data).items():
        if kind in ("문서", "담당"):
            continue
        for k in PEOPLE_KEYS:
            v = row.get(k)
            if isinstance(v, str) and v == old:
                row[k] = new
            elif isinstance(v, list) and old in v:
                seen = []
                for x in (new if x == old else x for x in v):
                    if x not in seen:
                        seen.append(x)
                row[k] = seen[0] if len(seen) == 1 else seen


# ---------------------------------------------------------------- 고치는 일 하나씩
def do(data, op, made):
    """자료(data)에 일 하나를 한다. made = 이번 묶음에서 새로 만든 번호들('@1' 로 가리킨다)"""
    if not isinstance(op, dict):
        raise Wrong("고칠 일은 묶음({ })으로 적는다")

    def ref(x):
        x = str(x or "").strip()
        if x.startswith("@") and x[1:].isdigit():
            n = int(x[1:])
            if not 1 <= n <= len(made):
                raise Wrong(f"'{x}'가 가리키는 새 줄이 없다")
            return made[n - 1]
        return x

    def find(no):
        idx = model.index(data)
        if no not in idx:
            raise Wrong(f"번호 '{no}'가 자료에 없다")
        return idx[no]

    what = op.get("일")
    if what == "고침":
        no = ref(op.get("번호"))
        kind, row = find(no)
        values = op.get("칸")
        if not isinstance(values, dict) or not values:
            raise Wrong("고칠 칸이 없다")
        order = model.KINDS[kind]["차례"]
        for key, value in values.items():
            if key == "번호" or (kind == "이음" and key in ("앞", "뒤")):
                raise Wrong(f"'{key}'는 바꾸지 않는다(지우고 새로 만든다)")
            if key in model.LINK_KEYS:
                raise Wrong("연결은 '이음'·'끊음'으로 고친다")
            value = clean(kind, key, value)
            if value in ("", []) and key not in order and kind != "문서":
                row.pop(key, None)
            else:
                row[key] = value
        if kind == "갖출 것" and row.get("상태") == "진행 중" and not row.get("시작한 날"):
            row["시작한 날"] = model.iso(today())           # 진행 중 = 요청했거나 만들기 시작함
        return no
    if what == "더함":
        kind = op.get("종류")
        values = dict(op.get("칸") or {})
        if kind == "이음":
            return do(data, {"일": "이음", "앞": values.get("앞"), "뒤": values.get("뒤"), "뜻": values.get("뜻") or "관련",
                             "메모": values.get("메모")}, made)
        if kind not in model.KINDS or kind == "문서":
            raise Wrong(f"'{kind}'는 더할 수 없는 종류다")
        if kind == "담당":
            key = str(op.get("열쇠") or values.pop("열쇠", "") or "").strip()
            if not key or "/" in key:
                raise Wrong("담당의 줄임말(예: 구매)을 적는다. '/'는 쓰지 않는다")
            if key in data["담당"]:
                raise Wrong(f"담당 '{key}'가 이미 있다")
            data["담당"][key] = {k: clean(kind, k, values.get(k, "")) for k in ("역할", "이름", "소속", "하는 일")}
            made.append("담당/" + key)
            return made[-1]
        for f in model.KINDS[kind]["칸"]:
            k = f["열쇠"]
            if k in values:
                values[k] = clean(kind, k, values[k])
            if not f["꼭"] or values.get(k) not in ("", None, []):
                continue
            if kind == "칸" and k in ("열", "행"):
                continue
            if f["꼴"] in ("글", "긴글"):
                values[k] = model.BLANK if k != "종류" else "메모"
            elif k == "상태":
                values[k] = "미정" if kind == "정할 것" else "시작 전"
            elif k == "갈래":
                values[k] = ["함께"] if f["꼴"] == "여럿" else "함께"
            elif k == "종류":
                values[k] = "점검"
            else:
                raise Wrong(f"{kind}: '{f['이름']}' 칸을 채워야 더할 수 있다")
        if kind == "칸" and (values.get("열") in ("", None) or values.get("행") in ("", None)):
            taken = {(r.get("열"), r.get("행")) for r in data["이을 것"]["칸"]}
            col = max((c for c, _ in taken if isinstance(c, int)), default=0) if values.get("열") in ("", None) else values["열"]
            line = next(n for n in range(100) if (col, n) not in taken)
            values["열"], values["행"] = col, line if values.get("행") in ("", None) else values["행"]
        no = str(op.get("번호") or "").strip() or model.next_id(data, model.head_of(kind, values))
        if no in model.index(data):
            raise Wrong(f"번호 '{no}'가 이미 있다")
        rows, row = box(data, kind), model.new_row(kind, values, no)
        at = len(rows)
        if kind == "갖출 것":
            same = [i for i, r in enumerate(rows) if r.get("묶음") == row.get("묶음")]
            at = same[-1] + 1 if same else at
        rows.insert(at, row)
        made.append(no)
        return no
    if what == "지움":
        no = ref(op.get("번호"))
        kind, row = find(no)
        if kind == "문서":
            raise Wrong("문서 줄은 지우지 않는다")
        if kind == "담당":
            key = no.split("/", 1)[1]
            used, other = uses_of(data, key), op.get("대신")
            if used and not other:
                where = ", ".join(f"{n}({k})" for n, _kind, k in used[:6]) + (" …" if len(used) > 6 else "")
                raise Wrong(f"담당 '{key}'를 {len(used)}곳에서 쓰고 있다: {where}. 대신 맡을 담당을 고르거나 먼저 그 줄들을 바꾼다")
            if used:
                if other not in data["담당"] or other == key:
                    raise Wrong(f"대신 맡을 담당 '{other}'가 없다")
                swap_person(data, key, other)
            del data["담당"][key]
        else:
            if kind == "칸":
                touching = [r for r in data["이을 것"]["선"] if no in (r.get("앞"), r.get("뒤"))]
                if touching and not op.get("함께"):
                    raise Wrong(f"선 {len(touching)}개가 이 상자에 닿아 있다: {', '.join(r['번호'] for r in touching)}. 그 선도 함께 지우거나 먼저 다른 상자로 옮긴다")
                for r in touching:
                    do(data, {"일": "지움", "번호": r["번호"]}, made)
            box(data, kind)[:] = [r for r in box(data, kind) if r is not row]
        for _n, (_k, other) in model.index(data).items():            # 이 번호를 가리키던 연결도 함께 끊는다
            for k in model.LINK_KEYS:
                if isinstance(other.get(k), list) and no in other[k]:
                    other[k] = [x for x in other[k] if x != no]
        if data.get("이음"):
            data["이음"] = [e for e in data["이음"] if no not in (e.get("앞"), e.get("뒤"))]
        return no
    if what in ("이음", "끊음"):
        if what == "끊음" and op.get("번호"):
            no = ref(op["번호"])
            kind, _row = find(no)
            if kind != "이음":
                raise Wrong(f"'{no}'는 자유 이음의 번호가 아니다")
            data["이음"] = [e for e in data["이음"] if e.get("번호") != no]
            return no
        a, b = ref(op.get("앞")), ref(op.get("뒤"))
        (ka, ra), (kb, rb) = find(a), find(b)
        if a == b:
            raise Wrong("자기 자신과는 잇지 않는다")
        if "문서" in (ka, kb) or "이음" in (ka, kb):
            raise Wrong("문서 줄·이음 줄은 이을 수 없다")
        mean = str(op.get("뜻") or "").strip()
        where = op.get("어디") or ("이음" if mean else model.slot(ka, kb))
        if where in model.LINK_KEYS and model.slot(ka, kb) != where:
            raise Wrong(f"{ka} → {kb} 는 '{where}' 자리에 적을 수 없다")
        if what == "이음":
            if where == "필요":
                if a not in rb.setdefault("필요", []):
                    rb["필요"].append(a)
            elif where == "딸린 것":
                if b not in ra.setdefault("딸린 것", []):
                    ra["딸린 것"].append(b)
            else:
                mean = mean or "관련"
                rows = data.setdefault("이음", [])
                if not any(e.get("앞") == a and e.get("뒤") == b and (e.get("뜻") or "") == mean for e in rows):
                    rows.append({"번호": model.next_id(data, "이음"), "앞": a, "뒤": b, "뜻": mean, "메모": str(op.get("메모") or "").strip()})
            return f"{a}→{b}"
        cut = 0
        for x, y, kx, rx, ry in ((a, b, ka, ra, rb),) + (((b, a, kb, rb, ra),) if op.get("양쪽") else ()):
            if op.get("어디") in (None, "필요") and x in (ry.get("필요") or []) and not mean:
                ry["필요"] = [n for n in ry["필요"] if n != x]
                cut += 1
            if op.get("어디") in (None, "딸린 것") and kx == "정할 것" and y in (rx.get("딸린 것") or []) and not mean:
                rx["딸린 것"] = [n for n in rx["딸린 것"] if n != y]
                cut += 1
            if op.get("어디") in (None, "이음"):
                keep = [e for e in data.get("이음") or [] if not (e.get("앞") == x and e.get("뒤") == y and (not mean or e.get("뜻") == mean))]
                cut += len(data.get("이음") or []) - len(keep)
                if "이음" in data:
                    data["이음"] = keep
        if not cut:
            raise Wrong(f"'{a}'와 '{b}'는 이어져 있지 않다")
        return f"{a}→{b}"
    if what == "열쇠 바꿈":
        no, new = ref(op.get("번호")), str(op.get("새 열쇠") or "").strip()
        kind, _row = find(no)
        if kind != "담당" or not new or "/" in new:
            raise Wrong("담당의 줄임말만 바꾼다. 새 줄임말에 '/'는 쓰지 않는다")
        old = no.split("/", 1)[1]
        if new != old and new in data["담당"]:
            raise Wrong(f"담당 '{new}'가 이미 있다")
        data["담당"] = {(new if k == old else k): v for k, v in data["담당"].items()}
        swap_person(data, old, new)
        return "담당/" + new
    if what == "통째":
        if not isinstance(op.get("자료"), dict):
            raise Wrong("통째로 바꿀 자료가 없다")
        new = copy.deepcopy(op["자료"])
        data.clear()
        data.update(new)
        return "통째"
    raise Wrong(f"'{what}'은(는) 모르는 일이다(고침·더함·지움·이음·끊음 가운데 하나)")


def public(ops):
    """밖에서 시킨 일 목록을 살핀다(통째로 바꾸기·되돌리기는 따로 난 길로만)."""
    ops = [ops] if isinstance(ops, dict) else ops
    if not isinstance(ops, list) or not ops:
        raise Wrong("할 일이 없다")
    for op in ops:
        if not isinstance(op, dict) or op.get("일") not in PUBLIC:
            raise Wrong(f"할 수 있는 일은 {' · '.join(PUBLIC)} 이다")
    return ops


# ---------------------------------------------------------------- 바뀐 것 견주기
def diff(old, new):
    """번호로 맞대어 바뀐 것을 낸다 → (사람이 읽는 목록, 되돌릴 때 쓰는 줄 목록)"""
    io, inew = model.index(old), model.index(new)
    places = {}
    for data in (old, new):
        for kind in model.KINDS:
            if kind in ("문서", "담당"):
                continue
            for i, row in enumerate(model.rows(data, kind)):
                places.setdefault((id(data), row.get("번호")), i)
        for i, key in enumerate(data.get("담당") or {}):
            places[(id(data), "담당/" + key)] = i
    changes, rows = [], []

    def name(no):
        for idx in (inew, io):
            if no in idx:
                return model.name_of(*idx[no]) or no
        return no

    def link(what, a, b, where, mean=""):
        rec = {"무엇": what, "앞": a, "뒤": b, "어디": where, "앞 이름": name(a), "뒤 이름": name(b)}
        if mean:
            rec["뜻"] = mean
        changes.append(rec)

    for no in list(io) + [n for n in inew if n not in io]:
        a, b = io.get(no), inew.get(no)
        if a and b and a[1] == b[1]:
            continue
        kind = (b or a)[0]
        ra, rb = (a[1] if a else None), (b[1] if b else None)
        rows.append({"번호": no, "종류": kind, "앞줄": copy.deepcopy(ra), "뒤줄": copy.deepcopy(rb),
                     "자리": places.get((id(new) if rb is not None else id(old), no), 0)})
        if kind == "이음":
            if ra is None or rb is None:
                r = rb or ra
                link("이음" if rb else "끊음", r.get("앞"), r.get("뒤"), "이음", r.get("뜻") or "")
                continue
        head = {"번호": no, "종류": kind, "이름": model.name_of(kind, rb or ra) or no}
        if ra is None or rb is None:
            changes.append({"무엇": "더함" if rb else "지움", **head})
        for key in list(ra or {}) + [k for k in (rb or {}) if k not in (ra or {})]:
            x, y = (ra or {}).get(key), (rb or {}).get(key)
            if x == y or key == "번호":
                continue
            if key in model.LINK_KEYS:
                if rb is None:
                    continue
                for n in [n for n in y or [] if n not in (x or [])]:
                    link("이음", *((n, no) if key == "필요" else (no, n)), key)
                for n in [n for n in x or [] if n not in (y or [])]:
                    link("끊음", *((n, no) if key == "필요" else (no, n)), key)
            elif ra is not None and rb is not None:
                changes.append({"무엇": "고침", **head, "칸": key, "앞": x, "뒤": y})
    changes.sort(key=lambda c: ORDER.index(c["무엇"]))               # 더한 것·지운 것을 먼저, 연결은 그 뒤에 읽히게
    return changes, rows


SPARE = ("이음", "더한 것")                          # 원본 파일에 없다가 작업판이 처음 쓸 때 만드는 목록


def restore(data, rows, skipped):
    """줄들을 바뀌기 전('앞줄')으로 되돌린다. 지금 줄이 그때의 '뒤줄'과 다르면 건너뛴다.
    지워졌던 줄을 다시 넣는 일은 맨 나중에, 예전 자리가 앞선 것부터 한다(뒤의 것을 먼저 넣으면 차례가 뒤바뀐다)."""
    back = []
    for rec in reversed(rows):
        no, kind, before, after = rec["번호"], rec["종류"], rec["앞줄"], rec["뒤줄"]
        now = model.index(data).get(no)
        if (now[1] if now else None) != after:
            skipped.append(no)
            continue
        if kind == "문서":
            data["문서"] = copy.deepcopy(before)
        elif after is None and before is not None:
            back.append(rec)
        elif kind == "담당":
            key, items = no.split("/", 1)[1], [(k, v) for k, v in data["담당"].items() if "담당/" + k != no]
            if before is not None:
                items.insert(min(rec.get("자리", len(items)), len(items)), (key, copy.deepcopy(before)))
            data["담당"] = dict(items)
        else:
            rows_ = box(data, kind)
            at = next((i for i, r in enumerate(rows_) if r.get("번호") == no), None)
            if before is None:
                del rows_[at]
            elif at is None:
                rows_.insert(min(rec.get("자리", len(rows_)), len(rows_)), copy.deepcopy(before))
            else:
                rows_[at] = copy.deepcopy(before)
    for rec in sorted(back, key=lambda r: r.get("자리", 0)):
        no, kind, before = rec["번호"], rec["종류"], copy.deepcopy(rec["앞줄"])
        if kind == "담당":
            items = list(data["담당"].items())
            items.insert(min(rec.get("자리", len(items)), len(items)), (no.split("/", 1)[1], before))
            data["담당"] = dict(items)
        else:
            rows_ = box(data, kind)
            rows_.insert(min(rec.get("자리", len(rows_)), len(rows_)), before)
    return data


def adopt_ids(old, new):
    """파일에 번호가 없는 '이번 2주' 줄에, 같은 할 일을 가진 예전 줄의 번호를 물려준다."""
    spare = {}
    for row in (old or {}).get("이번 2주") or []:
        spare.setdefault(row.get("할 일"), []).append(row.get("번호"))
    taken = {r.get("번호") for r in new.get("이번 2주") or [] if r.get("번호")}
    for i, row in enumerate(new.get("이번 2주") or []):
        if row.get("번호"):
            continue
        same = [n for n in spare.get(row.get("할 일"), []) if n and n not in taken]
        no = same[0] if same else model.next_id(new, "주", taken | {n for v in spare.values() for n in v if n})
        taken.add(no)
        new["이번 2주"][i] = {"번호": no, **row}


# ---------------------------------------------------------------- 저장소
class Store:
    def __init__(self, plan=None, folder=None):
        self.plan = pathlib.Path(plan or paths.plan_path())
        self.dir = pathlib.Path(folder or paths.data_dir())
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "기록.jsonl"
        self.shadow_path = self.dir / "마지막_자료.json"
        self.state_path = self.dir / "상태.json"
        self.seen_path = self.dir / "본 곳.json"
        self.problem = ""                 # 파일이 틀려서 못 읽었으면 그 까닭
        self._mem = threading.RLock()
        self._depth = 0
        self._file = Lock(self.dir / "잠금")
        self._cache = None                # (해시, 자료)

    @contextlib.contextmanager
    def locked(self):
        with self._mem:
            if self._depth == 0:
                self._file.__enter__()
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0:
                    self._file.__exit__()

    # ---- 읽기
    def _sync(self):
        """파일과 맞춘 자료를 낸다. 파일이 직접 고쳐졌으면 바뀐 것을 기록한다."""
        try:
            raw = self.plan.read_bytes()
        except OSError as e:
            raise Wrong(f"계획 자료 파일을 읽지 못했다: {self.plan} ({e.strerror or e})")
        digest = hashlib.sha256(raw).hexdigest()
        if self._cache and self._cache[0] == digest:
            self.problem = ""
            return self._cache[1]
        state = read_json(self.state_path, {})
        shadow = read_json(self.shadow_path, None)
        if shadow is not None and state.get("해시") == digest:
            self._cache, self.problem = (digest, shadow), ""
            return shadow
        try:
            try:
                new = json.loads(raw.decode("utf-8-sig"))
            except UnicodeDecodeError:
                raise Wrong(f"{self.plan.name}: UTF-8 로 저장한다")
            except json.JSONDecodeError as e:
                raise Wrong(f"{self.plan.name} {e.lineno}줄 {e.colno}칸: JSON 문법이 틀렸다({e.msg}). 그 줄과 바로 윗줄의 쉼표·따옴표·괄호를 본다")
            try:
                check(new)
                adopt_ids(shadow, new)
            except ODD as e:
                raise Wrong(f"{self.plan.name}: 자료의 꼴이 틀렸다({type(e).__name__}: {e})")
        except Wrong as e:
            if shadow is None:
                raise
            self.problem = str(e)          # 틀린 파일은 덮어쓰지 않고, 마지막으로 맞았던 자료를 보여 준다
            return shadow
        self.problem = ""
        if shadow is not None:
            changes, rows = diff(shadow, new)
            if changes:
                self._log({"누가": "파일을 직접 고침", "어디서": "파일", "까닭": "", "바뀐 것": changes, "줄": rows})
        else:
            self._log({"누가": "작업판", "어디서": "파일", "까닭": "작업판이 이 자료를 처음 읽음", "바뀐 것": [], "줄": []})
        self._remember(digest, new)
        return new

    def _remember(self, digest, data):
        write_text(self.shadow_path, json.dumps(data, ensure_ascii=False))
        write_text(self.state_path, json.dumps({"해시": digest, "때": stamp()}, ensure_ascii=False))
        self._cache = (digest, data)

    def data(self):
        """지금 자료(고쳐도 되는 사본)"""
        with self.locked():
            return copy.deepcopy(self._sync())

    # ---- 쓰기
    def apply(self, ops, who="", via="화면", why="", undo_of=None, dry=False):
        """일 여러 개를 한 묶음으로 한다. 하나라도 틀리면 아무것도 쓰지 않는다. dry=True 면 해 보기만 한다."""
        if isinstance(ops, dict):
            ops = [ops]
        if not isinstance(ops, list) or not ops:
            raise Wrong("할 일이 없다")
        with self.locked():
            old = self._sync()
            if self.problem:
                raise Wrong("자료 파일이 틀려 있어 고칠 수 없다(파일을 먼저 바로잡는다):\n" + self.problem)
            new, made, skipped = copy.deepcopy(old), [], []
            for i, op in enumerate(ops, 1):
                try:
                    if isinstance(op, dict) and op.get("일") == "되돌림":
                        restore(new, op.get("줄") or [], skipped)
                    else:
                        do(new, op, made)
                except Wrong as e:
                    raise Wrong(f"{i}번째 일: {e}" if len(ops) > 1 else str(e))
                except ODD as e:
                    raise Wrong(f"{i}번째 일을 읽지 못했다({type(e).__name__}: {e})")
            for key in SPARE:                                    # 처음 쓸 때 생기는 목록 — 비면 없는 것과 같으니 파일에 남기지 않는다
                if new.get(key) == []:
                    del new[key]
            try:
                check(new)
            except ODD as e:
                raise Wrong(f"고친 뒤 자료의 꼴이 틀렸다({type(e).__name__}: {e})")
            changes, rows = diff(old, new)
            out = {"바뀐 것": changes, "새 번호": made, "건너뜀": skipped, "묶음": None}
            if dry or not changes:
                return out
            text = jsonfmt.dumps(new)
            write_text(self.plan, text)
            self._remember(hashlib.sha256(text.encode("utf-8")).hexdigest(), new)
            rec = {"누가": str(who or "이름 없음")[:60], "어디서": via, "까닭": str(why or "")[:400], "바뀐 것": changes, "줄": rows}
            if undo_of:
                rec["되돌린 묶음"] = undo_of
            out["묶음"] = self._log(rec)["묶음"]
            return out

    def undo(self, batch, who=""):
        with self.locked():
            rec = next((r for r in self.log() if r.get("묶음") == batch), None)
            if rec is None:
                raise Wrong(f"묶음 '{batch}'가 기록에 없다")
            if not rec.get("줄"):
                raise Wrong("이 묶음에는 되돌릴 것이 없다")
            out = self.apply([{"일": "되돌림", "줄": rec["줄"]}], who, "되돌림", f"{str(rec.get('때', ''))[:16].replace('T', ' ')} {rec.get('누가', '')}의 바뀜을 되돌림", undo_of=batch)
            if not out["바뀐 것"]:
                raise Wrong("그 뒤에 다시 바뀌어서 되돌릴 것이 없다")
            return out

    # ---- 기록
    def _log(self, rec):
        last = 0
        for row in self.log():
            last = max(last, row.get("순번", 0))
        now = datetime.datetime.now()
        rec = {"순번": last + 1, "묶음": f"b-{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}", "때": stamp(), **rec}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def log(self):
        """기록 전체(오래된 것부터). 깨진 줄은 건너뛴다."""
        out = []
        try:
            with open(self.log_path, encoding="utf-8") as f:
                for line in f:
                    with contextlib.suppress(ValueError):
                        row = json.loads(line)
                        if isinstance(row, dict):
                            out.append(row)
        except OSError:
            pass
        return out

    def changes(self, since=None, limit=None, rows=False):
        """since(순번, 또는 2026-12-22·2026-12-22T09:00 같은 때) 뒤의 묶음들. 새 것부터."""
        with self.locked():
            self._sync()
            recs = self.log()
        undone = {r.get("되돌린 묶음") for r in recs if r.get("되돌린 묶음")}
        if isinstance(since, str) and since.strip().isdigit():
            since = int(since)
        out = []
        for r in recs:
            if isinstance(since, int) and r.get("순번", 0) <= since:
                continue
            if isinstance(since, str) and since and str(r.get("때", "")) < since:
                continue
            if not r.get("바뀐 것"):
                continue
            item = {k: v for k, v in r.items() if rows or k != "줄"}
            item["되돌려짐"] = r.get("묶음") in undone
            out.append(item)
        out.reverse()
        return out[:limit] if limit else out

    def last_seq(self):
        return max((r.get("순번", 0) for r in self.log()), default=0)

    def seen(self, reader):
        return int(read_json(self.seen_path, {}).get(str(reader), 0) or 0)

    def mark_seen(self, reader, upto=None):
        with self.locked():
            marks = read_json(self.seen_path, {})
            marks[str(reader)] = int(upto if upto is not None else self.last_seq())
            write_text(self.seen_path, json.dumps(marks, ensure_ascii=False, indent=1))
            return marks[str(reader)]

    # ---- 현황판·요청서 다시 만들기
    def outputs(self):
        """(현황판 파일, 요청서 폴더). 기본 자료가 아니면 작업판 폴더 안에 만든다(시험·다른 자료가 진짜 문서를 덮지 않게)."""
        mod = prep()
        if mod and self.plan.resolve() == (paths.PREP / "준비_자료.json").resolve():
            return pathlib.Path(mod.OUT), pathlib.Path(mod.ASKS)
        return self.dir / "만든 것" / "준비현황판.html", self.dir / "만든 것" / "요청서"

    def stale(self):
        """현황판이 자료보다 오래됐나(없으면 True)"""
        out, _asks = self.outputs()
        try:
            return out.stat().st_mtime < self.plan.stat().st_mtime
        except OSError:
            return True

    def rebuild(self):
        mod = prep()
        if not mod:
            raise Wrong("준비 현황판 생성기(_plan/tracks3/prep/build_prep.py)가 없어 만들지 못한다")
        with self.locked():
            data = copy.deepcopy(self._sync())
            if self.problem:
                raise Wrong("자료 파일이 틀려 있어 만들 수 없다:\n" + self.problem)
        out, folder = self.outputs()
        out.parent.mkdir(parents=True, exist_ok=True)
        kept = []
        try:
            mod.build(data, today(), out)
            notes = mod.asks(data, today(), folder, kept)
        except mod.Wrong as e:
            raise Wrong(str(e))
        return {"현황판": str(out), "요청서 폴더": str(folder), "요청서": len(notes), "손으로 고쳐 그대로 둔 것": [k.name for k in kept]}

# -*- coding: utf-8 -*-
"""글(또는 받아쓴 말)을 '고칠 일의 초안'으로 읽는다. 규칙으로만 읽고, 밖으로 아무것도 보내지 않는다.
초안은 초안이다 — 화면에서 사람이 보고 '하기'를 눌러야 자료가 바뀐다.
규칙으로 못 읽은 말은 '풀 것'에 넣어 두면 코딩 에이전트가 읽고 제안으로 돌려준다."""
import calendar
import datetime
import json
import re

from . import model

MATCH_KINDS = ("갖출 것", "이을 곳", "마일스톤", "작업", "정할 것", "자리", "이번 2주", "더한 것")
MAIN_DATE = {"갖출 것": "필요한 날", "이을 곳": "목표일", "마일스톤": "날짜", "작업": "끝", "정할 것": "언제까지", "이번 2주": "언제", "더한 것": "날짜"}
WEEK = "월화수목금토일"
ADD_WORDS = (("갖출 것", "갖출 것", None), ("장비", "갖출 것", "장비"), ("이용권", "갖출 것", "이용권"), ("환경", "갖출 것", "프로그램·환경"),
             ("저장소", "갖출 것", "저장소·DB"), ("받을 자료", "갖출 것", "받을 자료"), ("보안", "갖출 것", "보안·승인"), ("승인", "갖출 것", "보안·승인"),
             ("인원", "갖출 것", "사람"), ("작업", "작업", None), ("마일스톤", "마일스톤", "점검"), ("점검", "마일스톤", "점검"), ("마감", "마일스톤", "마감"),
             ("정할 것", "정할 것", None), ("결정", "정할 것", None), ("할 일", "이번 2주", None), ("메모", "더한 것", "메모"),
             ("에이전트", "더한 것", "agent"), ("agent", "더한 것", "agent"), ("도구", "더한 것", "도구"), ("프로그램", "더한 것", "프로그램"))
ADD_VERB = re.compile(r"추가|더해|더하|더함|넣어|넣자|만들어|만들자|새로\s|새\s")
TAIL = re.compile(r"[\s,]*(을|를|도)?\s*(하나\s*)?(추가|더해|더하|더함|넣어|넣자|만들어|만들자)\s*(해\s*줘|해\s*주세요|줘|주세요|하자|해)?[\s.!]*$")
CUT = ("끊", "연결해제", "연결을해제", "떼어", "떼줘", "연결빼", "연결을빼", "연결없애", "연결을없애")
LINK = ("이어", "잇", "연결", "묶어", "있어야", "기다린", "기다려", "다음에", "필요하", "필요해", "필요로")
DELETE = ("지워", "지우", "삭제", "없애", "빼줘", "빼주")
NOT = re.compile(r"(아직|안|못)\s*(받|됐|되|했|하|끝|왔|오|정|이어)|않")
OWNER = re.compile(r"담당|맡|누가|누구에게|에게\s*받|한테|챙길")
FIELDS = ("끝난 모습", "보는 것", "못 미치면", "답이 없으면", "늦으면", "하는 일", "이름", "내용", "메모", "근거", "기준", "지금", "소속", "역할", "왜", "뜻")
STATUS = {
    "갖출 것": (("준비됨", ("준비됨", "준비됐", "준비완료", "받았", "들어왔", "도착", "완료", "끝났", "확보", "설치했", "설치됐")),
              ("진행 중", ("요청했", "요청함", "요청완료", "요청드렸", "요청해놨", "요청해뒀", "요청을했", "요청넣", "신청했", "신청함", "신청완료", "신청을했",
                       "진행중", "시작했", "만드는중", "발주", "주문했", "올렸")),
              ("시작 전", ("시작전",)), ("모름", ("모름", "모르", "확인필요", "확인해야"))),
    "정할 것": (("정함", ("정했", "정함", "결정했", "결정됨", "결정났", "확정", "완료", "끝났")), ("미정", ("미정",)), ("결과 모름", ("결과모름", "모르", "모름"))),
    "이을 곳": (("이어짐", ("이어졌", "이어짐", "연결됐", "연결했", "붙었", "붙였", "완료", "끝났")), ("자리만 있음", ("자리만",)), ("시작 전", ("시작전",))),
}
STATUS["자리"] = STATUS["갖출 것"]
KIND_WORD = (("작업", "작업"), ("마일스톤", "마일스톤"), ("점검", "마일스톤"), ("마감", "마일스톤"), ("결정", "정할 것"), ("정할것", "정할 것"),
             ("자리", "자리"), ("할일", "이번 2주"), ("이을곳", "이을 곳"))          # 이름 옆에 이 말이 붙으면 그 종류를 먼저 고른다
CARRY = re.compile(r"\s*(그것|그거|이것|이거|거기|그\s*줄|같은\s*줄|담당|상태|필요한\s*날|마지막\s*날|날짜|목표일|시작|끝|언제|메모|이름|내용|누가|누구에게)")


COUNT = re.compile(r"(?<![가-힣])(한|두|세|네)\s*(대|개|명|건|곳)(?=\s|[은는이가을를도만의와과,.]|$)")


def digits(text):
    """'한 대' → '1대' (받아쓰기는 세는 말을 글자로 적기도 한다)"""
    return COUNT.sub(lambda m: str("한두세네".index(m.group(1)) + 1) + m.group(2), str(text))


def norm(text):
    return re.sub(r"[\W_]+", "", str(text).lower())


def norm_map(text):
    """(붙여 쓴 글, 글자마다 원래 자리)"""
    chars, where = [], []
    for i, ch in enumerate(str(text).lower()):
        if not re.match(r"[\W_]", ch):
            chars.append(ch)
            where.append(i)
    return "".join(chars), where


def lcs(a, b):
    """a 와 b 가 함께 가진 가장 긴 조각: (길이, a 에서의 자리)"""
    best, at, prev = 0, -1, [0] * (len(b) + 1)
    for i, ca in enumerate(a, 1):
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb and ca != "\x00":
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best, at = cur[j], i - cur[j]
        prev = cur
    return best, at


def picks(text, data, kinds=MATCH_KINDS, limit=3):
    """글에 나온 줄들(나온 차례대로): [{'번호', '종류', '이름', '점수', '자리', '끝', '비슷한 것'}]"""
    idx = model.index(data)
    raw = str(text)
    found, masked = [], list(raw)
    for m in re.finditer(r"담당/[\w]+|[가-힣A-Za-z]+-\d+", raw):
        if m.group(0) in idx:
            kind, row = idx[m.group(0)]
            found.append({"번호": m.group(0), "종류": kind, "이름": model.name_of(kind, row), "점수": 1000, "자리": m.start(), "끝": m.end(), "비슷한 것": []})
            masked[m.start():m.end()] = " " * (m.end() - m.start())
    line, where = norm_map("".join(masked))
    line = list(line)
    pool = [(no, kind, norm(model.name_of(kind, row))) for no, (kind, row) in idx.items() if kind in kinds and no not in {f["번호"] for f in found}]
    while len(found) < limit:
        now, scored = "".join(line), []
        for no, kind, name in pool:
            size = len(name)
            if size < 2 or any(f["번호"] == no for f in found):
                continue
            at = now.find(name)
            whole = at >= 0                                   # 이름이 통째로 나왔다
            got = size if whole else 0
            if at < 0:
                got, at = lcs(now, name)
                if got < 3 or (got < 5 and got * 2 < size):
                    continue
            near_words = (now[at + got:at + got + 4], now[max(0, at - 4):at])
            said = any(k == kind and (near_words[0].startswith(w) or near_words[1].endswith(w)) for w, k in KIND_WORD)
            scored.append((got + (3 if said else 0) + (2 if whole else 0), round(100 * got / size), at, got, no, kind, name))
        if not scored:
            break
        scored.sort(key=lambda s: (-s[0], -s[1]))
        rank, cover, at, got, no, kind, name = scored[0]
        near = [s for s in scored[1:] if (s[0] >= rank - 1 and s[2] < at + got and s[2] + s[3] > at and not (s[2] >= at and s[2] + s[3] <= at + got and s[3] < got))
                or (cover == 100 and name in s[6])][:3]                 # 같은 자리의 말을 두고 겨루는 것만 '비슷한 것'으로 낸다
        found.append({"번호": no, "종류": kind, "이름": model.name_of(kind, idx[no][1]), "점수": cover, "자리": where[at], "끝": where[at + got - 1] + 1,
                      "비슷한 것": [{"번호": s[4], "종류": s[5], "이름": model.name_of(s[5], idx[s[4]][1])} for s in near]})
        line[at:at + got] = "\x00" * got
    return sorted(found, key=lambda f: f["자리"])


def role(text, data):
    """글에 나온 담당(줄임말). 없으면 None"""
    line, best = norm(text), (0, None)
    for key, row in data["담당"].items():
        forms = {norm(key), norm(row.get("역할", "")), norm(re.sub(r"\(.*?\)|담당", "", row.get("역할", ""))), norm(row.get("이름", ""))}
        for form in forms:
            if len(form) >= 2 and form in line and len(form) > best[0]:
                best = (len(form), key)
    return best[1]


# ---------------------------------------------------------------- 날짜
def _ymd(y, m, d):
    try:
        return datetime.date(int(y), int(m), int(d))
    except ValueError:
        return None


def _guess(m, d, now):
    for y in (now.year, now.year + 1):
        got = _ymd(y, m, d)
        if got and got >= now - datetime.timedelta(days=45):
            return got
    return _ymd(now.year + 1, m, d)


def _month(m, now, y=None):
    m = int(m)
    if not 1 <= m <= 12:
        return None
    y = int(y) if y else (now.year if m >= now.month - 1 else now.year + 1)
    return f"{y:04d}-{m:02d}"


def _weekday(now, name, weeks=None):
    want = WEEK.index(name)
    monday = now - datetime.timedelta(days=now.weekday())
    if weeks is None:                                   # 다가오는 그 요일(오늘은 빼고)
        ahead = (want - now.weekday()) % 7 or 7
        return now + datetime.timedelta(days=ahead)
    return monday + datetime.timedelta(days=7 * weeks + want)


def dates(text, now):
    """글 속의 날짜들: [(값('2027-01-15' 또는 달만 '2027-01'), 시작, 끝, 덧말)] — 나온 차례대로"""
    out, used = [], [False] * len(text)

    def put(m, value, note=""):
        if value is None or any(used[m.start():m.end()]):
            return
        value = model.iso(value) if isinstance(value, datetime.date) else value
        out.append((value, m.start(), m.end(), note))
        used[m.start():m.end()] = [True] * (m.end() - m.start())

    for m in re.finditer(r"(?<!\d)(20\d\d)\s*(?:[-./]|년)\s*(\d{1,2})\s*(?:[-./]|월)\s*(\d{1,2})\s*일?", text):
        put(m, _ymd(*m.groups()))
    for m in re.finditer(r"(?<!\d)(20\d\d)\s*(?:-|년)\s*(\d{1,2})\s*월?\s*(?:말|중순|안)?", text):
        put(m, _month(m.group(2), now, m.group(1)))
    for m in re.finditer(r"내년\s*(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?", text):
        put(m, _ymd(now.year + 1, m.group(1), m.group(2)) if m.group(2) else _month(m.group(1), now, now.year + 1))
    for m in re.finditer(r"다음\s*달\s*(\d{1,2})\s*일", text):
        y, mo = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
        put(m, _ymd(y, mo, m.group(1)))
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일", text):
        put(m, _guess(m.group(1), m.group(2), now))
    for m in re.finditer(r"(?<![\w/.-])(\d{1,2})[/-](\d{1,2})(?![\d/.-])(?!\s*(?:개|명|대|건|주|단계|번|배|%))", text):
        put(m, _guess(m.group(1), m.group(2), now))
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*월\s*(?:말|중순|안)?(?!\s*\d)", text):
        put(m, _month(m.group(1), now))
    for m in re.finditer(r"다음\s*달|이번\s*달\s*말?|월말|연말", text):
        word = re.sub(r"\s", "", m.group(0))
        if word == "연말":
            put(m, _ymd(now.year, 12, 31))
        elif word.startswith("다음"):
            put(m, _month(1 if now.month == 12 else now.month + 1, now, now.year + (now.month == 12)))
        else:
            put(m, f"{now.year:04d}-{now.month:02d}")
    for m in re.finditer(r"(다음|이번)\s*주\s*(?:([월화수목금토일])요일)?", text):
        weeks = 1 if m.group(1) == "다음" else 0
        put(m, _weekday(now, m.group(2) or "금", weeks), "" if m.group(2) else f"'{m.group(0).strip()}'는 그 주 금요일로 읽음")
    for m in re.finditer(r"(?<![가-힣])([월화수목금토일])요일", text):
        put(m, _weekday(now, m.group(1)))
    for m in re.finditer(r"(\d+)\s*(일|주)\s*(뒤|후)(?!로)", text):
        put(m, now + datetime.timedelta(days=int(m.group(1)) * (7 if m.group(2) == "주" else 1)))
    for m in re.finditer(r"오늘|내일|모레|글피", text):
        put(m, now + datetime.timedelta(days=("오늘", "내일", "모레", "글피").index(m.group(0))))
    return sorted(out, key=lambda d: d[1])


def shift(value, days=0, months=0):
    """날짜 글을 밀거나 당긴다. 달만 적힌 값은 달로만 밀고, 날로 밀면 그 달 마지막 날에서 민다."""
    got = model.day(value)
    if not got:
        return None
    when, month_only = got
    if months:
        n = when.year * 12 + when.month - 1 + months
        y, m = divmod(n, 12)
        if month_only:
            return f"{y:04d}-{m + 1:02d}"
        return model.iso(datetime.date(y, m + 1, min(when.day, calendar.monthrange(y, m + 1)[1])))
    return model.iso(when + datetime.timedelta(days=days))


def cut_spans(text, spans):
    for a, b in sorted(spans, reverse=True):
        text = text[:a] + " " + text[b:]
    return text


def tidy(text):
    return re.sub(r"\s+", " ", text).strip(" \t,.:：;·-")


def role_near(text, data):
    """담당을 가리키는 말(담당·맡·누가 …) 가장 가까이에 나온 담당: (줄임말, (시작, 끝)). 없으면 (None, None)"""
    cue = OWNER.search(text)
    if not cue:
        return None, None
    best = None
    for key, row in data["담당"].items():
        name = row.get("역할", "")
        for form in {key, name, re.sub(r"\(.*?\)|\s*담당", "", name).strip(), row.get("이름", "")}:
            flat = re.sub(r"\s+", "", form)
            if len(flat) < 2:
                continue
            for m in re.finditer(r"\s*".join(re.escape(ch) for ch in flat), text, re.I):
                gap = 0 if m.start() <= cue.start() < m.end() else min(abs(cue.start() - m.end()), abs(m.start() - cue.end()))
                rank = (gap, -len(flat))
                if best is None or rank < best[0]:
                    best = (rank, key, (m.start(), m.end()))
    return (best[1], best[2]) if best and best[0][0] <= 12 else (None, None)


HEAD = re.compile(r"\s*(?P<new>새로운|새로|새)?\s*(?P<kind>" + "|".join(re.escape(w[0]) for w in ADD_WORDS) +
                  r")\s*(?:을|를)?\s*(?P<verb>추가|더함|더하기|넣기|만들기)?\s*(?P<colon>[:：])?\s*", re.I)


# ---------------------------------------------------------------- 한 마디 읽기
def one(text, data, now, last=None):
    """한 마디 → 초안({'말', '일', '알림', '후보', '대상'}) 또는 None(못 읽음). last = 앞 마디에서 다룬 줄의 번호"""
    raw = digits(text.strip())
    line = norm(raw)
    when = dates(raw, now)
    draft = {"말": text.strip(), "일": [], "알림": [], "날짜 덧말": [(d[0], d[3]) for d in when if d[3]], "후보": {}, "대상": None}
    idx = model.index(data)
    found = picks(raw, data)
    for f in found:
        if f["비슷한 것"]:
            draft["후보"][f["번호"]] = [{"번호": f["번호"], "종류": f["종류"], "이름": f["이름"]}] + f["비슷한 것"]
    cutting = any(w in line for w in CUT)
    linking = cutting or any(w in line for w in LINK)

    def link(pair):
        a, b = pair[0], pair[1]
        if cutting:
            draft["일"] = [{"일": "끊음", "앞": a["번호"], "뒤": b["번호"], "양쪽": True}]
        else:
            m = re.search(r"있어야|필요하|필요해|필요로|기다린|기다려", raw)
            if m:                                           # 그 말 바로 앞에 나온 것이 '먼저 있어야 하는 것'
                first = max((f for f in pair if f["자리"] < m.start()), key=lambda f: f["자리"], default=a)
                second = b if first is a else a
            elif model.slot(a["종류"], b["종류"]) == "이음" and model.slot(b["종류"], a["종류"]) != "이음":
                first, second = b, a
            else:
                first, second = a, b
            draft["일"] = [{"일": "이음", "앞": first["번호"], "뒤": second["번호"]}]
        draft["대상"] = b["번호"]
        return draft

    sure = [f for f in found if f["점수"] >= 100]
    if linking and len(sure) >= 2:
        return link(sure[:2])

    # ---- 메모
    m = re.search(r"메모\s*(?:를|을|는|은)?\s*(?:추가|남겨|적어)?\s*[:：,]?\s*", raw)
    if m:
        head, body = raw[:m.start()], TAIL.sub("", raw[m.end():]).strip(" .,:：")
        about = picks(head, data, limit=1) if head.strip() else []
        if body:
            if about and about[0]["종류"] == "갖출 것":
                old = idx[about[0]["번호"]][1].get("메모") or ""
                draft["일"] = [{"일": "고침", "번호": about[0]["번호"], "칸": {"메모": (old + " / " if old else "") + f"{now.month}-{now.day} {body}"}}]
            else:
                draft["일"] = [{"일": "더함", "종류": "더한 것", "칸": {"종류": "메모", "이름": body[:30], "내용": body, "날짜": model.iso(now)}}]
                if about:
                    draft["일"].append({"일": "이음", "앞": "@1", "뒤": about[0]["번호"], "뜻": "메모"})
            draft["대상"] = about[0]["번호"] if about else None
            return draft

    # ---- 더함
    head, word, rest = HEAD.match(raw), None, ""
    if head and (head.group("colon") or head.group("verb") or TAIL.search(raw) or (head.group("new") and not sure)):
        word = next(w for w in ADD_WORDS if w[0].lower() == head.group("kind").lower())
        rest = TAIL.sub("", raw[head.end():])
    elif TAIL.search(raw) and not (linking and len(found) >= 2):
        word = next((w for w in ADD_WORDS if w[0] in raw), None)
        rest = TAIL.sub("", raw)
    if word:
        key, kind, sub = word
        who, span = role_near(rest, data)
        if who and re.match(r"\s*(?:담당자?)?\s*(?:에게|한테|께)", rest[span[1]:]) and not (kind == "갖출 것" and "받" in rest[span[1]:]):
            who = None                                      # '…에게 요청'은 맡는 사람이 아니라 받는 쪽이다
        if who:
            tail = re.match(r"\s*(?:담당자?)?\s*(?:이|가|에게|한테)?\s*(?:맡\S*|받\S*)?", rest[span[1]:])
            lead = re.search(r"(?:누가|누구에게|담당자?(?:는|은)?)\s*$", rest[:span[0]])
            rest = rest[:lead.start() if lead else span[0]] + " " + rest[span[1] + tail.end():]
        rest = cut_spans(rest, [(d[1], d[2]) for d in dates(rest, now)])
        rest = re.sub(r"(?<=\s)(부터|까지)(?=\s|,|$)", " ", rest)
        track = next((t for t in ("가상설계", "가상검정", "MBSE") if norm(t) in norm(rest)), None)
        name = tidy(rest)
        if not name:
            return None
        values = {"이름": name}
        if kind == "갖출 것":
            if sub:
                values["묶음"] = sub
            if who:
                values["누구에게"] = who
            if when:
                values["필요한 날"] = when[0][0]
        elif kind == "작업":
            if len(when) >= 2:
                values["시작"], values["끝"] = when[0][0], when[1][0]
            elif when:
                values["끝"] = when[0][0]
            if who:
                values["누가"] = who
        elif kind == "마일스톤":
            values["종류"] = sub
            if when:
                values["날짜"] = when[0][0]
        elif kind == "정할 것":
            if who:
                values["누가"] = who
            if when:
                values["언제까지"] = when[0][0]
        elif kind == "이번 2주":
            values = {"할 일": name}
            if when:
                values["언제"] = when[0][0]
            values["누가"] = who or data["문서"].get("보내는 쪽") or ""
            if not who and values["누가"]:
                draft["알림"].append(f"누가 할지 말하지 않아 '{data['담당'].get(values['누가'], {}).get('역할', values['누가'])}'(으)로 둠")
        else:
            values.update({"종류": sub, "내용": name, "이름": name[:30]})
            if when:
                values["날짜"] = when[0][0]
        if track and kind != "이번 2주":
            values["갈래"] = track if kind == "작업" else [track]
        draft["일"] = [{"일": "더함", "종류": kind, "칸": values}]
        return draft

    if linking and len(found) >= 2:
        return link(found[:2])

    target = found[0] if found else None
    if target is None and last and last in idx and CARRY.match(raw):
        kind, row = idx[last]
        target = {"번호": last, "종류": kind, "이름": model.name_of(kind, row), "자리": -1, "끝": -1}
    if target is None:
        return None
    no, kind = target["번호"], target["종류"]
    row = idx[no][1]
    has = {f["열쇠"] for f in model.KINDS[kind]["칸"]}
    draft["대상"] = no
    # ---- 지움
    if any(w in line for w in DELETE):
        draft["일"] = [{"일": "지움", "번호": no}]
        return draft
    # ---- 고침
    outside = cut_spans(raw, [(target["자리"], target["끝"])]) if target["자리"] >= 0 else raw
    values, flat = {}, norm(outside)
    m = re.search(r"(\d+)\s*(일|주|달|개월)\s*(?:씩|만|정도)?\s*(미뤄|미루|늦춰|늦추|연기|뒤로|당겨|당기|앞당)", outside)
    if m:
        n = int(m.group(1)) * (-1 if m.group(3) in ("당겨", "당기", "앞당") else 1)
        step = {"months": n} if m.group(2) in ("달", "개월") else {"days": n * (7 if m.group(2) == "주" else 1)}
        if kind == "작업":
            keys = ["시작"] * ("시작" in flat and "끝" not in flat) or ["끝"] * ("끝" in flat and "시작" not in flat) or ["시작", "끝"]
        else:
            keys = ["마지막 날"] if kind == "갖출 것" and "마지막" in flat else [MAIN_DATE.get(kind)]
        for key in keys:
            if key and row.get(key):
                values[key] = shift(row[key], **step)
            elif key:
                draft["알림"].append(f"'{key}'가 비어 있어 밀지 못함")
    negative = NOT.search(outside)
    status = None
    if kind in STATUS and not negative:
        hits = [(flat.rfind(s) + len(s), len(s), word) for word, said in STATUS[kind] for s in said if s in flat]
        status = max(hits)[2] if hits else None
    elif kind == "이번 2주" and not negative and re.search(r"끝냈|끝났|했다|했음|완료", outside):
        draft["일"] = [{"일": "지움", "번호": no}]
        draft["알림"].append("끝낸 할 일은 목록에서 지움(기록에는 남는다)")
        return draft
    if status:
        values["상태"] = status
        if row.get("상태") == status:
            draft["알림"].append(f"이미 '{status}'(으)로 되어 있다")
    said = [d for d in dates(outside, now)]
    if said and not m:
        if kind == "작업":
            if len(said) >= 2:
                values["시작"], values["끝"] = said[0][0], said[1][0]
            else:
                values["시작" if re.search(r"부터|시작", outside) else "끝"] = said[0][0]
        elif kind == "갖출 것":
            if "마지막" in flat:
                key = "마지막 날"
            elif status == "진행 중" or row.get("상태") == "진행 중" and re.search(r"요청|신청|시작", outside):
                key = "시작한 날"
            else:
                key = "필요한 날"
            values[key] = said[0][0]
        elif MAIN_DATE.get(kind):
            values[MAIN_DATE[kind]] = said[0][0]
    who, _span = role_near(outside, data)
    if who:
        key = "챙길 사람" if "챙길" in outside and kind == "갖출 것" else ("누구에게" if kind == "갖출 것" else "누가")
        if key in has or key == "챙길 사람":
            values[key] = who
    w = re.search(r"(\d+(?:\.\d+)?)\s*주\s*(?:가|나|쯤|정도)?\s*(?:걸|소요)", outside) or re.search(r"걸리는\s*주\s*(?:는|은|를|을)?\s*[:：]?\s*(\d+(?:\.\d+)?)", outside)
    if w and kind == "갖출 것":
        values["걸리는 주"] = float(w.group(1)) if "." in w.group(1) else int(w.group(1))
    for key, options in (("갈래", model.TRACKS), ("묶음", model.GROUPS), ("종류", model.MILE_KINDS)):
        if key in outside and key in has:
            pick = next((o for o in options if norm(o) in norm(outside.split(key, 1)[1])), None)
            if pick:
                values[key] = [pick] if key == "갈래" and kind in ("갖출 것", "마일스톤", "더한 것") else pick
    f = re.search(r"(" + "|".join(FIELDS) + r")\s*(?:을|를|은|는)?\s*[:：]\s*(.+)$", outside) or \
        re.search(r"(" + "|".join(FIELDS) + r")\s*(?:을|를|은|는)\s*(.+?)\s*(?:으로|로)\s*(?:바꿔|바꾸|고쳐|고치|변경|수정)\S*[\s.]*$", outside)
    if f and f.group(1) in has:
        values[f.group(1)] = f.group(2).strip(" .")
    if not values:
        return None
    draft["일"] = [{"일": "고침", "번호": no, "칸": values}]
    return draft


def split(text):
    """말을 마디로 나눈다: 줄바꿈, 마침표·물음표·느낌표, '그리고'"""
    parts = re.split(r"[\r\n]+|(?<=[.!?。])\s+|\s+그리고\s+|\s*;\s*|(?<=[했됐였았었])고\s+", str(text or ""))
    parts = [re.sub(r"^\s*(그리고|또한|또)\s+", "", p or "").strip() for p in parts]
    return [p for p in parts if len(norm(p)) >= 2]


def used(ops):
    return {str(v) for op in ops for k, v in op.items() if k in ("번호", "앞", "뒤") and v}


def read(text, data, now):
    """글 → {'초안': [{'말', '일', '알림', '후보'}], '못 읽은 것': [마디]}"""
    drafts, lost, last = [], [], None
    for part in split(text):
        try:
            draft = one(part, data, now, last)
        except (model.Wrong, KeyError, IndexError, ValueError, TypeError):
            draft = None
        if draft and draft["일"]:
            last = draft.pop("대상", None) or last
            draft["후보"] = {no: alts for no, alts in draft["후보"].items() if no in used(draft["일"])}
            done = json.dumps(draft["일"], ensure_ascii=False)
            draft["알림"] += [note for value, note in draft.pop("날짜 덧말", []) if value in done and note not in draft["알림"]]
            drafts.append(draft)
        else:
            lost.append(part)
    return {"초안": drafts, "못 읽은 것": lost}

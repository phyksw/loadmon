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
TAIL = re.compile(r"(?<![\s,])[\s,]*(을|를|도)?\s*(하나\s*)?(추가|더해|더하|더함|넣어|넣자|만들어|만들자)\s*(해\s*줘|해\s*주세요|줘|주세요|하자|해)?[\s.!]*$")
CUT = ("끊", "연결해제", "연결을해제", "떼어", "떼줘", "연결빼", "연결을빼", "연결없애", "연결을없애", "연결지워", "연결을지워", "연결지우", "연결을지우", "연결삭제", "연결을삭제",
       "이음지워", "이음을지워", "이음지우", "이음을지우", "이음삭제", "이음을삭제")
LINK = ("이어", "잇", "연결", "묶어", "있어야", "기다린", "기다려", "다음에", "필요하", "필요해", "필요로")
DELETE = ("지워", "지우", "삭제", "없애", "빼줘", "빼주")
NOT = re.compile(r"(?:아직|못|(?<![보제대방도시현초답동의])안)\s*(?:받|됐|되|된|될|됨|됩|돼|했|하|한|할|함|합|끝|왔|오|온|옴|정|이어|들어)|않|기로\s*(?:했|함|하)"
                 r"|미(?:완료|확정|확보|도착|요청|신청|발주|결정|설치)|아님|아니|취소|실패|지연|불가")      # '아직 못 받았다 · 완료 안 됨 · 미확정 · 발주 취소'
FORBID = r"|(?:면|선|서는|건|것은)\s*안\s*[돼되된될됨됩]|금지|불가|반대"                       # '미루면 안 됩니다 · 삭제 금지'
DONT = re.compile(r"(?<!까)지\s*(?:는|도|를)?\s*(?:마|말|않|못)|할\s*필요\s*(?:는|가|도)?\s*없|다\s*말" + FORBID)      # '지우지 마 · 미루지 말자 · 잇지 않는다'
HOLD = re.compile(r"(?:하|바꾸|고치|옮기|잡|정하|두|맡|맡기)지\s*(?:는|도)?\s*(?:마|말|않)" + FORBID)      # '1월 5일로 하지 말자'
LATER = re.compile(r"(?:하|되|돼|해|했|됐|할|될)?(?:예정|목표|계획|전망|바람|부탁|요망|희망|요청)|하자|하기|하게|하려|하면|하도록|하고싶|하는|할|해줘|해주|해달|해야|해라|되면|되게|되도록|되는|될|돼야|되어야|[된한](?:뒤|후|다음)"
                   r"|는지|은지|인지|을|나$|나요|냐|니$|다면|으면|면|던가|는가|어야|아야|길|도록|까지|후|뒤|전")      # 상태를 뜻하는 말 뒤에 이 말이 붙으면 아직 그렇게 된 것이 아니다
BARE = re.compile(r"(?:완료|도착|확보|확정|발주)(?!했|됐|함|됨|하였|되었)")                      # '1월 5일까지 완료' 는 아직이다
ASKS = re.compile(r"[?？]\s*$|(?:(?<!니)까|[습입됩합]니까|까요|나요|인가요?|[되됐했있였았었]나|[는은인]지요?)[\s.!]*$")      # '지워도 될까 · 받았는지'
PLEASE = re.compile(r"줄\s*래|줄\s*수\s*(?:있|없)|주실|주시겠|주겠")                            # '미뤄 줄래?' 는 물음이 아니라 부탁이다
EMPTY = re.compile(r"(?:(?:다|전부|모두)\s*)?(?:지워|지우|삭제|없애|비워|비우|빼)\S*(?:\s*(?:줘|주세요|해\s*줘|하자))?$")      # '메모를 지워줘' 의 뒷말
WIPE = re.compile(r"지워|지우|삭제|없애|비워|비우|빼")
ONLY_NAME = re.compile(r"(?:[\s,.·:：'\"‘’“”]|줄|항목|행|상자|과|와|랑|하고|및|을|를|은|는|도|이제|이|가|전부|모두|다|그냥|목록에서|계획에서|통째로|그|더|필요\s*없(?:으니|어서|어|음|으므로)?|안\s*쓰(?:니|므로)?"
                       r"|작업|마일스톤|점검|마감|결정|정할\s*것|할\s*일|이을\s*곳|자리|장비|이용권)*")      # 지우는 말 앞에 줄 이름과 이 말만 있을 때 줄을 지운다
JOINED = re.compile(r"[\s,·/]*(?:와|과|랑|이랑|하고|및|그리고|도)?[\s,·/]*")                 # 줄 이름을 나란히 적은 것
DAY_LABEL = re.compile(r"[,，]\s*(시작|끝|날짜|필요한\s*날|언제까지|마감|목표일|기한)\s*(?:은|는)?\s*[:：]?\s*$")
OWNER = re.compile(r"담당|맡|누가|누구에게|에게\s*받|한테|챙길")
FIELDS = ("끝난 모습", "보는 것", "못 미치면", "답이 없으면", "늦으면", "하는 일", "이름", "내용", "메모", "근거", "기준", "지금", "소속", "역할", "왜", "뜻")
STATUS = {
    "갖출 것": (("준비됨", ("준비됨", "준비됐", "준비완료", "받았", "들어왔", "도착", "완료", "끝났", "확보", "설치했", "설치됐", "받음", "들어옴", "설치함", "설치됨", "준비함", "끝남")),
              ("진행 중", ("요청했", "요청함", "요청완료", "요청드렸", "요청해놨", "요청해뒀", "요청을했", "요청넣", "신청했", "신청함", "신청완료", "신청을했",
                       "진행중", "시작했", "만드는중", "발주", "주문했", "올렸",
                       "주문함", "시작함", "요청해둠", "요청해놓", "신청해놨", "신청해뒀", "신청해둠", "신청해놓")),
              ("시작 전", ("시작전",)), ("모름", ("모름", "모르", "확인필요", "확인해야"))),
    "정할 것": (("정함", ("정했", "정함", "결정했", "결정됨", "결정났", "결정함", "확정", "완료", "끝났", "끝남")), ("미정", ("미정",)), ("결과 모름", ("결과모름", "모르", "모름"))),
    "이을 곳": (("이어짐", ("이어졌", "이어짐", "연결됐", "연결했", "연결됨", "연결함", "붙었", "붙였", "붙임", "완료", "끝났", "끝남")), ("자리만 있음", ("자리만",)), ("시작 전", ("시작전",))),
}
STATUS["자리"] = STATUS["갖출 것"]
FINISHED = (("끝", ("끝냈", "끝났", "끝냄", "끝남", "마쳤", "다했다", "다했음", "완료")),)              # 이번 2주의 할 일을 끝냈다는 말
JUST_DID = re.compile(r"[은는을를도]?(?:했다|했음|했어|했어요|했습니다|함)")                  # '벤치 자리 예약 했다' — 이름 말고 이 말뿐일 때만 끝낸 것이다('1월 5일로 변경했다'는 아니다)
DONE = ("준비됨", "정함", "이어짐")                                                      # 이렇게 됐다고 말한 날은 '필요한 날·언제까지·목표일'이 아니다
KIND_WORD = (("작업", "작업"), ("마일스톤", "마일스톤"), ("점검", "마일스톤"), ("마감", "마일스톤"), ("결정", "정할 것"), ("정할것", "정할 것"),
             ("자리", "자리"), ("할일", "이번 2주"), ("이을곳", "이을 곳"))          # 이름 옆에 이 말이 붙으면 그 종류를 먼저 고른다
WRITTEN = re.compile(r"(" + "|".join(FIELDS) + r")\s*(?:을|를|은|는)?\s*[:：]\s*(.+)$")      # '메모: …' 의 뒤는 적은 글이다
REWRITE = re.compile(r"(" + "|".join(FIELDS) + r")\s*(?:을|를|은|는)\s*(.+?)\s*(?:으로|로)\s*(?:바꿔|바꾸|고쳐|고치|변경|수정)\S*[\s.]*$")
PAST = "했됐됬였았었왔갔봤났렸냈졌쳤뒀겼셨켰썼샀줬꿨췄뤘"                                              # 지난 일을 말하는 끝소리
PASSED = re.compile(f"[{PAST}]")
AHEAD = re.compile(r"\s*(?:까지|부터|으로|로)|.*기로\s*(?:했|함|하|됐|되)")                   # '금요일까지 · 금요일로 · 금요일에 받기로 했다' 는 앞으로의 날이다
ENDED = re.compile(f"(?:(?<=[{PAST}]다)|(?<=[{PAST}]음)|(?<=[{PAST}]어)|(?<=[{PAST}]고)|(?<=[{PAST}]어요)|(?<=[{PAST}]습니다)" r"|(?<=됨)|(?<=완료)|(?<=줘)|(?<=주세요)|(?<=하자)|(?<=함)(?<!포함)|(?<=받음)|(?<=들어옴)|(?<=끝남))\s*[,，/]\s*")
DOES = re.compile(f"[{PAST}](?:다|음|어|고|습니다)" r"|완료|됨|줘|주세요|하자|모름|모르|(?<!포)함(?![가-힣])|받음|들어옴|끝남")         # 제 할 말이 있는 마디
BESIDE = re.compile(r"[\s()（）,]*(?:이던|이었던|였던|인)?[\s()（）,을를은는]*")                # '1차 점검 (12월 31일) 1월 8일로'
TURN = re.compile(r"\s*(?:말고|대신|[이가]?\s*아니라)")                                     # '1월 5일 말고 1월 8일'
ARROW = re.compile(r"\s*(?:→|⇒|->|=>)")
OLD_ROLE = re.compile(r"\s*(?:\([^)]*\))?\s*(?:담당자?)?\s*(?:에서|말고|대신|[이가]?\s*아니라)")      # '구매 담당에서 측정 담당으로' 의 앞사람
OBJECT = re.compile(r"\s*[을를은는]\s*")                                                   # '저장장치를 해석 PC보다 2주 미뤄줘' — 앞의 줄이 맨 뒤 말의 임자다
SPELL = re.compile(r"부터|시작|끝|기간|걸리|걸린")                                        # 시작과 끝이 있는 것은 작업이다 — 이름이 같은 마일스톤보다 먼저다
GOT = re.compile(r"요청|신청|발주|주문|구매|구입|받았|받음|들어왔|도착")                        # 물건에 하는 말 — 같은 이름의 '자리'보다 '갖출 것'이 먼저다
ENDING = re.compile(r"\s*\([^()]*\)\s*$")                                              # 이름 끝의 괄호
AMOUNT = re.compile(r"\s*\d[\d~∼.,–-]*\s*(?:대|개|명|건|곳|장|주|TB|GB)$", re.I)           # 이름 끝의 수량
CARRY = re.compile(r"\s*(그것|그거|이것|이거|거기|그\s*줄|같은\s*줄|담당|상태|필요한\s*날|마지막\s*날|날짜|목표일|시작|끝|언제|메모|이름|내용|누가|누구에게)")


COUNT = re.compile(r"(?<![가-힣])(한|두|세|네)\s*(대|개|명|건|곳)(?=\s|[은는이가을를도만의와과,.]|$)")
SPAN_WORDS = (("일주일", "1주"), ("한 주", "1주"), ("두 주", "2주"), ("세 주", "3주"), ("한 달", "1달"), ("두 달", "2달"), ("석 달", "3달"), ("세 달", "3달"),
              ("하루", "1일"), ("이틀", "2일"), ("사흘", "3일"), ("나흘", "4일"), ("닷새", "5일"), ("열흘", "10일"), ("보름", "15일"))      # 글자로 적은 기간
SPAN = re.compile(r"(?<![가-힣])(" + "|".join(w.replace(" ", r"\s*") for w, _n in SPAN_WORDS) + r")(?=\s*(?:씩|만|정도)?\s*(?:미뤄|미루|늦춰|늦추|연기|뒤로|당겨|당기|앞당|뒤|후|전(?=에|\s|$)))")
WEEKS = re.compile(r"(\d+)\s*주일(?=\s*(?:씩|만|정도)?\s*(?:미뤄|미루|늦춰|늦추|연기|뒤로|당겨|당기|앞당|뒤|후|전(?=에|\s|$)))")


def digits(text):
    """'한 대' → '1대' (받아쓰기는 세는 말을 글자로 적기도 한다) · '일주일 미뤄' → '1주 미뤄' (밀고 당기는 말과 '뒤·후·전' 앞에서만)"""
    spans = {re.sub(r"\s", "", w): n for w, n in SPAN_WORDS}
    text = SPAN.sub(lambda m: spans[re.sub(r"\s", "", m.group(1))], WEEKS.sub(r"\1주", str(text)))
    return COUNT.sub(lambda m: str("한두세네".index(m.group(1)) + 1) + m.group(2), text)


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


def shorts(name):
    """이름에서 말할 때 흔히 빼는 끝(괄호, 그다음 수량)을 뗀 것들, 긴 것부터: '임시 GPU(27년 2~6월)' → 임시gpu, '저장장치 100 TB' → 저장장치. 너무 짧아지면 쓰지 않는다"""
    bare = ENDING.sub("", str(name))
    return [w for w in dict.fromkeys((norm(bare), norm(AMOUNT.sub("", bare)))) if 4 <= len(w) < len(norm(name))]


def picks(text, data, kinds=MATCH_KINDS, limit=3):
    """글에 나온 줄들(나온 차례대로): [{'번호', '종류', '이름', '점수', '자리', '끝', '비슷한 것'}]. 점수 100 이상 = 이름이나 번호를 그대로, 99 = 끝의 괄호·수량만 빼고 말함"""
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
    pool = [(no, kind, norm(model.name_of(kind, row)), shorts(model.name_of(kind, row))) for no, (kind, row) in idx.items() if kind in kinds and no not in {f["번호"] for f in found}]
    forms, thing, spell = {}, GOT.search(raw), SPELL.search(raw)
    while len(found) < limit:
        now, scored = "".join(line), []
        for no, kind, name, brief in pool:
            size = len(name)
            if size < 2 or any(f["번호"] == no for f in found):
                continue
            form, at, plus, cover = name, now.find(name), 0 if thing and kind == "자리" else 2, 100      # 이름이 통째로 나왔다
            if at < 0 and any(w in now for w in brief):
                form = next(w for w in brief if w in now)
                at, plus, cover = now.find(form), 1, 99
            plus += 2 * bool(spell and kind == "작업")
            got = len(form)
            if at < 0:
                got, at = lcs(now, name)
                if got < 3 or (got < 5 and got * 2 < size):
                    continue
                form, plus, cover = name, 0, min(98, round(100 * got / size))
            near_words = (now[at + got:at + got + 4], now[max(0, at - 4):at])
            said = any(k == kind and (near_words[0].startswith(w) or near_words[1].endswith(w)) for w, k in KIND_WORD)
            scored.append((got + (3 if said else 0) + plus, cover, at, got, no, kind, name, form))
        if not scored:
            break
        scored.sort(key=lambda s: (-s[0], -s[1]))
        rank, cover, at, got, no, kind, name, form = scored[0]
        near = [s for s in scored[1:] if (s[0] >= rank - 1 and s[2] < at + got and s[2] + s[3] > at and not (s[2] >= at and s[2] + s[3] <= at + got and s[3] < got))
                or (cover >= 99 and form in s[6])][:3]                 # 같은 자리의 말을 두고 겨루는 것만 '비슷한 것'으로 낸다
        found.append({"번호": no, "종류": kind, "이름": model.name_of(kind, idx[no][1]), "점수": cover, "자리": where[at], "끝": where[at + got - 1] + 1,
                      "비슷한 것": [{"번호": s[4], "종류": s[5], "이름": model.name_of(s[5], idx[s[4]][1])} for s in near]})
        line[at:at + got] = "\x00" * got
        forms[no] = form
    # '해석 PC 새 파이썬 환경'(이름은 '해석 PC의 새 파이썬 환경')에서 앞의 '해석 PC'는 따로 말한 줄이 아니다
    found = [f for f in found if not any(g["점수"] < 99 and f["끝"] <= g["자리"] and not raw[f["끝"]:g["자리"]].strip() and forms.get(f["번호"], "\x00") in norm(g["이름"]) for g in found)]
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


def _guess(m, d, now, past=False):
    for y in (now.year, now.year - 1) if past else ():         # '10월 5일에 요청했다'
        got = _ymd(y, m, d)
        if got and datetime.timedelta() <= now - got <= datetime.timedelta(days=200):
            return got
    for y in (now.year, now.year + 1):
        got = _ymd(y, m, d)
        if got and got >= now - datetime.timedelta(days=45):
            return got
    return _ymd(now.year + 1, m, d)


def _month(m, now, y=None, past=False):
    m = int(m)
    if not 1 <= m <= 12:
        return None
    if past and (now.month - m) % 12 <= 6:                     # '10월에 요청했다'
        return f"{now.year - (m > now.month):04d}-{m:02d}"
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

    def past(m):                                        # '화요일에 받았다'의 화요일은 지난 화요일이다
        return bool(PASSED.search(text, m.end())) and not AHEAD.match(text, m.end())

    for m in re.finditer(r"(?<!\d)(20\d\d)\s*(?:[-./]|년)\s*(\d{1,2})\s*(?:[-./]|월)\s*(\d{1,2})\s*일?", text):
        put(m, _ymd(*m.groups()))
    for m in re.finditer(r"(?<!\d)(20\d\d)\s*(?:-|년)\s*(\d{1,2})\s*월?\s*(?:말|중순|안)?", text):
        put(m, _month(m.group(2), now, m.group(1)))
    for m in re.finditer(r"내년\s*(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?", text):
        put(m, _ymd(now.year + 1, m.group(1), m.group(2)) if m.group(2) else _month(m.group(1), now, now.year + 1))
    for m in re.finditer(r"(?:지난|저번)\s*달(?:\s*(\d{1,2})\s*일)?", text):
        y, mo = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
        put(m, _ymd(y, mo, m.group(1)) if m.group(1) else f"{y:04d}-{mo:02d}")
    for m in re.finditer(r"다음\s*달\s*(\d{1,2})\s*일", text):
        y, mo = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
        put(m, _ymd(y, mo, m.group(1)))
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일", text):
        put(m, _guess(m.group(1), m.group(2), now, past(m)))
    for m in re.finditer(r"(?<![\w/.-])(\d{1,2})[/-](\d{1,2})(?![\d/.-])(?!\s*(?:개|명|대|건|주|단계|번|배|%))", text):
        put(m, _guess(m.group(1), m.group(2), now, past(m)))
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*월\s*(?:말|중순|안)?(?!\s*\d)", text):
        put(m, _month(m.group(1), now, past=past(m)))
    for m in re.finditer(r"다음\s*달|이번\s*달\s*말?|월말|연말", text):
        word = re.sub(r"\s", "", m.group(0))
        if word == "연말":
            put(m, _ymd(now.year, 12, 31))
        elif word.startswith("다음"):
            put(m, _month(1 if now.month == 12 else now.month + 1, now, now.year + (now.month == 12)))
        else:
            put(m, f"{now.year:04d}-{now.month:02d}")
    for m in re.finditer(r"(다음|이번|지난|저번)\s*주\s*(?:([월화수목금토일])요일)?", text):
        weeks = {"다음": 1, "이번": 0}.get(m.group(1), -1)
        put(m, _weekday(now, m.group(2) or "금", weeks), "" if m.group(2) else f"'{m.group(0).strip()}'는 그 주 금요일로 읽음")
    for m in re.finditer(r"((?:지난|저번)\s*)?(?<![가-힣])([월화수목금토일])요일", text):
        back = (now.weekday() - WEEK.index(m.group(2))) % 7 or 7
        put(m, now - datetime.timedelta(days=back) if m.group(1) or past(m) else _weekday(now, m.group(2)))
    for m in re.finditer(r"(\d+)\s*(일|주|달|개월)\s*전(?=에|\s|$)", text):
        if past(m):
            n = int(m.group(1))
            put(m, now - datetime.timedelta(days=n * (7 if m.group(2) == "주" else 1)) if m.group(2) in ("일", "주") else shift(model.iso(now), months=-n))
    for m in re.finditer(r"어제|엊그제|그저께|그제", text):
        put(m, now - datetime.timedelta(days=1 if m.group(0) == "어제" else 2))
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
    return re.sub(r"\s+", " ", text).strip(" \t,.:：;·-~∼–—")


def roles_in(text, data):
    """글에 나온 담당들: [(줄임말, 시작, 끝)] — 자료에 적힌 차례대로"""
    out = []
    for key, row in data["담당"].items():
        name = row.get("역할", "")
        for form in dict.fromkeys((key, name, re.sub(r"\(.*?\)|\s*담당", "", name).strip(), row.get("이름", ""))):      # 차례를 못박아 켤 때마다 같게
            flat = re.sub(r"\s+", "", form)
            if len(flat) >= 2:
                out += [(key, m.start(), m.end()) for m in re.finditer(r"\s*".join(re.escape(ch) for ch in flat), text, re.I)]
    return out


def role_near(text, data):
    """담당을 가리키는 말(담당·맡·누가 …) 가장 가까이에 나온 담당: (줄임말, (시작, 끝)). 없으면 (None, None)"""
    cue = OWNER.search(text)
    if not cue:
        return None, None
    said = roles_in(text, data)
    old = [(a, OLD_ROLE.match(text, b)) for _key, a, b in said]
    old = min(((a, m.end()) for a, m in old if m and any(c >= m.end() for _key, c, _d in said)), default=None)
    if old:                                             # '구매 담당에서 측정 담당으로' 는 앞사람을 빼고 읽는다
        key, span = role_near(text[:old[0]] + text[old[1]:], data)
        return key, span and tuple(n + (old[1] - old[0]) * (n >= old[0]) for n in span)
    best = None
    for key, a, b in said:
        rank = (0 if a <= cue.start() < b else min(abs(cue.start() - b), abs(a - cue.end())), a - b)
        if best is None or rank < best[0]:
            best = (rank, key, (a, b))
    return (best[1], best[2]) if best and best[0][0] <= 12 else (None, None)


HEAD = re.compile(r"\s*(?P<new>새로운|새로|새)?\s*(?P<kind>" + "|".join(re.escape(w[0]) for w in ADD_WORDS) +
                  r")\s*(?:을|를|(?:으로|로)(?=\s))?\s*(?P<verb>추가|더함|더하기|넣기|만들기)?\s*(?P<colon>[:：])?\s*", re.I)


# ---------------------------------------------------------------- 한 마디 읽기
def ready(flat, words, until=False):
    """상태를 뜻하는 말이 끝에 가장 가까이 나온 것: (끝 자리, 길이, 상태). '완료 예정 · 받았는지'처럼 아직인 말은 뺀다. 없으면 None. until = '언제까지'가 있는 말"""
    hits = [(flat.rfind(s) + len(s), len(s), word) for word, said in words for s in said if s in flat]
    hits = [h for h in hits if h[2] == "모름" or not (LATER.match(flat[h[0]:]) or until and BARE.match(flat[h[0] - h[1]:]))]
    return max(hits) if hits else None


def several(raw, rows, data, now):
    """줄 여럿을 한 번에 말했을 때 → [(줄, 초안 또는 None)]. 저마다 할 말이 있으면 따로 읽고, 나란히 적고 한 번만 말했으면 모두에게 한다. 그렇게 읽을 수 없으면 None"""
    between = [raw[a["끝"]:b["자리"]] for a, b in zip(rows, rows[1:])]
    after = raw[rows[-1]["끝"]:]
    ids = [str(r["번호"]).rpartition("-") for r in rows]
    if len(rows) == 2 and between[0].strip() == "부터" and re.match(r"\s*까지", after):       # '이용권-1부터 이용권-3까지'
        if ids[0][0] != ids[1][0] or not all(re.fullmatch(r"[0-9]{1,6}", i[2]) for i in ids) or not raw[rows[0]["자리"]:].startswith(str(rows[0]["번호"])):
            return None
        idx, rest = model.index(data), re.sub(r"^\s*까지", "", after)
        span = [f"{ids[0][0]}-{n}" for n in range(int(ids[0][2]), min(int(ids[1][2]), int(ids[0][2]) + 200) + 1)]
        rows = [{"번호": no, "이름": model.name_of(*idx[no])} for no in span if no in idx]
        return [(r, one(r["번호"] + rest, data, now, alone=True)) for r in rows]
    cuts = [0] + [r["자리"] for r in rows[1:]] + [len(raw)]
    got = [one(raw[a:b], data, now, alone=True) for a, b in zip(cuts, cuts[1:])]
    if all(got):
        return list(zip(rows, got))
    if all(JOINED.fullmatch(t) for t in between):
        lead = raw[:rows[0]["자리"]]
        same = [one(f"{lead} {r['번호']}{after}", data, now, alone=True) for r in rows]
        return list(zip(rows, same)) if any(same) else None
    return list(zip(rows, got)) if any(got) and (got[0] or not OBJECT.fullmatch(between[0])) else None


def one(text, data, now, last=None, alone=False):
    """한 마디 → 초안({'말', '일', '알림', '후보', '대상'}) 또는 None(못 읽음). last = 앞 마디에서 다룬 줄의 번호. alone = 줄 하나만 본다"""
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
    head = HEAD.match(raw)
    own = WRITTEN.search(raw)
    typed = bool(own or head and head.group("colon"))       # '새 작업: …' · '메모: …' 의 뒤는 적은 글이라 줄 이름이나 물음이 나와도 그대로 둔다
    asked = not typed and ASKS.search(raw) and not PLEASE.search(raw)

    def rest_of(chosen):
        """초안에 넣지 않은 줄이 있으면 알린다. 담당 이름의 한 조각이 줄 이름과 겹친 것은 뺀다"""
        who = roles_in(raw, data)
        return [f"'{r['이름'] or r['번호']}'도 나왔지만 이 초안에는 넣지 않았다 — 한 줄에 하나씩 나눠 적는다" for r in found
                if r["번호"] not in chosen and not any(a < r["끝"] and r["자리"] < b if r["점수"] < 99 else a <= r["자리"] and r["끝"] <= b for _key, a, b in who)]

    def link(pair):
        a, b = pair[0], pair[1]
        if DONT.search(raw):                                # '끊지 마 · 잇지 말자'
            return None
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
            loose = not m and model.slot(first["종류"], second["종류"]) == "이음"      # '이어줘'만으로는 기다리는 사이인지 알 수 없다
            draft["일"] = [{"일": "이음", "앞": first["번호"], "뒤": second["번호"], **({"뜻": "관련"} if loose else {})}]
        draft["대상"] = b["번호"]
        draft["알림"] += rest_of({a["번호"], b["번호"]})
        return draft

    sure = [f for f in found if f["점수"] >= 100]
    known = [f for f in found if f["점수"] >= 99]
    if linking and len(known) >= 2 and not typed and not asked:
        return link(known) if len(known) == 2 else None         # 셋이 넘으면 어느 둘을 말하는지 알 수 없다

    # ---- 메모
    m = re.search(r"메모(?!\s*[가이]\s)\s*(?:를|을|는|은)?\s*(?:(?:추가|남겨|적어)(?:\s*해)?(?:\s*(?:줘|주세요|둬|놔))?)?\s*[:：,]?\s*", raw)
    if m:
        head, body = raw[:m.start()], TAIL.sub("", raw[m.end():]).strip(" .,:：")
        about = picks(head, data, limit=1) if head.strip() else []
        if body and EMPTY.match(body):                      # '메모를 지워줘' 는 새 메모가 아니다
            if DONT.search(body) or not about or about[0]["종류"] != "갖출 것":
                return None
            draft.update({"일": [{"일": "고침", "번호": about[0]["번호"], "칸": {"메모": ""}}], "대상": about[0]["번호"]})
            return draft
        if body:
            if about and about[0]["종류"] == "갖출 것":      # 지금 메모 뒤에 덧붙인다(통째로 바꾸면 그 사이에 적은 것이 사라진다)
                draft["일"] = [{"일": "고침", "번호": about[0]["번호"], "덧붙임": {"메모": f"{now.month}-{now.day} {body}"}}]
            else:
                draft["일"] = [{"일": "더함", "종류": "더한 것", "칸": {"종류": "메모", "이름": body[:30], "내용": body, "날짜": model.iso(now)}}]
                if about:
                    draft["일"].append({"일": "이음", "앞": "@1", "뒤": about[0]["번호"], "뜻": "메모"})
            draft["대상"] = about[0]["번호"] if about else None
            return draft

    # ---- 더함
    word, rest = None, ""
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
        spans, named = [], {}
        for value, a, b, _note in dates(rest, now):         # ', 시작 1월 5일'처럼 이름표가 붙은 날짜는 이름표까지 뗀다
            label = DAY_LABEL.search(rest[:a])
            spans.append((label.start() if label else a, b))
            if label:
                named.setdefault(re.sub(r"\s", "", label.group(1)), value)
        rest = cut_spans(rest, spans)
        rest = re.sub(r"(?<=\s)(부터|까지|[~∼–—])(?=\s|,|$)" if spans else r"(?<=\s)(부터|까지)(?=\s|,|$)", " ", rest)
        tracks = [t for t in ("가상설계", "가상검정", "MBSE") if norm(t) in norm(rest)]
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
            if named.keys() & {"시작", "끝"}:
                values.update({k: named[k] for k in ("시작", "끝") if k in named})
                left = [d[0] for d in when if d[0] not in named.values()]
                if left and len(values) == 2:
                    values["끝" if "시작" in named else "시작"] = left[0]
            elif len(when) >= 2:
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
        if tracks and kind != "이번 2주":
            values["갈래"] = tracks[0] if kind == "작업" else tracks
            if kind == "작업" and len(tracks) > 1:
                draft["알림"].append(f"작업의 갈래는 하나만 넣을 수 있어 '{tracks[0]}'(으)로 둠")
        draft["일"] = [{"일": "더함", "종류": kind, "칸": values}]
        return draft

    if asked:                                               # '지워도 될까? · 받았나?' 는 시킨 것이 아니다
        return None
    if linking and len(found) >= 2 and not typed:
        return link(found[:2])

    if not alone and len(known) >= 2 and not own:           # ---- 줄 여럿을 한 번에
        rows = [f for f in picks(raw, data, limit=12) if f["점수"] >= 99] if len(found) >= 3 else known
        got = several(raw, rows, data, now)
        if got:
            for row_, part in got:
                if part:
                    draft["일"] += part["일"]
                    draft["알림"] += [t for t in part["알림"] if t not in draft["알림"]]
                    draft["후보"].update(part["후보"])
                else:
                    draft["알림"].append(f"'{row_['이름'] or row_['번호']}'에 할 일은 읽지 못했다 — 한 줄에 하나씩 나눠 적는다")
            return draft

    target = (known or found or [None])[0]
    if target is None and last and last in idx and CARRY.match(raw):
        kind, row = idx[last]
        target = {"번호": last, "종류": kind, "이름": model.name_of(kind, row), "자리": -1, "끝": -1}
    if target is None:
        return None
    no, kind = target["번호"], target["종류"]
    row = idx[no][1]
    has = {f["열쇠"] for f in model.KINDS[kind]["칸"]}
    draft["대상"] = no
    outside = cut_spans(raw, [(target["자리"], target["끝"])]) if target["자리"] >= 0 else raw
    if not alone and not own and not REWRITE.search(outside):
        draft["알림"] += rest_of({no})
    if HOLD.search(outside):
        return None
    # ---- 지움: 줄 이름 바로 뒤의 '지워줘'만 줄을 지운다. 칸 이름이 앞에 있으면 그 칸을 비우고, 다른 말이 섞였으면 못 읽은 것으로 둔다
    if any(w in norm(outside) for w in DELETE):
        wipe = WIPE.search(outside)
        if DONT.search(outside) or not wipe:
            return None
        before = outside[:wipe.start()]
        if ONLY_NAME.fullmatch(CARRY.sub("", before, count=1) if target["자리"] < 0 else before):
            draft["일"] = [{"일": "지움", "번호": no}]
            return draft
        free = [f["열쇠"] for f in model.KINDS[kind]["칸"] if not f["꼭"] and f["꼴"] != "표"] + (["챙길 사람"] if kind == "갖출 것" else [])
        key = next((k for k in sorted(free, key=len, reverse=True) if re.search(re.escape(k).replace(r"\ ", r"\s*") + r"\s*칸?\s*(?:을|를|은|는|만|도)?\s*(?:다|전부|모두)?\s*$", before)), None)
        if not key:
            return None
        draft["일"] = [{"일": "고침", "번호": no, "칸": {key: ""}}]
        return draft
    # ---- 고침
    values, flat = {}, norm(outside)
    m = re.search(r"(\d+)\s*(일|주|달|개월)\s*(?:씩|만|정도)?\s*(미뤄|미루|늦춰|늦추|연기|뒤로|당겨|당기|앞당)", outside)
    if m and DONT.search(outside):                          # '2주 미루지 말자 · 미루면 안 된다'
        return None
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
        hit = ready(flat, STATUS[kind], any(re.match(r"\s*까지", outside[d[2]:]) for d in dates(outside, now)))
        status = hit[2] if hit else None
    elif kind == "이번 2주" and not negative and (ready(flat, FINISHED) or JUST_DID.fullmatch(flat)):
        draft["일"] = [{"일": "지움", "번호": no}]
        draft["알림"].append("끝낸 할 일은 목록에서 지움(기록에는 남는다)")
        return draft
    if status:
        values["상태"] = status
        if row.get("상태") == status:
            draft["알림"].append(f"이미 '{status}'(으)로 되어 있다")
    said, was = renewed(dates(outside, now), outside, row, kind)
    if said and not m:
        until = re.match(r"\s*까지", outside[said[0][2]:])
        if kind == "작업":
            if len(said) > 2:                               # 날짜 셋을 어디에 넣을지 알 수 없다
                return None
            if len(said) == 2:
                values["시작"], values["끝"] = said[0][0], said[1][0]
            else:
                key = next((k for k in ("시작", "끝") if was and row.get(k) == was), "시작" if re.search(r"부터|시작", outside) else "끝")
                values[key] = said[0][0]
        else:
            key = MAIN_DATE.get(kind)
            if kind == "갖출 것":
                if "마지막" in flat:
                    key = "마지막 날"
                elif not until and (status == "진행 중" or row.get("상태") == "진행 중" and re.search(r"요청|신청|시작", outside)):
                    key = "시작한 날"
            if key and status in DONE and not until and norm(key) not in flat and "마지막" not in flat:
                draft["알림"].append(f"'{key}'은(는) 그대로 뒀다 — 말한 날({said[0][0]})은 '{status}'이(가) 된 날로 읽었다")
            elif key:
                values[key] = said[0][0]
            draft["알림"] += [f"날짜 '{d[0]}'도 나왔지만 넣지 않았다" for d in said[1:]]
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
            pick = [o for o in options if norm(o) in norm(outside.split(key, 1)[1])]
            if pick:
                values[key] = pick if key == "갈래" and kind in ("갖출 것", "마일스톤", "더한 것") else pick[0]
                if key == "갈래" and len(pick) > 1 and values[key] == pick[0]:
                    draft["알림"].append(f"{kind}의 갈래는 하나만 넣을 수 있어 '{pick[0]}'(으)로 둠")
    f = WRITTEN.search(outside) or REWRITE.search(outside)
    if f and f.group(1) in has:
        values[f.group(1)] = f.group(2).strip(" .")
    if not values:
        return None
    draft["일"] = [{"일": "고침", "번호": no, "칸": values}]
    return draft


def renewed(said, text, row, kind):
    """'1월 5일에서 1월 8일로 · 1월 5일 말고 1월 8일'의 앞 날짜는 지금 값이니 뺀다 → (남은 날짜들, 맨 앞에서 뺀 값 또는 None)"""
    left, was, i, mine = [], None, 0, [v for v in row.values() if isinstance(v, str)]
    while i < len(said):
        if i + 1 < len(said):
            gap, tail = text[said[i][2]:said[i + 1][1]], text[said[i + 1][2]:]
            to = re.match(r"\s*(?:으로|로)", tail)
            if TURN.match(gap) or to and (re.match(r"\s*에서", gap) or said[i][0] in mine and BESIDE.fullmatch(gap)) or ARROW.match(gap) and (kind != "작업" or said[i][0] in (row.get("시작"), row.get("끝"))):
                was = was if left else said[i][0]
                i += 1
        left.append(said[i])
        i += 1
    return left, was


def apart(part):
    """'…했다, …' · '…미뤄줘 / …'처럼 한 줄에 이어 적은 말을 나눈다. 뒤에 제 할 말이 없으면('…했다, 1월 5일까지') 한 마디로 둔다. 메모와 쌍점 뒤는 적은 글이라 나누지 않는다"""
    cuts, out, at = list(ENDED.finditer(part)), [], 0
    for i, m in enumerate(cuts):
        if re.search(r"[:：]|메모", part[at:m.start()]):
            break
        after = part[m.end():cuts[i + 1].start() if i + 1 < len(cuts) else len(part)]
        if CARRY.match(after) or DOES.search(after):
            out.append(part[at:m.start()])
            at = m.end()
    return out + [part[at:]]


def split(text):
    """말을 마디로 나눈다: 줄바꿈, 마침표·물음표·느낌표, '그리고', '…했다,'"""
    parts = re.split(r"[\r\n]+|(?<=[.!?。])\s+|\s+그리고\s+|\s*;\s*|(?<=[했됐였았었])고\s+", str(text or ""))
    parts = [re.sub(r"^\s*(그리고|또한|또)\s+", "", p).strip() for part in parts for p in apart(part or "")]
    return [p for p in parts if len(norm(p)) >= 2]


def used(ops):
    return {str(v) for op in ops for k, v in op.items() if k in ("번호", "앞", "뒤") and v}


def read(text, data, now):
    """글 → {'초안': [{'말', '일', '알림', '후보'}], '못 읽은 것': [마디]}"""
    drafts, lost, last = [], [], None
    for part in split(text):
        try:
            draft = one(part, data, now, last)
        except (model.Wrong, KeyError, IndexError, ValueError, TypeError, OverflowError):       # OverflowError = 셀 수 없이 먼 날짜
            draft = None
        if draft and draft["일"]:
            last = draft.pop("대상", None)                  # 줄을 더했거나 여럿을 다뤘으면 '그거'가 무엇인지 알 수 없다
            draft["후보"] = {no: alts for no, alts in draft["후보"].items() if no in used(draft["일"])}
            done = json.dumps(draft["일"], ensure_ascii=False)
            draft["알림"] += [note for value, note in draft.pop("날짜 덧말", []) if value in done and note not in draft["알림"]]
            drafts.append(draft)
        else:
            lost.append(part)
            last = None
    return {"초안": drafts, "못 읽은 것": lost}

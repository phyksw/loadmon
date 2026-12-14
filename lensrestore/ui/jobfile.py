# -*- coding: utf-8 -*-
"""Reading and changing the job file and the sensor file for the program's page (standard library only).

The page changes a few values without touching anything else: each value sits on its own line ('key: value'), and the comments of
that line and of the whole file stay as they were.  A key written as a comment in the template ('# materials: [...]') is switched on
in place.  Values are read with PyYAML when it is installed, otherwise with a small reader that knows the shape of the templates
(keys at the left edge and one level of keys below them)."""
import json
import re

# value name on the page: (block, key, kind); block None = a key at the left edge of the file
JOB_FIELDS = {
    "work": (None, "work", "text"),
    "sensor": (None, "sensor", "text"),
    "target_design": ("target", "design", "text"),
    "slim_design": ("slim", "design", "text"),
    "materials": (None, "materials", "list"),
    "mtf_lp_mm": ("spec", "mtf_lp_mm", "number"),
    "pass_ratio": ("spec", "pass_ratio", "number"),
    "goal_ratio": ("spec", "goal_ratio", "number"),
    "overshoot_limit_pct": ("spec", "overshoot_limit_pct", "number"),
    "side_lobe_clamp": ("restore", "side_lobe_clamp", "bool"),
    "strength": ("restore", "strength", "strength"),
    "device": ("compute", "device", "device"),
    "threads": ("compute", "threads", "int"),
    "minutes_per_stage": ("compute", "minutes_per_stage", "number"),
}
SENSOR_FIELDS = {
    "sensor_name": (None, "name", "text"),
    "pixel_pitch_um": (None, "pixel_pitch_um", "number"),
}
DEVICES = ("auto", "gpu", "cpu")
STRENGTHS = ("edge", "ramp")          # the same names and order as lensrestore.pipeline.STRENGTHS, the first is the default (the page imports nothing heavy)

KEY = re.compile(r"^(?P<indent>[ \t]*)(?P<key>[A-Za-z_][A-Za-z0-9_]*)[ \t]*:(?P<rest>(?:[ \t].*)?)$")
COMMENTED_KEY = re.compile(r"^(?P<indent>[ \t]*)#[ \t]?(?P<key>[A-Za-z_][A-Za-z0-9_]*)[ \t]*:(?P<rest>(?:[ \t].*)?)$")


class FormError(ValueError):
    """a value the page cannot write, said in words for the page"""


def comment_at(s, start=0):
    """index of the comment ('#') in s at or after start, or -1.  A '#' starts a comment when it follows a blank or starts the text;
    quoted text is skipped when the quote opens a value (after ':', '[', ',', '{', '-' or at the start)"""
    i, n, prev = start, len(s), ":"
    while i < n:
        ch = s[i]
        if ch in "\"'" and prev in ":[,{-":
            j = i + 1
            while j < n:
                if ch == '"' and s[j] == "\\":
                    j += 2
                    continue
                if s[j] == ch:
                    if ch == "'" and j + 1 < n and s[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            i, prev = j + 1, ch
            continue
        if ch == "#" and (i == start or s[i - 1] in " \t"):
            return i
        if ch not in " \t":
            prev = ch
        i += 1
    return -1


def _value_text(line, m):
    rest = line[m.start("rest"):]
    c = comment_at(rest)
    return (rest if c < 0 else rest[:c]).strip()


def _block_line(lines, block):
    """index of the line that opens a block ('block:' with nothing after it but a comment), or None"""
    for i, line in enumerate(lines):
        m = KEY.match(line)
        if m and not m.group("indent") and m.group("key") == block:
            if _value_text(line, m):
                raise FormError("작업 파일의 '%s' 가 한 줄 형식 ({...}) 이라 화면에서 고칠 수 없습니다. '파일 직접 고치기' 로 고치십시오." % block)
            return i
    return None


def _block_end(lines, lo):
    """first line after a block: the next line at the left edge that is neither blank nor a comment"""
    for i in range(lo, len(lines)):
        s = lines[i]
        if s.strip() and not s[0].isspace() and not s.startswith("#"):
            return i
    return len(lines)


def _child_indent(lines, lo, hi):
    for i in range(lo, hi):
        m = KEY.match(lines[i])
        if m and m.group("indent"):
            return m.group("indent")
    for i in range(lo, hi):
        m = COMMENTED_KEY.match(lines[i])
        if m and m.group("indent"):
            return m.group("indent")
    return "  "


def _region(lines, block, make=False):
    """(first line, end line, indent) of the keys of a block; None when the block is not there and make is False"""
    if block is None:
        return 0, len(lines), ""
    h = _block_line(lines, block)
    if h is None:
        if not make:
            return None
        while lines and not lines[-1].strip():
            lines.pop()
        lines.append("%s:" % block)
        return len(lines), len(lines), "  "
    hi = _block_end(lines, h + 1)
    return h + 1, hi, _child_indent(lines, h + 1, hi)


def _find(lines, lo, hi, indent, key, pattern):
    for i in range(lo, hi):
        m = pattern.match(lines[i])
        if m and m.group("indent") == indent and m.group("key") == key:
            return i, m
    return None, None


def set_value(lines, block, key, text):
    """write 'key: text' into lines (a list of lines without line ends; text is the value written as YAML), keeping the comment"""
    lo, hi, indent = _region(lines, block, make=True)
    i, m = _find(lines, lo, hi, indent, key, KEY)
    if i is not None:
        head = "%s%s: %s" % (indent, key, text)
        rest = lines[i][m.start("rest"):]
        c = comment_at(rest)
        if c >= 0:
            col = m.start("rest") + c
            head += " " * max(1, col - len(head)) + rest[c:]
        lines[i] = head
        return
    i, m = _find(lines, lo, hi, indent, key, COMMENTED_KEY)
    if i is not None:                            # the template's commented line is switched on in its place
        lines[i] = "%s%s: %s" % (indent, key, text)
        return
    at = hi
    if block is not None:                        # after the last indented line of the block (comments at the left edge follow)
        at = lo
        for j in range(lo, hi):
            if lines[j].strip() and lines[j][0].isspace():
                at = j + 1
    else:
        while at > 0 and not lines[at - 1].strip():
            at -= 1
    lines.insert(at, "%s%s: %s" % (indent, key, text))


def yaml_text(kind, v):
    """a value of the page written as YAML (text always quoted: file names may hold ':', '#' or spaces)"""
    if kind == "bool":
        return "true" if v else "false"
    if kind == "list":
        return "[" + ", ".join(json.dumps(str(x), ensure_ascii=False) for x in v) + "]"
    if kind == "int":
        return str(int(v))
    if kind == "number":
        return json.dumps(float(v)) if not float(v).is_integer() else str(int(float(v)))
    if kind in ("device", "strength"):
        return str(v)
    return json.dumps(str(v), ensure_ascii=False)


def check_value(name, kind, v):
    """the value from the page in its type; FormError with words for the page when it cannot be used"""
    label = {"mtf_lp_mm": "판정 주파수", "pass_ratio": "합격 비율", "goal_ratio": "목표 비율", "overshoot_limit_pct": "경계 옆 넘침 한도",
             "threads": "스레드 수", "minutes_per_stage": "한 단계 시간", "pixel_pitch_um": "화소 크기"}.get(name, name)
    if kind == "bool":
        if not isinstance(v, bool):
            raise FormError("%s: 켬 또는 끔" % label)
        return v
    if kind == "list":
        if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
            raise FormError("%s: 파일 이름 목록이어야 합니다" % label)
        return [x.strip() for x in v]
    if kind == "device":
        if v not in DEVICES:
            raise FormError("계산 장치: %s 가운데 하나" % ", ".join(DEVICES))
        return v
    if kind == "strength":
        if v not in STRENGTHS:
            raise FormError("복원 방식: %s 가운데 하나" % ", ".join(STRENGTHS))
        return v
    if kind in ("int", "number"):
        try:
            x = float(str(v).strip())
        except ValueError:
            raise FormError("%s: 숫자만 씁니다 (지금 %r)" % (label, v)) from None
        if x != x or x in (float("inf"), float("-inf")):
            raise FormError("%s: 숫자만 씁니다" % label)
        if kind == "int":
            if not x.is_integer() or x < 1:
                raise FormError("%s: 1 이상의 정수" % label)
            return int(x)
        if name in ("pass_ratio", "goal_ratio") and not 0.0 < x <= 1.5:              # the program's own range
            raise FormError("%s: 0 보다 크고 1.5 이하인 비율 (90 %% 는 0.90)" % label)
        if name == "minutes_per_stage" and x < 3.0:
            raise FormError("%s: 3 분 이상" % label)
        if x <= 0.0:
            raise FormError("%s: 0 보다 큰 값" % label)
        return x
    s = str(v).strip()
    if not s:
        raise FormError("%s: 비어 있습니다" % label)
    if "\n" in s or "\r" in s:
        raise FormError("%s: 한 줄로 씁니다" % label)
    return s


def _plain(text):
    """a value written as YAML -> a Python value (the small reader: quoted text, [a, b] lists, true/false, numbers, words)"""
    t = text.strip()
    if not t:
        return None
    if t[0] == '"':
        try:
            return json.loads(t)
        except ValueError:
            return t.strip('"')
    if t[0] == "'":
        return t[1:-1].replace("''", "'") if t.endswith("'") and len(t) > 1 else t[1:]
    if t[0] == "[" and t.endswith("]"):
        items, cur, q, i = [], "", None, 0
        body = t[1:-1]
        while i < len(body):
            ch = body[i]
            if q:
                if ch == "\\" and q == '"' and i + 1 < len(body):
                    cur += ch + body[i + 1]
                    i += 2
                    continue
                if ch == q:
                    q = None
                cur += ch
            elif ch in "\"'" and not cur.strip():
                q = ch
                cur += ch
            elif ch == ",":
                items.append(cur)
                cur = ""
            else:
                cur += ch
            i += 1
        if cur.strip():
            items.append(cur)
        return [_plain(x) for x in items if x.strip()]
    low = t.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    try:
        return int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        return t


def _read_small(text, fields):
    lines = text.splitlines()
    out = {}
    for name, (block, key, _) in fields.items():
        try:
            reg = _region(lines, block)
        except FormError:
            reg = None
        if reg is None:
            out[name] = None
            continue
        lo, hi, indent = reg
        i, m = _find(lines, lo, hi, indent, key, KEY)
        out[name] = None if i is None else _plain(_value_text(lines[i], m))
    return out


def read_values(text, fields):
    """{name: value or None} of the fields in a job or sensor file"""
    try:
        import yaml
    except Exception:  # noqa: BLE001  (not installed yet: the small reader)
        return _read_small(text, fields)
    try:
        doc = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        return _read_small(text, fields)
    if not isinstance(doc, dict):
        return {name: None for name in fields}
    out = {}
    for name, (block, key, _) in fields.items():
        d = doc if block is None else doc.get(block)
        out[name] = d.get(key) if isinstance(d, dict) else None
    return out


def own_materials(text):
    """the lenses (target, slim) whose block has its own materials: the program then uses that list, not the one the page edits"""
    try:
        import yaml
        doc = yaml.safe_load(text)
        return [r for r in ("target", "slim") if isinstance(doc, dict) and isinstance(doc.get(r), dict) and "materials" in doc[r]]
    except Exception:  # noqa: BLE001  (not installed, or the text does not read: the lines)
        pass
    lines = text.splitlines()
    out = []
    for r in ("target", "slim"):
        try:
            reg = _region(lines, r)
        except FormError:                                   # written on one line: {design: ..., materials: [...]}
            if re.search(r"(?m)^%s\s*:\s*\{.*\bmaterials\s*:" % r, text):
                out.append(r)
            continue
        if reg is not None and _find(lines, reg[0], reg[1], reg[2], "materials", KEY)[0] is not None:
            out.append(r)
    return out


def yaml_error(text):
    """'' when PyYAML reads the text (or is not installed), else where and why it cannot"""
    try:
        import yaml
    except Exception:  # noqa: BLE001
        return ""
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as ex:
        mark = getattr(ex, "problem_mark", None)
        where = " (%d 번째 줄)" % (mark.line + 1) if mark is not None else ""
        return "YAML 형식이 맞지 않습니다%s: %s" % (where, getattr(ex, "problem", None) or ex)
    return ""


def change(text, fields, values):
    """text with the given values written in (values: {name: value from the page}); FormError when one cannot be written"""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    want = {}
    for name, v in values.items():
        if name not in fields:
            raise FormError("모르는 항목: %s" % name)
        block, key, kind = fields[name]
        v = check_value(name, kind, v)
        set_value(lines, block, key, yaml_text(kind, v))
        want[name] = v
    out = newline.join(lines) + newline
    err = yaml_error(out)
    if err:
        raise FormError("고친 파일을 읽을 수 없습니다 (%s). '파일 직접 고치기' 로 고치십시오." % err)
    got = read_values(out, {n: fields[n] for n in want})
    for name, v in want.items():
        g = got.get(name)
        if fields[name][2] in ("device", "strength"):
            g = None if g is None else str(g).lower()
        if g != v and not (isinstance(v, float) and isinstance(g, (int, float)) and abs(g - v) < 1e-12):
            raise FormError("'%s' 를 파일에 쓰지 못했습니다 (파일의 모양이 양식과 다름). '파일 직접 고치기' 로 고치십시오." % name)
    return out

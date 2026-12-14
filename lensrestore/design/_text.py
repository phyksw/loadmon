# -*- coding: utf-8 -*-
"""Small text helpers shared by the readers: file decoding, number parsing, table printing."""
from __future__ import annotations

import math
import unicodedata
from pathlib import Path
from typing import Iterable, Sequence


def read_text_auto(path: str | Path) -> tuple[str, str]:
    """Read a design / catalog text file and return ``(text, encoding)``.

    Design programs write UTF-16 with a byte order mark (newer versions) or the ANSI code page of the PC (older
    versions); catalogs are usually ANSI.  Order tried: byte order marks, UTF-16 without mark (many zero bytes),
    strict UTF-8, then Latin-1 (never fails; non-ASCII characters only occur in titles and comments).
    """
    raw = Path(path).read_bytes()
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace"), "utf-16-le (BOM)"
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace"), "utf-16-be (BOM)"
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace"), "utf-8 (BOM)"
    head = raw[:4096]
    if len(head) >= 8:
        odd = head[1::2].count(0) / max(1, len(head[1::2]))
        even = head[0::2].count(0) / max(1, len(head[0::2]))
        if odd > 0.25 and even < 0.05:
            return raw.decode("utf-16-le", errors="replace"), "utf-16-le"
        if even > 0.25 and odd < 0.05:
            return raw.decode("utf-16-be", errors="replace"), "utf-16-be"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "ansi (latin-1)"


def to_float(token: str) -> float:
    """Number of a design file: accepts ``1.5D-3`` (Fortran exponent), ``INFINITY`` and a decimal comma."""
    t = token.strip().strip('"').strip("'")
    u = t.upper()
    if u in ("INFINITY", "INF", "+INFINITY", "+INF"):
        return math.inf
    if u in ("-INFINITY", "-INF"):
        return -math.inf
    u = u.replace("D", "E") if ("D" in u and "E" not in u) else u
    try:
        return float(u)
    except ValueError:
        if "," in u and "." not in u:
            return float(u.replace(",", "."))
        raise


def is_number(token: str) -> bool:
    try:
        to_float(token)
        return True
    except (ValueError, TypeError):
        return False


def display_width(s: str) -> int:
    """Width of a string in a fixed-pitch terminal (Hangul and other wide characters count 2)."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def pad(s: str, width: int, right: bool = False) -> str:
    gap = max(0, width - display_width(s))
    return (" " * gap + s) if right else (s + " " * gap)


def format_table(header: Sequence[str], rows: Iterable[Sequence[str]], right: Sequence[bool] | None = None) -> list[str]:
    """Plain text table with a rule under the header; columns aligned by display width."""
    rows = [list(map(str, r)) for r in rows]
    n = len(header)
    w = [display_width(h) for h in header]
    for r in rows:
        for i in range(n):
            w[i] = max(w[i], display_width(r[i]))
    right = list(right) if right is not None else [False] + [True] * (n - 1)
    out = ["  ".join(pad(h, w[i], right[i]) for i, h in enumerate(header)).rstrip(),
           "  ".join("-" * w[i] for i in range(n))]
    for r in rows:
        out.append("  ".join(pad(r[i], w[i], right[i]) for i in range(n)).rstrip())
    return out


def fnum(v: float | None, digits: int = 4) -> str:
    """Number for the printed sheet; ``-`` when missing."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    if isinstance(v, float) and math.isinf(v):
        return "무한대" if v > 0 else "-무한대"
    return f"{v:.{digits}f}"

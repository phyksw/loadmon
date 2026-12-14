# -*- coding: utf-8 -*-
"""Reader of sequential lens files of the second common text format (command sequences, extension ``.seq``).

The reference manual of that program is not public.  The commands below were checked against public teaching
material, the import description of another design program and open-source readers / converters; points with a
weaker basis are reported as "unverified keyword" in the import notes (list at the end of this docstring).

Text rules: ``!`` starts a comment, ``;`` separates commands on a line, a line ending in ``&`` continues on the
next line, names with special characters are quoted.  The first word of a command is its name.  A surface
qualifier (``S3``, ``SO`` object, ``SI`` image, ``SS`` stop, ``SI-1``, ``S2..5``) directs a command to those
surfaces; without it the command acts on the surface entered last.  Field, wavelength and zoom qualifiers (``F2``,
``W3``, ``Z1``) may stand before or after it, in any order; a qualifier the command does not use is reported.  The
last word of a glass command is always the glass name (``GLA F2`` is the glass F2).  A later command replaces what
an earlier one set, as in the design program.

Commands read
    RDM [Y|N]            surface lines give radii (Y, also without argument) or curvatures (N; also when the
                         command is absent)
    LEN [NEW]            new lens;  TITLE / TIT 'text';  DIM M|C|I  lens unit (mm, cm, inch);
                         DDM M|C|I  default unit: it is the unit of a file that has no DIM
    EPD v | FNO v | NA v | NAO v     entrance pupil diameter, image F-number, image / object numerical aperture
    WL w1 w2 ...  [nm];  WTW weights;  REF k  reference wavelength number
    XAN YAN [deg] | XOB YOB | XIM YIM (paraxial image height) | XRI YRI (real image height);  WTF weights
    VUX VLX VUY VLY      fraction of the pupil radius cut off on the upper / lower side in x / y, per field: the
                         pupil is the paraxial entrance pupil (radius from EPD or FNO) around the chief ray of the
                         field, in a plane across the axis, each half cut by its own factor; rays are not aimed at the
                         stop, and the stop is a clear aperture like the others (its CIR blocks rays)
    CRA [Sk] [Wn] [Fm] x y   the chief ray of field m (every field without F) at wavelength n (every wavelength
                         without W) passes the point (x, y) of surface k (the stop without S); without CRA the chief
                         ray passes the centre of the stop.  Read before and after GO
    WID [Y|N]            wide-angle mode: rays aimed at the real stop and the vignetting factors taken in stop
                         coordinates (unverified)
    SO | S | SI  a t [glass]   object / next / image surface: radius (or curvature), thickness, glass
    Sk a t [glass]             the same for surface number k;  INS Sk[..j] inserts empty surfaces
    STO [Sk]             stop surface;   SLB 'label'
    THI, RDY, CUY, GLA (GL1)   thickness, radius, curvature, glass of a surface
    CIR [EDG|OBS|HOL] r  circular clear aperture (blocks rays), mechanical edge (information), obscuration
    CON, ASP, K, A B C D E F G H J      conic constant and even asphere terms r^4 ... r^20
    SPH                  the surface is a sphere again: a conic constant, asphere terms and special surface data
                         given before it are dropped (reported)
    SPS ODD | QCN | QBF [nradius]       special surface (a value after the type is the normalisation radius;
                                        a further value other than 0 stops);  RNR  back to the default radius
    SCO name v [name v ...] | SCO Cn v [v ...] | SCO Ci..j v ...     special surface coefficients: by name
                         (K, NRADIUS, QC4 ... QC30, QB4 ... QB30, AR1 ... AR30) or by number, several on one line
    PRV ... PWL w ... 'name' n ... END  private catalog: index of each glass at the PWL wavelengths [nm]
    PIM                  the image plane sits at the paraxial focus (reference wavelength) + thickness of SI
    GO                   end of the lens data.  Of the commands after it only CRA is read; the others (such as
                         the settings of an optimisation) do not change the lens and are listed in the notes

Glass: ``NAME_CATALOG`` or ``NAME`` (catalog or private catalog), a fictitious glass ``nnn.vvv`` (n_d = 1.nnn,
V_d = vv.v; more digits allowed) or ``n:v``, ``AIR``.

Reported and not applied: GLB, RET (a surface placed relative to another surface; the thicknesses are read in
file order, which need not be where the design program puts the surface), GL2, apertures that are not circular (REX REY ELX ELY), aperture decentres (ADX ADY).

Out of scope (the import stops): mirrors (REFL), decentres and tilts (XDE YDE ZDE ADE BDE CDE not zero),
zoom positions (ZOO), non-sequential surfaces (NSS), gratings / holograms / diffractive surfaces (DIF, GRT, HOE,
DOE), toroids and cylinders (CYL, XTO, YTO, AAS), other special surfaces (SPS XYP, ZRN, ...), private glasses
given by a formula.

Special surface coefficients (a later value replaces an earlier one, also between the names of one quantity; a
quantity given by name and by number with different values stops the import, because the number layout is
unverified; unknown names and numbers stop it only when their value is not zero)
    SPS ODD   K or C1 = conic constant;  AR<n> or C(n+1) = coefficient of r^n (n = 1 ... 30);  C32 = number of
              terms;  a normalisation radius (NRADIUS or the SPS line) of 1 is accepted (no effect), another value
              stops the import
    SPS QCN   K or C1 = conic constant;  NRADIUS (also NRAD, NORMRADIUS, or the value on the SPS line) =
              normalisation radius, a finite value above 0 (it has no number);  QC<n> or C(n/2 + 2) = coefficient of
              order n = 4, 6, ..., 30, that is C4 ... C17 = a_0 ... a_13;  C2, C3 and numbers above C17 stop the
              import when not zero.  Without a normalisation radius the clear aperture radius (CIR) is used, as the
              design program does by default; without CIR as well, the largest ray height on the surface (rim of the
              vignetted pupil of every field, every wavelength: how default clear apertures are found).  A surface
              without Q terms needs no radius.
    SPS QBF   the same with QB<n>; the conic constant must be 0

Unverified points (most common reading implemented, reported when they occur)
    SPS ODD   names from a copy of the program's manual, numbers from the manual of a program that reads the same
              files (both public only in parts)
    SPS QCN / QBF   names (K, NRADIUS, QC4 ... QC30, QB4 ... QB30) from a copy of the program's manual; numbers
              C4 ... C17 from a file the design program wrote (its 30th-order term is C17, its radius is written by
              name); the program's own number table was not seen
    NRADIUS default without CIR   the largest ray height of the traced beam (the program's own rule is not public)
    ``n:v``   fictitious glass given as index : Abbe number
    CIR EDG   mechanical edge that does not block rays;  FNO / NA for a finite object distance (read as the
              paraxial working F-number);  LEN NEW / INS / numbered surface lines (interactive style)
    DDM       unit of the lens when the file has no DIM (reported when it is not mm);  SPH after asphere data
    WID       rays aimed at the real stop, vignetting factors in stop coordinates (a file without WID is read the
              way public descriptions of the program give it: entrance pupil, factors around the chief ray)
    CRA       the third value on, when not zero (not used, reported)
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Iterator, Optional

from ._finish import (UNIT_MM, GlassRequest, ReadOptions, apply_pim, finish, resolve_materials, scale_surface)
from ._text import is_number, read_text_auto, to_float
from .materials import GlassLibrary
from .model import (INFINITE_THICKNESS, ApertureSpec, DesignError, FieldSpec, ImportNotes, LensDesign,
                    OutOfScopeError, RayTraceError, Surface, attach_notes)

_TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"|[^\s,]+")
_QUAL = re.compile(r"^S(O|I|S|\d+)([+-]\d+)?(\.\.(I|\d+)([+-]\d+)?)?$", re.I)
_FQUAL = re.compile(r"^[FWZ]\d+$", re.I)
_ASP_LETTERS = "ABCDEFGHJ"                      # r^4 ... r^20 (there is no I)
_FIELD_CMDS = {"XAN": ("angle", "x"), "YAN": ("angle", "y"), "XOB": ("object_height", "x"),
               "YOB": ("object_height", "y"), "XIM": ("paraxial_image_height", "x"),
               "YIM": ("paraxial_image_height", "y"), "XRI": ("real_image_height", "x"),
               "YRI": ("real_image_height", "y")}
_DECENTER = ("XDE", "YDE", "ZDE", "ADE", "BDE", "CDE")
_OUT_OF_SCOPE = {"NSS": "비순차 면 (NSS)", "DIF": "회절면 (DIF)", "GRT": "회절 격자 (GRT)", "HOE": "홀로그램 (HOE)",
                 "DOE": "회절 광학 소자 (DOE)", "CYL": "원통면 (CYL)", "XTO": "토로이드 (XTO)", "YTO": "토로이드 (YTO)",
                 "AAS": "비회전대칭 비구면 (AAS)", "REFL": "거울 (REFL)", "TIRO": "전반사 면 (TIRO)",
                 "GRO": "회절 격자 (GRO)", "GRS": "회절 격자 (GRS)", "HCO": "회절 위상 계수 (HCO)"}
#: optimisation control codes and other commands that do not change the lens
_CONTROL = {"CCY", "THC", "GLC", "CCX", "KC", "AC", "BC", "CC", "DC", "EC", "FC", "GC", "HC", "JC", "IC", "CUF",
            "CCF", "SCC", "PIK", "DAR", "BEN", "REV", "INI", "CWL", "POL", "CA", "RMD", "MNC",
            "MXC", "PTZ", "VIG", "TEL", "AFO", "MFR", "NFR", "INT", "PWF", "PXF", "PYF", "PUI",
            "PUX", "PUY", "ADC", "BDC", "CDC", "XDC", "YDC", "ZDC", "CUM", "THM"}
#: length of one lens unit in millimetres
_UNITS = {"M": 1.0, "C": UNIT_MM["CM"], "I": UNIT_MM["IN"]}
_SPS_READ = ("ODD", "QCN", "QBF")
_SPS_ALIAS = {"QCON": "QCN", "QBFS": "QBF", "ODD30": "ODD"}
_NRADIUS_NAMES = ("NRADIUS", "NRAD", "NORMRADIUS")
_SCO_NUM = re.compile(r"^C(\d+)$", re.I)
_SCO_RANGE = re.compile(r"^C(\d+)\.\.C?(\d+)$", re.I)
_SCO_MAX = 32                                   # highest coefficient number of the layout
_Q_FIRST, _Q_LAST = 4, 17                       # SPS QCN / QBF: C4 ... C17 = a_0 ... a_13 (orders 4, 6, ..., 30)
_Q_NAME = re.compile(r"^(QC|QB)(\d+)$")
_NAME_CMDS = ("GLA", "GL1", "GL2")              # the last word is a name (there is a glass called F2)
_F_CMDS = set(_FIELD_CMDS) | {"WTF", "VUX", "VLX", "VUY", "VLY"}   # commands that use a field qualifier
_W_CMDS = {"WL", "WTW"}                         # commands that use a wavelength qualifier
#: lens data commands read here: a field or wavelength qualifier on them is reported as ignored
_LENS_CMDS = ({"STO", "THI", "RDY", "CUY", "RDX", "CUX", "GLA", "GL1", "CIR", "K", "SPS", "SCO", "RNR", "EPD", "FNO",
               "NA", "NAO", "REF", "DIM", "PIM"} | set(_ASP_LETTERS) | set(_DECENTER))
_MAX_QUAL = 1000                                # largest field / wavelength / zoom number read


def sco_pairs(args: list[str], ln: int) -> list[tuple[str, float]]:
    """(coefficient key, value) of the words of an SCO command (the surface qualifier already removed).

    ``K 0.1 NRADIUS 1.2 QC4 1e-3`` (names, several pairs on one line), ``C3 0.1`` (number), ``C3 0.1 0.2`` (the
    next numbers C3, C4), ``C3..5 0.1 0.2 0.3`` (a range: one value per number, or one value for all)."""
    out: list[tuple[str, float]] = []
    i = 0
    while i < len(args):
        key = args[i].upper()
        if is_number(key):
            raise DesignError(f"{ln}번째 줄: SCO 명령의 값 {args[i]} 앞에 계수 이름이나 번호가 없습니다.")
        j = i + 1
        vals: list[float] = []
        while j < len(args) and is_number(args[j]):
            vals.append(to_float(args[j]))
            j += 1
        if not vals:
            raise DesignError(f"{ln}번째 줄: SCO 계수 {args[i]} 에 값이 없습니다.")
        rng, one = _SCO_RANGE.match(key), _SCO_NUM.match(key)
        if rng:
            a, b = int(rng.group(1)), int(rng.group(2))
            if b < a:
                raise DesignError(f"{ln}번째 줄: SCO 번호 범위 {args[i]} 가 거꾸로입니다.")
            if a < 1 or b > _SCO_MAX:
                raise DesignError(f"{ln}번째 줄: SCO 번호 범위 {args[i]} 가 계수 번호 C1 ... C{_SCO_MAX} 밖입니다.")
            if len(vals) == 1:
                vals = vals * (b - a + 1)
            if len(vals) != b - a + 1:
                raise DesignError(f"{ln}번째 줄: SCO 번호 범위 {args[i]} 에 값이 {len(vals)}개 있습니다 "
                                  f"({b - a + 1}개나 1개여야 함).")
            out += [(f"C{a + t}", v) for t, v in enumerate(vals)]
        elif one:
            a = int(one.group(1))
            out += [(f"C{a + t}", v) for t, v in enumerate(vals)]
        else:
            if len(vals) != 1:
                raise DesignError(f"{ln}번째 줄: SCO 계수 {args[i]} 에 값이 {len(vals)}개 있습니다 (1개여야 함).")
            out.append((key, vals[0]))
        i = j
    return out


def _strip_comment(line: str) -> str:
    q = ""
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = ""
        elif ch in "'\"":
            q = ch
        elif ch == "!":
            return line[:i]
    return line


def _split_semicolons(line: str) -> list[str]:
    out, cur, q = [], [], ""
    for ch in line:
        if q:
            cur.append(ch)
            if ch == q:
                q = ""
        elif ch in "'\"":
            q = ch
            cur.append(ch)
        elif ch == ";":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def commands(text: str) -> Iterator[tuple[int, list[str]]]:
    """(line number, tokens) of every command of a sequence text."""
    buf, start = "", 0
    for i, raw in enumerate(text.splitlines(), 1):
        line = _strip_comment(raw).rstrip()
        if line.endswith("&"):
            buf += line[:-1] + " "
            start = start or i
            continue
        full, ln = buf + line, start or i
        buf, start = "", 0
        for seg in _split_semicolons(full):
            tok = _TOKEN.findall(seg)
            if tok:
                yield ln, tok
    if buf.strip():
        for seg in _split_semicolons(buf):
            tok = _TOKEN.findall(seg)
            if tok:
                yield start, tok


def _unquote(t: str) -> str:
    return t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"" else t


def fictitious_glass(token: str) -> Optional[tuple[float, float, str]]:
    """(n_d, V_d, form) of a fictitious glass token, or None.  Forms: ``nnn.vvv`` and ``n:v``."""
    if re.fullmatch(r"\d+\.\d+", token):
        a, b = token.split(".")
        b = (b + "000")[:max(3, len(b))]
        return float("1." + a), float(b[:2] + "." + b[2:]), "nnn.vvv"
    if re.fullmatch(r"\d*\.?\d+:\d*\.?\d+", token):
        a, b = token.split(":")
        return float(a), float(b), "n:v"
    return None


def _blank(role: str = "surface") -> dict:
    # nr: (normalisation radius, where it was written)
    return {"role": role, "cv": 0.0, "thi": 0.0, "glass": None, "stop": False, "k": 0.0, "asp": {}, "sps": None,
            "sco": {}, "nr": None, "cir": None, "edg": None, "obs": [], "label": "", "warn": []}


def parse_seq(text: str, library: Optional[GlassLibrary] = None, options: Optional[ReadOptions] = None,
              name: str = "lens", source_file: str = "") -> LensDesign:
    """Build a ``LensDesign`` from the text of a command sequence."""
    notes = ImportNotes()
    try:
        return _parse_seq(text, library, options, name, source_file, notes)
    except DesignError as e:                                    # what was read up to the stop goes with the message
        attach_notes(e, notes)
        raise


def _parse_seq(text: str, library: Optional[GlassLibrary], options: Optional[ReadOptions], name: str,
               source_file: str, notes: ImportNotes) -> LensDesign:
    options = options or ReadOptions()
    library = (library or GlassLibrary()).child()
    rdm: Optional[bool] = None
    unit, unit_name = 1.0, "M"
    unit_cmd, default_unit, dim_seen = "DIM", None, False       # DDM: the unit of a file without DIM
    default_unit_at = (0, "")                                   # line and word of that DDM
    title = name
    aperture: Optional[ApertureSpec] = None
    aperture_seen: list[str] = []
    wl_nm: list[float] = []
    wtw: list[float] = []
    ref: Optional[int] = None
    fdata: dict[str, list[float]] = {}
    field_kind: Optional[str] = None
    vig: dict[str, list[float]] = {}
    wtf: list[float] = []
    pim = False
    surfs: list[dict] = []
    cur: Optional[int] = None
    have_image = False
    in_prv = False
    pwl: list[float] = []
    private: list[str] = []
    temperature = pressure = None
    interactive = False
    after_go = False                                            # the lens data ended (GO)
    cra_lines: list[tuple[int, list[str]]] = []                 # CRA lines: (line, words after the command)
    after_go_skipped: list[str] = []                            # other commands after GO (not lens data)
    wide: Optional[bool] = None                                 # WID: rays aimed at the real stop

    def image_index() -> int:
        if not have_image:
            raise DesignError("상면(SI)이 정의되기 전에 상면을 가리키는 명령이 있습니다.")
        return len(surfs) - 1

    def targets(q: Optional[str], ln: int) -> list[int]:
        """Surface indices a qualifier points to (None = the current surface)."""
        if q is None:
            if cur is None:
                raise DesignError(f"{ln}번째 줄: 면이 아직 없는데 면에 대한 명령이 있습니다.")
            return [cur]
        m = _QUAL.match(q)

        def one(code: str, off: Optional[str]) -> int:
            code = code.upper()
            if code == "O":
                i = 0
            elif code == "I":
                i = image_index()
            elif code == "S":
                st = [j for j, s in enumerate(surfs) if s["stop"]]
                if not st:
                    raise DesignError(f"{ln}번째 줄: 조리개 면(SS)을 가리키는데 조리개가 아직 없습니다.")
                i = st[0]
            else:
                i = int(code)
            return i + (int(off) if off else 0)

        a = one(m.group(1), m.group(2))
        b = one(m.group(4), m.group(5)) if m.group(3) else a
        idx = list(range(a, b + 1))
        if not idx or idx[0] < 0 or idx[-1] >= len(surfs):
            raise DesignError(f"{ln}번째 줄: 없는 면을 가리킵니다 ({q}).")
        return idx

    def place(q: Optional[str], ln: int) -> str:
        """'면 3 (12번째 줄)': the surfaces a command acts on, for messages."""
        try:
            idx = targets(q, ln)
        except DesignError:
            idx = []
        return (f"면 {', '.join(str(i) for i in idx)}" if idx else "면 ?") + f" ({ln}번째 줄)"

    def set_radius(i: int, v: float, src: str) -> None:
        """Normalisation radius given by name (SCO NRADIUS, NRAD, the value on the SPS line): the later one counts."""
        old = surfs[i]["nr"]
        if old is not None and old[0] != v:
            notes.info(f"면 {i}: 정규화 반지름이 다시 적혀 있어 나중 값 {v:g} ({src}) 를 썼습니다 "
                       f"(앞의 값 {old[0]:g}, {old[1]}). 설계 프로그램도 나중 명령을 씁니다.")
        surfs[i]["nr"] = (v, src)

    def curvature(v: float, radius_mode: Optional[bool]) -> float:
        if radius_mode:
            return 0.0 if v == 0.0 else 1.0 / v
        return v

    def new_surface(role: str) -> int:
        nonlocal have_image
        s = _blank(role)
        if role == "image":
            surfs.append(s)
            have_image = True
            return len(surfs) - 1
        if have_image:
            surfs.insert(len(surfs) - 1, s)
            return len(surfs) - 2
        surfs.append(s)
        return len(surfs) - 1

    def set_data(i: int, args: list[str], ln: int) -> None:
        vals = [a for a in args]
        if vals and is_number(vals[0]):
            surfs[i]["cv"] = curvature(to_float(vals[0]), rdm)
        if len(vals) > 1 and is_number(vals[1]):
            surfs[i]["thi"] = to_float(vals[1])
        for g in vals[2:]:
            if g.upper() in ("REFL", "TIRO"):
                raise OutOfScopeError(f"면 {i} ({ln}번째 줄)", _OUT_OF_SCOPE["REFL"])
            if g.upper() in ("REFR",):
                continue
            surfs[i]["glass"] = _unquote(g)
            break

    for ln, tok in commands(text):
        cmd = tok[0].upper()
        args = tok[1:]
        if in_prv:
            if cmd == "END":
                in_prv = False
            elif cmd == "PWL":
                pwl = [to_float(a) for a in args if is_number(a)]
            else:
                gname = _unquote(tok[0])
                vals = [a for a in args]
                if not vals or not all(is_number(a) for a in vals):
                    raise OutOfScopeError(f"사설 카탈로그의 재질 {gname} ({ln}번째 줄)",
                                          "굴절률 표가 아닌 식으로 정의한 사설 재질")
                if len(vals) != len(pwl):
                    raise DesignError(f"{ln}번째 줄: 사설 재질 {gname} 의 굴절률 개수({len(vals)})가 "
                                      f"PWL 파장 개수({len(pwl)})와 다릅니다.")
                library.add_table(gname, [w * 1e-3 for w in pwl], [to_float(a) for a in vals],
                                  source="설계 파일의 사설 카탈로그")
                private.append(gname)
            continue
        if cmd == "GO":
            after_go = True
            continue
        if after_go:
            # after the lens data the design program saves the reference ray definitions of the fields (CRA: the point
            # each chief ray passes) and the optimisation data; only CRA describes the lens as it is used
            if cmd == "CRA":
                cra_lines.append((ln, args))
            elif cmd not in after_go_skipped:
                after_go_skipped.append(cmd)
            continue
        if cmd == "TITLE":
            cmd = "TIT"
        # ---- surface entry
        if cmd in ("SO", "S", "SI") or re.fullmatch(r"S\d+", cmd):
            if rdm is None:
                rdm = False
                notes.warning("RDM 명령이 없어 면의 첫 값을 곡률(1/반지름)로 읽었습니다. 반지름으로 적힌 파일이면 "
                              "맨 앞에 RDM 을 넣어 주세요.")
            if cmd == "SO":
                if surfs and surfs[0]["role"] == "object":
                    cur = 0
                else:
                    surfs.insert(0, _blank("object"))
                    cur = 0
            elif cmd == "SI":
                cur = len(surfs) - 1 if have_image else new_surface("image")
            elif cmd == "S":
                cur = new_surface("surface")
            else:
                k = int(cmd[1:])
                interactive = True
                if not surfs:
                    surfs.append(_blank("object"))
                    surfs[0]["thi"] = INFINITE_THICKNESS
                while k >= len(surfs) - (1 if have_image else 0):
                    new_surface("surface")
                cur = k
            set_data(cur, args, ln)
            continue
        q: Optional[str] = None                                 # surface qualifier
        fq: dict[str, str] = {}                                 # field / wavelength / zoom qualifier by its letter
        while args and cmd not in ("TIT", "SLB"):               # in any order
            a = args[0]
            if q is None and _QUAL.match(a):
                q = a
            elif _FQUAL.match(a) and not (cmd in _NAME_CMDS and len(args) == 1):   # GLA F2: the glass F2
                letter = a[0].upper()
                if letter in fq:
                    raise DesignError(f"{ln}번째 줄: 같은 종류의 한정어 {fq[letter]} 와 {a.upper()} 가 함께 있습니다.")
                if not 1 <= int(a[1:]) <= _MAX_QUAL:
                    raise DesignError(f"{ln}번째 줄: 한정어 {a.upper()} 의 번호가 범위 (1 ... {_MAX_QUAL}) 밖입니다.")
                fq[letter] = a.upper()
            else:
                break
            args = args[1:]
        if "Z" in fq and int(fq["Z"][1:]) > 1:
            raise OutOfScopeError(f"{ln}번째 줄", "줌 위치 (다중 구성)")
        unused = [w for c, w in fq.items() if (c == "F" and cmd not in _F_CMDS) or (c == "W" and cmd not in _W_CMDS)]
        if unused and cmd in _LENS_CMDS:
            notes.warning(f"{ln}번째 줄: {cmd} 명령에 쓰이지 않는 한정어 {', '.join(unused)} 는 무시했습니다.")
        nums = [to_float(a) for a in args if is_number(a)]

        if cmd == "RDM":
            rdm = not (args and args[0].upper().startswith("N"))
        elif cmd == "LEN":
            surfs, cur, have_image = [], None, False
            if args and args[0].upper() == "NEW":
                interactive = True
                surfs.append(_blank("object"))
                surfs[0]["thi"] = INFINITE_THICKNESS
                surfs.append(_blank("surface"))
                surfs[1]["stop"] = True
                new_surface("image")
        elif cmd == "TIT":
            title = _unquote(" ".join(args)) if args else name
        elif cmd == "DIM":
            unit_name = args[0].upper()[:1] if args else "M"
            unit = _UNITS.get(unit_name)
            if unit is None:
                raise DesignError(f"{ln}번째 줄: 알 수 없는 길이 단위 DIM {args[0]}")
            dim_seen = True                                     # DIM decides, wherever DDM stands
        elif cmd == "DDM":
            word = args[0].upper()[:1] if args else "M"
            default_unit, default_unit_at = word, (ln, args[0] if args else "M")     # judged below: DIM decides
        elif cmd in ("EPD", "FNO", "NA", "NAO"):
            if not nums:
                continue
            aperture = ApertureSpec({"EPD": "epd", "FNO": "image_fno", "NA": "image_na", "NAO": "object_na"}[cmd],
                                    nums[0])
            aperture_seen.append(cmd)
        elif cmd == "WL":
            wl_nm = _set_list(wl_nm, fq.get("W"), nums)
        elif cmd == "WTW":
            wtw = _set_list(wtw, fq.get("W"), nums)
        elif cmd == "REF":
            ref = int(nums[0]) if nums else None
        elif cmd in _FIELD_CMDS:
            kind, axis = _FIELD_CMDS[cmd]
            if field_kind is not None and kind != field_kind:
                notes.warning(f"화각 정의 종류가 섞여 있습니다 ({field_kind}, {kind}). 마지막 것을 씁니다.")
                fdata = {}
            field_kind = kind
            fdata[axis] = _set_list(fdata.get(axis, []), fq.get("F"), nums)
        elif cmd == "WTF":
            wtf = _set_list(wtf, fq.get("F"), nums)
        elif cmd in ("VUX", "VLX", "VUY", "VLY"):
            vig[cmd] = _set_list(vig.get(cmd, []), fq.get("F"), nums)
        elif cmd == "PIM":
            pim = not (args and args[0].upper().startswith("N"))
        elif cmd == "TEM":
            temperature = nums[0] if nums else None
        elif cmd == "PRE":
            pressure = nums[0] / 760.0 if nums else None        # mm Hg -> atm
        elif cmd == "PRV":
            in_prv = True
        elif cmd == "ZOO":
            if nums and nums[0] > 1:
                raise OutOfScopeError(f"{ln}번째 줄", f"줌 위치 {int(nums[0])}개 (다중 구성)")
        elif cmd == "INS":
            interactive = True
            if q is None:
                raise DesignError(f"{ln}번째 줄: INS 명령에 면 번호가 없습니다.")
            m = _QUAL.match(q)
            a = int(m.group(1)) if m.group(1).isdigit() else None
            b = int(m.group(4)) if m.group(3) and m.group(4).isdigit() else a
            if a is None:
                raise DesignError(f"{ln}번째 줄: INS 명령의 면 번호를 읽지 못했습니다 ({q}).")
            for k in range(a, b + 1):
                surfs.insert(min(k, len(surfs) - (1 if have_image else 0)), _blank("surface"))
        elif cmd == "STO":
            for s in surfs:
                s["stop"] = False
            surfs[targets(q, ln)[0]]["stop"] = True
        elif cmd == "SLB":
            if cur is not None and args:
                surfs[cur]["label"] = _unquote(args[0])
        elif cmd == "THI":
            if nums:
                for i in targets(q, ln):
                    surfs[i]["thi"] = nums[0]
        elif cmd in ("RDY", "CUY", "RDX", "CUX"):
            if nums:
                for i in targets(q, ln):
                    surfs[i]["cv"] = curvature(nums[0], cmd.startswith("RD"))
        elif cmd in ("GLA", "GL1"):
            if args:
                if args[0].upper() in ("REFL", "TIRO"):
                    raise OutOfScopeError(f"{ln}번째 줄", _OUT_OF_SCOPE["REFL"])
                for i in targets(q, ln):
                    surfs[i]["glass"] = _unquote(args[0])
        elif cmd == "CIR":
            word = next((a.upper() for a in args if a.upper() in ("EDG", "OBS", "HOL", "CLR")), "CLR")
            if nums:
                for i in targets(q, ln):
                    if word == "EDG":
                        surfs[i]["edg"] = nums[0]
                        notes.unverified("CIR EDG", "기계적 가장자리(광선을 막지 않음)로 읽었습니다.")
                    elif word == "OBS":
                        surfs[i]["obs"].append(nums[0])
                    elif word == "HOL":
                        surfs[i]["warn"].append("구멍(CIR HOL)")
                    else:
                        surfs[i]["cir"] = nums[0]
        elif cmd in ("REX", "REY", "ELX", "ELY", "REC", "ELL"):
            for i in targets(q, ln):
                surfs[i]["warn"].append(f"원형이 아닌 조리개 ({cmd})")
        elif cmd in ("ADX", "ADY"):
            if nums and nums[0] != 0.0:
                for i in targets(q, ln):
                    surfs[i]["warn"].append(f"조리개 중심 이동 ({cmd} {nums[0]:g})")
        elif cmd in ("ASP", "CON"):
            pass                                                # the coefficients decide the surface type
        elif cmd == "SPH":                                      # a sphere again: what belongs to other profiles goes
            if q is not None or cur is not None:
                for i in targets(q, ln):
                    sd = surfs[i]
                    gone = (["코닉 상수"] if sd["k"] != 0.0 else []) \
                        + (["비구면 계수"] if any(v != 0.0 for v in sd["asp"].values()) else []) \
                        + (["특수 면 자료"] if sd["sps"] is not None or sd["sco"] or sd["nr"] is not None else [])
                    sd["k"], sd["asp"], sd["sps"], sd["sco"], sd["nr"] = 0.0, {}, None, {}, None
                    if gone:
                        notes.unverified("SPH", f"면 {i} ({ln}번째 줄): SPH 명령이 앞서 준 {', '.join(gone)} 를 지워 "
                                                f"구면으로 읽었습니다 (나중 명령이 면 종류를 정함).")
        elif cmd == "K":
            if nums:
                for i in targets(q, ln):
                    surfs[i]["k"] = nums[0]
        elif len(cmd) == 1 and cmd in _ASP_LETTERS:
            if nums:
                for i in targets(q, ln):
                    surfs[i]["asp"][cmd] = nums[0]
        elif cmd == "SPS":
            words = [a.upper() for a in args if not is_number(a)]
            kind = _SPS_ALIAS.get(words[0], words[0]) if words else ""
            if kind not in _SPS_READ:
                raise OutOfScopeError(place(q, ln), f"지원하지 않는 특수 면 (SPS {kind})")
            if any(v != 0.0 for v in nums[1:]):
                raise DesignError(f"{place(q, ln)}: SPS {kind} 뒤의 값 {' '.join(f'{v:g}' for v in nums)} 가운데 첫 값 "
                                  f"(정규화 반지름) 뒤의 값은 뜻을 몰라, 면 모양을 잘못 읽지 않도록 멈춥니다.")
            for i in targets(q, ln):
                surfs[i]["sps"] = kind
                if nums:                                        # SPS QCN 1.2: the normalisation radius (ODD: only 1)
                    set_radius(i, nums[0], f"SPS 줄의 값, {ln}번째 줄")
        elif cmd == "SCO":
            if not args:
                raise DesignError(f"{ln}번째 줄: SCO 명령을 읽지 못했습니다: {' '.join(tok)}")
            pairs = sco_pairs(args, ln)
            for i in targets(q, ln):
                for key, v in pairs:
                    if key in _NRADIUS_NAMES:
                        set_radius(i, v, f"SCO {key}, {ln}번째 줄")
                    else:
                        surfs[i]["sco"][key] = v
        elif cmd == "RNR":
            for i in targets(q, ln):
                surfs[i]["nr"] = None                           # back to the default normalisation radius
        elif cmd in _DECENTER:
            if nums and nums[0] != 0.0:
                raise OutOfScopeError(place(q, ln), f"기울기나 중심 이동 ({cmd} {nums[0]:g})")
        elif cmd == "RMD" and args and args[0].upper() in ("REFL", "TIRO"):
            raise OutOfScopeError(place(q, ln), _OUT_OF_SCOPE["REFL"])
        elif cmd in _OUT_OF_SCOPE:
            raise OutOfScopeError(place(q, ln), _OUT_OF_SCOPE[cmd])
        elif cmd == "WID":
            wide = not (args and args[0].upper().startswith("N"))
        elif cmd == "CRA":                                      # before GO as well
            cra_lines.append((ln, tok[1:]))
        elif cmd in _CONTROL or (len(cmd) == 2 and cmd[1] == "C" and cmd[0] in _ASP_LETTERS):
            notes.ignore(cmd)
        elif cmd in ("GLB", "RET"):                             # named: the surface that carries the command
            notes.warning(f"{place(None, ln)}: 다른 면을 기준으로 면을 놓는 명령 ({cmd}) 은 읽지 않았습니다. 면 사이 "
                          f"두께는 파일에 적힌 순서대로 읽었으니, 전체 길이와 초점거리를 설계 프로그램의 값과 견줘 주세요.")
        elif cmd == "GL2":
            notes.warning(f"{ln}번째 줄: 둘째 재질 지정(GL2)은 읽지 않았습니다.")
        else:                                                   # a command this reader does not know
            notes.unverified(cmd, "뜻을 모르는 명령이라 읽지 않았습니다 (설계 프로그램에서 렌즈 모양이나 광선 다발을 "
                                  "바꾸는 명령이면 이 프로그램의 결과가 설계 프로그램과 다를 수 있습니다).")

    # ------------------------------------------------------------------ build the design
    if default_unit is not None and default_unit not in _UNITS:
        if not dim_seen:
            raise DesignError(f"{default_unit_at[0]}번째 줄: 알 수 없는 길이 단위 DDM {default_unit_at[1]}")
        notes.warning(f"{default_unit_at[0]}번째 줄: 알 수 없는 길이 단위 DDM {default_unit_at[1]} 는 쓰지 않았습니다 "
                      f"(이 렌즈의 길이 단위는 DIM 명령이 정합니다).")
        default_unit = None
    if default_unit is not None and not dim_seen:               # no DIM: the default unit is the lens unit
        unit_cmd, unit_name, unit = "DDM", default_unit, _UNITS[default_unit]
        if unit != 1.0:
            notes.unverified("DDM", f"DIM 명령이 없어 기본 길이 단위 DDM {unit_name} 를 이 렌즈의 단위로 읽었습니다.")
    if not have_image and len(surfs) >= 3:
        surfs[-1]["role"] = "image"
        have_image = True
        notes.info("상면(SI)이 따로 없어 마지막 면을 상면으로 읽었습니다.")
    if len(surfs) < 3 or surfs[0]["role"] != "object":
        raise DesignError("물체면(SO), 렌즈면(S), 상면(SI)을 찾지 못했습니다. 렌즈 데이터 파일이 맞는지 확인해 주세요.")
    if interactive:
        notes.unverified("LEN NEW / INS / Sk", "대화형 입력 방식의 면 번호 명령을 읽었습니다. 면 순서를 확인해 주세요.")
    obj, img, mid = surfs[0], surfs[-1], surfs[1:-1]
    if obj["glass"] and obj["glass"].upper() != "AIR":
        raise OutOfScopeError("물체면", f"물체 쪽 매질이 공기가 아님 ({obj['glass']})")
    if img["cv"] != 0.0 or img["asp"] or img["sps"]:
        raise OutOfScopeError("상면", "평면이 아닌 상면")
    object_distance = math.inf if abs(obj["thi"]) >= INFINITE_THICKNESS else obj["thi"] * unit
    if not any(s["stop"] for s in mid):
        if obj["stop"] or img["stop"]:
            raise OutOfScopeError("조리개", "물체면이나 상면에 있는 조리개")
        mid[0]["stop"] = True
        notes.info("조리개 면 표시(STO)가 없어 첫 면을 조리개로 읽었습니다.")
    surfaces: list[Surface] = []
    requests: list[Optional[GlassRequest]] = []
    default_nr: list[tuple[int, str]] = []                      # Q surfaces whose radius is the program's default
    for n, sd in enumerate(mid, start=1):
        where = f"면 {n}" + (f" ({sd['label']})" if sd["label"] else "")
        s = _surface_from(sd, where, notes)
        if sd.get("nr_default"):
            default_nr.append((n - 1, where))
        s.thickness = sd["thi"]
        s.is_stop = sd["stop"]
        s.comment = sd["label"]
        s.file_index = n
        if sd["cir"]:
            s.semi_diameter, s.clip = sd["cir"], True
        s.edge_semi_diameter = sd["edg"]
        s.blocked = [(0.0, r) for r in sd["obs"] if r > 0]
        for w in sd["warn"]:
            notes.warning(f"{where}: {w} 은(는) 적용하지 않았습니다. 주변 광량비와 MTF 가 설계 프로그램과 다를 수 있습니다.")
        scale_surface(s, unit)
        surfaces.append(s)
        requests.append(_glass_request(sd["glass"], where, notes))

    if not wl_nm:
        raise DesignError("파장(WL)이 없습니다.")
    wl = [w * 1e-3 for w in wl_nm]
    ww = (wtw + [1.0] * len(wl))[:len(wl)]
    if ref is None:
        ref = (len(wl) + 1) // 2
        notes.info(f"기준 파장 번호(REF)가 없어 가운데 파장({ref}번)을 기준으로 읽었습니다.")
    if not 1 <= ref <= len(wl):
        raise DesignError(f"기준 파장 번호 REF {ref} 가 파장 개수 {len(wl)} 밖입니다.")
    kind = field_kind or "angle"
    fx, fy = fdata.get("x", []), fdata.get("y", [])
    nf = max(len(fx), len(fy), 1)
    length = unit if kind != "angle" else 1.0

    def col(v: list[float], fill: float) -> list[float]:
        return (list(v) + [fill] * nf)[:nf]

    vux, vlx = col(vig.get("VUX", []), 0.0), col(vig.get("VLX", []), 0.0)
    vuy, vly = col(vig.get("VUY", []), 0.0), col(vig.get("VLY", []), 0.0)
    cra = _read_cra(cra_lines, nf, ref, unit, targets, len(surfs), [s["stop"] for s in mid].index(True), notes)
    if after_go_skipped:
        notes.info("GO (렌즈 자료의 끝) 뒤의 명령 가운데 주광선이 지나는 점 (CRA) 만 읽었습니다. 읽지 않은 명령: "
                   + ", ".join(after_go_skipped) + " (최적화 설정 같은, 렌즈를 바꾸지 않는 명령입니다).")
    frame = "stop" if wide else "entrance_pupil"
    if wide:
        notes.unverified("WID", "넓은 화각 방식 (WID) 파일은 광선을 실제 조리개 면에 겨누고, 비네팅 계수를 조리개 좌표에서 "
                         "쓴다고 읽었습니다. 화각별 점 크기와 주변 광량비를 설계 프로그램 값과 견줘 주세요.")
        if any(c is not None for c in cra):
            notes.unverified("CRA", "넓은 화각 방식 (WID) 파일의 CRA 줄 (주광선이 지나는 점) 은 따르지 않았습니다: 주광선은 "
                             "조리개 가운데를 지납니다 (영상 계산이 이 방식의 주광선 점을 아직 받지 못해, 설계 확인도 같게 "
                             "계산합니다). 화각별 상 높이와 왜곡을 설계 프로그램 값과 견줘 주세요.")
            cra = [None] * len(cra)
    if any(c is not None for c in cra):
        used = sorted({c[0] for c in cra if c is not None})
        notes.info("주광선: 파일의 CRA 줄대로 화각마다 주광선이 지나는 점을 썼습니다 (면 "
                   + ", ".join(str(k + 1) for k in used) + "). 이 줄이 없는 화각은 조리개 가운데를 지납니다.")
    fspec = FieldSpec(kind=kind, x=[a * length for a in col(fx, 0.0)], y=[a * length for a in col(fy, 0.0)],
                      weights=col(wtf, 1.0),
                      vdx=[(lo - up) / 2.0 for up, lo in zip(vux, vlx)], vcx=[(lo + up) / 2.0 for up, lo in zip(vux, vlx)],
                      vdy=[(lo - up) / 2.0 for up, lo in zip(vuy, vly)], vcy=[(lo + up) / 2.0 for up, lo in zip(vuy, vly)],
                      frame=frame, cra=cra)
    if aperture is None:
        raise DesignError("광선 다발의 크기 정의 (EPD, FNO, NA, NAO) 가 없습니다.")
    if len(aperture_seen) > 1:
        notes.warning("광선 다발의 크기를 정하는 명령이 여러 개 있습니다 (" + ", ".join(aperture_seen) + "). 마지막 것을 씁니다.")
    if aperture.kind == "epd":
        aperture.value *= unit
    if aperture.kind in ("image_fno", "image_na") and not math.isinf(object_distance):
        notes.unverified("FNO/NA", "물체가 유한 거리일 때는 근축 유효 F수 1/(2 n' u') 로 읽었습니다.")
        if aperture.kind == "image_fno":
            aperture = ApertureSpec("working_fno", aperture.value)

    design = LensDesign(name=title, source_format="seq", source_file=source_file, surfaces=surfaces,
                        object_distance=object_distance, aperture=aperture, fields=fspec, wavelengths_um=wl,
                        wavelength_weights=ww, primary_index=ref - 1, notes=notes, temperature_c=temperature,
                        pressure_atm=pressure)
    if unit != 1.0:
        notes.conversion(f"길이 단위 {unit_cmd} {unit_name} 를 mm 로 바꿨습니다 (x{unit:g}).")
    if private:
        notes.info("설계 파일의 사설 카탈로그 재질: " + ", ".join(private))
    resolve_materials(design, requests, library, (), options)
    defocus = img["thi"] * unit
    file_thickness = surfaces[-1].thickness

    def place_image(quiet: bool) -> None:
        """Image plane: paraxial image solve (PIM) or the file distance + the defocus of the image line."""
        if pim:
            kept = design.notes
            if quiet:
                design.notes = ImportNotes()
            try:
                apply_pim(design, defocus, file_thickness)
            finally:
                design.notes = kept
        elif defocus:
            surfaces[-1].thickness = file_thickness + defocus
            if not quiet:
                notes.info(f"상면 두께 값 {defocus:+.6f} mm 를 마지막 면에서 상면까지의 거리에 더했습니다.")

    if default_nr:
        _default_norm_radii(design, default_nr, place_image, notes)
    place_image(False)
    return finish(design, options)


def _read_cra(lines: list[tuple[int, list[str]]], n_fields: int, ref: int, unit: float, targets, n_surfs: int,
              stop: int, notes: ImportNotes) -> list[Optional[tuple[int, float, float]]]:
    """Point that the chief ray of every field passes, from the CRA lines: (index in ``LensDesign.surfaces``, x, y)
    in mm, or None for the centre of the stop (the design program's default).

    ``CRA [Sk] [Wn] [Fm] x y``: the chief ray of field m (all fields without F) at wavelength n (all without W) passes
    the point (x, y) of surface k (the stop without S).  One point per field is used: the one of the reference
    wavelength, else the one given for all wavelengths, else the first one; points that differ between the
    wavelengths are reported."""
    pts: dict[int, dict[int, tuple[int, float, float]]] = {}
    for ln, words in lines:
        q: Optional[str] = None
        fq: dict[str, int] = {}
        rest: list[str] = []
        for a in words:
            if not rest and q is None and _QUAL.match(a):
                q = a
            elif not rest and _FQUAL.match(a) and a[0].upper() not in fq:
                fq[a[0].upper()] = int(a[1:])
            else:
                rest.append(a)
        if not (len(rest) >= 2 and all(is_number(a) for a in rest)):
            notes.warning(f"{ln}번째 줄: 주광선이 지나는 점 (CRA) 의 값을 읽지 못해 쓰지 않았습니다 ({' '.join(words)}).")
            continue
        if fq.get("Z", 1) > 1:
            continue
        nums = [to_float(a) for a in rest]
        if q is None:
            k = stop
        else:
            try:
                idx = targets(q, ln)
            except DesignError:
                idx = []
            if len(idx) != 1 or not 1 <= idx[0] <= n_surfs - 2:
                notes.warning(f"{ln}번째 줄: 주광선이 지나는 점 (CRA) 의 면 {q.upper()} 이 렌즈 면이 아니라 쓰지 않았습니다.")
                continue
            k = idx[0] - 1
        if any(v != 0.0 for v in nums[2:]):
            notes.unverified("CRA", f"{ln}번째 줄: CRA 의 셋째 값부터 ({', '.join(f'{v:g}' for v in nums[2:])}) 는 뜻을 "
                             "확인하지 못해 쓰지 않았습니다. 처음 두 값을 주광선이 그 면을 지나는 점 (x, y) 으로 읽었습니다.")
        fields = [fq["F"] - 1] if "F" in fq else list(range(n_fields))
        for fi in fields:
            if not 0 <= fi < n_fields:
                notes.warning(f"{ln}번째 줄: 화각 F{fi + 1} 이 파일의 화각 수 ({n_fields}) 밖이라 이 CRA 줄은 쓰지 않았습니다.")
                continue
            if "W" in fq:
                pts.setdefault(fi, {})[fq["W"]] = (k, nums[0] * unit, nums[1] * unit)
            else:                                       # every wavelength: replaces what earlier lines gave this field
                pts[fi] = {0: (k, nums[0] * unit, nums[1] * unit)}
    out: list[Optional[tuple[int, float, float]]] = [None] * n_fields
    differ = []
    for fi, by_wl in sorted(pts.items()):
        p = by_wl.get(ref, by_wl.get(0, by_wl[min(by_wl)]))
        if any(c[0] != p[0] or abs(c[1] - p[1]) > 1e-9 or abs(c[2] - p[2]) > 1e-9 for c in by_wl.values()):
            differ.append(f"F{fi + 1}")
        out[fi] = None if (p[0] == stop and p[1] == 0.0 and p[2] == 0.0) else p
    if differ:
        notes.unverified("CRA", "파장마다 주광선이 지나는 점이 다른 화각이 있습니다 (" + ", ".join(differ) + "). 기준 파장의 점을 "
                         "모든 파장에 썼습니다.")
    return out


def _default_norm_radii(design: LensDesign, which: list[tuple[int, str]], place_image, notes: ImportNotes) -> None:
    """Normalisation radius of the Q surfaces that rely on the design program's default (no NRADIUS, no CIR).

    The default is the largest radius the beam uses on the surface, found the way default clear apertures are:
    the rim and centre of the vignetted pupil of every field at every wavelength.  The ray heights depend on the
    surface itself, so the value is iterated, starting from the surface without its Q terms.

    The lenses of this search are not the lens of the file yet (first without the Q terms, then with radii that
    still move).  A field given as an image height that one of them does not reach is left out for that round;
    the lens with the radii found is checked at the end, and a field it does not reach stops the read there."""
    from .trace import max_ray_heights
    surf = design.surfaces
    saved = {j: list(surf[j].q_coeffs) for j, _ in which}
    for j, _ in which:
        surf[j].q_coeffs = []
    place_image(True)
    h = max_ray_heights(design, tolerant=True)[0]
    for j, _ in which:
        surf[j].q_coeffs = saved[j]
    rn = {j: float(h[j]) for j, _ in which}
    model = None
    for _ in range(40):
        for j, where in which:
            if not rn[j] > 0:
                raise RayTraceError(f"{where}: 정규화 반지름(NRADIUS)도 유효 반지름(CIR)도 없는데, 광선이 이 면에 닿지 않아 "
                                  f"기본값 (가장 큰 광선 높이) 을 정하지 못했습니다.")
            surf[j].norm_radius = rn[j]
        place_image(True)
        h, _lost, model = max_ray_heights(design, tolerant=True)
        new = {j: float(h[j]) for j, _ in which}
        done = all(abs(new[j] - rn[j]) <= 1e-10 * max(1.0, rn[j]) for j, _ in which)
        rn = new
        if done:
            break
    else:
        raise DesignError("정규화 반지름(NRADIUS)도 유효 반지름(CIR)도 없는 Q형 면의 기본값 (가장 큰 광선 높이) 이 40번 "
                          "계산해도 하나로 모이지 않았습니다. 설계 프로그램의 NRADIUS 값을 파일에 넣어 주세요.")
    try:
        model.field_values()                                    # every field of the file, in the lens just traced
    except DesignError as e:
        names = ", ".join(where for _, where in which)
        stop = RayTraceError if isinstance(e, RayTraceError) else DesignError      # a lost ray stays a lost ray
        raise stop(f"{names}: 정규화 반지름(NRADIUS)도 유효 반지름(CIR)도 없어 이 면에서 가장 큰 광선 높이를 "
                   f"정규화 반지름으로 썼는데, 그렇게 읽은 렌즈에서 {e} 설계 프로그램의 NRADIUS 값을 파일에 "
                   f"넣으면 이 추정 없이 읽습니다.") from None
    for j, where in which:
        surf[j].norm_radius = rn[j]
        notes.warning(f"{where}: 정규화 반지름(NRADIUS)도 유효 반지름(CIR)도 없어, 설계 프로그램의 기본값처럼 이 면에서 "
                      f"가장 큰 광선 높이 {rn[j]:.6g} mm 를 썼습니다 (모든 화각, 모든 파장, 비네팅을 넣은 동공의 "
                      f"가장자리). 설계 프로그램의 값과 조금만 달라도 면 모양이 달라지니 설계 확인표를 꼭 보세요.")
    notes.unverified("NRADIUS 기본값", "정규화 반지름과 CIR 이 없는 Q형 면은 가장 큰 광선 높이를 정규화 반지름으로 "
                                     "썼습니다 (기본 유효 반지름을 구하는 방식).")


def _set_list(old: list[float], qual: Optional[str], nums: list[float]) -> list[float]:
    """A list command either replaces the list or (with a qualifier such as F2 / W3) sets one entry; without a
    value it changes nothing."""
    if not nums:
        return list(old)
    if qual:
        k = int(qual[1:])
        out = list(old) + [0.0] * (k - len(old))
        out[k - 1] = nums[0]
        return out
    return list(nums)


def _one_value(where: str, what: str, found: dict[str, float]) -> Optional[float]:
    """The value of a quantity written in one or more places; different values stop the import."""
    if not found:
        return None
    vals = list(found.values())
    if any(abs(v - vals[0]) > 1e-12 * max(1.0, abs(vals[0])) for v in vals[1:]):
        listed = ", ".join(f"{k} = {v:g}" for k, v in found.items())
        raise DesignError(f"{where}: {what}이(가) 서로 다른 값으로 적혀 있습니다 ({listed}). 어느 값이 맞는지 "
                          f"알 수 없어 멈춥니다.")
    return vals[0]


def _sps_conic(where: str, notes: ImportNotes, found: dict[str, float], k_command: float) -> float:
    v = _one_value(where, "코닉 상수", found)
    if v is None:
        return k_command
    if k_command != 0.0 and k_command != v:
        notes.warning(f"{where}: 면의 K 값 {k_command:g} 와 특수 면 계수의 코닉 상수 {v:g} 가 달라 특수 면 계수 "
                      f"값을 썼습니다.")
    return v


def _term_count(where: str, value: Optional[float], n_max: int, has_terms: bool) -> Optional[int]:
    """The number of terms C32 as a whole number (None: no limit)."""
    if value is None:
        return None
    if not math.isfinite(value) or value != int(value) or value < 0:
        raise DesignError(f"{where}: 항 개수 C32 = {value:g} 는 0 이상의 정수여야 합니다. 값을 확인해 주세요.")
    n = int(value)
    if n == 0:
        if has_terms:
            raise DesignError(f"{where}: 항 개수 C32 = 0 인데 0 이 아닌 계수가 있습니다. 항이 없다는 뜻인지 제한이 없다는 "
                              f"뜻인지 알 수 없어 멈춥니다.")
        return None
    return min(n, n_max)


def _drop_after(where: str, n: Optional[int], terms: dict[int, float], notes: ImportNotes) -> dict[int, float]:
    """Keep the first ``n`` terms (key 1 ... n of ``terms``); dropping a non-zero term is reported as a warning."""
    if n is None:
        return terms
    dropped = sorted(k for k, v in terms.items() if k > n and v != 0.0)
    if dropped:
        notes.warning(f"{where}: 항 개수 C32 = {n} 뒤의 0 이 아닌 계수 {len(dropped)}개는 쓰지 않았습니다 (설계 프로그램과 "
                      f"같은 방식으로 읽음. C32 의 뜻은 확인되지 않은 읽기라 설계 확인표를 꼭 보세요).")
    return {k: v for k, v in terms.items() if k <= n}


def _unknown_names(named: dict[str, float], where: str, sps: str, known: str, notes: ImportNotes) -> None:
    zero = sorted(k for k, v in named.items() if v == 0.0)
    bad = sorted(k for k, v in named.items() if v != 0.0)
    if zero:
        notes.info(f"{where}: SPS {sps} 의 모르는 계수 이름 {', '.join(zero)} 은(는) 값이 0 이라 건너뛰었습니다.")
    if bad:
        raise DesignError(f"{where}: SPS {sps} 에서 뜻을 모르는 계수 이름 {', '.join(bad)} 에 0 이 아닌 값이 있습니다. "
                          f"면 모양에 영향을 줄 수 있어 멈춥니다. 읽는 이름: {known}.")


def _surface_from(sd: dict, where: str, notes: ImportNotes) -> Surface:
    c, k = sd["cv"], sd["k"]
    sps = sd["sps"]
    if sps is None:
        if sd["sco"] or sd["nr"] is not None:
            raise DesignError(f"{where}: 특수 면 종류(SPS) 없이 SCO 계수가 있습니다.")
        terms = {4 + 2 * _ASP_LETTERS.index(a): v for a, v in sd["asp"].items() if v != 0.0}
        if terms:
            return Surface(kind="even_asphere", curvature=c, conic=k, terms=terms)
        return Surface(kind="standard", curvature=c, conic=k)
    if sd["asp"] and any(v != 0.0 for v in sd["asp"].values()):
        raise DesignError(f"{where}: 특수 면(SPS {sps})에 A..J 비구면 계수가 함께 있습니다.")
    by_index: dict[int, float] = {}
    named: dict[str, float] = {}
    for key, v in sd["sco"].items():
        m = _SCO_NUM.match(key)
        if m:
            by_index[int(m.group(1))] = v
        else:
            named[key] = v
    with_numbers, with_names = bool(by_index), bool(named) or sd["nr"] is not None
    k_found = {}
    if "K" in named:
        k_found["SCO K"] = named.pop("K")
    if 1 in by_index:
        k_found["C1"] = by_index.pop(1)
    conic = _sps_conic(where, notes, k_found, k)
    if sps == "ODD":
        n_terms = by_index.pop(32, None)
        notes.unverified("SPS ODD", f"{where}: K 또는 C1 = 코닉 상수, AR<n> 또는 C(n+1) = r^n 의 계수로 읽었습니다.")
        if sd["nr"] is not None:
            v, src = sd["nr"]
            if v != 1.0:
                raise DesignError(f"{where}: SPS ODD 면에 정규화 반지름 {v:g} ({src}) 가 있습니다. 계수를 r^n 의 계수로 "
                                  f"읽는지 (r/반지름)^n 의 계수로 읽는지 확인되지 않아 멈춥니다 (값이 1 이면 어느 쪽이든 같아 "
                                  f"읽습니다).")
            notes.info(f"{where}: SPS ODD 면의 정규화 반지름 1 ({src}) 은 면 모양에 영향이 없어 건너뛰었습니다.")
        terms = {i - 1: v for i, v in by_index.items()}
        for key in list(named):
            m = re.fullmatch(r"AR(\d+)", key)
            if m:
                p = int(m.group(1))
                v = named.pop(key)
                if p in terms and terms[p] != v:
                    raise DesignError(f"{where}: r^{p} 의 계수가 {key} = {v:g} 와 C{p + 1} = {terms[p]:g} 로 다릅니다.")
                terms[p] = v
        _unknown_names(named, where, sps, "K, AR1 ... AR30 (또는 C1 = 코닉, C2 ... C31 = r^1 ... r^30, C32 = 항 개수)",
                       notes)
        if any(v != 0.0 and (p < 1 or p > 30) for p, v in terms.items()):
            raise DesignError(f"{where}: SPS ODD 의 계수 번호가 범위(r^1..r^30) 밖입니다.")
        n = _term_count(where, n_terms, 30, any(v != 0.0 for v in terms.values()))
        terms = _drop_after(where, n, terms, notes)
        return Surface(kind="odd_asphere", curvature=c, conic=conic,
                       terms={p: v for p, v in terms.items() if v != 0.0 and 1 <= p <= 30})
    # Q-type surfaces: QC<n> (QB<n>) or C(n/2 + 2) for the order n = 4, 6, ..., 30; the radius has a name only
    prefix = "QC" if sps == "QCN" else "QB"
    read_as = f"C1 = 코닉, C{_Q_FIRST} ... C{_Q_LAST} = 4차 ... 30차 계수"
    q: dict[int, float] = {}                                    # term number 1 ... 14 (a_0 ... a_13)
    for key in list(named):
        m = _Q_NAME.match(key)
        if not m:
            continue
        order = int(m.group(2))
        if m.group(1) != prefix:
            raise DesignError(f"{where}: SPS {sps} 면에 다른 Q 형식의 계수 {key} 가 있습니다 "
                              f"({prefix}4, {prefix}6, ... 이어야 함).")
        if order % 2 or not 4 <= order <= 30:
            raise DesignError(f"{where}: 계수 {key}: Q 계수의 차수는 4, 6, ..., 30 중 하나여야 합니다.")
        q[(order - 4) // 2 + 1] = named.pop(key)
    for i, v in sorted(by_index.items()):
        if _Q_FIRST <= i <= _Q_LAST:
            t = i - _Q_FIRST + 1
            if t in q and q[t] != v:
                raise DesignError(f"{where}: {prefix}{2 * t + 2} = {q[t]:g} 와 C{i} = {v:g} 가 다릅니다.")
            q[t] = v
        elif v != 0.0:
            raise DesignError(f"{where}: SPS {sps} 의 C{i} = {v:g} 는 뜻을 확인하지 못한 번호라 면 모양을 잘못 읽지 "
                              f"않도록 멈춥니다. 읽는 번호: {read_as} (정규화 반지름은 이름 NRADIUS).")
    _unknown_names(named, where, sps, f"K, NRADIUS, {prefix}4 ... {prefix}30 (번호로는 {read_as})", notes)
    coeffs = [q.get(t, 0.0) for t in range(1, max(q, default=0) + 1)]
    rn = sd["nr"][0] if sd["nr"] is not None else None
    if rn is None:
        if sd["cir"]:
            rn = sd["cir"]
            notes.info(f"{where}: 정규화 반지름(NRADIUS)이 없어 이 면의 유효 반지름 CIR {rn:g} 를 썼습니다 "
                       f"(설계 프로그램의 기본값과 같은 방식).")
        elif not any(v != 0.0 for v in coeffs):
            rn = 1.0
            notes.info(f"{where}: Q 계수가 모두 0 이라 정규화 반지름은 면 모양에 영향이 없어 1 로 두었습니다.")
        else:
            rn = 1.0                                            # replaced by the largest ray height (parse_seq)
            sd["nr_default"] = True
    if not (math.isfinite(rn) and rn > 0):
        raise DesignError(f"{where}: SPS {sps} 의 정규화 반지름이 0 보다 큰 유한한 값이 아닙니다 ({rn:g}).")
    how = []
    if with_names:
        how.append(f"이름 K = 코닉, NRADIUS = 정규화 반지름, {prefix}n = n차 계수")
    if with_numbers:
        how.append(f"번호 {read_as} (C4 = 4차, C5 = 6차, ...; 설계 프로그램이 쓴 파일의 번호에 맞춘 읽기)")
    notes.unverified(f"SPS {sps}", f"{where}: " + "; ".join(how or ["계수 없음"]) + " 로 읽었습니다. 설계 프로그램의 "
                     f"면 처짐(sag) 값과 비교해 확인해 주세요.")
    if sps == "QBF":
        if conic != 0.0:
            raise OutOfScopeError(where, f"코닉 상수가 0 이 아닌 Q-bfs 면 (K = {conic:g})")
        return Surface(kind="qbfs", curvature=c, q_coeffs=coeffs, norm_radius=rn)
    return Surface(kind="qcon", curvature=c, conic=conic, q_coeffs=coeffs, norm_radius=rn)


def _glass_request(token: Optional[str], where: str, notes: ImportNotes) -> Optional[GlassRequest]:
    if not token or token.upper() == "AIR":
        return None
    fg = fictitious_glass(token)
    if fg is not None:
        if fg[2] == "n:v":
            notes.unverified("n:v", f"{where}: 가상 유리 '{token}' 를 굴절률:아베수 로 읽었습니다.")
        return GlassRequest("model", n_d=fg[0], v_d=fg[1], where=where)
    return GlassRequest("name", name=token, where=where)


def read_seq(path: str | Path, library: Optional[GlassLibrary] = None, options: Optional[ReadOptions] = None
             ) -> LensDesign:
    """Read a lens file of the second format."""
    text, enc = read_text_auto(path)
    p = Path(path)
    design = parse_seq(text, library, options, name=p.stem, source_file=p.name)
    design.notes.info(f"파일 문자 인코딩: {enc}")
    return design

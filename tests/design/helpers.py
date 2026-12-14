# -*- coding: utf-8 -*-
"""Test helpers: writers that turn a neutral lens description into the text of the two design file formats, sample
lenses with hand-checkable properties, and comparison functions.

The writers are written independently of the readers (they are the "other program" of the round-trip tests): they
produce the usual layout of each format with full-precision numbers.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

import numpy as np

from lensrestore.design.materials import FormulaGlass, ModelGlass, TableGlass
from lensrestore.design.model import ApertureSpec, FieldSpec, LensDesign, Surface

# published dispersion coefficients of common glasses (manufacturer data sheets)
NBK7_SELLMEIER = [1.03961212, 0.00600069867, 0.231792344, 0.0200179144, 1.01046945, 103.560653]
F2_SELLMEIER = [1.34533359, 0.00997743871, 0.209073176, 0.0470450767, 0.937357162, 111.886764]
NSF11_SELLMEIER = [1.73759695, 0.013188707, 0.313747346, 0.0623068142, 1.89878101, 155.23629]
SILICA_SELLMEIER = [0.6961663, 0.0684043 ** 2, 0.4079426, 0.1162414 ** 2, 0.8974794, 9.896161 ** 2]
BK7_SCHOTT = [2.2718929, -1.0108077e-2, 1.0592509e-2, 2.0816965e-4, -7.6472538e-6, 4.9240991e-7]

D, F, C = 0.5875618, 0.4861327, 0.6562725


def num(v: float) -> str:
    """Shortest text that reads back as the same float."""
    return repr(float(v))


# ----------------------------------------------------------------------------------------------------------------
# catalog file
# ----------------------------------------------------------------------------------------------------------------
def agf_text(glasses: dict[str, tuple[int, list[float]]], comment: str = "test catalog") -> str:
    """Text of a small glass catalog: ``{name: (formula number, coefficients)}``."""
    out = [f"CC {comment}"]
    for name, (formula, coeffs) in glasses.items():
        g = FormulaGlass(name, formula, list(coeffs))
        c = list(coeffs) + [0.0] * (10 - len(coeffs))
        out.append(f"NM {name} {formula} 000000 {g.nd():.6f} {g.vd():.4f} 0 1 2")
        out.append("GC written by the test helpers")
        out.append("ED 7.1 8.3 2.51 0.0 0")
        out.append("CD " + " ".join(f"{v:.10E}" for v in c))
        out.append("TD 1.86E-06 1.31E-08 -1.37E-11 4.34E-07 6.27E-10 0.17 20")
        out.append("OD 1 1 0 1 2 2.3")
        out.append("LD 0.31 2.325")
        out.append("IT 0.4 0.998 10")
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------------------------------------------------
# writer of the first format (one keyword per line, surface blocks)
# ----------------------------------------------------------------------------------------------------------------
_FIELD_CODE = {"angle": 0, "object_height": 1, "paraxial_image_height": 2, "real_image_height": 3}


def write_zmx(lens: LensDesign, glass_names: Optional[dict[str, str]] = None, aperture_style: str = "clap",
              unit: str = "MM") -> str:
    """Lens file text.  ``glass_names``: material key -> catalog name to write (others: model glass).
    ``aperture_style``: how clipping semi-diameters are written: 'clap', 'flap' or 'user' (user-defined
    semi-diameter only)."""
    glass_names = glass_names or {}
    k = {"MM": 1.0, "CM": 10.0, "IN": 25.4}[unit]
    o: list[str] = ["VERS 181105 258 36214", "MODE SEQ", f"NAME {lens.name}", "PFIL 0 0 0", "LANG 0",
                    f"UNIT {unit} X W X CM MR CPMM"]
    ap = lens.aperture
    if ap.kind == "epd":
        o.append(f"ENPD {num(ap.value / k)}")
    elif ap.kind == "image_fno":
        o.append(f"FNUM {num(ap.value)} 0")
    elif ap.kind == "working_fno":
        o.append(f"FNUM {num(ap.value)} 1")
    elif ap.kind == "object_na":
        o.append(f"OBNA {num(ap.value)} 0")
    elif ap.kind == "object_cone_deg":
        o.append(f"OBNA {num(ap.value)} 1")
    elif ap.kind == "float_by_stop":
        o.append("FLOA")
    else:
        raise ValueError(ap.kind)
    o += ["ENVD 2.0E+1 1 0", "GFAC 0 0", "GCAT TESTCAT MISC", "RAIM 0 2 1 1 0 0 0 0 0", "PUSH 0 0 0 0 0 0",
          "SDMA 0 1 0"]
    f = lens.fields
    nf, nw = f.count, len(lens.wavelengths_um)
    o.append(f"FTYP {_FIELD_CODE[f.kind]} 0 {nf} {nw} 0 0 0")
    o.append("ROPD 2")
    lk = 1.0 if f.kind == "angle" else k

    def row(key: str, vals, fill: float) -> str:
        v = [float(a) for a in vals] + [fill] * (12 - len(vals))
        return key + " " + " ".join(num(a) for a in v)

    o.append(row("XFLN", [a / lk for a in f.x], 0.0))
    o.append(row("YFLN", [a / lk for a in f.y], 0.0))
    o.append(row("FWGN", f.weights, 1.0))
    o.append(row("VDXN", f.vdx, 0.0))
    o.append(row("VDYN", f.vdy, 0.0))
    o.append(row("VCXN", f.vcx, 0.0))
    o.append(row("VCYN", f.vcy, 0.0))
    o.append(row("VANN", f.van, 0.0))
    for i in range(24):
        if i < nw:
            o.append(f"WAVM {i + 1} {num(lens.wavelengths_um[i])} {num(lens.wavelength_weights[i])}")
        else:
            o.append(f"WAVM {i + 1} 0.55 1")
    o.append(f"PWAV {lens.primary_index + 1}")
    o.append("POLS 1 0 1 0 0 1 0")
    # object
    o += ["SURF 0", "  TYPE STANDARD", '  CURV 0.0 0 0 0 0 ""', "  HIDE 0 0 0 0 0 0 0 0 0 0", "  MIRR 2 0", "  SLAB 1",
          "  DISZ " + ("INFINITY" if math.isinf(lens.object_distance) else num(lens.object_distance / k)),
          '  DIAM 0 0 0 0 1 ""', "  POPS 0 0 0 0 0 0 0 0 1 1 1 1 0 0 0 0"]
    for i, s in enumerate(lens.surfaces):
        o.append(f"SURF {i + 1}")
        if s.is_stop:
            o.append("  STOP")
        parm: dict[int, float] = {}
        xdat: dict[int, float] = {}
        if s.kind == "standard":
            typ = "STANDARD"
        elif s.kind == "even_asphere" and max(s.terms, default=0) <= 16:
            typ = "EVENASPH"
            parm = {j: s.terms.get(2 * j, 0.0) * k ** (2 * j - 1) for j in range(1, 9)}
        elif s.kind == "odd_asphere" and max(s.terms, default=0) <= 8:
            typ = "ODDASPHE"
            parm = {j: s.terms.get(j, 0.0) * k ** (j - 1) for j in range(1, 9)}
        elif s.kind in ("even_asphere", "extended_asphere"):
            typ = "XASPHERE"
            rn = s.norm_radius if s.kind == "extended_asphere" else 1.0
            n = max(s.terms) // 2
            xdat = {1: float(n), 2: rn / k if s.kind == "extended_asphere" else 1.0}
            for p, v in s.terms.items():
                xdat[p // 2 + 2] = v / k if s.kind == "extended_asphere" else v * k ** (p - 1)
        elif s.kind in ("odd_asphere", "extended_odd_asphere"):
            typ = "XOSPHERE"
            n = max(s.terms)
            xdat = {1: float(n), 2: s.norm_radius / k if s.kind == "extended_odd_asphere" else 1.0}
            for p, v in s.terms.items():
                xdat[p + 2] = v / k if s.kind == "extended_odd_asphere" else v * k ** (p - 1)
        elif s.kind in ("qcon", "qbfs"):
            typ = "QED_TYPE"
            xdat = {1: 1.0 if s.kind == "qcon" else 0.0, 2: float(len(s.q_coeffs) - 1), 3: s.norm_radius / k}
            for n, v in enumerate(s.q_coeffs):
                xdat[4 + n] = v / k
        else:
            raise ValueError(s.kind)
        o.append(f"  TYPE {typ}")
        if s.comment:
            o.append(f"  COMM {s.comment}")
        o.append(f'  CURV {num(s.curvature * k)} 0 0 0 0 ""')
        o += ["  HIDE 0 0 0 0 0 0 0 0 0 0", "  MIRR 2 0", f"  SLAB {i + 2}"]
        for j in sorted(parm):
            o.append(f"  PARM {j} {num(parm[j])}")
        for j in sorted(xdat):
            o.append(f'  XDAT {j} {num(xdat[j])} 0 0 1.0E+0 0.0E+0 0 ""')
        o.append(f"  DISZ {num(s.thickness / k)}")
        if s.material is not None:
            m = lens.materials[s.material]
            if s.material in glass_names:
                o.append(f"  GLAS {glass_names[s.material]} 0 0 {m.nd():.6f} {m.vd():.4f} 0 0 0 0 0 0")
            elif isinstance(m, ModelGlass):
                o.append(f"  GLAS ___BLANK 1 0 {num(m.n_d)} {num(m.v_d)} 0 0 0 0 0 0")
            else:
                raise ValueError(f"no catalog name given for material {s.material}")
        if s.conic != 0.0:
            o.append(f"  CONI {num(s.conic)}")
        sd = 0.0 if s.semi_diameter is None else s.semi_diameter / k
        if s.clip and aperture_style == "user":
            o.append(f'  DIAM {num(sd)} 1 0 0 1 ""')
        else:
            o.append(f'  DIAM {num(sd)} {1 if s.clip else 0} 0 0 1 ""')
            if s.clip and aperture_style == "clap":
                o.append(f"  CLAP 0 {num(sd)} 0")
            elif s.clip and aperture_style == "flap":
                o.append(f"  FLAP 0 {num(sd)} 0")
        for a, b in s.blocked:
            o.append(f"  OBSC {num(a / k)} {num(b / k)} 0")
        o.append("  POPS 0 0 0 0 0 0 0 0 1 1 1 1 0 0 0 0")
    o += [f"SURF {len(lens.surfaces) + 1}", "  TYPE STANDARD", '  CURV 0.0 0 0 0 0 ""', "  HIDE 0 0 0 0 0 0 0 0 0 0",
          "  MIRR 2 0", f"  SLAB {len(lens.surfaces) + 2}", "  DISZ 0", '  DIAM 0 0 0 0 1 ""',
          "  POPS 0 0 0 0 0 0 0 0 1 1 1 1 0 0 0 0", "BLNK", "TOL TOFF   0   0              0              0   0 0 0",
          "MNUM 1 1", 'MOFF 0 1 "" 0 0 0 1 1 0 0.0 ""']
    return "\n".join(o) + "\n"


# ----------------------------------------------------------------------------------------------------------------
# writer of the second format (command sequence)
# ----------------------------------------------------------------------------------------------------------------
_FIELD_CMD = {"angle": "AN", "object_height": "OB", "paraxial_image_height": "IM", "real_image_height": "RI"}
_LETTERS = "ABCDEFGHJ"


SPS_STYLES = ("names", "one_line", "sps_line", "numbers", "range", "cir_default")


def _sps_lines(s: Surface, k: float, style: str) -> list[str]:
    """Special surface lines (SPS ODD / QCN / QBF) in one of the ways files write them.

    names: one ``SCO name value`` per line (K, NRADIUS, QC4 ..., AR3 ...);  one_line: all name / value pairs on one
    SCO line;  sps_line: the normalisation radius after the type on the SPS line;  numbers: ``SCO Cn value``
    (C1 conic, C4 ... the Q terms, the radius by name as the design program writes it; ODD: C(n+1) = r^n);
    range: ``SCO C1..n v 0 0 v v v`` (C2 and C3 written as 0);  cir_default: no normalisation radius (the clear
    aperture radius must equal it)."""
    o: list[str] = []
    if s.kind in ("even_asphere", "odd_asphere"):
        vals = {p: s.terms[p] * k ** (p - 1) for p in sorted(s.terms)}
        o.append("  SPS ODD")
        if style in ("numbers", "range", "cir_default"):
            o.append(f"  SCO C1 {num(s.conic)}; SCC C1 100")
            for p, v in vals.items():
                o.append(f"  SCO C{p + 1} {num(v)}; SCC C{p + 1} 0")
        elif style == "one_line":
            o.append(f"  SCO K {num(s.conic)} " + " ".join(f"AR{p} {num(v)}" for p, v in vals.items()))
        else:
            o.append(f"  SCO K {num(s.conic)}; SCC C1 100")
            o += [f"  SCO AR{p} {num(v)}" for p, v in vals.items()]
        return o
    qc = s.kind == "qcon"
    prefix, rn = ("QC" if qc else "QB"), num(s.norm_radius / k)
    conic = num(s.conic if qc else 0.0)
    q = [num(v / k) for v in s.q_coeffs]
    o.append(("  SPS QCN" if qc else "  SPS QBF") + (f" {rn}" if style == "sps_line" else ""))
    if style == "names":
        o += [f"  SCO K {conic}", f"  SCO NRADIUS {rn}"] + [f"  SCO {prefix}{2 * m + 4} {v}" for m, v in enumerate(q)]
    elif style == "one_line":
        o.append(f"  SCO K {conic} NRADIUS {rn} " + " ".join(f"{prefix}{2 * m + 4} {v}" for m, v in enumerate(q)))
    elif style == "sps_line":
        if qc:
            o.append(f"  SCO K {conic}")
        o += [f"  SCO {prefix}{2 * m + 4} {v}" for m, v in enumerate(q)]
    elif style == "numbers":
        o += [f"  SCO C1 {conic}", f"  SCO NRADIUS {rn}"] + [f"  SCO C{m + 4} {v}" for m, v in enumerate(q)]
    elif style == "range":
        o += [f"  SCO C1..{len(q) + 3} {conic} 0 0 " + " ".join(q), f"  SCO NRADIUS {rn}"]
    elif style == "cir_default":
        if not (s.clip and s.semi_diameter == s.norm_radius):
            raise ValueError("cir_default needs a clear aperture radius equal to the normalisation radius")
        o += [f"  SCO K {conic}"] + [f"  SCO {prefix}{2 * m + 4} {v}" for m, v in enumerate(q)]
    else:
        raise ValueError(style)
    return o


def pupil_diameter_for_stop(lens: LensDesign) -> float:
    """Entrance pupil diameter [mm] whose real axial rim ray meets the stop of ``lens`` at the radius of the stop
    (the rule by which a file that gives a pupil diameter sizes the stop).  Object at infinity."""
    import numpy as np

    from lensrestore.design.trace import OpticalModel
    m = OpticalModel(lens)
    if m._plain_front_stop:
        return 2.0 * m.r_ep
    assert m.infinite, "the helper writes the pupil of a lens with its stop inside for an object at infinity only"

    def height(v: float) -> float:                 # where the ray that enters parallel to the axis at height v
        r = m.trace_launch(0.0, np.array([0.0]), np.array([v]), m.primary, last=m.stop)     # meets the stop
        return float(np.hypot(r.x[0], r.y[0]))

    a, b = m.r_ep, m.r_ep * 1.001
    fa, fb = height(a) - m.r_stop, height(b) - m.r_stop
    for _ in range(40):                            # secant steps to the last digit
        if fb == fa or abs(fb) < 1e-15:
            break
        a, b, fa = b, b - fb * (b - a) / (fb - fa), fb
        fb = height(b) - m.r_stop
    return 2.0 * b


def write_seq(lens: LensDesign, glass_names: Optional[dict[str, str]] = None, fictitious: str = "n:v",
              private: Optional[dict[str, tuple[list[float], list[float]]]] = None, radius_mode: bool = True,
              pim: bool = False, unit: str = "M", one_line_asphere: bool = True, sps_style: str = "names",
              wide: bool = False) -> str:
    """Command sequence text.  ``glass_names``: material key -> name to write; ``private``: private catalog
    ``{name: (wavelengths um, indices)}``; ``fictitious``: 'n:v' or 'nnn.vvv' for model glasses;
    ``pim``: write the paraxial image solve (the image distance of the lens is then written as a defocus);
    ``sps_style``: how special surfaces are written (``SPS_STYLES``); ``wide``: the wide-angle mode line (WID: rays
    aimed at the real stop, vignetting factors in stop coordinates; without it the file is read in the entrance-pupil
    frame of the design program)."""
    glass_names = glass_names or {}
    k = {"M": 1.0, "C": 10.0, "I": 25.4}[unit]
    head = 'LEN       "VERSION: 11.4       LENS VERSION: 92       Creation Date: 01-Jan-2024"'
    o: list[str] = [("RDM;" if radius_mode else "") + head, f"TITLE '{lens.name}'"]
    ap = lens.aperture
    if ap.kind == "float_by_stop":                 # this format has no such definition: write the pupil diameter
        o.append(f"EPD   {num(pupil_diameter_for_stop(lens) / k)}")
    else:
        key = {"epd": "EPD", "image_fno": "FNO", "working_fno": "FNO", "image_na": "NA", "object_na": "NAO"}[ap.kind]
        o.append(f"{key}   {num(ap.value / k if ap.kind == 'epd' else ap.value)}")
    o.append(f"DIM   {unit}")
    if wide:
        o.append("WID   YES")
    o.append("WL    " + " ".join(num(w * 1000.0) for w in lens.wavelengths_um))
    o.append(f"REF   {lens.primary_index + 1}")
    o.append("WTW   " + " ".join(num(w) for w in lens.wavelength_weights))
    o.append("INI   'TST'")
    f = lens.fields
    lk = 1.0 if f.kind == "angle" else k
    c = _FIELD_CMD[f.kind]
    o.append(f"X{c}   " + " ".join(num(a / lk) for a in f.x))
    o.append(f"Y{c}   " + " ".join(num(a / lk) for a in f.y) + "   ! field list")
    o.append("WTF   " + " ".join(num(a) for a in f.weights))
    # decentre / compression -> upper / lower:  upper = vc - vd, lower = vc + vd
    o.append("VUX   " + " ".join(num(cx - dx) for cx, dx in zip(f.vcx, f.vdx)))
    o.append("VLX   " + " ".join(num(cx + dx) for cx, dx in zip(f.vcx, f.vdx)))
    o.append("VUY   " + " ".join(num(cy - dy) for cy, dy in zip(f.vcy, f.vdy)) + " &")
    o.append("      ")
    o.append("VLY   " + " ".join(num(cy + dy) for cy, dy in zip(f.vcy, f.vdy)))
    if private:
        for name, (wl, idx) in private.items():
            o.append("PRV")
            o.append("PWL " + " ".join(num(w * 1000.0) for w in wl[:2]) + " &")
            o.append("    " + " ".join(num(w * 1000.0) for w in wl[2:]))
            o.append(f"'{name}' " + " ".join(num(v) for v in idx))
            o.append("END")

    def rad(cv: float) -> str:
        if radius_mode:
            return num(0.0 if cv == 0.0 else 1.0 / (cv * k))
        return num(cv * k)

    o.append("SO    0.0 " + ("0.1E14" if math.isinf(lens.object_distance) else num(lens.object_distance / k)))
    paraxial_bfl = None
    if pim:
        from lensrestore.design.trace import OpticalModel
        paraxial_bfl = OpticalModel(lens).paraxial()["image_distance"]
    last = len(lens.surfaces) - 1
    for i, s in enumerate(lens.surfaces):
        g = ""
        if s.material is not None:
            m = lens.materials[s.material]
            if s.material in glass_names:
                g = glass_names[s.material]
            elif isinstance(m, ModelGlass):
                if fictitious == "n:v":
                    g = f"{num(m.n_d)}:{num(m.v_d)}"
                else:
                    a = f"{m.n_d - 1.0:.6f}".split(".")[1]
                    b = f"{m.v_d:.4f}".replace(".", "")
                    g = f"{a}.{b}"
            else:
                raise ValueError(f"no name given for material {s.material}")
        thi = s.thickness
        if pim and i == last:
            thi = paraxial_bfl
        o.append(f"S     {rad(s.curvature)} {num(thi / k)} {g}".rstrip())
        o.append("  CCY 0; THC 0")
        if s.is_stop:
            o.append("  STO")
        if s.comment:
            o.append(f"  SLB \"{s.comment}\"")
        if s.clip and s.semi_diameter is not None:
            o.append(f"  CIR {num(s.semi_diameter / k)}")
        if s.edge_semi_diameter is not None:
            o.append(f"  CIR EDG {num(s.edge_semi_diameter / k)}")
        for a, b in s.blocked:
            if a == 0.0:
                o.append(f"  CIR OBS {num(b / k)}")
            else:
                raise ValueError("ring obscuration cannot be written")
        if s.kind == "standard":
            if s.conic != 0.0:
                o.append("  CON")
                o.append(f"  K {num(s.conic)}; KC 100")
        elif s.kind == "even_asphere" and all(4 <= p <= 20 for p in s.terms):
            o.append("  ASP")
            o.append(f"  K {num(s.conic)}; KC 100")
            o.append("  IC YES; CUF 0.0; CCF 100")
            vals = {_LETTERS[(p - 4) // 2]: v * k ** (p - 1) for p, v in s.terms.items()}
            if one_line_asphere:
                o.append("  " + "; ".join(f"{a} {num(vals.get(a, 0.0))}" for a in "ABCD"))
                o.append("  AC 0; BC 0; CC 0; DC 0")
                o.append("  " + "; ".join(f"{a} {num(vals.get(a, 0.0))}" for a in "EFGH"))
                o.append("  EC 0; FC 0; GC 0; HC 0")
                o.append(f"  J {num(vals.get('J', 0.0))}; JC 0")
            else:
                for a in _LETTERS:
                    o.append(f"  {a} {num(vals.get(a, 0.0))}")
        elif s.kind in ("even_asphere", "odd_asphere", "qcon", "qbfs"):
            o += _sps_lines(s, k, sps_style)
        else:
            raise ValueError(f"surface kind {s.kind} cannot be written in this format")
    if pim:
        o.append(f"SI    0.0 {num((lens.surfaces[last].thickness - paraxial_bfl) / k)}")
        o.append("PIM")
    else:
        o.append("SI    0.0 0.0")
    o.append("GO")
    return "\n".join(o) + "\n"


def save(path: Path, text: str, encoding: str = "utf-8") -> Path:
    """Write a text file; ``utf-16`` writes the byte order mark as the first design program does."""
    path.write_bytes(text.encode(encoding))
    return path


# ----------------------------------------------------------------------------------------------------------------
# comparison
# ----------------------------------------------------------------------------------------------------------------
def plain_terms(s: Surface) -> dict[int, float]:
    """Polynomial terms as coefficients of plain powers of r."""
    if s.kind in ("extended_asphere", "extended_odd_asphere"):
        return {p: v / s.norm_radius ** p for p, v in s.terms.items() if v != 0.0}
    return {p: v for p, v in s.terms.items() if v != 0.0}


def assert_same_prescription(a: LensDesign, b: LensDesign, rtol: float = 1e-12, check_materials: bool = True) -> None:
    """Two lenses describe the same optical system (numbers equal within ``rtol``)."""
    def close(x, y):
        return abs(x - y) <= rtol * max(1.0, abs(x), abs(y))

    assert len(a.surfaces) == len(b.surfaces)
    assert a.stop_index == b.stop_index
    assert (math.isinf(a.object_distance) and math.isinf(b.object_distance)) or close(a.object_distance,
                                                                                       b.object_distance)
    assert len(a.wavelengths_um) == len(b.wavelengths_um)
    assert all(close(x, y) for x, y in zip(a.wavelengths_um, b.wavelengths_um))
    assert all(close(x, y) for x, y in zip(a.wavelength_weights, b.wavelength_weights))
    assert a.primary_index == b.primary_index
    assert a.aperture.kind == b.aperture.kind and close(a.aperture.value, b.aperture.value)
    assert a.fields.kind == b.fields.kind
    assert all(close(x, y) for x, y in zip(a.fields.radial(), b.fields.radial()))
    for i, (s, t) in enumerate(zip(a.surfaces, b.surfaces)):
        what = f"surface {i}"
        qa = s.kind in ("qcon", "qbfs")
        assert qa == (t.kind in ("qcon", "qbfs")), what
        assert close(s.curvature, t.curvature), (what, s.curvature, t.curvature)
        assert close(s.conic, t.conic), what
        assert close(s.thickness, t.thickness), (what, s.thickness, t.thickness)
        if qa:
            assert s.kind == t.kind and close(s.norm_radius, t.norm_radius), what
            assert len(s.q_coeffs) == len(t.q_coeffs) and all(close(x, y) for x, y in zip(s.q_coeffs, t.q_coeffs)), what
        else:
            ta, tb = plain_terms(s), plain_terms(t)
            assert set(ta) == set(tb), (what, ta, tb)
            assert all(abs(ta[p] - tb[p]) <= rtol * max(abs(ta[p]), 1e-300) * 10 for p in ta), (what, ta, tb)
        assert s.clip == t.clip, (what, s.clip, t.clip)
        if s.clip:
            assert close(s.semi_diameter, t.semi_diameter), what
        assert len(s.blocked) == len(t.blocked), what
        assert (s.material is None) == (t.material is None), what
        if check_materials and s.material is not None:
            na = a.materials[s.material].n(a.wavelengths_um)
            nb = b.materials[t.material].n(b.wavelengths_um)
            assert np.allclose(na, nb, rtol=0, atol=1e-12), (what, na, nb)


# a number that a sheet repeats from the text of its file and that the program does not use (two files of the same
# lens may or may not carry it)
ABOUT_THE_FILE = ("stop_radius_file_mm",)


def sheet_numbers(sheet: dict) -> dict[str, float]:
    """Flat dictionary of every number of a sheet (for comparing two sheets of the same lens)."""
    out: dict[str, float] = {}
    for k, v in sheet["first_order"].items():
        if k in ABOUT_THE_FILE:
            continue
        if isinstance(v, (int, float)):
            out[f"first_order.{k}"] = float(v)
    for i, row in enumerate(sheet["fields"]):
        for k, v in row.items():
            if isinstance(v, (int, float)):
                out[f"field{i}.{k}"] = float(v)
        for fkey, (t, s) in row.get("mtf", {}).items():
            out[f"field{i}.mtf{fkey}.t"] = float(t)
            out[f"field{i}.mtf{fkey}.s"] = float(s)
    return out


def max_sheet_difference(a: dict, b: dict) -> tuple[float, str]:
    """Largest absolute difference between two sheets and the name of the number."""
    na, nb = sheet_numbers(a), sheet_numbers(b)
    assert set(na) == set(nb)
    worst, name = 0.0, ""
    for k in na:
        x, y = na[k], nb[k]
        if math.isnan(x) and math.isnan(y):
            continue
        if math.isinf(x) and math.isinf(y):
            continue
        d = abs(x - y)
        if d > worst:
            worst, name = d, k
    return worst, name


# ----------------------------------------------------------------------------------------------------------------
# sample lenses
# ----------------------------------------------------------------------------------------------------------------
def bk7() -> FormulaGlass:
    return FormulaGlass("N-BK7", 2, list(NBK7_SELLMEIER), catalog="TESTCAT.AGF")


def f2() -> FormulaGlass:
    return FormulaGlass("F2", 2, list(F2_SELLMEIER), catalog="TESTCAT.AGF")


def singlet(stop_first: bool = True) -> LensDesign:
    """Biconvex singlet of a catalog crown glass, stop in front, object at infinity."""
    return LensDesign(name="singlet", surfaces=[
        Surface(thickness=2.0, is_stop=True, semi_diameter=5.0),
        Surface(curvature=1 / 50.0, thickness=5.0, material="N-BK7"),
        Surface(curvature=-1 / 50.0, thickness=47.0)],
        aperture=ApertureSpec("epd", 10.0), fields=FieldSpec("angle", [0, 0, 0], [0, 5, 10]),
        wavelengths_um=[C, D, F], primary_index=1, materials={"N-BK7": bk7()})


def doublet() -> LensDesign:
    """Cemented achromat (crown + flint), stop at the first lens surface."""
    return LensDesign(name="doublet", surfaces=[
        Surface(curvature=1 / 61.47, thickness=6.0, material="N-BK7", is_stop=True, semi_diameter=10.0),
        Surface(curvature=-1 / 44.64, thickness=2.5, material="F2"),
        Surface(curvature=-1 / 129.94, thickness=95.0)],
        aperture=ApertureSpec("epd", 20.0), fields=FieldSpec("angle", [0, 0], [0, 1.0]),
        wavelengths_um=[C, D, F], primary_index=1, materials={"N-BK7": bk7(), "F2": f2()})


def triplet_stop_inside() -> LensDesign:
    """Cooke-type triplet with a plane stop in the air space between the second and third element (ray aiming
    needed).  Model glasses (crown 1.62041 / 60.32, flint 1.61659 / 36.63)."""
    g1 = ModelGlass("MODEL_1.620410_60.3200", 1.62041, 60.32)
    g2 = ModelGlass("MODEL_1.616590_36.6300", 1.61659, 36.63)
    return LensDesign(name="triplet", surfaces=[
        Surface(curvature=1 / 22.01359, thickness=3.25896, material=g1.name, semi_diameter=7.5, clip=True),
        Surface(curvature=-1 / 435.76044, thickness=6.00755, semi_diameter=7.5, clip=True),
        Surface(curvature=-1 / 22.21328, thickness=0.99997, material=g2.name, semi_diameter=5.0, clip=True),
        Surface(curvature=1 / 20.29192, thickness=2.0, semi_diameter=5.0, clip=True),
        Surface(thickness=2.75041, is_stop=True, semi_diameter=3.6),
        Surface(curvature=1 / 79.68360, thickness=2.95208, material=g1.name, semi_diameter=7.5, clip=True),
        Surface(curvature=-1 / 18.39533, thickness=42.20778, semi_diameter=7.5, clip=True)],
        aperture=ApertureSpec("epd", 10.0), fields=FieldSpec("angle", [0, 0, 0], [0, 10, 14]),
        wavelengths_um=[C, D, F], primary_index=1, materials={g1.name: g1, g2.name: g2})


def perfect_lens(n: float = 1.5, r1: float = 10.0, stop_radius: float = 1.0) -> LensDesign:
    """Aberration-free on axis: ellipsoid (k = -1/n^2) focusing inside the glass, second surface concentric with
    the focus.  Focal length n r1 / (n - 1) measured from the first vertex; no dispersion."""
    g = ModelGlass("G", n, 0.0)
    focus = n * r1 / (n - 1.0)
    t = 2.0 * focus / 3.0
    return LensDesign(name="perfect", surfaces=[
        Surface(curvature=1 / r1, conic=-1 / n ** 2, thickness=t, material="G", is_stop=True, semi_diameter=stop_radius),
        Surface(curvature=1 / (focus - t), thickness=focus - t)],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0, 0], [0, 1.0]),
        wavelengths_um=[0.55], primary_index=0, materials={"G": g})


def table_glass(name: str = "POLY1") -> TableGlass:
    """A plastic-like material given as an index table at five wavelengths."""
    wl = [0.6562725, 0.5875618, 0.5460740, 0.4861327, 0.4358343]
    idx = [1.541570, 1.544500, 1.546960, 1.551850, 1.558230]
    return TableGlass(name, wl, idx, source="test table")

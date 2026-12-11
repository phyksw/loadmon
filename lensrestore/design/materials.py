# -*- coding: utf-8 -*-
"""Refractive index n(lambda) of the materials of a lens design.

Sources (wavelength always in micrometres, index relative to air, air itself = 1):

(a) glass catalog files ``.agf`` (text; one record per glass).  Record lines used here::

        NM <name> <formula #> <MIL #> <N(d)> <V(d)> <exclude sub> <status> <melt freq>
        CD <dispersion coefficients 1 - 10>
        TD <D0> <D1> <D2> <E0> <E1> <Ltk> <reference temperature>
        LD <min wavelength> <max wavelength>

    Formula numbers: 1 Schott, 2 Sellmeier 1, 3 Herzberger, 4 Sellmeier 2, 5 Conrady, 6 Sellmeier 3,
    7 Handbook of Optics 1, 8 Handbook of Optics 2, 9 Sellmeier 4, 10 Extended, 11 Sellmeier 5, 12 Extended 2,
    13 Extended 3 (formulas: ``agf_index``).  Thermal data are NOT applied; the reference temperature is kept so
    that the import notes can state it.
(b) index tables of a private catalog inside a design file (index at a list of wavelengths), and
(c) a plain CSV table ``name, wavelength_um, n``:  both become a ``TableGlass``: a smooth least-squares curve
    (terms 1, 1/l^2, 1/l^4, l^2, 1/l^6, 1/l^8 of n^2) plus the linearly interpolated residual, so the curve passes
    EXACTLY through the given points; the size of the residual is reported as the fit error.
(d) model glasses given by n_d and V_d only: ``ModelGlass`` (approximation, see its docstring for the error).
(e) air.
(f) the glass lists that come with the program (folder ``glass``; same text format as (a)): the published catalogs
    of Schott, Ohara, Hoya, Hikari, CDGM and Sumita, taken from the refractiveindex.info database (public domain,
    CC0 1.0).  They are looked up LAST, after everything the user gave, so a design file that names a standard
    glass (``BK7_SCHOTT``, ``S-BSL7``) reads without any catalog file.  Nominal catalog values: no melt data.
"""
from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import numpy as np

from ._text import is_number, read_text_auto, to_float

D_LINE = 0.5875618     # helium d [um]
F_LINE = 0.4861327     # hydrogen F
C_LINE = 0.6562725     # hydrogen C

AGF_FORMULAS = {1: "Schott", 2: "Sellmeier 1", 3: "Herzberger", 4: "Sellmeier 2", 5: "Conrady", 6: "Sellmeier 3",
                7: "Handbook of Optics 1", 8: "Handbook of Optics 2", 9: "Sellmeier 4", 10: "Extended",
                11: "Sellmeier 5", 12: "Extended 2", 13: "Extended 3"}


def norm_name(name: str) -> str:
    """Catalog-independent key of a glass name: upper case, letters and digits only (``N-BK7`` = ``NBK7``)."""
    return re.sub(r"[^A-Z0-9]", "", name.upper())


# ----------------------------------------------------------------------------------------------------------------
# dispersion formulas of the catalog format
# ----------------------------------------------------------------------------------------------------------------
def agf_index(formula: int, c: Sequence[float], wl_um: Any) -> np.ndarray:
    """Index from the coefficients ``c`` of a catalog record (``CD`` line) at wavelength(s) ``wl_um``.

    ===  ====================  ==============================================================================
     1   Schott                n^2 = a0 + a1 l^2 + a2 l^-2 + a3 l^-4 + a4 l^-6 + a5 l^-8
     2   Sellmeier 1           n^2 - 1 = K1 l^2/(l^2 - L1) + K2 l^2/(l^2 - L2) + K3 l^2/(l^2 - L3)
     3   Herzberger            n = A + B L + C L^2 + D l^2 + E l^4 + F l^6,   L = 1/(l^2 - 0.028)
     4   Sellmeier 2           n^2 - 1 = A + B1 l^2/(l^2 - l1^2) + B2/(l^2 - l2^2)
     5   Conrady               n = n0 + A/l + B/l^3.5
     6   Sellmeier 3           as Sellmeier 1 with a 4th term (K4, L4)
     7   Handbook of Optics 1  n^2 = A + B/(l^2 - C) - D l^2
     8   Handbook of Optics 2  n^2 = A + B l^2/(l^2 - C) - D l^2
     9   Sellmeier 4           n^2 = A + B l^2/(l^2 - C) + D l^2/(l^2 - E)
    10   Extended              Schott + a6 l^-10 + a7 l^-12
    11   Sellmeier 5           as Sellmeier 1 with 5 terms
    12   Extended 2            Schott + a6 l^4 + a7 l^6
    13   Extended 3            n^2 = a0 + a1 l^2 + a2 l^4 + a3 l^-2 + a4 l^-4 + a5 l^-6 + a6 l^-8 + a7 l^-10 + a8 l^-12
    ===  ====================  ==============================================================================
    """
    w = np.asarray(wl_um, dtype=float)
    c = list(c) + [0.0] * (12 - len(c))
    w2 = w * w

    def sellmeier(nterm: int) -> np.ndarray:
        s = np.ones_like(w2)
        for i in range(nterm):
            s = s + c[2 * i] * w2 / (w2 - c[2 * i + 1])
        return np.sqrt(s)

    if formula == 1:
        n2 = c[0] + c[1] * w2 + c[2] / w2 + c[3] / w2 ** 2 + c[4] / w2 ** 3 + c[5] / w2 ** 4
        return np.sqrt(n2)
    if formula == 2:
        return sellmeier(3)
    if formula == 3:
        el = 1.0 / (w2 - 0.028)
        return c[0] + c[1] * el + c[2] * el * el + c[3] * w2 + c[4] * w2 ** 2 + c[5] * w2 ** 3
    if formula == 4:
        return np.sqrt(1.0 + c[0] + c[1] * w2 / (w2 - c[2] ** 2) + c[3] / (w2 - c[4] ** 2))
    if formula == 5:
        return c[0] + c[1] / w + c[2] / w ** 3.5
    if formula == 6:
        return sellmeier(4)
    if formula == 7:
        return np.sqrt(c[0] + c[1] / (w2 - c[2]) - c[3] * w2)
    if formula == 8:
        return np.sqrt(c[0] + c[1] * w2 / (w2 - c[2]) - c[3] * w2)
    if formula == 9:
        return np.sqrt(c[0] + c[1] * w2 / (w2 - c[2]) + c[3] * w2 / (w2 - c[4]))
    if formula == 10:
        n2 = (c[0] + c[1] * w2 + c[2] / w2 + c[3] / w2 ** 2 + c[4] / w2 ** 3 + c[5] / w2 ** 4
              + c[6] / w2 ** 5 + c[7] / w2 ** 6)
        return np.sqrt(n2)
    if formula == 11:
        return sellmeier(5)
    if formula == 12:
        n2 = (c[0] + c[1] * w2 + c[2] / w2 + c[3] / w2 ** 2 + c[4] / w2 ** 3 + c[5] / w2 ** 4
              + c[6] * w2 ** 2 + c[7] * w2 ** 3)
        return np.sqrt(n2)
    if formula == 13:
        n2 = (c[0] + c[1] * w2 + c[2] * w2 ** 2 + c[3] / w2 + c[4] / w2 ** 2 + c[5] / w2 ** 3 + c[6] / w2 ** 4
              + c[7] / w2 ** 5 + c[8] / w2 ** 6)
        return np.sqrt(n2)
    raise ValueError(f"unknown dispersion formula number {formula}")


# ----------------------------------------------------------------------------------------------------------------
# material classes
# ----------------------------------------------------------------------------------------------------------------
class Material:
    """Base class: ``n(wl_um)`` returns the index (array in, array out)."""

    name: str = ""
    kind: str = "material"

    def n(self, wl_um: Any) -> np.ndarray:      # pragma: no cover - interface
        raise NotImplementedError

    def nd(self) -> float:
        return float(self.n(D_LINE))

    def vd(self) -> float:
        d = float(self.n(F_LINE)) - float(self.n(C_LINE))
        return math.inf if d == 0.0 else (self.nd() - 1.0) / d

    def describe(self) -> dict:
        """Plain description for the neutral export (dispersion model and its numbers)."""
        return {"kind": self.kind}

    def source_text(self) -> str:
        return self.kind


@dataclass
class Air(Material):
    name: str = "AIR"
    kind: str = "air"

    def n(self, wl_um: Any) -> np.ndarray:
        return np.ones_like(np.asarray(wl_um, dtype=float))


@dataclass
class FormulaGlass(Material):
    """Glass of a catalog file: dispersion formula number + coefficients."""

    name: str = ""
    formula: int = 1
    coeffs: list[float] = field(default_factory=list)
    catalog: str = ""                      # catalog file name (no folder)
    wl_min: Optional[float] = None
    wl_max: Optional[float] = None
    ref_temperature_c: Optional[float] = None
    nd_catalog: Optional[float] = None     # N(d), V(d) printed in the record (reference only)
    vd_catalog: Optional[float] = None
    kind: str = "catalog_formula"
    builtin: bool = False                  # from the glass lists that come with the program
    remark: str = ""                       # how the name was matched (import note), e.g. a former name
    caution: str = ""                      # the match is not unique (import warning)

    def n(self, wl_um: Any) -> np.ndarray:
        return agf_index(self.formula, self.coeffs, wl_um)

    def describe(self) -> dict:
        return {"kind": self.kind, "catalog": self.catalog, "formula_number": self.formula,
                "formula": AGF_FORMULAS.get(self.formula, "?"), "coefficients": [float(c) for c in self.coeffs],
                "valid_um": [self.wl_min, self.wl_max], "reference_temperature_c": self.ref_temperature_c}

    def source_text(self) -> str:
        if self.builtin:
            return (f"기본 유리 목록 {self.catalog} 의 {self.name} ({AGF_FORMULAS.get(self.formula, '?')} 식; "
                    f"제조사 공개 카탈로그의 표준값)")
        return f"카탈로그 {self.catalog} ({AGF_FORMULAS.get(self.formula, '?')} 식)"


#: basis of the smooth curve of a table glass, in the order the terms are added (powers of the wavelength in n^2)
_TABLE_BASIS = (0, -2, -4, 2, -6, -8)


@dataclass
class TableGlass(Material):
    """Index given at a list of wavelengths (private catalog of a design file, or a CSV table).

    n^2(l) = sum_i a_i l^p_i  (least squares, p_i from ``_TABLE_BASIS``; number of terms = number of points up to
    3 points, one fewer than the points above that, at most 6)  +  the residual of the fit, interpolated linearly
    between the tabulated wavelengths (constant outside).  The curve therefore returns the tabulated index
    exactly at the tabulated wavelengths.  ``fit_rms`` / ``fit_max`` are the residuals of the smooth part alone.
    Outside the tabulated range the curve is an extrapolation (``covers`` tells).
    """

    name: str = ""
    wl_um: list[float] = field(default_factory=list)
    index: list[float] = field(default_factory=list)
    source: str = "table"
    kind: str = "table"
    powers: list[int] = field(default_factory=list, init=False)
    fit_coeffs: list[float] = field(default_factory=list, init=False)
    fit_rms: float = field(default=0.0, init=False)
    fit_max: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        w = np.asarray(self.wl_um, dtype=float)
        v = np.asarray(self.index, dtype=float)
        if w.size == 0 or w.size != v.size:
            raise ValueError(f"table glass {self.name!r}: need the same number of wavelengths and indices")
        if np.any(w <= 0) or np.any(v <= 0):
            raise ValueError(f"table glass {self.name!r}: wavelengths and indices must be positive")
        order = np.argsort(w)
        w, v = w[order], v[order]
        if np.any(np.diff(w) <= 0):
            raise ValueError(f"table glass {self.name!r}: repeated wavelength")
        self.wl_um, self.index = [float(a) for a in w], [float(a) for a in v]
        k = w.size
        m = k if k <= 3 else min(k - 1, len(_TABLE_BASIS))
        self.powers = list(_TABLE_BASIS[:m])
        a = np.stack([w ** p for p in self.powers], axis=1)
        coef, *_ = np.linalg.lstsq(a, v * v, rcond=None)
        self.fit_coeffs = [float(c) for c in coef]
        res = v - self._smooth(w)
        self._res = res
        self.fit_rms = float(np.sqrt(np.mean(res ** 2)))
        self.fit_max = float(np.max(np.abs(res)))

    def _smooth(self, w: np.ndarray) -> np.ndarray:
        n2 = np.zeros_like(w, dtype=float)
        for c, p in zip(self.fit_coeffs, self.powers):
            n2 = n2 + c * w ** p
        return np.sqrt(n2)

    def n(self, wl_um: Any) -> np.ndarray:
        w = np.asarray(wl_um, dtype=float)
        out = self._smooth(w)
        if len(self.wl_um) > 1:
            out = out + np.interp(w, np.asarray(self.wl_um), self._res)
        else:
            out = out + self._res[0]
        return out

    def covers(self, wl_um: float, tol: float = 1e-9) -> bool:
        return self.wl_um[0] - tol <= wl_um <= self.wl_um[-1] + tol

    def describe(self) -> dict:
        return {"kind": self.kind, "source": self.source, "table_wavelengths_um": list(self.wl_um),
                "table_index": list(self.index),
                "smooth_curve": {"form": "n^2 = sum a_i * wavelength_um^p_i (+ linearly interpolated residual)",
                                 "powers": list(self.powers), "coefficients": list(self.fit_coeffs),
                                 "fit_rms": self.fit_rms, "fit_max": self.fit_max}}

    def source_text(self) -> str:
        return f"굴절률 표 {len(self.wl_um)}점 ({self.source}), 매끈한 곡선 맞춤 오차 최대 {self.fit_max:.1e}"


# Buchdahl three-term model  n(l) = n_d + v1 w + v2 w^2 + v3 w^3,  w = (l - l_d) / (1 + 2.5 (l - l_d)).
# v1..v3 are regressions on (n_d, V_d) over catalog glasses.  The regression coefficients below are those of the
# open-source optical design package "optiland" (MIT licence, AbbeMaterial model "buchdahl", d line); they are used
# unchanged so that a lens exported as (n_d, V_d) is traced with the same index by programs using that model.
_BUCHDAHL_ALPHA = 2.5
_BUCHDAHL_V1 = (0.004160, 4.462559, 2.326660, 0.002330, -0.003697, -4.697604)   # 1, 1/V, 1/V^2, n, n^2, n/V
_BUCHDAHL_V2 = (0.066434, -7.636396, 12.597434, -0.037014, 5.551013)             # 1, 1/V, 1/V^2, n^2, n/V
_BUCHDAHL_V3 = (-0.032218, 2.230357, -103.318994, -0.009654, 1.934983)           # 1, 1/V, 1/V^2, n^2, n/V

MODEL_GLASS_MODELS = ("buchdahl", "cauchy")


@dataclass
class ModelGlass(Material):
    """Glass known only by n_d and V_d (fictitious / model glass of a design file).

    Two numbers cannot carry the partial dispersion, so every model is an approximation:

    ``buchdahl`` (default)  three-term Buchdahl curve whose terms are regressions on (n_d, V_d) over catalog
                            glasses.  Measured against the published Sellmeier curves of a crown, two flints and
                            fused silica in 0.44 - 0.66 um (tests/design/test_materials.py): index error up to
                            1e-4 (crown), 3e-5 (flints), 2e-4 (fused silica); n_F - n_C within 0.2 %.
                            Optical plastics are outside that regression: not verified, expect more.
    ``cauchy``              n = A + B / l^2 through n_d with n_F - n_C = (n_d - 1) / V_d exactly.  Same glasses:
                            1e-4 (crown), 2e-4 (silica), but 7e-4 and 2.4e-3 for the flints (too little curvature
                            in the blue).

    The design program's own model-glass formula is not published, so indices at wavelengths other than d differ
    from the program by a similar amount.  V_d = 0 (or infinite) means "no dispersion".
    """

    name: str = ""
    n_d: float = 1.5
    v_d: float = 0.0
    model: str = "buchdahl"
    kind: str = "model_nd_vd"

    def __post_init__(self) -> None:
        if self.model not in MODEL_GLASS_MODELS:
            raise ValueError(f"unknown model glass dispersion {self.model!r}")

    def n(self, wl_um: Any) -> np.ndarray:
        w = np.asarray(wl_um, dtype=float)
        nd, vd = self.n_d, self.v_d
        if not vd or math.isinf(vd):
            return np.full_like(w, nd, dtype=float)
        if self.model == "cauchy":
            b = ((nd - 1.0) / vd) / (1.0 / F_LINE ** 2 - 1.0 / C_LINE ** 2)
            return nd + b * (1.0 / w ** 2 - 1.0 / D_LINE ** 2)
        iv, iv2, n2, nv = 1.0 / vd, 1.0 / vd ** 2, nd * nd, nd / vd
        c = _BUCHDAHL_V1
        v1 = c[0] + c[1] * iv + c[2] * iv2 + c[3] * nd + c[4] * n2 + c[5] * nv
        c = _BUCHDAHL_V2
        v2 = c[0] + c[1] * iv + c[2] * iv2 + c[3] * n2 + c[4] * nv
        c = _BUCHDAHL_V3
        v3 = c[0] + c[1] * iv + c[2] * iv2 + c[3] * n2 + c[4] * nv
        d = w - D_LINE
        om = d / (1.0 + _BUCHDAHL_ALPHA * d)
        return nd + v1 * om + v2 * om ** 2 + v3 * om ** 3

    def nd(self) -> float:
        return float(self.n_d)

    def describe(self) -> dict:
        return {"kind": self.kind, "n_d": float(self.n_d), "v_d": float(self.v_d), "dispersion_model": self.model}

    def source_text(self) -> str:
        return f"모델 유리 n_d={self.n_d:.6g}, V_d={self.v_d:.6g} (분산 근사: {self.model})"


def two_number_model(material: Material, wavelengths_um: Iterable[float], model: str = "buchdahl") -> dict:
    """(n_d, V_d) of a material and the index error of the two-number model at the given wavelengths.

    Returns ``{"n_d", "v_d", "errors": [...], "max_abs_error"}`` with error = model index - true index.
    """
    nd, vd = material.nd(), material.vd()
    mg = ModelGlass(material.name, nd, 0.0 if math.isinf(vd) else vd, model=model)
    wl = np.asarray(list(wavelengths_um), dtype=float)
    err = mg.n(wl) - material.n(wl)
    return {"n_d": nd, "v_d": vd, "errors": [float(e) for e in err], "max_abs_error": float(np.max(np.abs(err)))}


# ----------------------------------------------------------------------------------------------------------------
# catalog files
# ----------------------------------------------------------------------------------------------------------------
def read_agf(path: str | Path) -> dict[str, FormulaGlass]:
    """Read a glass catalog file.  Returns ``{normalised name: FormulaGlass}``; records with an unknown formula
    number or without coefficients are skipped."""
    text, _ = read_text_auto(path)
    out: dict[str, FormulaGlass] = {}
    cur: Optional[FormulaGlass] = None
    fname = Path(path).name

    def close(g: Optional[FormulaGlass]) -> None:
        if g is not None and g.coeffs and g.formula in AGF_FORMULAS:
            out.setdefault(norm_name(g.name), g)

    for line in text.splitlines():
        p = line.split()
        if len(p) < 2:
            continue
        key = p[0].upper()
        if key == "NM":
            close(cur)
            try:
                cur = FormulaGlass(name=p[1], formula=int(round(to_float(p[2]))), catalog=fname)
                if len(p) > 5 and is_number(p[4]) and is_number(p[5]):
                    cur.nd_catalog, cur.vd_catalog = to_float(p[4]), to_float(p[5])
            except (ValueError, IndexError):
                cur = None
        elif cur is None:
            continue
        elif key == "CD":
            cur.coeffs = [to_float(a) for a in p[1:] if is_number(a)]
        elif key == "TD":
            v = [to_float(a) for a in p[1:] if is_number(a)]
            if len(v) >= 7:
                cur.ref_temperature_c = v[6]
        elif key == "LD":
            v = [to_float(a) for a in p[1:] if is_number(a)]
            if len(v) >= 2:
                cur.wl_min, cur.wl_max = v[0], v[1]
    close(cur)
    return out


def read_index_csv(path: str | Path) -> dict[str, tuple[list[float], list[float]]]:
    """Read a table ``name, wavelength_um, n`` (one row per point; header line and ``#`` comments allowed)."""
    text, _ = read_text_auto(path)
    rows: dict[str, tuple[list[float], list[float]]] = {}
    for rec in csv.reader(text.splitlines()):
        rec = [a.strip() for a in rec]
        if len(rec) < 3 or not rec[0] or rec[0].startswith("#"):
            continue
        if not (is_number(rec[1]) and is_number(rec[2])):
            continue                                   # header line
        w, v = rows.setdefault(rec[0], ([], []))
        w.append(to_float(rec[1]))
        v.append(to_float(rec[2]))
    return rows


# ----------------------------------------------------------------------------------------------------------------
# glass lists that come with the program
# ----------------------------------------------------------------------------------------------------------------
BUILTIN_DIR = Path(__file__).resolve().parent / "glass"
#: the lists, in the order a glass name without a catalog is looked up
BUILTIN_ORDER = ("SCHOTT", "OHARA", "HOYA", "HIKARI", "CDGM", "SUMITA")
#: other catalog names design files use for one of the lists
BUILTIN_CATALOG_ALIAS = {"NIKON": "HIKARI", "NIKONHIKARI": "HIKARI", "HIKARIGLASS": "HIKARI"}
#: former glass names whose published dispersion formula is that of the current glass: (list, name) -> name
BUILTIN_FORMER_NAMES = {("SCHOTT", "BK7"): "NBK7"}
_BUILTIN: Optional[dict[str, dict[str, FormulaGlass]]] = None


def builtin_catalogs() -> dict[str, dict[str, FormulaGlass]]:
    """``{list name: {normalised glass name: glass}}`` of the lists that come with the program (read once)."""
    global _BUILTIN
    if _BUILTIN is None:
        books: dict[str, dict[str, FormulaGlass]] = {}
        for cat in BUILTIN_ORDER:
            p = BUILTIN_DIR / f"{cat}.agf"
            if p.is_file():
                book = read_agf(p)
                for g in book.values():
                    g.catalog, g.builtin = cat, True
                books[cat] = book
        _BUILTIN = books
    return _BUILTIN


def _builtin_list(word: str, prefix: bool = False) -> Optional[str]:
    """The list a catalog word names (``SCHOTT``, ``Nikon``; with ``prefix`` also ``SCHOTT_2017``, ``NIKON_2017``)."""
    books = builtin_catalogs()
    k = norm_name(word)
    k = BUILTIN_CATALOG_ALIAS.get(k, k)
    if k in books:
        return k
    if prefix:
        hit = next((c for c in books if k.startswith(c)), None)
        if hit is None:
            for a in sorted(BUILTIN_CATALOG_ALIAS, key=len, reverse=True):
                if k.startswith(a) and BUILTIN_CATALOG_ALIAS[a] in books:
                    return BUILTIN_CATALOG_ALIAS[a]
        return hit
    return None


def _builtin_glass(cat: str, key: str) -> Optional[FormulaGlass]:
    book = builtin_catalogs()[cat]
    g = book.get(key)
    if g is None:
        now = BUILTIN_FORMER_NAMES.get((cat, key))
        if now is not None and now in book:
            g = replace(book[now], remark=f"재질 이름 {key} 은 {book[now].name} 의 옛 이름이라 (공개된 굴절률 식이 같음) "
                                          f"기본 유리 목록 {cat} 의 {book[now].name} 로 읽었습니다.")
    return g


def find_builtin(name: str, catalogs: Sequence[str] = ()) -> Optional[FormulaGlass]:
    """A glass of the lists that come with the program, or ``None``.

    ``GLASS_CATALOG`` (the catalog names one of the lists): only that list is searched, so a glass is never taken
    from another maker's list under the same name.  A name without a catalog: the lists named in ``catalogs``
    first, then all lists in ``BUILTIN_ORDER``.  The glass then carries a ``caution`` when the choice is a guess:
    several makers have the name and nothing decides between them (the first is used), or the file names
    catalogs and the glass comes from none of them (another maker's glass of the same name).
    """
    books = builtin_catalogs()
    if not books:
        return None
    if "_" in name:
        gname, suffix = name.rsplit("_", 1)
        cat = _builtin_list(suffix)
        if cat is not None:
            return _builtin_glass(cat, norm_name(gname))
    key = norm_name(name)
    for c in catalogs:
        cat = _builtin_list(c, prefix=True)
        if cat is not None:
            g = _builtin_glass(cat, key)
            if g is not None:
                return g
    have = [cat for cat in books if _builtin_glass(cat, key) is not None]
    if not have:
        return None
    g = _builtin_glass(have[0], key)
    if len(have) > 1:
        g = replace(g, caution=f"재질 이름 {name} 이 기본 유리 목록의 여러 회사 ({', '.join(have)}) 에 있어 {have[0]} 것을 "
                               f"썼습니다. 다른 회사 유리면 이름을 {name}_{have[1]} 처럼 적거나 그 회사의 카탈로그나 굴절률 "
                               f"표를 주세요.")
    elif catalogs:
        g = replace(g, caution=f"재질 이름 {name} 을 파일이 적은 카탈로그 ({', '.join(catalogs)}) 에서 찾지 못해, 같은 "
                               f"이름이 있는 기본 유리 목록 {have[0]} 의 유리를 썼습니다. 이름만 같은 다른 유리일 수 "
                               f"있으니 굴절률을 확인하고, 다르면 그 카탈로그나 굴절률 표를 주세요.")
    return g


class GlassLibrary:
    """Where material names are looked up: tables first (private catalog, CSV), then catalog files, and last the
    glass lists that come with the program (``builtin=False`` leaves them out)."""

    def __init__(self, builtin: bool = True) -> None:
        self._tables: dict[str, Material] = {}
        self._agf_files: list[Path] = []
        self._agf_cache: dict[Path, dict[str, FormulaGlass]] = {}
        self._makers: dict[Path, Optional[str]] = {}
        self._places: list[str] = []
        self._passed: dict[str, str] = {}          # name not found -> the catalog file that holds it but was not asked
        self.builtin = builtin

    def child(self) -> "GlassLibrary":
        """A library that shares the catalog files of this one but keeps its own tables (the private catalog of
        one design file must not leak into the next file read with the same library)."""
        c = GlassLibrary(self.builtin)
        c._tables = dict(self._tables)
        c._agf_files = self._agf_files
        c._agf_cache = self._agf_cache
        c._makers = self._makers
        c._passed = self._passed
        c._places = list(self._places)
        return c

    # ------------------------------------------------------------------ sources
    def add_folder(self, folder: str | Path) -> int:
        """Register every ``*.agf`` file of a folder (not read until needed).  Returns the number found."""
        f = Path(folder)
        if not f.is_dir():
            raise FileNotFoundError(f"재질 폴더가 없습니다: {folder}")
        files = sorted(p for p in f.iterdir() if p.is_file() and p.suffix.lower() == ".agf")
        for p in files:
            if p not in self._agf_files:
                self._agf_files.append(p)
        self._places.append(f"재질 폴더 {f} (.agf {len(files)}개)")
        return len(files)

    def add_agf(self, path: str | Path) -> None:
        p = Path(path)
        if p not in self._agf_files:
            self._agf_files.append(p)
        self._places.append(f"카탈로그 파일 {p}")

    def add_csv(self, path: str | Path) -> list[str]:
        rows = read_index_csv(path)
        for name, (w, v) in rows.items():
            self._tables[norm_name(name)] = TableGlass(name, w, v, source=f"CSV {Path(path).name}")
        self._places.append(f"굴절률 표 {path} (재질 {len(rows)}개)")
        return list(rows)

    def add_table(self, name: str, wl_um: Sequence[float], index: Sequence[float], source: str) -> Material:
        g = TableGlass(name, list(wl_um), list(index), source=source)
        self._tables[norm_name(name)] = g
        self.note_place(source)
        return g

    def note_place(self, text: str) -> None:
        if text not in self._places:
            self._places.append(text)

    def places(self) -> list[str]:
        """Everything that is searched, in words (for the message of a glass that was not found)."""
        out = list(self._places)
        if self.builtin:
            books = builtin_catalogs()
            if books:
                out.append("기본 유리 목록 (" + ", ".join(f"{c} {len(b)}종" for c, b in books.items())
                           + "; 제조사 공개 카탈로그의 표준값)")
            gone = [f"{c}.agf" for c in BUILTIN_ORDER if c not in books]
            if gone:
                out.append("기본 유리 목록 파일이 없음: " + ", ".join(gone)
                           + " (프로그램 폴더가 온전하지 않습니다. 프로그램을 다시 받아 주세요)")
        return out

    def passed_over(self, names: Sequence[str]) -> list[str]:
        """For names ``find`` did not find: the catalog files the user gave that hold the glass but were not asked,
        because their file name says they are another maker's catalog (lines for the message)."""
        return [self._passed[n] for n in names if n in self._passed]

    # ------------------------------------------------------------------ lookup
    def _catalog(self, p: Path) -> dict[str, FormulaGlass]:
        if p not in self._agf_cache:
            self._agf_cache[p] = read_agf(p)
        return self._agf_cache[p]

    def _maker_of(self, p: Path) -> Optional[str]:
        """The maker of the lists a catalog file's name names (``CDGM.AGF``, ``schott_2017.agf``), else ``None``."""
        if p not in self._makers:
            self._makers[p] = _builtin_list(p.stem, prefix=True)
        return self._makers[p]

    def _list_named_before(self, gkey: str, cats: Sequence[str], maker: str) -> Optional[FormulaGlass]:
        """Glass ``gkey`` of the list of a maker that ``cats`` names before ``maker`` (anywhere, if ``cats`` does
        not name ``maker`` at all), unless the user gave a catalog file for that maker."""
        for c in cats:
            cat = _builtin_list(c, prefix=True)
            if cat is None:
                continue
            if cat == maker:
                break
            if any(self._maker_of(p) == cat or c in p.stem.upper() for p in self._agf_files):
                continue                                   # the user's own catalog of that maker has been searched
            g = _builtin_glass(cat, gkey)
            if g is not None:
                return g
        return None

    def find(self, name: str, catalogs: Sequence[str] = ()) -> Optional[Material]:
        """Look a glass name up.  ``catalogs``: catalog names to try first (file names without extension).

        Tried in this order: tables (exact normalised name); catalog files named in ``catalogs``; all other
        catalog files; the glass lists that come with the program (``find_builtin``).  A name of the form
        ``GLASS_CATALOG`` is also tried as glass ``GLASS`` in catalog ``CATALOG``.

        With the lists, a catalog file whose name names one of their makers (``CDGM.AGF``) counts as that maker's
        catalog: it is not searched for ``GLASS_OTHERMAKER`` (that name is found in the other maker's list or not
        at all), and for a name without a maker it does not come before the list of a maker the design file names
        earlier.  Catalog files with any other name are searched for every name, as before.

        A catalog file of the user that holds the glass and is not used is never passed in silence: the glass of
        the list that is used instead carries a ``caution`` that names both, and when nothing is found
        ``passed_over`` names the file.
        """
        key = norm_name(name)
        if key in self._tables:
            return self._tables[key]
        hints = tuple(c.upper() for c in catalogs)
        tries: list[tuple[str, tuple[str, ...], Optional[str]]] = [(key, hints, None)]
        if "_" in name:
            g, cat = name.rsplit("_", 1)
            tries.insert(0, (norm_name(g), (cat.upper(),) + hints, _builtin_list(cat) if self.builtin else None))
        for gkey, cats, maker in tries:
            if gkey in self._tables:
                return self._tables[gkey]
            ordered = ([p for c in cats for p in self._agf_files if c and c in p.stem.upper()]
                       + [p for p in self._agf_files])
            seen: set[Path] = set()
            for p in ordered:
                if p in seen:
                    continue
                seen.add(p)
                of = self._maker_of(p) if self.builtin else None
                if maker is not None and of is not None and of != maker:
                    continue                               # another maker's catalog: not for GLASS_MAKER
                hit = self._catalog(p).get(gkey)
                if hit is None:
                    continue
                if maker is None and of is not None:
                    first = self._list_named_before(gkey, cats, of)
                    if first is not None:
                        return replace(first, caution=(
                            f"재질 이름 {name} 은 주신 카탈로그 {p.name} 에도 있지만, 설계 파일이 적은 카탈로그 "
                            f"({', '.join(c for c in cats if c)}) 의 순서에 따라 기본 유리 목록 {first.catalog} 의 "
                            f"{first.name} 을 썼습니다. 주신 카탈로그의 유리가 맞다면 재질 이름을 {hit.name}_{of} 로 "
                            f"적거나 굴절률 표에 넣어 주세요."))
                return hit
        found = find_builtin(name, catalogs) if self.builtin else None
        if found is None and self.builtin:
            for gkey, _, maker in tries:                   # the user's files that were not asked for GLASS_MAKER
                held = [p for p in self._agf_files if maker is not None
                        and self._maker_of(p) not in (None, maker) and gkey in self._catalog(p)]
                if held:
                    p = held[0]
                    glass, of = self._catalog(p)[gkey].name, self._maker_of(p)
                    self._passed[name] = (
                        f"주신 카탈로그 {', '.join(q.name for q in held)} 에 {glass} 이(가) 있지만, 파일 이름이 {of} "
                        f"카탈로그라서 {name} 로는 찾지 않았습니다. 그 유리가 맞다면 재질 이름을 {glass}_{of} 로 적고, "
                        f"여러 회사의 유리를 모은 파일이면 파일 이름이 회사 이름으로 시작하지 않게 바꿔 주세요.")
        return found


def parse_mil_number(name: str) -> Optional[tuple[float, float]]:
    """Six-digit glass number ``nnnvvv`` -> (n_d = 1.nnn, V_d = vv.v); ``None`` if the name is not one."""
    if re.fullmatch(r"\d{6}", name):
        return 1.0 + int(name[:3]) / 1000.0, int(name[3:]) / 10.0
    return None

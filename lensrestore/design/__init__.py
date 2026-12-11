# -*- coding: utf-8 -*-
"""Lens design files -> a checked, neutral lens description.

    from lensrestore.design import read_design, compute_sheet
    lens = read_design("lens.zmx", materials="glass_catalogs")      # or a ".seq" file
    sheet = compute_sheet(lens)                                      # EFL, F-number, distortion, RI, CRA, MTF ...
    print("\\n".join(lens.notes.lines()))                             # everything the import did

Modules: ``model`` (data classes), ``materials`` (index of refraction), ``surfaces`` (sag of every surface type),
``trace`` (ray tracing), ``metrics`` (the numbers), ``zemax`` / ``codev`` (the two readers), ``check`` (command
line sheet and comparison with the design program's own numbers), ``export`` (neutral and renderer formats).
Only numpy, scipy and pyyaml are needed.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional, Union

from ._finish import ReadOptions
from .materials import GlassLibrary
from .model import (DesignError, ImportNotes, LensDesign, MissingMaterialError, OutOfScopeError, RayTraceError,
                    Surface)

PathLike = Union[str, Path]

__all__ = ["read_design", "build_library", "compute_sheet", "ReadOptions", "GlassLibrary", "LensDesign", "Surface",
           "ImportNotes", "DesignError", "OutOfScopeError", "MissingMaterialError", "RayTraceError",
           "SUPPORTED_EXTENSIONS"]

SUPPORTED_EXTENSIONS = (".zmx", ".seq")


def _as_list(v) -> list:
    if v is None:
        return []
    if isinstance(v, (str, Path)):
        return [v]
    return list(v)


def build_library(materials: Union[PathLike, Iterable[PathLike], None] = None,
                  glass_csv: Union[PathLike, Iterable[PathLike], None] = None) -> GlassLibrary:
    """Collect the places where material names are looked up.

    ``materials``: folder(s) with glass catalog files (``*.agf``) or single catalog files;
    ``glass_csv``: table file(s) ``name, wavelength_um, n``.
    """
    lib = GlassLibrary()
    for m in _as_list(materials):
        p = Path(m)
        if p.is_dir():
            lib.add_folder(p)
        elif p.is_file():
            lib.add_agf(p)
        else:
            raise FileNotFoundError(f"재질 폴더나 카탈로그 파일이 없습니다: {m}")
    for c in _as_list(glass_csv):
        if not Path(c).is_file():
            raise FileNotFoundError(f"굴절률 표 파일이 없습니다: {c}")
        lib.add_csv(c)
    return lib


def read_design(path: PathLike, materials: Union[PathLike, Iterable[PathLike], None] = None,
                glass_csv: Union[PathLike, Iterable[PathLike], None] = None,
                options: Optional[ReadOptions] = None, library: Optional[GlassLibrary] = None) -> LensDesign:
    """Read a lens design file (``.zmx`` or ``.seq``) and return the checked lens description.

    Raises ``OutOfScopeError`` for features that are not traced (naming the surface and the feature),
    ``MissingMaterialError`` when a material cannot be resolved (listing the names and the places searched) and
    ``DesignError`` for everything else that prevents a correct import.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"설계 파일이 없습니다: {path}")
    lib = library if library is not None else build_library(materials, glass_csv)
    ext = p.suffix.lower()
    if ext == ".zmx":
        from .zemax import read_zmx
        return read_zmx(p, lib, options)
    if ext == ".seq":
        from .codev import read_seq
        return read_seq(p, lib, options)
    raise DesignError(f"읽을 수 없는 파일 형식입니다: {p.suffix} (지원: {', '.join(SUPPORTED_EXTENSIONS)})")


def compute_sheet(design: LensDesign, options=None, model=None) -> dict:
    """Shortcut for ``metrics.compute_sheet``."""
    from .metrics import compute_sheet as _cs
    return _cs(design, options, model)

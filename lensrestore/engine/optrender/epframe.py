# -*- coding: utf-8 -*-
"""Beam of a lens whose design file gives it in the entrance pupil, the way CODE V does.

A lens file of this package may carry a block ``pupil`` (written by the part of the program that reads design
files, ``lensrestore.design.export``):

  frame: entrance_pupil
  entrance_pupil_radius_mm: r          radius of the paraxial entrance pupil of the design file (its EPD or F-number)
  stop_clips: true | false             the stop surface blocks rays beyond its radius (the file gives that radius)
  field_angle_rad: [t0, t1, ...]       the fields of the design file, ascending
  half_axes: [[x+, x-, y+, y-], ...]   per field: the half axes of its vignetted pupil in units of r (one minus the
                                       vignetting factors VUX, VLX, VUY, VLY), in the frame where the field lies on +y
  chief: {surface: plane | stop, x_mm: [...], y_mm: [...], z_mm: [...]}
                                       per field: the point its chief ray passes.  'plane': a point in front of every
                                       refraction, at the height z_mm of this lens file; the chief ray is the straight
                                       line through it.  'stop': a point of the stop surface; the chief ray is the ray
                                       aimed at it (``aim.launch``)

The rays of a field are then not aimed at the stop.  They start where the rays of this tracer start (the launch plane,
or the stop when it is the first entry) at the starting point of the chief ray plus r times a point of the vignetted
pupil, all with the direction of the field: a far object point lights that pupil evenly.  The stop is a clear
aperture like the others when ``stop_clips``.  Between the fields of the design file the half axes and the chief ray
points are linear in the field angle, beyond them the end values (as the design check does).

A point P of the unit disc of the bundle grid (``pupil.pupil_grid``) goes to the pupil point
(x+ Px or x- Px, y+ Py or y- Py) by the signs of P: the rim |P| = 1 goes to the rim of the vignetted pupil (four
quarter ellipses), and a cell of the grid stands for x y times its area of the entrance pupil, which is the share of
the light it takes.  The five rays of a cell (its centre and four points a small step beside it) take the half axes
of the centre, so a cell is mapped linearly.  A half axis of zero or less (that half of the pupil fully vignetted)
darkens that half.

A lens file without ``pupil`` (or with another frame) does not come here: the tracer works as it always did.
"""
from __future__ import annotations

import math

import numpy as np
import torch

from lensrestore.engine.optrender import aim as _aim

FRAME = "entrance_pupil"
KINDS = ("plane", "stop")


def setup(tr) -> None:
    """``tr.ep``: the pupil of the lens file of ``tr`` (None for a lens file without one)."""
    doc = getattr(tr.pres, "doc", None)
    p = doc.get("pupil") if isinstance(doc, dict) else None
    if not isinstance(p, dict) or p.get("frame") != FRAME:
        tr.ep = None
        return
    th = np.asarray(p["field_angle_rad"], dtype=np.float64).reshape(-1)
    ax = np.asarray(p["half_axes"], dtype=np.float64).reshape(-1, 4)
    n = th.size
    if n < 1 or ax.shape[0] != n or (n > 1 and np.any(np.diff(th) <= 0.0)):
        raise NotImplementedError("pupil: field_angle_rad ascending and one row of half_axes (x+, x-, y+, y-) per field")
    ch = p.get("chief") or {}
    kind = str(ch.get("surface", "stop"))
    if kind not in KINDS:
        raise NotImplementedError("pupil.chief.surface is 'plane' or 'stop', not %r" % kind)
    pts = []
    for key in ("x_mm", "y_mm", "z_mm"):
        v = np.asarray(ch.get(key, [0.0] * n), dtype=np.float64).reshape(-1)
        if v.size != n:
            raise NotImplementedError("pupil.chief.%s: one value per field" % key)
        pts.append(v)
    r = float(p["entrance_pupil_radius_mm"])
    if not (math.isfinite(r) and r > 0.0):
        raise NotImplementedError("pupil.entrance_pupil_radius_mm must be a positive number")
    tr.ep = {"r": r, "clips": bool(p.get("stop_clips", True)), "th": th, "ax": ax, "kind": kind,
             "cx": pts[0], "cy": pts[1], "cz": pts[2]}


def hashed(doc) -> dict | None:
    """The part of the ``pupil`` block of a lens file that decides its rays (for ``Prescription.optical_hash``)."""
    p = doc.get("pupil") if isinstance(doc, dict) else None
    if not isinstance(p, dict) or p.get("frame") != FRAME:
        return None
    return {k: p[k] for k in ("frame", "entrance_pupil_radius_mm", "stop_clips", "field_angle_rad", "half_axes", "chief")
            if k in p}


def _angles(theta) -> np.ndarray:
    if torch.is_tensor(theta):
        return theta.detach().to("cpu", torch.float64).numpy().reshape(-1)
    return np.asarray(theta, dtype=np.float64).reshape(-1)


def _t(tr, a) -> torch.Tensor:
    return torch.as_tensor(np.asarray(a, dtype=np.float64), dtype=tr.dtype, device=tr.device)


def _wl(tr, widx, n: int) -> torch.Tensor:
    if isinstance(widx, (int, np.integer)):
        return torch.full((n,), int(widx), dtype=torch.long, device=tr.device)
    return torch.as_tensor(widx, dtype=torch.long, device=tr.device).reshape(-1).expand(n)


def axes(tr, theta) -> list:
    """Half axes (x+, x-, y+, y-) of the vignetted pupil at the field angles ``theta``, in units of the pupil radius:
    four 1-d tensors on the device of ``tr``."""
    e = tr.ep
    t = _angles(theta)
    return [_t(tr, np.interp(t, e["th"], e["ax"][:, k])) for k in range(4)]


def chief_start(tr, theta, widx):
    """Starting points (x, y) of the chief rays of the field angles ``theta`` (1-d) at the wavelengths ``widx`` (an
    index or one per angle): where the rays of the tracer start.  Not a number where the chief ray of a stop point
    is not found."""
    e = tr.ep
    t = _angles(theta)
    px = np.interp(t, e["th"], e["cx"])
    py = np.interp(t, e["th"], e["cy"])
    if e["kind"] == "plane":                           # the straight line through the point, back to z = 0
        pz = np.interp(t, e["th"], e["cz"])
        return _t(tr, px), _t(tr, py - (pz - float(tr.zv[0])) * np.tan(t))
    xs, ys = _t(tr, px), _t(tr, py)
    if tr.k_stop == 0:                                 # the stop is the first entry: the rays start on it
        return xs, ys
    th = _t(tr, t)
    with torch.no_grad():
        x, y, _ = _aim.launch(tr, xs, ys, torch.zeros_like(th), torch.sin(th), torch.cos(th), _wl(tr, widx, t.size))
    return x, y


def chief(tr, theta, widx, z_end=None):
    """The chief rays of the field angles ``theta`` (``Tracer.chief_rays``), without apertures."""
    th = _t(tr, _angles(theta))
    x0, y0 = chief_start(tr, th, widx)
    w = widx if isinstance(widx, (int, np.integer)) else _wl(tr, widx, th.numel())
    return tr.trace(x0, y0, torch.zeros_like(th), torch.sin(th), torch.cos(th), w, z_end=z_end, apertures=False,
                    launch=True)


def _scales(Px, Py, xp, xm, yp, ym):
    """Half axes that a point of the unit disc takes by its signs (the angle axes broadcast against the points)."""
    sx = torch.where(Px >= 0, xp, xm)
    sy = torch.where(Py >= 0, yp, ym)
    return sx, sy


def bundle_rays(tr, X, Y, tb, wb, z_ref):
    """The rays of the bundles of the wave-front tables (``pupil.trace_bundles``) and the energy of their cells.

    ``X``, ``Y``: (5, nb, J) points of the unit pupil grid (the centres and their four neighbours), ``tb`` (nb,)
    field angles, ``wb`` (nb,) wavelength indices.  Traced as the stop-aimed rays were (to ``z_ref``, apertures as
    margins).  The first row of the margins is the rim of the vignetted pupil (1 - |P|, in units of the grid), then
    the stop when it clips, then the clear apertures and the refraction rows of the tracer.  The energy is (nb, J):
    the area of the entrance pupil a cell stands for, per area of the cell."""
    e = tr.ep
    shp = X.shape
    xp, xm, yp, ym = (a[:, None] for a in axes(tr, tb))
    sx, sy = _scales(X[0], Y[0], xp, xm, yp, ym)
    dark = (sx <= 0.0) | (sy <= 0.0)
    x0, y0 = chief_start(tr, tb, wb)
    U = x0[None, :, None] + e["r"] * sx[None] * X
    V = y0[None, :, None] + e["r"] * sy[None] * Y
    mt = torch.sin(tb)[None, :, None].expand(shp)
    nt = torch.cos(tb)[None, :, None].expand(shp)
    wt = wb[None, :, None].expand(shp)
    res = tr.trace(U.reshape(-1), V.reshape(-1), torch.zeros(U.numel(), dtype=U.dtype, device=U.device), mt.reshape(-1),
                   nt.reshape(-1), wt.reshape(-1), z_end=z_ref, apertures=False, record=True, launch=True)
    rim = (1.0 - torch.sqrt(X * X + Y * Y)).masked_fill(dark[None].expand(shp), -1.0).reshape(-1)
    rows = [rim[None]]
    if e["clips"]:
        rows.append((tr.r_stop - res.hit_r[tr.k_stop])[None])
    rows.append(res.margins[1:])
    res.margins = torch.cat(rows, 0)
    ew = torch.where(dark, torch.zeros_like(sx), sx * sy)
    return res, ew


def trace_field(tr, theta_rad, px, py, wl_idx, **kw):
    """``Tracer.trace_field``: rays of one field angle through the points (px, py) of its unit pupil (the vignetted
    entrance pupil).  With apertures (the default) points beyond the rim of that pupil and rays beyond the stop when
    it clips are not valid."""
    e = tr.ep
    th = float(theta_rad)
    px = tr.tensor(px)
    py = tr.tensor(py)
    xp, xm, yp, ym = (float(a[0]) for a in axes(tr, [th]))
    sx = torch.where(px >= 0, torch.full_like(px, xp), torch.full_like(px, xm))
    sy = torch.where(py >= 0, torch.full_like(py, yp), torch.full_like(py, ym))
    x0, y0 = chief_start(tr, [th], wl_idx if isinstance(wl_idx, (int, np.integer)) else int(wl_idx))
    apertures = bool(kw.pop("apertures", True))
    record = bool(kw.pop("record", False))
    kw.pop("launch", None)
    kw.pop("cells", None)
    clip = apertures and e["clips"]
    l, m, n = tr.chief_direction(th)
    res = tr.trace(x0[0] + e["r"] * sx * px, y0[0] + e["r"] * sy * py, l, m, n, wl_idx, apertures=apertures,
                   record=record or clip, launch=True, **kw)
    if apertures:
        res.valid = res.valid & (torch.sqrt(px * px + py * py) <= 1.0 + 1e-12) & (sx > 0.0) & (sy > 0.0)
    if clip:
        res.valid = res.valid & (res.hit_r[tr.k_stop] <= tr.r_stop * (1.0 + 1e-12))
        if not record:
            res.margins = None
            res.hit_r = None
    return res


def rms_wavefront_metric(tr, theta, wl_idx, weights, z_planes, z_xp, n_p=32):
    """``pupil.rms_wavefront_metric`` over the vignetted entrance pupil: per plane, the weighted mean square of the
    wave front (in waves) left after piston and tilt, the points weighted with the area of the pupil they stand for."""
    from lensrestore.engine.optrender.pupil import pupil_grid
    e = tr.ep
    Px, Py, _ = pupil_grid(n_p)
    J = Px.size
    th = np.asarray(theta, dtype=np.float64).reshape(-1)
    wi = np.asarray(wl_idx, dtype=np.int64).reshape(-1)
    wts = np.asarray(weights, dtype=np.float64)
    dev, dt = (tr.device, tr.dtype)
    B = th.size
    Pxt = torch.as_tensor(Px, dtype=dt, device=dev).expand(B, J)
    Pyt = torch.as_tensor(Py, dtype=dt, device=dev).expand(B, J)
    tbv = torch.as_tensor(th, dtype=dt, device=dev)
    wb1 = torch.as_tensor(wi, dtype=torch.long, device=dev)
    xp, xm, yp, ym = (a[:, None] for a in axes(tr, th))
    sx, sy = _scales(Pxt, Pyt, xp, xm, yp, ym)
    x0, y0 = chief_start(tr, th, wb1)
    Uq, Vq = (sx * Pxt, sy * Pyt)                       # the pupil point in units of the pupil radius
    tb = tbv[:, None].expand(B, J)
    wb = wb1[:, None].expand(B, J)
    z_last = tr.zv[tr.S - 1]
    res = tr.trace((x0[:, None] + e["r"] * Uq).reshape(-1), (y0[:, None] + e["r"] * Vq).reshape(-1),
                   torch.zeros(B * J, dtype=dt, device=dev), torch.sin(tb).reshape(-1), torch.cos(tb).reshape(-1),
                   wb.reshape(-1), z_end=z_last, apertures=True, record=e["clips"], launch=True)
    x0r, y0r = (res.x.reshape(B, J), res.y.reshape(B, J))
    L, M, N = (res.L.reshape(B, J), res.M.reshape(B, J), res.N.reshape(B, J))
    opl0 = res.opl.reshape(B, J)
    val = res.valid.reshape(B, J) & (torch.sqrt(Pxt * Pxt + Pyt * Pyt) <= 1.0) & (sx > 0.0) & (sy > 0.0)
    if e["clips"]:
        val = val & (res.hit_r[tr.k_stop] <= tr.r_stop * (1.0 + 1e-12)).reshape(B, J)
    ch = chief(tr, th, wb1, z_end=z_last)
    lam = torch.as_tensor([tr.wavelengths_um[int(w)] * 0.001 for w in wi], dtype=dt, device=dev)
    sw = torch.sqrt(torch.where(val, sx * sy, torch.zeros_like(sx)))
    A = torch.stack([sw, Uq * sw, Vq * sw], -1)
    AtA = A.transpose(1, 2) @ A
    out = []
    for zp in z_planes:
        t = (zp - z_last) / N
        x, y, opl = (x0r + t * L, y0r + t * M, opl0 + t)
        tc = (zp - z_last) / ch.N
        pcx = ch.x + tc * ch.L
        pcy = ch.y + tc * ch.M
        opc = ch.opl + tc
        R = (zp - z_xp) / ch.N
        dxs = x - pcx[:, None]
        dys = y - pcy[:, None]
        b = L * dxs + M * dys
        cc = dxs * dxs + dys * dys - (R * R)[:, None]
        tau = -b - torch.sqrt(torch.clamp(b * b - cc, min=0.0))
        W = (opl + tau - (opc - R)[:, None]) / lam[:, None]
        Wv = torch.where(val, W, torch.zeros_like(W)) * sw
        coef = torch.linalg.solve(AtA + 1e-12 * torch.eye(3, dtype=dt, device=dev), A.transpose(1, 2) @ Wv[..., None])
        resid = Wv - (A @ coef).squeeze(-1)
        ms = (resid ** 2).sum(1) / torch.clamp((sw * sw).sum(1), min=1e-300)
        out.append(float((torch.as_tensor(wts, dtype=dt, device=dev) * ms).sum()))
    return np.array(out)

# -*- coding: utf-8 -*-
"""Rays of a lens whose aperture stop is not the first surface.

The tracer of this package is asked for a ray by the point where it passes the stop, (x, y) in millimetres on the
stop surface, and by its direction in front of the lens.  With the stop in front of the lens that point is where the
ray starts.  With the stop inside the lens the lens file begins with a plane in front of the first surface (role
``launch``); a ray starts on that plane, and its starting point is found so that the ray, traced through the surfaces
in front of the stop, meets the stop surface at the point that was asked for (ray aiming).  Everything else of the
tracer keeps its meaning: the pupil of the wave-front tables is the stop, the chief ray is the ray through the centre
of the stop, the marginal ray passes its edge.

How a starting point is found:

*  a table per wavelength, made once per lens: for field angles from the axis outwards, the starting height of the
   chief ray and the local magnification of the stop there, along and across the meridional plane.  The chief ray is
   followed from one angle to the next: the scan of the launch plane for an angle is centred on the height that the
   two angles before it point to, so the table reaches as far as the chief ray can be traced to the stop, whatever
   the size of the stop and however far the real chief ray starts from the paraxial one.  A crossing found by the
   scan is narrowed by halving;
*  a ray is looked for from the chief ray of its field angle outwards.  With the local magnification of the table
   the chief ray gives a linear estimate of the starting point.  The stop point does not grow linearly away from the
   chief ray (in a fast lens with the stop behind strong elements it is off by several per cent at the rim of the
   pupil), so the estimate of a ray near the rim lies BEYOND the rim: where a strong asphere may be past the part
   its terms were made for, and where a search can settle on a ray that is no ray of the lens.  The straight line
   from the chief ray towards the estimate is therefore followed outwards (``_first_reach``), and the search starts
   just short of the place where the stop point, measured along the direction of the point asked for, first
   reaches that point.  From there the ray is corrected by Newton steps with a measured Jacobian (forward
   differences); a step that leads to a ray that cannot be traced, to a larger error, or far away from the start
   is halved.  A ray counts as found when it meets the stop within ``TOL_MM`` of the point asked for.  Where that
   does not find the ray (near the edge of what the surfaces in front of the stop let through, where the stop point
   runs away from any straight line of starting points), the point asked for is moved out from the stop centre in
   the steps of ``WALK``, each ray found from the ray of the step before: the ray of a stop point is the ray that
   the chief ray turns into when its stop point is moved there along the straight line from the stop centre.  A
   ray that is not found this way either is not a ray of the lens (it is returned as not valid, with a starting
   point that is not a number);
*  rays that come in groups of five (``cells=5``: the bundles of the wave-front tables ask for the centre of every
   cell of their grid over the stop and for four points a small step beside it) are found from the centre: the
   search above finds the centres and leaves the Jacobian it measured there; a neighbour starts from the centre's
   starting point moved by that Jacobian and takes two corrections with the same Jacobian, each one trace.  The
   second correction is taken without a trace after it only where the first one shrank the error far enough that
   what is left is below a tenth of ``TOL_MM``; every other neighbour goes through the search above.  (Measured on
   a lens with the stop behind its first element: ten traces of the surfaces in front of the stop per ray with the
   search, two per neighbour this way.)

How much light a part of the stop takes (``cell_energy``): the light of a far object point lights the launch plane
evenly, not the stop.  The entrance pupil is the stop seen through the surfaces in front of it, with their
aberrations, so equal parts of the stop do not take equal parts of that light, and the whole stop takes another
amount at another field angle.  The bundles of the wave-front tables weight every cell of their grid over the stop
with the area of the launch plane whose rays pass through that cell.

A lens with the stop in front (the stop is the first entry of the lens file) does not come here at all.
"""
from __future__ import annotations

import math

import torch

TH_MAX_DEG = 62.0        # the table of chief rays ends here (the table build scans field angles up to 60 degrees)
N_TH = 249               # 0.25 degree
N_SCAN = 129             # points of the scan of the launch plane for one field angle
SCAN = 2.0               # half width of that scan in entrance pupil radii (at least twice the last step of the chief ray)
N_HALVINGS = 46          # the bracket of a chief ray shrinks below the last bit of a double
TOL_MM = 1e-10           # a ray is found when it meets the stop this close to the point asked for
ACCEPT_MM = 1e-09        # ... or this close when the steps end (a millionth of a micrometre)
FAR_MM = 1e-06           # farther than this from the point: the Jacobian is measured again
MAX_IT = 16
REACH_STEPS = (0.5, 0.8, 1.0, 1.25, 1.5, 2.0)    # of the linear estimate: no next point of a line lies beyond the next one
REACH_AIM = 0.97         # share of the stop point asked for that the next point of a line is aimed at
REACH_FROM = 0.94        # the search of a ray starts at a point of its line with this share or more
REACH_ROUNDS = 10
REACH_KEEP = 0.25        # a step that carries a ray farther from its start than this share of the way from the chief ray is not taken
REACH_SLACK = 0.01       # ... plus this share of the entrance pupil radius and the step of the table of chief rays there
WALK = (0.2, 0.4, 0.6, 0.8, 0.9, 1.0)            # of the stop point asked for, from the stop centre
WALK_KEEP = 2.0          # reach of a step of that walk, in units of the linear length of the step
LAM_MIN = 1.0 / 64.0     # a step that was halved this far without getting nearer ends the search for its ray
BLOCK = 300000           # rays solved together (three times as many are traced for a measured Jacobian); the
                         # time of a round hardly grows with its rays up to here, so fewer, larger rounds are faster
STEP_MM = 1e-07          # a neighbour (cells=5) whose error is above this after its first correction is searched
_CACHE: dict = {}
_CACHE_MAX = 8


def stop_index(surfaces) -> int:
    """Index of the stop surface (0: the stop is the first entry, rays start on it)."""
    for i, s in enumerate(surfaces):
        if s.is_stop:
            return i
    return 0


def check_layout(surfaces, stops) -> None:
    """The two layouts the tracer takes: the stop first, or a launch plane first and one stop further on."""
    if stops == [0]:
        return
    if len(stops) != 1:
        raise NotImplementedError('optrender needs exactly one stop surface')
    first = surfaces[0]
    if first.role != 'launch' or not first.is_plane or first.material is not None or first.sd is not None:
        raise NotImplementedError("a lens with the stop inside starts with a plane in air of role 'launch' (the rays start there)")
    if first.thickness < 0.0:
        raise NotImplementedError('the launch plane lies in front of the first surface (its thickness is not negative)')


def stop_diameter(ap: dict, surfaces=None):
    """Diameter of the stop surface from the aperture block of a lens file.  ``epd_mm`` names it in a file with the
    stop in front (there the stop is the entrance pupil), ``stop_diameter_mm`` in a file with the stop inside.

    With the stop inside (``surfaces`` given and the stop not their first entry) the file has to give
    ``stop_diameter_mm`` and neither ``epd_mm`` nor ``image_fno``: an entrance pupil diameter or an F-number is not
    the size of the stop surface there, and the part of the program that reads design files takes them for the beam
    in front of the lens.  Such a file is not taken, so the two never trace different lenses."""
    if surfaces is not None and stop_index(surfaces) != 0:
        if 'stop_diameter_mm' not in ap or 'epd_mm' in ap or 'image_fno' in ap:
            raise NotImplementedError("a lens file with the stop inside gives the size of its stop as aperture.stop_diameter_mm "
                                      "and neither epd_mm nor image_fno (those are not the size of the stop surface)")
        return float(ap['stop_diameter_mm'])
    for key in ('epd_mm', 'stop_diameter_mm'):
        if key in ap:
            return float(ap[key])
    return None


def aperture_key(surfaces) -> str:
    return 'epd_mm' if stop_index(surfaces) == 0 else 'stop_diameter_mm'


def _front(tr, xl, yl, L, M, N, widx):
    """Where rays that start at (xl, yl) on the launch plane meet the stop surface."""
    r = tr.trace(xl, yl, L, M, N, widx, apertures=False, s_end=tr.k_stop, launch=True)
    ok = r.valid & torch.isfinite(r.x) & torch.isfinite(r.y)
    return r.x, r.y, ok


def _meridional(tr, y, tan, widx):
    """Stop height of meridional rays: height ``y`` on the launch plane, slope ``tan`` of the direction."""
    n = 1.0 / torch.sqrt(1.0 + tan * tan)
    _, Y, ok = _front(tr, torch.zeros_like(y), y, torch.zeros_like(y), tan * n, n, widx)
    return Y, ok


def _build(tw) -> dict:
    """Table of the chief rays of the tracer ``tw`` (on the processor): per wavelength and field angle the starting
    height on the launch plane and the local magnification of the stop."""
    dt = tw.dtype
    W = len(tw.wavelengths_um)
    wl = torch.arange(W, dtype=torch.long)
    h = 1e-4
    zero = torch.zeros(W, dtype=dt)
    up, ok1 = _meridional(tw, zero + h, zero, wl)
    dn, ok2 = _meridional(tw, zero - h, zero, wl)
    tp, ok3 = _meridional(tw, zero, zero + h, wl)
    tm, ok4 = _meridional(tw, zero, zero - h, wl)
    A = (up - dn) / (2.0 * h)                             # stop height per launch height, on the axis
    B = (tp - tm) / (2.0 * h)                             # stop height per slope
    if not bool((ok1 & ok2 & ok3 & ok4 & torch.isfinite(A) & torch.isfinite(B) & (A.abs() > 1e-9)).all()):
        raise ValueError('the rays near the axis do not reach the stop surface (lens file with the stop inside)')
    d_ep = B / A                                          # the chief ray starts at  -d_ep * tan(angle)  (paraxially)
    r_ep = tw.r_stop / A.abs()
    th = torch.linspace(0.0, math.radians(TH_MAX_DEG), N_TH, dtype=dt)
    tan = torch.tan(th)
    off = torch.linspace(-1.0, 1.0, N_SCAN, dtype=dt)
    yc = torch.full((W, N_TH), math.nan, dtype=dt)
    jt = torch.full((W, N_TH), math.nan, dtype=dt)
    js = torch.full((W, N_TH), math.nan, dtype=dt)
    ok = torch.zeros((W, N_TH), dtype=torch.bool)
    lo = torch.zeros((W, N_TH), dtype=dt)
    hi = torch.zeros((W, N_TH), dtype=dt)
    sign = torch.where(A > 0, torch.ones_like(A), -torch.ones_like(A))
    # The chief ray is followed outwards from the axis, one field angle after the other (all wavelengths together).
    # The scan of an angle is centred on the starting height that the two angles before it point to and is wide
    # enough for a step three times the last one.  So the table ends where the chief ray can no longer be traced to
    # the stop, not where the real chief ray has moved away from the paraxial one by some number of pupil radii: how
    # far the chief ray goes does not depend on the size of the stop.
    live = torch.ones(W, dtype=torch.bool)
    y1 = torch.zeros(W, dtype=dt)                         # starting height found for the angle before
    y2 = torch.zeros(W, dtype=dt)                         # ... and for the one before that
    wide = SCAN * r_ep
    middle = float(N_SCAN // 2) - 0.5
    wsc = wl[:, None].expand(-1, N_SCAN).reshape(-1)
    for i in range(N_TH):
        if i < 2:
            centre = -d_ep * tan[i]                       # next to the axis: the paraxial chief ray
            half = torch.maximum(wide, 2.0 * centre.abs())
        else:
            centre = 2.0 * y1 - y2
            half = torch.maximum(wide, 2.0 * (y1 - y2).abs())
        ys = centre[:, None] + half[:, None] * off[None, :]
        Y, okk = _meridional(tw, ys.reshape(-1), tan[i].expand(W * N_SCAN), wsc)
        g = sign[:, None] * Y.reshape(W, N_SCAN)
        okk = okk.reshape(W, N_SCAN)
        rise = okk[:, :-1] & okk[:, 1:] & (g[:, :-1] <= 0) & (g[:, 1:] > 0)
        for w in range(W):
            if not bool(live[w]):
                continue
            k = torch.nonzero(rise[w]).squeeze(1)
            if k.numel() == 0:
                live[w] = False                           # from here on the chief ray of this wavelength is not traced
                continue
            j = int(k[torch.argmin((k.to(dt) - middle).abs())])      # the crossing nearest to where it was expected
            lo[w, i], hi[w, i] = ys[w, j], ys[w, j + 1]
            ok[w, i] = True
            y2[w] = y1[w]
            y1[w] = 0.5 * (ys[w, j] + ys[w, j + 1])
        if not bool(live.any()):
            break
    wi = wl[:, None].expand(-1, N_TH)
    tn = tan[None, :].expand(W, -1)
    sg = sign[:, None].expand(-1, N_TH)
    sel = torch.nonzero(ok.reshape(-1)).squeeze(1)
    a, b = lo.reshape(-1)[sel].clone(), hi.reshape(-1)[sel].clone()
    ts, ws, ss = tn.reshape(-1)[sel], wi.reshape(-1)[sel], sg.reshape(-1)[sel]
    alive = torch.ones_like(a, dtype=torch.bool)
    for _ in range(N_HALVINGS):
        mid = 0.5 * (a + b)
        Y, okm = _meridional(tw, mid, ts, ws)
        alive &= okm
        neg = ss * Y <= 0
        a = torch.where(neg, mid, a)
        b = torch.where(neg, b, mid)
    mid = 0.5 * (a + b)
    hs = 1e-5 * float(r_ep.max())
    Yp, o1 = _meridional(tw, mid + hs, ts, ws)
    Ym, o2 = _meridional(tw, mid - hs, ts, ws)
    n = 1.0 / torch.sqrt(1.0 + ts * ts)
    Xp, _, o3 = _front(tw, torch.full_like(mid, hs), mid, torch.zeros_like(mid), ts * n, n, ws)
    Xm, _, o4 = _front(tw, torch.full_like(mid, -hs), mid, torch.zeros_like(mid), ts * n, n, ws)
    t_mag = (Yp - Ym) / (2.0 * hs)
    s_mag = (Xp - Xm) / (2.0 * hs)
    good = alive & o1 & o2 & o3 & o4 & torch.isfinite(t_mag) & torch.isfinite(s_mag) & (t_mag.abs() > 1e-9) & (s_mag.abs() > 1e-9)
    flat = torch.zeros(W * N_TH, dtype=torch.bool)
    flat[sel] = good
    ok = flat.reshape(W, N_TH)
    for name, val in ((yc, mid), (jt, t_mag), (js, s_mag)):
        v = name.reshape(-1)
        v[sel] = val
    for w in range(W):                                    # a chief ray that is lost ends the table of its wavelength
        bad = torch.nonzero(~ok[w]).squeeze(1)
        if bad.numel():
            ok[w, int(bad[0]):] = False
    return {'step': float(th[1] - th[0]), 'yc': yc, 'jt': jt, 'js': js, 'ok': ok, 'r_ep': float(r_ep.max()),
            'd_ep': [float(v) for v in d_ep], 'ep_radius': [float(v) for v in r_ep]}


def table(tr) -> dict:
    """Table of the chief rays of ``tr`` (made once per lens and set of wavelengths, kept on the device of ``tr``)."""
    own = tr.__dict__.get('_aim_table')
    if own is not None:
        return own
    key = (tr.pres.optical_hash(tr.r_stop), tuple(tr.wavelengths_um), str(tr.dtype), int(tr.newton_iters))
    tab = _CACHE.get(key)
    if tab is None:
        tw = tr if tr.device.type == 'cpu' else type(tr)(tr.pres, tr.wavelengths_um, stop_radius_mm=tr.r_stop, device='cpu',
                                                         dtype=tr.dtype, newton_iters=tr.newton_iters)
        tw.__dict__['_aim_table'] = None
        with torch.no_grad():
            tab = _build(tw)
        while len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = tab
    own = {k: (v.to(tr.device) if torch.is_tensor(v) else v) for k, v in tab.items()}
    tr.__dict__['_aim_table'] = own
    return own


def entrance_pupil(tr) -> dict:
    """Entrance pupil as the rays near the axis give it, per wavelength: distance behind the launch plane [mm] and
    radius [mm]."""
    t = table(tr)
    return {'distance_mm': list(t['d_ep']), 'radius_mm': list(t['ep_radius'])}


def cell_energy(tr, start, shape, eps):
    """Energy of the cells of a grid over the stop, per cell area, in units of a stop that is lit evenly.

    ``start`` holds the starting points on the launch plane of five rays per cell, as ``pupil.trace_bundles`` asks for
    them: the centre of the cell and the points +-``eps`` in x and in y, in units of the stop radius (``shape`` is
    (5, B, J)).  The patch of the launch plane whose rays pass through a cell has the size of the cell times the
    determinant of the starting point by the stop point, taken here from central differences.  The result is in units
    of the entrance pupil of the rays near the axis (the radius the table of chief rays uses: one number for all
    wavelengths of the tracer, the largest of them), so a stop without pupil aberration has about 1 everywhere (1 for
    the wavelength with the largest pupil), as a stop in front has.  Only ratios of these numbers are used (between
    the cells of a bundle, between field angles, between wavelengths of one tracer).

    Returns None with the stop in front: there the rays start on the stop and every cell has 1."""
    if start is None:
        return None
    x = start[0].reshape(shape)
    y = start[1].reshape(shape)
    xx = (x[1] - x[2]) / (2.0 * eps)
    xy = (x[3] - x[4]) / (2.0 * eps)
    yx = (y[1] - y[2]) / (2.0 * eps)
    yy = (y[3] - y[4]) / (2.0 * eps)
    r = table(tr)['r_ep']
    return (xx * yy - xy * yx).abs() / (r * r)


def _first_reach(tr, cx, cy, dx, dy, tx, ty, L, M, N, widx, act):
    """Where the search for the rays that meet the stop at (tx, ty) starts: on the straight line of starting points
    from the chief ray (cx, cy), which meets the stop centre, towards the linear estimate (cx + dx, cy + dy).
    Returns (s, found); the start of a ray is (cx + s dx, cy + s dy).

    The line is followed from the chief ray outwards.  The next point is where the points so far say the stop point,
    measured along the direction of the point asked for, reaches ``REACH_AIM`` of it (a straight line through the
    last two points, the parabola through the last three), never beyond the next step of ``REACH_STEPS``.  A point
    with ``REACH_FROM`` of the way or more is the start; a point that went past puts the start on the chord back to
    the point before it.  No start is found where a ray on the way cannot be traced, where the value stops growing,
    or where the point is not reached within the last step: there is no such ray on the first stretch of the line,
    and what lies beyond is not looked at."""
    dt, dev = tx.dtype, tx.device
    n = int(tx.numel())
    t2 = tx * tx + ty * ty
    s_out = torch.zeros(n, dtype=dt, device=dev)
    centre = t2 <= (1e-7 * tr.r_stop) ** 2                # the chief ray itself
    found = act & centre
    live = torch.nonzero(act & ~centre).squeeze(1)
    sa, ga, sb, gb, sc, gc = (torch.zeros(n, dtype=dt, device=dev) for _ in range(6))     # the last three points, oldest first
    npts = torch.ones(n, dtype=torch.long, device=dev)
    steps = torch.tensor(REACH_STEPS, dtype=dt, device=dev)
    last = int(steps.numel()) - 1
    inf = torch.full((), math.inf, dtype=dt, device=dev)
    aim = REACH_AIM
    for _ in range(REACH_ROUNDS):
        if live.numel() == 0:
            break
        k = live
        pos = torch.searchsorted(steps, sc[k] * (1.0 + 1e-9), right=True)
        nxt = torch.where(pos <= last, steps[torch.clamp(pos, max=last)], inf)
        lin = sb[k] + (aim - gb[k]) * (sc[k] - sb[k]) / (gc[k] - gb[k])
        quad = (sa[k] * (aim - gb[k]) * (aim - gc[k]) / ((ga[k] - gb[k]) * (ga[k] - gc[k]))
                + sb[k] * (aim - ga[k]) * (aim - gc[k]) / ((gb[k] - ga[k]) * (gb[k] - gc[k]))
                + sc[k] * (aim - ga[k]) * (aim - gb[k]) / ((gc[k] - ga[k]) * (gc[k] - gb[k])))
        est = torch.where(npts[k] >= 3, quad, lin)
        est = torch.where(torch.isfinite(est) & (est > sc[k]), est, lin)
        est = torch.where((npts[k] >= 2) & torch.isfinite(est) & (est > sc[k]), est, inf)
        s_new = torch.where(torch.isfinite(nxt), torch.minimum(nxt, est), inf)       # nothing is tried beyond the last step
        on = torch.isfinite(s_new)
        k, s_new = k[on], s_new[on]
        if k.numel() == 0:
            break
        hx, hy, ok = _front(tr, cx[k] + s_new * dx[k], cy[k] + s_new * dy[k], L[k], M[k], N[k], widx[k])
        g = (hx * tx[k] + hy * ty[k]) / t2[k]
        grows = ok & torch.isfinite(g) & (g > gc[k])
        over = grows & (g >= 1.0)
        near = grows & ~over & (g >= REACH_FROM)
        w = k[over]
        s_out[w] = sc[w] + (aim - gc[w]) * (s_new[over] - sc[w]) / (g[over] - gc[w])
        found[w] = True
        w = k[near]
        s_out[w] = s_new[near]
        found[w] = True
        go = grows & ~over & ~near
        w = k[go]
        sa[w], ga[w] = sb[w], gb[w]
        sb[w], gb[w] = sc[w], gc[w]
        sc[w], gc[w] = s_new[go], g[go]
        npts[w] += 1
        live = w
    return s_out, found


def _newton(tr, sx, sy, tx, ty, keep, L, M, N, widx, act, jac, h, side):
    """Newton steps from the starting points (sx, sy) to the rays that meet the stop at (tx, ty), for the rays
    ``act``.  ``jac``: the Jacobian to begin with (stop point per starting point); it is measured again at the
    start and wherever a ray is still far from its point.  A step that leads to a ray that cannot be traced, to a
    larger error, farther than ``keep`` from the start, or to the other side of a fold is halved.  ``side``: the
    sign of the determinant of the Jacobian at the chief ray.  Where the stop point turns back as the starting
    point goes on (near the edge of what the surfaces in front of the stop let through), two rays of one direction
    meet the stop at the same point; the determinant changes its sign between them, and the ray that is looked for
    is the one on the side of the chief ray.  Returns (x, y, found, Jacobian); where no ray was found, x and y are
    the last point that was accepted."""
    j11, j12, j21, j22 = (j.clone() for j in jac)
    bx, by = sx.clone(), sy.clone()
    rx, ry = torch.zeros_like(sx), torch.zeros_like(sx)   # the first point that is traced is the start itself
    rb = torch.full_like(sx, math.inf)
    lam = torch.ones_like(sx)
    act = act.clone()
    good = torch.zeros_like(act)
    for it in range(MAX_IT):
        det = j11 * j22 - j12 * j21
        px = bx - lam * (j22 * rx - j12 * ry) / det
        py = by - lam * (-j21 * rx + j11 * ry) / det
        idx = torch.nonzero(act).squeeze(1)
        m = int(idx.numel())
        if m == 0:
            break
        far = (rb[idx] > FAR_MM) if it >= 2 else torch.ones(m, dtype=torch.bool, device=sx.device)
        k = idx[far]
        mk = int(k.numel())
        X = torch.cat([px[idx], px[k] + h, px[k]])
        Y = torch.cat([py[idx], py[k], py[k] + h])
        cat = lambda v: torch.cat([v[idx], v[k], v[k]])
        hx, hy, okr = _front(tr, X, Y, cat(L), cat(M), cat(N), cat(widx))
        e0x = hx[:m] - tx[idx]
        e0y = hy[:m] - ty[idx]
        rn = torch.sqrt(e0x * e0x + e0y * e0y)
        ax, ay = px[idx] - sx[idx], py[idx] - sy[idx]
        acc = okr[:m] & torch.isfinite(rn) & (rn < rb[idx]) & (ax * ax + ay * ay <= keep[idx] * keep[idx])
        if mk:
            a11 = (hx[m:m + mk] - hx[:m][far]) / h
            a21 = (hy[m:m + mk] - hy[:m][far]) / h
            a12 = (hx[m + mk:] - hx[:m][far]) / h
            a22 = (hy[m + mk:] - hy[:m][far]) / h
            dj = a11 * a22 - a12 * a21
            okj = okr[m:m + mk] & okr[m + mk:] & torch.isfinite(dj) & (dj.abs() > 1e-12)
            acc[far] = acc[far] & ~(okj & (dj * side[k] < 0))          # beyond a fold: not on the side of the chief ray
            okj = okj & acc[far]
            kj = k[okj]
            j11[kj], j12[kj], j21[kj], j22[kj] = a11[okj], a12[okj], a21[okj], a22[okj]
        ia = idx[acc]
        bx[ia], by[ia] = px[ia], py[ia]
        rx[ia], ry[ia], rb[ia] = e0x[acc], e0y[acc], rn[acc]
        lam[ia] = 1.0
        rej = idx[~acc]
        lam[rej] = lam[rej] * 0.5
        if it == 0:                                       # the start itself cannot be used: a halved step would trace it again
            act[rej] = False
        done = act & (rb < TOL_MM)
        good |= done
        act &= ~done & (lam > LAM_MIN)
    good |= rb < ACCEPT_MM
    return bx, by, good, (j11, j12, j21, j22)


def _solve(tr, tab, xs, ys, L, M, N, widx):
    dt = xs.dtype
    sin = torch.sqrt(L * L + M * M)
    th = torch.atan2(sin, N)
    last = tab['yc'].shape[1] - 1
    pos = th / tab['step']
    inside = torch.isfinite(pos) & (pos <= last) & (N > 0) & torch.isfinite(xs) & torch.isfinite(ys)
    pos = torch.where(inside, pos, torch.zeros_like(pos))
    i0 = torch.clamp(torch.floor(pos).long(), 0, last - 1)
    f = pos - i0.to(dt)
    okc = inside & tab['ok'][widx, i0] & (tab['ok'][widx, i0 + 1] | (f == 0))

    def lerp(name, fill):
        a = tab[name][widx, i0]
        b = tab[name][widx, i0 + 1]
        v = torch.where(f == 0, a, a + (b - a) * f)
        return torch.where(okc, v, torch.full_like(v, fill))
    yc, jt, js = lerp('yc', 0.0), lerp('jt', 1.0), lerp('js', 1.0)
    tiny = sin < 1e-300
    s1 = torch.where(tiny, torch.ones_like(sin), sin)
    ex = torch.where(tiny, torch.zeros_like(L), L / s1)
    ey = torch.where(tiny, torch.ones_like(M), M / s1)
    j11 = jt * ex * ex + js * ey * ey                     # stop point per launch point, in the frame of the lens
    j12 = (jt - js) * ex * ey
    j21 = j12.clone()
    j22 = jt * ey * ey + js * ex * ex
    jac = (j11, j12, j21, j22)
    cx, cy = yc * ex, yc * ey                             # the chief ray of the field angle: it meets the stop centre
    det = j11 * j22 - j12 * j21
    dx = (j22 * xs - j12 * ys) / det                      # the way from the chief ray to the ray, as the chief ray sees it
    dy = (-j21 * xs + j11 * ys) / det
    way = torch.sqrt(dx * dx + dy * dy)
    side = torch.where(det < 0, -torch.ones_like(det), torch.ones_like(det))
    # the chief ray of a field angle between two entries of the table is known as well as the table is fine there
    span = torch.nan_to_num((tab['yc'][widx, i0 + 1] - tab['yc'][widx, i0]).abs(), nan=0.0, posinf=0.0, neginf=0.0)
    slack = REACH_SLACK * tab['r_ep'] + torch.where(okc, span, torch.zeros_like(span))
    h = 1e-5 * tab['r_ep']
    s0, reached = _first_reach(tr, cx, cy, dx, dy, xs, ys, L, M, N, widx, okc)
    x, y, good, jac = _newton(tr, cx + s0 * dx, cy + s0 * dy, xs, ys, REACH_KEEP * s0 * way + slack, L, M, N, widx,
                              okc & reached, jac, h, side)                                # the start: just inside the ray
    rest = torch.nonzero(okc & ~good).squeeze(1)
    if rest.numel():                                      # from the stop centre outwards, each ray from the one before
        r = rest
        Lr, Mr, Nr, wr = L[r], M[r], N[r], widx[r]
        jr = tuple(j[r] for j in (j11, j12, j21, j22))    # the Jacobian of the chief ray
        ux, uy = cx[r].clone(), cy[r].clone()
        live = torch.ones(int(r.numel()), dtype=torch.bool, device=xs.device)
        prev = 0.0
        for sc in WALK:
            if prev == 0.0:
                stx, sty = cx[r] + sc * dx[r], cy[r] + sc * dy[r]
                lim = WALK_KEEP * sc * way[r] + slack[r]
            else:
                stx, sty = ux, uy
                gone = torch.sqrt((ux - cx[r]) ** 2 + (uy - cy[r]) ** 2)
                lim = WALK_KEEP * (sc - prev) / prev * gone + slack[r]
            vx, vy, got, jr = _newton(tr, stx, sty, sc * xs[r], sc * ys[r], lim, Lr, Mr, Nr, wr, live, jr, h, side[r])
            ux = torch.where(got, vx, ux)
            uy = torch.where(got, vy, uy)
            live = live & got
            prev = sc
            if not bool(live.any()):
                break
        x[r], y[r], good[r] = ux, uy, live
        for q, v in zip(jac, jr):
            q[r] = v
    nan = torch.full_like(xs, math.nan)
    return torch.where(good, x, nan), torch.where(good, y, nan), good, jac


def _search(tr, tab, xs, ys, L, M, N, widx):
    """``_solve`` in blocks of ``BLOCK`` rays.  Returns (x, y, found, Jacobian)."""
    n = int(xs.numel())
    if n <= BLOCK:
        return _solve(tr, tab, xs, ys, L, M, N, widx)
    out = [_solve(tr, tab, xs[a:a + BLOCK], ys[a:a + BLOCK], L[a:a + BLOCK], M[a:a + BLOCK], N[a:a + BLOCK], widx[a:a + BLOCK])
           for a in range(0, n, BLOCK)]
    jac = tuple(torch.cat([o[3][q] for o in out]) for q in range(4))
    return tuple(torch.cat([o[q] for o in out]) for q in range(3)) + (jac,)


def _groups(tr, tab, xs, ys, L, M, N, widx):
    """Starting points of rays that come as five stacked groups of equal size: the rays of the first group, then four
    groups of their neighbours (the same direction and wavelength, the stop point a small step away)."""
    n = int(xs.numel())
    m = n // 5
    c = slice(0, m)
    o = slice(m, n)
    x0, y0, found, (j11, j12, j21, j22) = _search(tr, tab, xs[c], ys[c], L[c], M[c], N[c], widx[c])
    det = j11 * j22 - j12 * j21
    centre = found & torch.isfinite(det) & (det.abs() > 1e-12)
    safe = torch.where(centre, det, torch.ones_like(det))
    rep = lambda v: v.repeat(4)
    a11, a12, a21, a22, dt, ok0 = rep(j11), rep(j12), rep(j21), rep(j22), rep(safe), rep(centre)
    tx, ty = xs[o], ys[o]
    Lo, Mo, No, wo = L[o], M[o], N[o], widx[o]
    dx, dy = tx - rep(xs[c]), ty - rep(ys[c])
    px = rep(x0) + (a22 * dx - a12 * dy) / dt             # the centre's starting point moved by its Jacobian
    py = rep(y0) + (-a21 * dx + a11 * dy) / dt
    hx, hy, ok1 = _front(tr, px, py, Lo, Mo, No, wo)
    ex, ey = hx - tx, hy - ty
    r1 = torch.sqrt(ex * ex + ey * ey)
    px = px - (a22 * ex - a12 * ey) / dt
    py = py - (-a21 * ex + a11 * ey) / dt
    hx, hy, ok2 = _front(tr, px, py, Lo, Mo, No, wo)
    ex, ey = hx - tx, hy - ty
    r2 = torch.sqrt(ex * ex + ey * ey)
    fine = ok0 & ok1 & ok2 & torch.isfinite(r1) & torch.isfinite(r2)
    there = fine & (r2 < TOL_MM)                          # met within the tolerance: the point that was traced
    # one more correction without a trace: the last one shrank the error by r2 / r1, so this one leaves about
    # r2 * r2 / r1, which has to be below a tenth of the tolerance
    step = fine & ~there & (r2 < STEP_MM) & (r2 * r2 < 0.1 * TOL_MM * r1)
    qx = torch.where(step, px - (a22 * ex - a12 * ey) / dt, px)
    qy = torch.where(step, py - (-a21 * ex + a11 * ey) / dt, py)
    got = there | step
    # every other neighbour of a centre that was found: the search of a single ray (a cell whose centre has no ray is
    # dropped by the bundles, so its neighbours are not looked for)
    rest = torch.nonzero(~got & rep(found)).squeeze(1)
    if rest.numel():
        sx, sy, sg, _ = _search(tr, tab, tx[rest], ty[rest], Lo[rest], Mo[rest], No[rest], wo[rest])
        qx = qx.clone()
        qy = qy.clone()
        qx[rest], qy[rest], got[rest] = sx, sy, sg
    nan = torch.full_like(qx, math.nan)
    return (torch.cat([x0, torch.where(got, qx, nan)]), torch.cat([y0, torch.where(got, qy, nan)]),
            torch.cat([found, got]))


def launch(tr, xs, ys, L, M, N, widx, cells: int = 0):
    """Starting points on the launch plane of rays that meet the stop surface at (xs, ys) with the direction (L, M, N)
    in front of the lens.  Returns (x, y, found); x and y are not a number where no such ray was found.

    ``cells=5``: the rays are five stacked groups of equal size, the rays of the first group and four groups of their
    neighbours (the same direction and wavelength, the stop point a small step away: the bundles of the wave-front
    tables).  The neighbours are found from the first group (see the text of this module)."""
    tab = table(tr)
    n = int(xs.numel())
    with torch.no_grad():
        if cells == 5 and n >= 5 and n % 5 == 0:
            m = n // 5
            if m <= BLOCK:
                return _groups(tr, tab, xs, ys, L, M, N, widx)
            out = []
            for a in range(0, m, BLOCK):
                k = torch.cat([torch.arange(a, min(m, a + BLOCK), device=xs.device) + q * m for q in range(5)])
                out.append((k, _groups(tr, tab, xs[k], ys[k], L[k], M[k], N[k], widx[k])))
            x = torch.empty_like(xs)
            y = torch.empty_like(ys)
            found = torch.zeros_like(xs, dtype=torch.bool)
            for k, (gx, gy, gf) in out:
                x[k], y[k], found[k] = gx, gy, gf
            return x, y, found
        return _search(tr, tab, xs, ys, L, M, N, widx)[:3]

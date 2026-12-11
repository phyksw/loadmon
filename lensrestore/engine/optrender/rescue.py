# -*- coding: utf-8 -*-
"""The crossing of a ray with an aspheric surface on the part of it that was designed.

A surface with high-order terms means something only inside the radius it was made for: its clear aperture, or the
radius its aspheric terms were fitted on (a lens file can name that one as ``design_radius``).  Beyond it the
polynomial grows without bound and bends back, so the line of a ray can meet the mathematical surface out there as
well.  The Newton search of the tracer starts from the vertex plane and can settle on such an outer crossing although
the ray has already passed the real surface inside; near the edge, which of the two it reaches can depend on the last
bit of the input.  Such a ray was counted as stopped by the aperture.

The rule used here does not depend on the path a search takes:

    a ray that is in front of the surface where it starts (or where it enters the cylinder of the trusted radius) and
    behind it where it leaves that cylinder has crossed the surface inside that radius.

The first such crossing is found by sampling the chord and halving the interval.  A ray whose crossing the search
already found inside the trusted radius, met from the front, is not touched; a ray that leaves the cylinder still in
front of the surface keeps what the search gave it (it meets the surface outside, as before), and a surface without
any radius is left as it is.

A crossing that is met from behind (the ray comes out of the surface there) is never the first one of a ray that
started in front: near the rim of a strong surface a very oblique ray can cut a thin sliver of it, and the search can
settle on the place where the ray leaves the sliver.  Such a ray went into the surface before that place; its first
change is looked for on the chord that ends there (it is behind the surface up to that place, although it is in front
again when it leaves the cylinder).

Two cases follow the same rule a little further:

*  the ring.  A ray without a crossing inside the trusted radius is looked for once more in a thin ring beyond it
   (EDGE).  The bundles of the wave-front tables trace rays just outside a clear aperture for its soft edge; they
   cross the surface a few micrometres beyond the radius and must not be left on a far crossing.
*  a ray that starts behind the surface.  The stop plane of a front-stop lens usually lies behind the vertex of the
   first lens surface (a negative thickness after the stop) and the rays are launched from the stop plane.  Their
   crossing is on their line behind the start: where the ray, coming from the object, went through the surface from
   the front.  The search of the tracer prefers a crossing ahead of the start and would take the place where the line
   leaves the glass again for it.

A surface with terms above r^16 that has a trusted radius is also summed differently (``stable_table``, ``series``):

*  without loss of digits.  Powers of r up to 30 are numbers of 1e6 .. 1e7 mm that cancel to a departure of a few
   hundredths of a millimetre at the edge; summed as powers, the height of the surface is rough by 1e-10 .. 1e-8 mm
   from one point to the next (measured), which is the size of the residuals the tracer accepts for a crossing.  The
   same polynomial is written once, in exact rational arithmetic, as a Chebyshev series over the trusted radius
   and summed by Clenshaw's recurrence: its terms are as small as the departure itself.
*  continued beyond the trusted radius with the height and the slope it has there (in r^2).  Out there the lens is
   not the polynomial: every ray of the design lies inside, and a polynomial fitted on a radius (the Q types above
   all) leaves any smooth shape within a few per cent beyond it.  The rays outside an aperture, which the bundles
   need for its soft edge, then cross a smooth surface instead of the place where the polynomial bends away; their
   weights in the tables stay those of the neighbouring rays inside (measured: weights 20 .. 150 times too large
   otherwise).

A surface with nothing above r^16, and one without any radius, is summed in powers as it always was.
"""
from __future__ import annotations

import math
from fractions import Fraction

import torch

N_SAMPLES = 33          # points on the chord for the first change of sign
N_HALVINGS = 60         # the interval shrinks below the last bit of a double
N_SPAN = 513            # points of the sag between the axis and the radius (depth range of the surface)
F_TOL = 1e-08           # the residual the tracer accepts for a crossing
EDGE = 0.02             # width of the ring beyond the trusted radius, as a fraction of that radius
BEHIND = 1e-09          # [mm] a ray that starts farther than this behind a surface is traced back to it
PLAIN_TERMS = 8         # a surface with at most this many aspheric terms (r^2 .. r^16) is summed in powers


def trusted_radius(tr, s: int):
    """Radius inside which surface ``s`` is the designed surface: the larger one of its clear radius and the
    ``design_radius`` of the lens file.  None when the lens file gives neither."""
    vals = []
    sd = tr.sd[s]
    if sd is not None:
        vals.append(float(sd))
    pres = getattr(tr, "pres", None)
    if pres is not None:
        rd = (getattr(pres.surfaces[s], "extra", None) or {}).get("design_radius")
        if rd is not None and math.isfinite(float(rd)) and float(rd) > 0.0:
            vals.append(float(rd))
    return max(vals) if vals else None


def _chebyshev(A, x1: float):
    """P(x) = sum A[m] x^(m+1) on [0, x1] as a Chebyshev series in s = x / h - 1 with h = x1 / 2, and the series of
    dP/dx.  Exact rational arithmetic; every coefficient is rounded once.  Returns (h, c, d)."""
    h = Fraction(x1) / 2
    n = len(A)
    powers = [Fraction(0)] * (n + 1)                    # coefficients of s^i:  x^j = h^j (1 + s)^j
    for j in range(1, n + 1):
        a = Fraction(A[j - 1])
        if a:
            w = a * h ** j
            for i in range(j + 1):
                powers[i] += w * math.comb(j, i)
    c = [Fraction(0)] * (n + 1)                         # s^i = 2^(1-i) sum_j C(i, j) T_(i-2j)(s), the T_0 term halved
    for i, v in enumerate(powers):
        if v:
            for j in range(i // 2 + 1):
                k = i - 2 * j
                w = v * math.comb(i, j) * Fraction(2) ** (1 - i)
                c[k] += w / 2 if k == 0 else w
    d = [Fraction(0)] * (n + 2)                         # d/ds:  d_(k-1) = d_(k+1) + 2 k c_k, d_0 halved
    for k in range(n, 0, -1):
        d[k - 1] = d[k + 1] + 2 * k * c[k]
    d[0] /= 2
    return float(h), [float(v) for v in c], [float(v / h) for v in d[:n]]


def stable_table(tr, s: int):
    """Table of ``series`` for surface ``s``: for a surface with terms above r^16 and a trusted radius (the series
    holds inside that radius).  None for every other surface."""
    A = tr.coef[s][2]
    R = trusted_radius(tr, s)
    if len(A) <= PLAIN_TERMS or R is None:
        return None
    return _chebyshev(A, R * R)


def _clenshaw(coef, s2):
    """sum coef[k] T_k(s) for s2 = 2 s"""
    b1 = torch.zeros_like(s2)
    b2 = torch.zeros_like(s2)
    for ck in coef[:0:-1]:
        b1, b2 = ck + s2 * b1 - b2, b1
    return coef[0] + 0.5 * s2 * b1 - b2


def series(table, r2):
    """Aspheric part of a surface and its derivative with respect to r^2, from a table of ``stable_table``.  Beyond
    the trusted radius the part goes on with the height and the slope it has at that radius."""
    h, c, d = table
    xc = torch.clamp(r2, max=2.0 * h)
    s2 = 2.0 * (xc / h - 1.0)
    p = _clenshaw(c, s2)
    dp = _clenshaw(d, s2)
    return p + dp * (r2 - xc), dp


def _depth_span(tr, s: int, radius: float):
    """Smallest and largest sag of surface ``s`` inside ``radius``, a little widened; kept on the tracer."""
    spans = tr.__dict__.setdefault("_clear_depth", {})
    key = (s, float(radius))
    if key not in spans:
        r = torch.linspace(0.0, float(radius), N_SPAN, dtype=tr.dtype, device=tr.device)
        sg, _, _ = tr._sag(s, r * r)
        sg = sg[torch.isfinite(sg)]
        lo, hi = (float(sg.min()), float(sg.max())) if sg.numel() else (0.0, 0.0)
        pad = 0.05 * (hi - lo) + 1e-06
        spans[key] = (lo - pad, hi + pad)
    return spans[key]


def _first_change(tr, s: int, radius: float, xs, ys, zs, Ls, Ms, Ns, back: bool = False, end=None):
    """First change from 'in front of surface ``s``' to 'behind it' along the rays, inside the cylinder of
    ``radius``.  The chord begins where the ray starts; with ``back`` it is the part of the line up to the start
    (rays that start behind the surface).  ``end``: path length at which a ray is known to come out of the surface
    (infinite for the other rays); its chord ends there, behind the surface.  Returns (t, found); t is NaN where
    nothing was found."""
    a = Ls * Ls + Ms * Ms
    b = xs * Ls + ys * Ms
    c = xs * xs + ys * ys - radius * radius
    along = a < 1e-300                                  # a ray along the axis inside the cylinder never leaves it
    a1 = torch.where(along, torch.ones_like(a), a)
    disc = b * b - a * c
    sq = torch.sqrt(torch.clamp(disc, min=0.0))
    t_in = torch.where(along, torch.full_like(a, -math.inf), (-b - sq) / a1)
    t_out = torch.where(along, torch.full_like(a, math.inf), (-b + sq) / a1)
    chord = torch.where(along, c < 0, disc > 0) & (Ns > 0)
    # depth range of the surface inside the cylinder: below it the ray is in front of the surface, above it behind
    d_lo, d_hi = _depth_span(tr, s, radius)
    n1 = torch.where(Ns > 0, Ns, torch.ones_like(Ns))
    t_low = (tr.zv[s] + d_lo - zs) / n1
    t_high = (tr.zv[s] + d_hi - zs) / n1
    if back:
        lo = torch.maximum(t_in, t_low)
        hi = torch.minimum(torch.minimum(t_out, t_high), torch.zeros_like(t_out))
    else:
        lo = torch.maximum(torch.maximum(t_in, torch.zeros_like(t_in)), t_low)
        hi = torch.minimum(t_out, t_high)
    comes_out = torch.zeros_like(chord)
    if end is not None:
        comes_out = end <= hi                           # the chord ends where the ray comes out of the surface
        hi = torch.minimum(hi, end)
    chord &= hi > lo
    lo = torch.where(chord, lo, torch.zeros_like(lo))
    hi = torch.where(chord, hi, torch.ones_like(hi))
    f_lo = tr._F(s, xs, ys, zs, Ls, Ms, Ns, lo)
    f_hi = tr._F(s, xs, ys, zs, Ls, Ms, Ns, hi)
    got = chord & (f_lo < 0) & ((f_hi >= 0) | comes_out)
    t_new = torch.full_like(xs, math.nan)
    found = torch.zeros_like(got)
    if not bool(got.any()):
        return t_new, found
    j = torch.nonzero(got).squeeze(1)
    xs, ys, zs, Ls, Ms, Ns, lo, hi = (v[j] for v in (xs, ys, zs, Ls, Ms, Ns, lo, hi))
    w = torch.linspace(0.0, 1.0, N_SAMPLES, dtype=tr.dtype, device=tr.device)[:, None]
    ts = lo[None, :] + (hi - lo)[None, :] * w
    rep = lambda v: v[None, :].expand(N_SAMPLES, -1).reshape(-1)
    Fs = tr._F(s, rep(xs), rep(ys), rep(zs), rep(Ls), rep(Ms), rep(Ns), ts.reshape(-1)).reshape(N_SAMPLES, -1)
    if end is not None:                                 # the residual at a known crossing is zero, of either sign
        Fs[-1] = torch.where(comes_out[j], torch.zeros_like(Fs[-1]), Fs[-1])
    up = (Fs[:-1] < 0) & (Fs[1:] >= 0)
    has = up.any(0)
    first = torch.argmax(up.to(torch.int8), dim=0)
    col = torch.arange(first.numel(), device=tr.device)
    ta = ts[first, col]
    tb = ts[first + 1, col]
    for _ in range(N_HALVINGS):
        tm = 0.5 * (ta + tb)
        neg = tr._F(s, xs, ys, zs, Ls, Ms, Ns, tm) < 0
        ta = torch.where(neg, tm, ta)
        tb = torch.where(neg, tb, tm)
    f_b = tr._F(s, xs, ys, zs, Ls, Ms, Ns, tb)
    fine = has & (f_b.abs() < F_TOL)
    t_new[j] = torch.where(fine, tb, torch.full_like(tb, math.nan))
    found[j] = fine
    return t_new, found


def inside_clear_radius(tr, s: int, x, y, z, L, M, N, t, valid, redo=None):
    """``t`` of the tracer's search for surface ``s``, replaced for the rays that crossed the surface inside its
    trusted radius (or in the thin ring beyond it) although the search ended elsewhere, nowhere, or on a place where
    the ray comes out of the surface.  ``redo``: rays the search had to start again (their result is checked here;
    the others are known to sit on the surface)."""
    R = trusted_radius(tr, s)
    if R is None:
        return t
    X = x + t * L
    Y = y + t * M
    r2 = X * X + Y * Y
    _, dz, _ = tr._sag(s, r2)
    front = N - 2.0 * dz * (X * L + Y * M) > 0          # the surface is met from the front at the crossing
    sus = valid & ~(torch.isfinite(t) & (r2 <= R * R) & front)
    if redo is not None:
        k = torch.nonzero(redo & valid & ~sus).squeeze(1)
        if k.numel():
            Fk = tr._F(s, x[k], y[k], z[k], L[k], M[k], N[k], t[k])
            sus[k[~(Fk.abs() < F_TOL)]] = True
    if not bool(sus.any()):
        return t
    idx = torch.nonzero(sus).squeeze(1)
    ray = [v[idx] for v in (x, y, z, L, M, N)]
    Rr = R * (1.0 + EDGE)
    ti = t[idx]
    # a ray that comes out of the surface at the place the search gave it (on the surface, in the ring at most) went
    # into the surface before that place: its chord ends there
    comes_out = torch.isfinite(ti) & (r2[idx] <= Rr * Rr) & ~front[idx]
    k = torch.nonzero(comes_out).squeeze(1)
    if k.numel():
        Fk = tr._F(s, *(v[k] for v in ray), ti[k])
        comes_out[k[~(Fk.abs() < F_TOL)]] = False
    end = torch.where(comes_out, ti, torch.full_like(ti, math.inf)) if bool(comes_out.any()) else None
    t_new, found = _first_change(tr, s, R, *ray, end=end)
    # the ring: what has no crossing inside the radius and was not left on the surface inside the ring by the search
    on_ring = torch.isfinite(ti) & (r2[idx] <= Rr * Rr) & front[idx]
    k = torch.nonzero(~found & on_ring).squeeze(1)
    if k.numel():
        Fk = tr._F(s, *(v[k] for v in ray), ti[k])
        on_ring[k[~(Fk.abs() < F_TOL)]] = False
    k = torch.nonzero(~found & ~on_ring).squeeze(1)
    if k.numel():
        t_ring, f_ring = _first_change(tr, s, Rr, *(v[k] for v in ray), end=None if end is None else end[k])
        t_new[k] = t_ring
        found[k] = f_ring
    if not bool(found.any()):
        return t
    out = t.clone()
    out[idx] = torch.where(found, t_new, ti)
    return out


def _came_through(tr, s: int, x, y, z, L, M, N, t, ok, radius):
    """Rays whose crossing ``t`` is where they came through surface ``s`` before their start: found by the search,
    not ahead of the start, met from the front, the ray behind the surface from there to its start, and (with a
    ``radius``) inside it."""
    X = x + t * L
    Y = y + t * M
    r2 = X * X + Y * Y
    _, dz, _ = tr._sag(s, r2)
    good = ok & (t < BEHIND) & (N - 2.0 * dz * (X * L + Y * M) > 0)
    for frac in (0.2, 0.4, 0.6, 0.8):
        Ff = tr._F(s, x, y, z, L, M, N, t * frac)
        good &= torch.nan_to_num(Ff, nan=-1.0) > -1e-12
    if radius is not None:
        good &= r2 <= radius * radius
    return good


def _from_behind(tr, s: int, x, y, z, L, M, N, t_plane):
    """Path length (not positive) of rays that start behind surface ``s`` to the point where they came through it.
    Not a number for a ray that never came through the surface: it is no ray of the lens (a crossing further on
    would be met from the back)."""
    every = torch.ones_like(x, dtype=torch.bool)
    t1, ok1 = tr._newton(s, x, y, z, L, M, N, t_plane, every, iters=12)
    R = trusted_radius(tr, s)
    rest = torch.nonzero(~_came_through(tr, s, x, y, z, L, M, N, t1, ok1, R)).squeeze(1)
    if rest.numel() == 0:
        return t1
    t = t1.clone()
    ray = [v[rest] for v in (x, y, z, L, M, N)]
    if R is not None:
        t_new, found = _first_change(tr, s, R, *ray, back=True)
        # the ring, unless the search itself ended on such a crossing beyond the radius
        beyond = _came_through(tr, s, *ray, t1[rest], ok1[rest], None)
        k = torch.nonzero(~found & ~beyond).squeeze(1)
        if k.numel():
            t_ring, f_ring = _first_change(tr, s, R * (1.0 + EDGE), *(v[k] for v in ray), back=True)
            t_new[k] = t_ring
            found[k] = f_ring
        kept = torch.where(beyond, t1[rest], torch.full_like(t_new, math.nan))
        t[rest] = torch.where(found, t_new, kept)
        return t
    # no radius to look inside: the search again from the start of the ray and from the base sphere, the crossing
    # nearest to the start wins
    xs, ys, zs, Ls, Ms, Ns = ray
    seeds = [torch.zeros_like(xs)]
    c = tr.coef[s][0]
    if c != 0.0:
        zc = tr.zv[s] + 1.0 / c
        ox, oy, oz = xs, ys, zs - zc
        bq = ox * Ls + oy * Ms + oz * Ns
        cq = ox * ox + oy * oy + oz * oz - 1.0 / (c * c)
        sq = torch.sqrt(torch.clamp(bq * bq - cq, min=0.0))
        seeds += [-bq - sq, -bq + sq]
    best = torch.full_like(xs, -math.inf)
    some = torch.ones_like(xs, dtype=torch.bool)
    for seed in seeds:
        tt, okk = tr._newton(s, xs, ys, zs, Ls, Ms, Ns, seed, some, iters=20)
        good = _came_through(tr, s, xs, ys, zs, Ls, Ms, Ns, tt, okk, None)
        best = torch.where(good & (tt > best), tt, best)
    t[rest] = torch.where(torch.isfinite(best), best, torch.full_like(best, math.nan))
    return t


def crossing(tr, s: int, x, y, z, L, M, N, t_plane, valid):
    """Path length of the rays to surface ``s``: the search of the tracer with the rule of this module.  Rays that
    start behind the surface are traced back along their line; that can only be at the first surface behind the stop
    and at a surface with a negative thickness in front of it."""
    if s != 1 and not tr.zv[s] < tr.zv[s - 1]:
        return tr._first_crossing(s, x, y, z, L, M, N, t_plane, valid)
    f0 = tr._F(s, x, y, z, L, M, N, torch.zeros_like(x))
    behind = valid & (torch.nan_to_num(f0, nan=0.0) > BEHIND)
    if not bool(behind.any()):
        return tr._first_crossing(s, x, y, z, L, M, N, t_plane, valid)
    ahead = valid & ~behind
    t = tr._first_crossing(s, x, y, z, L, M, N, t_plane, ahead).clone() if bool(ahead.any()) else t_plane.clone()
    k = torch.nonzero(behind).squeeze(1)
    t[k] = _from_behind(tr, s, x[k], y[k], z[k], L[k], M[k], N[k], t_plane[k])
    return t

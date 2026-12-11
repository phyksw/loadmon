import math
import numpy as np
CH = 'RGB'
F_SPEC = 0.125
HALF_BAND = 0.0125
TOL_DEG = 25.0
CONTEXT = (0.06, 0.08, 0.1, 0.15, 0.2, 0.25)
FREQS = (F_SPEC,) + CONTEXT
TIERS = (('pass', 0.9), ('goal', 0.95))
OVER = 1.1
SHIFT_BAND = (0.02, 0.2)
GAIN_BAND = 0.02
N_BOOT = 2000


def set_spec(f, pass_ratio=None, goal_ratio=None):
    global F_SPEC, FREQS, TIERS
    F_SPEC = float(f)
    FREQS = (F_SPEC,) + CONTEXT
    if pass_ratio is not None:
        TIERS = (('pass', float(pass_ratio)), ('goal', float(goal_ratio if goal_ratio is not None else TIERS[1][1])))
N_ANG, N_RAD = (10, 2)
MARK_FORMS = ('robust', 'firm', 'hann', 'grid', 'uniform', 'old', 'every')
ACC = 0.005

def fk(f):
    return f'{f:.4f}'.rstrip('0').rstrip('.') if f != F_SPEC else 'spec'
_GRID, _MASK, _DRAW = ({}, {}, {})

def fgrid(n):
    if n not in _GRID:
        f1 = np.fft.fftfreq(n)
        fy, fx = (f1[:, None], f1[None, :])
        fr = np.hypot(fx, fy)
        _GRID[n] = {'f1': f1, 'fy': fy, 'fx': fx, 'fr': fr, 'ang': np.arctan2(fy, fx), 'win': np.outer(np.hanning(n), np.hanning(n)), 'FY': np.broadcast_to(fy, fr.shape), 'FX': np.broadcast_to(fx, fr.shape)}
    return _GRID[n]

def spec2(x):
    g = np.asarray(x, np.float64)
    return np.fft.fft2((g - g.mean()) * fgrid(g.shape[-1])['win'])
_PSDEN = {}

def periodic(u):
    u = np.asarray(u, np.float64)
    M, N = u.shape
    if (M, N) not in _PSDEN:
        q, r = (np.arange(M)[:, None], np.arange(N)[None, :])
        den = 2.0 * np.cos(2.0 * np.pi * q / M) + 2.0 * np.cos(2.0 * np.pi * r / N) - 4.0
        den[0, 0] = 1.0
        _PSDEN[M, N] = den
    v = np.zeros_like(u)
    v[0, :] += u[-1, :] - u[0, :]
    v[-1, :] += u[0, :] - u[-1, :]
    v[:, 0] += u[:, -1] - u[:, 0]
    v[:, -1] += u[:, 0] - u[:, -1]
    sh = np.fft.fft2(v) / _PSDEN[M, N]
    sh[0, 0] = 0.0
    return u - np.real(np.fft.ifft2(sh))

def spec_uniform(x):
    p = periodic(x)
    return np.fft.fft2(p - p.mean())

def low_gain(x, t, scale):
    G = fgrid(x.shape[-1])
    low = G['fr'] <= GAIN_BAND * scale
    Xw, Tw = (np.fft.fft2(x * G['win']), np.fft.fft2(t * G['win']))
    return float(np.real(np.sum(Xw[low] * np.conj(Tw[low]))) / max(float(np.sum(np.abs(Xw[low]) ** 2)), 1e-30))

def band(n, ref, fc, hb):
    key = (n, round(ref, 9), round(fc, 9), round(hb, 9))
    if key not in _MASK:
        G = fgrid(n)
        tol = math.radians(TOL_DEG)
        sel = np.abs((G['ang'] - ref + math.pi / 2) % math.pi - math.pi / 2) < tol
        m = sel & (np.abs(G['fr'] - fc) < hb)
        proj = G['FX'] * math.cos(ref) + G['FY'] * math.sin(ref)
        half = m & (proj > 0)
        th = np.arctan2(-G['FX'] * math.sin(ref) + G['FY'] * math.cos(ref), proj)
        ab = np.clip(((th + tol) / (2.0 * tol) * N_ANG).astype(int), 0, N_ANG - 1)
        blk = ab * N_RAD + (G['fr'] >= fc).astype(int)
        _MASK[key] = (m, half, blk[half])
    return _MASK[key]

def draws(nb):
    if nb not in _DRAW:
        _DRAW[nb] = np.random.default_rng(15 + nb).integers(0, nb, (N_BOOT, nb))
    return _DRAW[nb]

def est_shift(Fx, Ft, scale):
    n = Fx.shape[-1]
    G = fgrid(n)
    bm = (G['fr'] >= SHIFT_BAND[0] * scale) & (G['fr'] <= SHIFT_BAND[1] * scale)
    C = np.where(bm, Fx * np.conj(Ft), 0.0)
    cc = np.fft.ifft2(C).real
    iy, ix = np.unravel_index(int(np.argmax(cc)), cc.shape)
    d0 = np.array([iy if iy < n // 2 else iy - n, ix if ix < n // 2 else ix - n], np.float64)
    offs = np.arange(-1.0, 1.0 + 1e-09, 0.05)
    dy, dx = (d0[0] + offs, d0[1] + offs)
    Ey = np.exp(2j * np.pi * dy[:, None] * G['f1'][None, :])
    Ex = np.exp(2j * np.pi * G['f1'][:, None] * dx[None, :])
    val = (Ey @ C @ Ex).real
    j, k = np.unravel_index(int(np.argmax(val)), val.shape)
    d = np.array([dy[j], dx[k]])
    idx = np.nonzero(bm)
    cs, vy, vx = (C[idx], G['FY'][idx], G['FX'][idx])
    newton = 0
    for _ in range(8):
        z = cs * np.exp(2j * np.pi * (vy * d[0] + vx * d[1]))
        g = -2.0 * np.pi * np.array([(vy * z.imag).sum(), (vx * z.imag).sum()])
        zr = z.real
        Hm = -4.0 * np.pi ** 2 * np.array([[(vy * vy * zr).sum(), (vy * vx * zr).sum()], [(vx * vy * zr).sum(), (vx * vx * zr).sum()]])
        try:
            if not np.all(np.linalg.eigvalsh(Hm) < 0):
                break
            step = -np.linalg.solve(Hm, g)
        except np.linalg.LinAlgError:
            break
        if math.hypot(*step) > 0.1:
            break
        d = d + step
        newton += 1
        if math.hypot(*step) < 1e-07:
            break
    return (d, newton)

def shift_back(x2d, d):
    return fourier_op(np.asarray(x2d, np.float64)[None], dy=-float(d[0]), dx=-float(d[1]))[0]

def ratios(Fx, Ft, axes, freqs, scale, boot=True):
    n = Fx.shape[-1]
    out = {}
    for dn, ref in axes.items():
        o = {}
        for f in freqs:
            fc, hb = (f * scale, HALF_BAND * scale)
            if fc + hb >= 0.5:
                o[fk(f)] = None
                continue
            m, half, blk = band(n, ref, fc, hb)
            den = float(np.sum(np.abs(Ft[m]) ** 2))
            if den <= 0 or m.sum() < 4:
                o[fk(f)] = None
                continue
            e = {'coh': float(abs(np.sum(Fx[m] * np.conj(Ft[m]))) / den), 'amp': float(math.sqrt(float(np.sum(np.abs(Fx[m]) ** 2)) / den)), 'n_samples': int(m.sum())}
            if boot:
                nb = N_ANG * N_RAD
                Nb = np.bincount(blk, (Fx[half] * np.conj(Ft[half])).real, minlength=nb)
                Db = np.bincount(blk, np.abs(Ft[half]) ** 2, minlength=nb)
                ok = Db > 0
                Nb, Db = (Nb[ok], Db[ok])
                if len(Db) >= 3:
                    dr = draws(len(Db))
                    bs = Nb[dr].sum(1) / Db[dr].sum(1)
                    e['boot_sd'] = float(bs.std())
                    e['coh_half'] = float(Nb.sum() / Db.sum())
                    e['n_blocks'] = int(len(Db))
            o[fk(f)] = e
        out[dn] = o
    return out

def grid_boxes(n):
    m, st = (n // 2, n // 4)
    return [(i * st, j * st, m) for i in (0, 1, 2) for j in (0, 1, 2)]

def grid_read(xs, t, axes, scale):
    out = []
    for y0, x0, m in grid_boxes(xs.shape[-1]):
        xq, tq = (xs[y0:y0 + m, x0:x0 + m], t[y0:y0 + m, x0:x0 + m])
        Ftq = spec2(tq)
        dq, _ = est_shift(spec2(xq), Ftq, scale)
        if math.hypot(*dq) > 1e-05:
            xq = shift_back(xq, dq)
        gq = low_gain(xq, tq, scale)
        rq = ratios(spec2(xq * gq), Ftq, axes, (F_SPEC,), scale, boot=True)
        out.append({'box': [y0, x0, m], 'shift_crop_px': [float(dq[0]), float(dq[1])], 'gain': gq, 'r': {dn: rq[dn][fk(F_SPEC)] for dn in axes}})
    return out

def measure(X, T, axes, scale=1, split=True, pinned=False, grid=True):
    X, T = (np.asarray(X, np.float64), np.asarray(T, np.float64))
    n = X.shape[-1]
    rec = {'n_px': int(n), 'scale': int(scale), 'gain': {}, 'gain_full_crop_ls': {}, 'gain_mean': {}, 'shift_native_px': {}, 'newton_steps': {}, 'spec': {dn: {} for dn in axes}, 'curve': {dn: {} for dn in axes}, 'grid_residual_shift_native_px_max': {}, 'grid_gain_range': {}}
    for c, ch in enumerate(CH):
        x, t = (X[c], T[c])
        Fx0, Ft = (spec2(x), spec2(t))
        d, nst = est_shift(Fx0, Ft, scale)
        xs = shift_back(x, d)
        d2, _ = est_shift(spec2(xs), Ft, scale)
        if math.hypot(*d2) > 1e-05:
            d = d + d2
            xs = shift_back(x, d)
        g = low_gain(xs, t, scale)
        g_ls = float((x * t).sum() / max(float((x * x).sum()), 1e-30))
        g_mean = float(t.mean() / max(float(x.mean()), 1e-30))
        xg = xs * g
        Fx = Fx0 * g
        Fs = spec2(xg)
        rs = ratios(Fs, Ft, axes, FREQS, scale, boot=True)
        r0 = ratios(Fx, Ft, axes, (F_SPEC,), scale, boot=False)
        ru = ratios(spec_uniform(xg), spec_uniform(t), axes, (F_SPEC,), scale, boot=False)
        qv = {dn: [] for dn in axes}
        if split:
            h = n // 2
            for i in (0, 1):
                for j in (0, 1):
                    xq, tq = (xg[i * h:(i + 1) * h, j * h:(j + 1) * h], t[i * h:(i + 1) * h, j * h:(j + 1) * h])
                    rq = ratios(spec2(xq), spec2(tq), axes, (F_SPEC,), scale, boot=False)
                    for dn in axes:
                        v = rq[dn][fk(F_SPEC)]
                        if v is not None:
                            qv[dn].append(v['coh'])
        gr = grid_read(xs, t, axes, scale) if grid else []
        if gr:
            rec['grid_residual_shift_native_px_max'][ch] = float(max((math.hypot(*q['shift_crop_px']) for q in gr)) * scale)
            rec['grid_gain_range'][ch] = [float(min((q['gain'] for q in gr))), float(max((q['gain'] for q in gr)))]
        rec['gain'][ch] = g
        rec['gain_full_crop_ls'][ch] = g_ls
        rec['gain_mean'][ch] = g_mean
        rec['shift_native_px'][ch] = [float(d[1] * scale), float(d[0] * scale)]
        rec['newton_steps'][ch] = int(nst)
        for dn in axes:
            e = rs[dn][fk(F_SPEC)]
            if e is None:
                rec['spec'][dn][ch] = None
                continue
            se = float(np.std(qv[dn], ddof=1) / math.sqrt(len(qv[dn]))) if len(qv[dn]) >= 3 else None
            us = float(e.get('boot_sd') or 0.0)
            gv = [q['r'][dn]['coh'] for q in gr if q['r'].get(dn)]
            gu = [float(q['r'][dn].get('boot_sd') or 0.0) for q in gr if q['r'].get(dn)]
            ok_g = len(gv) == len(gr) and len(gv) > 0
            ent = {'v': e['coh'], 'u': us, 'u_samp': us, 'u_old': max(us, se or 0.0), 'boot_sd': e.get('boot_sd'), 'split_se': se, 'quadrants': qv[dn], 'uniform': (ru[dn][fk(F_SPEC)] or {}).get('coh'), 'grid': gv if ok_g else None, 'grid_u': gu if ok_g else None, 'grid_mean': float(np.mean(gv)) if ok_g else None, 'grid_min': float(np.min(gv)) if ok_g else None, 'grid_max': float(np.max(gv)) if ok_g else None, 'grid_sd': float(np.std(gv, ddof=1)) if ok_g and len(gv) > 1 else None, 'amp': e['amp'], 'noshift': (r0[dn][fk(F_SPEC)] or {}).get('coh'), 'coh_half': e.get('coh_half'), 'n_samples': e['n_samples'], 'n_blocks': e.get('n_blocks'), 'grid_n_samples': [q['r'][dn]['n_samples'] for q in gr if q['r'].get(dn)] if ok_g else None}
            ent['marks'] = value_marks(ent)
            rec['spec'][dn][ch] = ent
            rec['curve'][dn][ch] = {k: None if v is None else {'v': v['coh'], 'u': v.get('boot_sd'), 'amp': v['amp']} for k, v in rs[dn].items()}
    sx = rec['shift_native_px']
    rec['lateral_colour_px'] = {'R-G': [sx['R'][0] - sx['G'][0], sx['R'][1] - sx['G'][1]], 'B-G': [sx['B'][0] - sx['G'][0], sx['B'][1] - sx['G'][1]]}
    summarize(rec)
    return rec

def mark(v, u, tier):
    if v is None:
        return '-'
    if v - u >= tier:
        return 'P'
    if v + u < tier:
        return 'F'
    return '?'

def fold(ms):
    ms = [m for m in ms if m != '-']
    return '-' if not ms else 'F' if 'F' in ms else 'P' if all((m == 'P' for m in ms)) else '?'

def value_marks(e):
    u = e.get('u_samp') or 0.0
    rd = [x for x in (e['v'], e.get('grid_mean'), e.get('uniform')) if x is not None]
    out = {}
    for name, tier in TIERS:
        rb = 'P' if min(rd) - u >= tier else 'F' if max(rd) + u < tier else '?'
        fm = 'P' if min(rd) - u - ACC >= tier else 'F' if max(rd) + u + ACC < tier else '?'
        ev = fold([mark(a, b, tier) for a, b in zip(e['grid'], e['grid_u'])]) if e.get('grid') else '-'
        out[name] = {'robust': rb, 'firm': fm, 'hann': mark(e['v'], u, tier), 'grid': mark(e.get('grid_mean'), u, tier), 'uniform': mark(e.get('uniform'), u, tier), 'old': mark(e['v'], e.get('u_old', u), tier), 'every': ev}
    return out

def summarize(rec):
    vals = [(e['v'], e['u'], ch, dn, e) for dn, d in rec['spec'].items() for ch, e in d.items() if e is not None]
    if not vals:
        rec['worst'] = None
        return rec
    v, u, ch, dn, _ = min(vals, key=lambda t: t[0])
    rec['worst'] = {'v': v, 'u': u, 'ch': ch, 'dir': dn}
    rec['worst_by'] = {}
    for key in ('grid_mean', 'uniform', 'grid_min'):
        cand = [(e[key], c, d) for _, _, c, d, e in vals if e.get(key) is not None]
        if cand:
            a, c, d = min(cand, key=lambda t: t[0])
            rec['worst_by'][key] = {'v': a, 'ch': c, 'dir': d}
    sp = [e.get('grid_sd') for *_, e in vals if e.get('grid_sd') is not None]
    rec['window_spread_max'] = float(max(sp)) if sp else None
    rec['u_samp_max'] = float(max((e['u_samp'] for *_, e in vals)))
    rec['marks'] = {name: {form: fold([e['marks'][name][form] for *_, e in vals]) for form in MARK_FORMS} for name, _ in TIERS}
    for name, _ in TIERS:
        rec[name] = rec['marks'][name]['robust']
    rec['over'] = [f'{c}{d} {a:.3f}' for a, _, c, d, _ in vals if a > OVER]
    return rec

def fourier_op(img, dy=0.0, dx=0.0, sigma=None):
    C, H, W = img.shape
    p = np.pad(img, ((0, 0), (0, H), (0, W)), mode='symmetric')
    fy = np.fft.fftfreq(2 * H)[:, None]
    fx = np.fft.fftfreq(2 * W)[None, :]
    k = np.exp(-2j * np.pi * (fy * dy + fx * dx))
    if sigma:
        k = k * np.exp(-2.0 * np.pi ** 2 * sigma ** 2 * (fx ** 2 + fy ** 2))
    return np.real(np.fft.ifft2(np.fft.fft2(p) * k[None]))[:, :H, :W]

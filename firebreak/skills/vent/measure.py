"""Mesh opening measurement from a photo, with an uncertainty band.

1. Scale: find the quarter (24.26 mm) inside its box with a Hough circle fit.
2. Pitch: the strongest peak of the windowed 2D FFT gives the mesh period and angle.
3. Refine: fold the pixels over one period (epoch folding) and tune period and angle
   to maximise the folded profile's contrast.
4. Wire: the half-height width of the folded profile is the wire's share of a period.
5. Opening = pitch - wire, with a 2-sigma band from the scale, period and wire errors.

The opening, not the pitch, is what the rule limits: a compliant 1/8" opening
with 0.6 mm wire has a 3.8 mm pitch.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Optional

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.special import erf

QUARTER_MM = 24.26

# 1-sigma error model, calibrated on synthetic vents (see firebreak/evals/calibrate.py).
SIGMA = {
    "scale_coin_hough": 0.010,  # edge-fit floor
    "scale_coin_weak": 0.040,    # edge seen on fewer than half the rays
    "scale_assumed": 0.25,
    "period_rel": 0.004,
    "wire_sys_px": 0.25,    # systematic wire-width error floor (px): JPEG, weave, anti-aliasing
    "wire_blur": 0.10,      # x fitted blur sigma (px)
}


# Share of rays from the centre that must agree on the coin's edge.
CLEAR_SUPPORT = 0.5
MIN_COIN_PX = 80  # smaller than this, an edge a few pixels out moves the scale by several percent
MIN_SUPPORT = 0.3  # accepted only where the model pointed, with a wider error


class MeasureError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Scale:
    px_per_mm: float
    rel_sigma: float
    method: str
    circle: Optional[tuple[float, float, float]] = None


@dataclass
class Mesh:
    period_px: float
    angle_deg: float
    wire_px: float
    wire_sigma_px: float
    aperture_px: float
    blur_px: float
    snr: float
    contrast: float
    n_periods: float
    profile: list[float]


def to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return img.astype(np.float32)


def _edge_points(gray: np.ndarray, cx: float, cy: float, r: float, n_rays: int = 240) -> np.ndarray:
    """Points on the coin's outer boundary.

    Averaging radial gradients over all angles keeps only edges that are whole circles
    (the coin's outer edge and its raised rim) and cancels texture. The outermost such
    circle is the boundary; each ray is then refined in a narrow window around it.
    """
    th = np.linspace(0, 2 * np.pi, n_rays, endpoint=False)
    step = 0.25
    rs = np.arange(0.75 * r, 1.3 * r, step)
    X = (cx + np.outer(np.cos(th), rs)).astype(np.float32)
    Y = (cy + np.outer(np.sin(th), rs)).astype(np.float32)
    prof = cv2.remap(gray, X, Y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    prof = cv2.GaussianBlur(prof, (0, 0), sigmaX=1.5, sigmaY=0.01)
    grad = np.diff(prof, axis=1)
    # Unsigned: lighting can make the coin brighter than the background on one side and darker on the other.
    mean_g = np.abs(grad).mean(axis=0)
    mean_g = mean_g - np.median(mean_g)
    mean_g = np.convolve(mean_g, np.ones(5) / 5, mode="same")
    thr = 0.6 * mean_g.max()
    peaks = [i for i in range(1, len(mean_g) - 1)
             if mean_g[i] >= thr and mean_g[i] >= mean_g[i - 1] and mean_g[i] >= mean_g[i + 1]]
    if not peaks:
        return np.empty((0, 2))
    i0 = peaks[-1]
    win = int(max(6, 0.06 * r) / step)
    pts = []
    for k in range(n_rays):
        lo, hi = max(1, i0 - win), min(grad.shape[1] - 1, i0 + win)
        g = np.abs(grad[k, lo:hi])
        if g.max() < 1.5:
            continue
        i = int(np.argmax(g))
        if 0 < i < len(g) - 1:
            a, b, c = g[i - 1], g[i], g[i + 1]
            d = a - 2 * b + c
            off = 0.5 * (a - c) / d if d < 0 else 0.0
        else:
            off = 0.0
        rr = rs[0] + (lo + i + 0.5 + off) * step
        pts.append((cx + rr * math.cos(th[k]), cy + rr * math.sin(th[k])))
    return np.array(pts)


def _fit_circle(pts: np.ndarray) -> tuple[float, float, float, float]:
    """Least-squares (Kasa) circle fit with one round of outlier rejection."""
    keep = np.ones(len(pts), bool)
    for _ in range(2):
        x, y = pts[keep, 0], pts[keep, 1]
        A = np.column_stack([x, y, np.ones_like(x)])
        sol, *_ = np.linalg.lstsq(A, x ** 2 + y ** 2, rcond=None)
        cx, cy = sol[0] / 2, sol[1] / 2
        r = math.sqrt(sol[2] + cx ** 2 + cy ** 2)
        res = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) - r
        keep = np.abs(res) < max(2.5, 3 * np.std(res[keep]))
    resid = float(np.std(res[keep]))
    return cx, cy, r, resid / math.sqrt(max(keep.sum(), 1))


def _ray_candidates(gray: np.ndarray, cx: float, cy: float, r: float, n_rays: int = 180):
    """Every strong radial edge on each ray from (cx, cy): (ray index, x, y) rows."""
    th = np.linspace(0, 2 * np.pi, n_rays, endpoint=False)
    step = 0.25
    rs = np.arange(0.7 * r, 1.35 * r, step)
    X = (cx + np.outer(np.cos(th), rs)).astype(np.float32)
    Y = (cy + np.outer(np.sin(th), rs)).astype(np.float32)
    prof = cv2.remap(gray, X, Y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    prof = cv2.GaussianBlur(prof, (0, 0), sigmaX=1.2, sigmaY=0.01)
    g = np.abs(np.diff(prof, axis=1))
    rows = []
    for k in range(n_rays):
        gk = g[k]
        thr = max(2.0, 0.15 * gk.max())
        idx = np.where((gk[1:-1] >= thr) & (gk[1:-1] >= gk[:-2]) & (gk[1:-1] > gk[2:]))[0] + 1
        for i in idx:
            a, b, c = gk[i - 1], gk[i], gk[i + 1]
            d = a - 2 * b + c
            rr = rs[0] + (i + 0.5 + (0.5 * (a - c) / d if d < 0 else 0.0)) * step
            rows.append((k, cx + rr * math.cos(th[k]), cy + rr * math.sin(th[k])))
    return np.array(rows), n_rays


def coin_scale(gray: np.ndarray, box: list[float]) -> Scale:
    """Pixels per mm from a quarter near `box`, refusing a coin too small for a pixel not to matter."""
    scale = _search_coin(gray, box)
    if scale.px_per_mm * QUARTER_MM < MIN_COIN_PX:
        raise MeasureError("coin_too_small", "The coin is too small in the photo; move closer.")
    return scale


def _search_coin(gray: np.ndarray, box: list[float]) -> Scale:
    """Pixels per mm from a quarter inside `box` (from the vision model; may be a few % off).

    A local circular Hough search: for centres near the box centre, histogram the distance
    of every radial edge candidate. At the true centre the coin's edge and its raised rim
    are both sharp peaks (they are concentric); texture and straight edges are not. The
    outermost well-supported peak is the coin edge, refined by a least-squares fit.

    The box only says where to look; its size is never the scale. A live model sometimes boxes
    just part of the coin (seen: 60% of it, still square), so if no clear circle turns up there,
    larger squares sharing a corner or the centre are searched too. No circle, no measurement.
    """
    x0, y0, x1, y1 = box
    side = ((x1 - x0) + (y1 - y0)) / 2
    H, W = gray.shape
    if x1 <= 0 or y1 <= 0 or x0 >= W or y0 >= H or side < 20:
        raise MeasureError("coin_out_of_frame", "The coin is outside the photo or too small.")
    first = _find_edge(gray, (x0 + x1) / 2, (y0 + y1) / 2, side / 2)
    if first and first[1] >= CLEAR_SUPPORT:
        return first[0]
    fits = [first] if first and first[1] >= MIN_SUPPORT else []
    long = max(x1 - x0, y1 - y0)
    for grow in (1.0, 1.25, 1.5, 1.8, 2.1):
        r = grow * long / 2
        centres = {(round(cx), round(cy)) for cx in (x0 + r, x1 - r, (x0 + x1) / 2)
                   for cy in (y0 + r, y1 - r, (y0 + y1) / 2)}
        clear = [f for f in (_find_edge(gray, cx, cy, r) for cx, cy in sorted(centres)) if f and f[1] >= CLEAR_SUPPORT]
        if clear:
            return max(clear, key=lambda f: f[1])[0]
    if not fits:
        raise MeasureError("coin_unclear", "The coin isn't clear enough to use for scale.")
    return fits[0][0]


def _find_edge(gray: np.ndarray, cx: float, cy: float, r: float) -> Optional[tuple[Scale, float]]:
    """Find the coin, then look again from the circle found: a small box can stop at the raised rim."""
    found = _find_coin(gray, cx, cy, r)
    if found:
        again = _find_coin(gray, *found[0].circle)
        if again and again[1] >= CLEAR_SUPPORT and again[0].px_per_mm > 1.03 * found[0].px_per_mm:
            return again
    return found


def _find_coin(gray: np.ndarray, cx0: float, cy0: float, r0: float) -> Optional[tuple[Scale, float]]:
    """The coin's circle near a starting guess, with the share of rays that agree on it."""
    cand, n_rays = _ray_candidates(gray, cx0, cy0, r0)
    if len(cand) < 30:
        return None
    xy = cand[:, 1:]
    rbins = np.arange(0.7 * r0, 1.35 * r0, 1.0)
    n_bins = len(rbins) - 1

    def histograms(cxs, cys):
        """For each centre, how many edge candidates lie at each distance (1 px bins, lightly smoothed)."""
        k = np.floor(np.hypot(xy[:, 0] - cxs[:, None], xy[:, 1] - cys[:, None]) - rbins[0])
        k = np.where((k >= 0) & (k < n_bins), k, n_bins).astype(np.intp)  # the last slot is "out of range"
        k += np.arange(len(cxs))[:, None] * (n_bins + 1)
        h = np.bincount(k.ravel(), minlength=len(cxs) * (n_bins + 1)).reshape(len(cxs), -1)[:, :n_bins].astype(float)
        out = h.copy()
        out[:, 1:] += 0.5 * h[:, :-1]
        out[:, :-1] += 0.5 * h[:, 1:]
        return out

    best = (-1.0, cx0, cy0)
    for step, span in ((2.0, 0.15 * r0), (0.5, 3.0)):
        d = np.arange(-span, span + 1e-9, step)
        gx, gy = (m.ravel() for m in np.meshgrid(best[1] + d, best[2] + d, indexing="ij"))
        h = histograms(gx, gy)
        mid = h[:, 1:-1]
        peaks = np.where((mid >= h[:, :-2]) & (mid >= h[:, 2:]), mid, 0.0)
        # Sum of the two sharpest circles: at the true centre the edge and the rim align together.
        sc = np.partition(peaks, -2, axis=1)[:, -2:].sum(axis=1)
        i = int(np.argmax(sc))
        if sc[i] > best[0]:
            best = (float(sc[i]), float(gx[i]), float(gy[i]))
    _, cx, cy = best
    h = histograms(np.array([cx]), np.array([cy]))[0]
    if h.max() < 0.2 * n_rays:
        return None
    centers = 0.5 * (rbins[:-1] + rbins[1:])
    main = int(np.argmax(h))
    R = centers[main]
    # A quarter's raised rim sits ~8% inside its edge. If the strongest circle is the rim,
    # the edge shows as a weaker concentric peak 5-13% further out: take that one.
    outer = [i for i in range(1, len(h) - 1)
             if 1.05 * R <= centers[i] <= 1.13 * R and h[i] >= max(0.12 * n_rays, 0.3 * h[main])
             and h[i] >= h[i - 1] and h[i] >= h[i + 1]]
    if outer:
        R = centers[max(outer, key=lambda i: h[i])]
    for _ in range(3):
        d = np.hypot(xy[:, 0] - cx, xy[:, 1] - cy)
        on = np.abs(d - R) < 1.5
        pts = xy[on]
        if len(pts) < 0.15 * n_rays:
            return None
        cx, cy, R, se = _fit_circle(pts)
    support = len(np.unique(cand[np.abs(np.hypot(xy[:, 0] - cx, xy[:, 1] - cy) - R) < 1.5, 0])) / n_rays
    # A circle few rays agree on gets a wider uncertainty than the fit's own.
    rel = max(SIGMA["scale_coin_hough"], 2 * se / R) if support >= CLEAR_SUPPORT else SIGMA["scale_coin_weak"]
    return Scale(px_per_mm=2 * R / QUARTER_MM, rel_sigma=rel, method="coin_edge_fit", circle=(cx, cy, R)), support


def _fold(vals: np.ndarray, xs: np.ndarray, ys: np.ndarray, fx: float, fy: float, bins: int):
    """Mean brightness by phase within one period. Returns (means, counts); empty bins are NaN.

    When the mesh is aligned with the pixel grid, phases take only ~period distinct values,
    so some bins are empty; they must be ignored, not read as black.
    """
    phase = np.mod(xs * fx + ys * fy, 1.0)
    idx = np.minimum((phase * bins).astype(np.int32), bins - 1)
    s = np.bincount(idx, weights=vals, minlength=bins)
    n = np.bincount(idx, minlength=bins)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n > 0, s / np.maximum(n, 1), np.nan), n


def _fold_contrast(vals, xs, ys, fx, fy, bins) -> float:
    m, n = _fold(vals, xs, ys, fx, fy, bins)
    ok = n > 0
    if ok.sum() < 4:
        return 0.0
    mu = np.average(m[ok], weights=n[ok])
    return float(np.average((m[ok] - mu) ** 2, weights=n[ok]))


def _fill_circular(m: np.ndarray) -> np.ndarray:
    ok = ~np.isnan(m)
    if ok.all():
        return m
    B = len(m)
    x = np.arange(B)
    xp = np.concatenate([x[ok] - B, x[ok], x[ok] + B])
    fp = np.tile(m[ok], 3)
    return np.interp(x, xp, fp)


def _crossing(p: np.ndarray, thr: float) -> tuple[float, float]:
    """Rising and falling crossings of `thr` around the profile's maximum (circular)."""
    B = len(p)
    peak = int(np.argmax(p))
    i = peak
    for _ in range(B):
        j = (i - 1) % B
        if p[j] <= thr:
            break
        i = j
    j = (i - 1) % B
    rise = (i - 1) + (thr - p[j]) / max(p[i] - p[j], 1e-9)
    i = peak
    for _ in range(B):
        j = (i + 1) % B
        if p[j] <= thr:
            break
        i = j
    j = (i + 1) % B
    fall = i + (p[i] - thr) / max(p[i] - p[j], 1e-9)
    # unwrap so that fall >= rise
    rise_u = rise if rise <= peak else rise - B
    fall_u = fall if fall >= peak else fall + B
    return rise_u, fall_u


def _fit_profile(p: np.ndarray, rise: float, fall: float) -> tuple[float, float, float]:
    """Fit the folded profile as a periodic rectangle (the wire) blurred by a Gaussian.

    Returns wire width, blur sigma and the standard error of the width, all in bins.
    A half-height width is biased wide when blur is comparable to the wire; the
    forward model is not, and its covariance says when the two can't be separated.
    """
    B = len(p)
    x = np.arange(B) + 0.5

    def model(th):
        base, amp, c, w, sg = th
        out = np.zeros(B)
        for k in (-1, 0, 1):
            d = x - (c + k * B)
            out += 0.5 * (erf((d + w / 2) / (math.sqrt(2) * sg)) - erf((d - w / 2) / (math.sqrt(2) * sg)))
        return base + amp * out

    w0 = max(1.0, fall - rise)
    th0 = [float(p.min()), float(p.max() - p.min()), (rise + fall) / 2 % B, w0, 1.0]
    res = least_squares(lambda th: model(th) - p, th0,
                        bounds=([-np.inf, 1e-6, -B, 0.3, 0.15], [np.inf, np.inf, 2 * B, B - 0.5, B / 3]))
    J = res.jac
    dof = max(1, B - 5)
    s2 = float(res.fun @ res.fun) / dof
    try:
        cov = np.linalg.inv(J.T @ J) * s2
        w_se = float(math.sqrt(max(cov[3, 3], 0)))
    except np.linalg.LinAlgError:
        w_se = float(B)
    sg_eff = math.sqrt(max(res.x[4] ** 2 - 1 / 12, 0.0))  # remove the 1-bin box of the fold itself
    return float(res.x[3]), sg_eff, w_se


def mesh_measure(gray: np.ndarray, screen_box: list[float], wires_brighter: Optional[bool],
                 bins: int = 64, min_period_px: float = 9.0, min_snr: float = 12.0) -> Mesh:
    x0, y0, x1, y1 = (int(round(v)) for v in screen_box)
    w, h = x1 - x0, y1 - y0
    inset_x, inset_y = int(0.1 * w), int(0.1 * h)
    crop = gray[y0 + inset_y:y1 - inset_y, x0 + inset_x:x1 - inset_x]
    if crop.shape[0] < 64 or crop.shape[1] < 64:
        raise MeasureError("screen_too_small", "The vent screen fills too little of the photo.")
    ch, cw = crop.shape
    g = crop - cv2.GaussianBlur(crop, (0, 0), max(ch, cw) / 12)  # remove shading
    win = np.outer(np.hanning(ch), np.hanning(cw)).astype(np.float32)
    P = np.abs(np.fft.fft2(g * win)) ** 2
    fy = np.fft.fftfreq(ch)[:, None]
    fx = np.fft.fftfreq(cw)[None, :]
    r = np.sqrt(fx ** 2 + fy ** 2)
    max_period = min(ch, cw) / 3  # need at least three periods across the short side
    valid = (r >= 1 / max_period) & (r <= 1 / 2.5) & ((fx > 0) | ((fx == 0) & (fy > 0)))
    Pv = np.where(valid, P, 0)
    iy, ix = np.unravel_index(int(np.argmax(Pv)), P.shape)
    peak = P[iy, ix]
    ring = valid & (np.abs(r - r[iy, ix]) < 0.35 * r[iy, ix])
    snr = float(peak / (np.median(P[ring]) + 1e-9))

    def parabolic(a, b, c):
        a, b, c = math.log(a + 1e-9), math.log(b + 1e-9), math.log(c + 1e-9)
        d = a - 2 * b + c
        return 0.5 * (a - c) / d if d < 0 else 0.0

    dx = parabolic(P[iy, (ix - 1) % cw], peak, P[iy, (ix + 1) % cw])
    dy = parabolic(P[(iy - 1) % ch, ix], peak, P[(iy + 1) % ch, ix])
    f_x = float(fx[0, ix]) + dx / cw
    f_y = float(fy[iy, 0]) + dy / ch
    period0 = 1 / math.hypot(f_x, f_y)
    if period0 < min_period_px:
        raise MeasureError("too_far", f"Mesh period is {period0:.1f} px; move closer so the mesh is clearly visible.")
    if snr < min_snr:
        raise MeasureError("no_periodic_mesh", f"No clear mesh pattern found (SNR {snr:.1f}).")

    # Epoch folding: refine period and angle by maximising folded contrast.
    rng = np.random.default_rng(0)
    n = min(crop.size, 120_000)
    sel = rng.choice(crop.size, n, replace=False)
    ys, xs = np.divmod(sel, cw)
    xs, ys = xs.astype(np.float64), ys.astype(np.float64)
    vals = crop.ravel()[sel].astype(np.float64)
    fmag, fang = math.hypot(f_x, f_y), math.atan2(f_y, f_x)

    def contrast(mag, ang):
        return _fold_contrast(vals, xs, ys, mag * math.cos(ang), mag * math.sin(ang), bins)

    # Harmonic check. With thin wire the FFT's 2nd harmonic rivals the fundamental, so the peak
    # can sit at half the true period (or, from weave, at twice it). Shift the image by each
    # candidate period along the mesh direction: the true period and its multiples correlate
    # strongly, a half-period shift lands wire on opening and anti-correlates. Take the smallest
    # candidate that correlates nearly as well as the best.
    gz = (g - g.mean()) / (g.std() + 1e-6)

    def shift_corr(L):
        dx, dy = L * math.cos(fang), L * math.sin(fang)
        M_ = np.float32([[1, 0, -dx], [0, 1, -dy]])
        sh = cv2.warpAffine(gz, M_, (cw, ch), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=np.nan)
        m = int(abs(dx)) + 2, int(abs(dy)) + 2
        a = gz[m[1]:ch - m[1], m[0]:cw - m[0]]
        b = sh[m[1]:ch - m[1], m[0]:cw - m[0]]
        ok = ~np.isnan(b)
        return float(np.mean(a[ok] * b[ok])) if ok.sum() > 100 else -1.0

    p0 = 1 / fmag
    cands = [p0 * k for k in (0.5, 1, 2, 3) if min_period_px <= p0 * k <= max_period]
    corr = {c: shift_corr(c) for c in cands}
    best_r = max(corr.values())
    fmag = 1 / min(c for c in cands if corr[c] >= 0.75 * best_r)

    for span_s, span_a in ((0.02, math.radians(1.5)), (0.004, math.radians(0.4)), (0.001, math.radians(0.1))):
        ss = np.linspace(1 - span_s, 1 + span_s, 21)
        fmag *= ss[int(np.argmax([contrast(fmag * s, fang) for s in ss]))]
        aa = np.linspace(-span_a, span_a, 11)
        fang += aa[int(np.argmax([contrast(fmag, fang + a) for a in aa]))]
    prof = _fill_circular(_fold(vals, xs, ys, fmag * math.cos(fang), fmag * math.sin(fang), bins)[0])
    period = 1 / fmag
    if period < min_period_px:
        raise MeasureError("too_far", f"Mesh period is {period:.1f} px; move closer so the mesh is clearly visible.")
    contrast_v = float(prof.max() - prof.min())
    if wires_brighter is None:
        mid = (prof.max() + prof.min()) / 2
        wires_brighter = (prof > mid).mean() < 0.5  # wire is the minority phase above the 1/16" limit
    p = prof if wires_brighter else -prof
    lo, hi = float(p.min()), float(p.max())
    rise, fall = _crossing(p, lo + 0.5 * (hi - lo))
    bin_px = period / bins
    w_bins, s_bins, w_se = _fit_profile(p, rise, fall)
    wire_px = w_bins * bin_px
    blur_px = s_bins * bin_px
    return Mesh(period_px=period, angle_deg=math.degrees(fang) % 180, wire_px=wire_px,
                wire_sigma_px=w_se * bin_px, aperture_px=period - wire_px, blur_px=blur_px, snr=snr, contrast=contrast_v,
                n_periods=max(cw, ch) / period, profile=[round(float(v), 2) for v in prof])


def aperture_band(mesh: Mesh, scale: Scale, z: float = 2.0) -> dict:
    """Opening in mm with a z-sigma band combining scale, period and wire-width errors."""
    sig_wire_px = math.sqrt(mesh.wire_sigma_px ** 2 + SIGMA["wire_sys_px"] ** 2 + (SIGMA["wire_blur"] * mesh.blur_px) ** 2)
    sig_ap_px = math.hypot(SIGMA["period_rel"] * mesh.period_px, sig_wire_px)
    ap_mm = mesh.aperture_px / scale.px_per_mm
    rel = math.hypot(sig_ap_px / max(mesh.aperture_px, 1e-6), scale.rel_sigma)
    return {
        "pitch_mm": mesh.period_px / scale.px_per_mm,
        "wire_mm": mesh.wire_px / scale.px_per_mm,
        "aperture_mm": ap_mm,
        "aperture_low_mm": ap_mm * (1 - z * rel),
        "aperture_high_mm": ap_mm * (1 + z * rel),
        "period_px": mesh.period_px,
        "px_per_mm": scale.px_per_mm,
        "scale_method": scale.method,
        "periodicity_snr": mesh.snr,
        "contrast": mesh.contrast,
    }


def sharpness(gray: np.ndarray, box: list[float]) -> float:
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    crop = gray[y0:y1, x0:x1]
    if crop.size == 0:
        return 0.0
    return float(cv2.Laplacian(crop, cv2.CV_32F).var())


def exposure(gray: np.ndarray, box: list[float]) -> tuple[float, float]:
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    crop = gray[y0:y1, x0:x1]
    return float(crop.mean()), float(((crop < 5) | (crop > 250)).mean())


def as_dict(x) -> dict:
    return asdict(x)

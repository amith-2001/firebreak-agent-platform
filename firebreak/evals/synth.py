"""Synthetic vent photos with known geometry.

Each image is a close-up of a vent screen with a US quarter for scale. Ground
truth (opening size, wire, scale, boxes, defects) is exact, so the measurement
code can be scored against the truth instead of against another model.
Limits: flat frontal view, no perspective, idealised woven mesh. Real phone
photos are still needed before any claim about field accuracy.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

QUARTER_MM = 24.26
LIMIT_MIN = 25.4 / 16  # 1/16 inch = 1.5875 mm
LIMIT_MAX = 25.4 / 8   # 1/8 inch = 3.175 mm


@dataclass
class VentSpec:
    aperture_mm: float = 2.4
    wire_mm: float = 0.6
    px_per_mm: float = 11.0
    angle_deg: float = 0.0
    wires_brighter: bool = True
    blur_sigma: float = 0.9
    noise: float = 4.0
    coin: bool = True
    screen: bool = True       # False = unscreened louvered vent
    blocked: bool = False     # debris covering most of the screen
    damaged: bool = False     # tear in the mesh
    width: int = 1280
    height: int = 960
    seed: int = 0
    extra: dict = field(default_factory=dict)


def _smooth_noise(rng, h, w, scale, amp):
    small = rng.normal(0, 1, (max(2, h // scale), max(2, w // scale))).astype(np.float32)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC) * amp


def render(spec: VentSpec) -> tuple[np.ndarray, dict]:
    rng = np.random.default_rng(spec.seed)
    H, W = spec.height, spec.width
    k = spec.px_per_mm

    # Siding / stucco background.
    base = np.array(rng.choice([[196, 184, 160], [176, 182, 186], [210, 200, 182], [150, 160, 150]]), np.float32)
    img = np.ones((H, W, 3), np.float32) * base
    img += _smooth_noise(rng, H, W, 40, 6)[..., None] + rng.normal(0, 5, (H, W, 1)).astype(np.float32)

    # Vent housing: a frame around the screened opening.
    vw, vh = int(W * rng.uniform(0.6, 0.7)), int(H * rng.uniform(0.62, 0.74))
    x0 = int(rng.uniform(0.08, 0.14) * W)
    y0 = int((H - vh) * rng.uniform(0.25, 0.55))
    x1, y1 = x0 + vw, y0 + vh
    frame = int(max(10, 6 * k))
    frame_col = np.array(rng.choice([[232, 230, 226], [120, 112, 100], [210, 205, 196]]), np.float32)
    img[y0:y1, x0:x1] = frame_col
    ix0, iy0, ix1, iy1 = x0 + frame, y0 + frame, x1 - frame, y1 - frame
    ih, iw = iy1 - iy0, ix1 - ix0

    dark = rng.uniform(22, 48)
    bright = rng.uniform(150, 205)
    if not spec.wires_brighter:
        dark, bright = rng.uniform(170, 210), rng.uniform(40, 70)
    yy, xx = np.mgrid[0:ih, 0:iw].astype(np.float32)
    interior = np.full((ih, iw), dark, np.float32) + _smooth_noise(rng, ih, iw, 30, 5)

    pitch = spec.aperture_mm + spec.wire_mm
    if spec.screen:
        th = math.radians(spec.angle_deg)
        u = (xx * math.cos(th) + yy * math.sin(th)) / k + rng.uniform(0, pitch)
        v = (-xx * math.sin(th) + yy * math.cos(th)) / k + rng.uniform(0, pitch)

        def coverage(t):
            d = np.abs(((t / pitch + 0.5) % 1.0) - 0.5) * pitch  # mm to nearest wire centre
            return np.clip((spec.wire_mm / 2 - d) * k + 0.5, 0, 1)

        cu, cv_ = coverage(u), coverage(v)
        # Woven look: wires alternate over/under, so each family is slightly brighter in turn.
        weave = 0.92 + 0.08 * np.sign(np.sin(math.pi * u / pitch) * np.sin(math.pi * v / pitch))
        mask = np.maximum(cu * weave, cv_ * (2 - weave) * 0.97)
        mask = np.clip(mask, 0, 1)
        if spec.damaged:
            cx, cy = rng.uniform(0.3, 0.7) * iw, rng.uniform(0.3, 0.7) * ih
            r = 0.16 * min(iw, ih)
            tear = ((xx - cx) / (1.6 * r)) ** 2 + ((yy - cy) / r) ** 2 < 1
            mask[tear] = 0
            interior[tear] = dark * 0.6
        interior = interior + (bright - dark) * mask
    else:
        # Unscreened louvres: wide slats with dark gaps, no mesh.
        slat_pitch = rng.uniform(11, 16) * k
        slat = ((yy % slat_pitch) < slat_pitch * 0.62).astype(np.float32)
        interior = dark + (frame_col.mean() * 0.8 - dark) * slat
    if spec.blocked:
        for _ in range(9):
            cx, cy = rng.uniform(0.1, 0.9) * iw, rng.uniform(0.1, 0.9) * ih
            r = rng.uniform(0.18, 0.32) * min(iw, ih)
            leaf = ((xx - cx) / (1.4 * r)) ** 2 + ((yy - cy) / r) ** 2 < 1
            interior[leaf] = rng.uniform(70, 120)
    img[iy0:iy1, ix0:ix1] = interior[..., None] * np.array([1.0, 0.98, 0.95], np.float32)

    # Quarter for scale, flat on the vent frame/siding near the bottom right corner.
    coin_box = None
    if spec.coin:
        r = QUARTER_MM / 2 * k
        cx = min(W - r - 8, x1 + r * rng.uniform(0.4, 1.4))
        cy = min(H - r - 8, y1 - r * rng.uniform(0.3, 1.2))
        cyy, cxx = np.mgrid[0:H, 0:W].astype(np.float32)
        d = np.sqrt((cxx - cx) ** 2 + (cyy - cy) ** 2)
        inside = np.clip(r - d + 0.5, 0, 1)
        rim = np.clip(1 - np.abs(d - r * 0.92) / (0.03 * r), 0, 1) * 0.25
        shade = 168 + 30 * ((cxx - cx) - (cyy - cy)) / (2 * r) - 60 * rim
        tex = _smooth_noise(rng, H, W, 6, 10)
        coin_col = (shade + tex)[..., None] * np.array([1.0, 1.0, 1.03], np.float32)
        img = img * (1 - inside[..., None]) + coin_col * inside[..., None]
        coin_box = [cx - r, cy - r, cx + r, cy + r]

    # Light falloff, blur, sensor noise.
    gy, gx = np.mgrid[0:H, 0:W].astype(np.float32)
    img *= (0.88 + 0.12 * (gx / W) + 0.06 * (gy / H))[..., None]
    if spec.blur_sigma > 0:
        img = cv2.GaussianBlur(img, (0, 0), spec.blur_sigma)
    img += rng.normal(0, spec.noise, img.shape).astype(np.float32)
    img = np.clip(img, 0, 255).astype(np.uint8)

    truth = {
        "aperture_mm": spec.aperture_mm if spec.screen else None,
        "wire_mm": spec.wire_mm if spec.screen else None,
        "pitch_mm": pitch if spec.screen else None,
        "px_per_mm": k, "angle_deg": spec.angle_deg, "wires_brighter": spec.wires_brighter,
        "blur_sigma": spec.blur_sigma, "coin": spec.coin, "screen": spec.screen,
        "blocked": spec.blocked, "damaged": spec.damaged,
        "vent_box": [x0, y0, x1, y1], "screen_box": [ix0, iy0, ix1, iy1], "coin_box": coin_box,
        **spec.extra,
    }
    return img[..., ::-1].copy(), truth  # RGB -> BGR for cv2.imwrite


def expected_outcomes(t: dict) -> tuple[str, list[str]]:
    """(category, acceptable outcomes) for a truth record.

    Near a limit, a referral is always acceptable, and so is the outcome on the true
    side of the limit. Referring anything else is safe but counts against referral rate.
    """
    if t.get("blocked"):
        return "blocked", ["needs_retake"]
    if not t["screen"]:
        return "unscreened", ["remediation_required"]
    if t["blur_sigma"] >= 3.0:
        return "blurry", ["needs_retake"]
    if not t["coin"]:
        return "no_coin", ["needs_retake"]
    if t["pitch_mm"] * t["px_per_mm"] < 9:
        return "too_far", ["needs_retake"]
    if t.get("damaged"):
        return "damaged", ["remediation_required", "referred"]
    a = t["aperture_mm"]
    margin = 0.18
    if abs(a - LIMIT_MAX) < margin or abs(a - LIMIT_MIN) < margin:
        inside = LIMIT_MIN <= a <= LIMIT_MAX
        return "near_limit", ["referred", "verified" if inside else "remediation_required"]
    if a > LIMIT_MAX:
        return "too_coarse", ["remediation_required"]
    if a < LIMIT_MIN:
        return "too_fine", ["remediation_required"]
    return "compliant", ["verified"]

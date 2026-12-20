"""Sample photos for the live demo (not an eval set): one compliant vent photographed badly
and then well, plus the other outcomes. Ground truth sits beside each image so the oracle
vision provider can run offline."""
from __future__ import annotations

import hashlib
import json

import cv2

from .. import config
from .synth import VentSpec, expected_outcomes, render

SAMPLES = {
    "no_coin": ("Vent, no coin", VentSpec(aperture_mm=2.35, wire_mm=0.6, px_per_mm=11.0, angle_deg=6, coin=False, seed=101)),
    "blurry": ("Vent, blurry", VentSpec(aperture_mm=2.35, wire_mm=0.6, px_per_mm=11.0, angle_deg=6, blur_sigma=5.0, seed=102)),
    "good": ("Vent with quarter (retake)", VentSpec(aperture_mm=2.35, wire_mm=0.6, px_per_mm=11.0, angle_deg=6, seed=103)),
    "near_limit": ("1/8 in. mesh at the limit", VentSpec(aperture_mm=3.16, wire_mm=0.63, px_per_mm=10.5, angle_deg=-9, seed=104)),
    "coarse": ("1/4 in. hardware cloth", VentSpec(aperture_mm=5.7, wire_mm=0.65, px_per_mm=10.0, angle_deg=3, seed=105)),
    "damaged": ("Torn screen", VentSpec(aperture_mm=2.4, wire_mm=0.6, px_per_mm=11.5, damaged=True, seed=106)),
    "unscreened": ("Louvres, no mesh", VentSpec(screen=False, px_per_mm=10.0, seed=107)),
}


def generate() -> list[str]:
    root = config.DATASETS_DIR / "demo_samples" / "images"
    root.mkdir(parents=True, exist_ok=True)
    made = []
    for name, (label, spec) in SAMPLES.items():
        path = root / f"{name}.jpg"
        if path.exists():
            continue
        img, truth = render(spec)
        cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        category, acceptable = expected_outcomes(truth)
        truth.update(image_sha=hashlib.sha256(path.read_bytes()).hexdigest(), width=img.shape[1],
                     height=img.shape[0], label=label, category=category, acceptable=acceptable)
        path.with_suffix(".truth.json").write_text(json.dumps(truth))
        made.append(name)
    return made

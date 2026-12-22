"""Eval datasets: generation, manifest and lock.

A dataset is `data/datasets/<name>/` with `manifest.jsonl`, `images/` and `LOCK.json`.
The lock records the hash of the manifest and of every image, so an eval on a
changed dataset fails loudly instead of quietly producing incomparable numbers.

Photos are grouped by house: vents on one house share a mesh product, so errors are
correlated within a house, and intervals resample houses, not photos.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import cv2
import numpy as np

from .. import config
from .synth import LIMIT_MAX, LIMIT_MIN, VentSpec, expected_outcomes, render

PRODUCTS = [("compliant", 0.50), ("near_limit", 0.17), ("too_coarse", 0.18), ("too_fine", 0.07), ("unscreened", 0.08)]
CONDITIONS = [("good", 0.70), ("blurry", 0.08), ("no_coin", 0.10), ("too_far", 0.05), ("blocked", 0.04),
              ("damaged", 0.03)]


def _pick(rng, table):
    names, p = zip(*table)
    return names[int(rng.choice(len(names), p=np.array(p) / sum(p)))]


def _product(rng, kind):
    wire = rng.uniform(0.45, 0.9)
    if kind == "compliant":
        ap = rng.uniform(LIMIT_MIN + 0.3, LIMIT_MAX - 0.3)
    elif kind == "near_limit":
        ap = rng.uniform(LIMIT_MAX - 0.17, LIMIT_MAX + 0.17) if rng.random() < 0.85 else \
            rng.uniform(LIMIT_MIN - 0.15, LIMIT_MIN + 0.15)
    elif kind == "too_coarse":
        ap = rng.uniform(LIMIT_MAX + 0.4, 6.6)
    elif kind == "too_fine":
        ap = rng.uniform(0.95, LIMIT_MIN - 0.25)
    else:
        ap = 0.0
    return {"kind": kind, "aperture_mm": ap, "wire_mm": wire, "wires_brighter": bool(rng.random() < 0.8)}


def generate(name: str, n_houses: int, photos_per_house: int, seed: int) -> Path:
    root = config.DATASETS_DIR / name
    if (root / "LOCK.json").exists():
        raise FileExistsError(f"{name} is locked; datasets are immutable once locked")
    (root / "images").mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    rows = []
    for h in range(n_houses):
        house = f"h{h:03d}"
        prod = _product(rng, _pick(rng, PRODUCTS))
        for k in range(photos_per_house):
            cond = _pick(rng, CONDITIONS) if prod["kind"] != "unscreened" else "good"
            px = rng.uniform(8, 15)
            spec = VentSpec(aperture_mm=prod["aperture_mm"] or 3.0, wire_mm=prod["wire_mm"], px_per_mm=px,
                            angle_deg=rng.uniform(-20, 20), wires_brighter=prod["wires_brighter"],
                            blur_sigma=rng.uniform(0.6, 1.5), noise=rng.uniform(2, 6),
                            seed=int(rng.integers(1 << 31)), screen=prod["kind"] != "unscreened")
            if cond == "blurry":
                spec.blur_sigma = rng.uniform(4.0, 7.0)
            elif cond == "no_coin":
                spec.coin = False
            elif cond == "too_far":
                spec.px_per_mm = rng.uniform(5.0, 8.0) / (spec.aperture_mm + spec.wire_mm)
            elif cond == "blocked":
                spec.blocked = True
            elif cond == "damaged":
                spec.damaged = True
            img, truth = render(spec)
            cid = f"{name}-{house}-{k}"
            path = root / "images" / f"{cid}.jpg"
            cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            category, acceptable = expected_outcomes(truth)
            truth.update(image_sha=sha, width=img.shape[1], height=img.shape[0], house_id=house, case_id=cid,
                         product=prod["kind"], condition=cond, category=category, acceptable=acceptable)
            path.with_suffix(".truth.json").write_text(json.dumps(truth))
            rows.append({"id": cid, "house_id": house, "image": f"images/{cid}.jpg", "image_sha": sha,
                         "category": category, "acceptable": acceptable,
                         "true_aperture_mm": truth["aperture_mm"], "compliant": category in ("compliant",) or (
                             category == "near_limit" and "verified" in acceptable)})
    (root / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), newline="\n")
    return root


HASH_SCHEME = "sha256 of manifest.jsonl with LF line endings"


def manifest_sha(manifest: bytes) -> str:
    from ..contracts import canonical
    return hashlib.sha256(canonical(manifest)).hexdigest()


def check_unique_ids(name: str, rows: list[dict]) -> None:
    """Versions are compared case by case, by id: a repeated id would pair the wrong cases."""
    ids = [r["id"] for r in rows]
    if len(set(ids)) != len(ids):
        raise ValueError(f"dataset {name}: {len(ids) - len(set(ids))} cases repeat another case's id")


def lock(name: str) -> dict:
    root = config.DATASETS_DIR / name
    manifest = (root / "manifest.jsonl").read_bytes()
    check_unique_ids(name, [json.loads(l) for l in manifest.decode().splitlines() if l.strip()])
    info = {"dataset": name, "manifest_sha": manifest_sha(manifest), "hash": HASH_SCHEME,
            "n_cases": len(manifest.splitlines()), "locked_at": time.time(), "generator": "firebreak.evals.synth v1"}
    (root / "LOCK.json").write_text(json.dumps(info, indent=2) + "\n", newline="\n")
    return info


def verify_lock(name: str) -> dict:
    root = config.DATASETS_DIR / name
    lock_path = root / "LOCK.json"
    if not lock_path.exists():
        raise FileNotFoundError(f"dataset {name} is not locked")
    info = json.loads(lock_path.read_text())
    manifest = (root / "manifest.jsonl").read_bytes()
    if manifest_sha(manifest) != info["manifest_sha"]:
        raise ValueError(f"dataset {name}: manifest changed since it was locked")
    return info


def load(name: str) -> list[dict]:
    verify_lock(name)
    root = config.DATASETS_DIR / name
    rows = [json.loads(l) for l in (root / "manifest.jsonl").read_text().splitlines() if l.strip()]
    check_unique_ids(name, rows)
    for r in rows:
        if "image" not in r:  # text-only cases (triage referrals) carry no image to check
            continue
        p = root / r["image"]
        if hashlib.sha256(p.read_bytes()).hexdigest() != r["image_sha"]:
            raise ValueError(f"dataset {name}: image {r['id']} changed since it was locked")
        r["image_path"] = str(p)
    return rows

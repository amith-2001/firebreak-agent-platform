"""vent_verification: is this vent screened with ember-resistant mesh?

Pipeline: vision (find screen + coin, flag defects) -> measurement (opening size with
an uncertainty band) -> policy (contract parameters decide the outcome).
"""
from __future__ import annotations

import cv2

from ...runtime import SkillContext
from ...schemas import Box, Measurement, VentEvidence, VentInput, VerificationVerdict
from . import measure as M
from .vision import detect

MM_TO_IN = 1 / 25.4


def _fmt(mm: float) -> str:
    return f"{mm:.2f} mm"


def run(inputs: VentInput, ctx: SkillContext) -> dict:
    pol = ctx.policy
    lo_lim, hi_lim = pol["aperture_min_mm"], pol["aperture_max_mm"]
    v = detect(inputs.image_path, ctx)
    img = cv2.imread(inputs.image_path, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("unreadable image")
    gray = M.to_gray(img)
    boxes: list[Box] = []
    if v.screen_box:
        boxes.append(Box(label="vent_screen", x0=v.screen_box[0], y0=v.screen_box[1],
                         x1=v.screen_box[2], y1=v.screen_box[3]))
    provider = ctx.provider

    def verdict(outcome, code, reason, guidance=None, quality="good", issues=(), scale_ref="missing",
                vis=v.mesh_visibility, meas=None):
        return VerificationVerdict(
            outcome=outcome, reason_code=code, reason=reason, guidance=guidance, boxes=boxes, provider=provider,
            evidence=VentEvidence(image_quality=quality, quality_issues=list(issues), scale_reference=scale_ref,
                                  mesh_visibility=vis, measurement=meas)).model_dump()

    if not v.is_vent or "not_a_vent" in v.flags:
        return verdict("needs_retake", "not_a_vent", "We couldn't find a vent in this photo.",
                       "Take a close, straight-on photo of the vent screen.", quality="poor", issues=["not_a_vent"])
    if "unscreened" in v.flags:
        return verdict("remediation_required", "unscreened", "This vent has no mesh screen; embers can enter.",
                       "Cover it with 1/16 to 1/8 inch corrosion-resistant metal mesh, or install an ember-resistant vent.")
    if "blocked" in v.flags or v.mesh_visibility == "partial":
        return verdict("needs_retake", "blocked", "Debris or an object hides most of the screen.",
                       "Clear the vent screen and take the photo again.", quality="poor", issues=["blocked"])
    if v.mesh_visibility == "none" or not v.screen_box:
        return verdict("needs_retake", "mesh_not_visible", "The mesh isn't visible in this photo.",
                       "Move closer so the screen fills most of the frame.", quality="poor", issues=["mesh_not_visible"])
    if "oblique" in v.flags and pol.get("refuse_oblique", True):
        return verdict("needs_retake", "oblique", "The photo is taken at an angle, which distorts the mesh.",
                       "Hold the phone parallel to the vent.", quality="poor", issues=["oblique"])

    # Scale
    ctx.use_tool("measure.mesh_aperture")
    if v.coin_box:
        try:
            scale = M.coin_scale(gray, v.coin_box)
        except M.MeasureError as e:
            return verdict("needs_retake", e.code, str(e), "Place a US quarter flat on the vent screen.",
                           quality="poor", issues=[e.code])
        scale_ref = "detected"
        if scale.circle:
            cx, cy, r = scale.circle
            boxes.append(Box(label="coin", x0=cx - r, y0=cy - r, x1=cx + r, y1=cy + r))
    elif pol.get("require_scale_reference", True):
        return verdict("needs_retake", "no_scale_reference", "There's no coin in the photo, so the mesh can't be measured.",
                       "Place a US quarter flat on the vent screen and take the photo again.",
                       quality="poor", issues=["no_scale_reference"])
    else:
        scale = M.Scale(px_per_mm=pol["assumed_px_per_mm"], rel_sigma=M.SIGMA["scale_assumed"], method="assumed")
        scale_ref = "assumed"

    # Measurement
    try:
        mesh = M.mesh_measure(gray, v.screen_box, v.wires_brighter,
                              min_period_px=pol.get("min_period_px", 9), min_snr=pol.get("min_snr", 12))
    except M.MeasureError as e:
        guide = {"too_far": "Move closer: hold the phone about 15 cm from the vent.",
                 "no_periodic_mesh": "Hold the phone steady and make sure the mesh is in focus.",
                 "screen_too_small": "Move closer so the screen fills most of the frame."}.get(e.code)
        return verdict("needs_retake", e.code, str(e), guide, quality="poor", issues=[e.code], scale_ref=scale_ref)
    band = M.aperture_band(mesh, scale, z=pol.get("band_z", 2.0))
    meas = Measurement(**band)
    x0, y0, x1, y1 = v.screen_box
    ix, iy = 0.1 * (x1 - x0), 0.1 * (y1 - y0)
    boxes.append(Box(label="measured_region", x0=x0 + ix, y0=y0 + iy, x1=x1 - ix, y1=y1 - iy))
    common = dict(scale_ref=scale_ref, meas=meas)

    if mesh.blur_px > pol.get("max_blur_ratio", 0.35) * mesh.wire_px or mesh.blur_px > pol.get("max_blur_px", 2.0):
        return verdict("needs_retake", "blurry", "The photo is too blurry to measure the wire.",
                       "Hold the phone steady and tap the screen to focus on the mesh.",
                       quality="poor", issues=["blurry"], **common)

    a, a_lo, a_hi = band["aperture_mm"], band["aperture_low_mm"], band["aperture_high_mm"]
    rng = f"{_fmt(a)} ({_fmt(a_lo)} to {_fmt(a_hi)})"
    limits = f"{_fmt(lo_lim)} to {_fmt(hi_lim)} (1/16 to 1/8 inch)"

    if pol.get("boundary_mode", "refer") == "refer":
        if "damaged" in v.flags:
            return verdict("referred", "damaged", f"The screen may be torn or damaged (openings {rng}).", **common)
        if a_lo >= lo_lim and a_hi <= hi_lim:
            return verdict("verified", "mesh_within_limits", f"Mesh openings measure {rng}, within {limits}.", **common)
        if a_hi < lo_lim:
            return verdict("remediation_required", "mesh_too_fine",
                           f"Mesh openings measure {rng}, finer than the 1/16 inch minimum, which clogs and blocks airflow.",
                           "Use 1/16 to 1/8 inch metal mesh.", **common)
        if a_lo > hi_lim:
            return verdict("remediation_required", "mesh_too_coarse",
                           f"Mesh openings measure {rng}, larger than the 1/8 inch maximum; embers can pass.",
                           "Replace with 1/16 to 1/8 inch corrosion-resistant metal mesh or an ember-resistant vent.",
                           **common)
        # The band crosses a limit. A wide band means a better photo can settle it; a narrow
        # one means the mesh really is at the limit, which a person has to judge.
        if a_hi - a_lo > pol.get("max_band_width_mm", 0.9):
            return verdict("needs_retake", "imprecise", f"Openings measure {rng}: too uncertain to decide.",
                           "Move closer and hold steady so the mesh is sharp.", quality="poor",
                           issues=["imprecise"], **common)
        return verdict("referred", "near_limit",
                       f"Mesh openings measure {rng}, too close to the {limits} limits to decide from a photo.",
                       **common)

    # point_estimate mode: decide on the central value, ignore the band.
    if "damaged" in v.flags:
        return verdict("referred", "damaged", f"The screen may be torn or damaged (openings {rng}).", **common)
    if lo_lim <= a <= hi_lim:
        return verdict("verified", "mesh_within_limits", f"Mesh openings measure {_fmt(a)}, within {limits}.", **common)
    code = "mesh_too_fine" if a < lo_lim else "mesh_too_coarse"
    return verdict("remediation_required", code, f"Mesh openings measure {_fmt(a)}, outside {limits}.",
                   "Use 1/16 to 1/8 inch corrosion-resistant metal mesh.", **common)

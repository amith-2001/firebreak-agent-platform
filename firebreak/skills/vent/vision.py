"""Vision providers: find the vent screen and the coin, and flag what a ruler cannot see.

The model locates and judges; it does not measure. Measurement is done in code
from the pixels (measure.py), so the model's own confidence is never used.

Providers:
  claude  - Claude via the Messages API with a JSON-schema response.
  cached  - claude, memoised by (image hash, prompt hash, model) for repeatable evals.
  oracle  - ground truth from synthetic images, with jittered boxes. Offline tests only;
            every decision it produces is labelled provider=oracle.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import threading
import time
from pathlib import Path
from typing import Literal, Optional

import numpy as np
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict

from ... import config
from ...runtime import ProviderUnavailable, SkillContext

FLAGS = ["unscreened", "blocked", "damaged", "oblique", "not_a_vent", "coin_not_flat"]


class VisionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_vent: bool
    screen_box: Optional[list[float]]  # original-image pixels: x0, y0, x1, y1
    coin_box: Optional[list[float]]
    mesh_visibility: Literal["clear", "partial", "none"]
    wires_brighter: Optional[bool]
    flags: list[str]
    notes: str


def _box_schema() -> dict:
    return {"anyOf": [{"type": "null"}, {
        "type": "object", "additionalProperties": False, "required": ["x0", "y0", "x1", "y1"],
        "properties": {k: {"type": "integer"} for k in ("x0", "y0", "x1", "y1")}}]}


RESPONSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["is_vent", "screen_box", "coin_box", "mesh_visibility", "wires_brighter", "flags", "notes"],
    "properties": {
        "is_vent": {"type": "boolean"},
        "screen_box": _box_schema(),
        "coin_box": _box_schema(),
        "mesh_visibility": {"type": "string", "enum": ["clear", "partial", "none"]},
        "wires_brighter": {"anyOf": [{"type": "boolean"}, {"type": "null"}]},
        "flags": {"type": "array", "items": {"type": "string", "enum": FLAGS}},
        "notes": {"type": "string"},
    },
}


def resized_size(width: int, height: int, max_edge: int = 2576, max_tokens: int = 4784) -> tuple[int, int]:
    """The size Claude processes an image at (high-resolution tier). From the vision-coordinates guide."""
    def fits(w, h):
        return (math.ceil(w / 28) * 28 <= max_edge and math.ceil(h / 28) * 28 <= max_edge
                and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens)
    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


def image_tokens(w: int, h: int) -> int:
    rw, rh = resized_size(w, h)
    return math.ceil(rw / 28) * math.ceil(rh / 28)


def _file_sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---- oracle -------------------------------------------------------------------------------

_truth_index: dict[str, Path] | None = None
_truth_lock = threading.Lock()


def _truth_for(image_path: str) -> dict:
    global _truth_index
    p = Path(image_path)
    side = p.with_suffix(".truth.json")
    if side.exists():
        return json.loads(side.read_text())
    sha = _file_sha(image_path)
    with _truth_lock:
        if _truth_index is None:
            _truth_index = {}
            for f in config.DATASETS_DIR.glob("*/images/*.truth.json"):
                t = json.loads(f.read_text())
                _truth_index[t["image_sha"]] = f
    if sha not in _truth_index:
        raise ProviderUnavailable("oracle vision has no ground truth for this photo; "
                                  "set FIREBREAK_VISION=claude to check real photos")
    return json.loads(_truth_index[sha].read_text())


def _jitter(box, rng, frac=0.02):
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    j = rng.uniform(-frac, frac, 4)
    return [x0 + j[0] * w, y0 + j[1] * h, x1 + j[2] * w, y1 + j[3] * h]


def oracle_detect(image_path: str, ctx: SkillContext) -> VisionResult:
    t = _truth_for(image_path)
    rng = np.random.default_rng(int(t["image_sha"][:8], 16))
    flags = []
    if not t["screen"]:
        flags.append("unscreened")
    if t["blocked"]:
        flags.append("blocked")
    if t["damaged"]:
        flags.append("damaged")
    w, h = t.get("width", 1280), t.get("height", 960)
    # Estimated cost of the Claude call this stands in for: image + prompt in, JSON + thinking out.
    ctx.add_usage("oracle", image_tokens(w, h) + 1400, 700, "estimated")
    return VisionResult(
        is_vent=True,
        screen_box=_jitter(t["screen_box"], rng),
        coin_box=_jitter(t["coin_box"], rng) if t["coin_box"] else None,
        mesh_visibility="none" if not t["screen"] else ("partial" if t["blocked"] else "clear"),
        wires_brighter=t["wires_brighter"] if t["screen"] else None,
        flags=flags, notes="oracle (synthetic ground truth)")


# ---- claude -------------------------------------------------------------------------------

_client = None


def _anthropic():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(max_retries=2, timeout=90)
    return _client


def _prepare(image_path: str, ctx: SkillContext) -> tuple[list, tuple[int, int], tuple[int, int]]:
    """Message content (image, prompt) plus the original and sent image sizes."""
    img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
    W, H = img.size
    rw, rh = resized_size(W, H)
    if (rw, rh) != (W, H):
        img = img.resize((rw, rh), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    prompt = (ctx.skill.prompt_text or "").replace("{width}", str(rw)).replace("{height}", str(rh))
    return ([{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                          "data": base64.standard_b64encode(buf.getvalue()).decode()}},
             {"type": "text", "text": prompt}], (W, H), (rw, rh))


def _to_result(data: dict, original: tuple[int, int], sent: tuple[int, int]) -> VisionResult:
    (W, H), (rw, rh) = original, sent
    sx, sy = W / rw, H / rh

    def scale(b):
        if b is None:
            return None
        x0, x1 = sorted((min(max(b["x0"], 0), rw), min(max(b["x1"], 0), rw)))
        y0, y1 = sorted((min(max(b["y0"], 0), rh), min(max(b["y1"], 0), rh)))
        return [x0 * sx, y0 * sy, x1 * sx, y1 * sy]

    return VisionResult(is_vent=data["is_vent"], screen_box=scale(data["screen_box"]),
                        coin_box=scale(data["coin_box"]), mesh_visibility=data["mesh_visibility"],
                        wires_brighter=data["wires_brighter"], flags=data["flags"], notes=data["notes"][:500])


def subscription_detect(image_path: str, ctx: SkillContext) -> VisionResult:
    """The same prompt, model and schema, run by the local Claude Code under its owner's login."""
    from ... import claude_code
    spec = ctx.skill.contract.model
    content, original, sent = _prepare(image_path, ctx)
    r = claude_code.ask(content, model=spec.id, effort=spec.effort, schema=RESPONSE_SCHEMA,
                        system="You analyse photos and answer in the requested structure.")
    ctx.add_usage(r.model, r.input_tokens, r.output_tokens, "plan")
    return _to_result(r.data, original, sent)


def claude_detect(image_path: str, ctx: SkillContext) -> VisionResult:
    import anthropic

    spec = ctx.skill.contract.model
    content, original, sent = _prepare(image_path, ctx)
    content[0]["transformations"] = {"oversized_image": "error"}
    kwargs = dict(
        model=spec.id, max_tokens=spec.max_tokens,
        output_config={"effort": spec.effort, "format": {"type": "json_schema", "schema": RESPONSE_SCHEMA}},
        messages=[{"role": "user", "content": content}],
    )
    try:
        if spec.fallbacks == "default":
            resp = _anthropic().beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                                     fallbacks="default", **kwargs)
        else:
            resp = _anthropic().messages.create(**kwargs)
    except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError,
            anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        raise ProviderUnavailable(f"{type(e).__name__}: {e}") from e
    except anthropic.APIStatusError as e:
        if e.status_code >= 500 or e.status_code == 529:
            raise ProviderUnavailable(f"HTTP {e.status_code}") from e
        raise
    except TypeError as e:
        from ... import config
        if config.is_missing_credentials(e):
            raise ProviderUnavailable(config.NO_CREDENTIALS) from e
        raise
    ctx.add_usage(resp.model, resp.usage.input_tokens, resp.usage.output_tokens, "metered")
    if resp.stop_reason == "refusal":
        raise ValueError("vision model declined the request")
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), None)
    return _to_result(json.loads(text), original, sent)  # schema-constrained; a failure becomes a safe referral


# ---- cache --------------------------------------------------------------------------------

_cache_lock = threading.Lock()


def cached_detect(image_path: str, ctx: SkillContext) -> VisionResult:
    key = hashlib.sha256(f"{_file_sha(image_path)}|{ctx.skill.prompt_sha}|{ctx.skill.contract.model.id}|"
                         f"{ctx.skill.contract.model.effort}".encode()).hexdigest()
    if config.CACHE_PATH.exists():
        for line in config.CACHE_PATH.read_text().splitlines():
            rec = json.loads(line)
            if rec["key"] == key:
                ctx.add_usage(rec["model"], rec["input_tokens"], rec["output_tokens"], "metered_cached")
                return VisionResult.model_validate(rec["result"])
    before = (ctx.input_tokens, ctx.output_tokens)
    res = claude_detect(image_path, ctx)
    with _cache_lock, config.CACHE_PATH.open("a") as f:
        f.write(json.dumps({"key": key, "model": ctx.skill.contract.model.id, "at": time.time(),
                            "input_tokens": ctx.input_tokens - before[0],
                            "output_tokens": ctx.output_tokens - before[1],
                            "result": res.model_dump()}) + "\n")
    return res


def detect(image_path: str, ctx: SkillContext) -> VisionResult:
    ctx.use_tool("vision.detect_vent")
    mode = config.vision_mode()
    if ctx.skill.contract.model.provider == "none":
        mode = "oracle"
    return {"oracle": oracle_detect, "claude": claude_detect, "cached": cached_detect,
            "subscription": subscription_detect}[mode](image_path, ctx)

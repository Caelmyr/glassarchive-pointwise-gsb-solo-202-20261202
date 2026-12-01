"""Temporary protective-film removal cards (临时保护膜揭取卡).

Round ``gsb_solo_202_20`` / panel GS-202 trains on an 80x64, 0.24 mm/pixel
reflected-light original grid with four marked protective films A/B/C/D.

Optical rule supplied by the surveyor, evaluated on the workbench's linear
reflection brightness (CIE Y of the sRGB-linearised original pixels)::

    reading = bare_brightness
    for each film from the board surface outwards:
        reading = reading * film.transmission + film.scatter_base

A removal card may be signed for a film only when *every* stack order that
still explains all sampled readings inside the per-point tolerance places that
whole film at the outermost layer.  The round tool collects exactly one intact
film; C is the permanent base film and stays.

The module is deliberately framework-free for the decision core so the same
rules can be replayed by the seed/self-test script and by the Flask routes.
"""

from __future__ import annotations

import copy
import json
from itertools import permutations
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import numpy as np

from .colour import rgb_luma
from .store import MissingRecord, StaleRecord
from .values import InputError, now_iso

CARD_KIND = "glassarchive-film-removal-card"
SCHEMA_VERSION = 1
ROUND_ID = "gsb_solo_202_20"
CARD_PREFIX = "FC-202-20"
TOLERANCE = 0.006
TOOL_QUOTA = 1

# Observation slots used across the evidence lifecycle.
SLOT_BASE = "base_calibration"
SLOT_OLD = "old_cover"
SLOT_RETURN = "return_trial"
SLOT_RETURN_CONTROL = "return_control"
SLOT_NEW = "new_original"
SLOT_COMPLETION = "completion"


def canonical_spec() -> dict:
    """Immutable round-202 scenario definition supplied with the task."""
    return {
        "round": ROUND_ID,
        "title": "临时保护膜揭取卡 · GS-202-20（A/B/C/D）",
        "grid": {"width": 80, "height": 64, "mm_per_pixel": 0.24},
        "tolerance": TOLERANCE,
        "brightness": "linear reflected luminance = CIE Y of sRGB-linearised original detector RGB",
        "model": "r <- r * transmission + scatter_base for every layer from board outward",
        "films": [
            {
                "id": "A", "name": "A 膜",
                "box": [6, 9, 38, 29],  # left, top, right-exclusive, bottom-exclusive
                "transmission": 0.60, "scatter": 0.18,
                "role": "临时保护膜", "retained": False,
                "window": [7, 10, 24, 20], "window_name": "A 希望先露出的检查窗",
            },
            {
                "id": "B", "name": "B 膜",
                "box": [25, 17, 50, 40],
                "transmission": 0.50, "scatter": 0.03,
                "role": "临时保护膜", "retained": False,
                "window": [39, 19, 49, 37], "window_name": "B 希望先露出的检查窗",
            },
            {
                "id": "C", "name": "C 底膜",
                "box": [17, 21, 32, 47],
                "transmission": 0.80, "scatter": 0.15,
                "role": "必须留位的底膜", "retained": True,
                "window": None, "window_name": None,
            },
            {
                "id": "D", "name": "D 膜",
                "box": [62, 10, 69, 17],
                "transmission": 0.65, "scatter": 0.10,
                "role": "临时保护膜（单片）", "retained": False,
                "window": [62, 10, 69, 17], "window_name": "D 希望先露出的检查窗（等于膜框）",
            },
        ],
        "samples": [
            {
                "key": "AB", "x": 35, "y": 24, "bare": 0.028,
                "pair": ["A", "B"], "disputed": True,
                "name": "AB 叠位（旧盖膜图缺证，返照试核补读）",
                "observations": [
                    {"slot": SLOT_OLD, "label": "旧盖膜原照 · AB", "value": None,
                     "state": "missing", "reason": "旧盖膜图在该点缺证，原像未给出可测读数"},
                    {"slot": SLOT_RETURN, "label": "返照试核 · AB（约 0.130）", "value": 0.130,
                     "state": "read", "reason": "同一原图格对齐的下一次返照，AB 确实读到"},
                    {"slot": SLOT_RETURN_CONTROL, "label": "同一返照 · 独立罩对照 AB", "value": None,
                     "state": "masked", "reason": "同一返照的独立罩在该点挡住，对照点无原像读数"},
                ],
            },
            {
                "key": "AC", "x": 21, "y": 24, "bare": 0.148,
                "pair": ["A", "C"], "disputed": False,
                "name": "AC 叠位",
                "observations": [
                    {"slot": SLOT_OLD, "label": "旧盖膜原照 · AC（约 0.339）", "value": 0.339,
                     "state": "read"},
                ],
            },
            {
                "key": "BC", "x": 29, "y": 34, "bare": 0.033,
                "pair": ["B", "C"], "disputed": False,
                "name": "BC 叠位（兼留 C 验收点）",
                "observations": [
                    {"slot": SLOT_OLD, "label": "旧盖膜原照 · BC（约 0.118）", "value": 0.118,
                     "state": "read"},
                ],
            },
            {
                "key": "D", "x": 66, "y": 13, "bare": 0.151,
                "pair": ["D"], "disputed": False,
                "name": "单片 D 取样点",
                "observations": [
                    {"slot": SLOT_OLD, "label": "旧盖膜原照 · D（约 0.199）", "value": 0.199,
                     "state": "read"},
                ],
            },
        ],
        "completion_points": [
            {
                "key": "window_B", "x": 45, "y": 25, "bare": 0.169,
                "kind": "window", "signed_film": "B",
                "name": "B 已开窗内一点 (45,25)",
                "expectation": "该点原仅覆 B；只去掉已签 B 后，完工照读数应回到裸底约 0.169",
            },
            {
                "key": "retention_C", "x": 29, "y": 34, "bare": 0.033,
                "kind": "retention", "kept_film": "C",
                "name": "留膜验收点 · C 的 BC 叠位 (29,34)",
                "expectation": "原先 C+B 两层（旧读约 0.118）；只去掉 B 后应只剩 C，亮度约 0.1764；若读到裸底 0.033 说明 C 也被拿掉",
            },
        ],
        "policy": {
            "tool_quota_per_round": TOOL_QUOTA,
            "collected_form": "one intact original protective film (一片原状保护膜)",
            "retained_films": ["C"],
            "sign_rule": "Only a film that is wholly outermost in every compatible actual stack order may be signed.",
            "choice_rule": [
                "qualified by the all-orders outermost rule",
                "not a mandated retained base film",
                "largest valuable inspection window actually exposed",
                "then greatest resolved-dispute unlock value",
            ],
        },
    }


# --------------------------------------------------------------------------- #
# Geometry and optics
# --------------------------------------------------------------------------- #

def box_contains(box, x, y):
    left, top, right, bottom = box
    return left <= x < right and top <= y < bottom


def boxes_overlap(a, b):
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def window_area_px(film):
    window = film.get("window")
    if not window:
        return 0
    return (window[2] - window[0]) * (window[3] - window[1])


def window_mm2(film, mm_per_pixel=0.24):
    return round(window_area_px(film) * mm_per_pixel**2, 4)


def films_at(films, x, y):
    return [film["id"] for film in films if box_contains(film["box"], x, y)]


def film_by_id(spec):
    return {film["id"]: film for film in spec["films"]}


def propagate(bare, order, by_id):
    """Apply the layer recurrence from the board surface outward."""
    value = float(bare)
    steps = []
    for fid in order:
        film = by_id[fid]
        incoming = value
        value = value * float(film["transmission"]) + float(film["scatter"])
        steps.append({"film": fid, "incoming": round(incoming, 6),
                      "transmission": film["transmission"], "scatter": film["scatter"],
                      "outgoing": round(value, 6)})
    return value, steps


def _read_observations(sample, extra=None):
    observations = [dict(item) for item in sample.get("observations", [])]
    if extra:
        observations.extend(dict(item) for item in extra.get(sample["key"], []))
    return observations


def analyze_stack(spec, extra_observations=None):
    """Enumerate every global film order and keep those fitting all readings.

    ``extra_observations`` maps a sample key to additional observation dicts
    (for example a newly arrived original photo re-check).
    """
    tolerance = float(spec["tolerance"])
    films = spec["films"]
    by_id = film_by_id(spec)
    all_ids = [film["id"] for film in films]

    sample_reports = []
    for sample in spec["samples"]:
        covering = films_at(films, sample["x"], sample["y"])
        observations = _read_observations(sample, extra_observations)
        read_obs = [obs for obs in observations if obs.get("state") == "read" and obs.get("value") is not None]
        order_fits = []
        for local_order in permutations(covering):
            predicted, steps = propagate(sample["bare"], local_order, by_id)
            per_obs = []
            fits_all = True
            max_residual = 0.0
            for obs in read_obs:
                residual = abs(predicted - float(obs["value"]))
                fits = residual <= tolerance + 1e-12
                fits_all = fits_all and fits
                max_residual = max(max_residual, residual)
                per_obs.append({"slot": obs["slot"], "value": obs["value"],
                                "predicted": round(predicted, 6), "residual": round(residual, 6),
                                "within_tolerance": fits})
            order_fits.append({
                "order": list(local_order),
                "predicted": round(predicted, 6),
                "max_residual": round(max_residual, 6),
                "fits": fits_all,
                "observations": per_obs,
                "steps": steps,
            })
        compatible_local = [item["order"] for item in order_fits if item["fits"]]
        sample_reports.append({
            "key": sample["key"], "name": sample.get("name", sample["key"]),
            "x": sample["x"], "y": sample["y"], "bare": sample["bare"],
            "pair": sample.get("pair", covering), "covering": covering,
            "disputed": bool(sample.get("disputed")),
            "observations": observations,
            "order_fits": order_fits,
            "compatible_local_orders": compatible_local,
            "has_reading": bool(read_obs),
            "missing_slots": [obs["slot"] for obs in observations
                              if obs.get("state") in ("missing", "masked") or obs.get("value") is None],
        })

    # Global total orders over all four films.  Non-overlapping films (D) may
    # be inserted anywhere; pair consistency is automatic in a total order.
    global_orders = []
    for order in permutations(all_ids):
        accepted = True
        for report in sample_reports:
            covering = report["covering"]
            local = [fid for fid in order if fid in covering]
            predicted, _ = propagate(report["bare"], local, by_id)
            for obs in report["observations"]:
                if obs.get("state") == "read" and obs.get("value") is not None:
                    if abs(predicted - float(obs["value"])) > tolerance + 1e-12:
                        accepted = False
                        break
            if not accepted:
                break
        if accepted:
            global_orders.append(list(order))

    contradiction = not global_orders

    # Pair constraints agreed by every compatible global order.
    pair_constraints = []
    pair_seen = {}
    for report in sample_reports:
        pair = tuple(report["pair"])
        if len(pair) != 2 or not report["has_reading"]:
            continue
        orientations = set()
        evidence = []
        worst = 0.0
        for order in global_orders:
            pos = {fid: i for i, fid in enumerate(order)}
            inner, outer = sorted(pair, key=lambda fid: pos[fid])
            orientations.add((inner, outer))
        for fit in report["order_fits"]:
            for item in fit["observations"]:
                if item["within_tolerance"]:
                    worst = max(worst, item["residual"])
                    evidence.append({"slot": item["slot"], "residual": item["residual"]})
        key = tuple(sorted(pair))
        pair_seen[key] = {"pair": list(pair), "orientations": sorted(orientations),
                          "evidence": evidence, "max_residual": round(worst, 6),
                          "sample": report["key"]}
    for key, info in pair_seen.items():
        unanimous = len(info["orientations"]) == 1
        inner, outer = info["orientations"][0] if unanimous else (None, None)
        pair_constraints.append({
            "pair": info["pair"], "sample": info["sample"],
            "inner": inner, "outer": outer, "unanimous": unanimous,
            "max_residual": info["max_residual"], "evidence": info["evidence"],
            "orientation_count": len(info["orientations"]),
        })

    # Whole-film outermost qualification across ALL compatible orders.
    qualification = {}
    for film in films:
        fid = film["id"]
        partners = [other["id"] for other in films
                    if other["id"] != fid and boxes_overlap(film["box"], other["box"])]
        top_in = 0
        blocked_by = set()
        for order in global_orders:
            pos = {name: i for i, name in enumerate(order)}
            if all(pos[partner] < pos[fid] for partner in partners):
                top_in += 1
            else:
                blocked_by.update(partner for partner in partners if pos[partner] > pos[fid])
        qualified = bool(global_orders) and top_in == len(global_orders)
        qualification[fid] = {
            "qualified": qualified,
            "wholly_outermost_orders": top_in,
            "compatible_orders": len(global_orders),
            "overlap_partners": partners,
            "pressed_by_in_some_order": sorted(blocked_by),
            "retained_base": bool(film.get("retained")),
            "window_area_px": window_area_px(film),
            "window_area_mm2": window_mm2(film, spec["grid"]["mm_per_pixel"]),
        }

    recommended = choose_round_film(spec, qualification, pair_constraints) if not contradiction else None
    canonical_order = global_orders[0] if global_orders else None
    return {
        "tolerance": tolerance,
        "sample_reports": sample_reports,
        "global_orders": global_orders,
        "compatible_order_count": len(global_orders),
        "contradiction": contradiction,
        "pair_constraints": pair_constraints,
        "qualification": qualification,
        "recommended_film": recommended["film"] if recommended else None,
        "recommendation": recommended,
        "canonical_order": canonical_order,
    }


def choose_round_film(spec, qualification, pair_constraints):
    """Apply the surveyor's round choice between rule-qualified films."""
    candidates = []
    for film in spec["films"]:
        info = qualification[film["id"]]
        if film.get("retained") or not info["qualified"]:
            continue
        unlock = sum(1 for constraint in pair_constraints if constraint.get("outer") == film["id"])
        other_in_window = [other["id"] for other in spec["films"]
                           if other["id"] != film["id"] and film.get("window")
                           and boxes_overlap(film["window"], other["box"])]
        candidates.append({
            "film": film["id"],
            "window_area_px": info["window_area_px"],
            "window_area_mm2": info["window_area_mm2"],
            "dispute_unlocks": unlock,
            "window_other_films": other_in_window,
            "label": film["name"],
        })
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item["window_area_px"], item["dispute_unlocks"], -ord(item["film"])),
                     reverse=True)
    chosen = candidates[0]
    reasons = [
        f"{chosen['film']} 在全部 {qualification[chosen['film']]['compatible_orders']} 个相容叠序中均整片最外，满足签发硬规则",
        f"检查窗面积 {chosen['window_area_px']} px（{chosen['window_area_mm2']} mm²），为候选中最大的有价值开窗",
        f"在 {chosen['dispute_unlocks']} 对已核叠位中处于最外层，领取它同时解开争议叠链的顶部",
    ]
    return {"film": chosen["film"], "candidates": candidates, "reasons": reasons}


# --------------------------------------------------------------------------- #
# Original-pixel reading on the archived detector grid
# --------------------------------------------------------------------------- #

def linear_point_read(frame, x, y, radius=0):
    """Read linear CIE Y at a detector point, respecting the supplied support."""
    height, width = frame.shape
    col = int(x)
    row = int(y)
    if not (0 <= col < width and 0 <= row < height):
        raise InputError(f"Point ({x},{y}) is outside the {width}x{height} original grid.")
    radius = max(0, min(int(radius), 30))
    plane = rgb_luma(frame.rgb)
    r0, r1 = max(0, row - radius), min(height, row + radius + 1)
    c0, c1 = max(0, col - radius), min(width, col + radius + 1)
    rows, cols = np.ogrid[r0:r1, c0:c1]
    disk = (rows - row) ** 2 + (cols - col) ** 2 <= radius ** 2
    good = disk & frame.valid[r0:r1, c0:c1]
    valid_pixels = int(good.sum())
    centre_valid = bool(frame.valid[row, col])
    result = {
        "x": col, "y": row, "radius": radius,
        "valid_pixels": valid_pixels, "requested_pixels": int(disk.sum()),
        "centre_valid": centre_valid,
        "centre_rgb": [int(v) for v in frame.rgb[row, col].tolist()],
        "centre_linear": round(float(plane[row, col]), 6),
        "value": None, "mean": None, "blocked": True,
    }
    if valid_pixels:
        values = plane[r0:r1, c0:c1][good]
        result.update({
            "value": round(float(np.median(values)), 6),
            "mean": round(float(values.mean()), 6),
            "blocked": False,
        })
    return result


def expected_after_removal(analysis, spec, signed_film, point):
    """Expected linear reading at a check point after only the signed film is gone."""
    by_id = film_by_id(spec)
    covering = films_at(spec["films"], point["x"], point["y"])
    canonical = analysis.get("canonical_order") or [f["id"] for f in spec["films"]]
    ordered = [fid for fid in canonical if fid in covering]
    remaining = [fid for fid in ordered if fid != signed_film]
    desired, _ = propagate(point["bare"], remaining, by_id)
    original, _ = propagate(point["bare"], ordered, by_id)
    return {
        "covering": covering, "stack_inner_to_outer": ordered,
        "remaining_after_removal": remaining,
        "expected_after": round(desired, 6),
        "expected_with_signed": round(original, 6),
        "bare": float(point["bare"]),
    }


def classify_completion(card, reads):
    """Classify the two same-photo completion points.

    Returns (verdict, checks, reasons).  Verdicts: verified / returned /
    pending / mismatch.
    """
    spec = card["spec"]
    tolerance = float(spec["tolerance"])
    signed = card["decision"]["film"]
    checks = []
    blocked_points = []
    for point in spec["completion_points"]:
        read = reads[point["key"]]
        expectation = expected_after_removal(card["analysis"], spec, signed, point)
        check = {"key": point["key"], "name": point["name"], "x": point["x"], "y": point["y"],
                 "read": read, "expectation": expectation}
        if read["blocked"] or read["value"] is None:
            check["state"] = "missing_image"
            blocked_points.append(point["key"])
            checks.append(check)
            continue
        value = float(read["value"])
        residual_after = abs(value - expectation["expected_after"])
        residual_bare = abs(value - expectation["bare"])
        residual_signed = abs(value - expectation["expected_with_signed"])
        if residual_after <= tolerance + 1e-12:
            state = "as_expected"
        elif residual_bare <= tolerance + 1e-12:
            state = "bare_all_layers_gone"
        elif residual_signed <= tolerance + 1e-12:
            state = "signed_film_still_present"
        else:
            state = "mismatch"
        check.update({
            "state": state,
            "residual_after": round(residual_after, 6),
            "residual_bare": round(residual_bare, 6),
            "residual_signed_present": round(residual_signed, 6),
            "within_tolerance": residual_after <= tolerance + 1e-12,
        })
        checks.append(check)

    if blocked_points:
        return "pending", checks, [
            f"完工照在 {', '.join(blocked_points)} 点没有同一张原像的有效像素（被独立罩或支持层挡住），按缺像待核处理。"
        ]

    reasons = []
    returned_films = []
    for check in checks:
        if check["state"] == "bare_all_layers_gone":
            point = next(p for p in spec["completion_points"] if p["key"] == check["key"])
            for fid in check["expectation"]["stack_inner_to_outer"]:
                if fid != card["decision"]["film"] and film_by_id(spec)[fid].get("retained"):
                    returned_films.append(fid)
            reasons.append(
                f"{check['name']} 读到 {check['read']['value']:.3f}，贴近裸底 {check['expectation']['bare']:.3f}，"
                "说明要求留位的底膜也被拿掉。"
            )
        elif check["state"] == "signed_film_still_present":
            reasons.append(
                f"{check['name']} 读到 {check['read']['value']:.3f}，仍符合已签 {signed} 片在原位的叠层预测 "
                f"{check['expectation']['expected_with_signed']:.3f}，签发片尚未揭去。"
            )
        elif check["state"] == "mismatch":
            reasons.append(
                f"{check['name']} 读到 {check['read']['value']:.3f}，与只去 {signed} 的预期 "
                f"{check['expectation']['expected_after']:.3f} 及各备选状态均相差超过 {tolerance:g}。"
            )

    if any(check["state"] == "bare_all_layers_gone" for check in checks):
        return "returned", checks, reasons + [
            f"真读数表明除已签 {signed} 外还有膜片（{sorted(set(returned_films))}）被拿掉，本卡退回。"
        ]
    if all(check["state"] == "as_expected" for check in checks):
        window_ok = all(c["state"] == "as_expected" for c in checks if c["key"] == "window_B")
        retention_ok = all(c["state"] == "as_expected" for c in checks if c["key"] == "retention_C")
        reasons.append(f"开窗点证实 {signed} 已整片揭去并露出原玻璃；留膜点证实底膜 C 仍在且只少了 {signed}。")
        return "verified", checks, reasons if window_ok and retention_ok else reasons
    return "mismatch", checks, reasons or ["完工两点读数与已签卡的只去一片预期不能同时成立。"]


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #

class CardRepository:
    """Atomic JSON card documents under the survey data root."""

    def __init__(self, root):
        self.root = Path(root)
        self.cards_dir = self.root / "cards"
        self.cards_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, card_id):
        if not isinstance(card_id, str) or not card_id.startswith(CARD_PREFIX):
            raise MissingRecord("The film removal card does not exist.")
        return self.cards_dir / f"{card_id}.json"

    def list(self):
        cards = []
        for path in sorted(self.cards_dir.glob(f"{CARD_PREFIX}*.json")):
            try:
                cards.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        cards.sort(key=lambda card: card.get("created_at", ""), reverse=True)
        return cards

    def get(self, card_id):
        path = self.path_for(card_id)
        if not path.is_file():
            raise MissingRecord("The film removal card does not exist.")
        return json.loads(path.read_text(encoding="utf-8"))

    def find_by_seed_key(self, seed_key):
        for card in self.list():
            if card.get("seed_key") == seed_key:
                return card
        return None

    def save(self, card):
        card = copy.deepcopy(card)
        payload = json.dumps(card, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=False) + "\n"
        path = self.path_for(card["id"])
        with NamedTemporaryFile("w", dir=self.cards_dir, prefix=".card-", suffix=".tmp",
                                delete=False, encoding="utf-8") as stream:
            pending = Path(stream.name)
            stream.write(payload)
            stream.flush()
            import os
            os.fsync(stream.fileno())
        try:
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
        md_path = self.cards_dir / f"{card['id']}.md"
        md_path.write_text(render_card_markdown(card), encoding="utf-8")
        return card


def _event(card, kind, detail, actor="workbench"):
    card.setdefault("events", []).append({
        "at": now_iso(), "type": kind, "actor": actor, "detail": detail,
    })


def evidence_links(card):
    links = []
    for role, binding in card.get("evidence", {}).items():
        if not binding or not binding.get("capture_id"):
            continue
        cid = binding["capture_id"]
        links.append({
            "role": role, "label": binding.get("label", role),
            "capture_id": cid, "name": binding.get("name", ""),
            "viewer_url": f"/api/captures/{cid}/view.png?view=original",
            "supplied_url": f"/api/captures/{cid}/data/supplied",
            "workspace_id": card.get("workspace_id"),
        })
    latest_new = card.get("recheck")
    if latest_new and latest_new.get("capture_id"):
        cid = latest_new["capture_id"]
        links.append({"role": SLOT_NEW, "label": "本次新原照复核", "capture_id": cid,
                      "name": latest_new.get("capture_name", ""),
                      "viewer_url": f"/api/captures/{cid}/view.png?view=original",
                      "supplied_url": f"/api/captures/{cid}/data/supplied",
                      "workspace_id": card.get("workspace_id")})
    latest_done = card.get("completion")
    if latest_done and latest_done.get("capture_id"):
        cid = latest_done["capture_id"]
        links.append({"role": SLOT_COMPLETION, "label": "完工反射照", "capture_id": cid,
                      "name": latest_done.get("capture_name", ""),
                      "viewer_url": f"/api/captures/{cid}/view.png?view=original",
                      "supplied_url": f"/api/captures/{cid}/data/supplied",
                      "workspace_id": card.get("workspace_id")})
    return links


class FilmCardService:
    """Card lifecycle backed by the WorkspaceStore capture archive."""

    def __init__(self, store):
        self.store = store
        self.repository = CardRepository(Path(store.root) / "filmcards")

    # ---- queries --------------------------------------------------------- #
    def list_cards(self, workspace_id=None):
        cards = self.repository.list()
        if workspace_id:
            cards = [card for card in cards if card.get("workspace_id") == workspace_id]
        return [{
            "id": card["id"], "title": card["title"], "status": card["status"],
            "review_state": card.get("review_state"), "revision": card["revision"],
            "signed_film": card["decision"]["film"] if card.get("decision") else None,
            "collected_film": card["collection"]["film"] if card.get("collection") else None,
            "workspace_id": card.get("workspace_id"),
            "created_at": card["created_at"], "updated_at": card["updated_at"],
            "seed_key": card.get("seed_key"),
        } for card in cards]

    def get_card(self, card_id):
        card = self.repository.get(card_id)
        card["links"] = evidence_links(card)
        return card

    def _raw(self, card_id):
        return self.repository.get(card_id)

    def _save(self, card, expected_revision=None):
        if expected_revision is not None and int(expected_revision) != card["revision"]:
            raise StaleRecord("The card changed after this page opened. Reload before recording the decision.")
        card["revision"] = int(card["revision"]) + 1
        card["updated_at"] = now_iso()
        self.repository.save(card)
        return self.get_card(card["id"])

    # ---- creation / signing --------------------------------------------- #
    def create_card(self, *, workspace_id=None, seed_key=None, title=None, actor="workbench"):
        if workspace_id:
            self.store.find_workspace(workspace_id)
        spec = canonical_spec()
        if title:
            spec["title"] = title[:120]
        analysis = analyze_stack(spec)
        card_id = f"{CARD_PREFIX}-{uuid4().hex[:8]}"
        stamp = now_iso()
        card = {
            "schema": SCHEMA_VERSION, "kind": CARD_KIND, "id": card_id,
            "seed_key": seed_key, "workspace_id": workspace_id,
            "round": ROUND_ID, "title": spec["title"],
            "created_at": stamp, "updated_at": stamp, "revision": 1,
            "status": "draft", "review_state": "open",
            "spec": spec, "analysis": analysis,
            "decision": None, "collection": None,
            "evidence": {}, "rechecks": [], "completions": [],
            "recheck": None, "completion": None, "events": [],
        }
        _event(card, "created",
               f"按 {spec['grid']['width']}×{spec['grid']['height']} / {spec['grid']['mm_per_pixel']} mm 原图格建档；"
               f"相容叠序 {analysis['compatible_order_count']} 个；推荐 {analysis['recommended_film']}。", actor)
        self.repository.save(card)
        return self.get_card(card_id)

    def attach_evidence(self, card_id, role, capture_id, label=None):
        card = self._raw(card_id)
        handle = self.store.find_capture(capture_id, card.get("workspace_id"))
        binding = {"capture_id": handle.id, "name": handle.measurement.name,
                   "label": label or role, "at": handle.created_at,
                   "width": handle.width, "height": handle.height}
        card.setdefault("evidence", {})[role] = binding
        _event(card, "evidence_bound", f"绑定原照证据 {role} ← {handle.measurement.name} ({handle.id[:8]})")
        return self._save(card)

    def sign_card(self, card_id, film_id, reviewer="GlassArchive workbench", note="",
                  expected_revision=None, actor=None):
        card = self._raw(card_id)
        if card.get("decision"):
            raise StaleRecord(
                f"卡片 {card['id']} 已签发给 {card['decision']['film']}；本轮唯一领取片已锁定，不能改签。")
        spec = card["spec"]
        by_id = film_by_id(spec)
        if film_id not in by_id:
            raise InputError(f"未知膜片 {film_id!r}。")
        analysis = analyze_stack(spec)
        card["analysis"] = analysis
        if analysis["contradiction"]:
            card["status"] = "recheck_pending"
            card["review_state"] = "pending"
            _event(card, "sign_blocked", "整组读数互相矛盾，卡片留待核。", reviewer)
            self.repository.save(card)
            raise InputError("各取样点单独可解释但整组叠序互相矛盾，卡片必须留待核，不能签发。")
        info = analysis["qualification"][film_id]
        if by_id[film_id].get("retained"):
            raise InputError(f"{film_id} 是必须留位的底膜，不能作为本轮揭取片签发。")
        if not info["qualified"]:
            pressed = ", ".join(info["pressed_by_in_some_order"]) or "其他膜"
            raise InputError(
                f"{film_id} 并非在所有相容叠序中整片最外（在某些相容顺序中被 {pressed} 压住），不满足签发规则。")
        stamp = now_iso()
        card["decision"] = {
            "film": film_id, "film_name": by_id[film_id]["name"],
            "reviewer": (reviewer or "GlassArchive workbench")[:60],
            "note": (note or "")[:700], "signed_at": stamp,
            "rule": "all compatible orders make the whole film outermost",
            "compatible_orders": analysis["compatible_order_count"],
            "recommendation": analysis.get("recommendation"),
        }
        # The round tool allows exactly one intact film; signing records that
        # this is the one film actually collected this round.
        card["collection"] = {
            "film": film_id, "film_name": by_id[film_id]["name"],
            "collected_at": stamp, "actor": (actor or reviewer or "GlassArchive workbench")[:60],
            "tool": "single-intact-original-protective-film",
            "quota_per_round": TOOL_QUOTA, "sequence": 1, "intact": True,
            "note": "本轮揭取工具唯一实际领取的一片原状保护膜",
        }
        card["status"] = "collected"
        card["review_state"] = "issued"
        _event(card, "signed", f"签发 {film_id}（{by_id[film_id]['name']}）："
                              f"全部 {analysis['compatible_order_count']} 个相容叠序均使其整片最外。{note}",
               reviewer)
        _event(card, "collected", f"登记本轮唯一领取：{film_id} 一片原状保护膜，配额 {TOOL_QUOTA}/轮。",
               card["collection"]["actor"])
        return self._save(card, expected_revision)

    # ---- new original re-check ------------------------------------------ #
    def recheck_from_capture(self, card_id, capture_id, *, actor="reviewer", note="", radius=0):
        card = self._raw(card_id)
        if not card.get("workspace_id"):
            raise InputError("卡片尚未归入调查档，无法归档新原照。")
        handle = self.store.find_capture(capture_id, card["workspace_id"])
        frame = self.store.load_frame(handle)
        return self._run_recheck(card, handle, frame, actor=actor, note=note, radius=radius)

    def recheck_with_frame(self, card_id, frame, *, name="新原照复核", actor="reviewer", note="", radius=0):
        card = self._raw(card_id)
        if not card.get("workspace_id"):
            raise InputError("卡片尚未归入调查档，无法归档新原照。")
        handle = self.store.add_capture(card["workspace_id"], frame)
        handle = self.store.find_capture(handle.id, card["workspace_id"])
        return self._run_recheck(card, handle, frame, actor=actor, note=note, radius=radius, name=name)

    def _run_recheck(self, card, handle, frame, *, actor, note, radius, name=None):
        spec = card["spec"]
        reads = {sample["key"]: linear_point_read(frame, sample["x"], sample["y"], radius)
                 for sample in spec["samples"]}
        disputed = [sample["key"] for sample in spec["samples"] if sample.get("disputed")]
        blocked = [key for key in disputed if reads[key]["blocked"]]
        extra = {}
        for sample in spec["samples"]:
            read = reads[sample["key"]]
            if read["blocked"]:
                extra[sample["key"]] = [{
                    "slot": SLOT_NEW, "label": "本次新原照读数", "value": None, "state": "masked",
                    "capture_id": handle.id,
                    "reason": f"本次原片在 ({sample['x']},{sample['y']}) 被独立罩/支持层挡住，无有效原像像素",
                }]
            else:
                extra[sample["key"]] = [{
                    "slot": SLOT_NEW, "label": "本次新原照线性亮度", "value": read["value"],
                    "state": "read", "capture_id": handle.id,
                }]
        analysis = analyze_stack(spec, extra_observations=extra)
        attempt = {
            "id": uuid4().hex, "at": now_iso(), "actor": (actor or "reviewer")[:60],
            "note": (note or "")[:700], "capture_id": handle.id,
            "capture_name": name or handle.measurement.name,
            "radius": radius, "reads": reads, "disputed_keys": disputed,
            "blocked_disputed": blocked,
            "analysis_summary": {
                "compatible_order_count": analysis["compatible_order_count"],
                "contradiction": analysis["contradiction"],
                "pair_constraints": analysis["pair_constraints"],
                "recommended_film": analysis["recommended_film"],
                "canonical_order": analysis["canonical_order"],
            },
        }
        if blocked:
            attempt["verdict"] = "blocked"
            attempt["reasons"] = [f"此前有争议的叠位 {', '.join(blocked)} 在本次原片上仍被自己的独立罩挡住，"
                                   "本次不能读数；卡片保持待核，并可点回相关原照。"]
            card["status"] = "recheck_pending"
            card["review_state"] = "pending"
        elif analysis["contradiction"]:
            attempt["verdict"] = "conflict"
            attempt["reasons"] = [
                "本次读数与已核实的旧盖膜图/返照试核不能在同一叠序内同时成立（相容叠序为 0）；卡片保持待核。",
                "请点回旧盖膜图、返照试核与本次新原照核对坐标对齐与罩层。",
            ]
            card["status"] = "recheck_pending"
            card["review_state"] = "pending"
        else:
            attempt["verdict"] = "confirmed"
            attempt["reasons"] = [
                f"本次原片读取争议叠位 {', '.join(disputed)} 成功；带回原有约束重核后仍有 "
                f"{analysis['compatible_order_count']} 个相容叠序，交叠链 "
                f"{' < '.join(analysis['canonical_order'] or [])} 不变，签发片 {card['decision']['film'] if card.get('decision') else analysis['recommended_film']} 仍整片最外。",
            ]
            card["status"] = "recheck_confirmed"
            card["review_state"] = "confirmed"
        card["analysis"] = analysis
        card.setdefault("rechecks", []).append(attempt)
        card["recheck"] = attempt
        _event(card, "recheck_" + attempt["verdict"],
               f"新原照 {handle.measurement.name}（{handle.id[:8]}）复核：{attempt['verdict']}。"
               + ("；".join(attempt["reasons"])[:300]), actor)
        self._save(card)
        return self.get_card(card["id"])

    # ---- completion photo verification ---------------------------------- #
    def completion_from_capture(self, card_id, capture_id, *, actor="reviewer", note="", radius=0):
        card = self._raw(card_id)
        handle = self.store.find_capture(capture_id, card["workspace_id"])
        frame = self.store.load_frame(handle)
        return self._run_completion(card, handle, frame, actor=actor, note=note, radius=radius)

    def completion_with_frame(self, card_id, frame, *, name="完工反射照", actor="reviewer", note="", radius=0):
        card = self._raw(card_id)
        if not card.get("workspace_id"):
            raise InputError("卡片尚未归入调查档，无法归档完工照。")
        handle = self.store.add_capture(card["workspace_id"], frame)
        handle = self.store.find_capture(handle.id, card["workspace_id"])
        return self._run_completion(card, handle, frame, actor=actor, note=note, radius=radius, name=name)

    def _run_completion(self, card, handle, frame, *, actor, note, radius, name=None):
        if not card.get("decision") or not card.get("collection"):
            raise InputError("只有已签发并登记领取片的卡才能用同一张卡收完工反射照。")
        if card["collection"]["film"] != card["decision"]["film"]:
            raise InputError("签发记录与领取记录不一致，先核对卡片。")
        reads = {point["key"]: linear_point_read(frame, point["x"], point["y"], radius)
                 for point in card["spec"]["completion_points"]}
        verdict, checks, reasons = classify_completion(card, reads)
        attempt = {
            "id": uuid4().hex, "at": now_iso(), "actor": (actor or "reviewer")[:60],
            "note": (note or "")[:700], "capture_id": handle.id,
            "capture_name": name or handle.measurement.name,
            "radius": radius, "same_capture": True,
            "reads": reads, "checks": checks, "verdict": verdict, "reasons": reasons,
            "signed_film": card["decision"]["film"],
        }
        status_map = {
            "verified": "completed",
            "returned": "returned",
            "pending": "completion_pending",
            "mismatch": "completion_mismatch",
        }
        state_map = {"verified": "verified", "returned": "returned",
                     "pending": "pending", "mismatch": "pending"}
        card["status"] = status_map[verdict]
        card["review_state"] = state_map[verdict]
        card.setdefault("completions", []).append(attempt)
        card["completion"] = attempt
        _event(card, "completion_" + verdict,
               f"完工反射照 {handle.measurement.name}（{handle.id[:8]}）两点同像核验：{verdict}。"
               + "；".join(reasons)[:400], actor)
        self._save(card)
        return self.get_card(card["id"])


# --------------------------------------------------------------------------- #
# Chinese card document
# --------------------------------------------------------------------------- #

def _fmt(value, digits=3):
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


CARD_STATUS_LABELS = {
    "draft": "草稿（未签发）",
    "collected": "已签发 · 本轮已领取一片",
    "recheck_pending": "新原照复核待核",
    "recheck_confirmed": "新原照复核确认",
    "completion_pending": "完工照缺像待核",
    "completed": "完工核验通过",
    "returned": "退回（真读数表明另片被拿）",
    "completion_mismatch": "完工读数不符（待核）",
}
REVIEW_STATE_LABELS = {
    "open": "进行中", "issued": "已签发", "pending": "待核",
    "confirmed": "已确认", "verified": "已核验", "returned": "已退回",
}


def render_card_markdown(card):
    spec = card["spec"]
    analysis = card.get("analysis") or analyze_stack(spec)
    lines = []
    add = lines.append
    add(f"# {card['title']}")
    add("")
    add(f"- 卡编号：**{card['id']}**　轮次：`{card['round']}`　版本：r{card['revision']}")
    add(f"- 状态：**{CARD_STATUS_LABELS.get(card['status'], card['status'])}**"
        f"（复核态：{REVIEW_STATE_LABELS.get(card.get('review_state'), card.get('review_state'))}）")
    add(f"- 原图格：{spec['grid']['width']}×{spec['grid']['height']} px，{spec['grid']['mm_per_pixel']} mm/px；"
        f"逐点容许误差 ±{spec['tolerance']:g}")
    add(f"- 亮度口径：{spec['brightness']}")
    add(f"- 光学模型：{spec['model']}")
    add(f"- 建档时间：{card['created_at']}　更新：{card['updated_at']}")
    add("")

    decision = card.get("decision")
    collection = card.get("collection")
    add("## 一、本轮签发与领取")
    if decision:
        add(f"- **签发片：{decision['film']}（{decision['film_name']}）**")
        add(f"- 签发人：{decision['reviewer']}；时间：{decision['signed_at']}")
        if decision.get("note"):
            add(f"- 签发说明：{decision['note']}")
        add(f"- 签发规则核验：全部 {decision.get('compatible_orders')} 个尚相容实际叠序均使 {decision['film']} "
            "整片在最外侧；C 为始终保留的底膜。")
    else:
        add("- 尚未签发：分析结论见下，等待签发动作。")
    if collection:
        add(f"- **本轮唯一实际领取：{collection['film']} 一片原状保护膜**（{collection['collected_at']}，"
            f"领取人 {collection['actor']}）；工具配额 {collection['quota_per_round']}/轮，完整性 intact={collection['intact']}。")
    else:
        add("- 本轮尚未登记领取片（工具每轮只收一片原状保护膜）。")
    add("")

    add("## 二、膜片投影、系数与检查窗")
    add("| 膜 | 框 (L,T,R不含,B不含) | 透过 t | 散射底 s | 角色 | 期望检查窗 | 窗面积 px / mm² |")
    add("|---|---|---:|---:|---|---|---:|")
    for film in spec["films"]:
        window = "—" if not film.get("window") else "(" + ",".join(map(str, film["window"])) + ")"
        add(f"| {film['id']} | {tuple(film['box'])} | {film['transmission']:.2f} | {film['scatter']:.2f} "
            f"| {film['role']} | {window} | {window_area_px(film)} / {window_mm2(film, spec['grid']['mm_per_pixel'])} |")
    add("")

    add("## 三、取样点读数与叠序核合（容差全部计入）")
    for report in analysis["sample_reports"]:
        add(f"### {report['key']}　{report['name']}　坐标 ({report['x']},{report['y']})")
        add(f"- 覆盖膜片：{'+'.join(report['covering'])}；裸底实测线亮度 b={report['bare']:.3f}")
        for obs in report["observations"]:
            if obs.get("state") == "read":
                add(f"  - 证据 `{obs['slot']}` {obs.get('label','')}：读数 **{_fmt(obs.get('value'))}**"
                    + (f"（{obs.get('reason')}）" if obs.get("reason") else ""))
            else:
                add(f"  - 缺证 `{obs['slot']}` {obs.get('label','')}：**{obs.get('state')}** — {obs.get('reason','')}")
        add("")
        add("| 候选叠序（板→外） | 预测亮度 | 最大残差 | 容差判定 | 逐读数残差 |")
        add("|---|---:|---:|---|---|")
        for fit in report["order_fits"]:
            details = "; ".join(
                f"{item['slot']}: pred {item['predicted']:.3f} vs {item['value']:.3f} Δ{item['residual']:.4f}"
                + ("✓" if item["within_tolerance"] else "✗")
                for item in fit["observations"]) or "无有效读数（仅几何）"
            add(f"| {' < '.join(fit['order'])} | {fit['predicted']:.4f} | {fit['max_residual']:.4f} "
                f"| {'相容' if fit['fits'] else '排除'} | {details} |")
        add("")

    add("## 四、整组叠序与签发资格")
    add(f"- 尚相容的全局实际叠序（内→外，D 与其他膜不相交，插入位置不影响交叠链）："
        f"**{analysis['compatible_order_count']} 个**")
    for order in analysis["global_orders"]:
        add(f"  - `{' < '.join(order)}`")
    if analysis["contradiction"]:
        add("- **整组矛盾：没有任何叠序能同时解释全部读数 → 卡片留待核，不得签发。**")
    add("- 同一对膜在所有交叠处上下顺序一致的约束下，成对结论：")
    for constraint in analysis["pair_constraints"]:
        if constraint["unanimous"]:
            add(f"  - {constraint['pair'][0]}/{constraint['pair'][1]}（取样 {constraint['sample']}）："
                f"**{constraint['inner']} 在内、{constraint['outer']} 在外**，最大残差 {constraint['max_residual']:.4f} ≤ {spec['tolerance']:g}")
        else:
            add(f"  - {constraint['pair']}：相容顺序不唯一（{constraint['orientation_count']} 种）")
    add("")
    add("| 膜 | 所有相容顺序中整片最外？ | 最外顺序数/总数 | 交叠伙伴 | 部分顺序中被压于 | 本轮可签 |")
    add("|---|---|---:|---|---|---|")
    for fid, info in analysis["qualification"].items():
        signed_film = card.get("decision", {}).get("film") if card.get("decision") else None
        if signed_film == fid:
            sign_cell = f"✅ 本轮已签发并领取 {fid}"
        elif info["retained_base"]:
            sign_cell = "底膜 · 永久留位"
        elif info["qualified"]:
            sign_cell = "具备资格（本轮配额已用于 " + (signed_film or "?") + "）" if signed_film else "具备资格"
        else:
            sign_cell = "不具备（被压）"
        add(f"| {fid} | {'是' if info['qualified'] else '否'} | {info['wholly_outermost_orders']}/{info['compatible_orders']} "
            f"| {', '.join(info['overlap_partners']) or '无'} | {', '.join(info['pressed_by_in_some_order']) or '—'} "
            f"| {sign_cell} |")
    if analysis.get("recommendation"):
        rec = analysis["recommendation"]
        add("")
        add(f"**本轮选片：{rec['film']}。** 候选排序：" +
            "；".join(f"{item['film']}（窗 {item['window_area_px']}px/{item['window_area_mm2']}mm²，"
                      f"争议解锁 {item['dispute_unlocks']}）" for item in rec["candidates"]))
        for reason in rec["reasons"]:
            add(f"  - {reason}")
    add("")

    add("## 五、眼下可做什么 / 还欠什么实证 / 安排代价")
    brief = build_round_brief(card)
    add("**眼下有证可做（可早些开始）：**")
    for item in brief["now"]:
        add(f"- {item}")
    add("")
    add("**还欠的实证：**")
    for item in brief["owed"]:
        add(f"- {item}")
    add("")
    add("**这么安排的代价：**")
    for item in brief["cost"]:
        add(f"- {item}")
    add("")

    add("## 六、新原照复核（到达后从原读数复核入口选回本卡）")
    if card.get("rechecks"):
        for attempt in card["rechecks"]:
            add(f"- {attempt['at']} · 原照 `{attempt['capture_name']}`（{attempt['capture_id'][:8]}）· "
                f"判定 **{attempt['verdict']}**")
            for reason in attempt.get("reasons", []):
                add(f"  - {reason}")
            for key, read in attempt.get("reads", {}).items():
                point = next(p for p in spec["samples"] if p["key"] == key)
                add(f"  - {key} ({point['x']},{point['y']})："
                    + (f"线性亮度 {read['value']}" if not read["blocked"]
                       else f"缺像/罩挡（有效像素 {read['valid_pixels']}）"))
    else:
        add("- 今晚唯一一次补照（新原照）尚未到达；到达后必须读取本次原片上的争议叠位 AB (35,24)，"
            "带回原有全部约束重核顺序。若仍被其独立罩挡住，或读数与已核实旧照/返照不能同时成立，卡保持待核并链接相关原照。")
    add("")

    add("## 七、完工反射照核验（同一张完工原像支持两点）")
    if card.get("completions"):
        for attempt in card["completions"]:
            add(f"- {attempt['at']} · 完工照 `{attempt['capture_name']}`（{attempt['capture_id'][:8]}）· "
                f"判定 **{attempt['verdict']}**（两点同一张原像：{attempt.get('same_capture')}）")
            for reason in attempt.get("reasons", []):
                add(f"  - {reason}")
            for check in attempt.get("checks", []):
                read = check["read"]
                if read["blocked"]:
                    add(f"  - {check['key']} ({check['x']},{check['y']})：缺像待核")
                else:
                    exp = check["expectation"]
                    add(f"  - {check['key']} ({check['x']},{check['y']})：读到 {read['value']:.4f}；"
                        f"只去 {attempt['signed_film']} 预期 {exp['expected_after']:.4f}（残差 "
                        f"{check.get('residual_after','—')}）；状态 {check['state']}")
    else:
        add("- 揭取完成后，用本已签卡收一张完工反射照；核验开窗点 (45,25) 对裸底约 0.169（B 已去）"
            "与留 C 点 (29,34) 对只去 B 后的 C 单膜值约 0.1764。两点必须由同一张完工照原像支持；"
            "真读数表明另一片也被拿掉则退回，缺像则待核。")
    add("")

    add("## 八、相关原照与留痕")
    for link in evidence_links(card):
        add(f"- [{link['label']}] {link['name']} — 查看 `{link['viewer_url']}`；原文件 `{link['supplied_url']}`")
    add("")
    add("### 事件日志")
    for event in card.get("events", []):
        add(f"- {event['at']} `{event['type']}` {event['actor']}：{event['detail']}")
    add("")
    add("> 本卡由 GlassArchive 本地证据工作台生成；所有读数可从归档原像按同一 80×64 原图格复算。")
    return "\n".join(lines) + "\n"


def build_round_brief(card):
    spec = card["spec"]
    analysis = card.get("analysis") or analyze_stack(spec)
    signed = card["decision"]["film"] if card.get("decision") else analysis.get("recommended_film")
    film = film_by_id(spec).get(signed, {}) if signed else {}
    b_window = next(f for f in spec["films"] if f["id"] == "B")
    a_window = next(f for f in spec["films"] if f["id"] == "A")
    d_window = next(f for f in spec["films"] if f["id"] == "D")
    now = [
        f"按本卡签发并领取 **{signed}**（{film.get('name','')}）一片原状保护膜，工具本轮配额即用，不再领取第二片。",
        f"立即开放 {signed} 的检查窗 {tuple(film.get('window') or ())}："
        f"{window_area_px(film)} px ≈ {window_mm2(film, spec['grid']['mm_per_pixel'])} mm²，"
        "窗内无任何其他膜框交叠，揭去后整片露出原玻璃；窗内点 (45,25) 可先做原玻璃检查与记录。",
        "现场可在今晚补照到达前安排 B 的整片揭取（B 在全部相容叠序中均位于 A、C 之上，无别的膜压住 B 的任何一段）。",
        "既有普通原点读数、光亮比较与旧档人工复核照常使用；本卡的四条取样点已与归档原照绑定。",
    ]
    owed = [
        "今晚唯一一次新原照到达后，从原读数复核入口选回本卡与这次原片，必须读取本次原片上的争议叠位 AB (35,24)，"
        "并把 AC/BC/D 原有约束一起带回重核顺序；结果记入本卡复核区。",
        "揭取完成后收一张完工反射照，由同一张完工照原像同时支持开窗点 (45,25) 与留 C 验收点 (29,34) 的读数核验。",
        "AB 旧盖膜图本身缺证；当前 AB 顺序由返照试核 0.130（Δ=0.0016，容差 0.006）与独立罩对照共同支撑，"
        "今晚新原照是独立的再确认。",
    ]
    cost = [
        f"本轮唯一领取配额给了 B：A 的检查窗 {window_area_px(a_window)} px ≈ {window_mm2(a_window)} mm² 同样有价值，"
        "但 AB 交叠段上 B 压着 A；在 B 移除并通过完工核验前，A 不满足‘所有相容叠序整片最外’，本轮不能领取，需下一轮另开卡。",
        f"D 虽也满足整片最外（孤立无交叠），但其窗仅 {window_area_px(d_window)} px ≈ {window_mm2(d_window)} mm²，"
        "且不解锁 A/B/C 争议叠链；本轮选 B 意味着放弃先取 D 的小窗。",
        "若今晚新原照在 AB 被其独立罩挡住，或其读数与已核实旧照/返照无法同时成立，本卡将转回待核并可点回相关原照；"
        "已领取的 B 是一片已归档的原状膜，前后实证随卡保留，不能把揭取动作当作未发生。",
        "B 揭去后叠链变为 C(底) < A，A 成为 AB 段最外层；C 按要求永久留位，后续轮次才具备签 A 的前提。",
    ]
    return {"now": now, "owed": owed, "cost": cost}

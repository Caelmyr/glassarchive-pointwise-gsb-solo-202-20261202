#!/usr/bin/env python3
"""GS-202 temporary film-removal card: training image generation, canonical
seeding and branch self-tests for the GlassArchive film-card workflow.

Examples
--------
python3 scripts/film_round202.py seed --data /workspace/data
python3 scripts/film_round202.py selftest
python3 scripts/film_round202.py fixtures --out /tmp/filmwork/fixtures
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import tempfile
from io import BytesIO
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import numpy as np
from PIL import Image

from glassarchive.colour import RGB_TO_XYZ, srgb_to_linear
from glassarchive.filmcard import (
    TOLERANCE,
    FilmCardService,
    canonical_spec,
)
from glassarchive.frame import Frame, Scene
from glassarchive.store import WorkspaceStore

WIDTH, HEIGHT, MM_PER_PIXEL = 80, 64, 0.24
SOURCE_KEY = "glassarchive-film-round-202-20"
SEED_KEY = "round202-canonical"
WORKSPACE_TITLE = "保护膜揭取卡 · GS-202-20（A/B/C/D 训练档）"

# Coordinates and bare linear brightness supplied with the task.
BARE_ANCHORS = {
    (35, 24): 0.028,   # AB
    (21, 24): 0.148,   # AC
    (29, 34): 0.033,   # BC / retention C
    (66, 13): 0.151,   # D
    (45, 25): 0.169,   # B window
}
OBSERVED = {
    ("old", 21, 24): 0.339,
    ("old", 29, 34): 0.118,
    ("old", 66, 13): 0.199,
    ("return", 35, 24): 0.130,
    ("new_confirmed", 35, 24): 0.129,
    ("new_conflict", 35, 24): 0.206,
    ("complete_ok", 45, 25): 0.169,
    ("complete_ok", 29, 34): 0.1764,
    ("complete_returned", 29, 34): 0.033,
    ("complete_bstill", 45, 25): 0.1145,
    ("complete_bstill", 29, 34): 0.1182,
}
TRUE_ORDER = ["C", "A", "B", "D"]  # inner (board) -> outer


# --------------------------------------------------------------------------- #
# Image synthesis on the same 80x64 detector grid
# --------------------------------------------------------------------------- #

def _byte_for_linear(target):
    """Neutral sRGB byte whose decoded linear Y is closest to target."""
    target = float(np.clip(target, 0.0, 1.0))

    def y_of(byte):
        c = byte / 255.0
        lin = c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        return lin * float(RGB_TO_XYZ[1].sum())

    return min(range(256), key=lambda v: abs(y_of(v) - target))


def _png(rgb):
    buf = BytesIO()
    Image.fromarray(np.asarray(rgb, dtype=np.uint8), mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


def _mask_png(valid):
    arr = (np.asarray(valid, dtype=bool).astype(np.uint8) * 255)
    buf = BytesIO()
    Image.fromarray(arr, mode="L").save(buf, format="PNG")
    return buf.getvalue()


def _gray_rgb(field):
    rgb = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
    for y in range(HEIGHT):
        for x in range(WIDTH):
            rgb[y, x] = _byte_for_linear(field[y, x])
    return rgb


def _fit_anchor(rgb, x, y, target):
    byte = _byte_for_linear(target)
    rgb[y, x, :] = byte
    return byte


def _block_mask(blocked_points, radius=1):
    valid = np.ones((HEIGHT, WIDTH), dtype=bool)
    for x, y in blocked_points:
        for yy in range(max(0, y - radius), min(HEIGHT, y + radius + 1)):
            for xx in range(max(0, x - radius), min(WIDTH, x + radius + 1)):
                if (xx - x) ** 2 + (yy - y) ** 2 <= radius**2:
                    valid[yy, xx] = False
    return valid


def _bare_field():
    yy, xx = np.indices((HEIGHT, WIDTH))
    field = 0.052 + 0.00105 * xx + 0.00042 * yy + 0.011 * np.sin(xx / 9.0) * np.cos(yy / 7.0)
    for (x, y), value in BARE_ANCHORS.items():
        field[y, x] = value
    return field.astype(np.float64)


def _film_params():
    return {film["id"]: film for film in canonical_spec()["films"]}


def _render_stack(bare_field, present=None):
    """Render linear brightness through the true inner->outer stack per pixel."""
    params = _film_params()
    field = np.zeros_like(bare_field, dtype=np.float64)
    for y in range(HEIGHT):
        for x in range(WIDTH):
            value = float(bare_field[y, x])
            for fid in TRUE_ORDER:
                film = params[fid]
                left, top, right, bottom = film["box"]
                if not (left <= x < right and top <= y < bottom):
                    continue
                if present is not None and fid not in present:
                    continue
                value = value * float(film["transmission"]) + float(film["scatter"])
            field[y, x] = value
    return field


def build_bundle():
    """Return every training original/mask as PNG bytes plus metadata hints."""
    bare = _bare_field()

    base_rgb = _gray_rgb(bare)
    for (x, y), value in BARE_ANCHORS.items():
        _fit_anchor(base_rgb, x, y, value)
    base_png = _png(base_rgb)

    all_films = {"A", "B", "C", "D"}
    old_field = _render_stack(bare, all_films)
    old_rgb = _gray_rgb(old_field)
    _fit_anchor(old_rgb, 21, 24, OBSERVED[("old", 21, 24)])
    _fit_anchor(old_rgb, 29, 34, OBSERVED[("old", 29, 34)])
    _fit_anchor(old_rgb, 66, 13, OBSERVED[("old", 66, 13)])
    old_png = _png(old_rgb)
    old_mask = _mask_png(_block_mask([(35, 24)]))  # AB missing in the old covered image

    return_field = _render_stack(bare, all_films)
    return_rgb = _gray_rgb(return_field)
    _fit_anchor(return_rgb, 35, 24, OBSERVED[("return", 35, 24)])
    return_png = _png(return_rgb)
    control_mask = _mask_png(_block_mask([(35, 24)]))  # same return's independent hood

    new_confirmed_field = _render_stack(bare, all_films)
    new_confirmed_rgb = _gray_rgb(new_confirmed_field)
    _fit_anchor(new_confirmed_rgb, 35, 24, OBSERVED[("new_confirmed", 35, 24)])
    new_confirmed_png = _png(new_confirmed_rgb)

    new_blocked_png = new_confirmed_png
    new_blocked_mask = control_mask

    new_conflict_field = _render_stack(bare, all_films)
    new_conflict_rgb = _gray_rgb(new_conflict_field)
    _fit_anchor(new_conflict_rgb, 35, 24, OBSERVED[("new_conflict", 35, 24)])
    new_conflict_png = _png(new_conflict_rgb)

    complete_ok_field = _render_stack(bare, {"A", "C", "D"})  # only B removed
    complete_ok_rgb = _gray_rgb(complete_ok_field)
    _fit_anchor(complete_ok_rgb, 45, 25, OBSERVED[("complete_ok", 45, 25)])
    _fit_anchor(complete_ok_rgb, 29, 34, OBSERVED[("complete_ok", 29, 34)])
    complete_ok_png = _png(complete_ok_rgb)
    complete_missing_mask = _mask_png(_block_mask([(29, 34)]))

    complete_returned_field = _render_stack(bare, {"A", "D"})  # B and C gone
    complete_returned_rgb = _gray_rgb(complete_returned_field)
    _fit_anchor(complete_returned_rgb, 45, 25, OBSERVED[("complete_ok", 45, 25)])
    _fit_anchor(complete_returned_rgb, 29, 34, OBSERVED[("complete_returned", 29, 34)])
    complete_returned_png = _png(complete_returned_rgb)

    complete_bstill_field = _render_stack(bare, all_films)
    complete_bstill_rgb = _gray_rgb(complete_bstill_field)
    _fit_anchor(complete_bstill_rgb, 45, 25, OBSERVED[("complete_bstill", 45, 25)])
    _fit_anchor(complete_bstill_rgb, 29, 34, OBSERVED[("complete_bstill", 29, 34)])
    complete_bstill_png = _png(complete_bstill_rgb)

    return {
        "base": {"photo": base_png, "mask": None,
                 "name": "修前未盖膜同光照标定底图 · 80x64 训练原照",
                 "stage": "reference", "light": "reflected", "at": "2026-11-30T08:10:00+08:00"},
        "old": {"photo": old_png, "mask": old_mask,
                "name": "盖膜后旧原照 · 旧档（AB 缺证，罩挡）",
                "stage": "before", "light": "reflected", "at": "2026-11-30T09:05:00+08:00"},
        "return": {"photo": return_png, "mask": None,
                   "name": "下一次返照试核 · AB(35,24) 读到约0.130",
                   "stage": "before", "light": "reflected", "at": "2026-11-30T09:40:00+08:00"},
        "return_control": {"photo": return_png, "mask": control_mask,
                           "name": "同一返照＋独立罩对照 · AB(35,24) 被挡",
                           "stage": "before", "light": "reflected", "at": "2026-11-30T09:42:00+08:00"},
        "new_confirmed": {"photo": new_confirmed_png, "mask": None,
                          "name": "今晚补照（训练 fixture）· AB 复核相容",
                          "stage": "before", "light": "reflected", "at": "2026-12-01T19:30:00+08:00"},
        "new_blocked": {"photo": new_blocked_png, "mask": new_blocked_mask,
                        "name": "今晚补照（训练 fixture）· AB 仍被独立罩挡住",
                        "stage": "before", "light": "reflected", "at": "2026-12-01T19:31:00+08:00"},
        "new_conflict": {"photo": new_conflict_png, "mask": None,
                         "name": "今晚补照（训练 fixture）· AB 读数与旧证据冲突",
                         "stage": "before", "light": "reflected", "at": "2026-12-01T19:32:00+08:00"},
        "complete_ok": {"photo": complete_ok_png, "mask": None,
                        "name": "完工反射照（训练 fixture）· 只去 B",
                        "stage": "after", "light": "reflected", "at": "2026-12-02T10:00:00+08:00"},
        "complete_missing": {"photo": complete_ok_png, "mask": complete_missing_mask,
                             "name": "完工反射照（训练 fixture）· 留 C 点被罩挡",
                             "stage": "after", "light": "reflected", "at": "2026-12-02T10:05:00+08:00"},
        "complete_returned": {"photo": complete_returned_png, "mask": None,
                              "name": "完工反射照（训练 fixture）· C 也被拿掉",
                              "stage": "after", "light": "reflected", "at": "2026-12-02T10:10:00+08:00"},
        "complete_bstill": {"photo": complete_bstill_png, "mask": None,
                             "name": "完工反射照（训练 fixture）· B 仍在",
                             "stage": "after", "light": "reflected", "at": "2026-12-02T10:15:00+08:00"},
    }


def make_frame(item):
    rgb = np.asarray(Image.open(BytesIO(item["photo"])).convert("RGB"), dtype=np.uint8)
    if item["mask"] is not None:
        mask = np.asarray(Image.open(BytesIO(item["mask"])).convert("L")) >= 128
    else:
        mask = np.ones((HEIGHT, WIDTH), dtype=bool)
    scene = Scene.read({
        "name": item["name"], "captured_at": item["at"],
        "instrument": "GS-202 procedural training camera (80x64)",
        "orientation": "upright", "light_mode": item["light"], "stage": item["stage"],
        "specimen_kind": "panel-survey", "specimen_part": "panel-face",
        "mm_per_pixel": MM_PER_PIXEL,
        "notes": "Synthetic 0.24 mm/pixel training original; linear brightness rendered from the supplied film model.",
    }, synthetic=True)
    return Frame(rgb, mask, scene, item["photo"], item["mask"])


# --------------------------------------------------------------------------- #
# Canonical seed
# --------------------------------------------------------------------------- #

def ensure_workspace(store):
    for row in store.workspaces():
        if row.get("source") == SOURCE_KEY:
            return row["id"]
    workspace = store.create_demo(SOURCE_KEY, WORKSPACE_TITLE,
                                  "GlassArchive GS-202 训练档（本地）", [])
    return workspace["id"]


def seed(data_root, *, export_paths=True, verbose=True):
    data_root = Path(data_root)
    store = WorkspaceStore(str(data_root))
    service = FilmCardService(store)
    workspace_id = ensure_workspace(store)
    existing = service.repository.find_by_seed_key(SEED_KEY)
    if existing is not None:
        if verbose:
            print(json.dumps({"already_seeded": existing["id"], "data": str(data_root)},
                             ensure_ascii=False, indent=2))
        return service.get_card(existing["id"]), store, service

    bundle = build_bundle()
    captures = {}
    spot_specs = [
        ("base", [("AB 裸底 (35,24)", 35, 24), ("AC 裸底 (21,24)", 21, 24),
                  ("BC 裸底/留C (29,34)", 29, 34), ("D 裸底 (66,13)", 66, 13),
                  ("B窗裸底 (45,25)", 45, 25)]),
        ("old", [("AC 旧读 (21,24)=0.339", 21, 24), ("BC 旧读 (29,34)=0.118", 29, 34),
                 ("D 旧读 (66,13)=0.199", 66, 13), ("AB 旧档缺证 (35,24)", 35, 24)]),
        ("return", [("AB 返照试核 (35,24)=0.130", 35, 24)]),
        ("return_control", [("AB 独立罩对照 (35,24) 缺像", 35, 24)]),
    ]
    from glassarchive.colour import inspect_point
    for key, spots in spot_specs:
        frame = make_frame(bundle[key])
        handle = store.add_capture(workspace_id, frame)
        captures[key] = handle.id
        for title, x, y in spots:
            observed = inspect_point(frame, x, y, 0)
            store.add_spot(handle, title, "GS-202 round-202 training anchor", observed)
        # Verify the archived original really carries the supplied linear read.
        for title, x, y in spots:
            read = linear_read(frame, x, y)
            if verbose and read["value"] is not None:
                print(f"  pixel read {key} ({x},{y}) linear Y={read['value']:.4f} "
                      f"centre={read['centre_linear']:.4f} valid={read['valid_pixels']}")

    card = service.create_card(workspace_id=workspace_id, seed_key=SEED_KEY,
                                title="临时保护膜揭取卡 · GS-202-20（A/B/C/D）",
                                actor="seed-script")
    for role, key in [("base_calibration", "base"), ("old_cover", "old"),
                      ("return_trial", "return"), ("return_control", "return_control")]:
        service.attach_evidence(card["id"], role, captures[key],
                                label=bundle[key]["name"])
    card = service.sign_card(
        card["id"], "B",
        reviewer="GA-202 值班修复师（本轮执行）",
        note="按任务给定系数、底值与 ±0.006 容差核合四点：AC 唯一 C<A、BC 唯一 C<B、AB 返照唯一 A<B、D 单膜自洽；"
             "相容全局叠序仅 D 插入位置不同，交叠链 C<A<B 唯一，B 在所有相容顺序中整片最外，且 B 检查窗 180px 最大。"
             "本轮工具只收 B 一片原状保护膜，C 留位。",
    )

    if export_paths:
        repo = REPO
        md_path = repo / "film-card-GS202-20.md"
        md_path.write_text(card.get("markdown") or (repo / "data" / "filmcards" / "cards" /
                                                    f"{card['id']}.md").read_text(encoding="utf-8"),
                           encoding="utf-8")
        json_path = repo / "film-card-GS202-20.json"
        json_path.write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
        if verbose:
            print(f"exported {md_path}")
            print(f"exported {json_path}")
    if verbose:
        print(json.dumps({"card": card["id"], "status": card["status"],
                          "signed": card["decision"]["film"], "collected": card["collection"]["film"],
                          "workspace": workspace_id, "captures": captures,
                          "compatible_orders": card["analysis"]["compatible_order_count"],
                          "recommended": card["analysis"]["recommended_film"]},
                         ensure_ascii=False, indent=2))
    return card, store, service


def linear_read(frame, x, y):
    from glassarchive.filmcard import linear_point_read
    return linear_point_read(frame, x, y, 0)


# --------------------------------------------------------------------------- #
# Branch self-tests on an isolated data root
# --------------------------------------------------------------------------- #

def selftest():
    tmp = Path(tempfile.mkdtemp(prefix="glassarchive-fc-selftest-", dir="/tmp/filmwork"))
    tmp.mkdir(parents=True, exist_ok=True)
    store = WorkspaceStore(str(tmp / "data"))
    service = FilmCardService(store)
    workspace_id = ensure_workspace(store)
    bundle = build_bundle()
    failures = []

    def check(name, condition, detail=""):
        print(("PASS" if condition else "FAIL") + f" · {name}" + (f" — {detail}" if detail else ""))
        if not condition:
            failures.append(name)

    def signed_card(film="B"):
        card = service.create_card(workspace_id=workspace_id, seed_key=None)
        return service.sign_card(card["id"], film, reviewer="selftest", note="branch test")

    # 1. Canonical decision math on the seeded spec.
    spec = canonical_spec()
    from glassarchive.filmcard import analyze_stack
    analysis = analyze_stack(spec)
    check("unique overlap chain C<A<B",
          all(c["unanimous"] and c["inner"] == {"AB": "A", "AC": "C", "BC": "C"}.get(c["sample"], c["inner"])
              and c["outer"] == {"AB": "B", "AC": "A", "BC": "B"}[c["sample"]]
              for c in analysis["pair_constraints"]),
          json.dumps(analysis["pair_constraints"], ensure_ascii=False))
    check("four compatible orders (D insertion only)", analysis["compatible_order_count"] == 4,
          str(analysis["global_orders"]))
    check("B qualified", analysis["qualification"]["B"]["qualified"])
    check("D qualified (isolated)", analysis["qualification"]["D"]["qualified"])
    check("A not qualified (pressed by B)", not analysis["qualification"]["A"]["qualified"])
    check("C not qualified + retained", not analysis["qualification"]["C"]["qualified"]
          and analysis["qualification"]["C"]["retained_base"])
    check("recommendation B", analysis["recommended_film"] == "B")

    # 2. Signing guardrails.
    try:
        signed_card("A")
        check("sign A rejected while B above", False)
    except Exception as exc:  # noqa: BLE001
        check("sign A rejected while B above", "不满足签发规则" in str(exc), str(exc)[:120])
    try:
        signed_card("C")
        check("sign C rejected as retained base", False)
    except Exception as exc:  # noqa: BLE001
        check("sign C rejected as retained base", "底膜" in str(exc), str(exc)[:120])

    card = signed_card("B")
    cid = card["id"]
    check("card collected B", card["status"] == "collected" and card["collection"]["film"] == "B")
    try:
        service.sign_card(cid, "D", reviewer="selftest")
        check("second sign / second collection locked", False)
    except Exception as exc:  # noqa: BLE001
        check("second sign / second collection locked", "已签发" in str(exc), str(exc)[:120])
    reopened = service.get_card(cid)
    check("reopen preserves collected film and events",
          reopened["collection"]["film"] == "B" and len(reopened["events"]) >= 2)

    # 3. New original recheck branches.
    for key, verdict in [("new_confirmed", "confirmed"), ("new_blocked", "blocked"),
                         ("new_conflict", "conflict")]:
        branch = signed_card("B")
        frame = make_frame(bundle[key])
        result = service.recheck_with_frame(branch["id"], frame, name=bundle[key]["name"],
                                           actor="selftest")
        attempt = result["recheck"]
        check(f"recheck {key} -> {verdict}", attempt["verdict"] == verdict,
              f"status={result['status']} reasons={attempt.get('reasons')}")
        if verdict == "blocked":
            check(f"{key} keeps card pending", result["review_state"] == "pending")
            check(f"{key} AB read blocked", attempt["reads"]["AB"]["blocked"])
        if verdict == "conflict":
            check(f"{key} analysis contradiction", result["analysis"]["contradiction"])
            check(f"{key} keeps card pending", result["review_state"] == "pending")
        if verdict == "confirmed":
            ab = attempt["reads"]["AB"]["value"]
            check(f"{key} AB pixel read near 0.129", abs(ab - 0.129) <= TOLERANCE + 0.004, f"read={ab}")
            check(f"{key} chain unchanged",
                  result["analysis"]["pair_constraints"][0]["outer"] in ("B", "A")
                  and any(c["sample"] == "AB" and c["outer"] == "B" for c in result["analysis"]["pair_constraints"]))

    # 4. Completion verification branches, each on its own signed card.
    for key, verdict, status in [
        ("complete_ok", "verified", "completed"),
        ("complete_missing", "pending", "completion_pending"),
        ("complete_returned", "returned", "returned"),
        ("complete_bstill", "mismatch", "completion_mismatch"),
    ]:
        branch = signed_card("B")
        frame = make_frame(bundle[key])
        result = service.completion_with_frame(branch["id"], frame, name=bundle[key]["name"],
                                               actor="selftest")
        attempt = result["completion"]
        check(f"completion {key} -> {verdict}", attempt["verdict"] == verdict,
              f"status={result['status']} reasons={attempt.get('reasons')}")
        check(f"completion {key} status={status}", result["status"] == status)
        if key == "complete_ok":
            w = next(c for c in attempt["checks"] if c["key"] == "window_B")
            r = next(c for c in attempt["checks"] if c["key"] == "retention_C")
            check("window point reads ~0.169 and as_expected",
                  abs(w["read"]["value"] - 0.169) <= TOLERANCE + 0.004 and w["state"] == "as_expected",
                  f"read={w['read']['value']}")
            check("retention point reads ~0.1764 and as_expected (C kept)",
                  abs(r["read"]["value"] - 0.1764) <= TOLERANCE + 0.004 and r["state"] == "as_expected",
                  f"read={r['read']['value']}")
        if key == "complete_returned":
            r = next(c for c in attempt["checks"] if c["key"] == "retention_C")
            check("returned detects C bare reading", r["state"] == "bare_all_layers_gone",
                  f"read={r['read']['value']}")
        if key == "complete_missing":
            r = next(c for c in attempt["checks"] if c["key"] == "retention_C")
            check("missing completion point flagged missing_image", r["state"] == "missing_image")

    # 5. Markdown card renders and contains the decision.
    md = service.repository.cards_dir.parent.joinpath("cards")
    card_md = (md / f"{cid}.md").read_text(encoding="utf-8")
    check("markdown card records B collection", "**本轮唯一实际领取：B" in card_md and "FC-202-20" in card_md)

    print(f"\n{len(failures)} failure(s); temp data at {tmp}")
    return 1 if failures else 0


def fixtures(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bundle = build_bundle()
    for key, item in bundle.items():
        (out / f"{key}.png").write_bytes(item["photo"])
        if item["mask"] is not None:
            (out / f"{key}.mask.png").write_bytes(item["mask"])
    print(f"wrote {len(bundle)} fixture image sets to {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_seed = sub.add_parser("seed")
    p_seed.add_argument("--data", default=str(REPO / "data"))
    p_seed.add_argument("--no-export", action="store_true")
    sub.add_parser("selftest")
    p_fix = sub.add_parser("fixtures")
    p_fix.add_argument("--out", default="/tmp/filmwork/fixtures")
    args = parser.parse_args()
    if args.command == "seed":
        seed(args.data, export_paths=not args.no_export)
    elif args.command == "selftest":
        raise SystemExit(selftest())
    elif args.command == "fixtures":
        fixtures(args.out)


if __name__ == "__main__":
    main()

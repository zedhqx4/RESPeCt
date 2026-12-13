#!/usr/bin/env python3
"""Reuse only already-written V2 atlas PNGs on unresolved polygons."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Optional

import pc_stage_shared as shared


MARKER = re.compile(r"^# RESPECT_POLYGON (\d+) (\d+) (\d+)$")
BPP = {0: 4, 1: 8, 2: 16}
PPW = {0: 4, 1: 2, 2: 1}
CLUT_WIDTH = {0: 16, 1: 256}


def uv_word_bounds(poly, page_x: int, page_y: int, depth: int):
    ppw = PPW.get(depth)
    if ppw is None or not poly.uvs:
        return None
    if any(not (0 <= u <= 255 and 0 <= v <= 255) for u, v in poly.uvs):
        return None
    xy = [(page_x + u // ppw, page_y + v) for u, v in poly.uvs]
    return (
        min(x for x, _ in xy), max(x for x, _ in xy),
        min(y for _, y in xy), max(y for _, y in xy),
    )


def is_v2_page(path: Path) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False
    return (
        len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n"
        and int.from_bytes(data[16:20], "big") == 256
        and int.from_bytes(data[20:24], "big") == 256
    )


def register_room_atlases(runtime: dict, stage: str, room: str,
                          output_root: Path, registry: list[dict]) -> list[dict]:
    """Register resolved V2 PNGs only. Placeholder pages are never donors."""
    pool = runtime["texture_pool"]
    session = runtime["pool_session"]
    audit = runtime["pool_audit"]
    models = {model.filename: model for model in runtime["models"]}
    resources = {item.resource_id: item for item in pool.resources}
    sources = {item.filename: item for item in session.texture_sources()}
    known = {item["atlas_id"] for item in registry}
    room_root = output_root / f"STAGE{stage}" / room
    added = []

    for record in audit.get("polygons", []):
        if record.get("status") != "resolved":
            continue
        resource = resources.get(record.get("selected_resource_id"))
        model = models.get(record.get("model"))
        gi, pi = record.get("group_index"), record.get("polygon_index")
        if resource is None or model is None or not isinstance(gi, int) or not isinstance(pi, int):
            continue
        if not (0 <= gi < len(model.polygons_by_group)):
            continue
        polygons = model.polygons_by_group[gi][1]
        if not (0 <= pi < len(polygons)):
            continue

        poly = polygons[pi]
        source = sources.get(poly.material_owner)
        mi = poly.material_index
        if source is None or not isinstance(mi, int) or not (0 <= mi < len(source.images)):
            continue
        entry = source.images[mi]
        px, py, depth = shared.decode_tpage(poly.tpage)
        if (
            (entry.x, entry.y) != (px, py)
            or entry.bpp != BPP.get(depth)
            or (entry.width, entry.h) != (256, 256)
        ):
            continue

        suffix = f"_pal_{poly.palette_row:02d}" if poly.palette_row else ""
        png = room_root / "textures" / Path(poly.material_owner).stem / f"tex_{entry.index:02d}{suffix}.png"
        if not is_v2_page(png):
            continue
        digest = hashlib.sha256(png.read_bytes()).hexdigest()
        relative = png.relative_to(output_root).as_posix()
        atlas_id = hashlib.sha256(
            f"{stage}/{room}/{relative}|{digest}".encode()
        ).hexdigest()[:16]
        if atlas_id in known:
            continue

        item = {
            "atlas_id": atlas_id,
            "stage": stage,
            "room": room,
            "source_model": record["model"],
            "source_group_index": gi,
            "source_polygon_index": pi,
            "resource_id": resource.resource_id,
            "resource_path": resource.relative_path,
            "image_path": png,
            "image_path_relative": relative,
            "image_hash": digest,
            "page_x": entry.x,
            "page_y": entry.y,
            "depth": depth,
            "bpp": entry.bpp,
            "palette_x": entry.clut_x if entry.has_clut else 0,
            "palette_y": entry.clut_y if entry.has_clut else 0,
            "palette_width": entry.clut_w if entry.has_clut else 0,
            "_resource": resource,
        }
        registry.append(item)
        added.append(item)
        known.add(atlas_id)
    return added


def write_registry(output_root: Path, stage: str, registry: list[dict]) -> Path:
    stage_root = output_root / f"STAGE{stage}"
    stage_root.mkdir(parents=True, exist_ok=True)
    path = stage_root / "atlas_registry.json"
    visible = [
        {k: v for k, v in item.items() if k not in ("_resource", "image_path")}
        for item in registry
    ]
    path.write_text(json.dumps({
        "schema_version": 1,
        "stage": stage,
        "policy": "append-only inventory; registered V2 atlas PNGs are read-only",
        "atlas_count": len(visible),
        "atlases": visible,
    }, indent=2), encoding="utf-8")
    return path


def choose_atlas(stage: str, poly, registry: list[dict]) -> dict:
    """Test all page/depth-compatible atlas CLUTs, preferring exact then sensible alternates."""
    px, py, depth = shared.decode_tpage(poly.tpage)
    expected_bpp = BPP.get(depth)
    clut_width = CLUT_WIDTH.get(depth, 0)
    cx, cy = shared.decode_clut_xy(poly.clut)
    bounds = uv_word_bounds(poly, px, py, depth)
    if expected_bpp is None or bounds is None:
        return {"status": "unresolved", "reason": "unsupported_depth_or_invalid_uvs", "attempts": []}

    min_x, max_x, min_y, max_y = bounds
    candidates = []
    attempts = []
    for item in registry:
        if (
            item.get("stage") != stage
            or item.get("page_x") != px
            or item.get("page_y") != py
            or item.get("depth") != depth
            or item.get("bpp") != expected_bpp
            or item.get("palette_width") != clut_width
        ):
            continue
        png = Path(item["image_path"])
        if not is_v2_page(png):
            attempts.append({"atlas_id": item["atlas_id"], "status": "missing_or_invalid_png"})
            continue
        resource = item.get("_resource")
        if resource is None:
            attempts.append({"atlas_id": item["atlas_id"], "status": "missing_source_metadata"})
            continue
        covers, coverage = resource.can_supply_pixels(
            px, py, depth, min_x, max_x, min_y, max_y
        )
        if not covers:
            attempts.append({
                "atlas_id": item["atlas_id"],
                "status": "pixel_region_not_covered",
                "coverage": coverage,
            })
            continue
        digest = hashlib.sha256(png.read_bytes()).hexdigest()
        if digest != item.get("image_hash"):
            attempts.append({"atlas_id": item["atlas_id"], "status": "atlas_file_changed"})
            continue

        if clut_width == 0 or (
            item.get("palette_x") == cx and item.get("palette_y") == cy
        ):
            tier = 0
        elif item.get("palette_x") == cx:
            tier = 1
        else:
            tier = 2
        candidates.append((tier, item, digest))
        attempts.append({
            "atlas_id": item["atlas_id"],
            "room": item.get("room"),
            "clut": [item.get("palette_x", 0), item.get("palette_y", 0)],
            "clut_tier": tier,
            "fingerprint": digest,
            "status": "compatible",
            "coverage": coverage,
        })

    if not candidates:
        return {
            "status": "unresolved",
            "reason": "no_written_atlas_covers_uv_bounds_with_compatible_depth_and_clut",
            "attempts": attempts,
        }

    # Exact CLUT wins when present. Otherwise examine same-column candidates,
    # then every other CLUT with the same palette width.
    preferred = (
        [item for item in candidates if item[0] == 0]
        or [item for item in candidates if item[0] == 1]
        or [item for item in candidates if item[0] == 2]
    )
    fingerprints = {}
    for _tier, item, digest in preferred:
        fingerprints.setdefault(digest, []).append(item)
    if len(fingerprints) != 1:
        return {
            "status": "unresolved",
            "reason": "ambiguous_existing_atlas_clut_candidates",
            "attempts": attempts,
        }
    digest, matches = next(iter(fingerprints.items()))
    selected = sorted(matches, key=lambda x: (x.get("room", ""), x["atlas_id"]))[0]
    return {
        "status": "resolved",
        "candidate": selected,
        "fingerprint": digest,
        "attempts": attempts,
        "reason": None,
    }


def copy_png_once(source: Path, destination: Path) -> bool:
    """Create one immutable copy; never overwrite different existing bytes."""
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise FileExistsError(f"Refusing to overwrite atlas copy: {destination}")
        return False
    try:
        with destination.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise
        return False
    return True


def patch_obj_materials(obj_path: Path,
                        replacements: dict[tuple[int, int, int], str]) -> int:
    """Insert per-polygon usemtl switches; v, vt and f records remain byte-identical."""
    lines = obj_path.read_text(encoding="utf-8").splitlines()
    marked = set()
    for line in lines:
        match = MARKER.match(line)
        if match:
            marked.add(tuple(int(x) for x in match.groups()))
    missing = set(replacements) - marked
    if missing:
        raise ValueError(f"OBJ lacks recovery markers: {sorted(missing)}")

    output = []
    base_material: Optional[str] = None
    active = False
    patched = 0

    def restore():
        nonlocal active
        if active and base_material:
            output.append(f"usemtl {base_material}")
        active = False

    for line in lines:
        match = MARKER.match(line)
        if match:
            restore()
            output.append(line)
            key = tuple(int(x) for x in match.groups())
            if key in replacements:
                if not base_material:
                    raise ValueError("Recovery marker has no base usemtl")
                output.append(f"usemtl {replacements[key]}")
                active = True
                patched += 1
        elif line.startswith("usemtl "):
            restore()
            output.append(line)
            base_material = line.split(None, 1)[1]
        elif line.startswith(("o ", "g ")):
            restore()
            output.append(line)
        else:
            output.append(line)

    restore()
    if patched != len(replacements):
        raise ValueError(f"Patched {patched} polygons, expected {len(replacements)}")
    temporary = obj_path.with_name(obj_path.name + ".tmp")
    temporary.write_text("\n".join(output) + ("\n" if lines else ""), encoding="utf-8")
    temporary.replace(obj_path)
    return patched


def append_mtl_materials(mtl_path: Path, materials: dict[str, str]) -> int:
    existing = mtl_path.read_text(encoding="utf-8") if mtl_path.exists() else ""
    additions = []
    count = 0
    for name, texture in sorted(materials.items()):
        if re.search(rf"(?m)^newmtl {re.escape(name)}$", existing):
            continue
        rel = texture.replace("\\", "/")
        additions.extend([
            f"newmtl {name}", "Ka 1.0 1.0 1.0", "Kd 1.0 1.0 1.0",
            "Ks 0.0 0.0 0.0", "d 1.0",
            f"map_Kd ../{rel}", f"map_d -imfchan a ../{rel}", "",
        ])
        count += 1
    if additions:
        with mtl_path.open("a", encoding="utf-8") as stream:
            stream.write("\n" + "\n".join(additions))
    return count


def recover_pending_room(state: dict, registry: list[dict], output_root: Path) -> dict:
    """Apply matches to pending polygons only; never call the room exporter."""
    runtime = state["runtime"]
    models = runtime["models"]
    manifest = state["manifest"]
    room, stage = state["room"], state["stage"]
    room_root = output_root / f"STAGE{stage}" / room
    model_indices = {model.filename: i for i, model in enumerate(models)}
    replacements = {}
    materials = {}
    remaining = []
    recovered = []
    attempts_count = 0
    ambiguous_count = 0
    copied_ids = set(state.get("copied_atlas_ids", []))
    before = len(state["pending_polygons"])

    for record in state["pending_polygons"]:
        mi = model_indices.get(record.get("model"))
        gi, pi = record.get("group_index"), record.get("polygon_index")
        if (
            mi is None or not isinstance(gi, int) or not isinstance(pi, int)
            or not (0 <= gi < len(models[mi].polygons_by_group))
        ):
            remaining.append(record)
            continue
        polygons = models[mi].polygons_by_group[gi][1]
        if not (0 <= pi < len(polygons)):
            remaining.append(record)
            continue

        poly = polygons[pi]
        selected = choose_atlas(stage, poly, registry)
        attempts_count += len(selected.get("attempts", []))
        if selected["status"] != "resolved":
            if selected.get("reason") == "ambiguous_existing_atlas_clut_candidates":
                ambiguous_count += 1
            pending = dict(record)
            pending["atlas_reuse_last_attempt"] = {
                "status": selected["status"],
                "reason": selected.get("reason"),
                "candidate_count": len(selected.get("attempts", [])),
                "candidates": selected.get("attempts", []),
            }
            remaining.append(pending)
            continue

        candidate = selected["candidate"]
        atlas_id = candidate["atlas_id"]
        material_name = f"PCV3_ATLAS_{atlas_id}"
        texture_rel = f"textures/RECOVERED_ATLASES/{atlas_id}.png"
        copied = copy_png_once(
            Path(candidate["image_path"]),
            room_root / texture_rel,
        )
        if copied:
            copied_ids.add(atlas_id)
        replacements[(mi, gi, pi)] = material_name
        materials[material_name] = texture_rel

        poly.material_owner = material_name
        poly.material_index = 0
        poly.palette_row = 0
        poly.texture_resolution_error = None
        poly.texture_resolution_scope = "reused_previously_written_v2_atlas"
        recovered.append({
            "model": record.get("model"),
            "group_index": gi,
            "group_kind": record.get("group_kind"),
            "polygon_index": pi,
            "atlas_id": atlas_id,
            "source_room": candidate["room"],
            "source_atlas": candidate["image_path_relative"],
            "source_clut": [candidate.get("palette_x", 0), candidate.get("palette_y", 0)],
            "target_clut": list(shared.decode_clut_xy(poly.clut)),
            "tested_atlas_clut_variants": len(selected.get("attempts", [])),
            "fingerprint": selected["fingerprint"],
            "copied_new_png": copied,
        })

    if replacements:
        append_mtl_materials(room_root / manifest["files"]["mtl"], materials)
        patch_obj_materials(room_root / manifest["files"]["textured_obj"], replacements)

    state["pending_polygons"] = remaining
    state["copied_atlas_ids"] = sorted(copied_ids)
    state.setdefault("recovered_polygons", []).extend(recovered)
    events = state.setdefault("atlas_reuse_events", [])
    events.append({
        "atlas_registry_count": len(registry),
        "pending_before": before,
        "pending_after": len(remaining),
        "recovered_count": len(recovered),
        "candidate_clut_tests": attempts_count,
        "ambiguous_polygon_count": ambiguous_count,
    })
    textures = manifest.setdefault("textures", {})
    textures["pending_polygons"] = remaining
    textures["unresolved_polygon_count"] = len(remaining)
    textures["reused_existing_atlas_polygon_count"] = len(state["recovered_polygons"])
    manifest["atlas_reuse"] = {
        "policy": "copy existing V2 atlas PNGs for pending polygons only",
        "recovered_polygons": state["recovered_polygons"],
        "events": events,
    }
    state["manifest"] = manifest
    return {
        "pending_before": before,
        "pending_after": len(remaining),
        "recovered": recovered,
        "candidate_clut_tests": attempts_count,
        "ambiguous_polygon_count": ambiguous_count,
        "new_png_copies": sum(1 for item in recovered if item["copied_new_png"]),
    }

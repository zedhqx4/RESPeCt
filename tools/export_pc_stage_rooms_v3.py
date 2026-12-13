#!/usr/bin/env python3
"""PC V3: run the exact V2 room exporter first, then recover unresolved polygons only."""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Optional

import export_pc_stage_rooms_v2 as v2
import pc_stage_shared as shared
from pc_texture_catalog_v3 import TextureCatalog, materialize_v2_texture, material_name

STAGE_RE = re.compile(r"STAGE([0-9A-F]{2})", re.IGNORECASE)


def export_v2_with_capture(input_root: Path, stage_dir: Path, room_dir: Path,
                           output_root: Path, rotation_x: int,
                           face_direction: str) -> tuple[dict, dict]:
    """Call the original V2 room function and intercept only its in-memory inputs.

    The original shared.export_room remains responsible for all first-pass OBJ,
    MTL, loose PNG and reconstructed VRAM-page output. No V2 naming or resolver
    is copied or reimplemented here.
    """
    captured: dict = {}
    original = v2.shared.export_room

    def capture_export_room(room, stage, models, target_root,
                            rotation=180, direction="inward", texture_sources=None):
        manifest = original(
            room, stage, models, target_root, rotation, direction, texture_sources
        )
        captured["models"] = models
        captured["texture_sources"] = list(texture_sources or [])
        return manifest

    v2.shared.export_room = capture_export_room
    try:
        manifest = v2.export_pc_room(
            input_root, stage_dir, room_dir, output_root,
            rotation_x=rotation_x, face_direction=face_direction,
        )
    finally:
        v2.shared.export_room = original
    if "models" not in captured:
        raise RuntimeError(
            f"{stage_dir.name}/{room_dir.name}: V2 did not reach its export_room call"
        )
    return manifest, captured


def build_owner_maps(input_root: Path, room_dir: Path,
                     manifest: dict) -> tuple[dict[str, str], dict[str, str]]:
    owner_to_file = {}
    for path in v2.room_candidates(room_dir):
        relative = path.relative_to(input_root).as_posix()
        owner_to_file[v2.source_key(path, input_root)] = relative
    archive_by_file = {
        item["file"]: item["copied_to"]
        for item in manifest.get("source_files_archived", [])
    }
    return owner_to_file, archive_by_file


def build_polygon_export_sequence(models: list) -> list[dict]:
    """Recreate only V2's material-bucket face order for safe OBJ patching."""
    sequence = []
    for model_index, model in enumerate(models):
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            by_material: OrderedDict[tuple, list[int]] = OrderedDict()
            for polygon_index, poly in enumerate(polygons):
                owner = poly.material_owner or model.filename
                material_index = poly.material_index if poly.material_index is not None else -1
                is_textured = getattr(poly, "textured", True)
                if material_index >= 0:
                    key = (owner, material_index, poly.palette_row, 0, 0, True)
                elif is_textured:
                    key = (owner, -1, poly.palette_row, poly.clut, poly.tpage, True)
                else:
                    key = (owner, -1, 0, 0, 0, False)
                by_material.setdefault(key, []).append(polygon_index)
            for polygon_indices in by_material.values():
                for polygon_index in polygon_indices:
                    poly = polygons[polygon_index]
                    sequence.append({
                        "key": (model_index, group_index, polygon_index),
                        "model": model_index,
                        "group": group_index,
                        "polygon": polygon_index,
                        "face_count": 2 if len(poly.vertex_indices) == 4 else 1,
                    })
    return sequence


def patch_textured_obj(obj_path: Path, models: list, sequence: list[dict],
                       recoveries: dict[tuple[int, int, int], dict],
                       face_direction: str) -> int:
    """Append recovered faces without changing any successful V2 face records.

    Original unresolved diagnostic faces are removed from their original slots;
    the recovered textured equivalents are appended after all V2 vertices/UVs.
    Existing V2 `v`, `vt`, `f`, `usemtl` and group records for successful
    polygons remain byte-for-byte unchanged.
    """
    if not recoveries:
        return 0
    lines = obj_path.read_text(encoding="utf-8").splitlines()
    face_line_indices = [i for i, line in enumerate(lines) if line.startswith("f ")]
    expected_faces = sum(item["face_count"] for item in sequence)
    if len(face_line_indices) != expected_faces:
        raise ValueError(
            f"OBJ face count changed before V3 recovery: {len(face_line_indices)} != {expected_faces}"
        )

    by_first_face: dict[int, dict] = {}
    original_lines_to_remove: set[int] = set()
    cursor = 0
    for item in sequence:
        indices = face_line_indices[cursor:cursor + item["face_count"]]
        cursor += item["face_count"]
        item["face_lines"] = indices
        if item["key"] in recoveries:
            if len(indices) != item["face_count"]:
                raise ValueError("Recovered polygon has an incomplete V2 face sequence")
            by_first_face[indices[0]] = item
            original_lines_to_remove.update(indices)

    if len(by_first_face) != len(recoveries):
        raise ValueError(
            f"OBJ sequence contains {len(by_first_face)} recovered polygons; expected {len(recoveries)}"
        )

    vt_count = sum(1 for line in lines if line.startswith("vt "))
    model_vertex_bases = []
    vertex_base = 0
    for model in models:
        model_vertex_bases.append(vertex_base)
        vertex_base += len(model.vertices)

    output = [line for index, line in enumerate(lines)
              if index not in original_lines_to_remove]
    next_vt = vt_count + 1
    additions = []
    for item in sequence:
        recovery = recoveries.get(item["key"])
        if recovery is None:
            continue
        model = models[item["model"]]
        poly = model.polygons_by_group[item["group"]][1][item["polygon"]]
        normalized_uvs = recovery["normalized_uvs"]
        if len(normalized_uvs) != len(poly.vertex_indices):
            raise ValueError(
                f"Recovered UV count mismatch for {model.filename} polygon {item['polygon']}"
            )
        vt_indices = list(range(next_vt, next_vt + len(normalized_uvs)))
        next_vt += len(normalized_uvs)
        for u, v in normalized_uvs:
            additions.append(f"vt {u:.8f} {v:.8f}")

        tri_specs = (
            shared.quad_triangles(poly, face_direction == "inward")
            if len(poly.vertex_indices) == 4
            else [shared.triangle_face(poly, face_direction == "inward")]
        )
        base = model_vertex_bases[item["model"]]
        additions.extend([
            f"g V3_RECOVERED_{item['model']}_{item['group']}_{item['polygon']}",
            f"usemtl {recovery['material_name']}",
        ])
        for vertex_indices, corner_indices in tri_specs:
            v_tokens = [str(base + index + 1) for index in vertex_indices]
            vt_tokens = [str(vt_indices[index]) for index in corner_indices]
            additions.append("f " + " ".join(
                f"{vertex}/{texcoord}" for vertex, texcoord in zip(v_tokens, vt_tokens)
            ))

    # All new UVs and faces go after the original V2 content. No successful
    # V2 face or UV index is shifted or rewritten.
    output.extend(additions)
    temporary = obj_path.with_name(obj_path.name + ".v3tmp")
    temporary.write_text("\n".join(output) + ("\n" if output else ""), encoding="utf-8")
    temporary.replace(obj_path)
    return len(recoveries)


def unresolved_polygon_records(models: list) -> list[dict]:
    pending = []
    for model in models:
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            for polygon_index, poly in enumerate(polygons):
                if not getattr(poly, "textured", True) or poly.material_index is not None:
                    continue
                page_x, page_y, depth = shared.decode_tpage(poly.tpage)
                clut_x, clut_y = shared.decode_clut_xy(poly.clut)
                pending.append({
                    "model": model.filename,
                    "group_index": group_index,
                    "group_kind": group.kind,
                    "polygon_index": polygon_index,
                    "reason": poly.texture_resolution_error,
                    "clut_raw": f"0x{poly.clut:04X}",
                    "clut_xy": [clut_x, clut_y],
                    "tpage_raw": f"0x{poly.tpage:04X}",
                    "tpage_decoded": {"page_x": page_x, "page_y": page_y, "depth": depth},
                    "raw_uvs": [list(uv) for uv in poly.uvs],
                })
    return pending


def persist_room_manifest(room_output: Path, manifest: dict,
                          pending: list[dict], recovered: list[dict],
                          history: list[dict], stop_reason: Optional[str]) -> None:
    textures = manifest.setdefault("textures", {})
    textures["unresolved_polygon_count"] = len(pending)
    textures["unresolved_polygons"] = pending
    textures["v3_recovered_polygon_count"] = len(recovered)
    manifest["texture_recovery"] = {
        "policy": "V2 first-pass assignments are immutable; only unresolved polygons are eligible",
        "recovered_polygons": recovered,
        "pending_polygon_count": len(pending),
        "stop_reason": stop_reason,
        "history": history,
    }
    (room_output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )


def recover_room(catalog: TextureCatalog, state: dict, output_root: Path,
                 stage_scope: Optional[str], face_direction: str) -> dict:
    models = state["models"]
    manifest = state["manifest"]
    stage, room = state["stage"], state["room"]
    room_output = output_root / f"STAGE{stage}" / room
    model_indices = {model.filename: index for index, model in enumerate(models)}
    recoveries: dict[tuple[int, int, int], dict] = {}
    recovered_records = []
    recovered_db_updates = []
    unresolved_audits: dict[tuple[str, int, int], dict] = {}
    attempted = 0
    ambiguous = 0

    for record in unresolved_polygon_records(models):
        model_index = model_indices.get(record["model"])
        if model_index is None:
            continue
        group_index, polygon_index = record["group_index"], record["polygon_index"]
        model = models[model_index]
        poly = model.polygons_by_group[group_index][1][polygon_index]
        match_result = catalog.find_match(poly, stage_scope)
        attempted += len(match_result.get("attempts", []))
        if match_result["status"] != "resolved":
            if match_result.get("reason") == "ambiguous_global_texture_candidates":
                ambiguous += 1
            last_attempt = {
                "reason": match_result.get("reason"),
                "candidate_count": len(match_result.get("attempts", [])),
                "candidates": match_result.get("attempts", []),
            }
            record["v3_last_attempt"] = last_attempt
            key = (record["model"], group_index, polygon_index)
            unresolved_audits[key] = last_attempt
            catalog.update_unresolved_attempt(
                stage, room, record["model"], group_index, polygon_index,
                match_result.get("attempts", []),
                match_result.get("reason") or "unresolved_without_matching_candidate",
            )
            continue

        chosen = match_result["match"]
        row = chosen["row"]
        rel_texture, material = materialize_v2_texture(catalog, chosen, room_output)
        poly.normalized_uvs = tuple(chosen["normalized_uvs"])
        poly.material_owner = chosen["owner"]
        poly.material_index = int(chosen["image_index"])
        poly.palette_row = int(chosen["palette_row"])
        poly.texture_resolution_error = None
        poly.texture_resolution_scope = (
            "global_loose_texture" if row["texture_kind"] == "loose"
            else "global_previous_v2_atlas"
        )
        key = (model_index, group_index, polygon_index)
        recoveries[key] = {
            "material_name": material,
            "normalized_uvs": tuple(chosen["normalized_uvs"]),
        }
        recovered = {
            "model": record["model"],
            "group_index": group_index,
            "group_kind": record["group_kind"],
            "polygon_index": polygon_index,
            "texture_kind": row["texture_kind"],
            "owner": row["owner"],
            "image_index": int(chosen["image_index"]),
            "palette_row": int(chosen["palette_row"]),
            "donor_stage": row["stage"],
            "donor_room": row["room"],
            "source_file": row["source_file"],
            "texture_path": rel_texture.as_posix(),
            "texture_id": int(row["id"]),
            "equivalent_candidate_count": match_result.get("equivalent_candidate_count", 1),
            "candidate_audit": match_result.get("attempts", []),
        }
        recovered_records.append(recovered)
        recovered_db_updates.append((
            record["model"], group_index, polygon_index, int(row["id"]),
            row["owner"], int(chosen["image_index"]), int(chosen["palette_row"]),
            chosen["normalized_uvs"], row["stage"], row["room"],
            rel_texture.as_posix(), material, match_result.get("attempts", []),
        ))

    patched = 0
    if recoveries:
        obj_path = room_output / manifest["files"]["textured_obj"]
        patched = patch_textured_obj(
            obj_path, models, state["polygon_sequence"], recoveries, face_direction
        )
        # Persist successful DB assignments only after the OBJ material/UV
        # patch has completed successfully.
        for update in recovered_db_updates:
            (model_name, group_index, polygon_index, texture_id, owner,
             image_index, palette_row, normalized_uvs, donor_stage, donor_room,
             target_texture_path, target_material, candidate_audit) = update
            catalog.update_recovered_polygon(
                stage, room, model_name, group_index, polygon_index,
                texture_id, owner, image_index, palette_row, normalized_uvs,
                donor_stage, donor_room, target_texture_path, target_material,
                candidate_audit,
            )

    pending = unresolved_polygon_records(models)
    for record in pending:
        key = (record["model"], record["group_index"], record["polygon_index"])
        if key in unresolved_audits:
            record["v3_last_attempt"] = unresolved_audits[key]
    state["recovered"].extend(recovered_records)
    state["pending"] = pending
    event = {
        "scope": "current_stage" if stage_scope is not None else "all_stages",
        "candidate_tests": attempted,
        "ambiguous_polygon_count": ambiguous,
        "recovered_polygon_count": len(recovered_records),
        "pending_after": len(pending),
        "obj_polygons_patched": patched,
    }
    state["history"].append(event)
    persist_room_manifest(
        room_output, manifest, pending, state["recovered"], state["history"],
        None if not pending else "no_safe_match_found_in_current_catalog",
    )
    return event


def write_v2_unresolved_reports(output_root: Path, pending_rooms: dict[str, dict]) -> dict:
    """Write compact, human-readable records of the V2 first-pass failures."""
    ordered = sorted(pending_rooms.items())
    room_lines = [
        "V2 FIRST-PASS UNRESOLVED ROOMS",
        "==============================",
        f"Rooms requiring second-pass recovery: {len(ordered)}",
        "",
    ]
    polygon_rows = []
    total = 0
    for room_key, state in ordered:
        room_lines.append(f"{room_key}: {len(state['pending'])} unresolved textured polygon(s)")
        for record in state["pending"]:
            total += 1
            polygon_rows.append({
                "stage": state["stage"],
                "room": state["room"],
                "model": record["model"],
                "group_index": record["group_index"],
                "group_kind": record["group_kind"],
                "polygon_index": record["polygon_index"],
                "reason": record.get("reason"),
                "clut_raw": record.get("clut_raw"),
                "clut_xy": json.dumps(record.get("clut_xy")),
                "tpage_raw": record.get("tpage_raw"),
                "tpage_decoded": json.dumps(record.get("tpage_decoded")),
                "raw_uvs": json.dumps(record.get("raw_uvs")),
                "page_normalized_uvs": json.dumps(record.get("page_normalized_uvs")),
            })
    room_lines.extend(["", f"Total unresolved textured polygons: {total}", ""])
    (output_root / "V2_UNRESOLVED_ROOMS.txt").write_text(
        "\n".join(room_lines), encoding="utf-8"
    )
    csv_path = output_root / "V2_UNRESOLVED_POLYGONS.csv"
    fields = [
        "stage", "room", "model", "group_index", "group_kind", "polygon_index",
        "reason", "clut_raw", "clut_xy", "tpage_raw", "tpage_decoded",
        "raw_uvs", "page_normalized_uvs",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(polygon_rows)
    return {"rooms": len(ordered), "polygons": total, "csv": csv_path.name}


def reconstruct_external_vram_catalog(
    catalog: TextureCatalog, pending_rooms: dict[str, dict], output_root: Path
) -> list[dict]:
    """Rebuild original external upload banks after the full V2 inventory exists."""
    pending_models = [
        model
        for state in pending_rooms.values()
        for model in state["models"]
    ]
    bank_reports = []
    for bank in catalog.external_upload_banks():
        raw_path = output_root / bank["archive_path"]
        report = {
            "source_stage": bank["stage"],
            "source_room": bank["room"],
            "source_file": bank["source_file"],
            "source_kind": bank["source_kind"],
            "owner": bank["owner"],
        }
        try:
            raw = raw_path.read_bytes()
            if bank["source_kind"] == "TIM":
                images = shared.parse_tim_container(raw, scan_fallback=True)
            elif bank["source_kind"] in ("HMD images", "geometry_hmd"):
                images = shared.parse_hmd_images(raw)
            else:
                images = []

            atlases, audit = reconstruct_external_vram_bank(
                bank["owner"], raw, images, pending_models
            )
            pages_registered = 0
            for atlas in atlases:
                pages_registered += catalog.register_reconstructed_atlas(
                    bank, atlas, images, audit
                )
            report.update({
                "upload_image_count": len(images),
                "atlas_page_count": pages_registered,
                "vram_reconstruction": (
                    audit.get("models", [{}])[0]
                    if audit.get("models") else audit
                ),
            })
        except (OSError, ValueError, struct.error, KeyError) as exc:
            report["error"] = str(exc)
            report["atlas_page_count"] = 0
        bank_reports.append(report)

    (output_root / "V3_EXTERNAL_VRAM_BANKS.json").write_text(
        json.dumps(bank_reports, indent=2), encoding="utf-8"
    )
    return bank_reports


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage_root", type=Path, help="PC loose asset root")
    parser.add_argument("--stage", help="Optional stage code, e.g. 0D")
    parser.add_argument("--room", help="Optional room code, e.g. 0D03")
    parser.add_argument("--output", type=Path, default=Path("stage_export_pc_v3"))
    parser.add_argument("--rotation-x", type=int, default=180)
    parser.add_argument("--face-direction", choices=("inward", "outward"), default="inward")
    args = parser.parse_args(argv)

    catalog = None
    try:
        root = args.stage_root.resolve()
        rooms = v2.discover_pc_rooms(root, args.stage, args.room)
        args.output.mkdir(parents=True, exist_ok=True)
        existing = [
            args.output / stage_dir.name / room_dir.name.upper()
            for stage_dir, room_dir in rooms
            if (args.output / stage_dir.name / room_dir.name.upper()).exists()
            and any((args.output / stage_dir.name / room_dir.name.upper()).iterdir())
        ]
        if existing:
            raise ValueError(
                "V3 refuses to overwrite any existing V2-style room output. "
                "Choose a new --output directory: " + ", ".join(map(str, existing[:8]))
            )

        catalog_path = args.output / "pc_texture_catalog.sqlite3"
        if catalog_path.exists():
            raise ValueError(f"Refusing to reuse an existing texture catalog: {catalog_path}")
        catalog = TextureCatalog(catalog_path, args.output)
        pending_rooms: dict[str, dict] = {}
        failures = []
        rooms_exported = 0
        stage_counts = {}

        # PASS 1: execute the unchanged V2 exporter for every discovered room.
        # There is deliberately no retry/recovery call inside this loop.
        for room_order, (stage_dir, room_dir) in enumerate(rooms):
            stage_match = STAGE_RE.fullmatch(stage_dir.name)
            if not stage_match:
                raise ValueError(f"Invalid stage directory: {stage_dir}")
            stage = stage_match.group(1).upper()
            room = room_dir.name.upper()
            room_key = f"STAGE{stage}/{room}"
            print(f"[PC-V3] V2 first pass: {room_key}")
            try:
                manifest, captured = export_v2_with_capture(
                    root, stage_dir, room_dir, args.output,
                    args.rotation_x, args.face_direction,
                )
                rooms_exported += 1
                models = captured["models"]
                texture_sources = captured["texture_sources"]
                owner_to_file, archive_by_file = build_owner_maps(root, room_dir, manifest)
                room_output = args.output / f"STAGE{stage}" / room
                audit_path = room_output / "texture_resolution_audit.json"
                audit = json.loads(audit_path.read_text(encoding="utf-8"))
                vram_audit = audit.get("vram_reconstruction", {})
                polygon_sequence = build_polygon_export_sequence(models)
                registered = catalog.register_room(
                    stage, room, room_order, models, texture_sources,
                    owner_to_file, archive_by_file, vram_audit,
                    (Path(f"STAGE{stage}") / room / "manifest.json").as_posix(),
                )
                pending = unresolved_polygon_records(models)
                state = {
                    "stage": stage,
                    "room": room,
                    "manifest": manifest,
                    "models": models,
                    "polygon_sequence": polygon_sequence,
                    "pending": pending,
                    "recovered": [],
                    "history": [{
                        "scope": "v2_first_pass",
                        "pending_before_recovery": len(pending),
                        "texture_records_registered": len(registered),
                        "v2_texture_sources": [
                            {
                                "owner": source.filename,
                                "kind": source.kind,
                                "images": len(source.images),
                            }
                            for source in texture_sources
                        ],
                    }],
                }
                stage_counts[stage] = stage_counts.get(stage, 0) + 1
                if pending:
                    pending_rooms[room_key] = state
            except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
                failures.append({
                    "stage": f"STAGE{stage}", "room": room, "pass": "v2_first_pass",
                    "error": str(exc),
                })
                print(f"[PC-V3-SKIP] {room_key}: {exc}", file=sys.stderr)

        # The entire V2 first pass is now complete. Create the compact unresolved
        # list before any recovery changes are considered.
        unresolved_report = write_v2_unresolved_reports(args.output, pending_rooms)

        # Every recovery workspace is a copy. V2 OBJ/MTL/PNG/manifest files
        # remain at their original paths and are never patched by this branch.
        for pending_key, pending_state in pending_rooms.items():
            room_output = args.output / f"STAGE{pending_state['stage']}" / pending_state["room"]
            try:
                recovery_root, uv_summary = prepare_recovery_copy(
                    room_output,
                    pending_state["manifest"],
                    pending_state["models"],
                    pending_state["polygon_sequence"],
                    args.face_direction,
                )
                pending_state["recovery_root"] = recovery_root
                pending_state["history"].append({
                    "scope": "v3_recovery_copy",
                    **uv_summary,
                })
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                pending_state["recovery_setup_error"] = str(exc)
                failures.append({
                    "stage": f"STAGE{pending_state['stage']}",
                    "room": pending_state["room"],
                    "pass": "prepare_recovery_copy",
                    "error": str(exc),
                })

        # Build corrected full-width VRAM pages from every complete upload
        # bank (external TIM/HMD sidecars and geometry-HMD embedded images)
        # only after every V2 room and resource inventory has been registered.
        external_vram_reports = reconstruct_external_vram_catalog(
            catalog, pending_rooms, args.output
        )

        # PASS 2: visit only rooms/polygons unresolved by V2; all banks are now
        # available globally. No V2-resolved polygon enters this loop.
        second_pass_events = []
        for pending_key, pending_state in list(pending_rooms.items()):
            if not pending_state.get("recovery_root"):
                continue
            event = recover_room(
                catalog, pending_state, args.output, None, args.face_direction
            )
            second_pass_events.append({"pending_room": pending_key, **event})
            if not pending_state["pending"]:
                pending_rooms.pop(pending_key, None)

        pending_report = [
            {
                "stage": f"STAGE{state['stage']}",
                "room": state["room"],
                "pending_polygon_count": len(state["pending"]),
                "pending_polygons": state["pending"],
                "recovery_setup_error": state.get("recovery_setup_error"),
                "history": state["history"],
            }
            for _key, state in sorted(pending_rooms.items())
        ]
        catalog_tables = catalog.export_tables()
        catalog_summary = catalog.summary()
        report = {
            "source_version": "PC loose files",
            "rooms_discovered": len(rooms),
            "rooms_exported": rooms_exported,
            "room_failures": failures,
            "first_pass": "exact_call_to_export_pc_stage_rooms_v2.export_pc_room",
            "first_pass_output_names": "unchanged V2 OBJ, MTL, textures, and manifest",
            "pass_order": [
                "complete_v2_first_pass_for_every_room",
                "write_v2_unresolved_rooms_and_polygon_reports",
                "preserve_unresolved_uvs_in_separate_recovery_obj_copies",
                "reconstruct_each_external_TIM_or_HMD_image_upload_bank_as_VRAM",
                "run_one_global_second_pass_for_v2_unresolved_polygons_only",
            ],
            "success_policy": (
                "V2 outputs remain immutable; only V2-unresolved textured polygons "
                "are eligible for second-pass recovery"
            ),
            "v2_unresolved_report": unresolved_report,
            "external_vram_banks": external_vram_reports,
            "recovery_policy": {
                "resolver": "pc_stage_shared.resolve_polygon_texture from the V2 branch",
                "catalog": (
                    "all V2 loose images, V2 HMD-derived pages, and reconstructed "
                    "external TIM/HMD-image VRAM pages"
                ),
                "equivalence": (
                    "geometrically matching candidates must render identical RGBA "
                    "texels inside the polygon UV footprint"
                ),
                "loose_texture_policy": (
                    "a verified original loose image stays loose; split upload regions "
                    "are represented by a reconstructed TPAGE atlas"
                ),
                "uv_policy": (
                    "unresolved recovery OBJ faces retain TPAGE-local vt coordinates; "
                    "raw PS1 UVs are also recorded in V2_UNRESOLVED_POLYGONS.csv"
                ),
                "v2_output_policy": (
                    "V2 OBJ, MTL, PNGs, and manifest are never patched by V3"
                ),
            },
            "texture_catalog": {
                **catalog_summary,
                "database_tables": catalog_tables,
            },
            "stage_room_counts": stage_counts,
            "second_pass_events": second_pass_events,
            "pending_rooms": pending_report,
            "complete": (
                not pending_report and not failures
                and catalog_summary["unresolved_polygons"] == 0
            ),
        }
        (args.output / "pc_stage_scan_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        if failures:
            print(
                f"[PC-V3-WARN] {len(failures)} failure(s); see pc_stage_scan_report.json",
                file=sys.stderr,
            )
        if pending_report:
            count = sum(item["pending_polygon_count"] for item in pending_report)
            print(
                f"[PC-V3-INCOMPLETE] {count} polygon(s) remain unresolved after pass 2",
                file=sys.stderr,
            )
        print(
            f"[PC-V3] V2 rooms: {rooms_exported}/{len(rooms)}; "
            f"V2 pending rooms: {unresolved_report['rooms']}; "
            f"V3 remaining polygons: {catalog_summary['unresolved_polygons']}; "
            f"catalog: {catalog_path}"
        )
        return 0 if (
            rooms_exported and not pending_report and not failures
            and catalog_summary["unresolved_polygons"] == 0
        ) else 2
    except (OSError, ValueError, struct.error, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        if catalog is not None:
            catalog.close()


if __name__ == "__main__":
    raise SystemExit(main())

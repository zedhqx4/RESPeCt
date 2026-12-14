#!/usr/bin/env python3
"""No-atlas PC room exporter with one flat, sequential texture folder.

This is an isolated output-layout companion to
export_pc_stage_rooms_v3_no_atlas.py. It delegates geometry parsing, loose
image selection, unbounded/repeating UV generation, unresolved-UV preservation,
OBJ/MTL/PNG writing, and no-atlas policy to that accepted exporter.

After each room is exported, it moves all generated PNGs into that room's
single textures/ directory, gives every PNG a globally unique sequential
filename, and rewrites only the MTL image paths. OBJ bytes are not modified.
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path
from typing import Optional

import export_pc_stage_rooms_v3_no_atlas as no_atlas

TEXTURE_RE = re.compile(r"^tex_(\d+)(?:_pal_(\d+))?\.png$", re.IGNORECASE)


def texture_owner_order(manifest: dict) -> dict[str, int]:
    """Preserve the no-atlas/V2 image-source order recorded in the manifest."""
    order: dict[str, int] = {}
    for record in manifest.get("textures", {}).get("image_inventory", []):
        source = record.get("source")
        if not source:
            continue
        owner_dir = Path(source).stem
        if owner_dir not in order:
            order[owner_dir] = len(order)
    return order


def flatten_texture_exports(room_root: Path, manifest: dict) -> dict:
    """Move per-owner PNGs into one folder and globally sequence their names.

    Ordering is the original no-atlas/V2 source order, then source image index,
    then palette row. Every exported PNG gets its own unique sequence number.
    The sequence restarts for each room.
    """
    textures_root = room_root / "textures"
    geometry_root = room_root / "geometry"
    room = str(manifest.get("room", room_root.name)).upper()
    mtl_path = geometry_root / f"Room_{room}.mtl"

    # A valid room can have no resolved PNGs. Keep the expected directory
    # available without treating that as an export failure.
    textures_root.mkdir(parents=True, exist_ok=True)
    if not mtl_path.is_file():
        raise FileNotFoundError(f"Expected no-atlas material library was not created: {mtl_path}")

    # A flat texture left by a partial/previous run is not ours to overwrite.
    preexisting_flat = [
        path for path in textures_root.iterdir()
        if path.is_file() and TEXTURE_RE.fullmatch(path.name)
    ]
    if preexisting_flat:
        raise FileExistsError(
            "Flat texture files already exist; choose a fresh output directory: "
            + ", ".join(path.name for path in preexisting_flat[:8])
        )

    owner_order = texture_owner_order(manifest)
    records: list[tuple[tuple, Path, str, int, Optional[int]]] = []
    for owner_dir in textures_root.iterdir():
        if not owner_dir.is_dir():
            continue
        for image_path in owner_dir.iterdir():
            if not image_path.is_file():
                continue
            match = TEXTURE_RE.fullmatch(image_path.name)
            if not match:
                continue
            image_index = int(match.group(1))
            palette_row = int(match.group(2)) if match.group(2) is not None else None
            sort_key = (
                owner_order.get(owner_dir.name, len(owner_order)),
                owner_dir.name.casefold(),
                image_index,
                -1 if palette_row is None else palette_row,
                image_path.name.casefold(),
            )
            records.append((
                sort_key, image_path, owner_dir.name, image_index, palette_row
            ))

    records.sort(key=lambda record: record[0])
    digit_width = max(2, len(str(max(0, len(records) - 1))))
    old_to_new: dict[Path, str] = {}
    export_records = []

    # Preflight every temp and destination before moving anything, then stage
    # all sources under unique temporary names. This prevents both accidental
    # overwrites and a predictable collision from leaving a half-flattened room.
    planned_records = []
    for sequence, (_sort, source, owner, image_index, palette_row) in enumerate(records):
        temporary = textures_root / f".__flat_texture_tmp_{sequence:0{digit_width}d}.png"
        destination = textures_root / f"tex_{sequence:0{digit_width}d}.png"
        if temporary.exists():
            raise FileExistsError(f"Temporary texture path already exists: {temporary}")
        if destination.exists():
            raise FileExistsError(f"Refusing to overwrite existing texture: {destination}")
        planned_records.append((
            source, temporary, destination, owner, image_index, palette_row
        ))

    temporary_records = []
    for source, temporary, destination, owner, image_index, palette_row in planned_records:
        source.replace(temporary)
        temporary_records.append((
            temporary, destination, source, owner, image_index, palette_row
        ))

    for temporary, destination, original, owner, image_index, palette_row in temporary_records:
        temporary.replace(destination)
        old_to_new[original.resolve()] = f"../textures/{destination.name}"
        export_records.append({
            "file": f"textures/{destination.name}",
            "source_owner": owner,
            "source_image_index": image_index,
            "palette_row": palette_row,
            "original_source_path": original.relative_to(room_root).as_posix(),
        })

    # The MTL sits in geometry/, so paths are relative to that directory.
    # Rewrite both diffuse and alpha maps but do not rename materials.
    rewritten_lines = []
    rewritten_count = 0
    unresolved_paths = []
    for line in mtl_path.read_text(encoding="utf-8").splitlines():
        stripped = line.lstrip()
        parts = stripped.split()
        if parts and parts[0].lower() in ("map_kd", "map_d") and len(parts) >= 2:
            old_token = parts[-1].strip('"')
            old_path = (mtl_path.parent / old_token.replace("\\", "/")).resolve()
            replacement = old_to_new.get(old_path)
            if replacement is not None:
                parts[-1] = replacement
                indentation = line[:len(line) - len(stripped)]
                line = indentation + " ".join(parts)
                rewritten_count += 1
            elif TEXTURE_RE.fullmatch(Path(old_token).name):
                unresolved_paths.append(old_token)
        rewritten_lines.append(line)

    if unresolved_paths:
        raise ValueError(
            "MTL references were not found among the flattened source PNGs: "
            + ", ".join(sorted(set(unresolved_paths)))
        )
    mtl_path.write_text("\n".join(rewritten_lines) + "\n", encoding="utf-8")

    # Remove only empty owner folders; preserve any other diagnostic content.
    for directory in sorted(
        (path for path in textures_root.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts), reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            pass

    texture_meta = manifest.setdefault("textures", {})
    texture_meta["output_layout"] = "flat_sequential"
    texture_meta["output_directory"] = "textures"
    texture_meta["flat_sequential_exports"] = export_records
    texture_meta["exported_texture_files"] = len(export_records)
    texture_meta["mtl_texture_map_entries_rewritten"] = rewritten_count
    manifest["texture_layout"] = {
        "mode": "flat_sequential",
        "directory": "textures",
        "filename_pattern": "tex_NN.png (digit width expands when needed)",
        "ordering": "no-atlas/V2 source order, image index, then palette row",
        "uv_geometry_modified": False,
    }
    manifest.setdefault("files", {})["textures_directory"] = "textures"
    return manifest


def export_pc_room_no_atlas_flat(
    input_root: Path,
    stage_dir: Path,
    room_dir: Path,
    output_root: Path,
    rotation_x: int = 180,
    face_direction: str = "inward",
) -> dict:
    """Run the accepted no-atlas exporter, then flatten its PNG output."""
    manifest = no_atlas.export_pc_room_no_atlas(
        input_root, stage_dir, room_dir, output_root,
        rotation_x=rotation_x, face_direction=face_direction,
    )
    room_root = output_root / stage_dir.name.upper() / room_dir.name.upper()
    manifest = flatten_texture_exports(room_root, manifest)
    manifest["exporter_variant"] = "v3_no_atlas_flat_sequential_textures"
    (room_root / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    audit_path = room_root / "texture_resolution_audit.json"
    if audit_path.is_file():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        audit["texture_layout"] = manifest["texture_layout"]
        audit["flat_sequential_exports"] = manifest["textures"]["flat_sequential_exports"]
        audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")

    print(
        f"[NO-ATLAS-FLAT-OK] {stage_dir.name.upper()}/{room_dir.name.upper()}: "
        f"{manifest['textures']['exported_texture_files']} sequential PNG(s), "
        "unbounded UV policy preserved"
    )
    return manifest


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage_root", type=Path, help="PC loose asset root")
    parser.add_argument("--stage", help="Optional stage code, e.g. 0A")
    parser.add_argument("--room", help="Optional room code, e.g. 0A00")
    parser.add_argument(
        "--output", type=Path, default=Path("stage_export_pc_no_atlas_flat_textures"),
        help="New output directory; separate from no-atlas baseline and V2/V3 outputs",
    )
    parser.add_argument("--rotation-x", type=int, default=180)
    parser.add_argument(
        "--face-direction", choices=("inward", "outward"), default="inward"
    )
    args = parser.parse_args(argv)

    try:
        root = args.stage_root.resolve()
        rooms = no_atlas.v2.discover_pc_rooms(root, args.stage, args.room)
        args.output.mkdir(parents=True, exist_ok=True)
        existing = [
            args.output / stage_dir.name / room_dir.name.upper()
            for stage_dir, room_dir in rooms
            if (args.output / stage_dir.name / room_dir.name.upper()).exists()
            and any((args.output / stage_dir.name / room_dir.name.upper()).iterdir())
        ]
        if existing:
            raise ValueError(
                "Refusing to overwrite existing room output. Choose a fresh --output: "
                + ", ".join(map(str, existing[:8]))
            )

        exported = 0
        failures = []
        totals = {"exported_texture_files": 0, "unresolved_no_compatible_clut_depth": 0}
        for stage_dir, room_dir in rooms:
            room_key = f"{stage_dir.name}/{room_dir.name.upper()}"
            try:
                manifest = export_pc_room_no_atlas_flat(
                    root, stage_dir, room_dir, args.output,
                    args.rotation_x, args.face_direction,
                )
                exported += 1
                totals["exported_texture_files"] += manifest["textures"].get(
                    "exported_texture_files", 0
                )
                totals["unresolved_no_compatible_clut_depth"] += manifest[
                    "no_atlas_experiment"
                ]["polygons_without_clut_depth_compatible_image"]
            except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
                failures.append({"room": room_key, "error": str(exc)})
                print(f"[NO-ATLAS-FLAT-ERROR] {room_key}: {exc}", file=sys.stderr)

        report = {
            "method": "accepted no-atlas UV-repeat exporter with flat sequential PNG layout",
            "rooms_discovered": len(rooms),
            "rooms_exported": exported,
            "room_failures": failures,
            "totals": totals,
            "uv_policy": (
                "inherited from export_pc_stage_rooms_v3_no_atlas.py: UV outside "
                "image bounds or normalized 0..1 are not rejected or clamped"
            ),
            "atlas_policy": "no atlases are created",
            "texture_layout": "one textures/ directory per room, sequential unique PNG names",
        }
        (args.output / "pc_stage_no_atlas_flat_report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(
            f"[NO-ATLAS-FLAT] Exported {exported}/{len(rooms)} rooms; "
            f"{totals['exported_texture_files']} PNG(s) in flat per-room directories"
        )
        return 0 if exported == len(rooms) and not failures else 2
    except (OSError, ValueError, struct.error, KeyError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

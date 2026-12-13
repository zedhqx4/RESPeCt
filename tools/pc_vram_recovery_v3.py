#!/usr/bin/env python3
"""Safe second-pass helpers for PC V3: external VRAM banks and UV preservation."""
from __future__ import annotations

import shutil
from pathlib import Path

import export_pc_stage_rooms_v2 as v2
import pc_stage_shared as shared


def reconstruct_external_vram_bank(
    bank_owner: str,
    raw: bytes,
    images: list,
    pending_models: list,
):
    """Rebuild one external TIM/HMD-image bank as a PS1 VRAM upload sequence.

    Each source bank is independent. All its image and CLUT blocks are uploaded
    in their original parsed order. The probe model contains copies of every
    still-unresolved polygon, so V2's exact VRAM completeness checks decide
    whether this bank can provide a complete TPAGE + CLUT for that polygon.
    """
    groups = []
    polygons_by_group = []
    pending_count = 0

    for target_model in pending_models:
        for original_group, original_polygons in target_model.polygons_by_group:
            copied = []
            for polygon in original_polygons:
                if not getattr(polygon, "textured", True) or polygon.material_index is not None:
                    continue
                copied.append(shared.Polygon(
                    polygon.kind,
                    tuple(polygon.vertex_indices),
                    tuple(tuple(uv) for uv in polygon.uvs),
                    int(polygon.clut),
                    int(polygon.tpage),
                    textured=True,
                ))
            if not copied:
                continue
            group = shared.PrimitiveGroup(
                original_group.kind,
                original_group.raw_type,
                len(copied),
                original_group.start,
                original_group.stride,
                original_group.descriptor_offset,
            )
            groups.append(group)
            polygons_by_group.append((group, copied))
            pending_count += len(copied)

    if not pending_count or not images:
        return [], {
            "pending_polygons_tested": pending_count,
            "image_uploads": len(images),
            "atlas_pages_created": 0,
            "reason": "no_pending_polygons_or_no_decoded_images",
        }

    probe = shared.HmdModel(
        f"TIMBANK__{bank_owner}",
        raw,
        [],
        groups,
        [],
        [],
        images,
        polygons_by_group,
    )
    atlas_sources, audit = v2.reconstruct_hmd_vram_pages([probe])
    audit["pending_polygons_tested"] = pending_count
    audit["source_bank"] = bank_owner
    return atlas_sources, audit


def preserve_unresolved_uvs_in_obj(
    obj_path: Path,
    models: list,
    sequence: list[dict],
    face_direction: str,
) -> dict:
    """Write page-normalized UVs for unresolved faces without assigning a texture.

    The raw PS1 UVs remain on the Polygon objects and in the unresolved report.
    This adds OBJ vt references to the V3 recovery copy only; the V2 OBJ is
    never edited. Later recovery may remap a face to an individual loose image.
    """
    lines = obj_path.read_text(encoding="utf-8").splitlines()
    face_line_indices = [i for i, line in enumerate(lines) if line.startswith("f ")]
    expected_faces = sum(item["face_count"] for item in sequence)
    if len(face_line_indices) != expected_faces:
        raise ValueError(
            f"OBJ face count changed before UV preservation: "
            f"{len(face_line_indices)} != {expected_faces}"
        )

    vertex_bases = []
    base = 0
    for model in models:
        vertex_bases.append(base)
        base += len(model.vertices)

    vt_count = sum(1 for line in lines if line.startswith("vt "))
    next_vt = vt_count + 1
    vt_lines = []
    face_cursor = 0
    unresolved_polygons = 0
    unresolved_corners = 0
    inward = face_direction == "inward"

    for item in sequence:
        face_indices = face_line_indices[face_cursor:face_cursor + item["face_count"]]
        face_cursor += item["face_count"]

        model = models[item["model"]]
        polygon = model.polygons_by_group[item["group"]][1][item["polygon"]]
        if not getattr(polygon, "textured", True) or polygon.material_index is not None:
            continue
        if len(face_indices) != item["face_count"]:
            raise ValueError("Unresolved polygon has an incomplete OBJ face sequence")
        if len(polygon.uvs) != len(polygon.vertex_indices):
            raise ValueError(
                f"{model.filename} polygon {item['polygon']} has "
                f"{len(polygon.uvs)} UVs for {len(polygon.vertex_indices)} vertices"
            )

        _page_x, _page_y, depth = shared.decode_tpage(polygon.tpage)
        pixels_per_word = {0: 4, 1: 2, 2: 1}.get(depth, 1)
        page_width = 64 * pixels_per_word
        normalized_uvs = tuple(
            (float(u) / page_width, 1.0 - (float(v) / 256.0))
            for u, v in polygon.uvs
        )
        polygon.normalized_uvs = normalized_uvs

        corner_vt = list(range(next_vt, next_vt + len(normalized_uvs)))
        next_vt += len(normalized_uvs)
        unresolved_corners += len(corner_vt)
        vt_lines.extend(f"vt {u:.8f} {v:.8f}" for u, v in normalized_uvs)

        triangle_specs = (
            shared.quad_triangles(polygon, inward)
            if len(polygon.vertex_indices) == 4
            else [shared.triangle_face(polygon, inward)]
        )
        if len(triangle_specs) != len(face_indices):
            raise ValueError("Polygon triangulation does not match its existing OBJ faces")

        model_base = vertex_bases[item["model"]]
        for face_index, (vertex_indices, corner_indices) in zip(face_indices, triangle_specs):
            vertex_tokens = [str(model_base + index + 1) for index in vertex_indices]
            uv_tokens = [str(corner_vt[index]) for index in corner_indices]
            lines[face_index] = "f " + " ".join(
                f"{vertex}/{uv}" for vertex, uv in zip(vertex_tokens, uv_tokens)
            )
        unresolved_polygons += 1

    if vt_lines:
        if not face_line_indices:
            raise ValueError("Cannot insert unresolved UVs: OBJ contains no faces")
        insert_at = face_line_indices[0]
        lines[insert_at:insert_at] = vt_lines

    temporary = obj_path.with_name(obj_path.name + ".uvtmp")
    temporary.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    temporary.replace(obj_path)
    return {
        "unresolved_polygons_with_uvs": unresolved_polygons,
        "unresolved_uv_corners": unresolved_corners,
        "uv_space": "TPAGE-local normalized coordinates",
    }


def prepare_recovery_copy(
    room_output: Path,
    manifest: dict,
    models: list,
    sequence: list[dict],
    face_direction: str,
) -> tuple[Path, dict]:
    """Create a separate V3 workspace based on, but never overwriting, V2 output."""
    recovery_root = room_output / "v3_recovery"
    if recovery_root.exists():
        raise FileExistsError(f"Refusing to overwrite recovery directory: {recovery_root}")

    obj_relative = Path(manifest["files"]["textured_obj"])
    mtl_relative = Path(manifest["files"]["mtl"])
    source_obj = room_output / obj_relative
    source_mtl = room_output / mtl_relative
    if not source_obj.is_file() or not source_mtl.is_file():
        raise FileNotFoundError("V2 textured OBJ or MTL is missing; recovery copy was not created")

    target_obj = recovery_root / obj_relative
    target_mtl = recovery_root / mtl_relative
    target_obj.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_obj, target_obj)

    # Existing V2 textures stay in the untouched V2 textures/ directory.
    # New V3 recovery textures are written under v3_recovery/textures/.
    mtl_text = source_mtl.read_text(encoding="utf-8")
    mtl_text = mtl_text.replace("../textures/", "../../textures/")
    target_mtl.write_text(mtl_text, encoding="utf-8")

    uv_summary = preserve_unresolved_uvs_in_obj(
        target_obj, models, sequence, face_direction
    )
    return recovery_root, uv_summary

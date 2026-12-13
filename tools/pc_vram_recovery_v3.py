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
    """Rebuild full 256x256-texel TPAGEs from an external upload bank.

    A PS1 polygon's U/V values are 8-bit texel coordinates. The corresponding
    VRAM width is depth-dependent (64, 128 or 256 16-bit words), but the
    coordinate domain is always 256 texels wide. Do not reject U values merely
    because they exceed a 64/128/256-word subimage or a normalized 0..1 tile.
    """
    vram = [bytearray(1024 * 2) for _ in range(512)]
    written = [bytearray(1024) for _ in range(512)]
    overlap_word_writes = 0
    pixel_upload_count = 0
    clut_upload_count = 0

    def upload_block(x, y, width_words, height, data_offset, label):
        nonlocal overlap_word_writes
        if (x < 0 or y < 0 or width_words <= 0 or height <= 0 or
                x + width_words > 1024 or y + height > 512):
            raise ValueError(
                f"{bank_owner}: invalid {label} VRAM rectangle "
                f"({x},{y},{width_words},{height})"
            )
        byte_count = width_words * height * 2
        end = data_offset + byte_count
        if data_offset < 0 or end > len(raw):
            raise ValueError(
                f"{bank_owner}: truncated {label} payload at "
                f"0x{data_offset:X} ({byte_count} bytes)"
            )
        for row_index in range(height):
            dest_y = y + row_index
            row_size = width_words * 2
            src_start = data_offset + row_index * row_size
            dst_start = x * 2
            overlap_word_writes += sum(written[dest_y][x:x + width_words])
            vram[dest_y][dst_start:dst_start + row_size] = raw[src_start:src_start + row_size]
            written[dest_y][x:x + width_words] = b"\\x01" * width_words

    # Replay both pixel and CLUT uploads exactly in parser/source order.
    for image in images:
        upload_block(
            int(image.x), int(image.y), int(image.w_words), int(image.h),
            int(image.pixels_offset), f"image {image.index} pixels",
        )
        pixel_upload_count += 1
        if image.has_clut:
            upload_block(
                int(image.clut_x), int(image.clut_y),
                int(image.clut_w), int(image.clut_h),
                int(image.clut_offset), f"image {image.index} CLUT",
            )
            clut_upload_count += 1

    pixels_per_word = {0: 4, 1: 2, 2: 1}
    palette_width_by_depth = {0: 16, 1: 256}
    pages = {}
    polygon_results = []
    status_counts = {}

    for model in pending_models:
        for group_index, (group, polygons) in enumerate(model.polygons_by_group):
            for polygon_index, polygon in enumerate(polygons):
                if not getattr(polygon, "textured", True) or polygon.material_index is not None:
                    continue
                page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
                clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
                result = {
                    "model": model.filename,
                    "group_index": group_index,
                    "group_kind": group.kind,
                    "polygon_index": polygon_index,
                    "status": "unresolved",
                    "tpage": f"0x{polygon.tpage:04X}",
                    "clut": [clut_x, clut_y],
                    "uvs": [list(uv) for uv in polygon.uvs],
                }

                if depth not in pixels_per_word or not polygon.uvs:
                    result["reason"] = (
                        f"unsupported_texture_depth_{depth}"
                        if depth not in pixels_per_word else "polygon_has_no_uvs"
                    )
                    polygon_results.append(result)
                    status_counts["unresolved"] = status_counts.get("unresolved", 0) + 1
                    continue

                ppw = pixels_per_word[depth]
                page_words = 256 // ppw
                if page_y + 256 > 512:
                    result["reason"] = "tpage_vertical_extent_outside_vram"
                    polygon_results.append(result)
                    status_counts["unresolved"] = status_counts.get("unresolved", 0) + 1
                    continue

                # U/V are texel offsets in a 256x256 texture coordinate space.
                # Their VRAM word addresses are computed by the pixel packing mode.
                min_u = min(u for u, _v in polygon.uvs)
                max_u = max(u for u, _v in polygon.uvs)
                min_v = min(v for _u, v in polygon.uvs)
                max_v = max(v for _u, v in polygon.uvs)
                min_word_offset = min_u // ppw
                max_word_offset = max_u // ppw
                min_word_x = page_x + min_word_offset
                max_word_x = page_x + max_word_offset

                missing_pixel_words = 0
                for y in range(page_y + min_v, page_y + max_v + 1):
                    for word_x in range(min_word_x, max_word_x + 1):
                        if not written[y][word_x % 1024]:
                            missing_pixel_words += 1

                palette_width = palette_width_by_depth.get(depth)
                missing_palette_words = 0
                if palette_width is not None:
                    if clut_x + palette_width > 1024 or clut_y >= 512:
                        missing_palette_words = palette_width
                    else:
                        missing_palette_words = sum(
                            1 - value
                            for value in written[clut_y][clut_x:clut_x + palette_width]
                        )

                if missing_pixel_words:
                    result["reason"] = "pixel_vram_has_unwritten_words_in_polygon_uv_bounds"
                    result["missing_pixel_words"] = missing_pixel_words
                elif missing_palette_words:
                    result["reason"] = "clut_vram_has_unwritten_words"
                    result["missing_palette_words"] = missing_palette_words
                else:
                    key = (page_x, page_y, depth, clut_x, clut_y)
                    page = pages.get(key)
                    if page is None:
                        source_data = bytearray()
                        pixels_offset = 0
                        for y in range(page_y, page_y + 256):
                            start_word = page_x % 1024
                            first_count = min(page_words, 1024 - start_word)
                            row = bytearray(vram[y][start_word * 2:(start_word + first_count) * 2])
                            remaining = page_words - first_count
                            if remaining:
                                row.extend(vram[y][:remaining * 2])
                            source_data.extend(row)

                        clut_offset = 0
                        has_clut = palette_width is not None
                        if has_clut:
                            clut_offset = len(source_data)
                            source_data.extend(
                                vram[clut_y][clut_x * 2:(clut_x + palette_width) * 2]
                            )
                            clut_w = palette_width
                            clut_h = 1
                        else:
                            clut_w = clut_h = 0

                        entry = shared.ImageEntry(
                            len(pages), page_x, page_y, page_words, 256,
                            pixels_offset, clut_x if has_clut else 0,
                            clut_y if has_clut else 0, clut_w, clut_h,
                            clut_offset, has_clut, {0: 4, 1: 8, 2: 16}[depth],
                        )
                        page = {
                            "entry": entry,
                            "raw": bytes(source_data),
                        }
                        pages[key] = page

                    result.update({
                        "status": "resolved",
                        "page_width_texels": 256,
                        "page_height_texels": 256,
                        "page_width_words": page_words,
                        "normalized_uvs": [
                            [float(u) / 256.0, 1.0 - float(v) / 256.0]
                            for u, v in polygon.uvs
                        ],
                    })

                polygon_results.append(result)
                status_counts[result["status"]] = status_counts.get(result["status"], 0) + 1

    virtual_sources = []
    if pages:
        ordered_pages = sorted(pages.items(), key=lambda pair: pair[0])
        source_raw = bytearray()
        source_entries = []
        for index, (_key, page) in enumerate(ordered_pages):
            entry = page["entry"]
            payload = page["raw"]
            pixels_size = entry.w_words * entry.h * 2
            entry = shared.ImageEntry(
                index, entry.x, entry.y, entry.w_words, entry.h,
                len(source_raw), entry.clut_x, entry.clut_y,
                entry.clut_w, entry.clut_h,
                len(source_raw) + pixels_size if entry.has_clut else 0,
                entry.has_clut, entry.bpp,
            )
            source_raw.extend(payload)
            source_entries.append(entry)
        virtual_sources.append(shared.TextureSource(
            "PCVRAM__" + bank_owner, "VRAM page", bytes(source_raw), source_entries
        ))

    resolved_count = status_counts.get("resolved", 0)
    unresolved_count = status_counts.get("unresolved", 0)
    return virtual_sources, {
        "mode": "external_upload_bank_full_256x256_tpage",
        "source_bank": bank_owner,
        "summary": {
            "resolved_polygons": resolved_count,
            "unresolved_polygons": unresolved_count,
        },
        "models": [{
            "source_hmd": bank_owner,
            "image_uploads": pixel_upload_count,
            "clut_uploads": clut_upload_count,
            "overlap_word_writes": overlap_word_writes,
            "virtual_texture_count": len(pages),
            "resolved_polygons": resolved_count,
            "unresolved_polygons": unresolved_count,
        }],
        "polygons": polygon_results,
        "hmd_memory_banks_are_independent": True,
        "uv_policy": (
            "PS1 polygon U/V are 8-bit texel offsets; atlas width is 256 texels "
            "with depth-dependent VRAM word width"
        ),
    }



def preserve_unresolved_uvs_in_obj(
    obj_path: Path,
    models: list,
    sequence: list[dict],
    face_direction: str,
) -> dict:
    """Add UVs to pending faces without changing their meaning or V2 source file.

    New vt records are inserted before all pre-existing vt records. Existing
    face vt indices are shifted by the number inserted, preserving every
    successful V2 texture mapping. Pending faces receive the new page-space UVs.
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

    vt_lines = []
    face_replacements = {}
    face_cursor = 0
    unresolved_polygons = 0
    unresolved_corners = 0
    next_vt = 1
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

        # PS1 polygon U/V are 8-bit texel offsets (0..255) at every depth.
        normalized_uvs = tuple(
            (float(u) / 256.0, 1.0 - (float(v) / 256.0))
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
            face_replacements[face_index] = "f " + " ".join(
                f"{vertex}/{uv}" for vertex, uv in zip(vertex_tokens, uv_tokens)
            )
        unresolved_polygons += 1

    inserted_count = len(vt_lines)
    if inserted_count:
        shifted_lines = []
        for line_index, line in enumerate(lines):
            replacement = face_replacements.get(line_index)
            if replacement is not None:
                shifted_lines.append(replacement)
                continue
            if line.startswith("f "):
                tokens = line.split()
                adjusted = [tokens[0]]
                for token in tokens[1:]:
                    components = token.split("/")
                    if len(components) >= 2 and components[1]:
                        components[1] = str(int(components[1]) + inserted_count)
                    adjusted.append("/".join(components))
                shifted_lines.append(" ".join(adjusted))
            else:
                shifted_lines.append(line)
        lines = vt_lines + shifted_lines

    temporary = obj_path.with_name(obj_path.name + ".uvtmp")
    temporary.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    temporary.replace(obj_path)
    return {
        "unresolved_polygons_with_uvs": unresolved_polygons,
        "unresolved_uv_corners": unresolved_corners,
        "inserted_uv_records": inserted_count,
        "shifted_existing_face_uv_indices": inserted_count > 0,
        "uv_space": "TPAGE-local 256x256 normalized coordinates with repeat-capable values",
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

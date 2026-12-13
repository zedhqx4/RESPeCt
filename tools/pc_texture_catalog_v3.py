#!/usr/bin/env python3
"""Persistent inventory and exact V2-compatible texture matching for PC V3."""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import struct
import tempfile
import zlib
from pathlib import Path
from typing import Optional

import pc_stage_shared as shared


def v2_texture_filename(image_index: int, palette_row: int) -> str:
    suffix = f"_pal_{palette_row:02d}" if palette_row else ""
    return f"tex_{image_index:02d}{suffix}.png"


def v2_texture_relative_path(owner: str, image_index: int, palette_row: int) -> Path:
    return Path("textures") / Path(owner).stem / v2_texture_filename(image_index, palette_row)


def material_name(owner: str, image_index: int, palette_row: int) -> str:
    suffix = f"_pal_{palette_row:02d}" if palette_row else ""
    return f"{Path(owner).stem}_tex_{image_index:02d}{suffix}"


def entry_fields(entry) -> tuple:
    return (
        int(entry.index), int(entry.x), int(entry.y), int(entry.w_words), int(entry.h),
        int(entry.pixels_offset), int(entry.clut_x), int(entry.clut_y),
        int(entry.clut_w), int(entry.clut_h), int(entry.clut_offset),
        1 if entry.has_clut else 0, int(entry.bpp),
    )


def make_entry(row: sqlite3.Row):
    return shared.ImageEntry(
        int(row["image_index"]), int(row["x"]), int(row["y"]),
        int(row["w_words"]), int(row["height"]), int(row["pixels_offset"]),
        int(row["clut_x"]), int(row["clut_y"]), int(row["clut_w"]),
        int(row["clut_h"]), int(row["clut_offset"]), bool(row["has_clut"]),
        int(row["bpp"]),
    )


def decode_v2_rgba_png(png_bytes: bytes) -> tuple[int, int, bytes]:
    """Decode the filter-0 RGBA8 PNG format emitted by V2's shared writer."""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Candidate texture is not a PNG")
    cursor = 8
    width = height = bit_depth = color_type = None
    compressed = bytearray()
    while cursor + 12 <= len(png_bytes):
        size = struct.unpack_from(">I", png_bytes, cursor)[0]
        tag = png_bytes[cursor + 4:cursor + 8]
        start = cursor + 8
        end = start + size
        if end + 4 > len(png_bytes):
            raise ValueError("Truncated PNG chunk")
        payload = png_bytes[start:end]
        if tag == b"IHDR":
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
            if (bit_depth, color_type, compression, filtering, interlace) != (8, 6, 0, 0, 0):
                raise ValueError("V2 candidate PNG is not non-interlaced RGBA8")
        elif tag == b"IDAT":
            compressed.extend(payload)
        elif tag == b"IEND":
            break
        cursor = end + 4
    if width is None or height is None:
        raise ValueError("PNG has no IHDR")
    stride = width * 4
    raw = zlib.decompress(bytes(compressed))
    if len(raw) != height * (stride + 1):
        raise ValueError("PNG decompressed byte count does not match dimensions")
    rgba = bytearray(height * stride)
    src = 0
    for y in range(height):
        filter_type = raw[src]
        src += 1
        if filter_type != 0:
            raise ValueError(f"Unsupported V2 PNG row filter {filter_type}")
        rgba[y * stride:(y + 1) * stride] = raw[src:src + stride]
        src += stride
    return width, height, bytes(rgba)


def _point_in_triangle(px: float, py: float, triangle: tuple[tuple[int, int], ...]) -> bool:
    (ax, ay), (bx, by), (cx, cy) = triangle
    denominator = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if denominator == 0:
        return False
    first = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / denominator
    second = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / denominator
    third = 1.0 - first - second
    epsilon = 1e-9
    return first >= -epsilon and second >= -epsilon and third >= -epsilon


def polygon_uv_texel_samples(polygon) -> tuple[tuple[int, int], ...]:
    """Return every texel-center in the V2 triangulated polygon UV footprint."""
    uvs = tuple((int(u), int(v)) for u, v in polygon.uvs)
    if len(uvs) not in (3, 4):
        return ()
    if len(uvs) == 4:
        corner_triangles = [corners for _vertices, corners in shared.quad_triangles(polygon, inward=False)]
    else:
        _vertices, corners = shared.triangle_face(polygon, inward=False)
        corner_triangles = [corners]
    triangles = [tuple(uvs[index] for index in corners) for corners in corner_triangles]
    min_u, max_u = min(u for u, _v in uvs), max(u for u, _v in uvs)
    min_v, max_v = min(v for _u, v in uvs), max(v for _u, v in uvs)
    samples = set()
    for v in range(min_v, max_v):
        for u in range(min_u, max_u):
            center = (u + 0.5, v + 0.5)
            if any(_point_in_triangle(center[0], center[1], tri) for tri in triangles):
                samples.add((u, v))
    return tuple(sorted(samples, key=lambda pair: (pair[1], pair[0])))


def resolve_polygon_texture_wrapped(
    polygon, images: list[tuple[str, object]]
) -> tuple[str, int, int, tuple[tuple[float, float], ...]]:
    """Resolve CLUT/TPAGE candidates while preserving repeatable out-of-range UVs.

    The UVs are offsets relative to the TPAGE origin. Their mapping into a
    candidate image may be negative or exceed one normalized tile. That is not
    a lookup failure: the target renderer repeats the image, and pixel
    equivalence sampling below wraps with modulo image dimensions.
    """
    clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
    page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
    pixels_per_word = {0: 4, 1: 2, 2: 1}.get(depth)
    palette_width = {0: 16, 1: 256}.get(depth)
    if pixels_per_word is None:
        raise ValueError(
            f"Unsupported PS1 texture depth {depth} (TPAGE=0x{polygon.tpage:04X})"
        )
    if not polygon.uvs:
        raise ValueError("Polygon has no UV coordinates")

    candidates = []
    for owner, entry in images:
        if palette_width is None:
            if entry.has_clut:
                continue
            palette_row = 0
        else:
            if (not entry.has_clut or entry.clut_w != palette_width or
                    entry.clut_x != clut_x or
                    not (entry.clut_y <= clut_y < entry.clut_y + entry.clut_h)):
                continue
            palette_row = clut_y - entry.clut_y

        coords = []
        for u, v in polygon.uvs:
            word_x = page_x + (int(u) // pixels_per_word)
            # Keep these coordinates unbounded. Values outside [0,1] are
            # intentional repeat coordinates, not malformed UVs.
            local_x = (
                (word_x - int(entry.x)) * pixels_per_word
                + (int(u) % pixels_per_word)
            )
            local_y = page_y + int(v) - int(entry.y)
            coords.append((
                local_x / float(entry.width),
                1.0 - local_y / float(entry.h),
            ))
        candidates.append((
            owner, int(entry.index), palette_row, tuple(coords), entry
        ))

    if len(candidates) == 1:
        owner, index, palette_row, normalized_uvs, _entry = candidates[0]
        return owner, index, palette_row, normalized_uvs
    if not candidates:
        raise ValueError(
            f"No image matches CLUT ({clut_x},{clut_y}), "
            f"TPAGE=0x{polygon.tpage:04X}"
        )
    raise shared.AmbiguousTextureMatch(
        f"Ambiguous wrapped texture match for CLUT ({clut_x},{clut_y}), "
        f"TPAGE=0x{polygon.tpage:04X}: " +
        "; ".join(
            f"{owner}[{index}] size={entry.width}x{entry.h}"
            for owner, index, _row, _uv, entry in candidates
        )
    )


def polygon_pixel_signature(png_bytes: bytes, entry, polygon) -> str:
    """Hash only texels sampled by this polygon, not unused portions of a texture."""
    width, height, rgba = decode_v2_rgba_png(png_bytes)
    page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
    pixels_per_word = {0: 4, 1: 2, 2: 1}.get(depth)
    if pixels_per_word is None:
        raise ValueError(f"Unsupported texture depth {depth}")
    samples = polygon_uv_texel_samples(polygon)
    if not samples:
        raise ValueError("Polygon UV footprint contains no sampleable texels")
    sampled = bytearray()
    for u, v in samples:
        local_x = (page_x - int(entry.x)) * pixels_per_word + u
        local_y = page_y + v - int(entry.y)
        # Preserve unbounded normalized UVs in the OBJ, but sample the
        # candidate with repeat addressing when comparing the texel pattern.
        local_x %= width
        local_y %= height
        offset = (local_y * width + local_x) * 4
        sampled.extend(rgba[offset:offset + 4])
    return hashlib.sha256(bytes(sampled)).hexdigest()


class TextureCatalog:
    """SQLite table for loose images, reconstructed V2 pages and polygon decisions."""

    def __init__(self, path: Path, output_root: Path):
        self.path = path
        self.output_root = output_root.resolve()
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS rooms (
                stage TEXT NOT NULL,
                room TEXT NOT NULL,
                room_order INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'exported_v2',
                manifest_path TEXT NOT NULL,
                PRIMARY KEY(stage, room)
            );
            CREATE TABLE IF NOT EXISTS texture_records (
                id INTEGER PRIMARY KEY,
                stage TEXT NOT NULL,
                room TEXT NOT NULL,
                room_order INTEGER NOT NULL,
                texture_kind TEXT NOT NULL CHECK(texture_kind IN ('loose','atlas')),
                owner TEXT NOT NULL,
                source_kind TEXT NOT NULL,
                source_file TEXT NOT NULL,
                archive_path TEXT NOT NULL,
                image_index INTEGER NOT NULL,
                bpp INTEGER NOT NULL,
                x INTEGER NOT NULL,
                y INTEGER NOT NULL,
                w_words INTEGER NOT NULL,
                height INTEGER NOT NULL,
                pixels_offset INTEGER NOT NULL,
                has_clut INTEGER NOT NULL,
                clut_x INTEGER NOT NULL,
                clut_y INTEGER NOT NULL,
                clut_w INTEGER NOT NULL,
                clut_h INTEGER NOT NULL,
                clut_offset INTEGER NOT NULL,
                png_path TEXT NOT NULL,
                png_sha256 TEXT,
                payload BLOB,
                construction_json TEXT,
                UNIQUE(stage, room, texture_kind, owner, image_index)
            );
            CREATE INDEX IF NOT EXISTS idx_texture_lookup
                ON texture_records(texture_kind, bpp, x, y, clut_x, clut_y, clut_w);
            CREATE INDEX IF NOT EXISTS idx_texture_order
                ON texture_records(room_order, id);
            CREATE TABLE IF NOT EXISTS texture_exports (
                id INTEGER PRIMARY KEY,
                texture_id INTEGER NOT NULL REFERENCES texture_records(id),
                target_stage TEXT NOT NULL,
                target_room TEXT NOT NULL,
                palette_row INTEGER NOT NULL,
                path_relative TEXT NOT NULL,
                png_sha256 TEXT NOT NULL,
                resolution_source TEXT NOT NULL,
                UNIQUE(texture_id,target_stage,target_room,palette_row)
            );
            CREATE TABLE IF NOT EXISTS atlas_uploads (
                id INTEGER PRIMARY KEY,
                texture_id INTEGER NOT NULL REFERENCES texture_records(id) ON DELETE CASCADE,
                source_hmd TEXT NOT NULL,
                upload_order INTEGER NOT NULL,
                image_index INTEGER NOT NULL,
                pixel_x INTEGER NOT NULL,
                pixel_y INTEGER NOT NULL,
                pixel_w_words INTEGER NOT NULL,
                pixel_height INTEGER NOT NULL,
                pixels_offset INTEGER NOT NULL,
                has_clut INTEGER NOT NULL,
                clut_x INTEGER NOT NULL,
                clut_y INTEGER NOT NULL,
                clut_w INTEGER NOT NULL,
                clut_h INTEGER NOT NULL,
                clut_offset INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS polygon_results (
                stage TEXT NOT NULL,
                room TEXT NOT NULL,
                model TEXT NOT NULL,
                group_index INTEGER NOT NULL,
                group_kind TEXT NOT NULL,
                polygon_index INTEGER NOT NULL,
                status TEXT NOT NULL,
                resolution_scope TEXT,
                owner TEXT,
                texture_index INTEGER,
                palette_row INTEGER,
                normalized_uvs TEXT,
                reason TEXT,
                selected_texture_id INTEGER REFERENCES texture_records(id),
                donor_stage TEXT,
                donor_room TEXT,
                target_texture_path TEXT,
                target_material_name TEXT,
                candidate_audit TEXT,
                PRIMARY KEY(stage, room, model, group_index, polygon_index)
            );
            CREATE TABLE IF NOT EXISTS catalog_events (
                id INTEGER PRIMARY KEY,
                stage TEXT NOT NULL,
                room TEXT NOT NULL,
                event TEXT NOT NULL,
                details_json TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS protect_v2_resolved_polygon_update
            BEFORE UPDATE ON polygon_results
            WHEN OLD.status IN ('v2_resolved_loose','v2_resolved_atlas','non_textured')
            BEGIN
                SELECT RAISE(ABORT, 'V2-resolved and non-textured polygon records are immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS protect_v2_resolved_polygon_delete
            BEFORE DELETE ON polygon_results
            WHEN OLD.status IN ('v2_resolved_loose','v2_resolved_atlas','non_textured')
            BEGIN
                SELECT RAISE(ABORT, 'V2-resolved and non-textured polygon records are immutable');
            END;
            """
        )
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()

    def register_room(
        self,
        stage: str,
        room: str,
        room_order: int,
        models: list,
        texture_sources: list,
        owner_to_file: dict[str, str],
        archive_by_file: dict[str, str],
        vram_audit: dict,
        manifest_path: str,
    ) -> list[dict]:
        self.db.execute(
            "INSERT OR REPLACE INTO rooms(stage,room,room_order,status,manifest_path) VALUES(?,?,?,?,?)",
            (stage, room, room_order, "exported_v2", manifest_path),
        )
        models_by_name = {model.filename: model for model in models}
        model_audit = {
            item.get("source_hmd"): item
            for item in vram_audit.get("models", [])
        }
        registered = []
        seen = set()

        def add_record(owner: str, source_kind: str, source_file: str, raw: bytes,
                       entry, texture_kind: str, model_name: Optional[str] = None):
            identity = (texture_kind, owner, int(entry.index))
            if identity in seen:
                return
            seen.add(identity)
            if source_file not in archive_by_file:
                return
            archive_path = archive_by_file[source_file]
            room_output_rel = Path(f"STAGE{stage}") / room
            rel_png = room_output_rel / v2_texture_relative_path(owner, entry.index, 0)
            png_abs = self.output_root / rel_png
            png_hash = hashlib.sha256(png_abs.read_bytes()).hexdigest() if png_abs.is_file() else None

            payload = None
            construction = None
            if texture_kind == "atlas":
                pixel_size = entry.w_words * entry.h * 2
                page = raw[entry.pixels_offset:entry.pixels_offset + pixel_size]
                if len(page) != pixel_size:
                    raise ValueError(f"Truncated V2 atlas page {owner}:{entry.index}")
                palette_size = entry.clut_w * entry.clut_h * 2 if entry.has_clut else 0
                palette = raw[entry.clut_offset:entry.clut_offset + palette_size] if palette_size else b""
                if len(palette) != palette_size:
                    raise ValueError(f"Truncated V2 atlas CLUT {owner}:{entry.index}")
                payload = page + palette
                model = models_by_name.get(model_name or owner.removeprefix("PCVRAM__"))
                report = model_audit.get(model.filename, {}) if model is not None else {}
                construction = {
                    "method": "V2.reconstruct_hmd_vram_pages",
                    "source_hmd": model.filename if model is not None else model_name,
                    "page": {
                        "x_words": int(entry.x), "y": int(entry.y),
                        "width_words": int(entry.w_words), "height": int(entry.h),
                        "bpp": int(entry.bpp),
                    },
                    "clut": {
                        "present": bool(entry.has_clut),
                        "x": int(entry.clut_x), "y": int(entry.clut_y),
                        "width": int(entry.clut_w), "height": int(entry.clut_h),
                    },
                    "upload_order": [
                        {
                            "image_index": int(image.index),
                            "pixels": [int(image.x), int(image.y), int(image.w_words), int(image.h)],
                            "pixels_offset": int(image.pixels_offset),
                            "clut": ([int(image.clut_x), int(image.clut_y),
                                      int(image.clut_w), int(image.clut_h)] if image.has_clut else None),
                            "clut_offset": int(image.clut_offset) if image.has_clut else None,
                        }
                        for image in (model.images if model is not None else [])
                    ],
                    "image_upload_count": report.get("image_uploads"),
                    "clut_upload_count": report.get("clut_uploads"),
                    "overlap_word_writes": report.get("overlap_word_writes"),
                }

            values = (
                stage, room, room_order, texture_kind, owner, source_kind,
                source_file, archive_path, int(entry.index), int(entry.bpp),
                int(entry.x), int(entry.y), int(entry.w_words), int(entry.h),
                int(entry.pixels_offset), 1 if entry.has_clut else 0,
                int(entry.clut_x), int(entry.clut_y), int(entry.clut_w),
                int(entry.clut_h), int(entry.clut_offset), rel_png.as_posix(),
                png_hash, payload, json.dumps(construction) if construction else None,
            )
            insert_sql = (
                "INSERT OR IGNORE INTO texture_records("
                "stage,room,room_order,texture_kind,owner,source_kind,source_file,archive_path,"
                "image_index,bpp,x,y,w_words,height,pixels_offset,has_clut,clut_x,clut_y,"
                "clut_w,clut_h,clut_offset,png_path,png_sha256,payload,construction_json"
                ") VALUES(" + ",".join("?" for _ in values) + ")"
            )
            self.db.execute(insert_sql, values)
            row = self.db.execute(
                "SELECT id FROM texture_records WHERE stage=? AND room=? AND texture_kind=? AND owner=? AND image_index=?",
                (stage, room, texture_kind, owner, int(entry.index)),
            ).fetchone()
            texture_id = int(row["id"])
            registered.append({"id": texture_id, "kind": texture_kind, "owner": owner,
                               "image_index": int(entry.index), "source_file": source_file})

            if texture_kind == "atlas" and model is not None:
                self.db.execute("DELETE FROM atlas_uploads WHERE texture_id=?", (texture_id,))
                for upload_order, image in enumerate(model.images):
                    self.db.execute(
                        """INSERT INTO atlas_uploads(
                            texture_id,source_hmd,upload_order,image_index,pixel_x,pixel_y,
                            pixel_w_words,pixel_height,pixels_offset,has_clut,clut_x,clut_y,
                            clut_w,clut_h,clut_offset
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (texture_id, model.filename, upload_order, int(image.index),
                         int(image.x), int(image.y), int(image.w_words), int(image.h),
                         int(image.pixels_offset), 1 if image.has_clut else 0,
                         int(image.clut_x), int(image.clut_y), int(image.clut_w),
                         int(image.clut_h), int(image.clut_offset)),
                    )
            return registered[-1]

        # Geometry-HMD image records remain individual loose textures too.
        for model in models:
            relative = owner_to_file.get(model.filename)
            if relative is None:
                continue
            for entry in model.images:
                add_record(model.filename, "geometry_hmd", relative, model.raw,
                           entry, "loose", model.filename)

        # The exact V2 source list includes room TIM/sidecar images and the
        # reconstructed per-HMD TPAGE pages. Do not replace either category.
        for source in texture_sources:
            texture_kind = "atlas" if source.kind == "VRAM page" else "loose"
            model_name = source.filename.removeprefix("PCVRAM__") if texture_kind == "atlas" else None
            if texture_kind == "atlas":
                source_file = owner_to_file.get(model_name or "")
            else:
                source_file = None
                for base_owner, relative in owner_to_file.items():
                    if source.filename == base_owner + "__TIM" or source.filename == base_owner + "__HMD_IMAGES":
                        source_file = relative
                        break
            if source_file is None:
                continue
            for entry in source.images:
                add_record(source.filename, source.kind, source_file,
                           source.raw, entry, texture_kind, model_name)

        # Record the first-pass V2 assignment for every polygon. These rows are
        # not reconsidered by recovery; only status='unresolved' is eligible.
        for model in models:
            for group_index, (group, polygons) in enumerate(model.polygons_by_group):
                for polygon_index, poly in enumerate(polygons):
                    if not getattr(poly, "textured", True):
                        status = "non_textured"
                    elif poly.material_index is None:
                        status = "unresolved"
                    else:
                        status = "v2_resolved_atlas" if poly.texture_resolution_scope == "hmd_vram_page" else "v2_resolved_loose"
                    owner = poly.material_owner if poly.material_index is not None else None
                    texture_id = None
                    if owner is not None:
                        row = self.db.execute(
                            "SELECT id FROM texture_records WHERE stage=? AND room=? AND texture_kind=? AND owner=? AND image_index=?",
                            (stage, room, "atlas" if status == "v2_resolved_atlas" else "loose", owner, int(poly.material_index)),
                        ).fetchone()
                        if row:
                            texture_id = int(row["id"])
                    self.db.execute(
                        """INSERT OR REPLACE INTO polygon_results(
                            stage,room,model,group_index,group_kind,polygon_index,status,
                            resolution_scope,owner,texture_index,palette_row,normalized_uvs,
                            reason,selected_texture_id
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (stage, room, model.filename, group_index, group.kind, polygon_index,
                         status, poly.texture_resolution_scope, owner,
                         int(poly.material_index) if poly.material_index is not None else None,
                         int(poly.palette_row) if poly.material_index is not None else None,
                         json.dumps([list(uv) for uv in poly.normalized_uvs]) if poly.normalized_uvs else None,
                         poly.texture_resolution_error, texture_id),
                    )
                    if texture_id is not None:
                        rel = Path(f"STAGE{stage}") / room / v2_texture_relative_path(
                            owner, int(poly.material_index), int(poly.palette_row)
                        )
                        png_path = self.output_root / rel
                        if png_path.is_file():
                            digest = hashlib.sha256(png_path.read_bytes()).hexdigest()
                            self.db.execute(
                                """INSERT OR REPLACE INTO texture_exports(
                                    texture_id,target_stage,target_room,palette_row,
                                    path_relative,png_sha256,resolution_source
                                ) VALUES(?,?,?,?,?,?,?)""",
                                (texture_id, stage, room, int(poly.palette_row),
                                 rel.as_posix(), digest, "v2_first_pass"),
                            )
        self.db.execute(
            "INSERT INTO catalog_events(stage,room,event,details_json) VALUES(?,?,?,?)",
            (stage, room, "v2_room_catalogued", json.dumps({
                "texture_records_added": len(registered),
                "geometry_hmd_count": len(models),
                "v2_texture_sources": [{"owner": s.filename, "kind": s.kind,
                                         "images": len(s.images)} for s in texture_sources],
            })),
        )
        self.db.commit()
        return registered

    def pending_rows(self, stage: Optional[str] = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM polygon_results WHERE status='unresolved'"
        args: tuple = ()
        if stage is not None:
            sql += " AND stage=?"
            args = (stage,)
        sql += " ORDER BY rowid"
        return list(self.db.execute(sql, args))


    def external_upload_banks(self) -> list[dict]:
        """Return each original external TIM/HMD-image upload bank exactly once."""
        rows = self.db.execute(
            """SELECT DISTINCT stage,room,room_order,owner,source_kind,
                              source_file,archive_path
                 FROM texture_records
                WHERE texture_kind='loose'
                  AND source_kind IN ('TIM','HMD images','geometry_hmd')
                ORDER BY room_order,source_file,source_kind,owner"""
        )
        return [dict(row) for row in rows]

    def register_reconstructed_atlas(
        self, bank: dict, source, upload_images: list, audit: dict
    ) -> int:
        """Persist a VRAM page rebuilt from one external source bank."""
        stage, room = bank["stage"], bank["room"]
        room_order = int(bank["room_order"])
        owner = source.filename
        model_report = (audit.get("models") or [{}])[0]
        upload_order = [
            {
                "image_index": int(image.index),
                "pixels": [int(image.x), int(image.y), int(image.w_words), int(image.h)],
                "pixels_offset": int(image.pixels_offset),
                "clut": ([int(image.clut_x), int(image.clut_y),
                          int(image.clut_w), int(image.clut_h)] if image.has_clut else None),
                "clut_offset": int(image.clut_offset) if image.has_clut else None,
            }
            for image in upload_images
        ]
        registered = 0

        for entry in source.images:
            page_size = int(entry.w_words) * int(entry.h) * 2
            page = source.raw[entry.pixels_offset:entry.pixels_offset + page_size]
            if len(page) != page_size:
                raise ValueError(f"Truncated reconstructed VRAM page {owner}:{entry.index}")
            palette_size = int(entry.clut_w) * int(entry.clut_h) * 2 if entry.has_clut else 0
            palette = (
                source.raw[entry.clut_offset:entry.clut_offset + palette_size]
                if palette_size else b""
            )
            if len(palette) != palette_size:
                raise ValueError(f"Truncated reconstructed VRAM CLUT {owner}:{entry.index}")
            payload = page + palette
            construction = {
                "method": "V3.reconstruct_hmd_vram_pages_from_external_upload_bank",
                "source_file": bank["source_file"],
                "source_kind": bank["source_kind"],
                "source_stage": stage,
                "source_room": room,
                "vram_bank_owner": bank["owner"],
                "page": {
                    "x_words": int(entry.x), "y": int(entry.y),
                    "width_words": int(entry.w_words), "height": int(entry.h),
                    "bpp": int(entry.bpp),
                },
                "clut": {
                    "present": bool(entry.has_clut),
                    "x": int(entry.clut_x), "y": int(entry.clut_y),
                    "width": int(entry.clut_w), "height": int(entry.clut_h),
                },
                "upload_order": upload_order,
                "image_upload_count": model_report.get("image_uploads"),
                "clut_upload_count": model_report.get("clut_uploads"),
                "overlap_word_writes": model_report.get("overlap_word_writes"),
                "resolved_polygons": model_report.get("resolved_polygons"),
            }
            png_relative = (
                Path(f"STAGE{stage}") / room /
                v2_texture_relative_path(owner, int(entry.index), 0)
            )
            values = (
                stage, room, room_order, "atlas", owner,
                f"{bank['source_kind']} VRAM page", bank["source_file"],
                bank["archive_path"], int(entry.index), int(entry.bpp),
                int(entry.x), int(entry.y), int(entry.w_words), int(entry.h),
                0, 1 if entry.has_clut else 0, int(entry.clut_x),
                int(entry.clut_y), int(entry.clut_w), int(entry.clut_h),
                page_size if entry.has_clut else 0, png_relative.as_posix(),
                None, payload, json.dumps(construction),
            )
            self.db.execute(
                """INSERT OR IGNORE INTO texture_records(
                    stage,room,room_order,texture_kind,owner,source_kind,
                    source_file,archive_path,image_index,bpp,x,y,w_words,height,
                    pixels_offset,has_clut,clut_x,clut_y,clut_w,clut_h,
                    clut_offset,png_path,png_sha256,payload,construction_json
                ) VALUES(""" + ",".join("?" for _ in values) + ")",
                values,
            )
            row = self.db.execute(
                """SELECT id FROM texture_records
                    WHERE stage=? AND room=? AND texture_kind='atlas'
                      AND owner=? AND image_index=?""",
                (stage, room, owner, int(entry.index)),
            ).fetchone()
            texture_id = int(row["id"])
            self.db.execute("DELETE FROM atlas_uploads WHERE texture_id=?", (texture_id,))
            for order, image in enumerate(upload_images):
                self.db.execute(
                    """INSERT INTO atlas_uploads(
                        texture_id,source_hmd,upload_order,image_index,pixel_x,pixel_y,
                        pixel_w_words,pixel_height,pixels_offset,has_clut,clut_x,clut_y,
                        clut_w,clut_h,clut_offset
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        texture_id, bank["source_file"], order, int(image.index),
                        int(image.x), int(image.y), int(image.w_words), int(image.h),
                        int(image.pixels_offset), 1 if image.has_clut else 0,
                        int(image.clut_x), int(image.clut_y), int(image.clut_w),
                        int(image.clut_h), int(image.clut_offset),
                    ),
                )
            registered += 1

        self.db.execute(
            "INSERT INTO catalog_events(stage,room,event,details_json) VALUES(?,?,?,?)",
            (stage, room, "external_vram_bank_reconstructed", json.dumps({
                "source_file": bank["source_file"],
                "source_kind": bank["source_kind"],
                "upload_image_count": len(upload_images),
                "atlas_page_count": registered,
                "audit": audit.get("models", [{}])[0] if audit.get("models") else audit,
            })),
        )
        self.db.commit()
        return registered

    def candidate_rows(self, stage: Optional[str] = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT * FROM texture_records "
            "WHERE NOT (texture_kind='atlas' AND source_kind='VRAM page')"
        )
        args: tuple = ()
        if stage is not None:
            sql += " AND stage=?"
            args = (stage,)
        sql += " ORDER BY room_order,id"
        return list(self.db.execute(sql, args))

    def _candidate_png(self, row: sqlite3.Row, entry, palette_row: int) -> bytes:
        if row["texture_kind"] == "atlas":
            payload = bytes(row["payload"] or b"")
            page_size = int(entry.w_words) * int(entry.h) * 2
            expected = page_size + (int(entry.clut_w) * int(entry.clut_h) * 2 if entry.has_clut else 0)
            if len(payload) != expected:
                raise ValueError(f"Atlas payload size mismatch: {row['owner']}:{row['image_index']}")
            local_entry = shared.ImageEntry(
                int(entry.index), int(entry.x), int(entry.y), int(entry.w_words), int(entry.h),
                0, int(entry.clut_x), int(entry.clut_y), int(entry.clut_w), int(entry.clut_h),
                page_size if entry.has_clut else 0, bool(entry.has_clut), int(entry.bpp),
            )
            raw = payload
            palette_row = 0
            entry_to_export = local_entry
        else:
            archive = self.output_root / row["archive_path"]
            if not archive.is_file():
                raise FileNotFoundError(f"Archived loose texture source is missing: {archive}")
            raw = archive.read_bytes()
            entry_to_export = entry
        with tempfile.TemporaryDirectory(prefix="pcv3-texture-") as temp:
            png = Path(temp) / "texture.png"
            shared.export_image(raw, entry_to_export, palette_row, png)
            return png.read_bytes()

    def find_match(self, polygon, stage: Optional[str] = None) -> dict:
        """Find exact V2-lookup matches without storing thousands of irrelevant misses."""
        clut_x, clut_y = shared.decode_clut_xy(polygon.clut)
        _page_x, _page_y, depth = shared.decode_tpage(polygon.tpage)
        if depth not in (0, 1, 2):
            return {
                "status": "unresolved",
                "reason": f"unsupported_texture_depth_{depth}",
                "attempts": [],
                "candidate_count_tested": 0,
                "lookup_candidate_count": 0,
            }

        where = []
        args = []
        if stage is not None:
            where.append("stage=?")
            args.append(stage)
        if depth in (0, 1):
            where.extend([
                "bpp=?",
                "has_clut=1",
                "clut_x=?",
                "clut_y<=?",
                "(clut_y + clut_h)>?",
            ])
            args.extend([4 if depth == 0 else 8, clut_x, clut_y, clut_y])
        else:
            where.extend(["bpp=16", "has_clut=0"])
        sql = "SELECT * FROM texture_records WHERE " + " AND ".join(where)
        sql += " ORDER BY room_order,id"
        rows = list(self.db.execute(sql, tuple(args)))

        matches = []
        attempts = []
        lookup_candidate_count = 0
        for row in rows:
            entry = make_entry(row)
            try:
                owner, image_index, palette_row, normalized_uvs = resolve_polygon_texture_wrapped(
                    polygon, [(row["owner"], entry)]
                )
            except ValueError:
                # Non-matching records are intentionally not duplicated in the
                # audit. The source inventory is already preserved in the catalog.
                continue

            lookup_candidate_count += 1
            try:
                png_bytes = self._candidate_png(row, entry, palette_row)
                digest = polygon_pixel_signature(png_bytes, entry, polygon)
            except (OSError, ValueError, IndexError) as exc:
                attempts.append({
                    "texture_id": int(row["id"]),
                    "owner": owner,
                    "kind": row["texture_kind"],
                    "source_file": row["source_file"],
                    "status": "candidate_payload_error",
                    "error": str(exc),
                })
                continue

            matches.append({
                "row": row,
                "entry": entry,
                "owner": owner,
                "image_index": image_index,
                "palette_row": palette_row,
                "normalized_uvs": tuple(normalized_uvs),
                "png_bytes": png_bytes,
                "fingerprint": digest,
            })
            attempts.append({
                "texture_id": int(row["id"]),
                "owner": owner,
                "kind": row["texture_kind"],
                "source_file": row["source_file"],
                "status": "matched",
                "palette_row": palette_row,
                "polygon_pixel_fingerprint": digest,
                "normalized_uvs": [list(uv) for uv in normalized_uvs],
            })

        audit_counts = {
            "candidate_count_tested": len(rows),
            "lookup_candidate_count": lookup_candidate_count,
            "pixel_match_count": len(matches),
        }
        if not matches:
            reason = (
                "candidate_payload_error"
                if attempts else
                "no_v2_image_or_page_matches_tpage_clut_uv"
            )
            return {
                "status": "unresolved",
                "reason": reason,
                "attempts": attempts,
                **audit_counts,
            }

        equivalence = {item["fingerprint"] for item in matches}
        if len(equivalence) != 1:
            return {
                "status": "unresolved",
                "reason": "ambiguous_global_texture_candidates",
                "attempts": attempts,
                **audit_counts,
            }

        # Preserve a genuine standalone texture when its sampled pixels are
        # equivalent to a reconstructed VRAM page.
        chosen = sorted(matches, key=lambda item: (
            0 if item["row"]["texture_kind"] == "loose" else 1,
            int(item["row"]["room_order"]),
            int(item["row"]["id"]),
        ))[0]
        return {
            "status": "resolved",
            "match": chosen,
            "attempts": attempts,
            "equivalent_candidate_count": len(matches),
            "equivalence": "all decoded RGBA texels inside the polygon UV footprint match",
            **audit_counts,
        }

    def record_texture_export(self, texture_id: int, target_stage: str,
                              target_room: str, palette_row: int,
                              relative_path: Path, png_bytes: bytes,
                              resolution_source: str) -> None:
        digest = hashlib.sha256(png_bytes).hexdigest()
        self.db.execute(
            """INSERT OR REPLACE INTO texture_exports(
                texture_id,target_stage,target_room,palette_row,path_relative,
                png_sha256,resolution_source
            ) VALUES(?,?,?,?,?,?,?)""",
            (texture_id, target_stage, target_room, palette_row,
             (Path(f"STAGE{target_stage}") / target_room / relative_path).as_posix(),
             digest, resolution_source),
        )
        self.db.commit()

    def update_unresolved_attempt(self, stage: str, room: str, model: str,
                                  group_index: int, polygon_index: int,
                                  audit: list[dict], reason: str) -> None:
        self.db.execute(
            """UPDATE polygon_results SET candidate_audit=?,reason=?
                WHERE stage=? AND room=? AND model=? AND group_index=?
                AND polygon_index=? AND status='unresolved'""",
            (json.dumps(audit), reason, stage, room, model,
             group_index, polygon_index),
        )
        self.db.commit()

    def update_recovered_polygon(self, stage: str, room: str, model: str,
                                  group_index: int, polygon_index: int,
                                  texture_id: int, owner: str, image_index: int,
                                  palette_row: int, normalized_uvs, donor_stage: str,
                                  donor_room: str, target_texture_path: str,
                                  target_material_name: str, audit: list[dict]) -> None:
        self.db.execute(
            """UPDATE polygon_results SET status='recovered_global',resolution_scope=?,
                owner=?,texture_index=?,palette_row=?,normalized_uvs=?,reason=NULL,
                selected_texture_id=?,donor_stage=?,donor_room=?,target_texture_path=?,
                target_material_name=?,candidate_audit=?
                WHERE stage=? AND room=? AND model=? AND group_index=? AND polygon_index=?
                AND status='unresolved'""",
            ("global_" + str(self.db.execute(
                "SELECT texture_kind FROM texture_records WHERE id=?", (texture_id,)
            ).fetchone()[0]), owner, image_index, palette_row,
             json.dumps([list(uv) for uv in normalized_uvs]), texture_id,
             donor_stage, donor_room, target_texture_path, target_material_name,
             json.dumps(audit), stage, room,
             model, group_index, polygon_index),
        )
        self.db.commit()

    def unresolved_count(self) -> int:
        return int(self.db.execute(
            "SELECT COUNT(*) FROM polygon_results WHERE status='unresolved'"
        ).fetchone()[0])

    def export_tables(self) -> dict[str, str]:
        """Write human-readable CSV tables alongside the canonical SQLite DB."""
        paths = {
            "texture_catalog": self.output_root / "texture_catalog.csv",
            "texture_correspondence": self.output_root / "texture_correspondence.csv",
            "atlas_assembly": self.output_root / "atlas_assembly.csv",
        }

        def write_query(path: Path, sql: str) -> None:
            cursor = self.db.execute(sql)
            fieldnames = [column[0] for column in cursor.description]
            with path.open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                for row in cursor:
                    writer.writerow(dict(row))

        write_query(
            paths["texture_catalog"],
            """SELECT id AS texture_id,stage,room,room_order,texture_kind,
                      owner,source_kind,source_file,archive_path,image_index,bpp,
                      x AS vram_x_words,y AS vram_y,w_words,height,
                      has_clut,clut_x,clut_y,clut_w,clut_h,png_path,png_sha256,
                      construction_json
                 FROM texture_records ORDER BY room_order,id""",
        )
        write_query(
            paths["texture_correspondence"],
            """SELECT p.stage,p.room,p.model,p.group_index,p.group_kind,p.polygon_index,
                      p.status,p.resolution_scope,p.reason,
                      p.selected_texture_id AS texture_id,
                      t.texture_kind,t.owner,t.source_kind,t.source_file,t.archive_path,
                      t.image_index,t.bpp,t.x AS vram_x_words,t.y AS vram_y,
                      t.w_words,t.height,t.clut_x,t.clut_y,t.clut_w,t.clut_h,
                      p.palette_row,p.normalized_uvs,p.donor_stage,p.donor_room,
                      COALESCE(p.target_texture_path,e.path_relative) AS assigned_texture_path,
                      p.target_material_name,e.png_sha256 AS assigned_png_sha256,
                      p.candidate_audit,t.construction_json
                 FROM polygon_results p
                 LEFT JOIN texture_records t ON t.id=p.selected_texture_id
                 LEFT JOIN texture_exports e
                   ON e.texture_id=p.selected_texture_id
                  AND e.target_stage=p.stage AND e.target_room=p.room
                  AND e.palette_row=COALESCE(p.palette_row,0)
                 ORDER BY p.stage,p.room,p.model,p.group_index,p.polygon_index""",
        )
        write_query(
            paths["atlas_assembly"],
            """SELECT t.id AS texture_id,t.stage,t.room,t.owner,t.source_file,
                      t.archive_path,t.image_index,t.bpp,
                      t.x AS atlas_page_x_words,t.y AS atlas_page_y,
                      t.w_words AS atlas_page_width_words,t.height AS atlas_page_height,
                      t.clut_x AS atlas_clut_x,t.clut_y AS atlas_clut_y,
                      t.clut_w AS atlas_clut_width,t.clut_h AS atlas_clut_height,
                      u.source_hmd,u.upload_order,u.image_index AS upload_image_index,
                      u.pixel_x,u.pixel_y,u.pixel_w_words,u.pixel_height,
                      u.pixels_offset,u.has_clut,u.clut_x AS upload_clut_x,
                      u.clut_y AS upload_clut_y,u.clut_w AS upload_clut_width,
                      u.clut_h AS upload_clut_height,u.clut_offset,
                      t.construction_json
                 FROM atlas_uploads u
                 JOIN texture_records t ON t.id=u.texture_id
                 ORDER BY t.room_order,t.id,u.upload_order""",
        )
        return {name: path.name for name, path in paths.items()}

    def summary(self) -> dict:
        counts = {
            row["texture_kind"]: row["count"]
            for row in self.db.execute(
                "SELECT texture_kind,COUNT(*) AS count FROM texture_records GROUP BY texture_kind"
            )
        }
        statuses = {
            row["status"]: row["count"]
            for row in self.db.execute(
                "SELECT status,COUNT(*) AS count FROM polygon_results GROUP BY status"
            )
        }
        return {
            "database": str(self.path),
            "rooms": int(self.db.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]),
            "texture_records": counts,
            "polygon_statuses": statuses,
            "unresolved_polygons": self.unresolved_count(),
            "atlas_upload_rows": int(self.db.execute("SELECT COUNT(*) FROM atlas_uploads").fetchone()[0]),
            "texture_export_rows": int(self.db.execute("SELECT COUNT(*) FROM texture_exports").fetchone()[0]),
        }


def append_v2_material(mtl_path: Path, owner: str, image_index: int,
                       palette_row: int, texture_relative: Path) -> str:
    name = material_name(owner, image_index, palette_row)
    existing = mtl_path.read_text(encoding="utf-8") if mtl_path.exists() else ""
    marker = f"newmtl {name}"
    relative = texture_relative.as_posix()
    if marker in existing.splitlines():
        # A prior definition must point to the same V2-style texture path.
        lines = existing.splitlines()
        for i, line in enumerate(lines):
            if line == marker:
                block = lines[i:i + 12]
                expected = f"map_Kd ../{relative}"
                if expected not in block:
                    raise ValueError(f"Existing material {name} points at a different texture")
                return name
    additions = [
        marker, "Ka 1.0 1.0 1.0", "Kd 1.0 1.0 1.0", "Ks 0.0 0.0 0.0",
        "d 1.0", f"map_Kd ../{relative}", f"map_d -imfchan a ../{relative}", "",
    ]
    with mtl_path.open("a", encoding="utf-8") as stream:
        stream.write("\n" + "\n".join(additions))
    return name


def materialize_v2_texture(
    catalog: TextureCatalog,
    match: dict,
    room_output: Path,
    logical_room_root: Optional[Path] = None,
    output_prefix: Path = Path(),
) -> tuple[Path, str]:
    """Materialize under the requested workspace while recording its real room path."""
    row = match["row"]
    owner = row["owner"]
    image_index = int(match["image_index"])
    palette_row = int(match["palette_row"])
    relative = v2_texture_relative_path(owner, image_index, palette_row)
    destination = room_output / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    data = match["png_bytes"]
    digest = hashlib.sha256(data).hexdigest()
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise FileExistsError(f"Refusing to replace existing recovery texture path: {destination}")
    else:
        with destination.open("xb") as stream:
            stream.write(data)

    logical_root = logical_room_root or room_output
    stage = logical_root.parent.name.removeprefix("STAGE")
    room = logical_root.name
    catalog.record_texture_export(
        int(row["id"]), stage, room, palette_row, output_prefix / relative,
        data, "v3_unresolved_recovery",
    )
    material = append_v2_material(
        room_output / "geometry" / f"Room_{room}.mtl",
        owner, image_index, palette_row, relative,
    )
    return output_prefix / relative, material

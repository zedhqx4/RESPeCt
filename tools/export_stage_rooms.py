#!/usr/bin/env python3
"""Export RESPeCt PS1 stage-room HMD geometry and embedded textures to OBJ/MTL.

The source archive is a B/STGBG*.BIN file from the USA PS1 disc. Segment
locations and CRCs are read from port/src/mods/tables/modfs_pc.h in this repo.
No PC-version files or third-party Python packages are required.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
import zlib
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Stage-room HMDs use the room primitive-group directory. These are the
# four layouts verified for that directory; do not mix in door unit IDs here.
ROOM_PRIMITIVES = {
    0x51: {"kind": "FT4", "stride": 24, "index_offsets": (14, 18, 20, 22),
           "uv_offsets": (4, 8, 12, 16), "clut_offset": 6, "tpage_offset": 10},
    0x55: {"kind": "GT4", "stride": 36, "index_offsets": (26, 30, 32, 34),
           "uv_offsets": (16, 20, 24, 28), "clut_offset": 18, "tpage_offset": 22},
    0x4D: {"kind": "GT3", "stride": 28, "index_offsets": (22, 24, 26),
           "uv_offsets": (12, 16, 20), "clut_offset": 14, "tpage_offset": 18},
    0x49: {"kind": "FT3", "stride": 20, "index_offsets": (14, 16, 18),
           "uv_offsets": (4, 8, 12), "clut_offset": 6, "tpage_offset": 10},
}

# Door HMDs use category-0 descriptors inside per-model unit chains. Their
# primitive ID namespace includes additional libgs drivers not used by the
# room-level group-directory scanner above.
DOOR_PRIMITIVES = {
    **ROOM_PRIMITIVES,
    0x08: {"kind": "F3L", "stride": 12, "index_offsets": (6, 8, 10),
           "uv_offsets": (), "textured": False},
    0x10: {"kind": "F4L", "stride": 16, "index_offsets": (6, 8, 10, 12),
           "uv_offsets": (), "textured": False},
    0x11: {"kind": "FT4L", "stride": 24, "index_offsets": (16, 18, 20, 22),
           "uv_offsets": (0, 4, 8, 12), "clut_offset": 2, "tpage_offset": 6},
    0x15: {"kind": "GT4L", "stride": 28, "index_offsets": (14, 18, 22, 26),
           "uv_offsets": (0, 4, 8, 12), "clut_offset": 2, "tpage_offset": 6},
    0x50: {"kind": "F4_DIV", "stride": 12, "index_offsets": (4, 6, 8, 10),
           "uv_offsets": (), "textured": False},
    0x54: {"kind": "G4_DIV", "stride": 24, "index_offsets": (16, 18, 20, 22),
           "uv_offsets": (), "textured": False},
}

# Backwards-compatible name for callers that operate on stage-room HMDs.
PRIMITIVES = ROOM_PRIMITIVES

TABLE_RE = re.compile(
    r'\{\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*(\d+)u\s*,\s*(\d+)u\s*,\s*0x([0-9A-Fa-f]+)u\s*\}'
)


def u16(data: bytes, off: int) -> int:
    return struct.unpack_from("<H", data, off)[0]


def s16(data: bytes, off: int) -> int:
    return struct.unpack_from("<h", data, off)[0]


def u32(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def checked_slice(data: bytes, off: int, size: int, what: str) -> bytes:
    if off < 0 or size < 0 or off + size > len(data):
        raise ValueError(f"{what}: range 0x{off:X}..0x{off+size:X} exceeds source size 0x{len(data):X}")
    return data[off:off + size]


@dataclass(frozen=True)
class Segment:
    path: str
    disc_file: str
    offset: int
    size: int
    crc32: int


@dataclass
class PrimitiveGroup:
    kind: str
    raw_type: int
    count: int
    start: int
    stride: int
    descriptor_offset: int


@dataclass
class ImageEntry:
    index: int
    x: int
    y: int
    w_words: int
    h: int
    pixels_offset: int
    clut_x: int
    clut_y: int
    clut_w: int
    clut_h: int
    clut_offset: int
    has_clut: bool
    bpp_override: Optional[int] = None

    @property
    def bpp(self) -> int:
        if self.bpp_override is not None:
            return self.bpp_override
        if not self.has_clut:
            return 16
        return 4 if self.clut_w == 16 else 8

    @property
    def pixels_per_word(self) -> int:
        return {4: 4, 8: 2, 16: 1}[self.bpp]

    @property
    def width(self) -> int:
        return self.w_words * self.pixels_per_word


@dataclass
class Polygon:
    kind: str
    vertex_indices: tuple[int, ...]
    uvs: tuple[tuple[int, int], ...]
    clut: int
    tpage: int
    material_owner: Optional[str] = None
    material_index: Optional[int] = None
    palette_row: int = 0
    normalized_uvs: tuple[tuple[float, float], ...] = ()
    textured: bool = True
    texture_resolution_error: Optional[str] = None


@dataclass
class HmdModel:
    filename: str
    raw: bytes
    sections: list[list[int]]
    groups: list[PrimitiveGroup]
    unsupported_groups: list[dict]
    vertices: list[tuple[int, int, int]]
    images: list[ImageEntry]
    polygons_by_group: list[tuple[PrimitiveGroup, list[Polygon]]]


@dataclass
class TextureSource:
    filename: str
    kind: str
    raw: bytes
    images: list[ImageEntry]


def parse_modfs_table(table_path: Path) -> list[Segment]:
    text = table_path.read_text(encoding="utf-8")
    result = []
    for path, disc, offset, size, crc in TABLE_RE.findall(text):
        result.append(Segment(path, disc, int(offset), int(size), int(crc, 16)))
    if not result:
        raise ValueError(f"No resource entries found in RESPeCt table: {table_path}")
    return result


def extract_segments(archive: bytes, archive_path: Path, table: list[Segment],
                    disc_file: Optional[str] = None) -> list[tuple[Segment, bytes]]:
    basename = archive_path.name.lower()
    if disc_file:
        wanted = disc_file.replace("\\", "/").strip("/").lower()
        matched = [s for s in table
                   if s.disc_file.replace("\\", "/").strip("/").lower() == wanted]
    else:
        matched = [s for s in table if s.disc_file.lower().split("/")[-1] == basename]
    if not matched:
        label = disc_file or archive_path.name
        raise ValueError(
            f"No indexed resource segments in modfs_pc.h refer to {label}. "
            "Use the matching PS1 disc archive."
        )
    out = []
    for seg in matched:
        raw = checked_slice(archive, seg.offset, seg.size, seg.path)
        actual = zlib.crc32(raw) & 0xFFFFFFFF
        if actual != seg.crc32:
            raise ValueError(
                f"CRC mismatch for {seg.path}: expected {seg.crc32:08X}, got {actual:08X}. "
                "The archive may not be the USA SLUS-01087 disc revision."
            )
        out.append((seg, raw))
    return out


def stage_code_from_path(path: str) -> str:
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    if (len(parts) < 3 or parts[0].upper() != "STAGE" or
            not parts[1].upper().startswith("STAGE")):
        raise ValueError(f"Not a stage-scoped resource path: {path}")
    return parts[1]


def room_code_from_path(path: str) -> tuple[str, str]:
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    stage = stage_code_from_path(path)
    if len(parts) < 4:
        raise ValueError(f"Not a room-scoped stage resource path: {path}")
    return stage, parts[-2]


def is_room_mesh_segment(seg: Segment) -> bool:
    stem = Path(seg.path).stem.upper()
    room = Path(seg.path).parent.name.upper()
    return (Path(seg.path).suffix.upper() == ".HMD" and
            stem.startswith(room + "_") and len(stem) > len(room) + 1)


def parse_pointer_sections(data: bytes) -> list[list[int]]:
    """Resolve the pointer sections described by the HMD root (+0x08)."""
    if len(data) < 0x20 or u32(data, 0) != 0x50:
        raise ValueError("Not a supported HMD: missing 0x50 HMD header marker")
    header_word_offset = u32(data, 8)
    header = header_word_offset * 4
    if header + 4 > len(data):
        raise ValueError("HMD pointer-header offset is outside the file")
    header_count = u32(data, header)
    if not 1 <= header_count <= 16:
        raise ValueError(f"Unexpected HMD pointer-header count: {header_count}")
    cursor = header + 4
    sections: list[list[int]] = []
    for _ in range(header_count):
        if cursor + 4 > len(data):
            raise ValueError("Truncated HMD pointer-header list")
        count = u32(data, cursor)
        cursor += 4
        if not 1 <= count <= 32 or cursor + count * 4 > len(data):
            raise ValueError(f"Invalid HMD section-pointer count: {count}")
        current = []
        for _ in range(count):
            word = u32(data, cursor)
            cursor += 4
            if not word & 0x80000000:
                raise ValueError("HMD section pointer is not marked with bit 31")
            offset = (word & 0x7FFFFFFF) * 4
            if offset >= len(data):
                raise ValueError(f"HMD section pointer 0x{offset:X} is outside the file")
            current.append(offset)
        sections.append(current)
    return sections


def parse_primitive_groups(data: bytes, sections: list[list[int]]) -> tuple[list[PrimitiveGroup], list[dict]]:
    if not sections or len(sections[0]) < 3:
        raise ValueError("HMD does not contain the geometry pointer section")
    primitive_base, vertex_base, normal_base = sections[0][:3]
    if normal_base <= vertex_base or (normal_base - vertex_base) % 8:
        raise ValueError("HMD vertex section has an unexpected size")
    vertex_count = (normal_base - vertex_base) // 8

    # The HMD group directory is a marked count followed by 12-byte
    # {type, count/flags, word-offset} descriptors before primitive records.
    candidate_tables: list[tuple[list[PrimitiveGroup], list[dict]]] = []
    scan_start = min(sections[0][0], 0x1000)
    for marker in range(0x20, scan_start - 4, 4):
        marked_count = u32(data, marker)
        if not (marked_count & 0x80000000):
            continue
        count = marked_count & 0x7FFFFFFF
        if not 1 <= count <= 64:
            continue
        desc_start = marker + 4
        if desc_start + count * 12 > primitive_base:
            continue
        groups: list[PrimitiveGroup] = []
        unsupported: list[dict] = []
        valid = True
        for i in range(count):
            at = desc_start + i * 12
            raw_type = u32(data, at)
            spec = ROOM_PRIMITIVES.get(raw_type & 0xFFFF)
            count_word = u32(data, at + 4)
            word_offset = u32(data, at + 8)
            if not (count_word & 0x80000000):
                valid = False
                break
            poly_count = (count_word >> 16) & 0x7FFF
            start = primitive_base + word_offset * 4
            if poly_count <= 0 or start < primitive_base or start >= len(data):
                valid = False
                break
            # Non-mesh HMD groups (e.g. 0x10, 0x0D, 0x11) are recorded and
            # skipped rather than guessed as polygon data.
            if spec is None:
                unsupported.append({"raw_type": f"0x{raw_type:08X}",
                                    "count": poly_count,
                                    "record_offset": start,
                                    "note": "non-mesh HMD group skipped"})
                continue
            end = start + poly_count * spec["stride"]
            if end > len(data):
                valid = False
                break
            groups.append(PrimitiveGroup(spec["kind"], raw_type, poly_count,
                                         start, spec["stride"], at))
        if valid and groups:
            candidate_tables.append((groups, unsupported))
    if not candidate_tables:
        raise ValueError("Could not locate a supported HMD primitive-group directory")
    groups, unsupported = max(candidate_tables,
                               key=lambda item: (len(item[0]), sum(x.count for x in item[0])))

    for group in groups:
        spec = next(v for v in ROOM_PRIMITIVES.values() if v["kind"] == group.kind)
        for i in range(group.count):
            rec = group.start + i * group.stride
            for off in spec["index_offsets"]:
                index = u16(data, rec + off)
                if index >= vertex_count:
                    raise ValueError(
                        f"{group.kind} polygon {i} at 0x{rec:X} references vertex {index}, "
                        f"but the HMD has {vertex_count} vertices"
                    )
    return groups, unsupported


def parse_hmd_images(data: bytes) -> list[ImageEntry]:
    """Port of modfs_pictures.inc's scan of all HMD image primitives."""
    entries: list[ImageEntry] = []
    n = len(data)
    off = 12
    while off + 8 <= n:
        raw_type = u32(data, off)
        count_word = u32(data, off + 4)
        count = (count_word >> 16) & 0x7FFF
        has_clut = bool(raw_type & 1)
        per_entry = 24 if has_clut else 12
        if ((raw_type & ~1) != 0x02000000 or
                not (u32(data, off - 4) & 0x80000000) or
                not (count_word & 0x80000000) or
                not 1 <= count <= 1024 or
                off + 8 + count * per_entry > n):
            off += 4
            continue
        header_word_offset = u32(data, off - 8)
        found = False
        section_offsets = [0, 0]
        for header in range(off - 16, -1, -4):
            if (u32(data, header) != 0x50 or u32(data, header + 4) != 0 or
                    header + header_word_offset * 4 + 12 > n):
                continue
            pointer_header = header + header_word_offset * 4
            if u32(data, pointer_header) != 1 + int(has_clut):
                continue
            found = True
            for j in range(1 + int(has_clut)):
                word = u32(data, pointer_header + 4 + 4 * j)
                if not (word & 0x80000000):
                    found = False
                    break
                section_offsets[j] = header + (word & 0x7FFFFFFF) * 4
            if found:
                break
        if not found:
            off += 4
            continue
        first_index = len(entries)
        valid = True
        for i in range(count):
            e = off + 8 + i * per_entry
            x, y, w, h = u16(data, e), u16(data, e + 2), u16(data, e + 4), u16(data, e + 6)
            pixel_offset = section_offsets[0] + u32(data, e + 8) * 4
            if not (w and h and x + w <= 1024 and y + h <= 512 and
                    pixel_offset + w * h * 2 <= n):
                valid = False
                break
            if has_clut:
                cx, cy, cw, ch = (u16(data, e + 12), u16(data, e + 14),
                                  u16(data, e + 16), u16(data, e + 18))
                clut_offset = section_offsets[1] + u32(data, e + 20) * 4
                if (cw not in (16, 256) or not ch or cx + cw > 1024 or cy + ch > 512 or
                        clut_offset + cw * ch * 2 > n):
                    valid = False
                    break
            else:
                cx = cy = cw = ch = clut_offset = 0
            entries.append(ImageEntry(len(entries), x, y, w, h, pixel_offset,
                                      cx, cy, cw, ch, clut_offset, has_clut))
        if not valid:
            del entries[first_index:]
            off += 4
        else:
            # Keep scanning: some HMDs contain more than one image primitive block.
            off += 8 + count * per_entry
    return entries



def parse_tim_image(data: bytes, offset: int, index: int) -> tuple[ImageEntry, int]:
    """Parse one standard PlayStation TIM image at an absolute byte offset."""
    checked_slice(data, offset, 8, f"TIM {index} header")
    if u32(data, offset) != 0x10:
        raise ValueError(f"TIM {index}: missing 0x10 TIM magic at 0x{offset:X}")
    flags = u32(data, offset + 4)
    depth_code = flags & 0x07
    bpp = {0: 4, 1: 8, 2: 16}.get(depth_code)
    if bpp is None:
        raise ValueError(f"TIM {index}: unsupported pixel depth code {depth_code}")
    has_clut = bool(flags & 0x08)
    cursor = offset + 8

    if has_clut:
        checked_slice(data, cursor, 12, f"TIM {index} CLUT block header")
        clut_size = u32(data, cursor)
        if clut_size < 12 or cursor + clut_size > len(data):
            raise ValueError(f"TIM {index}: invalid CLUT block size {clut_size}")
        clut_x, clut_y, clut_w, clut_h = struct.unpack_from("<4H", data, cursor + 4)
        clut_offset = cursor + 12
        required_clut_bytes = clut_w * clut_h * 2
        if (not clut_w or not clut_h or clut_size < 12 + required_clut_bytes or
                clut_x + clut_w > 1024 or clut_y + clut_h > 512):
            raise ValueError(f"TIM {index}: invalid CLUT rectangle or payload")
        checked_slice(data, clut_offset, required_clut_bytes, f"TIM {index} CLUT pixels")
        cursor += clut_size
    else:
        clut_x = clut_y = clut_w = clut_h = clut_offset = 0

    checked_slice(data, cursor, 12, f"TIM {index} image block header")
    image_size = u32(data, cursor)
    image_x, image_y, image_w_words, image_h = struct.unpack_from("<4H", data, cursor + 4)
    pixel_offset = cursor + 12
    required_image_bytes = image_w_words * image_h * 2
    if (image_size < 12 + required_image_bytes or cursor + image_size > len(data) or
            not image_w_words or not image_h or
            image_x + image_w_words > 1024 or image_y + image_h > 512):
        raise ValueError(f"TIM {index}: invalid image rectangle, size, or pixel payload")
    checked_slice(data, pixel_offset, required_image_bytes, f"TIM {index} image pixels")

    if has_clut and ((bpp == 4 and clut_w != 16) or (bpp == 8 and clut_w != 256)):
        raise ValueError(f"TIM {index}: CLUT width does not match {bpp}-bpp mode")
    if bpp == 16 and has_clut:
        raise ValueError(f"TIM {index}: 16-bpp TIM unexpectedly declares a CLUT")
    entry = ImageEntry(
        index, image_x, image_y, image_w_words, image_h, pixel_offset,
        clut_x, clut_y, clut_w, clut_h, clut_offset, has_clut, bpp
    )
    return entry, cursor + image_size


def parse_tim_container(data: bytes, scan_fallback: bool = True) -> list[ImageEntry]:
    """Read a TIM, an offset-table bank, or standard TIMs embedded at any byte offset."""
    if len(data) < 8:
        return []

    # Fast path for a standalone TIM. If bytes follow the first valid block,
    # keep scanning: wrappers may concatenate multiple TIMs without an index.
    if u32(data, 0) == 0x10:
        try:
            entry, standalone_end = parse_tim_image(data, 0, 0)
            if standalone_end == len(data):
                return [entry]
            if not scan_fallback:
                return [entry]
        except (ValueError, struct.error):
            pass

    # Common RESPeCt banks store a count followed by absolute byte offsets.
    count = u32(data, 0)
    table_end = 4 + count * 4
    if 1 <= count <= 4096 and table_end <= len(data):
        offsets = [u32(data, 4 + i * 4) for i in range(count)]
        if (offsets == sorted(offsets) and len(set(offsets)) == len(offsets) and
                offsets[0] >= table_end and all(0 <= off <= len(data) - 8 for off in offsets)):
            entries = []
            valid = True
            for i, off in enumerate(offsets):
                try:
                    entry, end = parse_tim_image(data, off, i)
                except (ValueError, struct.error):
                    valid = False
                    break
                next_limit = offsets[i + 1] if i + 1 < len(offsets) else len(data)
                if end > next_limit:
                    valid = False
                    break
                entries.append(entry)
            if valid and len(entries) == count:
                return entries

    if not scan_fallback:
        return []

    # TIM starts are not guaranteed to be 4-byte aligned in all wrappers.
    # Search the byte signature directly, then validate the complete TIM block.
    # Advancing to end after a valid block avoids mistaking pixel/CLUT data for
    # nested TIM headers; invalid signatures advance by one byte.
    entries = []
    cursor = 0
    signature = b"\x10\x00\x00\x00"
    while cursor + 8 <= len(data):
        offset = data.find(signature, cursor)
        if offset < 0:
            break
        try:
            entry, end = parse_tim_image(data, offset, len(entries))
        except (ValueError, struct.error):
            cursor = offset + 1
            continue
        entries.append(entry)
        cursor = max(end, offset + 4)
    return entries

def discover_texture_source(filename: str, raw: bytes, scan_fallback: bool = True,
                            allow_hmd_images: bool = True) -> Optional[TextureSource]:
    """Recognize texture data in a room resource without guessing its filename."""
    tim_images = parse_tim_container(raw, scan_fallback=scan_fallback)
    if tim_images:
        return TextureSource(filename, "TIM", raw, tim_images)
    if allow_hmd_images:
        # Some HMD side-resources (camera/actors/props) also carry image primitives.
        hmd_images = parse_hmd_images(raw)
        if hmd_images:
            return TextureSource(filename, "HMD images", raw, hmd_images)
    return None


def decode_ps1_color(word: int) -> tuple[int, int, int, int]:
    r5, g5, b5 = word & 31, (word >> 5) & 31, (word >> 10) & 31
    alpha = 0 if word == 0 else 255
    return (r5 * 255 // 31, g5 * 255 // 31, b5 * 255 // 31, alpha)


def png_chunk(tag: bytes, payload: bytes) -> bytes:
    body = tag + payload
    return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def write_rgba_png(path: Path, width: int, height: int, rgba: bytes) -> None:
    if len(rgba) != width * height * 4:
        raise ValueError("PNG pixel buffer size does not match dimensions")
    raw = b"".join(b"\x00" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))
    png = (b"\x89PNG\r\n\x1a\n" +
           png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
           png_chunk(b"IDAT", zlib.compress(raw, 9)) +
           png_chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def export_image(data: bytes, entry: ImageEntry, palette_row: int, path: Path) -> tuple[int, int]:
    pixels = checked_slice(data, entry.pixels_offset, entry.w_words * entry.h * 2,
                           f"HMD image {entry.index} pixel data")
    width, height = entry.width, entry.h
    rgba = bytearray(width * height * 4)
    palette: list[tuple[int, int, int, int]] = []
    if entry.has_clut:
        if not 0 <= palette_row < entry.clut_h:
            raise ValueError(f"Invalid CLUT row {palette_row} for HMD image {entry.index}")
        clut_offset = entry.clut_offset + palette_row * entry.clut_w * 2
        clut_bytes = checked_slice(data, clut_offset, entry.clut_w * 2,
                                   f"HMD image {entry.index} CLUT")
        palette = [decode_ps1_color(u16(clut_bytes, i * 2)) for i in range(entry.clut_w)]

    for y in range(height):
        row = pixels[y * entry.w_words * 2:(y + 1) * entry.w_words * 2]
        for x in range(width):
            if entry.bpp == 4:
                byte = row[x // 2]
                color = palette[(byte >> ((x & 1) * 4)) & 0x0F]
            elif entry.bpp == 8:
                color = palette[row[x]]
            else:
                color = decode_ps1_color(struct.unpack_from("<H", row, x * 2)[0])
            dst = (y * width + x) * 4
            rgba[dst:dst + 4] = bytes(color)
    write_rgba_png(path, width, height, bytes(rgba))
    return width, height


def decode_clut_xy(clut: int) -> tuple[int, int]:
    return ((clut & 0x3F) * 16, (clut >> 6) & 0x1FF)


def decode_tpage(tpage: int) -> tuple[int, int, int]:
    return (tpage & 0x0F) * 64, ((tpage >> 4) & 1) * 256, (tpage >> 7) & 3


class AmbiguousTextureMatch(ValueError):
    """More than one image satisfies the complete CLUT/TPAGE/UV constraints."""


def resolve_polygon_texture(
    poly: Polygon,
    images: list[tuple[str, ImageEntry]],
) -> tuple[str, int, int, tuple[tuple[float, float], ...]]:
    clut_x, clut_y = decode_clut_xy(poly.clut)
    page_x, page_y, depth = decode_tpage(poly.tpage)
    ppx_by_depth = {0: 4, 1: 2, 2: 1}
    expected_bpp = {0: 4, 1: 8, 2: 16}
    palette_width_by_depth = {0: 16, 1: 256}
    if depth not in ppx_by_depth:
        raise ValueError(f"Unsupported PS1 texture depth {depth} (TPAGE=0x{poly.tpage:04X})")

    pixels_per_word = ppx_by_depth[depth]
    expected_palette_width = palette_width_by_depth.get(depth)
    candidates = []
    clut_matches_outside_uv = []

    for owner, entry in images:
        if entry.bpp != expected_bpp[depth]:
            continue

        if expected_palette_width is None:
            if entry.has_clut:
                continue
            palette_row = 0
        else:
            if (not entry.has_clut or entry.clut_w != expected_palette_width or
                    entry.clut_x != clut_x or
                    not (entry.clut_y <= clut_y < entry.clut_y + entry.clut_h)):
                continue
            palette_row = clut_y - entry.clut_y

        coords = []
        out_of_bounds = []
        for u, v in poly.uvs:
            word_x = page_x + (u // pixels_per_word)
            local_x = (word_x - entry.x) * pixels_per_word + (u % pixels_per_word)
            local_y = page_y + v - entry.y
            # UVs are texel coordinates: the last valid index is width-1/height-1.
            if not (0 <= local_x < entry.width and 0 <= local_y < entry.h):
                out_of_bounds.append((u, v, local_x, local_y))
                continue
            coords.append((local_x / entry.width, 1.0 - local_y / entry.h))

        if out_of_bounds:
            clut_matches_outside_uv.append({
                "owner": owner,
                "image_index": entry.index,
                "image_rect": [entry.x, entry.y, entry.width, entry.h],
                "clut_rect": (
                    [entry.clut_x, entry.clut_y, entry.clut_w, entry.clut_h]
                    if entry.has_clut else None
                ),
                "out_of_bounds_uvs": out_of_bounds,
            })
            continue

        candidates.append((
            owner, entry.index, palette_row, tuple(coords),
            entry.width * entry.h, entry,
        ))

    if len(candidates) == 1:
        return candidates[0][:4]

    if len(candidates) > 1:
        descriptions = [
            f"{owner}[{index}] rect=({entry.x},{entry.y},{entry.width},{entry.h}) "
            f"CLUT=({entry.clut_x},{entry.clut_y},{entry.clut_w},{entry.clut_h})"
            for owner, index, _row, _uv, _area, entry in candidates
        ]
        raise AmbiguousTextureMatch(
            f"Ambiguous texture mapping for CLUT ({clut_x},{clut_y}), "
            f"TPAGE=0x{poly.tpage:04X}, UV={poly.uvs}: {len(candidates)} images match; "
            "refusing to choose by image area. Candidates: " + "; ".join(descriptions)
        )

    if clut_matches_outside_uv:
        descriptions = [
            f"{item['owner']}[{item['image_index']}] rect={tuple(item['image_rect'])} "
            f"out_of_bounds={item['out_of_bounds_uvs']}"
            for item in clut_matches_outside_uv
        ]
        raise ValueError(
            f"CLUT ({clut_x},{clut_y}) matches image palette(s), but polygon UVs "
            f"fall outside their image rectangles: " + "; ".join(descriptions)
        )

    depth_label = expected_bpp[depth]
    raise ValueError(
        f"No image matches CLUT ({clut_x},{clut_y}), TPAGE=0x{poly.tpage:04X} "
        f"({depth_label}-bpp), UV={poly.uvs}"
    )


def resolve_room_textures(
    models: list[HmdModel],
    texture_sources: Optional[list[TextureSource]] = None,
    fallback_texture_sources: Optional[list[TextureSource]] = None,
) -> list[dict]:
    """Resolve local room/stage textures, then optional disc-wide TIM sources.

    A unique complete CLUT/TPAGE/UV match is required. Ambiguous local matches
    are never hidden by a fallback bank or ranked by image area.
    """
    texture_sources = texture_sources or []
    fallback_texture_sources = fallback_texture_sources or []
    local_catalog = (
        [(model.filename, image) for model in models for image in model.images] +
        [(source.filename, image)
         for source in texture_sources for image in source.images]
    )
    fallback_catalog = [
        (source.filename, image)
        for source in fallback_texture_sources for image in source.images
    ]
    unresolved: list[dict] = []

    for model in models:
        for group, polygons in model.polygons_by_group:
            for polygon_index, poly in enumerate(polygons):
                if not getattr(poly, "textured", True):
                    continue

                resolution_error = None
                try:
                    match = resolve_polygon_texture(poly, local_catalog)
                except AmbiguousTextureMatch as exc:
                    resolution_error = exc
                except ValueError as local_error:
                    if fallback_catalog:
                        try:
                            match = resolve_polygon_texture(poly, fallback_catalog)
                        except ValueError as fallback_error:
                            resolution_error = fallback_error
                        else:
                            resolution_error = None
                    else:
                        resolution_error = local_error

                if resolution_error is not None:
                    poly.texture_resolution_error = str(resolution_error)
                    clut_x, clut_y = decode_clut_xy(poly.clut)
                    page_x, page_y, depth = decode_tpage(poly.tpage)
                    unresolved.append({
                        "model": model.filename,
                        "group_kind": group.kind,
                        "polygon_index": polygon_index,
                        "clut_raw": f"0x{poly.clut:04X}",
                        "clut_xy": [clut_x, clut_y],
                        "tpage_raw": f"0x{poly.tpage:04X}",
                        "tpage_decoded": {
                            "page_x": page_x,
                            "page_y": page_y,
                            "depth": depth,
                        },
                        "uvs": [list(uv_pair) for uv_pair in poly.uvs],
                        "reason": str(resolution_error),
                    })
                    continue

                owner, index, palette_row, uv = match
                poly.texture_resolution_error = None
                poly.material_owner = owner
                poly.material_index = index
                poly.palette_row = palette_row
                poly.normalized_uvs = uv

    return unresolved

def parse_polygons(
    data: bytes,
    groups: list[PrimitiveGroup],
    sections: list[list[int]],
    primitive_specs: Optional[dict[int, dict]] = None,
) -> tuple[list[tuple[PrimitiveGroup, list[Polygon]]], list[tuple[int, int, int]]]:
    """Decode polygon records using the format-specific primitive namespace.

    Room HMDs use ROOM_PRIMITIVES. Door HMD model-unit chains must explicitly
    pass DOOR_PRIMITIVES; the two descriptor namespaces are not interchangeable.
    """
    primitive_specs = primitive_specs or ROOM_PRIMITIVES
    vertex_base, normal_base = sections[0][1], sections[0][2]
    vertex_count = (normal_base - vertex_base) // 8
    vertices = [(s16(data, vertex_base + i * 8),
                 s16(data, vertex_base + i * 8 + 2),
                 s16(data, vertex_base + i * 8 + 4)) for i in range(vertex_count)]
    polygons_by_group = []
    for group in groups:
        spec = primitive_specs.get(group.raw_type & 0xFFFF)
        if spec is None:
            raise ValueError(
                f"No primitive layout for {group.kind} type 0x{group.raw_type & 0xFFFF:04X}"
            )
        polygons = []
        for i in range(group.count):
            rec = group.start + i * group.stride
            indices = tuple(u16(data, rec + off) for off in spec["index_offsets"])
            textured = spec.get("textured", True)
            uvs = (tuple((data[rec + off], data[rec + off + 1])
                         for off in spec["uv_offsets"]) if textured else ())
            clut = u16(data, rec + spec["clut_offset"]) if textured else 0
            tpage = u16(data, rec + spec["tpage_offset"]) if textured else 0
            polygons.append(Polygon(group.kind, indices, uvs, clut, tpage,
                                    textured=textured))
        polygons_by_group.append((group, polygons))
    return polygons_by_group, vertices


def parse_hmd(filename: str, data: bytes) -> HmdModel:
    sections = parse_pointer_sections(data)
    groups, unsupported_groups = parse_primitive_groups(data, sections)
    images = parse_hmd_images(data)
    polygons_by_group, vertices = parse_polygons(data, groups, sections)
    return HmdModel(filename, data, sections, groups, unsupported_groups,
                    vertices, images, polygons_by_group)


def resolve_room_textures(models: list[HmdModel],
                          texture_sources: Optional[list[TextureSource]] = None,
                          fallback_texture_sources: Optional[list[TextureSource]] = None) -> list[dict]:
    """Resolve local room/stage textures first, then optional disc-wide TIM sources."""
    texture_sources = texture_sources or []
    fallback_texture_sources = fallback_texture_sources or []
    local_catalog = ([(model.filename, image) for model in models for image in model.images] +
                     [(source.filename, image)
                      for source in texture_sources for image in source.images])
    fallback_catalog = [(source.filename, image)
                        for source in fallback_texture_sources for image in source.images]
    unresolved: list[dict] = []
    for model in models:
        for group, polygons in model.polygons_by_group:
            for polygon_index, poly in enumerate(polygons):
                if not getattr(poly, "textured", True):
                    continue
                try:
                    owner, index, palette_row, uv = resolve_polygon_texture(poly, local_catalog)
                except ValueError as local_error:
                    if fallback_catalog:
                        try:
                            owner, index, palette_row, uv = resolve_polygon_texture(poly, fallback_catalog)
                        except ValueError as fallback_error:
                            poly.texture_resolution_error = str(fallback_error)
                        else:
                            poly.texture_resolution_error = None
                            poly.material_owner = owner
                            poly.material_index = index
                            poly.palette_row = palette_row
                            poly.normalized_uvs = uv
                            continue
                    else:
                        poly.texture_resolution_error = str(local_error)

                    clut_x, clut_y = decode_clut_xy(poly.clut)
                    page_x, page_y, depth = decode_tpage(poly.tpage)
                    unresolved.append({
                        "model": model.filename,
                        "group_kind": group.kind,
                        "polygon_index": polygon_index,
                        "clut_raw": f"0x{poly.clut:04X}",
                        "clut_xy": [clut_x, clut_y],
                        "tpage_raw": f"0x{poly.tpage:04X}",
                        "tpage_decoded": {
                            "page_x": page_x,
                            "page_y": page_y,
                            "depth": depth,
                        },
                        "uvs": [list(uv_pair) for uv_pair in poly.uvs],
                        "reason": poly.texture_resolution_error,
                    })
                    continue
                poly.material_owner = owner
                poly.material_index = index
                poly.palette_row = palette_row
                poly.normalized_uvs = uv
    return unresolved


def quad_triangles(poly: Polygon, inward: bool = True) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    """Split a quad over the 1-2 diagonal; preserve per-corner UV references.

    For HMD corner order q0,q1,q2,q3 the outward pair is q0,q1,q2 and
    q1,q3,q2. With source indices [0,1,3,2], that is [0,1,3] + [1,2,3].
    """
    order = [(0, 1, 2), (1, 3, 2)]
    if inward:
        order = [(a, c, b) for a, b, c in order]
    return [(tuple(poly.vertex_indices[i] for i in tri), tri) for tri in order]


def triangle_face(poly: Polygon, inward: bool = True) -> tuple[tuple[int, ...], tuple[int, ...]]:
    order = (0, 2, 1) if inward else (0, 1, 2)
    return tuple(poly.vertex_indices[i] for i in order), order


def write_mtl(path: Path, material_names: set[tuple[str, int]],
              texture_paths: dict[tuple[str, int, int], str]) -> None:
    lines = ["# HMD textures extracted from PS1 VRAM image primitives.",
             "# Zero RGB555 texels are transparent; PS1 STP blend modes are not reconstructed.", ""]
    for hmd_key, tex_index in sorted(material_names):
        palettes = sorted(k[2] for k in texture_paths if k[0] == hmd_key and k[1] == tex_index)
        for row in palettes:
            name = f"{Path(hmd_key).stem}_tex_{tex_index:02d}" + (f"_pal_{row:02d}" if row else "")
            rel = texture_paths[(hmd_key, tex_index, row)].replace("\\", "/")
            lines += [f"newmtl {name}", "Ka 1.0 1.0 1.0", "Kd 1.0 1.0 1.0",
                      "Ks 0.0 0.0 0.0", "d 1.0", f"map_Kd ../{rel}",
                      f"map_d -imfchan a ../{rel}", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def export_room(room: str, stage: str, models: list[HmdModel], output_root: Path,
                rotation_x: int = 180, face_direction: str = "inward",
                texture_sources: Optional[list[TextureSource]] = None) -> dict:
    if face_direction not in ("inward", "outward"):
        raise ValueError("face_direction must be 'inward' or 'outward'")
    inward = face_direction == "inward"
    room_root = output_root / f"STAGE{stage}" / room
    geom_dir = room_root / "geometry"
    textures_root = room_root / "textures"
    # Remove only PNGs previously generated by this exporter. Preserve unrelated
    # user files and folders; stale exported images must not survive a re-export.
    if textures_root.is_dir():
        for stale_png in textures_root.rglob("tex_*.png"):
            if re.fullmatch(r"tex_\d+(?:_pal_\d+)?\.png", stale_png.name, re.IGNORECASE):
                stale_png.unlink()
        for directory in sorted(
            (path for path in textures_root.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts), reverse=True
        ):
            try:
                directory.rmdir()
            except OSError:
                pass
        try:
            textures_root.rmdir()
        except OSError:
            pass
    texture_paths: dict[tuple[str, int, int], str] = {}
    material_names: set[tuple[str, int]] = set()
    texture_sources = texture_sources or []

    # Export only image entries (and CLUT rows) actually referenced by this room.
    used_image_rows: dict[tuple[str, int], set[int]] = defaultdict(set)
    for model in models:
        for _group, polygons in model.polygons_by_group:
            for poly in polygons:
                if poly.material_index is None:
                    continue
                owner = poly.material_owner or model.filename
                used_image_rows[(owner, poly.material_index)].add(poly.palette_row)

    available_image_sources = [(model.filename, model.raw, model.images) for model in models]
    available_image_sources.extend((source.filename, source.raw, source.images)
                                   for source in texture_sources)
    image_sources = []
    exported_image_keys = set()
    used_external_owners = set()
    for owner, source_data, entries in available_image_sources:
        selected_entries = [
            entry for entry in entries
            if used_image_rows.get((owner, entry.index))
        ]
        if not selected_entries:
            continue
        image_sources.append((owner, source_data, selected_entries))
        if owner not in {model.filename for model in models}:
            used_external_owners.add(owner)
        tex_dir = room_root / "textures" / Path(owner).stem
        for image_entry in selected_entries:
            material_names.add((owner, image_entry.index))
            rows = sorted(used_image_rows[(owner, image_entry.index)])
            for row in rows:
                if image_entry.has_clut and not 0 <= row < image_entry.clut_h:
                    raise ValueError(
                        f"Resolved CLUT row {row} is outside {owner} image {image_entry.index}"
                    )
                if not image_entry.has_clut and row != 0:
                    raise ValueError(
                        f"Non-paletted image {owner}:{image_entry.index} has unexpected palette row {row}"
                    )
                suffix = f"_pal_{row:02d}" if row else ""
                filename = f"tex_{image_entry.index:02d}{suffix}.png"
                export_image(source_data, image_entry, row, tex_dir / filename)
                rel = Path("textures") / Path(owner).stem / filename
                texture_paths[(owner, image_entry.index, row)] = rel.as_posix()
                exported_image_keys.add((owner, image_entry.index, row))

    textured_name = f"Room_{room}_textured.obj"
    geometry_name = f"Room_{room}_geometry.obj"
    mtl_name = f"Room_{room}.mtl"
    textured_lines = [f"# RESPeCt PS1 stage {stage}, room {room}",
                      "# Vertex positions include the corrective X=180 degree rotation.",
                      "# Face winding defaults to inward.", f"mtllib {mtl_name}", ""]
    geometry_lines = [f"# RESPeCt PS1 stage {stage}, room {room}",
                      "# Geometry-only companion to the textured OBJ.", ""]
    obj_vertex_base = 0
    vt_index = 1
    total_quads = total_source_tris = total_out_tris = total_uv = 0
    diagnostic_materials: OrderedDict[str, dict] = OrderedDict()
    needs_non_textured_material = False

    for model in models:
        model_name = Path(model.filename).stem
        textured_lines += [f"o {model_name}"]
        geometry_lines += [f"o {model_name}"]
        for x, y, z in model.vertices:
            if rotation_x % 360 == 180:
                y, z = -y, -z
            elif rotation_x % 360 == 0:
                pass
            elif rotation_x % 360 == 90:
                y, z = -z, y
            elif rotation_x % 360 == 270:
                y, z = z, -y
            else:
                radians = math.radians(rotation_x)
                y, z = (y * math.cos(radians) - z * math.sin(radians),
                        y * math.sin(radians) + z * math.cos(radians))
            line = f"v {x:.6f} {y:.6f} {z:.6f}"
            textured_lines.append(line)
            geometry_lines.append(line)
        textured_lines.append("")
        geometry_lines.append("")

        for group, polygons in model.polygons_by_group:
            by_material: OrderedDict[tuple, list[tuple[int, Polygon]]] = OrderedDict()
            for polygon_index, poly in enumerate(polygons):
                owner = poly.material_owner or model.filename
                material_index = poly.material_index if poly.material_index is not None else -1
                is_textured = getattr(poly, "textured", True)
                if material_index >= 0:
                    key = (owner, material_index, poly.palette_row, 0, 0, True)
                    material_names.add((owner, material_index))
                elif is_textured:
                    # Keep separate buckets for each original PS1 texture lookup.
                    key = (owner, -1, poly.palette_row, poly.clut, poly.tpage, True)
                else:
                    key = (owner, -1, 0, 0, 0, False)
                by_material.setdefault(key, []).append((polygon_index, poly))

            for (owner, material_index, palette_row, clut_raw, tpage_raw,
                 is_textured), group_polys in by_material.items():
                owner_stem = Path(owner).stem
                if material_index >= 0:
                    material_name = (
                        f"{owner_stem}_tex_{material_index:02d}" +
                        (f"_pal_{palette_row:02d}" if palette_row else "")
                    )
                    group_label = f"{model_name}_{group.kind}_tex_{material_index:02d}_from_{owner_stem}"
                elif is_textured:
                    clut_x, clut_y = decode_clut_xy(clut_raw)
                    page_x, page_y, depth = decode_tpage(tpage_raw)
                    material_name = (
                        f"DIAG_MISSING_CLUT_{clut_x:03d}_{clut_y:03d}_"
                        f"TPAGE_{tpage_raw:04X}"
                    )
                    group_label = f"{model_name}_{group.kind}_{material_name}"
                    info = diagnostic_materials.setdefault(material_name, {
                        "name": material_name,
                        "purpose": "texture lookup unresolved; diagnostic placeholder only",
                        "clut_raw": f"0x{clut_raw:04X}",
                        "clut_xy": [clut_x, clut_y],
                        "tpage_raw": f"0x{tpage_raw:04X}",
                        "tpage_decoded": {
                            "page_x": page_x, "page_y": page_y, "depth": depth,
                        },
                        "polygon_count": 0,
                        "polygons": [],
                    })
                    info["polygon_count"] += len(group_polys)
                    info["polygons"].extend({
                        "model": model.filename,
                        "group": group.kind,
                        "polygon_index": polygon_index,
                        "raw_uvs": [list(pair) for pair in poly.uvs],
                    } for polygon_index, poly in group_polys)
                else:
                    material_name = "DIAG_NON_TEXTURED_GEOMETRY"
                    group_label = f"{model_name}_{group.kind}_NonTextured"
                    needs_non_textured_material = True

                textured_lines += [f"g {group_label}", f"usemtl {material_name}"]
                geometry_lines += [f"g {group_label}"]
                for _polygon_index, poly in group_polys:
                    local_vt = []
                    texture_resolved = (
                        getattr(poly, "textured", True) and
                        poly.material_index is not None
                    )
                    if texture_resolved:
                        for uu, vv in poly.normalized_uvs:
                            textured_lines.append(f"vt {uu:.8f} {vv:.8f}")
                            local_vt.append(vt_index)
                            vt_index += 1
                        total_uv += len(local_vt)
                    if len(poly.vertex_indices) == 4:
                        total_quads += 1
                        tri_specs = quad_triangles(poly, inward)
                    else:
                        total_source_tris += 1
                        tri_specs = [triangle_face(poly, inward)]
                    for vertex_indices, corner_indices in tri_specs:
                        v_tokens = [str(obj_vertex_base + index + 1) for index in vertex_indices]
                        if texture_resolved:
                            vt_tokens = [str(local_vt[index]) for index in corner_indices]
                            face_text = " ".join(f"{v}/{t}" for v, t in zip(v_tokens, vt_tokens))
                        else:
                            face_text = " ".join(v_tokens)
                        textured_lines.append("f " + face_text)
                        geometry_lines.append("f " + " ".join(v_tokens))
                        total_out_tris += 1
                textured_lines.append("")
                geometry_lines.append("")

    obj_vertex_base += len(model.vertices)

    mtl_material_paths = dict(texture_paths)
    write_mtl(geom_dir / mtl_name, material_names, mtl_material_paths)
    if diagnostic_materials or needs_non_textured_material:
        with (geom_dir / mtl_name).open("a", encoding="utf-8") as mtl:
            if diagnostic_materials:
                mtl.write(
                    "\n# Diagnostic placeholders: these are deliberately conspicuous; "
                    "replace with recovered PS1 textures when available.\n"
                )
            for material_name in diagnostic_materials:
                mtl.write(
                    f"\nnewmtl {material_name}\n"
                    "Ka 1.0 0.0 1.0\n"
                    "Kd 1.0 0.0 1.0\n"
                    "Ks 0.0 0.0 0.0\n"
                    "illum 1\n"
                    "d 1.0\n"
                )
            if needs_non_textured_material:
                mtl.write(
                    "\n# Geometry primitive without UV/texture data in the source.\n"
                    "newmtl DIAG_NON_TEXTURED_GEOMETRY\n"
                    "Ka 0.5 0.5 0.5\n"
                    "Kd 0.65 0.65 0.65\n"
                    "Ks 0.0 0.0 0.0\n"
                    "illum 1\n"
                    "d 1.0\n"
                )
    geom_dir.mkdir(parents=True, exist_ok=True)
    (geom_dir / textured_name).write_text("\n".join(textured_lines), encoding="utf-8")
    (geom_dir / geometry_name).write_text("\n".join(geometry_lines), encoding="utf-8")

    manifest = {
        "stage": stage,
        "room": room,
        "source_models": [{"file": m.filename, "vertices": len(m.vertices),
                           "groups": [{"kind": g.kind, "count": g.count, "stride": g.stride,
                                       "record_offset": g.start} for g in m.groups],
                           "unsupported_groups": m.unsupported_groups,
                           "images": len(m.images)} for m in models],
        "geometry": {"vertices": sum(len(m.vertices) for m in models),
                     "source_quads": total_quads, "source_triangles": total_source_tris,
                     "output_triangles": total_out_tris, "uv_corners": total_uv},
        "transform": {"rotation_x_degrees": rotation_x, "face_direction": face_direction,
                      "rotation_180_mapping": "(x,y,z) -> (x,-y,-z)" if rotation_x % 360 == 180 else None},
        "textures": {"images": len({(owner, image.index) for owner, _raw, entries in image_sources
                                           for image in entries}),
                     "exported_texture_files": len(exported_image_keys),
                     "image_inventory": [
                         {
                             "source": owner,
                             "image_index": image.index,
                             "image_rect": [image.x, image.y, image.width, image.h],
                             "clut_rect": (
                                 [image.clut_x, image.clut_y, image.clut_w, image.clut_h]
                                 if image.has_clut else None
                             ),
                         }
                         for owner, _raw, image_entries in image_sources
                         for image in image_entries
                     ],
                     "external_sources": [
                         {"file": source.filename, "kind": source.kind,
                          "size_bytes": len(source.raw),
                          "images_exported": len(next(
                              (entries for owner, _raw, entries in image_sources
                               if owner == source.filename), []
                          )),
                          "images_in_source": len(source.images)}
                         for source in texture_sources if source.filename in used_external_owners
                     ],
                     "materials_defined": len(material_names),
                     "materials_referenced": len({(p.material_owner, p.material_index)
                                                   for m in models for _g, ps in m.polygons_by_group
                                                   for p in ps if p.material_index is not None}),
                     "diagnostic_materials": list(diagnostic_materials.values()),
                     "unresolved_polygon_count": sum(
                         1 for m in models for _g, ps in m.polygons_by_group
                         for p in ps if p.texture_resolution_error
                     ),
                     "unresolved_polygons": [
                         {
                             "model": m.filename,
                             "group_kind": group.kind,
                             "polygon_index": index,
                             "clut_raw": f"0x{p.clut:04X}",
                             "tpage_raw": f"0x{p.tpage:04X}",
                             "uvs": [list(pair) for pair in p.uvs],
                             "reason": p.texture_resolution_error,
                         }
                         for m in models
                         for group, polygons in m.polygons_by_group
                         for index, p in enumerate(polygons)
                         if p.texture_resolution_error
                     ],
                     "alpha": "zero RGB555 texels transparent; PS1 STP blend modes remain approximate"},
        "files": {"textured_obj": f"geometry/{textured_name}",
                  "geometry_obj": f"geometry/{geometry_name}", "mtl": f"geometry/{mtl_name}"},
    }
    (room_root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def run_export(archive_path: Path, table_path: Path, output_root: Path,
               room_filter: Optional[str], rotation_x: int, face_direction: str,
               disc_file: Optional[str] = None,
               additional_texture_sources_by_room: Optional[
                   dict[tuple[str, str], list[TextureSource]]
               ] = None) -> list[dict]:
    archive = archive_path.read_bytes()
    table = parse_modfs_table(table_path)
    extracted = extract_segments(archive, archive_path, table, disc_file=disc_file)

    buckets: dict[tuple[str, str], list[tuple[Segment, bytes]]] = defaultdict(list)
    shared_by_stage: dict[str, list[tuple[Segment, bytes]]] = defaultdict(list)
    for seg, raw in extracted:
        try:
            stage_dir = stage_code_from_path(seg.path)
        except ValueError:
            continue
        try:
            _room_stage, room = room_code_from_path(seg.path)
        except ValueError:
            shared_by_stage[stage_dir.replace("STAGE", "")].append((seg, raw))
            continue
        if room_filter and room.upper() != room_filter.upper():
            continue
        buckets[(stage_dir.replace("STAGE", ""), room)].append((seg, raw))

    if not buckets:
        raise ValueError("No room-scoped HMD/resource entries matched this archive/filter")

    manifests = []
    failures = []
    additional_texture_sources_by_room = additional_texture_sources_by_room or {}
    for (stage, room), room_items in sorted(buckets.items()):
        model_items = [(seg, raw) for seg, raw in room_items if is_room_mesh_segment(seg)]
        if not model_items:
            continue
        # Stage-level banks (for example MORITIM.BIN/GAKETIM.BIN) can serve
        # several rooms and are searched after each room's own resources.
        all_items = room_items + shared_by_stage.get(stage, [])
        try:
            models = []
            for seg, raw in sorted(model_items, key=lambda x: x[0].path):
                filename = Path(seg.path).name
                model = parse_hmd(filename, raw)
                models.append(model)
                raw_dir = output_root / f"STAGE{stage}" / room / "raw_hmd"
                raw_dir.mkdir(parents=True, exist_ok=True)
                (raw_dir / filename).write_bytes(raw)

            model_paths = {seg.path for seg, _raw in model_items}
            texture_sources = []
            resource_records = []
            raw_resource_candidates = []
            for seg, raw in sorted(all_items, key=lambda x: x[0].path):
                if seg.path in model_paths:
                    continue
                filename = Path(seg.path).name
                suffix = Path(filename).suffix.upper()
                if suffix not in (".BIN", ".TIM", ".HMD") and "TIM" not in filename.upper():
                    continue
                owner_name = filename
                source = discover_texture_source(owner_name, raw)
                if source is None:
                    resource_records.append({
                        "file": seg.path, "size": len(raw),
                        "texture_images": 0, "recognized_as": None,
                        "used_by_room": False,
                    })
                    continue
                texture_sources.append(source)
                resource_records.append({
                    "file": seg.path, "size": len(raw),
                    "texture_images": len(source.images), "recognized_as": source.kind,
                    "used_by_room": False,
                })
                raw_resource_candidates.append((seg.path, filename, raw, source))

            disc_room_sources = additional_texture_sources_by_room.get(
                (stage.upper(), room.upper()), []
            )
            unresolved_textures = resolve_room_textures(
                models, texture_sources, disc_room_sources
            )
            used_texture_owners = {
                poly.material_owner
                for model in models
                for _group, polygons in model.polygons_by_group
                for poly in polygons
                if poly.material_index is not None
            }

            # Preserve raw resource evidence only when at least one polygon in
            # this room actually resolves to an image from that resource.
            raw_dir = output_root / f"STAGE{stage}" / room / "raw_resources"
            for seg_path, filename, raw, source in raw_resource_candidates:
                used = source.filename in used_texture_owners
                for record in resource_records:
                    if record["file"] == seg_path:
                        record["used_by_room"] = used
                        break
                if used:
                    raw_dir.mkdir(parents=True, exist_ok=True)
                    (raw_dir / filename).write_bytes(raw)

            all_texture_sources = texture_sources + disc_room_sources
            manifest = export_room(room, stage, models, output_root,
                                   rotation_x, face_direction, all_texture_sources)
            manifest["archive"] = archive_path.name
            manifest["archive_member"] = disc_file
            manifest["archive_size"] = len(archive)
            manifest["resource_segments"] = resource_records
            manifest["disc_scan_sources"] = [
                {"file": source.filename, "kind": source.kind,
                 "size_bytes": len(source.raw), "images": len(source.images),
                 "used_by_room": source.filename in used_texture_owners}
                for source in disc_room_sources
            ]
            manifest["validated_segments"] = [
                {"file": seg.path, "offset": seg.offset, "size": seg.size,
                 "expected_crc32": f"{seg.crc32:08X}",
                 "actual_crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08X}"}
                for seg, raw in all_items
            ]
            room_root = output_root / f"STAGE{stage}" / room
            (room_root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            manifests.append(manifest)
            print(f"[OK] STAGE{stage}/{room}: {manifest['geometry']['vertices']} vertices, "
                  f"{manifest['geometry']['output_triangles']} triangles, "
                  f"{manifest['textures']['images']} texture images")
            if unresolved_textures:
                print(
                    f"[WARN] STAGE{stage}/{room}: {len(unresolved_textures)} polygon texture(s) "
                    "unresolved; see manifest.json -> textures.unresolved_polygons.",
                    file=sys.stderr,
                )
        except (ValueError, struct.error) as exc:
            failures.append((stage, room, str(exc)))
            print(f"[SKIP] STAGE{stage}/{room}: {exc}", file=sys.stderr)
            if room_filter:
                raise
    if failures:
        print(f"[WARNING] {len(failures)} room(s) were skipped; see messages above.", file=sys.stderr)
    if not manifests:
        raise ValueError("No rooms could be exported successfully")
    return manifests


def run_export_disc(disc_root: Path, table_path: Path, output_root: Path,
                    room_filter: Optional[str], rotation_x: int,
                    face_direction: str) -> list[dict]:
    """Deep-scan a mounted PS1 disc for indexed resources and embedded texture data."""
    root = disc_root.resolve()
    if not root.is_dir():
        raise ValueError(f"Disc root is not a directory: {root}")
    table = parse_modfs_table(table_path)

    wanted_archives = set()
    filter_stage = f"STAGE{room_filter[:2].upper()}" if room_filter and len(room_filter) >= 2 else None
    for seg in table:
        try:
            stage = stage_code_from_path(seg.path)
        except ValueError:
            continue
        if filter_stage and stage.upper() != filter_stage:
            continue
        if room_filter:
            try:
                _stage, room = room_code_from_path(seg.path)
            except ValueError:
                room = None
            if room is not None and room.upper() != room_filter.upper():
                continue
        wanted_archives.add(seg.disc_file.replace("\\", "/").strip("/"))
    if not wanted_archives:
        raise ValueError("The resource table contains no matching stage archive entries")

    relative_index: dict[str, Path] = {}
    basename_index: dict[str, list[Path]] = defaultdict(list)
    all_paths = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        all_paths.append(path)
        rel = path.relative_to(root).as_posix().lower()
        relative_index[rel] = path
        basename_index[path.name.lower()].append(path)

    found = []
    missing = []
    for member in sorted(wanted_archives):
        key = member.lower()
        path = relative_index.get(key)
        if path is None:
            matches = basename_index.get(Path(member).name.lower(), [])
            suffix_matches = [
                candidate for candidate in matches
                if candidate.as_posix().replace("\\", "/").lower().endswith("/" + key)
            ]
            if len(suffix_matches) == 1:
                path = suffix_matches[0]
            elif len(matches) == 1:
                path = matches[0]
            elif len(matches) > 1:
                raise ValueError(
                    f"Ambiguous disc archive {member}: " +
                    ", ".join(str(candidate) for candidate in matches)
                )
        if path is None:
            missing.append(member)
        else:
            found.append((member, path))

    if missing:
        print("[WARN] Disc archives not found: " + ", ".join(missing), file=sys.stderr)
    if not found:
        raise ValueError(f"No indexed PS1 stage archives were found under {root}")

    # Deep scan only plausible texture resources, then bind each source to
    # its owning room/stage. Never broadcast an entire disc's texture catalog.
    archive_stages: dict[Path, set[str]] = defaultdict(set)
    for member, archive_path in found:
        normalized_member = member.replace("\\", "/").strip("/").lower()
        for seg in table:
            if seg.disc_file.replace("\\", "/").strip("/").lower() != normalized_member:
                continue
            try:
                archive_stages[archive_path.resolve()].add(
                    stage_code_from_path(seg.path).replace("STAGE", "").upper()
                )
            except ValueError:
                pass

    sources_by_room: dict[tuple[str, str], list[TextureSource]] = defaultdict(list)
    sources_by_stage: dict[str, list[TextureSource]] = defaultdict(list)
    global_sources: list[TextureSource] = []
    scan_results = []
    recognized_files = 0
    files_with_tim_magic = 0
    read_failures = 0
    archive_paths = {path.resolve() for _member, path in found}
    resource_candidates = []

    for candidate in all_paths:
        if candidate.resolve() in archive_paths:
            continue
        suffix = candidate.suffix.upper()
        name_has_tim = "TIM" in candidate.name.upper()
        name_has_hmd = "HMD" in candidate.name.upper()
        path_parts = candidate.relative_to(root).parts
        stage_hint = None
        room_hint = None
        for part in path_parts:
            stage_match = re.fullmatch(r"STAGE([0-9A-F]{2})", part.upper())
            if stage_match:
                stage_hint = stage_match.group(1)
        if stage_hint:
            for part in path_parts:
                room_match = re.fullmatch(r"([0-9A-F]{4})", part.upper())
                if room_match:
                    room_hint = room_match.group(1)
        # Archive members already come from modfs. Loose disc resources are
        # limited to named TIM banks, and room/stage HMD sidecars.
        in_stage_tree = stage_hint is not None
        # When exporting one room, do not even read other stages or sibling
        # room sidecars. Root-level named shared banks remain eligible.
        if filter_stage and stage_hint and f"STAGE{stage_hint}" != filter_stage:
            continue
        if room_filter and stage_hint and room_hint and room_hint.upper() != room_filter.upper():
            continue
        is_candidate = (
            name_has_tim or
            (in_stage_tree and suffix in (".BIN", ".TIM", ".HMD")) or
            (name_has_hmd and in_stage_tree)
        )
        if not is_candidate:
            continue
        resource_candidates.append((candidate, stage_hint, room_hint, name_has_tim, name_has_hmd))

    for candidate, stage_hint, room_hint, name_has_tim, name_has_hmd in resource_candidates:
        relative_name = candidate.relative_to(root).as_posix()
        try:
            raw = candidate.read_bytes()
        except OSError as exc:
            read_failures += 1
            scan_results.append({
                "file": relative_name, "status": "read_error", "error": str(exc),
            })
            continue

        tim_magic_count = raw.count(b"\x10\x00\x00\x00")
        if tim_magic_count:
            files_with_tim_magic += 1
        hmd_header = len(raw) >= 4 and raw[:4] == b"\x50\x00\x00\x00"
        owner_name = "DISC__" + relative_name.replace("/", "__").replace("\\", "__")
        try:
            source = discover_texture_source(
                owner_name, raw, scan_fallback=True,
                allow_hmd_images=(name_has_hmd or hmd_header)
            )
        except (ValueError, struct.error) as exc:
            source = None
            scan_results.append({
                "file": relative_name, "status": "parse_error",
                "tim_magic_hits": tim_magic_count, "error": str(exc),
            })
            continue

        if source is None:
            status = "unrecognized_tim_named" if name_has_tim else "no_texture_signature"
            scan_results.append({
                "file": relative_name, "status": status,
                "size_bytes": len(raw), "tim_magic_hits": tim_magic_count,
            })
            continue

        recognized_files += 1
        scope = "global"
        if stage_hint and room_hint:
            sources_by_room[(stage_hint, room_hint)].append(source)
            scope = f"{stage_hint}/{room_hint}"
        elif stage_hint:
            sources_by_stage[stage_hint].append(source)
            scope = stage_hint
        elif name_has_tim:
            # Root-level BIGTIM/TITTIM/TYPE_TIM-style banks are global assets.
            # They remain candidates only; PNGs are written if a room polygon
            # actually references one of their image entries.
            global_sources.append(source)
        else:
            scan_results.append({
                "file": relative_name, "status": "recognized_but_unscoped_ignored",
                "recognized_as": source.kind, "size_bytes": len(raw),
                "image_count": len(source.images), "tim_magic_hits": tim_magic_count,
            })
            continue

        scan_results.append({
            "file": relative_name, "status": "recognized",
            "recognized_as": source.kind, "size_bytes": len(raw),
            "image_count": len(source.images), "tim_magic_hits": tim_magic_count,
            "scope": scope,
        })
        print(f"[DISC] Found {relative_name}: {len(source.images)} {source.kind} image(s) [{scope}]")

    output_root.mkdir(parents=True, exist_ok=True)
    scan_report = {
        "disc_root": str(root),
        "files_examined": len(all_paths),
        "resource_candidates_examined": len(resource_candidates),
        "files_with_tim_magic": files_with_tim_magic,
        "recognized_texture_files": recognized_files,
        "unrecognized_tim_named_files": sum(
            1 for item in scan_results if item["status"] == "unrecognized_tim_named"
        ),
        "read_failures": read_failures,
        "scan_results": scan_results,
    }
    (output_root / "disc_scan_report.json").write_text(
        json.dumps(scan_report, indent=2), encoding="utf-8"
    )

    # Merge only the sources whose path scope matches each room, plus truly
    # root-level named global banks. Export_room() filters these again by the
    # exact image entries referenced by that room's polygons.
    additional_texture_sources_by_room: dict[tuple[str, str], list[TextureSource]] = {}
    for member, archive_path in found:
        for stage in archive_stages.get(archive_path.resolve(), set()):
            rooms_for_stage = set()
            for seg in table:
                try:
                    seg_stage = stage_code_from_path(seg.path).replace("STAGE", "").upper()
                    _seg_stage, seg_room = room_code_from_path(seg.path)
                except ValueError:
                    continue
                if seg_stage == stage:
                    rooms_for_stage.add(seg_room.upper())
            for room in rooms_for_stage:
                key = (stage, room.upper())
                sources = (sources_by_room.get(key, []) +
                           sources_by_stage.get(stage, []) + global_sources)
                deduped = []
                seen = set()
                for source in sources:
                    if source.filename not in seen:
                        seen.add(source.filename)
                        deduped.append(source)
                additional_texture_sources_by_room[key] = deduped

    manifests = []
    failures = []
    for member, archive_path in found:
        try:
            manifests.extend(run_export(
                archive_path, table_path, output_root, room_filter,
                rotation_x, face_direction, disc_file=member,
                additional_texture_sources_by_room=additional_texture_sources_by_room
            ))
        except (OSError, ValueError, struct.error) as exc:
            failures.append((member, str(exc)))
            print(f"[SKIP] {member}: {exc}", file=sys.stderr)
            if room_filter:
                raise

    print(f"[DISC] Located {len(found)}/{len(wanted_archives)} indexed archives under {root}; "
          f"examined {len(resource_candidates)} eligible resource files "
          f"({len(all_paths)} total files), {files_with_tim_magic} contained TIM signatures, "
          f"{recognized_files} yielded scoped texture sources, report: "
          f"{(output_root / 'disc_scan_report.json').resolve()}")
    if read_failures:
        print(f"[DISC-WARN] {read_failures} file(s) could not be read; see disc_scan_report.json",
              file=sys.stderr)
    if failures:
        print(f"[WARNING] {len(failures)} archive(s) could not be exported.", file=sys.stderr)
    if not manifests:
        raise ValueError("No rooms could be exported from the mounted disc")
    return manifests

def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?",
                        help="Optional PS1 B/STGBG*.BIN archive")
    parser.add_argument("--disc-root", type=Path, default=None,
                        help="Mounted/extracted PS1 CD root, e.g. D:\\\\")
    parser.add_argument("--table", type=Path, default=None,
                        help="Path to RESPeCt port/src/mods/tables/modfs_pc.h (default: repo-relative)")
    parser.add_argument("--output", type=Path, default=Path("stage_export"),
                        help="Output root directory (default: ./stage_export)")
    parser.add_argument("--room", help="Export only this room code, e.g. 0D03")
    parser.add_argument("--rotation-x", type=int, default=180,
                        help="Corrective X rotation in degrees (default: 180)")
    parser.add_argument("--face-direction", choices=("inward", "outward"), default="inward",
                        help="Global face direction; inward is the requested default")
    args = parser.parse_args(argv)
    if bool(args.archive) == bool(args.disc_root):
        parser.error("provide either an archive file or --disc-root")

    repo_root = Path(__file__).resolve().parents[1]
    table_path = args.table or (repo_root / "port/src/mods/tables/modfs_pc.h")
    try:
        if args.disc_root:
            manifests = run_export_disc(args.disc_root, table_path, args.output, args.room,
                                        args.rotation_x, args.face_direction)
        else:
            manifests = run_export(args.archive, table_path, args.output, args.room,
                                   args.rotation_x, args.face_direction)
        print(f"Exported {len(manifests)} room(s) to {args.output.resolve()}")
        return 0
    except (OSError, ValueError, struct.error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

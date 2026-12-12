#!/usr/bin/env python3
"""Extract every TIM and HMD image from one PS1 disc file in runtime order.

The ordering matches modfs_pictures.inc:
  1. Standard TIM pictures found by a 4-byte aligned scan of the whole file.
  2. HMD image primitives found by scanning the whole file in byte/word order.

Output names mirror the game's picture IDs:
  PICTURES/<disc-path>/<index>.png
  PICTURES/<disc-path>/<index>-<palette>.png

modfs_pc.h is used only to label the source segment owning each picture. It
does not control the scan or filter which pictures are extracted.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

TABLE_RE = re.compile(
    r'\{\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*(\d+)u\s*,\s*(\d+)u\s*,\s*0x([0-9A-Fa-f]+)u\s*\}'
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def u16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def png_chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def write_rgba_png(path: Path, width: int, height: int, rgba: bytes) -> None:
    if width <= 0 or height <= 0 or len(rgba) != width * height * 4:
        raise ValueError("invalid RGBA image dimensions or byte count")
    raw = b"".join(
        b"\x00" + rgba[y * width * 4:(y + 1) * width * 4]
        for y in range(height)
    )
    png = (PNG_SIGNATURE +
           png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
           png_chunk(b"IDAT", zlib.compress(raw, 9)) +
           png_chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def decode_ps1_color(word: int) -> tuple[int, int, int, int]:
    red = word & 31
    green = (word >> 5) & 31
    blue = (word >> 10) & 31
    alpha = 0 if (word & 0x7FFF) == 0 else 255
    return (red * 255 // 31, green * 255 // 31, blue * 255 // 31, alpha)


@dataclass
class Picture:
    picture_index: int
    kind: str
    entry_offset: int
    pixels_offset: int
    clut_offset: int
    x: int
    y: int
    w_words: int
    height: int
    clut_x: int
    clut_y: int
    clut_w: int
    clut_h: int
    has_clut: bool
    bpp: int
    source_file: Optional[str] = None
    source_image_index: Optional[int] = None

    @property
    def width(self) -> int:
        return self.w_words * {4: 4, 8: 2, 16: 1}[self.bpp]

    @property
    def image_rect(self) -> list[int]:
        return [self.x, self.y, self.width, self.height]

    @property
    def clut_rect(self) -> Optional[list[int]]:
        return ([self.clut_x, self.clut_y, self.clut_w, self.clut_h]
                if self.has_clut else None)

    @property
    def palette_count(self) -> int:
        if not self.has_clut or self.bpp >= 16:
            return 1
        colours = 16 if self.bpp == 4 else 256
        per_row = self.clut_w // colours if self.clut_w >= colours else 1
        return max(1, per_row * self.clut_h)


def _parse_native_tim(data: bytes, offset: int, picture_index: int) -> tuple[Picture, int]:
    """Port modfs_pictures.inc::tim_at; returns image and consumed byte count."""
    if offset < 0 or offset + 20 > len(data) or u32(data, offset) != 0x10:
        raise ValueError("missing TIM header")
    flags = u32(data, offset + 4)
    if flags not in (8, 9, 2):
        raise ValueError(f"unsupported native TIM flags 0x{flags:X}")
    bpp = {8: 4, 9: 8, 2: 16}[flags]
    has_clut = bool(flags & 8)
    cursor = offset + 8
    clut_x = clut_y = clut_w = clut_h = clut_offset = 0

    if has_clut:
        if cursor + 12 > len(data):
            raise ValueError("truncated TIM CLUT header")
        block_len = u32(data, cursor)
        clut_x, clut_y, clut_w, clut_h = struct.unpack_from("<4H", data, cursor + 4)
        used = 12 + clut_w * clut_h * 2
        if (not clut_w or not clut_h or clut_x >= 1024 or clut_y >= 512 or
                block_len != used or used > 0x20000 or cursor + used > len(data)):
            raise ValueError("invalid native TIM CLUT block")
        clut_offset = cursor + 12
        cursor += used

    if cursor + 12 > len(data):
        raise ValueError("truncated TIM image header")
    block_len = u32(data, cursor)
    image_x, image_y, width_words, height = struct.unpack_from("<4H", data, cursor + 4)
    used = 12 + width_words * height * 2
    if (not width_words or not height or image_x >= 1024 or image_y >= 512 or
            block_len < used or block_len > used + 4 or used > 0x100000 or
            cursor + used > len(data)):
        raise ValueError("invalid native TIM image block")
    picture = Picture(
        picture_index, "TIM", offset, cursor + 12, clut_offset,
        image_x, image_y, width_words, height,
        clut_x, clut_y, clut_w, clut_h, has_clut, bpp,
    )
    return picture, cursor + used - offset


def scan_file_tims(data: bytes, maximum: int = 4096) -> list[Picture]:
    """Port modfs_pictures.inc::file_pictures (4-byte aligned scan)."""
    pictures: list[Picture] = []
    offset = 0
    while offset + 20 <= len(data) and len(pictures) < maximum:
        try:
            picture, consumed = _parse_native_tim(data, offset, len(pictures))
        except (ValueError, struct.error):
            offset += 4
            continue
        pictures.append(picture)
        offset += (consumed + 3) & ~3
    return pictures


def scan_hmd_images(data: bytes, first_picture_index: int, maximum: int = 4096) -> list[Picture]:
    """Port modfs_pictures.inc::hmd_pictures over the complete disc file."""
    pictures: list[Picture] = []
    size = len(data)
    offset = 12
    while offset + 8 <= size and len(pictures) < maximum:
        raw_type = u32(data, offset)
        count_word = u32(data, offset + 4)
        count = (count_word >> 16) & 0x7FFF
        has_clut = raw_type & 1
        per_entry = 24 if has_clut else 12
        if ((raw_type & ~1) != 0x02000000 or
                not (u32(data, offset - 4) >> 31) or
                not (count_word >> 31) or
                not 1 <= count <= 1024 or
                offset + 8 + count * per_entry > size):
            offset += 4
            continue

        header_word_offset = u32(data, offset - 8)
        section_offsets = [0, 0]
        found = False
        low = max(0, offset - 16 - 0x400000)
        for header in range(offset - 16, low - 1, -4):
            if (u32(data, header) != 0x50 or u32(data, header + 4) != 0 or
                    header + header_word_offset * 4 + 12 > size):
                continue
            pointer_header = header + header_word_offset * 4
            if u32(data, pointer_header) != 1 + has_clut:
                continue
            found = True
            for section in range(1 + has_clut):
                word = u32(data, pointer_header + 4 + 4 * section)
                if not (word >> 31):
                    found = False
                section_offsets[section] = header + (word & 0x7FFFFFFF) * 4
            if found:
                break
            if header == 0:
                break

        if not found:
            offset += 4
            continue

        first = len(pictures)
        valid = True
        for i in range(count):
            entry_offset = offset + 8 + i * per_entry
            x, y, width_words, height = struct.unpack_from("<4H", data, entry_offset)
            pixels_offset = section_offsets[0] + u32(data, entry_offset + 8) * 4
            if (not width_words or not height or x + width_words > 1024 or
                    y + height > 512 or pixels_offset + width_words * height * 2 > size):
                valid = False
                break

            clut_x = clut_y = clut_w = clut_h = clut_offset = 0
            if has_clut:
                clut_x, clut_y, clut_w, clut_h = struct.unpack_from("<4H", data, entry_offset + 12)
                clut_offset = section_offsets[1] + u32(data, entry_offset + 20) * 4
                if (clut_w not in (16, 256) or not clut_h or
                        clut_x + clut_w > 1024 or clut_y + clut_h > 512 or
                        clut_offset + clut_w * clut_h * 2 > size):
                    valid = False
                    break
            bpp = 16 if not has_clut else (4 if clut_w == 16 else 8)
            pictures.append(Picture(
                first_picture_index + len(pictures), "HMD_IMAGE", entry_offset,
                pixels_offset, clut_offset, x, y, width_words, height,
                clut_x, clut_y, clut_w, clut_h, bool(has_clut), bpp,
            ))

        if not valid:
            del pictures[first:]
            offset += 4
        else:
            # The C for-loop adds another four bytes after this in-body advance.
            offset += 8 + count * per_entry

    return pictures


def load_owner_segments(table_path: Path, archive_path: Path, data: bytes) -> tuple[list[dict], list[str]]:
    if not table_path.is_file():
        return [], [f"owner table not found: {table_path}"]
    source = table_path.read_text(encoding="utf-8")
    segments = []
    warnings = []
    for pc_path, disc_path, offset_text, size_text, crc_text in TABLE_RE.findall(source):
        if Path(disc_path.replace("\\", "/")).name.lower() != archive_path.name.lower():
            continue
        offset, size, expected_crc = int(offset_text), int(size_text), int(crc_text, 16)
        if offset < 0 or size < 0 or offset + size > len(data):
            warnings.append(f"{pc_path}: mapped segment exceeds archive bounds")
            continue
        actual_crc = zlib.crc32(data[offset:offset + size]) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            warnings.append(
                f"{pc_path}: CRC mismatch (expected {expected_crc:08X}, got {actual_crc:08X}); owner label omitted"
            )
            continue
        segments.append({
            "source_file": pc_path,
            "disc_file": disc_path,
            "offset": offset,
            "size": size,
            "crc32": expected_crc,
        })
    return segments, warnings


def owner_for_offset(offset: int, segments: list[dict]) -> Optional[str]:
    matches = [s for s in segments if s["offset"] <= offset < s["offset"] + s["size"]]
    if not matches:
        return None
    matches.sort(key=lambda s: s["size"])
    return matches[0]["source_file"]


def export_picture(data: bytes, picture: Picture, destination: Path, palette_row: int = 0) -> None:
    width, height = picture.width, picture.height
    rgba = bytearray(width * height * 4)
    palette: list[tuple[int, int, int, int]] = []
    if picture.has_clut:
        if picture.bpp == 4:
            colours_per_palette = 16
        elif picture.bpp == 8:
            colours_per_palette = 256
        else:
            raise ValueError("16-bpp picture unexpectedly has a CLUT")
        per_row = picture.clut_w // colours_per_palette if picture.clut_w >= colours_per_palette else 1
        if not 0 <= palette_row < picture.palette_count:
            raise ValueError(f"invalid palette {palette_row} for picture {picture.picture_index}")
        palette_offset = (picture.clut_offset +
                          (palette_row // per_row) * picture.clut_w * 2 +
                          (palette_row % per_row) * colours_per_palette * 2)
        raw_palette = data[palette_offset:palette_offset + colours_per_palette * 2]
        if len(raw_palette) != colours_per_palette * 2:
            raise ValueError("truncated picture palette")
        palette = [decode_ps1_color(u16(raw_palette, i * 2)) for i in range(colours_per_palette)]

    pixel_bytes = data[picture.pixels_offset:picture.pixels_offset + picture.w_words * picture.height * 2]
    if len(pixel_bytes) != picture.w_words * picture.height * 2:
        raise ValueError("truncated picture pixels")
    for y in range(height):
        row = pixel_bytes[y * picture.w_words * 2:(y + 1) * picture.w_words * 2]
        for x in range(width):
            if picture.bpp == 4:
                byte = row[x // 2]
                colour = palette[(byte >> ((x & 1) * 4)) & 0x0F]
            elif picture.bpp == 8:
                colour = palette[row[x]]
            else:
                colour = decode_ps1_color(u16(row, x * 2))
            pos = (y * width + x) * 4
            rgba[pos:pos + 4] = bytes(colour)
    write_rgba_png(destination, width, height, bytes(rgba))


def enumerate_pictures(data: bytes, segments: Optional[list[dict]] = None) -> list[Picture]:
    tims = scan_file_tims(data)
    hmds = scan_hmd_images(data, len(tims))
    pictures = tims + hmds
    local_counts: dict[tuple[str, str], int] = {}
    for picture in pictures:
        picture.source_file = owner_for_offset(picture.entry_offset, segments or [])
        if picture.source_file:
            key = (picture.kind, picture.source_file)
            picture.source_image_index = local_counts.get(key, 0)
            local_counts[key] = picture.source_image_index + 1
    return pictures


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="One original PS1 disc file, e.g. B/STGBGD.BIN")
    parser.add_argument("--table", type=Path,
                        help="modfs_pc.h table used to label source segment owners")
    parser.add_argument("--disc-path", default=None,
                        help="Output namespace, e.g. B/STGBGD.BIN (default: inferred from input path)")
    parser.add_argument("--output", type=Path, default=Path("archive_picture_catalog"))
    args = parser.parse_args(argv)

    try:
        archive_path = args.archive.resolve()
        data = archive_path.read_bytes()
        repo_root = Path(__file__).resolve().parents[1]
        table_path = args.table or (repo_root / "port/src/mods/tables/modfs_pc.h")
        segments, table_warnings = load_owner_segments(table_path, archive_path, data)
        pictures = enumerate_pictures(data, segments)
        disc_path = (args.disc_path or
                     (f"{archive_path.parent.name}/{archive_path.name}"
                      if archive_path.parent.name.upper() == "B" else archive_path.name))
        disc_path = "/".join(part for part in disc_path.replace("\\", "/").split("/") if part)
        picture_root = args.output / "PICTURES" / Path(*disc_path.split("/"))
        rows = []
        for picture in pictures:
            base = f"{picture.picture_index:03d}"
            palette_paths = []
            for palette in range(picture.palette_count):
                suffix = f"-{palette}" if palette else ""
                relative = f"{base}{suffix}.png"
                export_picture(data, picture, picture_root / relative, palette)
                palette_paths.append(relative)
            rows.append({
                "picture_index": picture.picture_index,
                "kind": picture.kind,
                "source_file": picture.source_file,
                "source_image_index": picture.source_image_index,
                "archive_entry_offset": picture.entry_offset,
                "pixels_offset": picture.pixels_offset,
                "clut_offset": picture.clut_offset if picture.has_clut else None,
                "image_rect": picture.image_rect,
                "clut_rect": picture.clut_rect,
                "bpp": picture.bpp,
                "palette_count": picture.palette_count,
                "files": [f"PICTURES/{disc_path}/{item}" for item in palette_paths],
            })
        manifest = {
            "archive": disc_path,
            "source_archive": str(archive_path),
            "archive_size_bytes": len(data),
            "enumeration": "TIM images in aligned file scan order, followed by HMD image primitives in archive scan order; matches modfs_pictures.inc.",
            "counts": {
                "tim_images": sum(p.kind == "TIM" for p in pictures),
                "hmd_images": sum(p.kind == "HMD_IMAGE" for p in pictures),
                "total_picture_indices": len(pictures),
                "images_without_owner_segment": sum(p.source_file is None for p in pictures),
            },
            "segments_used_for_owner_labels": len(segments),
            "owner_table_warnings": table_warnings,
            "pictures": rows,
        }
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "picture_index.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        csv_path = args.output / "picture_index.csv"
        fields = ["picture_index", "kind", "source_file", "source_image_index",
                  "archive_entry_offset", "pixels_offset", "clut_offset", "image_rect",
                  "clut_rect", "bpp", "palette_count", "files"]
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        print(
            f"[OK] {disc_path}: {manifest['counts']['tim_images']} TIM + "
            f"{manifest['counts']['hmd_images']} HMD = {len(pictures)} picture index(es)"
        )
        if table_warnings:
            print(f"[WARN] {len(table_warnings)} owner-table warning(s); see picture_index.json")
        print(f"  salida: {args.output.resolve()}")
        print(f"  índice: {(args.output / 'picture_index.json').resolve()}")
        return 0
    except (OSError, ValueError, struct.error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

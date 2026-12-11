#!/usr/bin/env python3
"""Extract Resident Evil Survivor PS1 door models, TIM textures and animations.

The source archive is B/DOORANM.BIN from the matching PS1 disc revision.
Door HMDs contain geometry and animation units; corresponding BIN files are
indexed TIM image resources. Segment sizes/CRCs come from modfs_pc.h.
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
import shutil
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import export_stage_rooms as stage
from door_naming import assign_part_roles, make_part_stats_from_polygons

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TABLE = ROOT / "port" / "src" / "mods" / "tables" / "modfs_pc.h"
DOOR_ROW_RE = re.compile(
    r'\{\s*"([^"\n]+)"\s*,\s*"([^"\n]+)"\s*,\s*(\d+)u\s*,\s*(\d+)u\s*,\s*0x([0-9A-Fa-f]+)u\s*\}'
)
DOOR_ID_RE = re.compile(r"DOOR_([0-9A-Fa-f]{2})", re.IGNORECASE)


@dataclass(frozen=True)
class DoorSegment:
    path: str
    disc_file: str
    offset: int
    size: int
    crc32: int


@dataclass
class TimBlock:
    index: int
    segment_start: int
    segment_end: int
    image: stage.ImageEntry
    flags: int


def u16(data: bytes, off: int) -> int:
    return struct.unpack_from("<H", data, off)[0]


def s8(data: bytes, off: int) -> int:
    return struct.unpack_from("<b", data, off)[0]


def u32(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def checked_slice(data: bytes, off: int, size: int, what: str) -> bytes:
    if off < 0 or size < 0 or off + size > len(data):
        raise ValueError(f"{what}: range 0x{off:X}..0x{off + size:X} exceeds 0x{len(data):X}")
    return data[off:off + size]


def parse_door_table(path: Path) -> dict[str, dict[str, DoorSegment]]:
    text = path.read_text(encoding="utf-8")
    result: dict[str, dict[str, DoorSegment]] = {}
    for source_path, disc_file, offset, size, crc in DOOR_ROW_RE.findall(text):
        match = DOOR_ID_RE.search(source_path)
        if not match:
            continue
        ext = Path(source_path).suffix.upper().lstrip(".")
        if ext not in ("HMD", "BIN") or disc_file.upper() != "B/DOORANM.BIN":
            continue
        door_id = match.group(1).upper()
        seg = DoorSegment(source_path, disc_file, int(offset), int(size), int(crc, 16))
        slot = result.setdefault(door_id, {})
        old = slot.get(ext)
        if old and (old.offset, old.size, old.crc32) != (seg.offset, seg.size, seg.crc32):
            raise ValueError(f"Conflicting {ext} rows for DOOR_{door_id}: {old.path} / {seg.path}")
        slot[ext] = seg
    for door_id, pair in result.items():
        missing = {"HMD", "BIN"} - pair.keys()
        if missing:
            raise ValueError(f"DOOR_{door_id} is missing table entries: {', '.join(sorted(missing))}")
    if not result:
        raise ValueError(f"No DOORNEW door entries found in {path}")
    return dict(sorted(result.items()))


def extract_segment(archive: bytes, seg: DoorSegment) -> bytes:
    raw = checked_slice(archive, seg.offset, seg.size, seg.path)
    actual = zlib.crc32(raw) & 0xFFFFFFFF
    if actual != seg.crc32:
        raise ValueError(
            f"CRC mismatch for {seg.path}: expected {seg.crc32:08X}, got {actual:08X}; "
            "check the disc revision"
        )
    return raw


def parse_tim_blocks(data: bytes) -> list[TimBlock]:
    """Parse the BIN's offset-indexed TIMs (one TIM image per model block)."""
    if len(data) < 8:
        raise ValueError("Door BIN is too short for its model-block directory")
    count = u32(data, 0)
    if not 1 <= count <= 256 or 4 + count * 4 > len(data):
        raise ValueError(f"Invalid door BIN block count: {count}")
    offsets = list(struct.unpack_from("<" + "I" * count, data, 4))
    if offsets != sorted(offsets) or any(x < 4 + count * 4 or x >= len(data) for x in offsets):
        raise ValueError("Door BIN block offsets are not a valid sorted in-file directory")

    blocks: list[TimBlock] = []
    for i, start in enumerate(offsets):
        end = offsets[i + 1] if i + 1 < count else len(data)
        if end - start < 20:
            raise ValueError(f"TIM block {i} is too short")
        magic, flags = struct.unpack_from("<II", data, start)
        if magic != 0x10:
            raise ValueError(f"BIN block {i} at 0x{start:X} is not a TIM (magic 0x{magic:08X})")
        mode = flags & 3
        if mode not in (0, 1, 2):
            raise ValueError(f"TIM block {i} has unsupported pixel mode {mode}")
        has_clut = bool(flags & 8)
        clut_x = clut_y = clut_w = clut_h = clut_offset = 0
        cursor = start + 8
        if has_clut:
            clut_len = u32(data, cursor)
            clut_x, clut_y, clut_w, clut_h = struct.unpack_from("<4H", data, cursor + 4)
            if not clut_w or not clut_h or clut_len != 12 + clut_w * clut_h * 2:
                raise ValueError(f"TIM block {i} has invalid CLUT dimensions/length")
            if clut_x + clut_w > 1024 or clut_y + clut_h > 512:
                raise ValueError(f"TIM block {i} CLUT lies outside PS1 VRAM")
            clut_offset = cursor + 12
            cursor += clut_len
        if cursor + 12 > end:
            raise ValueError(f"TIM block {i} is missing its image block")
        image_len = u32(data, cursor)
        x, y, w_words, height = struct.unpack_from("<4H", data, cursor + 4)
        if not w_words or not height or x + w_words > 1024 or y + height > 512:
            raise ValueError(f"TIM block {i} has invalid image dimensions or VRAM coordinates")
        if image_len != 12 + w_words * height * 2:
            raise ValueError(
                f"TIM block {i} image length 0x{image_len:X} does not match "
                f"{w_words}x{height} words"
            )
        pixel_offset = cursor + 12
        if pixel_offset + w_words * height * 2 > end:
            raise ValueError(f"TIM block {i} image pixels exceed the indexed block")
        if has_clut:
            expected = {0: 16, 1: 256}.get(mode)
            if expected is None or clut_w != expected:
                raise ValueError(f"TIM block {i} mode/CLUT width mismatch ({mode}, {clut_w})")
        elif mode != 2:
            raise ValueError(f"TIM block {i} is paletteless but not 16bpp")
        image = stage.ImageEntry(
            index=i, x=x, y=y, w_words=w_words, h=height,
            pixels_offset=pixel_offset,
            clut_x=clut_x, clut_y=clut_y, clut_w=clut_w, clut_h=clut_h,
            clut_offset=clut_offset, has_clut=has_clut,
        )
        blocks.append(TimBlock(i, start, end, image, flags))
    return blocks


def parse_control_next(keys: bytes, key_count: int, key_index: int,
                       direction: int, label: int) -> tuple[int | None, int]:
    """Mirror n_anim_NextKey's jump/end handling; None means track end."""
    guard = 0
    while 0 <= key_index < key_count and guard < key_count * 4 + 16:
        guard += 1
        word = u32(keys, key_index * 4)
        if not (word & 0x80000000):
            return key_index, label
        kind = word & 0xC0000000
        key_label = (word & 0x7F0000) >> 16
        arg = (word & 0x3F800000) >> 23
        if kind == 0x80000000:  # conditional jump
            if key_label == 0 or label == key_label:
                if key_label != 0 or arg != 0:
                    label = arg
                key_index = word & 0xFFFF
            else:
                key_index += direction
        elif kind == 0xC0000000:  # end marker
            if arg != 1:
                key_index += direction
            elif key_label == 0 or label == key_label:
                return None, label
            else:
                key_index += direction
        else:
            raise ValueError(f"Unknown animation control word 0x{word:08X} at key {key_index}")
    if guard >= key_count * 4 + 16:
        raise ValueError("Animation control flow exceeded its safety limit (possible loop)")
    return None, label


def parse_door_pointer_sections(data: bytes) -> list[list[int]]:
    """Door HMD pointer sections allow both marked and plain word offsets."""
    if len(data) < 0x20 or u32(data, 0) != 0x50:
        raise ValueError("Not a supported door HMD header")
    header = u32(data, 8) * 4
    if header + 4 > len(data):
        raise ValueError("Door HMD pointer-header offset is outside the file")
    section_count = u32(data, header)
    if not 1 <= section_count <= 16:
        raise ValueError(f"Unexpected door HMD pointer-section count: {section_count}")
    cursor = header + 4
    sections: list[list[int]] = []
    for section_index in range(section_count):
        if cursor + 4 > len(data):
            raise ValueError("Truncated door HMD pointer section")
        count = u32(data, cursor)
        cursor += 4
        if not 1 <= count <= 32 or cursor + count * 4 > len(data):
            raise ValueError(f"Invalid pointer count in door HMD section {section_index}: {count}")
        current = []
        for _ in range(count):
            word = u32(data, cursor)
            cursor += 4
            # Door files use both 0x8xxxxxxx relative pointers and plain
            # word offsets in this same table. The high bit is not required.
            offset = (word & 0x7FFFFFFF) * 4
            if offset >= len(data):
                raise ValueError(f"Door HMD section pointer 0x{offset:X} is outside the file")
            current.append(offset)
        sections.append(current)
    return sections


def parse_active_model_blocks(data: bytes, sections: list[list[int]]) -> list[dict[str, Any]]:
    """Read every model block bound by n_model_Bind(), without ranking tables.

    The root HMD header (+0x0C count, +0x10 word-offset array) is the model
    block directory used by the game. Each non-null entry starts a chain of
    units; a unit's first word links to the next unit and +0x08 contains the
    marked descriptor count. Category 0 units carry polygon descriptors.

    Model part slot ``b`` is associated with coordinate record ``b - 1``
    (records are 0x50 bytes, and the first record starts one word after the
    coordinate-list pointer). This mirrors n_model_Bind()'s
    ``coords + (i - 1) * 0x50`` binding rather than guessing from geometry.
    """
    if len(data) < 0x20 or u32(data, 0) != 0x50:
        raise ValueError("Not a supported door HMD header")
    block_count = u32(data, 0x0C)
    if not 1 <= block_count <= 64 or 0x10 + block_count * 4 > len(data):
        raise ValueError(f"Invalid HMD model-block count: {block_count}")
    if not sections or len(sections[0]) < 3:
        raise ValueError("HMD does not contain the primitive/vertex/normal pointers")

    primitive_base, vertex_base, normal_base = sections[0][:3]
    if normal_base <= vertex_base or (normal_base - vertex_base) % 8:
        raise ValueError("HMD vertex section has an unexpected size")
    vertex_count = (normal_base - vertex_base) // 8
    coord_base = sections[0][3] if len(sections[0]) >= 4 else None

    result: list[dict[str, Any]] = []
    for block_index in range(block_count):
        root_word_offset = u32(data, 0x10 + block_index * 4)
        if root_word_offset == 0:
            continue
        unit_at = root_word_offset * 4
        if unit_at + 0x10 > len(data):
            raise ValueError(
                f"Model block {block_index} root 0x{unit_at:X} is outside the HMD"
            )

        visited: set[int] = set()
        unit_offsets: list[int] = []
        groups: list[Any] = []
        unsupported: list[dict[str, Any]] = []
        while True:
            if unit_at in visited:
                raise ValueError(
                    f"Model block {block_index} has a unit-chain loop at 0x{unit_at:X}"
                )
            visited.add(unit_at)
            if unit_at + 0x0C > len(data):
                raise ValueError(
                    f"Model block {block_index} unit header at 0x{unit_at:X} is truncated"
                )
            unit_offsets.append(unit_at)

            descriptor_marker = u32(data, unit_at + 8)
            unit_type = u32(data, unit_at + 0x0C)
            category = unit_type & 0xFF000000
            if (descriptor_marker & 0x80000000) and category == 0:
                descriptor_count = descriptor_marker & 0x7FFFFFFF
                if not 1 <= descriptor_count <= 64:
                    raise ValueError(
                        f"Model block {block_index} has invalid descriptor count "
                        f"{descriptor_count} at 0x{unit_at + 8:X}"
                    )
                desc_start = unit_at + 0x0C
                if desc_start + descriptor_count * 12 > len(data):
                    raise ValueError(
                        f"Model block {block_index} descriptors exceed HMD at 0x{unit_at:X}"
                    )
                for descriptor_index in range(descriptor_count):
                    desc_at = desc_start + descriptor_index * 12
                    raw_type = u32(data, desc_at)
                    count_word = u32(data, desc_at + 4)
                    word_offset = u32(data, desc_at + 8)
                    if not (count_word & 0x80000000):
                        raise ValueError(
                            f"Model block {block_index} descriptor {descriptor_index} "
                            f"has an unmarked count word 0x{count_word:08X}"
                        )
                    polygon_count = (count_word >> 16) & 0x7FFF
                    record_start = primitive_base + word_offset * 4
                    spec = stage.PRIMITIVES.get(raw_type & 0xFFFF)
                    if polygon_count <= 0:
                        unsupported.append({
                            "block_index": block_index,
                            "unit_offset": unit_at,
                            "descriptor_offset": desc_at,
                            "descriptor_index": descriptor_index,
                            "raw_type": f"0x{raw_type:08X}",
                            "count": polygon_count,
                            "record_offset": record_start,
                            "note": "zero-count category-0 descriptor retained for inspection",
                        })
                        continue
                    if record_start < primitive_base or record_start >= len(data):
                        raise ValueError(
                            f"Model block {block_index} descriptor {descriptor_index} "
                            f"starts outside HMD at 0x{record_start:X}"
                        )
                    if spec is None:
                        unsupported.append({
                            "block_index": block_index,
                            "unit_offset": unit_at,
                            "descriptor_offset": desc_at,
                            "descriptor_index": descriptor_index,
                            "raw_type": f"0x{raw_type:08X}",
                            "count": polygon_count,
                            "record_offset": record_start,
                            "note": "unsupported category-0 primitive; retained in manifest, not decoded",
                        })
                        continue
                    record_end = record_start + polygon_count * spec["stride"]
                    if record_end > len(data):
                        raise ValueError(
                            f"{spec['kind']} records for model block {block_index} exceed HMD"
                        )
                    group = stage.PrimitiveGroup(
                        spec["kind"], raw_type, polygon_count, record_start,
                        spec["stride"], desc_at,
                    )
                    # Dynamic annotations are supported by the stage exporter dataclass
                    # and let the rest of this exporter retain part ownership.
                    group.block_index = block_index
                    group.unit_offset = unit_at
                    groups.append(group)

            next_word_offset = u32(data, unit_at)
            if next_word_offset == 0xFFFFFFFF:
                break
            next_at = next_word_offset * 4
            if next_at <= 0 or next_at + 0x0C > len(data):
                raise ValueError(
                    f"Model block {block_index} has invalid next-unit pointer "
                    f"0x{next_word_offset:X}"
                )
            unit_at = next_at

        if not groups and not unsupported:
            # The slot is active, but the unit chain contains no category-0
            # descriptors. It is not a geometry block (e.g. animation/camera).
            continue

        coordinate_node_word_offset = None
        coordinate_record_offset = None
        if coord_base is not None and 1 <= block_index < block_count - 1:
            coordinate_record_offset = coord_base + 4 + (block_index - 1) * 0x50
            if coordinate_record_offset + 0x50 <= len(data):
                coordinate_node_word_offset = (coordinate_record_offset - coord_base) // 4
            else:
                coordinate_record_offset = None

        result.append({
            "block_index": block_index,
            "root_word_offset": root_word_offset,
            "unit_offsets": unit_offsets,
            "coordinate_node_word_offset": coordinate_node_word_offset,
            "coordinate_record_byte_offset": coordinate_record_offset,
            "groups": groups,
            "unsupported_groups": unsupported,
        })

    if not result:
        raise ValueError("No category-0 model blocks were found in the HMD root directory")

    for block in result:
        for group in block["groups"]:
            spec = stage.PRIMITIVES[group.raw_type & 0xFFFF]
            for polygon_index in range(group.count):
                record_at = group.start + polygon_index * group.stride
                for index_offset in spec["index_offsets"]:
                    vertex_index = u16(data, record_at + index_offset)
                    if vertex_index >= vertex_count:
                        raise ValueError(
                            f"{group.kind} polygon {polygon_index} in model block "
                            f"{block['block_index']} references vertex {vertex_index}, "
                            f"but the HMD has {vertex_count} vertices"
                        )
    return result


def parse_door_hmd(filename: str, data: bytes):
    sections = parse_door_pointer_sections(data)
    model_blocks = parse_active_model_blocks(data, sections)
    groups = [group for block in model_blocks for group in block["groups"]]
    unsupported = [item for block in model_blocks for item in block["unsupported_groups"]]
    images = stage.parse_hmd_images(data)
    polygons_by_group, vertices = stage.parse_polygons(data, groups, sections)
    model = stage.HmdModel(filename, data, sections, groups, unsupported, vertices, images, polygons_by_group)
    model.model_blocks = model_blocks
    model.polygons_by_block = {
        block["block_index"]: [
            (group, polygons)
            for group, polygons in polygons_by_group
            if getattr(group, "block_index", None) == block["block_index"]
        ]
        for block in model_blocks
    }
    return model


def find_door_animation_units(hmd: bytes) -> list[int]:
    """Find structurally valid animation units, ignoring aligned byte-pattern noise.

    The marker 0x03800000 can also occur inside unrelated HMD data. A real
    animation unit is followed by a track-directory header whose count and
    word length agree with the fixed 7-word track records.
    """
    positions: list[int] = []
    needle = struct.pack("<I", 0x03800000)
    at = 0
    while True:
        at = hmd.find(needle, at)
        if at < 0:
            break
        if at % 4 == 0 and at + 8 <= len(hmd):
            unit_header = u32(hmd, at + 4)
            candidate_track_count = (unit_header >> 16) & 0x7FFF
            candidate_unit_words = unit_header & 0xFFFF
            records_at = at + 8
            if (1 <= candidate_track_count <= 128
                    and candidate_unit_words == 1 + candidate_track_count * 7
                    and records_at + candidate_track_count * 28 <= len(hmd)):
                if all(
                    u16(hmd, records_at + i * 28 + 4) == 7
                    for i in range(candidate_track_count)
                ):
                    positions.append(at)
        at += 4
    return positions


def parse_door_animation(hmd: bytes, sections: list[list[int]]) -> dict[str, Any]:
    """Extract key tracks using the HMD's section pointers and runtime layout."""
    positions = find_door_animation_units(hmd)
    if not positions:
        return {"present": False, "track_count": 0, "tracks": [], "sequence_types": []}
    if len(positions) != 1:
        raise ValueError(f"Expected one valid 0x03800000 animation unit, found {len(positions)}")
    if len(sections) < 2 or len(sections[1]) < 4:
        raise ValueError("HMD animation unit exists but animation pointer section is incomplete")

    unit_at = positions[0]
    unit_header = u32(hmd, unit_at + 4)
    track_count = (unit_header >> 16) & 0x7FFF
    unit_words = unit_header & 0xFFFF
    if not 1 <= track_count <= 128 or unit_words != 1 + track_count * 7:
        raise ValueError(
            f"Unsupported animation-track directory 0x{unit_header:08X} at 0x{unit_at:X}"
        )
    records_at = unit_at + 8
    if records_at + track_count * 28 > len(hmd):
        raise ValueError("Animation track records exceed HMD length")

    sequence_unit_at = sections[1][1]
    key_header_at = sections[1][2]
    key_data_at = sections[1][3]
    sequence_marker = u32(hmd, sequence_unit_at)
    if not sequence_marker & 0x80000000:
        raise ValueError("Animation sequence unit has no marked sequence-count header")
    sequence_count = sequence_marker & 0x7FFFFFFF
    if not 1 <= sequence_count <= 128 or sequence_unit_at + 4 + sequence_count * 4 > len(hmd):
        raise ValueError(f"Invalid animation sequence-unit count {sequence_count}")
    sequence_types = [u32(hmd, sequence_unit_at + 4 + i * 4) for i in range(sequence_count)]

    # The two words before key entries are the HMD animation-key header.
    key_base_at = key_header_at + 8
    if key_base_at > len(hmd) or key_data_at < key_base_at:
        raise ValueError("Animation key-table/data pointers are out of order")
    key_table_bytes = key_data_at - key_base_at
    if key_table_bytes % 4:
        raise ValueError("Animation key-table size is not word-aligned")
    key_count = key_table_bytes // 4
    if key_count <= 0:
        raise ValueError("Animation key table is empty")
    key_table = checked_slice(hmd, key_base_at, key_table_bytes, "animation key table")
    tracks: list[dict[str, Any]] = []
    for i in range(track_count):
        rec = records_at + i * 28
        coord_ref = u32(hmd, rec)
        record_words = u16(hmd, rec + 4)
        if record_words != 7:
            raise ValueError(f"Track {i} has unexpected record size {record_words} words")
        label = hmd[rec + 12]
        speed = s8(hmd, rec + 13)
        start_key = u32(hmd, rec + 24)
        key_index = start_key
        direction = 1 if speed >= 0 else -1
        current_label = label
        visited_states: set[tuple[int, int]] = set()
        keys_out: list[dict[str, Any]] = []
        timeline_units = 0
        stop_reason = "end-marker"

        while len(keys_out) < 10000:
            state = (key_index, current_label)
            if state in visited_states:
                stop_reason = "loop"
                break
            visited_states.add(state)
            resolved, current_label = parse_control_next(
                key_table, key_count, key_index, direction, current_label
            )
            if resolved is None:
                break
            key_index = resolved
            word = u32(key_table, key_index * 4)
            data_word_offset = word & 0xFFFF
            duration_raw = (word >> 16) & 0xFF
            handler = (word >> 24) & 0x7F
            payload_at = key_data_at + data_word_offset * 4
            checked_slice(hmd, payload_at, 18, f"track {i} key {key_index} transform")
            x, y, z = struct.unpack_from("<3i", hmd, payload_at)
            rx, ry, rz = struct.unpack_from("<3h", hmd, payload_at + 12)
            duration_units = duration_raw * 16
            speed_abs = abs(speed)
            frame_start = None
            frame_duration = None
            if speed_abs:
                frame_start_value = timeline_units / speed_abs
                frame_duration_value = duration_units / speed_abs
                frame_start = (int(frame_start_value) if frame_start_value.is_integer()
                               else frame_start_value)
                frame_duration = (int(frame_duration_value) if frame_duration_value.is_integer()
                                  else frame_duration_value)
            keys_out.append({
                "key_index": key_index,
                "timeline_units_start": timeline_units,
                "runtime_frame_start_at_speed": frame_start,
                "key_word": f"0x{word:08X}",
                "data_offset_words": data_word_offset,
                "duration_units": duration_units,
                "duration_frames_at_speed": frame_duration,
                "duration_byte": duration_raw,
                "handler": handler,
                "translation_raw": [x, y, z],
                "rotation_raw": [rx, ry, rz],
            })
            # Runtime advances this 1/16-frame time counter by the signed
            # track speed once per game update. Keep the raw units too.
            timeline_units += duration_units
            key_index += direction

        if len(keys_out) >= 10000:
            raise ValueError(f"Track {i} exceeded 10,000 keys")
        tracks.append({
            "track_index": i,
            "coordinate_list_index": (coord_ref >> 24) & 0xFF,
            "coordinate_node_index": coord_ref & 0xFFFFFF,  # retained for compatibility
            "coordinate_node_word_offset": coord_ref & 0xFFFFFF,
            "coordinate_ref_word": f"0x{coord_ref:08X}",
            "label": label,
            "speed_raw": speed,
            "start_key_index": start_key,
            "record_offset": rec,
            "stop_reason": stop_reason,
            "key_count": len(keys_out),
            "duration_units_total": sum(k["duration_units"] for k in keys_out),
            "runtime_frames_total_at_speed": (
                sum(k["duration_units"] for k in keys_out) / abs(speed) if speed else None
            ),
            "keys": keys_out,
        })

    return {
        "present": True,
        "runtime_driver_type": "0x03800000",
        "runtime_driver_function": "n_anim_UpdateTracks",
        "track_unit_offset": unit_at,
        "track_count": track_count,
        "sequence_unit_offset": sequence_unit_at,
        "sequence_types": [f"0x{x:08X}" for x in sequence_types],
        "key_table_header_offset": key_header_at,
        "key_table_offset": key_base_at,
        "key_table_word_count": key_count,
        "key_data_offset": key_data_at,
        "tracks": tracks,
        "source_units": {
            "translation": "signed 32-bit X,Y,Z",
            "rotation": "signed 16-bit RX,RY,RZ (raw PS1 angular units)",
            "key_duration": "byte * 16 time units; runtime advances by signed track speed per update",
            "runtime_frame_timing": "duration_units / abs(speed_raw); null if speed is zero",
        },
    }



DOOR_FIX_CAMERA_DRIVER = 0x07020100
DOOR_PROJECTION_DRIVER = 0x07000100


def find_door_hmd_unit_types(hmd: bytes) -> set[int]:
    """Collect exact unit driver types by following every HMD root chain.

    This mirrors the directory/unit walk used by n_model_Bind() and
    n_model_FindUnit(); it does not scan arbitrary aligned byte patterns.
    """
    if len(hmd) < 0x10 or u32(hmd, 0) != 0x50:
        raise ValueError("Not a supported door HMD header")
    block_count = u32(hmd, 0x0C)
    if not 1 <= block_count <= 64 or 0x10 + block_count * 4 > len(hmd):
        raise ValueError(f"Invalid HMD model-block count: {block_count}")
    found: set[int] = set()
    for block_index in range(block_count):
        root_word = u32(hmd, 0x10 + block_index * 4)
        if root_word == 0:
            continue
        unit_at = root_word * 4
        visited: set[int] = set()
        while True:
            if unit_at in visited:
                raise ValueError(
                    f"HMD block {block_index} has a linked-unit loop at 0x{unit_at:X}"
                )
            visited.add(unit_at)
            if unit_at < 0 or unit_at + 0x10 > len(hmd):
                raise ValueError(
                    f"HMD block {block_index} has a truncated unit at 0x{unit_at:X}"
                )
            found.add(u32(hmd, unit_at + 0x0C))
            next_word = u32(hmd, unit_at)
            if next_word == 0xFFFFFFFF:
                break
            unit_at = next_word * 4
    return found


def parse_door_camera(hmd: bytes, sections: list[list[int]],
                      animation: dict[str, Any]) -> dict[str, Any]:
    """Extract the FIX Camera parameters and its animated coordinate link."""
    if len(sections) < 3 or len(sections[2]) < 2:
        raise ValueError("HMD has no complete FIX Camera pointer section 2")
    if len(sections[0]) < 4:
        raise ValueError("HMD is missing the coordinate-list base pointer")
    # The category-7 unit scan is useful corroborating metadata, but it is
    # not a reliable gate for the camera record: some valid DOORANM HMDs expose
    # the FIX camera through pointer section 2 without those driver words being
    # visible in the model-block root chains. Validate the actual camera
    # parameter pointer, coordinate pointer, and unique animation-track link
    # below; record unit-scan results instead of rejecting the whole door.
    unit_types = find_door_hmd_unit_types(hmd)
    fix_camera_driver_found = DOOR_FIX_CAMERA_DRIVER in unit_types
    projection_driver_found = DOOR_PROJECTION_DRIVER in unit_types

    params_at, camera_record_at = sections[2][:2]
    if params_at < 0 or params_at + 32 > len(hmd):
        raise ValueError(
            f"FIX Camera parameter record 0x{params_at:X}..0x{params_at + 32:X} "
            "exceeds the HMD"
        )
    coordinate_base = sections[0][3]
    coordinate_delta = camera_record_at - coordinate_base
    if coordinate_delta < 0 or coordinate_delta % 4:
        raise ValueError(
            "FIX Camera coordinate pointer is not aligned to the HMD coordinate list"
        )
    camera_node_word_offset = coordinate_delta // 4
    if camera_record_at + 0x50 > len(hmd):
        raise ValueError("FIX Camera coordinate record exceeds the HMD")

    values = struct.unpack_from("<8i", hmd, params_at)
    projection_value, camera_flag = values[:2]
    view_local = list(values[2:5])
    lookat_local = list(values[5:8])
    if projection_value <= 0:
        raise ValueError(f"Invalid FIX Camera projection distance {projection_value}")

    matching_tracks = [
        track for track in animation.get("tracks", [])
        if int(track.get("coordinate_node_word_offset",
                         track.get("coordinate_node_index", -1))) == camera_node_word_offset
    ]
    if len(matching_tracks) != 1:
        raise ValueError(
            f"FIX Camera node {camera_node_word_offset} must have exactly one "
            f"animation track; found {len(matching_tracks)}"
        )
    camera_track = matching_tracks[0]
    return {
        "present": True,
        "fix_camera_driver_type": f"0x{DOOR_FIX_CAMERA_DRIVER:08X}",
        "projection_driver_type": f"0x{DOOR_PROJECTION_DRIVER:08X}",
        "driver_unit_types": [f"0x{value:08X}" for value in sorted(unit_types)
                              if (value & 0xFF000000) == 0x07000000],
        "fix_camera_driver_found_in_unit_chains": fix_camera_driver_found,
        "projection_driver_found_in_unit_chains": projection_driver_found,
        "driver_unit_scan_is_advisory": True,
        "camera_parameter_offset": params_at,
        "camera_coordinate_record_offset": camera_record_at,
        "coordinate_list_base": coordinate_base,
        "coordinate_node_word_offset": camera_node_word_offset,
        "projection_value": projection_value,
        "camera_flag": camera_flag,
        "view_local_raw": view_local,
        "lookat_local_raw": lookat_local,
        "animation_track_index": int(camera_track["track_index"]),
        "animation_key_count": int(camera_track.get("key_count", 0)),
        "animation_speed_raw": int(camera_track.get("speed_raw", 0)),
        "camera_parent_node_word_offset": None,
        "camera_transform_space": "local to the animated FIX Camera coordinate node",
    }


def parse_door_coordinates(hmd: bytes, sections: list[list[int]],
                           animation: dict[str, Any],
                           model_blocks: list[dict[str, Any]] | None = None,
                           extra_node_word_offsets: list[int] | None = None) -> list[dict[str, Any]]:
    """Read coordinate records touched by animation tracks and their parents.

    Animation refs are word offsets into the coordinate-unit table. The
    coordinate record is 0x50 bytes; its parent field stores an HMD word
    offset, as observed in the original GsCoordUnit data.
    """
    if not sections or len(sections[0]) < 4:
        return []
    coordinate_list_indexes = {t["coordinate_list_index"] for t in animation.get("tracks", [])}
    if not coordinate_list_indexes and (
        (model_blocks and any(
            block.get("coordinate_node_word_offset") is not None for block in model_blocks
        )) or extra_node_word_offsets
    ):
        # Static model parts and the FIX Camera still need their coordinate
        # nodes when no animation track contributes one. Door HMDs use list 4.
        coordinate_list_indexes = {4}
    if not coordinate_list_indexes and not model_blocks and not extra_node_word_offsets:
        return []
    if coordinate_list_indexes != {4}:
        raise ValueError(
            "Door coordinate export currently supports coordinate-list index 4 only; "
            f"found {sorted(coordinate_list_indexes)}"
        )
    coordinate_list_index = next(iter(coordinate_list_indexes))
    coord_base = sections[0][3]
    pending = [t["coordinate_node_index"] for t in animation.get("tracks", [])]
    pending.extend(int(offset) for offset in (extra_node_word_offsets or []))
    if model_blocks:
        pending.extend(
            block["coordinate_node_word_offset"]
            for block in model_blocks
            if block.get("coordinate_node_word_offset") is not None
        )
    seen: set[int] = set()
    tracks_for_node: dict[int, list[int]] = {}
    for track in animation.get("tracks", []):
        tracks_for_node.setdefault(track["coordinate_node_index"], []).append(track["track_index"])
    records: dict[int, dict[str, Any]] = {}

    while pending:
        node_word_offset = pending.pop()
        if node_word_offset in seen:
            continue
        seen.add(node_word_offset)
        record_at = coord_base + node_word_offset * 4
        if record_at < 0 or record_at + 0x50 > len(hmd):
            raise ValueError(
                f"Coordinate node word offset {node_word_offset} resolves outside HMD "
                f"(0x{record_at:X})"
            )
        parent_word_offset = u32(hmd, record_at + 0x4C)
        parent_node_word_offset = None
        if parent_word_offset:
            parent_at = parent_word_offset * 4
            delta = parent_at - coord_base
            if delta < 0 or delta % 4:
                raise ValueError(
                    f"Coordinate node {node_word_offset} has invalid parent word offset "
                    f"0x{parent_word_offset:X}"
                )
            parent_node_word_offset = delta // 4
            if parent_at + 0x50 > len(hmd):
                raise ValueError(
                    f"Coordinate node {node_word_offset} parent points outside HMD "
                    f"(0x{parent_at:X})"
                )
            pending.append(parent_node_word_offset)

        matrix_rotation = list(struct.unpack_from("<9h", hmd, record_at + 4))
        translation = list(struct.unpack_from("<3i", hmd, record_at + 0x18))
        rotation = list(struct.unpack_from("<3h", hmd, record_at + 0x44))
        records[node_word_offset] = {
            "coordinate_list_index": coordinate_list_index,
            "node_word_offset": node_word_offset,
            "record_byte_offset": record_at,
            "parent_word_offset_absolute_hmd": parent_word_offset,
            "parent_node_word_offset": parent_node_word_offset,
            "animated_by_tracks": sorted(tracks_for_node.get(node_word_offset, [])),
            "initial_transform_raw": {
                "matrix_rotation_3x3_s16": matrix_rotation,
                "translation_s32": translation,
                "rotation_s16": rotation,
            },
        }

    return [records[k] for k in sorted(records)]

def resolve_door_textures(polygons_by_group, catalog):
    """Resolve textures without allowing a bad UV/TIM link to discard geometry.

    A textured OBJ is written only when every polygon is resolved. If any
    polygon remains ambiguous, export the complete geometry-only OBJ and
    record each unresolved association in the manifest.
    """
    unresolved = []
    resolved_count = 0
    for group, polygons in polygons_by_group:
        block_index = getattr(group, "block_index", None)
        for polygon_index, poly in enumerate(polygons):
            if not getattr(poly, "textured", True):
                continue
            try:
                owner, index, palette_row, uv = stage.resolve_polygon_texture(poly, catalog)
            except ValueError as exc:
                poly.material_owner = None
                poly.material_index = None
                poly.palette_row = 0
                poly.normalized_uvs = ()
                unresolved.append({
                    "block_index": block_index,
                    "primitive_kind": group.kind,
                    "polygon_index": polygon_index,
                    "clut": f"0x{poly.clut:04X}",
                    "tpage": f"0x{poly.tpage:04X}",
                    "source_uvs": [list(uv) for uv in poly.uvs],
                    "error": str(exc),
                })
                continue
            poly.material_owner = owner
            poly.material_index = index
            poly.palette_row = palette_row
            poly.normalized_uvs = uv
            resolved_count += 1
    return resolved_count, unresolved


def rotate_vertex_x(x: float, y: float, z: float, degrees: int) -> tuple[float, float, float]:
    """Apply the export coordinate correction around X, preserving source units."""
    angle = degrees % 360
    if angle == 180:
        return x, -y, -z
    if angle == 90:
        return x, -z, y
    if angle == 270:
        return x, z, -y
    if angle == 0:
        return x, y, z
    import math
    radians = math.radians(degrees)
    return x, y * math.cos(radians) - z * math.sin(radians), y * math.sin(radians) + z * math.cos(radians)


def export_door(door_id: str, pair: dict[str, DoorSegment], archive: bytes,
                output_root: Path, inward: bool = True, rotation_x: int = 180,
                keep_raw: bool = True) -> dict[str, Any]:
    hmd_seg, bin_seg = pair["HMD"], pair["BIN"]
    hmd_data = extract_segment(archive, hmd_seg)
    bin_data = extract_segment(archive, bin_seg)
    model = parse_door_hmd(f"DOOR_{door_id}.HMD", hmd_data)
    unsupported_surface_descriptors = [
        item for item in model.unsupported_groups if int(item.get("count", 0)) > 0
    ]
    if unsupported_surface_descriptors:
        details = ", ".join(
            f"{item['raw_type']} x{item['count']} (block {item['block_index']})"
            for item in unsupported_surface_descriptors
        )
        raise ValueError(
            f"DOOR_{door_id}: export refused because drawable primitive formats "
            f"are not decoded: {details}. No partial door asset will be generated."
        )
    tim_blocks = parse_tim_blocks(bin_data)
    catalog = [(f"DOOR_{door_id}.BIN", block.image) for block in tim_blocks]

    resolved_texture_polygons, unresolved_texture_assignments = resolve_door_textures(
        model.polygons_by_group, catalog
    )
    total_polygons = sum(len(polygons) for _group, polygons in model.polygons_by_group)
    untextured_polygon_count = sum(
        1 for _group, polygons in model.polygons_by_group
        for poly in polygons if not getattr(poly, "textured", True)
    )
    expected_textured_polygons = total_polygons - untextured_polygon_count
    textured_export = resolved_texture_polygons == expected_textured_polygons

    door_root = output_root / f"DOOR_{door_id}"
    geometry_dir = door_root / "geometry"
    texture_dir = door_root / "textures"
    raw_dir = door_root / "raw"
    texture_paths: dict[tuple[str, int, int], str] = {}
    material_names: set[tuple[str, int]] = set()

    for block in tim_blocks:
        entry = block.image
        material_names.add((f"DOOR_{door_id}.BIN", entry.index))
        for row in range(entry.clut_h if entry.has_clut else 1):
            suffix = f"_pal_{row:02d}" if entry.has_clut and row else ""
            filename = f"TIM_{entry.index:02d}{suffix}.png"
            stage.export_image(bin_data, entry, row, texture_dir / filename)
            texture_paths[(f"DOOR_{door_id}.BIN", entry.index, row)] = (Path("textures") / filename).as_posix()

    textured_obj = geometry_dir / f"DOOR_{door_id}_textured.obj"
    geometry_obj = geometry_dir / f"DOOR_{door_id}_geometry.obj"
    mtl_path = geometry_dir / f"DOOR_{door_id}.mtl"
    part_stats = make_part_stats_from_polygons(model.polygons_by_group, model.vertices)
    part_roles = assign_part_roles(part_stats)
    part_stats_by_block = {int(item["block_index"]): item for item in part_stats}
    part_display_names = {
        int(block["block_index"]): part_roles.get(int(block["block_index"]), "DoorPart")
        for block in model.model_blocks
    }

    textured_lines = [f"# RESPeCt door {door_id} extracted from DOORANM.BIN",
                      f"# Vertex coordinates include an X-axis conversion of {rotation_x} degrees.",
                      f"mtllib {mtl_path.name}", "", f"o DOOR_{door_id}"]
    geometry_lines = [f"# RESPeCt door {door_id} geometry-only export", f"o DOOR_{door_id}"]
    for x, y, z in model.vertices:
        x, y, z = rotate_vertex_x(x, y, z, rotation_x)
        line = f"v {x:.6f} {y:.6f} {z:.6f}"
        textured_lines.append(line)
        geometry_lines.append(line)

    vt_index = 1
    out_triangles = 0
    current_object = None
    for group, polygons in model.polygons_by_group:
        block_index = getattr(group, "block_index", None)
        block = next((item for item in model.model_blocks
                      if item["block_index"] == block_index), None)
        coordinate_node = (block.get("coordinate_node_word_offset") if block else None)
        part_name = (part_display_names.get(int(block_index), "DoorPart")
                      if block_index is not None else "UnboundDoorGeometry")
        object_name = part_name
        if object_name != current_object:
            # The metadata comment preserves the HMD identifiers without
            # polluting the visible OBJ object name.
            if block_index is not None:
                metadata = (
                    f"# RESPeCtPart block={int(block_index)} "
                    f"coordinate={int(coordinate_node) if coordinate_node is not None else -1} "
                    f"role={part_name}"
                )
                textured_lines.append(metadata)
                geometry_lines.append(metadata)
            textured_lines.append(f"o {object_name}")
            geometry_lines.append(f"o {object_name}")
            current_object = object_name
        group_name = f"Surface_{group.kind}"
        textured_lines.append(f"g {group_name}")
        geometry_lines.append(f"g {group_name}")
        current_material = None
        for poly in polygons:
            if len(poly.vertex_indices) == 4:
                triangles = stage.quad_triangles(poly, inward=inward)
            else:
                triangles = [stage.triangle_face(poly, inward=inward)]
            for indices, corners in triangles:
                if textured_export:
                    if getattr(poly, "textured", True):
                        if poly.material_index is None or not poly.normalized_uvs:
                            raise ValueError(f"DOOR_{door_id}: texture audit inconsistent with polygon data")
                        mat = f"DOOR_{door_id}_tex_{poly.material_index:02d}"
                        if poly.palette_row:
                            mat += f"_pal_{poly.palette_row:02d}"
                    else:
                        mat = f"DOOR_{door_id}_Untextured"
                    if mat != current_material:
                        textured_lines.append(f"usemtl {mat}")
                        current_material = mat
                    if getattr(poly, "textured", True):
                        uv_refs = []
                        for corner in corners:
                            u, v = poly.normalized_uvs[corner]
                            textured_lines.append(f"vt {u:.8f} {v:.8f}")
                            uv_refs.append(vt_index)
                            vt_index += 1
                        textured_face = " ".join(
                            f"{vertex + 1}/{uv}" for vertex, uv in zip(indices, uv_refs)
                        )
                    else:
                        textured_face = " ".join(str(vertex + 1) for vertex in indices)
                    textured_lines.append(f"f {textured_face}")
                geometry_lines.append("f " + " ".join(str(v + 1) for v in indices))
                out_triangles += 1

    expected_triangles = sum(
        2 if len(poly.vertex_indices) == 4 else 1
        for _group, polygons in model.polygons_by_group for poly in polygons
    )
    geometry_obj_faces = sum(1 for line in geometry_lines if line.startswith("f "))
    if out_triangles != expected_triangles or geometry_obj_faces != expected_triangles:
        raise ValueError(
            f"DOOR_{door_id}: geometry audit failed: expected {expected_triangles} "
            f"triangles, emitted {out_triangles} triangles and {geometry_obj_faces} OBJ faces"
        )
    if textured_export:
        textured_obj_faces = sum(1 for line in textured_lines if line.startswith("f "))
        if textured_obj_faces != expected_triangles:
            raise ValueError(
                f"DOOR_{door_id}: textured OBJ has {textured_obj_faces} faces; "
                f"expected {expected_triangles}"
            )

    geometry_dir.mkdir(parents=True, exist_ok=True)
    geometry_obj.write_text("\n".join(geometry_lines) + "\n", encoding="utf-8")
    if textured_export:
        textured_obj.write_text("\n".join(textured_lines) + "\n", encoding="utf-8")
    elif textured_obj.exists():
        # Do not leave a stale/incomplete textured OBJ for downstream importers.
        textured_obj.unlink()
    stage.write_mtl(mtl_path, material_names, texture_paths)
    if textured_export and untextured_polygon_count:
        with mtl_path.open("a", encoding="utf-8") as mtl:
            mtl.write(
                f"\nnewmtl DOOR_{door_id}_Untextured\n"
                "Ka 1.0 1.0 1.0\nKd 1.0 1.0 1.0\n"
                "Ks 0.0 0.0 0.0\nd 1.0\n"
            )

    sections = model.sections
    animation = parse_door_animation(hmd_data, sections)
    camera = parse_door_camera(hmd_data, sections, animation)
    coordinates = parse_door_coordinates(
        hmd_data, sections, animation, model.model_blocks,
        extra_node_word_offsets=[camera["coordinate_node_word_offset"]],
    )
    camera_node = next(
        (node for node in coordinates
         if int(node["node_word_offset"]) == camera["coordinate_node_word_offset"]),
        None,
    )
    if camera_node is None:
        raise ValueError("FIX Camera coordinate node was not preserved in coordinate_nodes")
    camera["camera_parent_node_word_offset"] = camera_node.get("parent_node_word_offset")
    camera["coordinate_initial_transform_raw"] = camera_node["initial_transform_raw"]
    animation["coordinate_nodes"] = coordinates
    animation["camera"] = camera
    animation["model_blocks"] = [
        {
            "block_index": block["block_index"],
            "root_word_offset": block["root_word_offset"],
            "unit_offsets": block["unit_offsets"],
            "coordinate_node_word_offset": block["coordinate_node_word_offset"],
            "groups": [
                {"kind": g.kind, "raw_type": f"0x{g.raw_type:08X}", "count": g.count,
                 "record_offset": g.start, "stride": g.stride,
                 "descriptor_offset": g.descriptor_offset}
                for g in block["groups"]
            ],
            "unsupported_groups": block["unsupported_groups"],
        }
        for block in model.model_blocks
    ]
    animation_path = door_root / "animation.json"
    animation_path.parent.mkdir(parents=True, exist_ok=True)
    animation_path.write_text(json.dumps(animation, indent=2), encoding="utf-8")

    if keep_raw:
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / f"DOOR_{door_id}.HMD").write_bytes(hmd_data)
        (raw_dir / f"DOOR_{door_id}.BIN").write_bytes(bin_data)

    polygon_count = sum(g.count for g in model.groups)
    matched_polygons = resolved_texture_polygons
    manifest = {
        "door_id": door_id,
        "source_archive": "B/DOORANM.BIN",
        "segments": {
            "HMD": {"path": hmd_seg.path, "offset": hmd_seg.offset,
                    "size": hmd_seg.size, "crc32": f"{hmd_seg.crc32:08X}"},
            "BIN": {"path": bin_seg.path, "offset": bin_seg.offset,
                    "size": bin_seg.size, "crc32": f"{bin_seg.crc32:08X}"},
        },
        "geometry": {
            "vertices": len(model.vertices),
            "primitive_groups": [{"kind": g.kind, "count": g.count} for g in model.groups],
            "polygons": polygon_count,
            "textured_polygons": matched_polygons,
            "untextured_polygons": untextured_polygon_count,
            "unresolved_texture_polygons": len(unresolved_texture_assignments),
            "texture_export_mode": (
                "geometry_only_fallback" if not textured_export else
                "untextured" if untextured_polygon_count == total_polygons else
                "mixed" if untextured_polygon_count else "textured"
            ),
            "expected_triangles_from_primitives": expected_triangles,
            "geometry_obj_faces": geometry_obj_faces,
            "unresolved_texture_assignments": unresolved_texture_assignments,
            "triangles_exported": out_triangles,
            "unsupported_groups": model.unsupported_groups,
            "model_blocks": [
                {
                    "block_index": block["block_index"],
                    "root_word_offset": block["root_word_offset"],
                    "unit_offsets": block["unit_offsets"],
                    "coordinate_node_word_offset": block["coordinate_node_word_offset"],
                    "display_name": part_display_names.get(int(block["block_index"]), "DoorPart"),
                    "triangle_count": part_stats_by_block.get(int(block["block_index"]), {}).get("triangle_count", 0),
                    "groups": [
                        {"kind": g.kind, "raw_type": f"0x{g.raw_type:08X}",
                         "count": g.count, "record_offset": g.start, "stride": g.stride}
                        for g in block["groups"]
                    ],
                    "unsupported_groups": block["unsupported_groups"],
                }
                for block in model.model_blocks
            ],
            "face_direction": "inward" if inward else "outward",
            "rotation_x_degrees": rotation_x,
            "display_parts": [
                {
                    "block_index": int(block["block_index"]),
                    "coordinate_node_word_offset": block.get("coordinate_node_word_offset"),
                    "display_name": part_display_names.get(int(block["block_index"]), "DoorPart"),
                    "triangle_count": part_stats_by_block.get(int(block["block_index"]), {}).get("triangle_count", 0),
                    "bounds_min_raw": part_stats_by_block.get(int(block["block_index"]), {}).get("bounds_min", [0, 0, 0]),
                    "bounds_max_raw": part_stats_by_block.get(int(block["block_index"]), {}).get("bounds_max", [0, 0, 0]),
                }
                for block in model.model_blocks
            ],
        },
        "textures": [
            {"index": t.index, "bpp": t.image.bpp, "width": t.image.width,
             "height": t.image.h, "vram_xy_words": [t.image.x, t.image.y],
             "clut_xy": [t.image.clut_x, t.image.clut_y],
             "clut_size": [t.image.clut_w, t.image.clut_h]}
            for t in tim_blocks
        ],
        "animation": {
            "present": animation["present"],
            "track_count": animation.get("track_count", 0),
            "coordinate_nodes": coordinates,
            "camera": camera,
            "tracks": [
                {"track_index": t["track_index"],
                 "coordinate_list_index": t["coordinate_list_index"],
                 "coordinate_node_index": t["coordinate_node_index"],
                 "coordinate_node_word_offset": t["coordinate_node_word_offset"],
                 "start_key_index": t["start_key_index"],
                 "key_count": t["key_count"],
                 "speed_raw": t["speed_raw"],
                 "duration_units_total": t["duration_units_total"]}
                for t in animation.get("tracks", [])
            ],
        },
        "notes": [
            f"OBJ vertex positions use an X-axis conversion of {rotation_x} degrees (default 180).",
            "Animation key and coordinate transforms remain in original PS1 source axes and units.",
            "The Unreal importer must apply the same basis conversion to animation translations and rotation matrices as the OBJ conversion.",
            "The HMD root directory is traversed slot-by-slot, matching n_model_Bind(); no global largest-table heuristic is used.",
            "OBJ remains a static combined file, but each active HMD model block is emitted as its own named OBJ object; model_blocks and animation.json preserve the exact coordinate ownership for animation import.",
            "If any polygon has an unresolved CLUT/TPAGE-to-TIM/UV mapping, the exporter preserves all faces in the geometry-only OBJ and omits the incomplete textured OBJ; unresolved assignments are listed in the manifest.",
            "Untextured F3/F4 and subdividing F4/G4 primitive formats are emitted as actual polygon faces with a neutral material.",
            "The exporter refuses to write a door if a drawable primitive descriptor is not decoded or the output face total differs from the primitive-derived triangle total.",
            "FIX Camera parameters, projection driver, animated coordinate-node link, and source animation-track index are extracted from HMD pointer section 2.",
        ],
    }
    (door_root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="B/DOORANM.BIN from the PS1 disc")
    choose = parser.add_mutually_exclusive_group(required=True)
    choose.add_argument("--door", help="door ID in hexadecimal, e.g. 00, 2A, A4")
    choose.add_argument("--all", action="store_true", help="extract all table-listed doors")
    parser.add_argument("--output", type=Path, default=Path("door_export"))
    parser.add_argument("--table", type=Path, default=DEFAULT_TABLE)
    parser.add_argument("--face-direction", choices=("inward", "outward"), default="inward")
    parser.add_argument("--rotation-x", type=int, default=180,
                        help="X-axis conversion applied to OBJ vertices (default: 180 degrees)")
    parser.add_argument("--no-raw", action="store_true", help="do not duplicate extracted HMD/BIN segments")
    args = parser.parse_args()

    archive = args.archive.read_bytes()
    doors = parse_door_table(args.table)
    if args.door:
        door_id = args.door.upper().removeprefix("0X").zfill(2)
        if door_id not in doors:
            parser.error(f"DOOR_{door_id} is not present in the modfs_pc.h table")
        selected = [door_id]
    else:
        selected = list(doors)

    args.output.mkdir(parents=True, exist_ok=True)
    all_results = []
    errors = []
    for door_id in selected:
        door_output = args.output / f"DOOR_{door_id}"
        if door_output.exists():
            shutil.rmtree(door_output)
        try:
            result = export_door(door_id, doors[door_id], archive, args.output,
                                 inward=args.face_direction == "inward",
                                 rotation_x=args.rotation_x, keep_raw=not args.no_raw)
            all_results.append(result)
            print(
                f"DOOR_{door_id}: {result['geometry']['vertices']} verts, "
                f"{result['geometry']['polygons']} polys, "
                f"{result['textures'].__len__()} TIMs, "
                f"{result['animation']['track_count']} animation tracks"
            )
        except Exception as exc:
            if door_output.exists():
                shutil.rmtree(door_output)
            errors.append({"door_id": door_id, "error": str(exc)})
            print(f"DOOR_{door_id}: ERROR: {exc}", file=sys.stderr)
            if not args.all:
                raise

    summary = {
        "archive": str(args.archive),
        "doors_requested": len(selected),
        "doors_exported": len(all_results),
        "errors": errors,
        "doors": [
            {"door_id": item["door_id"], "vertices": item["geometry"]["vertices"],
             "polygons": item["geometry"]["polygons"], "tim_count": len(item["textures"]),
             "animation_tracks": item["animation"]["track_count"],
             "texture_export_mode": item["geometry"]["texture_export_mode"],
             "untextured_polygons": item["geometry"]["untextured_polygons"],
             "triangles_exported": item["geometry"]["triangles_exported"],
             "unresolved_texture_polygons": item["geometry"]["unresolved_texture_polygons"]}
            for item in all_results
        ],
    }
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Exported {len(all_results)}/{len(selected)} door(s); summary: {args.output / 'summary.json'}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Extract Resident Evil Survivor PS1 room-event data and index script commands.

This is an offline reader for the original disc files TEST.BIN and ROOMENV.DAT.
It does not execute the original game scripts. Unknown commands and operands are
preserved verbatim so later tools can interpret them without losing provenance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

SECTOR_SIZE = 2048
TEST_LOAD_BASE = 0x8006C118
OPCODE_TABLE_ADDR = 0x800A2B8C
OPCODE_LENGTH_ADDR = 0x800A2FC8
TRIGGER_HANDLER_TABLE_ADDR = 0x800A31B0
ROOM_SECTOR_TABLE_ADDR = 0x800A32F0
ROOMS_PER_STAGE = 30
DEFAULT_STAGE_COUNT = 18  # table slots 0..17; active game stages are 1..17


def vram_to_file_offset(address: int) -> int:
    if address < TEST_LOAD_BASE:
        raise ValueError(f"address 0x{address:08X} precedes TEST.BIN load base")
    return address - TEST_LOAD_BASE


OPCODE_TABLE_OFFSET = vram_to_file_offset(OPCODE_TABLE_ADDR)
OPCODE_LENGTH_OFFSET = vram_to_file_offset(OPCODE_LENGTH_ADDR)
TRIGGER_HANDLER_TABLE_OFFSET = vram_to_file_offset(TRIGGER_HANDLER_TABLE_ADDR)
ROOM_SECTOR_TABLE_OFFSET = vram_to_file_offset(ROOM_SECTOR_TABLE_ADDR)
OPCODE_COUNT = (OPCODE_LENGTH_OFFSET - OPCODE_TABLE_OFFSET) // 4

SECTION_FIELDS = (
    ("zones", 0x04),
    ("room_setup", 0x08),
    ("enemy_list", 0x0C),
    ("triggers", 0x10),
    ("script_texts", 0x14),
    ("scripts", 0x18),
)

CUTSCENE_COMMANDS = {
    "op_CutsceneStart",
    "op_ActorAnim", "op_ActorSetPos", "op_ActorSetRot", "op_ActorShow",
    "op_ActorMove", "op_ActorTurnTo", "op_ActorMoveTurn", "op_ActorWalk",
    "op_ActorRemove", "op_ActorFaceCamera", "op_ActorFlags", "op_ActorVanish",
    "op_CameraDetach", "op_CameraRestore", "op_CameraPan", "op_CameraPlace",
    "op_CameraMoveAim", "op_CameraMoveTurn", "op_CameraWalk", "op_CameraSet",
    "op_CameraPlayer", "op_CameraTrack", "op_SceneStart", "op_SceneEnd",
    "op_SceneSeq", "op_Sound", "op_SoundNext", "op_SoundFade", "op_Message",
    "op_Fade", "op_SkipOn", "op_SkipOff",
}
CAMERA_COMMANDS = {name for name in CUTSCENE_COMMANDS if "Camera" in name}
ACTOR_COMMANDS = {name for name in CUTSCENE_COMMANDS if "Actor" in name}


class ExtractionError(Exception):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def u16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise ExtractionError(f"u16 read outside buffer at 0x{offset:X}")
    return struct.unpack_from("<H", data, offset)[0]


def s16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise ExtractionError(f"s16 read outside buffer at 0x{offset:X}")
    return struct.unpack_from("<h", data, offset)[0]


def u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ExtractionError(f"u32 read outside buffer at 0x{offset:X}")
    return struct.unpack_from("<I", data, offset)[0]


def s32_at(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ExtractionError(f"s32 read outside buffer at 0x{offset:X}")
    return struct.unpack_from("<i", data, offset)[0]


def load_native_symbols(path: Path) -> Dict[int, str]:
    """Read module/address/name rows from tools/recomp/native.txt."""
    result: Dict[int, str] = {}
    if not path.is_file():
        return result
    row = re.compile(r"^\s*(\w+)\s+([0-9A-Fa-f]{8})\s+([A-Za-z0-9_.$~]+)\s*$")
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = row.match(line)
        if not match:
            continue
        module, address, name = match.groups()
        if module.lower() == "test":
            result[int(address, 16)] = name
    return result


@dataclass
class Opcode:
    index: int
    handler_address: int
    handler_name: Optional[str]
    length_words: int


def load_opcodes(test_bin: bytes, symbols: Dict[int, str]) -> List[Opcode]:
    needed = max(
        OPCODE_TABLE_OFFSET + OPCODE_COUNT * 4,
        OPCODE_LENGTH_OFFSET + OPCODE_COUNT,
    )
    if len(test_bin) < needed:
        raise ExtractionError(
            f"TEST.BIN is too short for script dispatch tables: {len(test_bin)} < {needed} bytes"
        )
    opcodes: List[Opcode] = []
    for index in range(OPCODE_COUNT):
        address = u32(test_bin, OPCODE_TABLE_OFFSET + index * 4)
        length = test_bin[OPCODE_LENGTH_OFFSET + index]
        opcodes.append(Opcode(index, address, symbols.get(address), length))
    return opcodes


def read_room_sector_table(
    test_bin: bytes, stage_count: int, room_sector_count: int
) -> Tuple[List[int], List[str]]:
    """Read the room-sector boundary table, allowing a partially populated last stage.

    The game indexes rooms as stage * 30 + room, but the final stage need not
    contain all 30 room slots. The table is followed by unrelated TEST.BIN
    data, so read no farther than the configured maximum and stop at the first
    value that cannot be a sector index in ROOMENV.DAT.
    """
    max_entries = stage_count * ROOMS_PER_STAGE + 1
    end = ROOM_SECTOR_TABLE_OFFSET + max_entries * 4
    if len(test_bin) < end:
        raise ExtractionError(
            f"TEST.BIN does not contain the configured maximum of {max_entries} "
            f"room-sector entries at 0x{ROOM_SECTOR_TABLE_OFFSET:X}"
        )

    values: List[int] = []
    warnings: List[str] = []
    stopped_at: Optional[Tuple[int, int]] = None
    for index in range(max_entries):
        value = u32(test_bin, ROOM_SECTOR_TABLE_OFFSET + index * 4)
        if value > room_sector_count:
            stopped_at = (index, value)
            break
        if values and value < values[-1]:
            raise ExtractionError(
                f"room-sector table decreases at entry {index}: "
                f"{values[-1]} -> {value}"
            )
        values.append(value)

    if len(values) < 2:
        detail = (
            f"; first value is 0x{stopped_at[1]:08X}"
            if stopped_at else ""
        )
        raise ExtractionError(
            "could not find at least one room-sector range in TEST.BIN" + detail
        )

    if stopped_at:
        index, value = stopped_at
        warnings.append(
            f"room-sector table stopped at boundary entry {index}; "
            f"following TEST.BIN DWORD 0x{value:08X} is not a ROOMENV.DAT "
            f"sector index. Detected {len(values) - 1} room slots."
        )
    else:
        warnings.append(
            f"room-sector table reached the configured {max_entries}-entry "
            "limit without a following non-sector value; increase --stage-count "
            "only if the game has more stage slots."
        )
    return values, warnings


def validate_sector_table(table: Sequence[int], room_env: bytes) -> List[str]:
    warnings: List[str] = []
    if len(room_env) % SECTOR_SIZE:
        raise ExtractionError(
            f"ROOMENV.DAT size {len(room_env)} is not a multiple of {SECTOR_SIZE} bytes"
        )
    sector_count = len(room_env) // SECTOR_SIZE
    if not table:
        raise ExtractionError("room-sector table is empty")
    if table[0] != 0:
        warnings.append(f"first room sector is {table[0]}, not zero")
    previous = table[0]
    for index, value in enumerate(table):
        if value < previous:
            raise ExtractionError(
                f"room-sector table decreases at entry {index}: {previous} -> {value}"
            )
        if value > sector_count:
            raise ExtractionError(
                f"room-sector table entry {index} ({value}) exceeds ROOMENV.DAT sector count ({sector_count})"
            )
        previous = value
    if table[-1] != sector_count:
        warnings.append(
            f"final room-sector entry is {table[-1]} but ROOMENV.DAT has {sector_count} sectors"
        )
    return warnings


def aligned_script_offset(value: int) -> int:
    """Mirror n_script_Start's signed rounding-to-even operation."""
    adjusted = value + (1 if value < 0 else 0)
    return (adjusted >> 1) << 1


def split_room_sections(blob: bytes) -> Tuple[Dict[str, dict], List[str]]:
    warnings: List[str] = []
    sections: Dict[str, dict] = {}
    if len(blob) < 0x1C:
        return sections, [f"event blob too small for 0x1C-byte header ({len(blob)} bytes)"]

    offsets: List[Tuple[str, int]] = []
    for name, header_offset in SECTION_FIELDS:
        value = u32(blob, header_offset)
        if value == 0:
            sections[name] = {"offset": 0, "size": 0, "present": False}
            continue
        if value < 0x1C or value >= len(blob):
            warnings.append(f"{name} offset 0x{value:X} is outside event blob")
            sections[name] = {"offset": value, "size": 0, "present": False}
            continue
        offsets.append((name, value))

    sorted_offsets = sorted({offset for _, offset in offsets})
    for name, offset in offsets:
        following = [candidate for candidate in sorted_offsets if candidate > offset]
        end = following[0] if following else len(blob)
        sections[name] = {"offset": offset, "size": end - offset, "present": True}
    return sections, warnings


def decode_script(
    script_id: int,
    script_base: int,
    signed_offset: int,
    blob: bytes,
    opcodes: Sequence[Opcode],
    stop_before: Optional[int] = None,
    max_instructions: int = 8192,
) -> dict:
    relative = aligned_script_offset(signed_offset)
    pc = script_base + relative
    result = {
        "script_id": script_id,
        "table_offset_raw": signed_offset,
        "table_offset_aligned": relative,
        "pc_offset": pc,
        "status": "ok",
        "terminator_found": False,
        "cutscene_candidate": False,
        "cutscene_markers": [],
        "instructions": [],
    }
    if pc < 0 or pc + 2 > len(blob):
        result["status"] = "invalid_script_offset"
        result["warning"] = "script PC falls outside the room event blob"
        return result
    if stop_before is not None and pc >= stop_before:
        result["status"] = "invalid_script_order"
        result["warning"] = "script PC overlaps the next script start"
        return result

    names = set()
    for _ in range(max_instructions):
        if pc + 2 > len(blob) or (stop_before is not None and pc + 2 > stop_before):
            result["status"] = "truncated"
            result["warning"] = "reached script boundary before ThreadEnd"
            break
        opcode_id = s16(blob, pc)
        if opcode_id < 0 or opcode_id >= len(opcodes):
            result["status"] = "invalid_opcode"
            result["warning"] = f"opcode {opcode_id} at 0x{pc:X} is outside dispatch table"
            break
        opcode = opcodes[opcode_id]
        if opcode.length_words <= 0:
            result["status"] = "invalid_opcode_length"
            result["warning"] = f"opcode {opcode_id} has zero length in OPLEN"
            break
        size = opcode.length_words * 2
        if pc + size > len(blob) or (stop_before is not None and pc + size > stop_before):
            result["status"] = "truncated"
            result["warning"] = f"opcode {opcode_id} extends beyond script boundary"
            break
        words = list(struct.unpack_from("<" + "h" * opcode.length_words, blob, pc))
        name = opcode.handler_name
        result["instructions"].append({
            "pc_offset": pc,
            "opcode_id": opcode_id,
            "handler_address": f"0x{opcode.handler_address:08X}",
            "handler_name": name,
            "length_words": opcode.length_words,
            "raw_words": words,
            "operand_words": words[1:],
        })
        if name:
            names.add(name)
        pc += size
        if name == "op_ThreadEnd":
            result["terminator_found"] = True
            break
    else:
        result["status"] = "instruction_limit"
        result["warning"] = f"exceeded {max_instructions} instructions without ThreadEnd"

    has_start = "op_CutsceneStart" in names
    has_scene = bool(names.intersection({"op_SceneStart", "op_SceneSeq"}))
    has_camera = bool(names.intersection(CAMERA_COMMANDS))
    has_actor = bool(names.intersection(ACTOR_COMMANDS))
    if has_start:
        result["cutscene_markers"].append("op_CutsceneStart")
    if has_scene:
        result["cutscene_markers"].append("scene_command")
    if has_camera and has_actor:
        result["cutscene_markers"].append("camera_and_actor_commands")
    result["cutscene_candidate"] = has_start or has_scene or (has_camera and has_actor)
    result["command_names"] = sorted(names)
    if not result["terminator_found"] and result["status"] == "ok":
        result["status"] = "unterminated"
        result["warning"] = "ThreadEnd not found before script boundary"
    return result


def decode_scripts(
    blob: bytes, script_base: int, opcodes: Sequence[Opcode]
) -> Tuple[List[dict], List[str]]:
    warnings: List[str] = []
    scripts: List[dict] = []
    if script_base < 0 or script_base + 4 > len(blob):
        return scripts, ["script table pointer is outside event blob"]
    # Candidate count field: validate against the block before trusting it.
    count = u16(blob, script_base)
    if count > 512:
        return scripts, [
            f"script count header ({count}) is implausible; preserving raw script section only"
        ]
    table_end = script_base + 4 + count * 4
    if table_end > len(blob):
        return scripts, [
            f"script offset table exceeds event blob ({table_end} > {len(blob)})"
        ]

    starts: List[Tuple[int, int]] = []
    for script_id in range(count):
        raw_offset = s16(blob, script_base + 4 + script_id * 4)
        pc = script_base + aligned_script_offset(raw_offset)
        if pc < 0 or pc + 2 > len(blob):
            warnings.append(f"script {script_id} has out-of-range offset {raw_offset}")
            continue
        starts.append((script_id, pc))

    ordered_pcs = sorted({pc for _, pc in starts})
    next_by_pc = {
        pc: (ordered_pcs[index + 1] if index + 1 < len(ordered_pcs) else None)
        for index, pc in enumerate(ordered_pcs)
    }
    start_map = {script_id: pc for script_id, pc in starts}
    for script_id in range(count):
        if script_id not in start_map:
            scripts.append({"script_id": script_id, "status": "invalid_script_offset"})
            continue
        pc = start_map[script_id]
        raw_offset = s16(blob, script_base + 4 + script_id * 4)
        decoded = decode_script(
            script_id, script_base, raw_offset, blob, opcodes,
            stop_before=next_by_pc.get(pc),
        )
        scripts.append(decoded)
        if decoded.get("warning"):
            warnings.append(f"script {script_id}: {decoded['warning']}")
    return scripts, warnings


def decode_triggers(
    blob: bytes,
    trigger_base: int,
    section_size: int,
    test_bin: bytes,
    symbols: Dict[int, str],
) -> Tuple[List[dict], List[str]]:
    warnings: List[str] = []
    triggers: List[dict] = []
    if trigger_base < 0 or trigger_base + 0x20 > len(blob):
        return triggers, ["trigger table pointer is outside event blob"]
    count = s16(blob, trigger_base + 0x1C)
    if count < 0 or count > 256:
        return triggers, [f"trigger count {count} is outside supported range"]
    needed = count * 0x24
    if section_size and needed > section_size:
        warnings.append(
            f"trigger records require {needed} bytes but section span is {section_size}; parsing bounded records"
        )
        count = section_size // 0x24
    handler_limit = max(
        0, (ROOM_SECTOR_TABLE_OFFSET - TRIGGER_HANDLER_TABLE_OFFSET) // 4
    )
    for index in range(count):
        offset = trigger_base + index * 0x24
        if offset + 0x24 > len(blob):
            warnings.append(f"trigger {index} is truncated")
            break
        kind = s16(blob, offset)
        handler_addr = None
        handler_name = None
        if 0 <= kind < handler_limit:
            table_offset = TRIGGER_HANDLER_TABLE_OFFSET + kind * 4
            if table_offset + 4 <= len(test_bin):
                handler_addr = u32(test_bin, table_offset)
                handler_name = symbols.get(handler_addr)
        record = {
            "index": index,
            "kind": kind,
            "id": s16(blob, offset + 2),
            "position_raw": [
                s32_at(blob, offset + 4),
                s32_at(blob, offset + 8),
                s32_at(blob, offset + 0x0C),
            ],
            "heading_raw": s16(blob, offset + 0x12),
            "facing_half_width_raw": s16(blob, offset + 0x18),
            "radius_raw": s16(blob, offset + 0x1E),
            "flag_raw": s16(blob, offset + 0x20),
            "zone_flag_raw": s16(blob, offset + 0x22),
            "handler_address": f"0x{handler_addr:08X}" if handler_addr is not None else None,
            "handler_name": handler_name,
        }
        if handler_name and ("Script" in handler_name or "Flag" in handler_name):
            record["script_index_candidate"] = record["id"]
        triggers.append(record)
    return triggers, warnings


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def export(
    test_path: Path,
    roomenv_path: Path,
    output: Path,
    repo_root: Path,
    stage_count: int = DEFAULT_STAGE_COUNT,
    selected_stages: Optional[Sequence[int]] = None,
    decode_script_streams: bool = True,
) -> dict:
    test_bin = test_path.read_bytes()
    room_env = roomenv_path.read_bytes()
    symbols = load_native_symbols(repo_root / "tools" / "recomp" / "native.txt")
    opcodes = load_opcodes(test_bin, symbols)
    sector_count = len(room_env) // SECTOR_SIZE
    sectors, table_warnings = read_room_sector_table(
        test_bin, stage_count, sector_count
    )
    warnings = validate_sector_table(sectors, room_env)
    warnings.extend(table_warnings)
    room_entry_count = len(sectors) - 1
    available_stage_count = (room_entry_count + ROOMS_PER_STAGE - 1) // ROOMS_PER_STAGE
    if not symbols:
        warnings.append(
            "tools/recomp/native.txt missing or contains no TEST symbols; handlers stay numeric"
        )

    stages = list(dict.fromkeys(selected_stages)) if selected_stages else list(range(available_stage_count))
    for stage in stages:
        if stage < 0 or stage >= available_stage_count:
            raise ExtractionError(
                f"stage {stage} has no room entries; detected stage slots are "
                f"0..{available_stage_count - 1}"
            )

    output.mkdir(parents=True, exist_ok=True)
    catalog = {
        "format": "respect-room-events",
        "format_version": 1,
        "sources": {
            "TEST.BIN": {
                "path": str(test_path),
                "size_bytes": len(test_bin),
                "sha256": sha256_bytes(test_bin),
            },
            "ROOMENV.DAT": {
                "path": str(roomenv_path),
                "size_bytes": len(room_env),
                "sha256": sha256_bytes(room_env),
            },
        },
        "layout": {
            "test_load_base": f"0x{TEST_LOAD_BASE:08X}",
            "room_sector_table_address": f"0x{ROOM_SECTOR_TABLE_ADDR:08X}",
            "room_sector_table_file_offset": f"0x{ROOM_SECTOR_TABLE_OFFSET:X}",
            "opcode_table_address": f"0x{OPCODE_TABLE_ADDR:08X}",
            "opcode_table_file_offset": f"0x{OPCODE_TABLE_OFFSET:X}",
            "opcode_length_table_address": f"0x{OPCODE_LENGTH_ADDR:08X}",
            "opcode_length_table_file_offset": f"0x{OPCODE_LENGTH_OFFSET:X}",
            "rooms_per_stage": ROOMS_PER_STAGE,
            "stage_table_slots": available_stage_count,
            "configured_stage_table_cap": stage_count,
            "room_entry_count": room_entry_count,
            "room_boundary_count": len(sectors),
            "sector_size": SECTOR_SIZE,
        },
        "opcode_count": len(opcodes),
        "symbol_count": len(symbols),
        "rooms": [],
        "warnings": warnings,
    }

    empty_count = 0
    extracted_count = 0
    candidate_count = 0
    for stage in stages:
        first_room_index = stage * ROOMS_PER_STAGE
        rooms_in_stage = min(
            ROOMS_PER_STAGE, room_entry_count - first_room_index
        )
        for room in range(rooms_in_stage):
            index = first_room_index + room
            start_sector, end_sector = sectors[index], sectors[index + 1]
            byte_start = start_sector * SECTOR_SIZE
            byte_end = end_sector * SECTOR_SIZE
            room_dir = output / f"STAGE_{stage:02d}" / f"ROOM_{room:02d}"
            room_record = {
                "stage_index": stage,
                "room_index": room,
                "event_table_index": index,
                "sector_range": [start_sector, end_sector],
                "byte_range": [byte_start, byte_end],
                "event_size_bytes": byte_end - byte_start,
                "status": "empty" if end_sector == start_sector else "extracted",
            }
            if end_sector == start_sector:
                empty_count += 1
                catalog["rooms"].append(room_record)
                continue

            blob = room_env[byte_start:byte_end]
            if len(blob) != byte_end - byte_start:
                raise ExtractionError(
                    f"short ROOMENV read for stage {stage} room {room}"
                )
            room_dir.mkdir(parents=True, exist_ok=True)
            (room_dir / "event.bin").write_bytes(blob)
            section_info, local_warnings = split_room_sections(blob)
            for name, info in section_info.items():
                if info.get("present"):
                    section_path = room_dir / "sections" / f"{name}.bin"
                    section_path.parent.mkdir(parents=True, exist_ok=True)
                    section_path.write_bytes(
                        blob[info["offset"]:info["offset"] + info["size"]]
                    )

            scripts: List[dict] = []
            script_warnings: List[str] = []
            script_base = section_info.get("scripts", {}).get("offset", 0)
            if decode_script_streams and script_base:
                scripts, script_warnings = decode_scripts(blob, script_base, opcodes)

            trigger_records: List[dict] = []
            trigger_warnings: List[str] = []
            trigger_info = section_info.get("triggers", {})
            if trigger_info.get("present"):
                trigger_records, trigger_warnings = decode_triggers(
                    blob, trigger_info["offset"], trigger_info["size"],
                    test_bin, symbols,
                )
            local_warnings.extend(script_warnings)
            local_warnings.extend(trigger_warnings)
            is_candidate = any(script.get("cutscene_candidate") for script in scripts)
            if is_candidate:
                candidate_count += 1

            room_json = {
                "format": "respect-room-event",
                "format_version": 1,
                **room_record,
                "header_raw_hex": blob[:0x1C].hex() if len(blob) >= 0x1C else blob.hex(),
                "sections": section_info,
                "triggers": trigger_records,
                "scripts": scripts,
                "cutscene_candidate": is_candidate,
                "warnings": local_warnings,
            }
            write_json(room_dir / "room.json", room_json)
            room_record["manifest_path"] = str(
                (room_dir / "room.json").relative_to(output)
            ).replace("\\", "/")
            room_record["script_count"] = len(scripts)
            room_record["cutscene_candidate"] = is_candidate
            room_record["trigger_count"] = len(trigger_records)
            room_record["warnings"] = local_warnings
            catalog["rooms"].append(room_record)
            extracted_count += 1

    catalog["summary"] = {
        "selected_stages": stages,
        "rooms_considered": sum(
            min(ROOMS_PER_STAGE, room_entry_count - stage * ROOMS_PER_STAGE)
            for stage in stages
        ),
        "rooms_extracted": extracted_count,
        "empty_room_slots": empty_count,
        "cutscene_candidate_rooms": candidate_count,
        "warnings": len(catalog["warnings"]) + sum(
            len(room.get("warnings", [])) for room in catalog["rooms"]
        ),
    }
    write_json(output / "catalog.json", catalog)
    (output / "README.txt").write_text(
        "Resident Evil Survivor PS1 room-event extraction\n\n"
        "event.bin is the complete source event block. sections/ contains raw\n"
        "slices indexed by the block header. room.json contains pointer metadata,\n"
        "trigger records and a linear script-opcode listing where it validated.\n\n"
        "Script operands remain raw 16-bit words. The listing does not execute\n"
        "branches, emulate stage-specific opcodes, or claim every candidate is a\n"
        "complete cutscene. It is an intermediate source map for later timeline\n"
        "reconstruction and an Unreal importer.\n",
        encoding="utf-8",
    )
    return catalog


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract PS1 ROOMENV.DAT room-event blocks using TEST.BIN's sector table."
    )
    parser.add_argument("test_bin", type=Path, help="Original extracted TEST.BIN")
    parser.add_argument("roomenv_dat", type=Path, help="Original extracted ROOMENV.DAT")
    parser.add_argument("--output", type=Path, default=Path("./room_events_export"))
    parser.add_argument(
        "--repo-root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument(
        "--stage-count", type=int, default=DEFAULT_STAGE_COUNT,
        help="Maximum 30-room stage slots to scan (default: 18, indexed 0..17); actual room-table length is detected",
    )
    parser.add_argument(
        "--stage", type=int, action="append", dest="stages",
        help="Export only this stage table slot; repeat to select multiple",
    )
    parser.add_argument(
        "--no-script-decode", action="store_true",
        help="Extract raw event blocks/sections without decoding opcode streams",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.stage_count <= 0 or args.stage_count > 64:
        parser.error("--stage-count must be between 1 and 64")
    try:
        catalog = export(
            args.test_bin.resolve(),
            args.roomenv_dat.resolve(),
            args.output.resolve(),
            args.repo_root.resolve(),
            stage_count=args.stage_count,
            selected_stages=args.stages,
            decode_script_streams=not args.no_script_decode,
        )
    except (ExtractionError, OSError, ValueError, struct.error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    summary = catalog["summary"]
    print("Room-event extraction complete.")
    print(f"  rooms extracted: {summary['rooms_extracted']}")
    print(f"  empty room slots: {summary['empty_room_slots']}")
    print(f"  cutscene candidate rooms: {summary['cutscene_candidate_rooms']}")
    print(f"  warnings: {summary['warnings']}")
    print(f"  output: {args.output.resolve()}")
    return 3 if summary["warnings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Extract Resident Evil Survivor PS1 footsteps from NOISE.BIN.

Run from a RESPeCt checkout:
    py tools/extract_footsteps.py path/to/NOISE.BIN --output footsteps_export

Uses only the Python standard library and checked-in RESPeCt tables:
    port/src/mods/tables/modfs_pc_noise.h
    port/src/mods/tables/modfs_pc_sfx_events.h
    tools/mod_tables/mod_sfxevents.py (PC room -> PS1 stage/room map)

No KERNEL.BIN, TEST.BIN, NumPy, or external decoder is needed. Native
NOISE.BIN offsets are taken from the checked-in profile table. The script
checks the expected native file size and bank metadata before extracting.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import struct
import sys
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

POS = (0, 60, 115, 98, 122)
NEG = (0, 0, -52, -55, -60)


class ExtractionError(RuntimeError):
    pass


@dataclass(frozen=True)
class NoisePart:
    block: int
    native_offset: int
    pc_offset: int
    size: int
    crc: int
    writable: int
    header_crc: int
    body: int
    programs: int
    waves: int
    spu_bytes: int


@dataclass(frozen=True)
class FootstepRef:
    pc_wav: str
    pc_room: int
    ps1_stage: int
    ps1_room: int
    floor: int
    foot: str
    noise_block: int
    waveform: int
    rank: int


def u16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise ExtractionError(f"u16 fuera del archivo en 0x{offset:X}")
    return struct.unpack_from("<H", data, offset)[0]


def u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ExtractionError(f"u32 fuera del archivo en 0x{offset:X}")
    return struct.unpack_from("<I", data, offset)[0]


def parse_noise_profile(path: Path) -> Tuple[int, Dict[int, NoisePart]]:
    if not path.is_file():
        raise ExtractionError(f"No existe la tabla: {path}")
    source = path.read_text(encoding="utf-8")
    match = re.search(r"#define\s+MODFS_PC_NOISE_NATIVE_SIZE\s+(\d+)u", source)
    if not match:
        raise ExtractionError(f"No pude leer MODFS_PC_NOISE_NATIVE_SIZE de {path}")
    native_size = int(match.group(1))
    parts: Dict[int, NoisePart] = {}
    for line in source.splitlines():
        row = re.match(r"\s*\{([^}]+)\}", line)
        if not row:
            continue
        values = [int(value) for value in re.findall(r"(\d+)u", row.group(1))]
        if len(values) != 11:
            continue
        part = NoisePart(*values)
        if part.block in parts:
            raise ExtractionError(f"Bloque duplicado en modfs_pc_noise.h: {part.block}")
        parts[part.block] = part
    if not parts:
        raise ExtractionError(f"No se pudieron leer bloques de {path}")
    return native_size, parts


def parse_pc_rooms(path: Path) -> List[Tuple[int, int]]:
    source = path.read_text(encoding="utf-8")
    match = re.search(r"PC_ROOMS\s*=\s*\[(.*?)\]", source, re.S)
    if not match:
        raise ExtractionError(f"No pude leer PC_ROOMS de {path}")
    rooms = [(int(stage), int(room)) for stage, room in re.findall(r"\((\d+)\s*,\s*(\d+)\)", match.group(1))]
    if not rooms:
        raise ExtractionError(f"La tabla PC_ROOMS está vacía: {path}")
    return rooms


def parse_footstep_table(path: Path, pc_rooms: List[Tuple[int, int]]) -> List[FootstepRef]:
    source = path.read_text(encoding="utf-8")
    pattern = re.compile(
        r'\{"(WAV/FOOT/(\d{3})-(\d)([LR])\.WAV)",\s*(\d+)u,\s*(\d+)u,\s*(\d+)u\}'
    )
    refs: List[FootstepRef] = []
    for match in pattern.finditer(source):
        pc_wav, room_text, floor_text, foot, block_text, waveform_text, rank_text = match.groups()
        pc_room = int(room_text)
        if pc_room >= len(pc_rooms):
            raise ExtractionError(f"La referencia {pc_wav} excede PC_ROOMS ({len(pc_rooms)} entradas)")
        stage, ps1_room = pc_rooms[pc_room]
        refs.append(FootstepRef(
            pc_wav=pc_wav,
            pc_room=pc_room,
            ps1_stage=stage,
            ps1_room=ps1_room,
            floor=int(floor_text),
            foot=foot,
            noise_block=int(block_text),
            waveform=int(waveform_text),
            rank=int(rank_text),
        ))
    if not refs:
        raise ExtractionError(f"No encontré referencias WAV/FOOT en {path}")
    return refs


def parse_bank(noise: bytes, part: NoisePart) -> dict:
    start, size = part.native_offset, part.size
    if start < 0 or size < 16 or start + size > len(noise):
        raise ExtractionError(f"Bloque {part.block}: rango fuera de NOISE.BIN")
    block = noise[start:start + size]
    count = u32(block, 0)
    if not 2 <= count <= 8 or 4 + count * 4 > size:
        raise ExtractionError(f"Bloque {part.block}: tabla de partes VAB inválida")
    offsets = struct.unpack_from("<" + "I" * count, block, 4)
    vh, body = offsets[0], offsets[-1]
    if (vh != 4 + 4 * count or vh + 32 > size or body > size or
            tuple(offsets) != tuple(sorted(offsets)) or block[vh:vh + 4] != b"pBAV"):
        raise ExtractionError(f"Bloque {part.block}: cabecera VAB inválida")
    programs = u16(block, vh + 18)
    waves = u16(block, vh + 22)
    table = vh + 32 + 2048 + 512 * programs
    if programs > 128 or not 1 <= waves <= 255 or table + 512 > body:
        raise ExtractionError(f"Bloque {part.block}: cantidades VAB inválidas")
    if u16(block, table) != 0:
        raise ExtractionError(f"Bloque {part.block}: waveform reservado 0 dejó de ser cero")
    total = sum(u16(block, table + 2 * i) * 8 for i in range(1, waves + 1))
    if body + total > size:
        raise ExtractionError(f"Bloque {part.block}: los VAG exceden el bloque")
    if (body, programs, waves) != (part.body, part.programs, part.waves):
        raise ExtractionError(
            f"Bloque {part.block}: la forma real del VAB no coincide con modfs_pc_noise.h "
            f"(body/programs/waves={body}/{programs}/{waves}; esperado "
            f"{part.body}/{part.programs}/{part.waves})"
        )
    return {"start": start, "size": size, "vh": vh, "body": body,
            "programs": programs, "waves": waves, "table": table, "block": block}


def waveform_info(bank: dict, waveform: int, source_block: int) -> Tuple[int, int, bytes, dict]:
    if not 1 <= waveform <= bank["waves"]:
        raise ExtractionError(
            f"Bloque {source_block}: waveform {waveform} fuera del rango 1..{bank['waves']}"
        )
    sizes = [u16(bank["block"], bank["table"] + 2 * index)
             * 8 for index in range(1, bank["waves"] + 1)]
    local_offset = bank["body"] + sum(sizes[:waveform - 1])
    byte_size = sizes[waveform - 1]
    raw = bank["block"][local_offset:local_offset + byte_size]
    if len(raw) != byte_size or byte_size == 0 or byte_size % 16:
        raise ExtractionError(f"Bloque {source_block}, waveform {waveform}: tamaño VAG inválido")

    tone_base = bank["vh"] + 32 + 2048
    rate = None
    for index in range(16 * bank["programs"]):
        tone = tone_base + index * 32
        if u16(bank["block"], tone + 22) == waveform:
            center_note = bank["block"][tone + 4]
            fine_tune = bank["block"][tone + 5]
            rate = int(44100.0 * math.pow(2.0, (60.0 - center_note + fine_tune / 128.0) / 12.0) + 0.5)
            break
    if rate is None:
        rate = 22050
    absolute_offset = bank["start"] + local_offset
    return absolute_offset, byte_size, raw, {"sample_rate": rate, "tone_rate_fallback": rate == 22050 and not any(
        u16(bank["block"], tone_base + index * 32 + 22) == waveform
        for index in range(16 * bank["programs"])
    )}


def vag_shape(raw: bytes) -> dict:
    if not raw or len(raw) % 16:
        raise ExtractionError("Datos VAG vacíos o no alineados a bloques de 16 bytes")
    block_count = len(raw) // 16
    lead = int(block_count > 1 and raw[:16] == bytes(16))
    last = lead
    while last + 1 < block_count and not (raw[last * 16 + 1] & 1):
        last += 1
    data_blocks = last + 1 - lead
    tail_blocks = block_count - 1 - last
    loop = bool(not tail_blocks and (raw[last * 16 + 1] & 2))
    loop_from = 0
    if loop:
        for index in range(lead, last + 1):
            if raw[index * 16 + 1] & 4:
                loop_from = index - lead
                break
    return {"lead_blocks": lead, "data_blocks": data_blocks,
            "tail_blocks": tail_blocks, "loop": loop, "loop_from_block": loop_from,
            "total_blocks": block_count}


def decode_vag(raw: bytes) -> Tuple[List[int], dict]:
    shape = vag_shape(raw)
    decoded: List[int] = []
    h0 = h1 = 0
    for block_index in range(len(raw) // 16):
        block = raw[block_index * 16:(block_index + 1) * 16]
        shift = block[0] & 0x0F
        filt = (block[0] >> 4) & 0x07
        if filt > 4:
            filt = 0
        if shift > 12:
            shift = 9
        for sample_index in range(28):
            nibble_byte = block[2 + sample_index // 2]
            nibble = (nibble_byte >> ((sample_index & 1) * 4)) & 0x0F
            if nibble & 8:
                nibble -= 16
            prediction = (h0 * POS[filt] + h1 * NEG[filt] + 32) >> 6
            sample = ((nibble * 4096) >> shift) + prediction
            sample = max(-32768, min(32767, sample))
            decoded.append(sample)
            h1, h0 = h0, sample
    first = shape["lead_blocks"] * 28
    last = (shape["lead_blocks"] + shape["data_blocks"]) * 28
    audible = decoded[first:last]
    if not audible:
        raise ExtractionError("El VAG no contiene bloques de audio reproducibles")
    return audible, shape


def wav_chunk(kind: bytes, payload: bytes) -> bytes:
    chunk = kind + struct.pack("<I", len(payload)) + payload
    if len(payload) & 1:
        chunk += b"\x00"
    return chunk


def write_wav(path: Path, samples: List[int], sample_rate: int, shape: dict) -> None:
    if not samples:
        raise ExtractionError(f"No hay muestras para escribir: {path}")
    pcm = struct.pack("<" + "h" * len(samples), *samples)
    fmt = struct.pack("<HHIIHH", 1, 1, sample_rate, sample_rate * 2, 2, 16)
    chunks = [wav_chunk(b"fmt ", fmt)]
    if shape["loop"]:
        loop_start = min(shape["loop_from_block"] * 28, len(samples) - 1)
        smpl = struct.pack(
            "<9I6I", 0, 0, int(1_000_000_000 / sample_rate), 60, 0, 0, 0,
            1, 0, 0, 0, loop_start, len(samples) - 1, 0, 0
        )
        chunks.append(wav_chunk(b"smpl", smpl))
    chunks.append(wav_chunk(b"data", pcm))
    body = b"WAVE" + b"".join(chunks)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def write_mapping_csv(path: Path, refs: List[FootstepRef]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["pc_wav", "pc_room", "ps1_stage", "ps1_room", "floor", "foot",
              "noise_block", "waveform", "rank", "sample_wav"]
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for ref in refs:
            writer.writerow({
                **asdict(ref),
                "sample_wav": f"samples/NOISE_{ref.noise_block:03d}_{ref.waveform:02d}.wav",
            })


def self_test() -> None:
    data = bytearray(3136)
    struct.pack_into("<III", data, 0, 2, 12, 3120)
    data[12:16] = b"pBAV"
    struct.pack_into("<H", data, 12 + 18, 1)
    struct.pack_into("<H", data, 12 + 22, 1)
    data[12 + 32] = 1
    tone_base = 12 + 32 + 2048
    data[tone_base + 4] = 60
    data[tone_base + 5] = 0
    struct.pack_into("<H", data, tone_base + 22, 1)
    table = 12 + 32 + 2048 + 512
    struct.pack_into("<H", data, table + 2, 2)
    data[3120 + 1] = 1
    part = NoisePart(0, 0, 0, len(data), 0, 1, 0, 3120, 1, 1, 16)
    bank = parse_bank(bytes(data), part)
    offset, size, raw, meta = waveform_info(bank, 1, 0)
    samples, shape = decode_vag(raw)
    assert offset == 3120 and size == 16 and meta["sample_rate"] == 44100
    assert len(samples) == 28 and shape["data_blocks"] == 1
    assert set(samples) == {0}
    print("Self-test OK: VAB parsing, VAG ADPCM decode, 44.1 kHz rate and 28 samples.")


def extract(noise_path: Path, output: Path, repo_root: Path) -> dict:
    tables = repo_root / "port" / "src" / "mods" / "tables"
    tool_tables = repo_root / "tools" / "mod_tables"
    native_size, parts = parse_noise_profile(tables / "modfs_pc_noise.h")
    refs = parse_footstep_table(tables / "modfs_pc_sfx_events.h",
                                parse_pc_rooms(tool_tables / "mod_sfxevents.py"))
    noise = noise_path.read_bytes()
    if len(noise) != native_size:
        raise ExtractionError(
            f"NOISE.BIN mide {len(noise):,} bytes; esta tabla corresponde a {native_size:,} bytes. "
            "Comprueba que sea el NOISE.BIN original de la edición USA compatible con RESPeCt."
        )

    required_blocks = sorted({ref.noise_block for ref in refs})
    missing = [block for block in required_blocks if block not in parts]
    if missing:
        raise ExtractionError(f"Bloques de footsteps ausentes en modfs_pc_noise.h: {missing}")

    output.mkdir(parents=True, exist_ok=True)
    (output / "samples").mkdir(exist_ok=True)
    (output / "raw_adpcm").mkdir(exist_ok=True)
    write_mapping_csv(output / "footsteps_mapping.csv", refs)

    banks: Dict[int, dict] = {}
    samples_seen: Dict[Tuple[int, int], dict] = {}
    warnings: List[str] = []
    for ref in refs:
        key = (ref.noise_block, ref.waveform)
        if key in samples_seen:
            samples_seen[key]["reference_count"] += 1
            continue
        part = parts[ref.noise_block]
        if ref.noise_block not in banks:
            banks[ref.noise_block] = parse_bank(noise, part)
        bank = banks[ref.noise_block]
        offset, byte_size, raw, meta = waveform_info(bank, ref.waveform, ref.noise_block)
        samples, shape = decode_vag(raw)
        wav_rel = f"samples/NOISE_{ref.noise_block:03d}_{ref.waveform:02d}.wav"
        adpcm_rel = f"raw_adpcm/NOISE_{ref.noise_block:03d}_{ref.waveform:02d}.adpcm"
        write_wav(output / wav_rel, samples, meta["sample_rate"], shape)
        (output / adpcm_rel).write_bytes(raw)
        if meta["tone_rate_fallback"]:
            warnings.append(f"Bloque {ref.noise_block}, waveform {ref.waveform}: sin tono asociado; se usó 22050 Hz (fallback del juego).")
        samples_seen[key] = {
            "noise_block": ref.noise_block,
            "waveform": ref.waveform,
            "noise_offset": offset,
            "adpcm_size": byte_size,
            "adpcm_crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08X}",
            "sample_rate": meta["sample_rate"],
            "frames": len(samples),
            "duration_seconds": round(len(samples) / meta["sample_rate"], 6),
            "lead_blocks": shape["lead_blocks"],
            "tail_blocks": shape["tail_blocks"],
            "loop": shape["loop"],
            "loop_start_frame": shape["loop_from_block"] * 28 if shape["loop"] else None,
            "wav_path": wav_rel,
            "adpcm_path": adpcm_rel,
            "reference_count": 1,
        }

    sample_rows = sorted(samples_seen.values(), key=lambda x: (x["noise_block"], x["waveform"]))
    with (output / "footsteps_samples.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(sample_rows[0].keys()))
        writer.writeheader()
        writer.writerows(sample_rows)

    manifest = {
        "tool": "extract_footsteps.py",
        "source": str(noise_path.resolve()),
        "source_size": len(noise),
        "source_sha256": hashlib.sha256(noise).hexdigest(),
        "noise_profile": "port/src/mods/tables/modfs_pc_noise.h",
        "footstep_mapping": "port/src/mods/tables/modfs_pc_sfx_events.h",
        "pc_room_to_ps1_room": "tools/mod_tables/mod_sfxevents.py: PC_ROOMS",
        "counts": {
            "pc_footstep_references": len(refs),
            "pc_rooms": len({ref.pc_room for ref in refs}),
            "ps1_noise_blocks": len(required_blocks),
            "unique_block_waveforms": len(sample_rows),
            "decoded_wav_files": len(sample_rows),
        },
        "warnings": warnings,
        "notes": [
            "L/R rows are PC-side event aliases. The PS1 mapping points both feet at the same waveform where the table says so.",
            "The WAV contains the audible VAG portion; leading/trailing silent ADPCM blocks are removed after decoding.",
            "raw_adpcm/*.adpcm stores the exact ADPCM waveform bytes from NOISE.BIN, without a synthetic VAGp wrapper.",
        ],
        "samples": sample_rows,
    }
    (output / "extraction_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    (output / "README.txt").write_text(
        "Resident Evil Survivor — footsteps extraction\n\n"
        "samples/              Decoded mono PCM WAVs (16-bit, original VAB playback rate).\n"
        "raw_adpcm/            Exact ADPCM bytes copied from each source waveform.\n"
        "footsteps_mapping.csv PC room/floor/foot -> PS1 stage/room + NOISE block/waveform.\n"
        "footsteps_samples.csv One row per unique decoded waveform, with offsets/rates/durations.\n"
        "extraction_manifest.json Source hash, counts, warnings and per-sample details.\n\n"
        "L/R are PC-side aliases; they may resolve to the same PS1 VAG.\n"
        "The rank column is preserved from RESPeCt's routing table and is not a physical audio channel.\n",
        encoding="utf-8"
    )
    return manifest


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Extract Resident Evil Survivor footsteps from the original PS1 NOISE.BIN.")
    parser.add_argument("noise", nargs="?", type=Path, help="Original NOISE.BIN from the extracted disc")
    parser.add_argument("--output", type=Path, default=Path("./footsteps_export"), help="Output directory")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="RESPeCt repository root (default: detected from this script's location)")
    parser.add_argument("--self-test", action="store_true", help="Run an in-memory decoder self-test and exit")
    args = parser.parse_args(argv)
    if args.self_test:
        self_test()
        return 0
    if args.noise is None:
        parser.error("indica el archivo NOISE.BIN")
    try:
        manifest = extract(args.noise.resolve(), args.output.resolve(), args.repo_root.resolve())
    except (ExtractionError, OSError, ValueError, struct.error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("\nFootsteps extraídos correctamente.")
    for key, value in manifest["counts"].items():
        print(f"  {key}: {value}")
    print(f"  advertencias: {len(manifest['warnings'])}")
    print(f"  salida: {args.output.resolve()}")
    return 0 if not manifest["warnings"] else 3


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Extract the ORIGINAL PS1 audio stored in NOISE.BIN.

This tool is intentionally independent of the PC port's PSX_DATA/WAV files
and of RESPeCt's PC-name mapping tables.

Usage:
    py tools/extract_ps1_audio.py NOISE.BIN KERNEL.BIN --output PS1_AUDIO_EXPORT
    py tools/extract_ps1_audio.py --self-test

Inputs must come from the same PS1 disc image. The script uses the kernel's
NOISE block-offset table, preserves each original bank and VAG ADPCM payload,
decodes unique VAG payloads to mono PCM WAV, and exports bank/slot/tone/sequence
catalogues. It uses only Python's standard library.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import shutil
import struct
import sys
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SECTOR_SIZE = 2048
NOISE_TABLE_VA = 0x80058D2C
MAX_BANK_BOUNDARIES = 1024
POS = (0, 60, 115, 98, 122)
NEG = (0, 0, -52, -55, -60)


class ExtractionError(RuntimeError):
    pass


@dataclass
class Bank:
    index: int
    start_sector: int
    end_sector: int
    data: bytes
    part_count: int
    offsets: Tuple[int, ...]
    header_offset: int
    body_offset: int
    program_count: int
    waveform_count: int
    size_table_offset: int
    waveform_sizes: List[int]
    program_tones: List[dict]
    status: str = "OK"
    error: str = ""

    @property
    def file_offset(self) -> int:
        return self.start_sector * SECTOR_SIZE

    @property
    def file_size(self) -> int:
        return len(self.data)


def u16(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 2 > len(data):
        raise ExtractionError(f"u16 fuera de rango: 0x{offset:X}")
    return struct.unpack_from("<H", data, offset)[0]


def u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ExtractionError(f"u32 fuera de rango: 0x{offset:X}")
    return struct.unpack_from("<I", data, offset)[0]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def crc32(data: bytes) -> str:
    return f"{zlib.crc32(data) & 0xFFFFFFFF:08X}"


def read_bank_boundaries(noise: bytes, kernel: bytes) -> List[int]:
    """Read the same KERNEL.BIN table used by RESPeCt's native PS1 code."""
    if len(noise) % SECTOR_SIZE:
        raise ExtractionError(
            f"NOISE.BIN no está alineado a sectores de {SECTOR_SIZE} bytes "
            f"(tamaño={len(noise):,})."
        )
    if len(kernel) < 0x1C:
        raise ExtractionError("KERNEL.BIN es demasiado pequeño para leer su base en 0x18.")

    kernel_load_address = u32(kernel, 0x18)
    table_offset = SECTOR_SIZE + NOISE_TABLE_VA - kernel_load_address
    if table_offset < 0 or table_offset + 4 > len(kernel):
        raise ExtractionError(
            "La tabla de bancos calculada queda fuera de KERNEL.BIN: "
            f"offset=0x{table_offset:X}, load_address=0x{kernel_load_address:X}."
        )

    total_sectors = len(noise) // SECTOR_SIZE
    boundaries: List[int] = []
    for index in range(MAX_BANK_BOUNDARIES):
        at = table_offset + index * 4
        if at + 4 > len(kernel):
            raise ExtractionError(
                f"KERNEL.BIN termina antes del final de la tabla (entrada {index})."
            )
        sector = u32(kernel, at)
        if not boundaries and sector != 0:
            raise ExtractionError(
                f"La primera entrada de la tabla NOISE no es cero: {sector}."
            )
        if boundaries and sector < boundaries[-1]:
            raise ExtractionError(
                f"Offsets de bancos no monótonos en la entrada {index}: "
                f"{boundaries[-1]} -> {sector}."
            )
        if sector > total_sectors:
            raise ExtractionError(
                f"Offset de banco {sector} excede NOISE.BIN ({total_sectors} sectores)."
            )
        boundaries.append(sector)
        if sector == total_sectors:
            break
    else:
        raise ExtractionError(
            f"No apareció el final de NOISE.BIN en las primeras {MAX_BANK_BOUNDARIES} entradas."
        )

    if len(boundaries) < 2 or boundaries[-1] != total_sectors:
        raise ExtractionError("La tabla de KERNEL.BIN no termina exactamente al final de NOISE.BIN.")
    return boundaries


def parse_bank(index: int, start_sector: int, end_sector: int, block: bytes) -> Bank:
    """Validate VAB layout and enumerate the waveform and tone references."""
    if end_sector <= start_sector:
        raise ExtractionError("bloque vacío o de longitud negativa")
    if len(block) < 16:
        raise ExtractionError("bloque demasiado pequeño")

    part_count = u32(block, 0)
    if not 2 <= part_count <= 8 or 4 + part_count * 4 > len(block):
        raise ExtractionError(f"tabla de offsets inválida: part_count={part_count}")
    offsets = tuple(struct.unpack_from("<" + "I" * part_count, block, 4))
    if tuple(sorted(offsets)) != offsets:
        raise ExtractionError("offsets internos no monótonos")
    if offsets[0] < 4 + part_count * 4 or offsets[-1] > len(block):
        raise ExtractionError("offsets internos fuera del bloque")

    header_offset = offsets[0]
    body_offset = offsets[-1]
    if header_offset + 32 > len(block) or block[header_offset:header_offset + 4] != b"pBAV":
        raise ExtractionError("no se encontró la cabecera VAB pBAV")

    program_count = u16(block, header_offset + 18)
    waveform_count = u16(block, header_offset + 22)
    if program_count > 128 or waveform_count > 255:
        raise ExtractionError(
            f"conteos VAB fuera de rango: programs={program_count}, waves={waveform_count}"
        )

    size_table_offset = header_offset + 32 + 2048 + 512 * program_count
    if size_table_offset + 512 > body_offset:
        raise ExtractionError("tabla de tamaños de waveform fuera del área de cabecera")
    if u16(block, size_table_offset) != 0:
        raise ExtractionError("la entrada reservada de waveform 0 no es cero")

    waveform_sizes = [
        u16(block, size_table_offset + 2 * waveform) * 8
        for waveform in range(1, waveform_count + 1)
    ]
    if any(size % 16 for size in waveform_sizes):
        raise ExtractionError("se encontró un tamaño VAG no alineado a bloques de 16 bytes")
    if body_offset + sum(waveform_sizes) > len(block):
        raise ExtractionError("las muestras VAG exceden el tamaño del bloque")

    # VAB program records occupy 128 * 16 bytes. Tone records are compacted
    # by occupied program, with 16 fixed 32-byte slots per occupied program.
    program_table = header_offset + 32
    tone_base = program_table + 2048
    program_tones: List[dict] = []
    compact_program = 0
    for program_number in range(128):
        record_at = program_table + program_number * 16
        tone_count = block[record_at]
        if not tone_count:
            continue
        if tone_count > 16:
            raise ExtractionError(
                f"program {program_number} declara {tone_count} tonos (máximo 16)."
            )
        if compact_program >= program_count:
            raise ExtractionError("más programas ocupados que los declarados en la cabecera VAB")

        program_raw = block[record_at:record_at + 16]
        program_tone_base = tone_base + compact_program * 512
        for tone_index in range(tone_count):
            tone_at = program_tone_base + tone_index * 32
            tone = block[tone_at:tone_at + 32]
            waveform = u16(block, tone_at + 22)
            if waveform > waveform_count:
                raise ExtractionError(
                    f"program {program_number}, tone {tone_index}: "
                    f"waveform {waveform} supera {waveform_count}."
                )
            if waveform == 0:
                continue
            center_note = tone[4]
            fine_tune = tone[5]
            note60_rate = int(
                44100.0 * math.pow(2.0, (60.0 - center_note + fine_tune / 128.0) / 12.0) + 0.5
            )
            program_tones.append({
                "program_number": program_number,
                "program_ordinal": compact_program,
                "tone_index": tone_index,
                "waveform": waveform,
                "center_note": center_note,
                "fine_tune": fine_tune,
                "note60_rate_hz": note60_rate,
                "program_raw_hex": program_raw.hex().upper(),
                "tone_raw_hex": tone.hex().upper(),
                "tone_block_offset": tone_at,
            })
        compact_program += 1

    if compact_program != program_count:
        raise ExtractionError(
            f"cabecera declara {program_count} programas ocupados, encontrados {compact_program}."
        )

    return Bank(
        index=index,
        start_sector=start_sector,
        end_sector=end_sector,
        data=block,
        part_count=part_count,
        offsets=offsets,
        header_offset=header_offset,
        body_offset=body_offset,
        program_count=program_count,
        waveform_count=waveform_count,
        size_table_offset=size_table_offset,
        waveform_sizes=waveform_sizes,
        program_tones=program_tones,
    )


def vag_offset_in_bank(bank: Bank, waveform: int) -> int:
    if not 1 <= waveform <= bank.waveform_count:
        raise ExtractionError(
            f"bank {bank.index}: waveform {waveform} fuera de 1..{bank.waveform_count}"
        )
    return bank.body_offset + sum(bank.waveform_sizes[:waveform - 1])


def vag_shape(raw: bytes) -> dict:
    if not raw or len(raw) % 16:
        raise ExtractionError("muestra VAG vacía o no alineada a bloques de 16 bytes")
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
        for block_index in range(lead, last + 1):
            if raw[block_index * 16 + 1] & 4:
                loop_from = block_index - lead
                break
    return {
        "lead_blocks": lead,
        "data_blocks": data_blocks,
        "tail_blocks": tail_blocks,
        "loop": loop,
        "loop_from_block": loop_from,
        "total_blocks": block_count,
    }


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
            byte = block[2 + sample_index // 2]
            nibble = (byte >> ((sample_index & 1) * 4)) & 0x0F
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
        raise ExtractionError("VAG no contiene bloques audibles")
    return audible, shape


def write_wav(path: Path, samples: List[int], rate: int, shape: dict) -> None:
    if not samples or rate <= 0:
        raise ExtractionError(f"PCM WAV inválido: {path}")
    pcm = struct.pack("<" + "h" * len(samples), *samples)
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)

    def chunk(name: bytes, payload: bytes) -> bytes:
        result = name + struct.pack("<I", len(payload)) + payload
        return result + (b"\0" if len(payload) & 1 else b"")

    chunks = [chunk(b"fmt ", fmt)]
    if shape["loop"]:
        loop_start = min(shape["loop_from_block"] * 28, len(samples) - 1)
        smpl = struct.pack(
            "<9I6I",
            0, 0, int(1_000_000_000 / rate), 60, 0, 0, 0, 1, 0,
            0, 0, loop_start, len(samples) - 1, 0, 0
        )
        chunks.append(chunk(b"smpl", smpl))
    chunks.append(chunk(b"data", pcm))
    body = b"WAVE" + b"".join(chunks)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def write_csv(path: Path, fields: List[str], rows: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def ensure_output(output: Path, force: bool) -> None:
    if output.exists():
        if not output.is_dir():
            raise ExtractionError(f"La salida existe y no es una carpeta: {output}")
        if any(output.iterdir()):
            if not force:
                raise ExtractionError(
                    f"La carpeta de salida no está vacía: {output}. "
                    "Usa otra carpeta o --force para reemplazarla."
                )
            shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)


def extract(noise_path: Path, kernel_path: Path, output: Path, force: bool = False) -> dict:
    if not noise_path.is_file():
        raise ExtractionError(f"No existe NOISE.BIN: {noise_path}")
    if not kernel_path.is_file():
        raise ExtractionError(f"No existe KERNEL.BIN: {kernel_path}")

    noise = noise_path.read_bytes()
    kernel = kernel_path.read_bytes()
    boundaries = read_bank_boundaries(noise, kernel)
    ensure_output(output, force)

    raw_bank_dir = output / "RAW" / "BANKS"
    raw_sample_dir = output / "RAW" / "ADPCM"
    wav_dir = output / "WAV" / "UNIQUE"
    sequence_dir = output / "MUSIC_SEQUENCES"
    for directory in (raw_bank_dir, raw_sample_dir, wav_dir, sequence_dir):
        directory.mkdir(parents=True, exist_ok=True)

    banks: List[Bank] = []
    bank_rows: List[dict] = []
    slot_rows: List[dict] = []
    tone_rows: List[dict] = []
    sequence_rows: List[dict] = []
    samples: Dict[str, dict] = {}
    sample_hash_to_id: Dict[str, str] = {}
    bank_errors: List[dict] = []

    for bank_index, (start_sector, end_sector) in enumerate(zip(boundaries, boundaries[1:])):
        start = start_sector * SECTOR_SIZE
        end = end_sector * SECTOR_SIZE
        block = noise[start:end]
        raw_bank_rel = f"RAW/BANKS/BANK_{bank_index:03d}.bin"
        (output / raw_bank_rel).write_bytes(block)

        try:
            bank = parse_bank(bank_index, start_sector, end_sector, block)
        except ExtractionError as exc:
            bank_rows.append({
                "bank": bank_index, "start_sector": start_sector, "end_sector": end_sector,
                "file_offset": start, "file_size": len(block), "part_count": "",
                "header_offset": "", "body_offset": "", "program_count": "",
                "waveform_count": "", "sequence_count": "", "status": "INVALID",
                "error": str(exc), "raw_bank": raw_bank_rel,
            })
            bank_errors.append({"bank": bank_index, "error": str(exc)})
            continue

        banks.append(bank)
        bank_rows.append({
            "bank": bank_index, "start_sector": start_sector, "end_sector": end_sector,
            "file_offset": start, "file_size": len(block), "part_count": bank.part_count,
            "header_offset": bank.header_offset, "body_offset": bank.body_offset,
            "program_count": bank.program_count, "waveform_count": bank.waveform_count,
            "sequence_count": max(0, bank.part_count - 2), "status": "OK",
            "error": "", "raw_bank": raw_bank_rel,
        })

        bank_tones: Dict[int, List[dict]] = {}
        sequence_rows_before = len(sequence_rows)
        for tone in bank.program_tones:
            tone_rows.append({"bank": bank_index, **tone})
            bank_tones.setdefault(tone["waveform"], []).append(tone)

        for waveform in range(1, bank.waveform_count + 1):
            local_offset = vag_offset_in_bank(bank, waveform)
            waveform_size = bank.waveform_sizes[waveform - 1]
            raw = block[local_offset:local_offset + waveform_size]
            if waveform_size == 0:
                slot_rows.append({
                    "bank": bank_index, "waveform": waveform, "sample_id": "",
                    "sha256": "", "crc32": "", "file_offset": start + local_offset,
                    "offset_in_bank": local_offset, "adpcm_bytes": 0,
                    "tone_reference_count": len(bank_tones.get(waveform, [])),
                    "raw_file": "", "wav_file": "", "status": "EMPTY_SLOT",
                })
                continue
            if not raw or len(raw) != waveform_size:
                raise ExtractionError(
                    f"bank {bank_index}, waveform {waveform}: lectura ADPCM truncada"
                )
            digest = sha256(raw)
            sample_id = sample_hash_to_id.get(digest)
            if sample_id is None:
                sample_id = f"PS1SFX_{digest[:16].upper()}"
                # Detect the unlikely event of a 64-bit prefix collision.
                if any(item["sample_id"] == sample_id and item["sha256"] != digest for item in samples.values()):
                    sample_id = f"PS1SFX_{digest[:24].upper()}"
                sample_hash_to_id[digest] = sample_id

                tones = bank_tones.get(waveform, [])
                preferred_rate = tones[0]["note60_rate_hz"] if tones else 22050
                pcm, shape = decode_vag(raw)
                raw_rel = f"RAW/ADPCM/{sample_id}.adpcm"
                wav_rel = f"WAV/UNIQUE/{sample_id}.wav"
                (output / raw_rel).write_bytes(raw)
                write_wav(output / wav_rel, pcm, preferred_rate, shape)
                samples[digest] = {
                    "sample_id": sample_id,
                    "sha256": digest,
                    "crc32": crc32(raw),
                    "raw_file": raw_rel,
                    "wav_file": wav_rel,
                    "adpcm_bytes": len(raw),
                    "preferred_note60_rate_hz": preferred_rate,
                    "rate_source": "first VAB tone using this slot" if tones else "fallback_22050_no_tone_reference",
                    "frames": len(pcm),
                    "duration_seconds": round(len(pcm) / preferred_rate, 8),
                    "loop": int(shape["loop"]),
                    "loop_start_frame": shape["loop_from_block"] * 28 if shape["loop"] else "",
                    "lead_blocks_removed": shape["lead_blocks"],
                    "tail_blocks_removed": shape["tail_blocks"],
                }

            slot_rows.append({
                "bank": bank_index,
                "waveform": waveform,
                "sample_id": sample_id,
                "sha256": digest,
                "crc32": crc32(raw),
                "file_offset": start + local_offset,
                "offset_in_bank": local_offset,
                "adpcm_bytes": len(raw),
                "tone_reference_count": len(bank_tones.get(waveform, [])),
                "raw_file": f"RAW/ADPCM/{sample_id}.adpcm",
                "wav_file": f"WAV/UNIQUE/{sample_id}.wav",
                "status": "OK",
            })

        # Sequence parts are raw pQES program sequences, not WAV/SFX samples.
        for sequence_index in range(1, bank.part_count - 1):
            seq_start = bank.offsets[sequence_index]
            seq_end = bank.offsets[sequence_index + 1]
            seq = block[seq_start:seq_end]
            if len(seq) < 4 or seq[:4] != b"pQES":
                continue
            seq_rel = f"MUSIC_SEQUENCES/BANK_{bank_index:03d}/music{sequence_index}.seq"
            (output / seq_rel).parent.mkdir(parents=True, exist_ok=True)
            (output / seq_rel).write_bytes(seq)
            sequence_rows.append({
                "bank": bank_index,
                "sequence": sequence_index,
                "offset_in_bank": seq_start,
                "size_bytes": len(seq),
                "sha256": sha256(seq),
                "file": seq_rel,
            })
        bank_rows[-1]["sequence_count"] = len(sequence_rows) - sequence_rows_before

    sample_rows = sorted(samples.values(), key=lambda x: x["sample_id"])
    reference_counts: Dict[str, int] = {}
    for row in slot_rows:
        if row["sample_id"]:
            reference_counts[row["sample_id"]] = reference_counts.get(row["sample_id"], 0) + 1
    for row in sample_rows:
        row["bank_waveform_slot_count"] = reference_counts.get(row["sample_id"], 0)

    write_csv(output / "CATALOG" / "BANKS.csv", [
        "bank", "start_sector", "end_sector", "file_offset", "file_size",
        "part_count", "header_offset", "body_offset", "program_count",
        "waveform_count", "sequence_count", "status", "error", "raw_bank"
    ], bank_rows)
    write_csv(output / "CATALOG" / "BANK_SLOTS.csv", [
        "bank", "waveform", "sample_id", "sha256", "crc32", "file_offset",
        "offset_in_bank", "adpcm_bytes", "tone_reference_count", "raw_file", "wav_file", "status"
    ], slot_rows)
    write_csv(output / "CATALOG" / "SAMPLES.csv", [
        "sample_id", "sha256", "crc32", "raw_file", "wav_file", "adpcm_bytes",
        "preferred_note60_rate_hz", "rate_source", "frames", "duration_seconds",
        "loop", "loop_start_frame", "lead_blocks_removed", "tail_blocks_removed",
        "bank_waveform_slot_count"
    ], sample_rows)
    write_csv(output / "CATALOG" / "TONE_USAGE.csv", [
        "bank", "program_number", "program_ordinal", "tone_index", "waveform",
        "center_note", "fine_tune", "note60_rate_hz", "program_raw_hex",
        "tone_raw_hex", "tone_block_offset"
    ], tone_rows)
    write_csv(output / "CATALOG" / "MUSIC_SEQUENCES.csv", [
        "bank", "sequence", "offset_in_bank", "size_bytes", "sha256", "file"
    ], sequence_rows)

    manifest = {
        "tool": "extract_ps1_audio.py",
        "format_version": 1,
        "source_policy": "PS1_ONLY_NO_PC_WAV_OR_PC_NAME_TABLES",
        "inputs": {
            "noise_bin": {
                "path": str(noise_path.resolve()),
                "size_bytes": len(noise),
                "sha256": sha256(noise),
                "sectors_2048": len(noise) // SECTOR_SIZE,
            },
            "kernel_bin": {
                "path": str(kernel_path.resolve()),
                "size_bytes": len(kernel),
                "sha256": sha256(kernel),
            },
        },
        "kernel_noise_table": {
            "virtual_address": f"0x{NOISE_TABLE_VA:08X}",
            "boundaries_count": len(boundaries),
            "bank_count": len(boundaries) - 1,
            "first_sector": boundaries[0],
            "end_sector": boundaries[-1],
        },
        "results": {
            "banks_total": len(boundaries) - 1,
            "banks_valid": len(banks),
            "banks_invalid": len(bank_errors),
            "bank_waveform_slots": len(slot_rows),
            "unique_adpcm_payloads": len(sample_rows),
            "tone_usage_rows": len(tone_rows),
            "music_sequences": len(sequence_rows),
        },
        "invalid_banks": bank_errors,
        "notes": [
            "Every RAW/ADPCM file is the exact VAG payload only, without a VAGp wrapper.",
            "WAV files are mono 16-bit PCM decoded from the original SPU ADPCM.",
            "The preferred WAV rate uses the first VAB tone that references the waveform, evaluated at MIDI note 60, matching RESPeCt's current extraction convention.",
            "All tone records are preserved in TONE_USAGE.csv; do not discard them when building UE playback data.",
            "A waveform payload duplicated byte-for-byte in multiple banks is stored once and referenced from BANK_SLOTS.csv.",
            "No PC-version WAVs, PC names, PC event aliases, or PC mapping tables are read.",
        ],
    }
    (output / "SOURCE_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    readme = """RESPeCt — PS1-only audio extraction

Source:
  NOISE.BIN + KERNEL.BIN from the SAME original PS1 disc.

This output deliberately excludes PC-version loose WAV files and PC name tables.

RAW/ADPCM:
  Exact VAG/SPU ADPCM sample payloads, without a VAGp wrapper.
RAW/BANKS:
  Exact original NOISE.BIN bank ranges.
WAV/UNIQUE:
  Mono 16-bit PCM previews decoded from each unique ADPCM payload.
CATALOG/BANKS.csv:
  Every bank boundary and VAB validation result.
CATALOG/BANK_SLOTS.csv:
  Every bank/waveform slot and its unique SampleID.
CATALOG/SAMPLES.csv:
  One row per distinct raw ADPCM payload.
CATALOG/TONE_USAGE.csv:
  Program/tone references and original 32-byte tone records.
CATALOG/MUSIC_SEQUENCES.csv:
  Raw pQES sequences, separated from SFX samples.
MUSIC_SEQUENCES:
  Original pQES files (not rendered audio).

The preferred WAV sample rate is a note-60 preview rate based on the first VAB
tone that references a sample. TONE_USAGE.csv retains the tone data needed to
reconstruct playback more faithfully in a later importer. The raw ADPCM and
whole bank dumps remain the source of truth.
"""
    (output / "README.txt").write_text(readme, encoding="utf-8")

    return manifest


def build_test_bank() -> bytes:
    size = 4096
    block = bytearray(size)
    # [part count, VAB header, pQES sequence, waveform body]
    struct.pack_into("<IIII", block, 0, 3, 16, 3200, 3600)
    block[16:20] = b"pBAV"
    struct.pack_into("<H", block, 16 + 18, 1)  # one occupied program
    struct.pack_into("<H", block, 16 + 22, 1)  # one waveform
    block[16 + 32] = 1  # program 0 uses one tone
    tone_base = 16 + 32 + 2048
    block[tone_base + 4] = 60
    block[tone_base + 5] = 0
    struct.pack_into("<H", block, tone_base + 22, 1)
    size_table = 16 + 32 + 2048 + 512
    struct.pack_into("<H", block, size_table + 2, 2)  # 2 * 8 = 16 bytes
    block[3200:3204] = b"pQES"
    block[3600 + 1] = 1  # final ADPCM block
    return bytes(block)


def self_test() -> None:
    bank = build_test_bank()
    noise = bank + bank
    kernel = bytearray(0x800 + 12)
    struct.pack_into("<I", kernel, 0x18, NOISE_TABLE_VA)
    struct.pack_into("<III", kernel, 0x800, 0, 2, 4)
    boundaries = read_bank_boundaries(noise, bytes(kernel))
    assert boundaries == [0, 2, 4]

    parsed = [
        parse_bank(i, boundaries[i], boundaries[i + 1],
                   noise[boundaries[i] * SECTOR_SIZE:boundaries[i + 1] * SECTOR_SIZE])
        for i in range(2)
    ]
    assert [b.waveform_count for b in parsed] == [1, 1]
    assert len(parsed[0].program_tones) == 1
    assert parsed[0].program_tones[0]["note60_rate_hz"] == 44100
    pcm, shape = decode_vag(bank[3600:3616])
    assert len(pcm) == 28 and shape["data_blocks"] == 1

    with tempfile.TemporaryDirectory(prefix="respect_ps1_audio_test_") as tmp:
        root = Path(tmp)
        (root / "NOISE.BIN").write_bytes(noise)
        (root / "KERNEL.BIN").write_bytes(kernel)
        result = extract(root / "NOISE.BIN", root / "KERNEL.BIN", root / "OUT")
        assert result["results"]["banks_valid"] == 2
        assert result["results"]["bank_waveform_slots"] == 2
        assert result["results"]["unique_adpcm_payloads"] == 1
        assert result["results"]["music_sequences"] == 2
        assert (root / "OUT/RAW/ADPCM").is_dir()
        assert len(list((root / "OUT/RAW/ADPCM").glob("*.adpcm"))) == 1
        assert len(list((root / "OUT/WAV/UNIQUE").glob("*.wav"))) == 1
    print("Self-test OK: KERNEL offsets, VAB parsing, VAG decode, deduplication, WAV/CSV/manifest and pQES separation.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract original PS1 NOISE.BIN samples without PC audio dependencies."
    )
    parser.add_argument("noise_bin", nargs="?", type=Path, help="original PS1 NOISE.BIN")
    parser.add_argument("kernel_bin", nargs="?", type=Path, help="KERNEL.BIN from the same PS1 disc")
    parser.add_argument("--output", type=Path, default=Path("PS1_AUDIO_EXPORT"))
    parser.add_argument("--force", action="store_true", help="replace a non-empty output directory")
    parser.add_argument("--self-test", action="store_true", help="run the built-in synthetic test")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return 0
    if not args.noise_bin or not args.kernel_bin:
        parser.error("indica NOISE.BIN y KERNEL.BIN del mismo disco, o utiliza --self-test")

    try:
        manifest = extract(args.noise_bin, args.kernel_bin, args.output, args.force)
    except (ExtractionError, OSError, struct.error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    results = manifest["results"]
    print("Extracción PS1 terminada.")
    print(f"  Bancos válidos: {results['banks_valid']}/{results['banks_total']}")
    print(f"  Slots banco/onda: {results['bank_waveform_slots']}")
    print(f"  Muestras ADPCM únicas: {results['unique_adpcm_payloads']}")
    print(f"  Referencias de tonos: {results['tone_usage_rows']}")
    print(f"  Secuencias pQES: {results['music_sequences']}")
    if results["banks_invalid"]:
        print(f"ADVERTENCIA: {results['banks_invalid']} bancos inválidos; revisa SOURCE_MANIFEST.json.")
        return 1
    print(f"Salida: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

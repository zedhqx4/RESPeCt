# PS1 in-game cutscene and room-event extraction

This is the first offline extraction pass for the new fixed-camera game. It does
**not** port or execute Resident Evil Survivor's gameplay engine. The goal is to
recover the original in-game scripted sequences as data that can later be
reconstructed in Unreal Engine 4.23. The fixed-camera exploration system is a
separate, new system and is not read from the original first-person camera.

## What the PS1 source contains

The TEST overlay's room-event loader (`port/decomp/script_runner.c`,
`n_room_LoadEvents`) loads one room event block using a 30-room-per-stage index:

```text
entry = stage_index * 30 + room_index
size  = (sector_table[entry + 1] - sector_table[entry]) * 2048
```

The room event block has six relative pointers in its header:

| Header offset | Section | Source use |
|---:|---|---|
| `0x04` | zones | Floor/stair/area data |
| `0x08` | room setup | Object/model placement list |
| `0x0C` | enemy list | Room enemy records |
| `0x10` | triggers | Walk-in trigger records |
| `0x14` | script texts | Text/message data |
| `0x18` | scripts | Script offset table and bytecode |

These offsets are read directly by `n_room_LoadEvents`. The trigger structure
is described in `port/decomp/room_triggers.c`: 0x24-byte records, with the
trigger count at `+0x1C` of the list's first record. The script interpreter is
described in `port/decomp/script_runner.c`: each room script is a sequence of
16-bit opcodes, dispatching through the TEST overlay's handler table. The
handler table and instruction-length table are in TEST.BIN.

The scripts contain the material we care about for in-game cinematics:
`op_CutsceneStart`, actor animation/pose/movement commands, script-camera
commands, scene model commands, fades and sound cues. These are script
instructions, not pre-rendered STR movies. MDEC/STR movie extraction is a
separate task and is not part of this pass.

## Usage

Run from the repository root, using the original extracted PS1 files:

```powershell
py tools\extract_room_events.py `
  ".\survivor_assets\raw_disc\TEST.BIN" `
  ".\survivor_assets\raw_disc\ROOMENV.DAT" `
  --output ".\room_events_export"
```

Export only selected stage table slots (repeat `--stage` as needed):

```powershell
py tools\extract_room_events.py TEST.BIN ROOMENV.DAT `
  --stage 1 --stage 2 --output .\room_events_export
```

The default scan cap is 18 stage slots (0 through 17), with up to 30 room
slots each. The extractor reads the actual sector-boundary table until the next
DWORD is not a valid sector index for ROOMENV.DAT, so a partially populated
final stage is handled without walking into the following TEST.BIN data. The
detected room-slot count and per-stage counts are written to catalog.json.
`--stage-count` changes the maximum number of stage slots scanned; it does not
force every stage to contain 30 rooms.

## Output

```text
room_events_export/
  catalog.json
  README.txt
  STAGE_01/
    ROOM_00/
      event.bin
      room.json
      sections/
        zones.bin
        room_setup.bin
        enemy_list.bin
        triggers.bin
        script_texts.bin
        scripts.bin
```

`event.bin` is the complete sector-padded source block. `sections/*.bin` are
raw slices between the relative section pointers. `room.json` contains source
sector ranges, the six section offsets, trigger records when their bounds are
valid, and a linear listing of decoded script instructions. Each instruction
retains its opcode ID, handler address/name, word length and original signed
16-bit words. `catalog.json` contains source SHA-256 hashes, the indexing
layout, and the room inventory.

Opcode handler addresses are resolved against `tools/recomp/native.txt`; the
instruction lengths are read from TEST.BIN's OPLEN table. Unknown handlers are
left as addresses rather than assigned guessed names.

## Current limits and validation status

This pass is an intermediate source map, not an Unreal cutscene asset yet:

- It does not execute conditionals, jumps, skip branches or stage-specific
  `StageOp` handlers. It lists the bytecode in linear source order up to the
  script's `op_ThreadEnd` instruction.
- Script-table entries are read from the offsets used by `n_script_Start`; the
  first 16-bit word is treated as a candidate script count and validated
  against block bounds. This count interpretation still needs confirmation
  against the original extracted ROOMENV.DAT.
- Section lengths are inferred from the next greater section pointer. The
  source pointers themselves are retained; raw `event.bin` remains the
  authority if section spans overlap or an unknown section is present.
- `cutscene_candidate` is a discovery aid: it is true for an explicit
  `op_CutsceneStart`, a scene command, or a combination of camera and actor
  commands. It is not a claim that every such script is a complete cinematic.
- Actor IDs, model IDs, animation slots, scene-object slots and exact timing
  semantics are not yet resolved into Unreal assets. The original camera
  commands are retained for cinematic reconstruction only; they do not define
  the new game's fixed gameplay cameras.
- This change is tested with synthetic binary fixtures. A real-disc run against
  the exact USA disc extraction is still required before treating room counts,
  script counts or cutscene candidates as validated game-wide data.

The next pass should use the generated room scripts and room setup records to
resolve actor/model references and control-flow branches, then emit a normalized
cinematic timeline. Only after that should the UE4.23 importer create animation
sequences, camera tracks and sound/event tracks.

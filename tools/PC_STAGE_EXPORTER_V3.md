# PC Stage Exporter V3 — reuse V2 atlases, write once

V3 remains separate from PC V1 and V2. It uses the V2 complete-resource
texture resolver, then reuses already-written atlas PNGs for unresolved polygons.

## Rules

1. Index resources inside one STAGExx. Keep stage-wide and room-owned resources
   separate.
2. Export each room once using the V2 resolver with stage-wide banks and that
   room's own banks. Sibling room raw files do not get merged into the pass.
3. V2 accepts a texture only when one resource covers the polygon UV pixel
   bounds and requested CLUT. It does not stitch unrelated files together.
4. V2 writes complete 256x256 page atlases for resolved polygons and diagnostic
   placeholder atlases for unresolved polygons.
5. Only resolved V2 atlas PNGs enter STAGExx/atlas_registry.json.
6. After each room, test pending polygons against the accumulated registry:
   same TPAGE origin and depth, complete pixel coverage, exact CLUT first,
   then same-column and other compatible CLUT variants. Ambiguous results
   remain pending.
7. A match copies its existing PNG once into the pending room, appends an MTL
   material and inserts a material switch at that polygon's OBJ marker.
   Vertex, UV and face records are not regenerated. Donor PNGs are read-only.
8. A room with no pending polygons closes permanently. Later passes inspect
   only unresolved polygons and never re-export earlier rooms.

## Example

    py tools\export_pc_stage_rooms_v3.py "H:\Games\Resident Evil Survivor\PCDELETE\PSX_DATA\stage" --output ".\stage_export_pc_v3"

Use --stage 10 or --room 1002 to filter processing.

## Output

- STAGExx/ROOM/geometry/: first-pass OBJ/MTL and V3 polygon markers.
- STAGExx/ROOM/textures/: V2 atlases/placeholders and one-time recovered copies.
- STAGExx/ROOM/manifest.json: pending polygon ledger and retry history.
- STAGExx/atlas_registry.json: accumulated resolved V2 atlas PNG index.
- pc_stage_scan_report.json: stage-level status and pending records.

V1/V2 scripts and the V2 texture-pool module are untouched. Marker emission is
an optional shared-writer argument and stays disabled for V1/V2 callers.

The exporter refuses to run over any non-empty output directory for a room.
Use a new --output path for a fresh extraction; existing room output is treated
as immutable so a retry cannot silently rewrite already-exported atlas files.

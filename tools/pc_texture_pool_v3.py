#!/usr/bin/env python3
"""Lazy, game-wide texture resource index for the PC stage-room V3 exporter.

The index stores metadata and source locations only. Raw image payloads are
re-read only for a resource that can satisfy a polygon's TPAGE, UV and CLUT.
No PNGs or complete VRAM atlases are generated during indexing.
"""
from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pc_stage_shared as shared


SKIP_EXTENSIONS = {
    ".EXE", ".DLL", ".SYS", ".WAV", ".XA", ".STR", ".MP3", ".OGG",
    ".MID", ".MIDI", ".MPG", ".MPEG", ".AVI", ".MP4", ".MOV",
    ".TXT", ".XML", ".INI", ".CFG", ".JSON", ".CSV", ".LNK",
    ".PNG", ".JPG", ".JPEG", ".BMP", ".TGA", ".ICO", ".PYC",
    ".PY", ".C", ".H", ".MD", ".HTML", ".CSS", ".JS",
}
TIM_MAGIC = b"\x10\x00\x00\x00"
HMD_IMAGE_MARKER = b"\x00\x00\x00\x02"


@dataclass(frozen=True)
class PoolImage:
    kind: str
    index: int
    entry: shared.ImageEntry


@dataclass
class TexturePoolResource:
    resource_id: str
    owner: str
    relative_path: str
    kind: str
    path: Optional[Path]
    images: list[PoolImage]
    size_bytes: int
    raw_override: Optional[bytes] = None
    load_count: int = 0

    def read_raw(self) -> bytes:
        """Load the resource only when selected by a polygon lookup."""
        self.load_count += 1
        if self.raw_override is not None:
            return self.raw_override
        if self.path is None:
            raise OSError(f"No backing path for texture resource {self.resource_id}")
        return self.path.read_bytes()

    def can_supply_pixels(
        self,
        page_x: int,
        page_y: int,
        depth: int,
        min_word_x: int,
        max_word_x: int,
        min_y: int,
        max_y: int,
    ) -> tuple[bool, dict]:
        """Check pixel coverage only; the CLUT may live in another pool bank."""
        bpp_by_depth = {0: 4, 1: 8, 2: 16}
        expected_bpp = bpp_by_depth.get(depth)
        if expected_bpp is None:
            return False, {"reason": f"unsupported_texture_depth_{depth}"}

        pixel_entries = [
            image.entry for image in self.images
            if image.entry.bpp == expected_bpp
        ]
        if not pixel_entries:
            return False, {"reason": "resource_has_no_matching_pixel_depth"}

        # This candidate resource must cover every VRAM word in the UV
        # bounding rectangle. Different resource banks are not merged blindly.
        for y in range(min_y, max_y + 1):
            intervals = []
            for entry in pixel_entries:
                if entry.y <= y < entry.y + entry.h:
                    left = max(min_word_x, entry.x)
                    right = min(max_word_x + 1, entry.x + entry.w_words)
                    if left < right:
                        intervals.append((left, right))
            intervals.sort()
            cursor = min_word_x
            for left, right in intervals:
                if left > cursor:
                    break
                if right > cursor:
                    cursor = right
                if cursor > max_word_x:
                    break
            if cursor <= max_word_x:
                return False, {
                    "reason": "resource_pixel_uploads_do_not_cover_uv_bounds",
                    "uncovered_row": y,
                }

        return True, {
            "reason": None,
            "matching_bpp": expected_bpp,
            "pixel_entry_count": len(pixel_entries),
        }

class LazyPayloadCache:
    """Bounded LRU cache; only candidate source files are ever retained."""

    def __init__(self, max_bytes: int = 64 * 1024 * 1024):
        self.max_bytes = max_bytes
        self.current_bytes = 0
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self.cache_hits = 0
        self.cache_misses = 0
        self.evictions = 0

    def read(self, resource: TexturePoolResource) -> bytes:
        cached = self._cache.get(resource.resource_id)
        if cached is not None:
            self._cache.move_to_end(resource.resource_id)
            self.cache_hits += 1
            return cached

        self.cache_misses += 1
        raw = resource.read_raw()
        if len(raw) <= self.max_bytes:
            while self._cache and self.current_bytes + len(raw) > self.max_bytes:
                _key, evicted = self._cache.popitem(last=False)
                self.current_bytes -= len(evicted)
                self.evictions += 1
            self._cache[resource.resource_id] = raw
            self.current_bytes += len(raw)
        return raw


@dataclass
class BuiltPage:
    page_data: bytes
    palette_data: bytes
    fingerprint: str
    page_x: int
    page_y: int
    page_word_width: int
    depth: int
    bpp: int
    palette_x: int
    palette_y: int
    palette_width: int


class TexturePoolSession:
    """Holds only the page/CLUT payloads actually selected for one room export."""

    def __init__(self):
        self._sources: dict[str, dict] = {}
        self._page_indices: dict[tuple[str, tuple[int, ...]], int] = {}
        self._diagnostic_indices: dict[tuple[str, tuple[int, ...]], int] = {}
        self.selected_resources: set[str] = set()
        self.placeholder_count = 0

    def _append(
        self,
        owner: str,
        kind: str,
        key: tuple[int, ...],
        built: BuiltPage,
    ) -> int:
        source = self._sources.setdefault(owner, {
            "kind": kind,
            "raw": bytearray(),
            "images": [],
        })
        page_offset = len(source["raw"])
        source["raw"].extend(built.page_data)
        has_clut = built.palette_width > 0
        if has_clut:
            clut_offset = len(source["raw"])
            source["raw"].extend(built.palette_data)
        else:
            clut_offset = 0

        index = len(source["images"])
        entry = shared.ImageEntry(
            index,
            built.page_x,
            built.page_y,
            built.page_word_width,
            256,
            page_offset,
            built.palette_x if has_clut else 0,
            built.palette_y if has_clut else 0,
            built.palette_width if has_clut else 0,
            1 if has_clut else 0,
            clut_offset,
            has_clut,
            built.bpp,
        )
        source["images"].append(entry)
        return index

    def add_page(
        self,
        pixel_resource: TexturePoolResource,
        palette_resource: Optional[TexturePoolResource],
        key: tuple[int, ...],
        built: BuiltPage,
    ) -> tuple[str, int]:
        palette_id = palette_resource.resource_id if palette_resource else "NO_CLUT"
        cache_key = (pixel_resource.resource_id + "|" + palette_id, key)
        owner_hash = hashlib.sha1(cache_key[0].encode("utf-8")).hexdigest()[:12]
        owner = f"GAMEPOOL_COMPOSITE_{owner_hash}"
        kind = (
            f"pixels:{pixel_resource.relative_path};"
            f"palette:{palette_resource.relative_path if palette_resource else 'none'}"
        )
        if cache_key in self._page_indices:
            return owner, self._page_indices[cache_key]
        index = self._append(owner, kind, key, built)
        self._page_indices[cache_key] = index
        self.selected_resources.add(pixel_resource.resource_id)
        if palette_resource is not None:
            self.selected_resources.add(palette_resource.resource_id)
        return owner, index

    def add_placeholder(
        self,
        model_name: str,
        key: tuple[int, ...],
        page_x: int,
        page_y: int,
        depth: int,
    ) -> tuple[str, int]:
        cache_key = (model_name, key)
        if cache_key in self._diagnostic_indices:
            return self._diagnostic_indices[cache_key]

        bpp_by_depth = {0: 4, 1: 8, 2: 16}
        palette_width_by_depth = {0: 16, 1: 256}
        safe_depth = depth if depth in bpp_by_depth else 0
        bpp = bpp_by_depth[safe_depth]
        page_word_width = 256 // {0: 4, 1: 2, 2: 1}[safe_depth]

        if safe_depth == 0:
            page_data = b"\x11\x11" * (page_word_width * 256)
        elif safe_depth == 1:
            page_data = b"\x01\x01" * (page_word_width * 256)
        else:
            page_data = b"\x1f\x7c" * (page_word_width * 256)

        palette_width = palette_width_by_depth.get(safe_depth, 0)
        if palette_width:
            palette = bytearray(palette_width * 2)
            palette[2:4] = b"\x1f\x7c"  # RGB555 magenta at palette index 1
            palette_data = bytes(palette)
            palette_x, palette_y = key[3], key[4]
        else:
            palette_data = b""
            palette_x = palette_y = 0

        owner_hash = hashlib.sha1(
            (model_name + repr(key)).encode("utf-8")
        ).hexdigest()[:10]
        owner = f"GAMEPOOL_UNRESOLVED_{owner_hash}"
        built = BuiltPage(
            page_data, palette_data,
            hashlib.sha256(page_data + palette_data).hexdigest(),
            page_x, page_y, page_word_width, safe_depth, bpp,
            palette_x, palette_y, palette_width,
        )
        index = self._append(owner, "unresolved diagnostic placeholder", key, built)
        self._diagnostic_indices[cache_key] = (owner, index)
        self.placeholder_count += 1
        return owner, index

    def texture_sources(self) -> list[shared.TextureSource]:
        return [
            shared.TextureSource(
                owner,
                record["kind"],
                bytes(record["raw"]),
                list(record["images"]),
            )
            for owner, record in sorted(self._sources.items())
        ]


class GameTexturePool:
    """A game-wide metadata index with lazy payload loading."""

    def __init__(
        self,
        resource_root: Path,
        resources: list[TexturePoolResource],
        scanned_files: int = 0,
        files_with_resources: int = 0,
    ):
        self.resource_root = resource_root.resolve()
        self.resources = sorted(resources, key=lambda item: item.resource_id)
        self.scanned_files = scanned_files
        self.files_with_resources = files_with_resources
        self._by_bpp: dict[int, list[TexturePoolResource]] = {4: [], 8: [], 16: []}
        self._clut_index: dict[tuple[int, int], list[TexturePoolResource]] = {}
        self.payload_cache = LazyPayloadCache()
        self._index_resources()

    def _index_resources(self) -> None:
        seen: dict[int, set[str]] = {4: set(), 8: set(), 16: set()}
        for resource in self.resources:
            for image in resource.images:
                entry = image.entry
                if entry.bpp in self._by_bpp and resource.resource_id not in seen[entry.bpp]:
                    self._by_bpp[entry.bpp].append(resource)
                    seen[entry.bpp].add(resource.resource_id)
                if entry.has_clut:
                    key = (entry.clut_x, entry.clut_w)
                    bucket = self._clut_index.setdefault(key, [])
                    if resource not in bucket:
                        bucket.append(resource)

    @classmethod
    def build(cls, resource_root: Path) -> "GameTexturePool":
        root = resource_root.resolve()
        if not root.is_dir():
            raise ValueError(f"Game resource root is not a directory: {root}")

        resources: list[TexturePoolResource] = []
        scanned_files = 0
        files_with_resources = 0

        for path in sorted(
            (item for item in root.rglob("*") if item.is_file()),
            key=lambda item: item.as_posix().lower(),
        ):
            if path.suffix.upper() in SKIP_EXTENSIONS:
                continue
            scanned_files += 1
            try:
                raw = path.read_bytes()
            except OSError:
                continue

            try:
                hmd_images = (
                    shared.parse_hmd_images(raw)
                    if path.suffix.upper() == ".HMD" or HMD_IMAGE_MARKER in raw
                    else []
                )
            except (ValueError, OSError):
                hmd_images = []

            try:
                tim_images = (
                    shared.parse_tim_container(raw, scan_fallback=True)
                    if path.suffix.upper() == ".TIM" or TIM_MAGIC in raw
                    else []
                )
            except (ValueError, OSError):
                tim_images = []

            relative = path.relative_to(root).as_posix()
            if hmd_images:
                resources.append(_make_resource(
                    root, path, relative, "HMD images", hmd_images, raw
                ))
            if tim_images:
                resources.append(_make_resource(
                    root, path, relative, "TIM bank", tim_images, raw
                ))
            if hmd_images or tim_images:
                files_with_resources += 1
            del raw

        return cls(root, resources, scanned_files, files_with_resources)

    @classmethod
    def from_resources(
        cls,
        resources: list[TexturePoolResource],
        resource_root: Optional[Path] = None,
    ) -> "GameTexturePool":
        """Build an in-memory pool for synthetic tests."""
        return cls(
            resource_root or Path("."),
            resources,
            scanned_files=len(resources),
            files_with_resources=len(resources),
        )

    def pixel_resources(self, depth: int) -> list[TexturePoolResource]:
        bpp = {0: 4, 1: 8, 2: 16}.get(depth)
        if bpp is None:
            return []
        return list(self._by_bpp[bpp])

    def palette_resources(
        self, palette_x: int, palette_y: int, palette_width: int
    ) -> list[TexturePoolResource]:
        if not palette_width:
            return []
        candidates = self._clut_index.get((palette_x, palette_width), [])
        return [
            resource for resource in candidates
            if any(
                image.entry.has_clut and
                image.entry.clut_x == palette_x and
                image.entry.clut_w == palette_width and
                image.entry.clut_y <= palette_y <
                    image.entry.clut_y + image.entry.clut_h
                for image in resource.images
            )
        ]

    def summary(self) -> dict:
        by_kind: dict[str, int] = {}
        image_count = 0
        for resource in self.resources:
            by_kind[resource.kind] = by_kind.get(resource.kind, 0) + 1
            image_count += len(resource.images)
        return {
            "resource_root": str(self.resource_root),
            "scanned_file_count": self.scanned_files,
            "files_with_texture_resources": self.files_with_resources,
            "resource_bank_count": len(self.resources),
            "image_record_count": image_count,
            "resource_banks_by_kind": by_kind,
            "payload_policy": "metadata indexed; source payload read only for matching candidates",
            "png_policy": "only page/CLUT variants referenced by exported polygons are written",
            "payload_cache": {
                "policy": "bounded LRU cache for selected source payloads only",
                "max_bytes": self.payload_cache.max_bytes,
            },
        }

    def resolve_models(
        self,
        models: list[shared.HmdModel],
    ) -> tuple[TexturePoolSession, dict]:
        session = TexturePoolSession()
        polygon_reports = []
        status_counts: dict[str, int] = {}
        model_reports = []

        for model in models:
            model_resolved = 0
            model_unresolved = 0
            for group_index, (group, polygons) in enumerate(model.polygons_by_group):
                for polygon_index, polygon in enumerate(polygons):
                    if not getattr(polygon, "textured", True):
                        continue

                    page_x, page_y, depth = shared.decode_tpage(polygon.tpage)
                    palette_x, palette_y = shared.decode_clut_xy(polygon.clut)
                    bpp_by_depth = {0: 4, 1: 8, 2: 16}
                    ppw_by_depth = {0: 4, 1: 2, 2: 1}
                    palette_width = {0: 16, 1: 256}.get(depth, 0)
                    ppw = ppw_by_depth.get(depth, 4)
                    page_word_width = 256 // ppw
                    normalized_uvs = tuple(
                        (u / 256.0, 1.0 - (v / 256.0))
                        for u, v in polygon.uvs
                    )
                    # UVs are retained for every textured polygon, regardless
                    # of whether a texture resource can be found.
                    polygon.normalized_uvs = normalized_uvs

                    result = {
                        "model": model.filename,
                        "group_index": group_index,
                        "group_kind": group.kind,
                        "polygon_index": polygon_index,
                        "clut_raw": f"0x{polygon.clut:04X}",
                        "clut_xy": [palette_x, palette_y],
                        "tpage_raw": f"0x{polygon.tpage:04X}",
                        "tpage_decoded": {
                            "page_x": page_x, "page_y": page_y, "depth": depth,
                        },
                        "raw_uvs": [list(uv) for uv in polygon.uvs],
                        "normalized_uvs": [list(uv) for uv in normalized_uvs],
                        "uv_preserved": True,
                        "status": "unresolved",
                        "candidate_count": 0,
                        "candidates": [],
                        "reason": None,
                    }

                    invalid_uvs = [
                        list(uv) for uv in polygon.uvs
                        if not (0 <= uv[0] <= 255 and 0 <= uv[1] <= 255)
                    ]
                    if depth not in bpp_by_depth:
                        result["reason"] = f"unsupported_texture_depth_{depth}"
                    elif (page_x + page_word_width > 1024 or
                          page_y + 256 > 512):
                        result["reason"] = "tpage_window_outside_vram"
                    elif invalid_uvs:
                        result["reason"] = "uv_values_outside_unsigned_byte_range"
                        result["out_of_range_uvs"] = invalid_uvs
                    elif not polygon.uvs:
                        result["reason"] = "polygon_has_no_uvs"
                    else:
                        word_coords = [
                            (page_x + (u // ppw), page_y + v)
                            for u, v in polygon.uvs
                        ]
                        min_word_x = min(x for x, _y in word_coords)
                        max_word_x = max(x for x, _y in word_coords)
                        min_y = min(y for _x, y in word_coords)
                        max_y = max(y for _x, y in word_coords)

                        candidates = []
                        candidate_errors = []
                        pixel_resources = []
                        for pixel_resource in self.pixel_resources(depth):
                            can_supply, coverage = pixel_resource.can_supply_pixels(
                                page_x, page_y, depth,
                                min_word_x, max_word_x, min_y, max_y,
                            )
                            if can_supply:
                                pixel_resources.append((pixel_resource, coverage))

                        if palette_width:
                            palette_resources = self.palette_resources(
                                palette_x, palette_y, palette_width
                            )
                        else:
                            palette_resources = [None]

                        # Pixels and CLUT are independent VRAM uploads. The
                        # source bank that supplies the pixels need not be the
                        # source bank that supplies the palette.
                        combination_limit = 4096
                        combinations_checked = 0
                        for pixel_resource, coverage in pixel_resources:
                            for palette_resource in palette_resources:
                                if combinations_checked >= combination_limit:
                                    break
                                combinations_checked += 1
                                try:
                                    built = _build_page(
                                        pixel_resource, palette_resource,
                                        self.payload_cache,
                                        page_x, page_y, depth,
                                        palette_x, palette_y,
                                        min_word_x, max_word_x, min_y, max_y,
                                    )
                                except (OSError, ValueError, IndexError) as exc:
                                    candidate_errors.append({
                                        "pixel_source": pixel_resource.relative_path,
                                        "palette_source": (
                                            palette_resource.relative_path
                                            if palette_resource else None
                                        ),
                                        "error": str(exc),
                                    })
                                    continue
                                # Retain only lightweight metadata for each
                                # candidate. BuiltPage contains a full 256x256
                                # page; keeping one per candidate multiplies
                                # memory use dramatically on a game-wide scan.
                                candidates.append((
                                    pixel_resource, palette_resource,
                                    built.fingerprint, coverage
                                ))

                        result["candidate_count"] = len(candidates)
                        result["candidate_search"] = {
                            "pixel_resource_count": len(pixel_resources),
                            "palette_resource_count": len(palette_resources),
                            "combinations_checked": combinations_checked,
                            "combination_limit": combination_limit,
                            "search_truncated": (
                                len(pixel_resources) * len(palette_resources)
                                > combination_limit
                            ),
                        }
                        # Keep the audit bounded. The full candidate set is
                        # used for equivalence/ambiguity decisions above, but
                        # serializing every candidate for every polygon can
                        # create multi-gigabyte JSON reports on a full game scan.
                        audit_candidate_limit = 8
                        result["candidates"] = [
                            {
                                "pixel_source": pixel_resource.relative_path,
                                "pixel_resource_id": pixel_resource.resource_id,
                                "palette_source": (
                                    palette_resource.relative_path
                                    if palette_resource else None
                                ),
                                "palette_resource_id": (
                                    palette_resource.resource_id
                                    if palette_resource else None
                                ),
                                "fingerprint": fingerprint,
                                "coverage": coverage,
                            }
                            for pixel_resource, palette_resource, fingerprint, coverage
                            in candidates[:audit_candidate_limit]
                        ]
                        result["candidates_omitted"] = max(
                            0, len(candidates) - audit_candidate_limit
                        )
                        if candidate_errors:
                            result["candidate_error_count"] = len(candidate_errors)
                            result["candidate_errors"] = candidate_errors[:audit_candidate_limit]
                            result["candidate_errors_omitted"] = max(
                                0, len(candidate_errors) - audit_candidate_limit
                            )

                        fingerprints = {
                            fingerprint
                            for _pixels, _palette, fingerprint, _coverage in candidates
                        }
                        if not candidates:
                            if not pixel_resources:
                                result["reason"] = (
                                    "no_game_resource_covers_uv_pixel_region"
                                )
                            elif palette_width and not palette_resources:
                                result["reason"] = "no_game_resource_contains_requested_clut"
                            else:
                                result["reason"] = "no_complete_game_pool_candidate"
                        elif result["candidate_search"]["search_truncated"]:
                            result["reason"] = "game_pool_candidate_search_limit_reached"
                        elif len(fingerprints) > 1:
                            result["reason"] = "ambiguous_game_pool_candidates_differ"
                        else:
                            pixel_resource, palette_resource, _fingerprint, _coverage = sorted(
                                candidates,
                                key=lambda item: (
                                    item[0].resource_id,
                                    item[1].resource_id if item[1] else "",
                                ),
                            )[0]
                            # Materialize only the deterministic winner after
                            # all candidates have been fingerprint-compared.
                            built = _build_page(
                                pixel_resource, palette_resource,
                                self.payload_cache,
                                page_x, page_y, depth,
                                palette_x, palette_y,
                                min_word_x, max_word_x, min_y, max_y,
                            )
                            key = (
                                page_x, page_y, depth, palette_x, palette_y
                            )
                            owner, material_index = session.add_page(
                                pixel_resource, palette_resource, key, built
                            )
                            polygon.material_owner = owner
                            polygon.material_index = material_index
                            polygon.palette_row = 0
                            polygon.texture_resolution_scope = "game_wide_lazy_pool_composite"
                            polygon.texture_resolution_error = None
                            result.update({
                                "status": "resolved",
                                "selected_pixel_source": pixel_resource.relative_path,
                                "selected_pixel_resource_id": pixel_resource.resource_id,
                                "selected_palette_source": (
                                    palette_resource.relative_path
                                    if palette_resource else None
                                ),
                                "selected_palette_resource_id": (
                                    palette_resource.resource_id
                                    if palette_resource else None
                                ),
                                "equivalent_candidate_count": len(candidates),
                                "reason": None,
                            })

                    if polygon.material_index is None:
                        # A diagnostic page keeps original UV coordinates
                        # visible in OBJ even when the global pool has no
                        # complete or unambiguous texture match.
                        diagnostic_key = (
                            page_x, page_y, depth, palette_x, palette_y
                        )
                        owner, material_index = session.add_placeholder(
                            model.filename, diagnostic_key,
                            page_x, page_y, depth,
                        )
                        polygon.material_owner = owner
                        polygon.material_index = material_index
                        polygon.palette_row = 0
                        polygon.texture_resolution_scope = "game_pool_uv_preserved_placeholder"
                        polygon.texture_resolution_error = result["reason"] or "unresolved"
                        result["diagnostic_material"] = owner
                        model_unresolved += 1
                    else:
                        model_resolved += 1

                    status_counts[result["status"]] = (
                        status_counts.get(result["status"], 0) + 1
                    )
                    polygon_reports.append(result)

            model_reports.append({
                "model": model.filename,
                "resolved_polygons": model_resolved,
                "unresolved_polygons": model_unresolved,
            })

        return session, {
            "mode": "game_wide_lazy_texture_pool",
            "uv_policy": "all original UVs retained; normalized against 256x256 UV address space; no clamp or discard",
            "resource_policy": "independent source banks; global lookup; no automatic merging of unrelated VRAM coordinate spaces",
            "payload_policy": "resource bytes loaded only after metadata proves a candidate can cover UVs; selected payloads kept in a bounded LRU cache",
            "summary": {
                "texture_pool_resource_count": len(self.resources),
                "texture_pool_image_count": sum(len(r.images) for r in self.resources),
                "polygon_status_counts": status_counts,
                "resolved_polygons": status_counts.get("resolved", 0),
                "unresolved_polygons": status_counts.get("unresolved", 0),
                "uv_preserved_polygons": len(polygon_reports),
                "selected_texture_resource_count": len(session.selected_resources),
                "diagnostic_placeholder_count": session.placeholder_count,
                "payload_cache": {
                    "current_bytes": self.payload_cache.current_bytes,
                    "max_bytes": self.payload_cache.max_bytes,
                    "cache_hits": self.payload_cache.cache_hits,
                    "cache_misses": self.payload_cache.cache_misses,
                    "evictions": self.payload_cache.evictions,
                },
            },
            "models": model_reports,
            "polygons": polygon_reports,
        }


def _make_resource(
    root: Path,
    path: Path,
    relative: str,
    kind: str,
    entries: list[shared.ImageEntry],
    raw: bytes,
) -> TexturePoolResource:
    identity = relative + "|" + kind
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12]
    safe = re.sub(r"[^A-Za-z0-9_-]+", "__", relative)
    owner = f"GAMEPOOL_{digest}_{safe}_{kind.upper().replace(' ', '_')}"
    records = [PoolImage(kind, entry.index, entry) for entry in entries]
    return TexturePoolResource(
        identity, owner, relative, kind, path,
        records, len(raw), None,
    )


def _build_page(
    pixel_resource: TexturePoolResource,
    palette_resource: Optional[TexturePoolResource],
    payload_cache: LazyPayloadCache,
    page_x: int,
    page_y: int,
    depth: int,
    palette_x: int,
    palette_y: int,
    min_word_x: int,
    max_word_x: int,
    min_y: int,
    max_y: int,
) -> BuiltPage:
    ppw_by_depth = {0: 4, 1: 2, 2: 1}
    palette_width_by_depth = {0: 16, 1: 256}
    bpp_by_depth = {0: 4, 1: 8, 2: 16}
    ppw = ppw_by_depth[depth]
    page_word_width = 256 // ppw

    pixel_raw = payload_cache.read(pixel_resource)
    page = bytearray(page_word_width * 256 * 2)
    covered = bytearray(page_word_width * 256)

    # Rebuild only the requested TPAGE from the selected pixel resource.
    # Image records within that resource preserve their original upload order.
    for image in pixel_resource.images:
        entry = image.entry
        if entry.bpp != bpp_by_depth[depth]:
            continue
        left = max(page_x, entry.x)
        right = min(page_x + page_word_width, entry.x + entry.w_words)
        top = max(page_y, entry.y)
        bottom = min(page_y + 256, entry.y + entry.h)
        if left >= right or top >= bottom:
            continue
        row_words = right - left
        row_bytes = row_words * 2
        dest_x = left - page_x
        for y in range(top, bottom):
            src_offset = (
                entry.pixels_offset +
                (y - entry.y) * entry.w_words * 2 +
                (left - entry.x) * 2
            )
            dest_offset = (
                ((y - page_y) * page_word_width + dest_x) * 2
            )
            data = pixel_raw[src_offset:src_offset + row_bytes]
            if len(data) != row_bytes:
                raise ValueError(
                    f"{pixel_resource.relative_path}: truncated pixel upload "
                    f"for image {entry.index}"
                )
            page[dest_offset:dest_offset + row_bytes] = data
            start = (y - page_y) * page_word_width + dest_x
            covered[start:start + row_words] = b"\x01" * row_words

    for y in range(min_y, max_y + 1):
        start = (y - page_y) * page_word_width + (min_word_x - page_x)
        end = (y - page_y) * page_word_width + (max_word_x - page_x + 1)
        if any(value == 0 for value in covered[start:end]):
            raise ValueError(
                f"{pixel_resource.relative_path}: materialized page contains "
                f"a UV hole at row {y}"
            )

    palette_width = palette_width_by_depth.get(depth, 0)
    palette = bytearray()
    if palette_width:
        if palette_resource is None:
            raise ValueError("No game-wide resource contains the requested CLUT")
        palette_raw = (
            pixel_raw
            if palette_resource.resource_id == pixel_resource.resource_id
            else payload_cache.read(palette_resource)
        )
        palette = bytearray(palette_width * 2)
        palette_covered = False
        for image in palette_resource.images:
            entry = image.entry
            if (not entry.has_clut or entry.clut_x != palette_x or
                    entry.clut_w != palette_width or
                    not entry.clut_y <= palette_y < entry.clut_y + entry.clut_h):
                continue
            row = palette_y - entry.clut_y
            src_offset = entry.clut_offset + row * entry.clut_w * 2
            data = palette_raw[src_offset:src_offset + palette_width * 2]
            if len(data) != palette_width * 2:
                raise ValueError(
                    f"{palette_resource.relative_path}: truncated CLUT "
                    f"for image {entry.index}"
                )
            palette[:] = data
            palette_covered = True
        if not palette_covered:
            raise ValueError(
                f"{palette_resource.relative_path}: matching CLUT metadata "
                "has no readable payload"
            )

    sampled = bytearray()
    for y in range(min_y, max_y + 1):
        start = ((y - page_y) * page_word_width + (min_word_x - page_x)) * 2
        end = ((y - page_y) * page_word_width + (max_word_x - page_x + 1)) * 2
        sampled.extend(page[start:end])
    sampled.extend(palette)
    fingerprint = hashlib.sha256(sampled).hexdigest()

    return BuiltPage(
        bytes(page), bytes(palette), fingerprint,
        page_x, page_y, page_word_width, depth,
        bpp_by_depth[depth], palette_x, palette_y, palette_width,
    )

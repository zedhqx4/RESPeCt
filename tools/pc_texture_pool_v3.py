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
        pixel_resources: list[TexturePoolResource],
        palette_resource: Optional[TexturePoolResource],
        key: tuple[int, ...],
        built: BuiltPage,
    ) -> tuple[str, int]:
        # A VRAM page can be assembled from non-overlapping uploads in
        # different files. Keep every contributing source in the identity.
        unique = {resource.resource_id: resource for resource in pixel_resources}
        pixel_resources = sorted(unique.values(), key=lambda item: item.resource_id)
        pixel_ids = [resource.resource_id for resource in pixel_resources]
        palette_id = palette_resource.resource_id if palette_resource else "NO_CLUT"
        composite_id = "|".join(pixel_ids) + "||" + palette_id
        cache_key = (composite_id, key)
        owner_hash = hashlib.sha1(composite_id.encode("utf-8")).hexdigest()[:12]
        owner = f"GAMEPOOL_COMPOSITE_{owner_hash}"
        pixel_paths = ";".join(resource.relative_path for resource in pixel_resources)
        kind = (
            f"pixels:{pixel_paths};"
            f"palette:{palette_resource.relative_path if palette_resource else 'none'}"
        )
        if cache_key in self._page_indices:
            return owner, self._page_indices[cache_key]
        index = self._append(owner, kind, key, built)
        self._page_indices[cache_key] = index
        for resource in pixel_resources:
            self.selected_resources.add(resource.resource_id)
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
    """A stage-scoped metadata index with lazy payload loading."""

    def __init__(
        self,
        resource_root: Path,
        resources: list[TexturePoolResource],
        scanned_files: int = 0,
        files_with_resources: int = 0,
        scan_root: Optional[Path] = None,
    ):
        self.resource_root = resource_root.resolve()
        self.scan_root = (scan_root or self.resource_root).resolve()
        self.resources = sorted(resources, key=lambda item: item.resource_id)
        self.scanned_files = scanned_files
        self.files_with_resources = files_with_resources
        self._by_bpp: dict[int, list[TexturePoolResource]] = {4: [], 8: [], 16: []}
        self._clut_index: dict[tuple[int, int], list[TexturePoolResource]] = {}
        self.payload_cache = LazyPayloadCache()
        self._index_resources()

    def _index_resources(self) -> None:
        seen: dict[int, set[str]] = {4: set(), 8: set(), 16: set()}
        self._pixel_tile_size = 32
        self._pixel_tiles: dict[
            tuple[int, int], list[tuple[TexturePoolResource, PoolImage]]
        ] = {}
        for resource in self.resources:
            for image in resource.images:
                entry = image.entry
                if entry.bpp in self._by_bpp:
                    if resource.resource_id not in seen[entry.bpp]:
                        self._by_bpp[entry.bpp].append(resource)
                        seen[entry.bpp].add(resource.resource_id)
                    first_tile = entry.y // self._pixel_tile_size
                    last_tile = (entry.y + entry.h - 1) // self._pixel_tile_size
                    for tile_y in range(first_tile, last_tile + 1):
                        bucket = self._pixel_tiles.setdefault((entry.bpp, tile_y), [])
                        bucket.append((resource, image))
                if entry.has_clut:
                    key = (entry.clut_x, entry.clut_w)
                    bucket = self._clut_index.setdefault(key, [])
                    if resource not in bucket:
                        bucket.append(resource)

    @classmethod
    def build(
        cls,
        resource_root: Path,
        scan_root: Optional[Path] = None,
    ) -> "GameTexturePool":
        """Index one STAGExx directory using paths relative to resource_root."""
        root = resource_root.resolve()
        scope = (scan_root or root).resolve()
        if not root.is_dir():
            raise ValueError(f"Game resource root is not a directory: {root}")
        if not scope.is_dir():
            raise ValueError(f"Texture scan scope is not a directory: {scope}")
        try:
            scope.relative_to(root)
        except ValueError as exc:
            raise ValueError(
                f"Stage scan scope {scope} must be inside resource root {root}"
            ) from exc

        resources: list[TexturePoolResource] = []
        scanned_files = 0
        files_with_resources = 0

        for path in sorted(
            (item for item in scope.rglob("*") if item.is_file()),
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

        return cls(
            root, resources, scanned_files, files_with_resources,
            scan_root=scope,
        )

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

    def pixel_uploads_for_region(
        self,
        depth: int,
        min_word_x: int,
        max_word_x: int,
        min_y: int,
        max_y: int,
    ) -> list[tuple[TexturePoolResource, PoolImage]]:
        """Return every upload fragment intersecting a requested VRAM region."""
        bpp = {0: 4, 1: 8, 2: 16}.get(depth)
        if bpp is None:
            return []
        found: dict[tuple[str, int], tuple[TexturePoolResource, PoolImage]] = {}
        first_tile = min_y // self._pixel_tile_size
        last_tile = max_y // self._pixel_tile_size
        for tile_y in range(first_tile, last_tile + 1):
            for resource, image in self._pixel_tiles.get((bpp, tile_y), []):
                entry = image.entry
                if (
                    entry.x <= max_word_x and
                    entry.x + entry.w_words > min_word_x and
                    entry.y <= max_y and
                    entry.y + entry.h > min_y
                ):
                    found[(resource.resource_id, image.index)] = (resource, image)
        return sorted(
            found.values(),
            key=lambda item: (item[0].resource_id, item[1].index),
        )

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
            "scan_scope": str(self.scan_root),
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
        stitched_polygon_count = 0
        pixel_conflict_polygon_count = 0
        missing_pixel_polygon_count = 0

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

                        pixel_uploads = self.pixel_uploads_for_region(
                            depth, min_word_x, max_word_x, min_y, max_y
                        )
                        pixel_resource_map = {
                            resource.resource_id: resource
                            for resource, _image in pixel_uploads
                        }
                        pixel_resources = sorted(
                            pixel_resource_map.values(),
                            key=lambda item: item.resource_id,
                        )
                        result["pixel_upload_search"] = {
                            "intersecting_resource_count": len(pixel_resources),
                            "intersecting_image_count": len(pixel_uploads),
                            "composition_policy": (
                                "merge disjoint uploads; identical overlaps are equivalent; "
                                "different overlapping bytes are unresolved without load order"
                            ),
                        }

                        if not pixel_uploads:
                            result["reason"] = (
                                "no_game_resource_intersects_uv_pixel_region"
                            )
                            missing_pixel_polygon_count += 1
                        else:
                            try:
                                page_data, sampled_pixels, pixel_coverage, contributors = (
                                    _build_composite_page(
                                        pixel_uploads,
                                        self.payload_cache,
                                        page_x, page_y, depth,
                                        min_word_x, max_word_x, min_y, max_y,
                                    )
                                )
                            except (OSError, ValueError, IndexError) as exc:
                                result["reason"] = "game_pool_pixel_payload_error"
                                result["pixel_payload_error"] = str(exc)
                                contributors = []
                                page_data = b""
                                sampled_pixels = b""
                                pixel_coverage = {
                                    "required_words": (max_word_x - min_word_x + 1) *
                                                      (max_y - min_y + 1),
                                    "covered_words": 0,
                                    "missing_words": 0,
                                    "conflicting_words": 0,
                                    "conflict_sample": None,
                                }

                            if result["reason"] is None:
                                result["pixel_composition"] = pixel_coverage
                                result["pixel_sources"] = [
                                    resource.relative_path
                                    for resource in contributors[:8]
                                ]
                                result["pixel_sources_omitted"] = max(
                                    0, len(contributors) - 8
                                )

                                if pixel_coverage["conflicting_words"]:
                                    result["reason"] = (
                                        "ambiguous_game_pool_pixel_uploads_conflict"
                                    )
                                    pixel_conflict_polygon_count += 1
                                elif pixel_coverage["missing_words"]:
                                    result["reason"] = (
                                        "no_gamewide_vram_uploads_cover_uv_region"
                                    )
                                    missing_pixel_polygon_count += 1
                                else:
                                    palette_resources = (
                                        self.palette_resources(
                                            palette_x, palette_y, palette_width
                                        )
                                        if palette_width else [None]
                                    )
                                    combination_limit = 4096
                                    palette_candidates = []
                                    candidate_errors = []
                                    for palette_resource in palette_resources[
                                        :combination_limit
                                    ]:
                                        try:
                                            palette_data = (
                                                _build_palette(
                                                    palette_resource,
                                                    self.payload_cache,
                                                    palette_x,
                                                    palette_y,
                                                    palette_width,
                                                )
                                                if palette_resource is not None else b""
                                            )
                                        except (OSError, ValueError, IndexError) as exc:
                                            candidate_errors.append({
                                                "palette_source": (
                                                    palette_resource.relative_path
                                                    if palette_resource else None
                                                ),
                                                "error": str(exc),
                                            })
                                            continue
                                        fingerprint = hashlib.sha256(
                                            sampled_pixels + palette_data
                                        ).hexdigest()
                                        palette_candidates.append((
                                            palette_resource, palette_data, fingerprint
                                        ))

                                    result["candidate_count"] = len(palette_candidates)
                                    result["candidate_search"] = {
                                        "pixel_resource_count": len(pixel_resources),
                                        "pixel_upload_count": len(pixel_uploads),
                                        "palette_resource_count": len(palette_resources),
                                        "combinations_checked": min(
                                            len(palette_resources), combination_limit
                                        ),
                                        "combination_limit": combination_limit,
                                        "search_truncated": (
                                            len(palette_resources) > combination_limit
                                        ),
                                    }
                                    result["candidates"] = [
                                        {
                                            "pixel_sources": [
                                                resource.relative_path
                                                for resource in contributors[:8]
                                            ],
                                            "pixel_sources_omitted": max(
                                                0, len(contributors) - 8
                                            ),
                                            "palette_source": (
                                                palette_resource.relative_path
                                                if palette_resource else None
                                            ),
                                            "palette_resource_id": (
                                                palette_resource.resource_id
                                                if palette_resource else None
                                            ),
                                            "fingerprint": fingerprint,
                                        }
                                        for palette_resource, _palette_data, fingerprint
                                        in palette_candidates[:8]
                                    ]
                                    result["candidates_omitted"] = max(
                                        0, len(palette_candidates) - 8
                                    )
                                    if candidate_errors:
                                        result["candidate_error_count"] = len(candidate_errors)
                                        result["candidate_errors"] = candidate_errors[:8]
                                        result["candidate_errors_omitted"] = max(
                                            0, len(candidate_errors) - 8
                                        )

                                    fingerprints = {
                                        fingerprint
                                        for _resource, _data, fingerprint
                                        in palette_candidates
                                    }
                                    if not palette_candidates:
                                        result["reason"] = (
                                            "no_game_resource_contains_requested_clut"
                                            if palette_width else
                                            "no_complete_game_pool_candidate"
                                        )
                                    elif result["candidate_search"]["search_truncated"]:
                                        result["reason"] = (
                                            "game_pool_candidate_search_limit_reached"
                                        )
                                    elif len(fingerprints) > 1:
                                        result["reason"] = (
                                            "ambiguous_game_pool_palette_candidates_differ"
                                        )
                                    else:
                                        palette_resource, palette_data, fingerprint = sorted(
                                            palette_candidates,
                                            key=lambda item: (
                                                item[0].resource_id if item[0] else ""
                                            ),
                                        )[0]
                                        built = BuiltPage(
                                            page_data,
                                            palette_data,
                                            fingerprint,
                                            page_x,
                                            page_y,
                                            page_word_width,
                                            depth,
                                            bpp_by_depth[depth],
                                            palette_x,
                                            palette_y,
                                            palette_width,
                                        )
                                        owner, material_index = session.add_page(
                                            contributors,
                                            palette_resource,
                                            (page_x, page_y, depth, palette_x, palette_y),
                                            built,
                                        )
                                        polygon.material_owner = owner
                                        polygon.material_index = material_index
                                        polygon.palette_row = 0
                                        polygon.texture_resolution_scope = (
                                            "game_wide_shared_vram_composite"
                                        )
                                        polygon.texture_resolution_error = None
                                        selected_pixel_sources = [
                                            resource.relative_path
                                            for resource in contributors
                                        ]
                                        result.update({
                                            "status": "resolved",
                                            "selected_pixel_sources": selected_pixel_sources,
                                            "selected_pixel_source": (
                                                selected_pixel_sources[0]
                                                if len(selected_pixel_sources) == 1 else None
                                            ),
                                            "selected_palette_source": (
                                                palette_resource.relative_path
                                                if palette_resource else None
                                            ),
                                            "selected_palette_resource_id": (
                                                palette_resource.resource_id
                                                if palette_resource else None
                                            ),
                                            "equivalent_candidate_count": len(
                                                palette_candidates
                                            ),
                                            "reason": None,
                                        })
                                        if len(contributors) > 1:
                                            stitched_polygon_count += 1

                    if polygon.material_index is None:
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
                        polygon.texture_resolution_scope = (
                            "game_pool_uv_preserved_placeholder"
                        )
                        polygon.texture_resolution_error = (
                            result["reason"] or "unresolved"
                        )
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
            "mode": "game_wide_shared_vram_composite",
            "uv_policy": (
                "all original UVs retained; normalized against 256x256 UV address space; "
                "no clamp or discard"
            ),
            "resource_policy": (
                "global VRAM coordinates; non-overlapping upload fragments from multiple "
                "files may be composed; identical overlaps are equivalent; differing "
                "overlaps remain ambiguous without runtime upload order"
            ),
            "payload_policy": (
                "source bytes are read only for image uploads intersecting the requested "
                "UV region and palette candidates; payloads use a bounded LRU cache"
            ),
            "summary": {
                "texture_pool_resource_count": len(self.resources),
                "texture_pool_image_count": sum(len(r.images) for r in self.resources),
                "polygon_status_counts": status_counts,
                "resolved_polygons": status_counts.get("resolved", 0),
                "unresolved_polygons": status_counts.get("unresolved", 0),
                "uv_preserved_polygons": len(polygon_reports),
                "selected_texture_resource_count": len(session.selected_resources),
                "diagnostic_placeholder_count": session.placeholder_count,
                "stitched_from_multiple_resources": stitched_polygon_count,
                "pixel_upload_conflict_polygons": pixel_conflict_polygon_count,
                "missing_pixel_coverage_polygons": missing_pixel_polygon_count,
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


def _build_composite_page(
    pixel_uploads: list[tuple[TexturePoolResource, PoolImage]],
    payload_cache: LazyPayloadCache,
    page_x: int,
    page_y: int,
    depth: int,
    min_word_x: int,
    max_word_x: int,
    min_y: int,
    max_y: int,
) -> tuple[bytes, bytes, dict, list[TexturePoolResource]]:
    """Compose a requested VRAM region from all matching file-level uploads.

    Uploads inside one resource retain their parsed order (later image records
    overwrite earlier ones). Across different resources there is no proven
    runtime order, so differing overlapping bytes are reported as a conflict.
    """
    ppw_by_depth = {0: 4, 1: 2, 2: 1}
    bpp_by_depth = {0: 4, 1: 8, 2: 16}
    ppw = ppw_by_depth[depth]
    page_word_width = 256 // ppw
    page_size = page_word_width * 256 * 2
    page_words = page_word_width * 256
    page = bytearray(page_size)
    covered = bytearray(page_words)
    covered_from: list[Optional[str]] = [None] * page_words

    grouped: dict[str, tuple[TexturePoolResource, list[PoolImage]]] = {}
    for resource, image in pixel_uploads:
        bucket = grouped.setdefault(resource.resource_id, (resource, []))
        bucket[1].append(image)

    contributors: list[TexturePoolResource] = []
    conflicting_words = 0
    conflict_sample = None
    used_word_count = 0

    for resource_id in sorted(grouped):
        resource, images = grouped[resource_id]
        raw = payload_cache.read(resource)
        local_page = bytearray(page_size)
        local_covered = bytearray(page_words)

        # Resource-local upload order is meaningful and deterministic.
        for image in sorted(images, key=lambda item: item.index):
            entry = image.entry
            if entry.bpp != bpp_by_depth[depth]:
                continue
            left = max(min_word_x, entry.x)
            right = min(max_word_x + 1, entry.x + entry.w_words)
            top = max(min_y, entry.y)
            bottom = min(max_y + 1, entry.y + entry.h)
            if left >= right or top >= bottom:
                continue

            row_bytes = (right - left) * 2
            for y in range(top, bottom):
                src_offset = (
                    entry.pixels_offset +
                    (y - entry.y) * entry.w_words * 2 +
                    (left - entry.x) * 2
                )
                data = raw[src_offset:src_offset + row_bytes]
                if len(data) != row_bytes:
                    raise ValueError(
                        f"{resource.relative_path}: truncated pixel upload "
                        f"for image {entry.index}"
                    )
                dest_word = (y - page_y) * page_word_width + (left - page_x)
                dest_offset = dest_word * 2
                local_page[dest_offset:dest_offset + row_bytes] = data
                local_covered[
                    dest_word:dest_word + (right - left)
                ] = b"\x01" * (right - left)

        resource_used = False
        for y in range(min_y, max_y + 1):
            start_word = (y - page_y) * page_word_width + (min_word_x - page_x)
            for offset in range(max_word_x - min_word_x + 1):
                word_index = start_word + offset
                if not local_covered[word_index]:
                    continue
                resource_used = True
                local_byte = word_index * 2
                if covered[word_index]:
                    if page[local_byte:local_byte + 2] != (
                        local_page[local_byte:local_byte + 2]
                    ):
                        conflicting_words += 1
                        if conflict_sample is None:
                            conflict_sample = {
                                "word_x": min_word_x + offset,
                                "y": y,
                                "existing_source": covered_from[word_index],
                                "conflicting_source": resource.relative_path,
                            }
                else:
                    page[local_byte:local_byte + 2] = (
                        local_page[local_byte:local_byte + 2]
                    )
                    covered[word_index] = 1
                    covered_from[word_index] = resource.relative_path
                    used_word_count += 1
        if resource_used:
            contributors.append(resource)

    required_words = (
        (max_word_x - min_word_x + 1) * (max_y - min_y + 1)
    )
    missing_words = 0
    sampled = bytearray()
    for y in range(min_y, max_y + 1):
        start_word = (y - page_y) * page_word_width + (min_word_x - page_x)
        end_word = start_word + (max_word_x - min_word_x + 1)
        for word_index in range(start_word, end_word):
            if not covered[word_index]:
                missing_words += 1
        sampled.extend(page[start_word * 2:end_word * 2])

    coverage = {
        "required_words": required_words,
        "covered_words": used_word_count,
        "missing_words": missing_words,
        "conflicting_words": conflicting_words,
        "conflict_sample": conflict_sample,
    }
    return bytes(page), bytes(sampled), coverage, contributors


def _build_palette(
    palette_resource: TexturePoolResource,
    payload_cache: LazyPayloadCache,
    palette_x: int,
    palette_y: int,
    palette_width: int,
) -> bytes:
    """Read one exact CLUT row, preserving image-record order in its source."""
    raw = payload_cache.read(palette_resource)
    palette = bytearray(palette_width * 2)
    palette_covered = False
    for image in sorted(palette_resource.images, key=lambda item: item.index):
        entry = image.entry
        if (
            not entry.has_clut or
            entry.clut_x != palette_x or
            entry.clut_w != palette_width or
            not entry.clut_y <= palette_y < entry.clut_y + entry.clut_h
        ):
            continue
        row = palette_y - entry.clut_y
        src_offset = entry.clut_offset + row * entry.clut_w * 2
        data = raw[src_offset:src_offset + palette_width * 2]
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
    return bytes(palette)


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

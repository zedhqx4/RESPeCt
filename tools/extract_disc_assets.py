#!/usr/bin/env python3
"""Run the offline RESpeCt disc asset extractor implementation."""
from pathlib import Path

_IMPL_DIR = Path(__file__).resolve().with_name("extract_disc_assets_impl")
_PARTS = sorted(_IMPL_DIR.glob("part*.pyfrag"))
if not _PARTS:
    raise SystemExit(f"Missing extractor implementation fragments: {_IMPL_DIR}")
_SOURCE = "".join(part.read_text(encoding="utf-8") for part in _PARTS)
exec(compile(_SOURCE, str(_IMPL_DIR / "extract_disc_assets.py"), "exec"), globals())

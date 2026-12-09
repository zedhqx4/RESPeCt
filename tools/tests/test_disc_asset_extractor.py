#!/usr/bin/env python3
"""Load the extractor's split unittest suite."""
from pathlib import Path
_IMPL_DIR = Path(__file__).resolve().with_name("test_disc_asset_extractor_impl")
_PARTS = sorted(_IMPL_DIR.glob("part*.pyfrag"))
if not _PARTS:
    raise RuntimeError(f"Missing test fragments: {_IMPL_DIR}")
_SOURCE = "".join(part.read_text(encoding="utf-8") for part in _PARTS)
exec(compile(_SOURCE, str(_IMPL_DIR / "test_disc_asset_extractor.py"), "exec"), globals())

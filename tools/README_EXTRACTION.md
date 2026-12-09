# Disc asset extraction

See [DISC_ASSET_EXTRACTION.md](DISC_ASSET_EXTRACTION.md) for the offline extractor:
`extract_disc_assets.py`.

The extractor uses the checked-in RESPeCt tables to preserve the registered PS1
disc files, extract loose and packed PC-path assets, export TIM/HMD images to
PNG, and write searchable CSV/JSON indexes. It skips the user's confirmed
`ZNULL.DAT` dummy by default; pass `--include-dummy` to keep it.

The room geometry exporter remains separate:
[STAGE_EXPORTER.md](STAGE_EXPORTER.md).

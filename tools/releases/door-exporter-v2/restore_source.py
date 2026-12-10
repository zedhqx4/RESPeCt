#!/usr/bin/env python3
"""Rebuild the split RESPeCt door exporter source archive and extract tools/."""

from __future__ import print_function

import base64
import os
import tarfile
from pathlib import Path


def main():
    bundle_dir = Path(__file__).resolve().parent
    repo_root = Path(__file__).resolve().parents[3]
    archive_path = bundle_dir / "RESPeCt_DOOR_Tools_v2_source.tar.xz"

    with archive_path.open("wb") as output:
        for index in range(5):
            part = bundle_dir / ("source.tar.xz.part%02d" % index)
            if not part.is_file():
                raise RuntimeError("Missing archive part: %s" % part)
            with part.open("rb") as stream:
                while True:
                    block = stream.read(1024 * 1024)
                    if not block:
                        break
                    output.write(block)

        tail_path = bundle_dir / "source.tar.xz.part05.b64"
        if not tail_path.is_file():
            raise RuntimeError("Missing archive tail: %s" % tail_path)
        tail = base64.b64decode(tail_path.read_text(encoding="ascii").strip())
        output.write(tail)

    extracted = []
    with tarfile.open(str(archive_path), mode="r:xz") as archive:
        members = []
        for member in archive.getmembers():
            name = member.name
            if name.startswith("./"):
                name = name[2:]
            if not name.startswith("tools/"):
                continue
            if not (member.isfile() or member.isdir()):
                continue

            destination = os.path.realpath(os.path.join(str(repo_root), name))
            if os.path.commonpath([str(repo_root), destination]) != str(repo_root):
                raise RuntimeError("Unsafe archive path: %s" % member.name)
            members.append((member, name))

        for member, name in members:
            destination = Path(repo_root) / name
            if member.isdir():
                if not destination.exists():
                    destination.mkdir(parents=True)
                continue

            if destination.exists():
                # Do not overwrite an existing tool or the user's local edits.
                continue

            destination.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                raise RuntimeError("Unable to read archive member: %s" % member.name)
            with source, destination.open("wb") as output:
                output.write(source.read())
            extracted.append(name)

    print("Restored %d new files under %s" % (len(extracted), repo_root))
    print("Archive: %s" % archive_path)
    print("Run: python3 tools/tests/test_door_exporter.py")


if __name__ == "__main__":
    main()

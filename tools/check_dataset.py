#!/usr/bin/env python3
"""Check that recordings follow the rules in README.md. CI runs this on every PR.

Usage:
    python tools/check_dataset.py                       # names, folders, LFS, private paths
    python tools/check_dataset.py --content FILE...     # also open these audio files

Errors fail the check. Warnings are shown but do not.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import wave
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from generate_metadata import AUDIO_EXTENSIONS, SCAN_DIRS, infer_category, infer_timestamp, is_lfs_pointer

ROOT = Path(__file__).resolve().parent.parent
LFS_EXTENSIONS = {".wav", ".flac", ".mp3", ".ogg", ".raw", ".png", ".jpg"}
TEXT_EXTENSIONS = {".json", ".csv", ".md", ".txt", ".yaml", ".yml"}
# A home folder gives away the contributor's user name.
PRIVATE_PATH = re.compile(r"[A-Za-z]:\\{1,2}Users\\{1,2}\w|/Users/\w|/home/(?!runner/)\w")
RECOMMENDED_RATE = 44100
MINIMUM_RATE = 16000


def git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(ROOT), "-c", "core.quotePath=false", *args], text=True)


def check_names(files: list[str], errors: list[str]) -> None:
    for name in files:
        path = Path(name)
        if path.suffix.lower() not in AUDIO_EXTENSIONS or path.parts[0] not in SCAN_DIRS:
            continue
        if infer_category(path)[0] == "unknown":
            errors.append(f"{name}: unknown folder; use one from the README or add it to CATEGORY_MAP in tools/generate_metadata.py")
        if path.parts[0] != "field-tests":
            continue
        stamp = infer_timestamp(path.name)
        if stamp is None:
            errors.append(f"{name}: file name needs a UTC time as YYYYMMDD_HHMMSS, including seconds")
        elif datetime.fromisoformat(stamp) > datetime.now(timezone.utc) + timedelta(days=1):
            errors.append(f"{name}: recording time is in the future")


def check_lfs(files: list[str], errors: list[str]) -> None:
    """Audio and images must be LFS pointers in git, and no recording may be there twice."""
    pointers = {}
    for line in git("lfs", "ls-files", "--long").splitlines():
        oid, _, name = line.split(" ", 2)
        pointers[name] = oid
    copies = defaultdict(list)
    for name in files:
        suffix = Path(name).suffix.lower()
        if suffix in LFS_EXTENSIONS and name not in pointers and not name.startswith("upload/"):
            errors.append(f"{name}: not stored in Git LFS; run `git lfs install`, then add the file again")
        if suffix in AUDIO_EXTENSIONS and name in pointers:
            copies[pointers[name]].append(name)
    for names in copies.values():
        if len(names) > 1:
            errors.append(f"{names[1]}: same recording as {names[0]}")


def check_private_paths(files: list[str], errors: list[str]) -> None:
    for name in files:
        path = ROOT / name
        if path.suffix.lower() in TEXT_EXTENSIONS and path.is_file():
            for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if PRIVATE_PATH.search(line):
                    errors.append(f"{name}:{number}: contains a path from your computer; use a relative path")


def check_content(files: list[str], errors: list[str], warnings: list[str]) -> None:
    for name in files:
        path = ROOT / name
        if path.suffix.lower() not in AUDIO_EXTENSIONS or not path.is_file():
            continue
        if is_lfs_pointer(path):
            errors.append(f"{name}: audio was not uploaded to Git LFS, or not downloaded here")
            continue
        try:
            with wave.open(str(path), "rb") as w:
                rate, width, frames = w.getframerate(), w.getsampwidth(), w.getnframes()
                silent = not any(w.readframes(frames)) if width > 1 else False
        except (wave.Error, EOFError) as e:
            errors.append(f"{name}: not a readable PCM WAV file ({e})")
            continue
        if frames == 0 or silent:
            errors.append(f"{name}: no sound in the file")
        if rate < MINIMUM_RATE:
            errors.append(f"{name}: sample rate is {rate} Hz, below {MINIMUM_RATE} Hz")
        elif rate < RECOMMENDED_RATE:
            warnings.append(f"{name}: sample rate is {rate} Hz; please share the original ({RECOMMENDED_RATE} Hz or more) if you have it")
        if width != 2:
            warnings.append(f"{name}: {width * 8}-bit audio; 16-bit is preferred")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--content", nargs="*", default=[], metavar="FILE", help="audio files to open, relative to the repo root")
    args = parser.parse_args()

    files = [f for f in git("ls-files").splitlines() if f]
    errors: list[str] = []
    warnings: list[str] = []
    check_names(files, errors)
    check_lfs(files, errors)
    check_private_paths(files, errors)
    check_content(args.content, errors, warnings)
    for message in warnings:
        print(f"WARNING  {message}")
    for message in errors:
        print(f"ERROR    {message}")
    print(f"{len(files)} files checked, {len(args.content)} opened: {len(errors)} errors, {len(warnings)} warnings")
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())

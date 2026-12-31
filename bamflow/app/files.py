"""Limits for model files from outside, and copies that need no space."""

import contextlib
import os
import shutil
import zipfile
from pathlib import Path

MB = 1024 * 1024
MAX_FILE = 512 * MB
# Unpacked sizes of a 3MF. zipfile never reads more than the size an entry declares, so checking the declared sizes is enough.
MAX_CONFIG, MAX_ENTRY, MAX_UNPACKED = 64 * MB, 1024 * MB, 2048 * MB
RESERVE = 300 * MB  # stays free: a full disk stops Home Assistant


class TooLarge(ValueError):
    pass


def check_size(size: int) -> None:
    if size > MAX_FILE:
        raise TooLarge(f"file too large: at most {MAX_FILE // MB} MB")


def check_space(folder: Path, size: int) -> None:
    if shutil.disk_usage(folder).free < size + RESERVE:
        raise TooLarge("not enough free storage on the Home Assistant computer")


def check_unpacked(z: zipfile.ZipFile) -> None:
    entries = z.infolist()
    if sum(e.file_size for e in entries) > MAX_UNPACKED or any(
            e.file_size > (MAX_CONFIG if e.filename.endswith((".config", ".xml", ".rels")) else MAX_ENTRY) for e in entries):
        raise TooLarge("content of the 3MF too large")


def link(source: Path, target: Path) -> None:
    """Copy without using space. Never writes into an existing target: other links to it keep their content."""
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)
    except OSError:  # file system without hard links
        with contextlib.suppress(FileNotFoundError):
            target.unlink()
        shutil.copyfile(source, target)

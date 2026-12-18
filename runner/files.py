"""Folders a container leaves behind: making them removable, checking them and zipping them."""

import os
import shutil
import stat
import zipfile
from pathlib import Path


class NotPlainFiles(Exception):
    """A folder holds something other than plain files and folders, or cannot be read."""


def unlock(folder: Path) -> None:
    """Make everything the container left readable and removable; links are never followed."""
    for path in (folder, *folder.rglob("*")):
        try:
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                path.chmod(stat.S_IMODE(mode) | 0o700)
            elif stat.S_ISREG(mode):
                path.chmod(stat.S_IMODE(mode) | 0o600)
        except OSError:
            pass


def remove(path: Path) -> None:
    """Remove a folder a container may have left unwritable; a missing one is fine."""
    if path.exists() or path.is_symlink():
        unlock(path)
        shutil.rmtree(path, ignore_errors=True)


def plain_entries(folder: Path) -> list[tuple[Path, os.stat_result]]:
    """Every file and folder under folder, refusing anything else (links, devices, sockets).

    Raises:
        NotPlainFiles: Something is not a plain file or folder, or cannot be read.
    """
    entries: list[tuple[Path, os.stat_result]] = []
    try:
        for path in sorted(folder.rglob("*")):
            info = path.lstat()
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise NotPlainFiles(f"{path.relative_to(folder)} is not a plain file or folder")
            entries.append((path, info))
    except OSError as error:
        raise NotPlainFiles(f"it could not be read: {error}") from error
    return entries


def zip_entries(
    folder: Path,
    entries: list[tuple[Path, os.stat_result]],
    archive: Path,
    prefix: str = "",
    top: dict[str, bytes] | None = None,
) -> None:
    """Zip the files of top, then entries under prefix and their paths relative to folder, replacing archive in one
    step.

    Raises:
        OSError: An entry could not be read or the archive written.
    """
    partial = archive.with_name(f".{archive.name}.partial")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as output:
        for name, data in (top or {}).items():
            output.writestr(name, data)
        for path, _ in entries:
            output.write(path, prefix + path.relative_to(folder).as_posix())
    partial.replace(archive)

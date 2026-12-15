import os
import tempfile
import unittest
import zipfile
from collections.abc import Sequence
from pathlib import Path
from threading import Event

from core import macos_files
from core.archives import ArchiveLimits, zip_manifest
from core.hashing import hash_file, open_directory
from core.scan_scope import Mount
from models.scan_result import ZipManifest


def synthetic_mount(path: Path) -> Mount:
    with open_directory(path) as descriptor:
        status = macos_files.filesystem_status(descriptor)
    return Mount(path, os.fsdecode(status.mount_from), "apfs", macos_files.MNT_LOCAL, tuple(status.fsid))


class FilesystemTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            prefix="storagecleaner-tests-", dir=Path(__file__).parent
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.cancel = Event()

    def write_file(self, relative: str, content: bytes = b"example") -> Path:
        destination = self.root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        return destination

    def write_zip(
        self,
        relative: str,
        entries: Sequence[tuple[str, bytes]],
        compression: int = zipfile.ZIP_STORED,
        comment: bytes = b"",
    ) -> Path:
        destination = self.root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, "x") as archive:
            archive.comment = comment
            for filename, content in entries:
                member = zipfile.ZipInfo(filename, (2024, 1, 1, 0, 0, 0))
                member.compress_type = compression
                archive.writestr(member, content)
        return destination

    def manifest(
        self,
        path: Path,
        limits: ArchiveLimits | None = None,
    ) -> ZipManifest:
        _, fingerprint = hash_file(path, self.cancel)
        return zip_manifest(path, fingerprint, self.cancel, limits)

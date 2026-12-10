import hashlib
import io
import os
from threading import Event
from typing import BinaryIO
from unittest.mock import patch

from core.errors import FileChangedError, ScanCancelled
from core.hashing import (
    hash_file,
    open_directory,
    read_fingerprint,
    stream_hash,
)
from tests.support import FilesystemTestCase


class TrackingStream:
    def __init__(
        self,
        content: bytes,
        cancel_after_read: Event | None = None,
    ) -> None:
        self.buffer = io.BytesIO(content)
        self.read_sizes: list[int] = []
        self.cancel_after_read = cancel_after_read

    def read(self, size: int = -1, /) -> bytes:
        self.read_sizes.append(size)
        content = self.buffer.read(size)
        if self.cancel_after_read is not None:
            self.cancel_after_read.set()
        return content


class HashingTests(FilesystemTestCase):
    def test_hash_matches_sha256(self) -> None:
        content = b"storage-cleaner" * 1000
        source = self.write_file("sample.bin", content)
        digest, fingerprint = hash_file(source, self.cancel)
        self.assertEqual(digest, hashlib.sha256(content).hexdigest())
        self.assertEqual(fingerprint.size, len(content))

    def test_empty_file(self) -> None:
        source = self.write_file("empty.bin", b"")
        digest, fingerprint = hash_file(source, self.cancel)
        self.assertEqual(digest, hashlib.sha256(b"").hexdigest())
        self.assertEqual(fingerprint.size, 0)

    def test_stream_reads_bounded_chunks(self) -> None:
        content = b"abcd" * 1000
        stream = TrackingStream(content)
        with patch("core.hashing.CHUNK_SIZE", 128):
            digest, count = stream_hash(stream, self.cancel)
        self.assertEqual(count, len(content))
        self.assertEqual(digest, hashlib.sha256(content).hexdigest())
        self.assertGreater(len(stream.read_sizes), 2)
        self.assertTrue(all(size == 128 for size in stream.read_sizes))

    def test_stream_enforces_actual_byte_limit(self) -> None:
        stream = io.BytesIO(b"12345")
        with self.assertRaisesRegex(ValueError, "лимит"):
            stream_hash(stream, self.cancel, maximum_bytes=3)
        self.assertEqual(stream.tell(), 4)

    def test_stream_accepts_exact_limit_and_zero(self) -> None:
        for content in (b"", b"1234"):
            with self.subTest(content=content):
                _, count = stream_hash(
                    io.BytesIO(content), self.cancel, len(content)
                )
                self.assertEqual(count, len(content))

    def test_negative_stream_limit_is_invalid(self) -> None:
        with self.assertRaises(ValueError):
            stream_hash(io.BytesIO(b""), self.cancel, -1)

    def test_cancel_before_read(self) -> None:
        stream = io.BytesIO(b"data")
        self.cancel.set()
        with self.assertRaises(ScanCancelled):
            stream_hash(stream, self.cancel)
        self.assertEqual(stream.tell(), 0)

    def test_cancel_during_read(self) -> None:
        stream = TrackingStream(b"data", cancel_after_read=self.cancel)
        with self.assertRaises(ScanCancelled):
            stream_hash(stream, self.cancel)
        self.assertEqual(len(stream.read_sizes), 1)
        self.assertEqual(stream.buffer.tell(), 4)

    def test_file_changed_before_hash(self) -> None:
        source = self.write_file("changed.bin", b"first")
        expected = read_fingerprint(source)
        source.write_bytes(b"other")
        with self.assertRaises(FileChangedError):
            hash_file(source, self.cancel, expected)

    def test_file_changed_during_hash(self) -> None:
        source = self.write_file("changed.bin", b"first")
        original_hash = stream_hash

        def changing_hash(
            stream: BinaryIO,
            cancel: Event,
            maximum_bytes: int | None = None,
        ) -> tuple[str, int]:
            result = original_hash(stream, cancel, maximum_bytes)
            source.write_bytes(b"other")
            return result

        with patch("core.hashing.stream_hash", side_effect=changing_hash):
            with self.assertRaises(FileChangedError):
                hash_file(source, self.cancel)

    def test_replaced_file_is_rejected(self) -> None:
        source = self.write_file("changed.bin", b"first")
        replacement = self.write_file("replacement.bin", b"first")
        original_hash = stream_hash

        def replacing_hash(
            stream: BinaryIO,
            cancel: Event,
            maximum_bytes: int | None = None,
        ) -> tuple[str, int]:
            result = original_hash(stream, cancel, maximum_bytes)
            replacement.replace(source)
            return result

        with patch("core.hashing.stream_hash", side_effect=replacing_hash):
            with self.assertRaises(FileChangedError):
                hash_file(source, self.cancel)

    def test_file_symlink_is_rejected(self) -> None:
        source = self.write_file("source.bin")
        symbolic = self.root / "symbolic.bin"
        symbolic.symlink_to(source)
        with self.assertRaises(FileChangedError):
            hash_file(symbolic, self.cancel)

    def test_symlink_parent_is_not_followed(self) -> None:
        source = self.write_file("target/source.bin")
        symbolic = self.root / "alias"
        symbolic.symlink_to(source.parent, target_is_directory=True)
        with self.assertRaises(OSError):
            hash_file(symbolic / source.name, self.cancel)

    def test_special_file_is_not_opened(self) -> None:
        source = self.root / "named-pipe"
        os.mkfifo(source)
        with self.assertRaises(FileChangedError):
            hash_file(source, self.cancel)

    def test_missing_file(self) -> None:
        with self.assertRaises(FileNotFoundError):
            hash_file(self.root / "missing.bin", self.cancel)

    def test_directory_descriptor_is_closed_after_error(self) -> None:
        descriptor = -1
        with self.assertRaisesRegex(ValueError, "interrupted"):
            with open_directory(self.root) as descriptor:
                raise ValueError("interrupted")
        with self.assertRaises(OSError):
            os.fstat(descriptor)

    def test_file_stream_is_closed_after_read_error(self) -> None:
        source = self.write_file("source.bin")
        captured: list[BinaryIO] = []

        def failed_read(
            stream: BinaryIO,
            cancel: Event,
            maximum_bytes: int | None = None,
        ) -> tuple[str, int]:
            self.assertIs(cancel, self.cancel)
            self.assertEqual(maximum_bytes, source.stat().st_size)
            captured.append(stream)
            raise OSError("read failure")

        with patch("core.hashing.stream_hash", side_effect=failed_read):
            with self.assertRaisesRegex(OSError, "read failure"):
                hash_file(source, self.cancel)
        self.assertEqual(len(captured), 1)
        self.assertTrue(captured[0].closed)

    def test_descriptor_is_closed_if_stream_creation_fails(self) -> None:
        source = self.write_file("source.bin")
        captured: list[int] = []

        def failed_open(
            descriptor: int, mode: str, closefd: bool = True,
        ) -> BinaryIO:
            self.assertEqual(mode, "rb")
            self.assertFalse(closefd)
            captured.append(descriptor)
            raise OSError("stream construction failure")

        try:
            with patch("core.hashing.os.fdopen", side_effect=failed_open):
                with self.assertRaisesRegex(OSError, "construction"):
                    hash_file(source, self.cancel)
            self.assertEqual(len(captured), 1)
            with self.assertRaises(OSError):
                os.fstat(captured[0])
        finally:
            for captured_descriptor in captured:
                try:
                    os.close(captured_descriptor)
                except OSError:
                    pass

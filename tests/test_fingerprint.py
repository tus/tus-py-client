import io
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from parametrize import parametrize

from tusclient.fingerprint import fingerprint

FILEPATH_TEXT = "tests/sample_files/text.txt"
FILEPATH_BINARY = "tests/sample_files/binary.png"


class FileStorageTest(unittest.TestCase):
    def setUp(self):
        self.fingerprinter = fingerprint.Fingerprint()

    @parametrize(
        "filename",
        [FILEPATH_TEXT, FILEPATH_BINARY],
    )
    def test_get_fingerpint(self, filename: str):
        with open(filename, "rb") as f:
            content = f.read()
        buff = io.BytesIO()
        buff.write(content)
        buff.seek(0)  # reset buffer postion before reading

        with open(filename, "rb") as f:
            self.assertEqual(
                self.fingerprinter.get_fingerprint(buff),
                self.fingerprinter.get_fingerprint(f)
            )

    @parametrize(
        "filename",
        [FILEPATH_TEXT, FILEPATH_BINARY],
    )
    def test_unique_fingerprint(self, filename: str):
        with open(filename, "rb") as f:
            content = f.read()
        buff = io.BytesIO()
        buff.write(content + b's')  # add some salt to change value
        buff.seek(0)  # reset buffer postion before reading

        with open(filename, "rb") as f:
            self.assertNotEqual(
                self.fingerprinter.get_fingerprint(buff),
                self.fingerprinter.get_fingerprint(f)
            )


class UploadFingerprintTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "file.bin")
        self.write(self.path, b"a" * 70000, 1)

    def write(self, path, content, mtime):
        with open(path, "wb") as f:
            f.write(content)
        os.utime(path, (mtime, mtime))

    def get(self, path, endpoint="https://example.com/files/"):
        with open(path, "rb") as f:
            return fingerprint.UploadFingerprint(endpoint).get_fingerprint(f)

    def test_same_file(self):
        relative = os.path.join(os.path.dirname(self.path), ".", "file.bin")
        self.assertEqual(self.get(self.path), self.get(relative))

    def test_changed_after_first_block(self):
        before = self.get(self.path)
        self.write(self.path, b"a" * 69999 + b"b", 2)
        self.assertNotEqual(before, self.get(self.path))

    def test_other_path(self):
        self.write(self.path + "2", b"a" * 70000, 1)
        self.assertNotEqual(self.get(self.path), self.get(self.path + "2"))

    def test_endpoint(self):
        self.assertNotEqual(
            self.get(self.path), self.get(self.path, "https://other.example/files/")
        )
        self.assertEqual(
            self.get(self.path), self.get(self.path, "https://u:p@example.com/files/")
        )

    def test_streams_without_path(self):
        fingerprinter = fingerprint.UploadFingerprint("https://example.com/files/")
        with os.fdopen(os.open(self.path, os.O_RDONLY), "rb") as f:
            self.assertEqual(
                fingerprinter.get_fingerprint(f),
                fingerprinter.get_fingerprint(io.BytesIO(b"a" * 70000)),
            )

    def test_streams_that_are_no_file(self):
        class Stream(io.BytesIO):
            name = None
            fileno = mock.Mock(side_effect=NotImplementedError)

        fingerprinter = fingerprint.UploadFingerprint("https://example.com/files/")
        expected = fingerprinter.get_fingerprint(io.BytesIO(b"a"))
        stream = Stream(b"a")
        self.assertEqual(fingerprinter.get_fingerprint(stream), expected)
        stream.fileno.assert_not_called()

        for name in ("", "<stdin>", self.path):
            stream.name = name
            stream.seek(0)
            self.assertEqual(fingerprinter.get_fingerprint(stream), expected)

    def test_name_of_another_file(self):
        self.write(self.path + "2", b"a" * 70000, 1)
        fingerprinter = fingerprint.UploadFingerprint("https://example.com/files/")
        with open(self.path, "rb") as f:
            stream = mock.Mock(wraps=f)
            stream.name = self.path + "2"
            self.assertEqual(
                fingerprinter.get_fingerprint(stream),
                fingerprinter.get_fingerprint(io.BytesIO(b"a" * 70000)),
            )

    def test_unusual_endpoints(self):
        for endpoint in (None, b"https://example.com/files/"):
            self.assertEqual(self.get(self.path, endpoint), self.get(self.path, endpoint))

    def test_path_object_as_name(self):
        fingerprinter = fingerprint.UploadFingerprint("https://example.com/files/")
        with open(self.path, "rb") as f:
            stream = mock.Mock(wraps=f)
            stream.name = pathlib.Path(self.path)
            self.assertEqual(fingerprinter.get_fingerprint(stream), self.get(self.path))

    def test_buffered_change(self):
        fingerprinter = fingerprint.UploadFingerprint("https://example.com/files/")
        before = self.get(self.path)
        with open(self.path, "r+b") as f:
            f.seek(69999)
            f.write(b"b")
            f.seek(0)
            self.assertNotEqual(before, fingerprinter.get_fingerprint(f))

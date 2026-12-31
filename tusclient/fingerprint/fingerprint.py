"""
An implementation of of <tusclient.figerprint.interface.Figerprint>,
using the hashlib to generate an md5 hash based on the file content
"""
from typing import IO
import hashlib
import os
from urllib.parse import urlsplit

from . import interface


class Fingerprint(interface.Fingerprint):
    """
    Recognises a file by its size and its first 64 KB, no matter where it is.

    Different files with the same size and the same start are mixed up.
    """

    BLOCK_SIZE = 65536

    def get_fingerprint(self, fs: IO):
        """
        Return a unique fingerprint string value based on the file stream recevied

        :Args:
            - fs[IO]: The file stream instance of the file for which a fingerprint would be generated.
        :Returns: fingerprint[str]
        """
        hasher = hashlib.md5()
        # we encode the content to avoid python 3 uncicode errors
        buf = self._encode_data(fs.read(self.BLOCK_SIZE))
        hasher.update(buf)
        # add in the file size to minimize chances of collision
        fs.seek(0, os.SEEK_END)
        file_size = fs.tell()
        return "size:{}--md5:{}".format(file_size, hasher.hexdigest())

    def _encode_data(self, data):
        try:
            return data.encode("utf-8")
        except AttributeError:
            # in case the content is already binary, this failure would happen.
            return data


class UploadFingerprint(Fingerprint):
    """
    Recognises an upload by the server, and by the size and start of the file.
    For a file on disk, also by its path and the time of its last change.

    :Constructor Args:
        - endpoint (str): The url of the tus server.
    """

    def __init__(self, endpoint: str = ""):
        # Not the credentials, because a new password is still the same server.
        parts = urlsplit(endpoint)
        host = parts.netloc.rpartition("@")[2]
        self._endpoint = parts._replace(netloc=host).geturl()

    def get_fingerprint(self, fs: IO):
        details = [self._endpoint]
        try:
            info = os.fstat(fs.fileno())
            details += [os.path.abspath(os.fsdecode(fs.name)), str(info.st_mtime_ns)]
        except (AttributeError, OSError, TypeError, ValueError):
            pass  # Not a file on disk, or its path is unknown.
        digest = hashlib.md5("\0".join(details).encode("utf-8", "surrogatepass"))
        return "{}--upload:{}".format(super().get_fingerprint(fs), digest.hexdigest())

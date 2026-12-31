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
        self._endpoint = endpoint

    def get_fingerprint(self, fs: IO):
        # Not the credentials, because a new password is still the same server.
        parts = urlsplit(str(self._endpoint or ""))
        host = parts.netloc.rpartition("@")[2]
        details = [parts._replace(netloc=host).geturl()] + self._get_file_details(fs)
        digest = hashlib.md5("\0".join(details).encode("utf-8", "surrogatepass"))
        return "{}--upload:{}".format(super().get_fingerprint(fs), digest.hexdigest())

    def _get_file_details(self, fs: IO):
        # Check the name first, because fileno() moves a SpooledTemporaryFile to
        # the disk.
        name = getattr(fs, "name", None)
        if not name or not isinstance(name, (str, bytes)):
            return []
        try:
            path = os.path.realpath(os.fsdecode(name))
            info = os.stat(path)
            # The name can be a label like "<stdin>", or the path of another file
            # if the working directory was changed.
            if not os.path.samestat(info, os.fstat(fs.fileno())):
                return []
        except Exception:  # Streams can raise anything if they are not a file.
            return []
        return [os.path.normcase(path), str(info.st_mtime_ns)]

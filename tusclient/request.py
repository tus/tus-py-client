from typing import Optional
import base64
import asyncio
import io
from functools import wraps

import requests
import aiohttp
import ssl

from tusclient.exceptions import TusUploadFailed, TusCommunicationError


# Catches requests exceptions and throws custom tuspy errors.
def catch_requests_error(func):
    """Deocrator to catch requests exceptions"""

    @wraps(func)
    def _wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except requests.exceptions.RequestException as error:
            raise TusCommunicationError(error)

    return _wrapper


def parse_offset(headers):
    """Return the value of the Upload-Offset header, or None if it is not valid."""
    value = str(headers.get("upload-offset")).strip()
    return int(value) if value.isdecimal() else None


class BaseTusRequest:
    """
    Http Request Abstraction.

    Sets up tus custom http request on instantiation.

    requires argument 'uploader' an instance of tusclient.uploader.Uploader
    on instantiation.

    :Attributes:
        - response_headers (dict)
        - file (file):
            The file that is being uploaded.
    """

    def __init__(self, uploader):
        self._url = uploader.url
        self.status_code = None
        self.response_headers = {}
        self.response_content = None
        self.stream_eof = False
        self.upload_length = None
        self.verify_tls_cert = bool(uploader.verify_tls_cert)
        self._session = uploader.session
        self._requests_timeout = uploader._requests_timeout
        self._requests_verify = uploader._requests_verify
        self.file = uploader.get_file_stream()
        self.file.seek(uploader.offset)
        self.client_cert = uploader.client_cert

        self._request_headers = {
            "upload-offset": str(uploader.offset),
            "Content-Type": "application/offset+octet-stream",
        }
        self._offset = uploader.offset
        self._upload_length_deferred = uploader.upload_length_deferred
        self._request_headers.update(uploader.get_headers())
        self._content_length = uploader.get_request_length()
        self._upload_checksum = uploader.upload_checksum
        self._checksum_algorithm = uploader.checksum_algorithm
        self._checksum_algorithm_name = uploader.checksum_algorithm_name

    def _read_chunk(self):
        """
        Read until the chunk is complete or the file ends.

        A single read() may return less, for example of an unbuffered file.
        """
        parts = []
        missing = self._content_length
        while missing > 0:
            data = self.file.read(missing)
            if not data:
                break
            parts.append(data)
            missing -= len(data)
        return b"".join(parts)

    def add_checksum(self, chunk: bytes):
        if self._upload_checksum:
            self._request_headers["upload-checksum"] = " ".join(
                (
                    self._checksum_algorithm_name,
                    base64.b64encode(self._checksum_algorithm(chunk)).decode("ascii"),
                )
            )


class TusRequest(BaseTusRequest):
    """Class to handle async Tus upload requests"""

    def perform(self):
        """
        Perform actual request.
        """
        try:
            chunk = self._read_chunk()
            stream_eof = len(chunk) < self._content_length
            self.add_checksum(chunk)
            headers = self._request_headers
            if stream_eof and self._upload_length_deferred:
                self.upload_length = self._offset + len(chunk)
                headers["upload-length"] = str(self.upload_length)
            data = chunk
            if chunk and self._requests_timeout:
                # Bytes are sent by a single call, and the timeout limits its
                # total duration. A file is sent in small blocks.
                data = io.BytesIO(chunk)
            resp = self._session.patch(
                self._url,
                data=data,
                headers=headers,
                verify=self._requests_verify,
                stream=True,
                cert=self.client_cert,
                **self._requests_timeout
            )
            self.status_code = resp.status_code
            self.response_content = resp.content
            self.response_headers = {k.lower(): v for k, v in resp.headers.items()}
            self.stream_eof = stream_eof
        except requests.exceptions.RequestException as error:
            raise TusUploadFailed(error)


class AsyncTusRequest(BaseTusRequest):
    """Class to handle async Tus upload requests"""

    def __init__(
        self, *args, io_loop: Optional[asyncio.AbstractEventLoop] = None, **kwargs
    ):
        self.io_loop = io_loop
        super().__init__(*args, **kwargs)

    async def perform(self):
        """
        Perform actual request.
        """
        chunk = self._read_chunk()
        stream_eof = len(chunk) < self._content_length
        self.add_checksum(chunk)
        if stream_eof and self._upload_length_deferred:
            self.upload_length = self._offset + len(chunk)
            self._request_headers["upload-length"] = str(self.upload_length)
        try:
            ssl_ctx = ssl.create_default_context()
            if (self.client_cert is not None):
                if self.client_cert is str:
                    ssl_ctx.load_cert_chain(certfile=self.client_cert)
                else:
                    ssl_ctx.load_cert_chain(certfile=self.client_cert[0], keyfile=self.client_cert[1])
            conn = aiohttp.TCPConnector(ssl=ssl_ctx)
            async with aiohttp.ClientSession(loop=self.io_loop, connector=conn) as session:
                verify_tls_cert = None if self.verify_tls_cert else False
                async with session.patch(
                    self._url, data=chunk, headers=self._request_headers, ssl=verify_tls_cert
                ) as resp:
                    self.status_code = resp.status
                    self.response_headers = {
                        k.lower(): v for k, v in resp.headers.items()
                    }
                    self.response_content = await resp.content.read()
                    self.stream_eof = stream_eof
        except aiohttp.ClientError as error:
            raise TusUploadFailed(error)
        except asyncio.TimeoutError as error:
            raise TusUploadFailed("Request timed out") from error

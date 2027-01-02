from typing import Any, Optional, IO, Dict, Tuple, TYPE_CHECKING, Union
import os
import re
from base64 import b64encode
from urllib.parse import urljoin, urlsplit
from sys import maxsize as MAXSIZE
import hashlib
import struct
import zlib

import requests

from tusclient.exceptions import TusCommunicationError, TusUploadFailed
from tusclient.request import TusRequest, catch_requests_error, parse_offset
from tusclient.fingerprint import fingerprint, interface
from tusclient.storage.interface import Storage

if TYPE_CHECKING:
    from tusclient.client import TusClient


def _crc32(data=b""):
    return struct.pack(">I", zlib.crc32(data) & 0xFFFFFFFF)


def _crc32c(data=b""):
    try:
        import google_crc32c
    except ImportError as error:
        raise ImportError(
            "CRC32C checksum support requires the optional google-crc32c "
            "dependency. Install it with \"pip install 'tuspy[crc32c]'\"."
        ) from error

    return google_crc32c.Checksum(data).digest()


def _digest(factory):
    return lambda data=b"": factory(data).digest()


class BaseUploader:
    """
    Object to control upload related functions.

    :Attributes:
        - file_path (str):
            This is the path(absolute/relative) to the file that is intended for upload
            to the tus server. On instantiation this attribute is required.
        - file_stream (file):
            As an alternative to the `file_path`, an instance of the file to be uploaded
            can be passed to the constructor as `file_stream`. Do note that either the
            `file_stream` or the `file_path` must be passed on instantiation.
        -  url (str):
            If the upload url for the file is known, it can be passed to the constructor.
            This may happen when you resume an upload.
        - client (<tusclient.client.TusClient>):
            An instance of `tusclient.client.TusClient`. This would tell the uploader instance
            what client it is operating with. Although this argument is optional, it is only
            optional if the 'url' argument is specified.
        - chunk_size (int):
            This tells the uploader what chunk size(in bytes) should be uploaded when the
            method `upload_chunk` is called. This defaults to the maximum possible integer if not
            specified.
        - metadata (dict):
            A dictionary containing the upload-metadata. This would be encoded internally
            by the method `encode_metadata` to conform with the tus protocol.
        - metadata_encoding (str):
            Encoding used for each upload-metadata value. This defaults to 'utf-8'.
        - offset (int):
            The offset value of the upload indicates the current position of the file upload.
        - stop_at (int):
            At what offset value the upload should stop.
        - request (<tusclient.request.TusRequest>):
            A http Request instance of the last chunk uploaded.
        - retries (int):
            The number of attempts the uploader should make in the case of a failed upload.
            If not specified, it defaults to 0.
        - retry_delay (int):
            How long (in seconds) the uploader should wait before retrying a failed upload attempt.
            If not specified, it defaults to 30.
        - verify_tls_cert (bool):
            Whether or not to verify the TLS certificate of the server.
            If not specified, it defaults to True.
        - store_url (bool):
            Determines whether or not url should be stored, and uploads should be resumed.
        - url_storage (<tusclient.storage.interface.Storage>):
            An implementation of <tusclient.storage.interface.Storage> which is an API for URL storage.
            This value must be set if store_url is set to true. A ready to use implementation exists atbe used out of the box. But you can
            implement your own custom storage API and pass an instace of it as value.
        - fingerprinter (<tusclient.fingerprint.interface.Fingerprint>):
            An implementation of <tusclient.fingerprint.interface.Fingerprint> which is an API to generate
            a unique fingerprint for the uploaded file. This is used for url storage when resumability is enabled.
            if store_url is set to true, the default fingerprint module (<tusclient.fingerprint.fingerprint.UploadFingerprint>)
            would be used. But you can set your own custom fingerprint module by passing it to the constructor.
            Use <tusclient.fingerprint.fingerprint.Fingerprint> to also recognise files that were moved or copied. It
            mixes up different files with the same size and the same first 64 KB.
        - upload_checksum (bool):
            Whether or not to supply the Upload-Checksum header along with each
            chunk. Defaults to False.
        - checksum_algorithm (str):
            The checksum algorithm to use. Supported values are crc32, crc32c,
            md5, sha1, sha256, and sha512. Defaults to sha1.
        - upload_length_deferred (bool):
            Whether or not to declare the upload length when finished reading the file stream instead of when the upload is started. This is useful
            when uploading from a streaming resource, where the total file size isn't available when the upload is created
            but only becomes known when the stream finishes. The server must support the `creation-defer-length` extension.

    :Constructor Args:
        - file_path (str)
        - file_stream (Optional[file])
        - url (Optional[str])
        - client (Optional [<tusclient.client.TusClient>])
        - chunk_size (Optional[int])
        - metadata (Optional[dict])
        - metadata_encoding (Optional[str])
        - retries (Optional[int])
        - retry_delay (Optional[int])
        - verify_tls_cert (Optional[bool])
        - store_url (Optional[bool])
        - url_storage (Optinal [<tusclient.storage.interface.Storage>])
        - fingerprinter (Optional [<tusclient.fingerprint.interface.Fingerprint>])
        - upload_checksum (Optional[bool])
        - checksum_algorithm (Optional[str])
        - upload_length_deferred (Optional[bool])
    """

    DEFAULT_HEADERS = {"Tus-Resumable": "1.0.0"}
    DEFAULT_CHUNK_SIZE = MAXSIZE
    DEFAULT_CHECKSUM_ALGORITHM = "sha1"
    CHECKSUM_ALGORITHMS = {
        "crc32": _crc32,
        "crc32c": _crc32c,
        "md5": _digest(hashlib.md5),
        "sha1": _digest(hashlib.sha1),
        "sha256": _digest(hashlib.sha256),
        "sha512": _digest(hashlib.sha512),
    }

    # The requests module has the same methods as a requests.Session.
    session = requests  # type: Any

    # The URL of the last offset request, and the Upload-Length in its answer.
    _known_length = (None, None)  # type: Tuple[Optional[str], Optional[int]]

    # If terminate() was called.
    _terminated = False

    # The key under which the URL is stored.
    _storage_key = None  # type: Optional[str]

    # Without a timeout, do not pass None: the session may set its own.
    _requests_timeout = {}  # type: Dict[str, float]

    def __init__(
        self,
        file_path: Optional[str] = None,
        file_stream: Optional[IO] = None,
        url: Optional[str] = None,
        client: Optional["TusClient"] = None,
        chunk_size: int = MAXSIZE,
        metadata: Optional[Dict] = None,
        metadata_encoding: Optional[str] = "utf-8",
        retries: int = 0,
        retry_delay: int = 30,
        verify_tls_cert: bool = True,
        store_url=False,
        url_storage: Optional[Storage] = None,
        fingerprinter: Optional[interface.Fingerprint] = None,
        upload_checksum=False,
        checksum_algorithm: Optional[str] = None,
        upload_length_deferred=False,
    ):
        if file_path is None and file_stream is None:
            raise ValueError("Either 'file_path' or 'file_stream' cannot be None.")

        if url is None and client is None:
            raise ValueError("Either 'url' or 'client' cannot be None.")

        if store_url and url_storage is None:
            raise ValueError(
                "Please specify a storage instance to enable resumablility."
            )

        checksum_algorithm_name = (
            self.DEFAULT_CHECKSUM_ALGORITHM
            if checksum_algorithm is None
            else checksum_algorithm
        )
        try:
            checksum_algorithm_impl = self.CHECKSUM_ALGORITHMS[checksum_algorithm_name]
        except KeyError:
            supported_algorithms = ", ".join(sorted(self.CHECKSUM_ALGORITHMS))
            raise ValueError(
                "Unsupported checksum algorithm '{}'. Supported algorithms: {}.".format(
                    checksum_algorithm_name, supported_algorithms
                )
            )

        self.verify_tls_cert = verify_tls_cert
        self.file_path = file_path
        self.file_stream = file_stream
        self.file_size = self.get_file_size() if not upload_length_deferred else None
        self.stop_at = self.file_size
        self.upload_length_deferred = upload_length_deferred
        self.client = client
        self.metadata = metadata or {}
        self.metadata_encoding = metadata_encoding
        self.store_url = store_url
        self.url_storage = url_storage
        if fingerprinter is None:
            fingerprinter = fingerprint.UploadFingerprint(client.url if client else "")
        self.fingerprinter = fingerprinter
        self.offset = 0
        self.url = None
        self.__init_url_and_offset(url)
        self.chunk_size = chunk_size
        self.retries = retries
        self.request = None
        self._retried = 0
        self._offset_unknown = False
        self.retry_delay = retry_delay
        self.upload_checksum = upload_checksum
        self.__checksum_algorithm_name = checksum_algorithm_name
        self.__checksum_algorithm = checksum_algorithm_impl

    def get_headers(self):
        """
        Return headers of the uploader instance. This would include the headers of the
        client instance.
        """
        client_headers = getattr(self.client, "headers", {})
        return dict(self.DEFAULT_HEADERS, **client_headers)

    def get_url_creation_headers(self):
        """Return headers required to create upload url"""
        headers = self.get_headers()
        if self.upload_length_deferred:
            headers["upload-defer-length"] = "1"
        else:
            headers["upload-length"] = str(self.file_size)
        headers["upload-metadata"] = ",".join(self.encode_metadata())
        return headers

    @property
    def checksum_algorithm(self):
        """The checksum algorithm to be used for the Upload-Checksum extension."""
        return self.__checksum_algorithm

    @property
    def checksum_algorithm_name(self):
        """The name of the checksum algorithm to be used for the Upload-Checksum
        extension.
        """
        return self.__checksum_algorithm_name

    @property
    def client_cert(self):
        """The client certificate used for the configured client"""
        return self.client.client_cert if self.client is not None else None

    @property
    def _requests_verify(self):
        # With None instead of True, requests uses the setting of the session,
        # which may be the path of a custom CA bundle.
        return None if self.verify_tls_cert is True else self.verify_tls_cert

    def get_offset(self):
        """
        Return offset from tus server.

        This is different from the instance attribute 'offset' because this makes an
        http request to the tus server to retrieve the offset.
        """
        return self._request_offset(self.get_headers())

    @catch_requests_error
    def _request_offset(self, headers):
        resp = self.session.head(
            self.url,
            headers=headers,
            verify=self._requests_verify,
            cert=self.client_cert,
            # Like for PATCH requests. This is not the default for HEAD.
            allow_redirects=True,
            **self._requests_timeout
        )
        offset = parse_offset(resp.headers)
        if offset is None or not 200 <= resp.status_code < 300:
            msg = "Attempt to retrieve offset fails with status {}".format(
                resp.status_code
            )
            raise TusCommunicationError(msg, resp.status_code, resp.content)
        length = resp.headers.get("upload-length", "")
        known = "upload-defer-length" not in resp.headers and length.isdecimal()
        self._known_length = (self.url, int(length) if known else None)
        if self.upload_length_deferred and known:
            # The server got the length from an interrupted request. It may
            # reject the length if we send it again.
            self._set_final_length(int(length))
        return offset

    @catch_requests_error
    def _delete_upload(self, headers):
        """Return only if the server confirms that the upload does not exist anymore."""
        if not self.url:
            raise ValueError("There is no upload URL to delete.")
        resp = self.session.delete(
            self.url,
            headers=headers,
            verify=self._requests_verify,
            cert=self.client_cert,
            stream=False,
            # A redirect could lead to a different upload.
            allow_redirects=False,
            **self._requests_timeout
        )
        if resp.status_code == 204:
            return
        if resp.status_code in (404, 410):
            # The upload is gone, or the server does not support DELETE requests.
            try:
                self._request_offset(headers)
            except TusCommunicationError as error:
                if error.status_code in (404, 410):
                    return
                raise
        msg = "Attempt to delete upload fails with status {}".format(resp.status_code)
        raise TusCommunicationError(msg, resp.status_code, resp.content)

    def _forget_url(self):
        # Another uploader may have stored a new URL for the same file.
        key = self._storage_key
        if key is not None and self.url_storage.get_item(key) == self.url:
            self.url_storage.remove_item(key)

    def _check_not_terminated(self):
        if self._terminated:
            raise TusUploadFailed(
                "terminate() was called, create a new uploader to upload the file again"
            )

    def _set_final_length(self, length: int):
        self.upload_length_deferred = False
        self.file_size = length
        self.stop_at = length if self.stop_at is None else min(self.stop_at, length)

    def encode_metadata(self):
        """
        Return list of encoded metadata as defined by the Tus protocol.
        """
        encoded_list = []
        for key, value in self.metadata.items():
            key_str = str(key)  # dict keys may be of any object type.

            # confirm that the key does not contain unwanted characters.
            if re.search(r"^$|[\s,]+", key_str):
                msg = 'Upload-metadata key "{}" cannot be empty nor contain spaces or commas.'
                raise ValueError(msg.format(key_str))

            value_bytes = value.encode(self.metadata_encoding)
            encoded_list.append(
                "{} {}".format(key_str, b64encode(value_bytes).decode("ascii"))
            )
        return encoded_list

    def __init_url_and_offset(self, url: Optional[str] = None):
        """
        Return the tus upload url.

        If resumability is enabled, this would try to get the url from storage if available,
        otherwise it would request a new upload url from the tus server.
        """
        key = None
        if url:
            self.set_url(url)

        if self.store_url and self.url_storage:
            key = self._get_fingerprint()
            self.set_url(self.url_storage.get_item(key))

        if self.url:
            try:
                self.offset = self.get_offset()
            except TusCommunicationError as error:
                # Special cases where url is still considered valid with given response code.
                special_case_codes = [423]
                # Process case where stored url is no longer valid.
                if (
                    key
                    and error.status_code is not None
                    and 400 <= error.status_code <= 499
                    and error.status_code not in special_case_codes
                ):
                    self.url = None
                    self.url_storage.remove_item(key)
                else:
                    raise error

    def _get_fingerprint(self):
        stream = self.get_file_stream()
        try:
            return self.fingerprinter.get_fingerprint(stream)
        finally:
            # The caller's own stream is still needed for the upload.
            if stream is not self.file_stream:
                stream.close()

    def _get_creation_url(self):
        url = self.client.url if self.client is not None else None
        if not url:
            raise TusCommunicationError(
                "Cannot create an upload without the URL of the server, pass it to TusClient"
            )
        return url

    def _get_upload_url(self, location: str):
        """
        Return the absolute URL for the Location header of a new upload.

        Credentials in the server URL are kept if the upload is on the same
        server, no matter if the location is relative or absolute.
        """
        # A new upload can get the URL of an old one.
        self._known_length = (None, None)
        url = urljoin(self.client.url, location)
        server, upload = urlsplit(self.client.url), urlsplit(url)
        host = server.netloc.rpartition("@")[2]
        if (upload.scheme, upload.netloc.lower()) == (server.scheme, host.lower()):
            url = upload._replace(netloc=server.netloc).geturl()
        return url

    def set_url(self, url: str):
        """Set the upload URL"""
        self.url = url
        if self.store_url and self.url_storage:
            key = self._get_fingerprint()
            self.url_storage.set_item(key, url)
            self._storage_key = key

    def _advance_offset(self):
        """
        Use the offset of the last response, if _do_request() did not do that.

        Before 1.2.0, it did not have to, so subclasses may rely on this.
        """
        # The request of a subclass may not have these attributes.
        offset = parse_offset(getattr(self.request, "response_headers", {}))
        if offset is not None and self.offset == getattr(
            self.request, "_offset", self.offset
        ):
            self.offset = offset

    def _limit_stop_at(self, stop_at: Optional[int]):
        self._check_not_terminated()
        if self.file_size is None:
            return stop_at or None
        url, length = self._known_length
        if (
            self.url
            and url == self.url
            and length is not None
            and length > self.file_size
            and self.offset >= self.file_size
        ):
            # There is nothing left to send, but the upload is not complete.
            raise TusUploadFailed(
                "The upload is for a different file: it has {} bytes, of which the "
                "server has {}, but the file has {} bytes".format(
                    length, self.offset, self.file_size
                )
            )
        return min(stop_at or self.file_size, self.file_size)

    def get_request_length(self):
        """
        Return length of next chunk upload.
        """
        if self.stop_at is None:
            return self.chunk_size
        return min(self.chunk_size, self.stop_at - self.offset)

    def get_file_stream(self):
        """
        Return a file stream instance of the upload.
        """
        if self.file_stream:
            self.file_stream.seek(0)
            return self.file_stream
        elif os.path.isfile(self.file_path):
            return open(self.file_path, "rb")
        else:
            raise ValueError("invalid file {}".format(self.file_path))

    def get_file_size(self):
        """
        Return size of the file.
        """
        stream = self.get_file_stream()
        stream.seek(0, os.SEEK_END)
        return stream.tell()

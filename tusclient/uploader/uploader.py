from typing import Optional
import time
import asyncio

import requests
import aiohttp
import ssl

from tusclient.uploader.baseuploader import BaseUploader

from tusclient.exceptions import TusUploadFailed, TusCommunicationError
from tusclient.request import TusRequest, AsyncTusRequest, catch_requests_error, parse_offset


def _verify_upload(request: TusRequest, old_offset: int):
    if 200 <= request.status_code < 300:
        offset = parse_offset(request.response_headers)
        if offset is None:
            raise TusUploadFailed(
                "Response has no valid Upload-Offset header",
                request.status_code,
                request.response_content,
            )
        if offset < old_offset or (
            offset == old_offset
            and request._content_length > 0
            and request.upload_length is None
        ):
            raise TusUploadFailed(
                "No progress at offset {}: the server stored nothing or the "
                "file became shorter".format(offset),
                request.status_code,
                request.response_content,
            )
        return True
    else:
        raise TusUploadFailed("", request.status_code, request.response_content)


class Uploader(BaseUploader):
    """
    Synchronous uploader. Takes the arguments of BaseUploader and:

    :Constructor Args:
        - session (Optional[requests.Session]):
            Session used for all requests, for example with custom adapters,
            hooks or authentication. The uploader does not close it.
            Its `verify` setting is used unless `verify_tls_cert` is False or
            the path of a CA bundle.
        - timeout (Optional[float]):
            How long (in seconds) the connection may be silent before a request fails. PATCH requests are then
            retried if `retries` is set. This does not limit how long an upload takes. It must be longer than the
            server needs to answer after it received a chunk, and than the connection needs to send a few MB, because
            the system buffers data. Without it, requests wait forever, unless the session has its own timeout.
            With a timeout, the body of a PATCH request is a file object instead of bytes. Hooks and authentication
            handlers of the session that read or send the body again must rewind it.
    """

    def __init__(
        self,
        *args,
        session: Optional[requests.Session] = None,
        timeout: Optional[float] = None,
        **kwargs
    ):
        if session is not None:
            self.session = session
        if timeout is not None:
            self._requests_timeout = {"timeout": timeout}
        super().__init__(*args, **kwargs)

    def upload(self, stop_at: Optional[int] = None):
        """
        Perform file upload.

        Performs continous upload of chunks of the file. The size uploaded at each cycle is
        the value of the attribute 'chunk_size'.

        :Args:
            - stop_at (Optional[int]):
                Determines at what offset value the upload should stop. If not specified this
                defaults to the file size.
        """
        self.stop_at = self._limit_stop_at(stop_at)

        if not self.url:
            # Ensure the POST request is performed even for empty files.
            # This ensures even empty files can be uploaded; in this case
            # only the POST request needs to be performed.
            self.set_url(self.create_url())
            self.offset = 0
            self._offset_unknown = False

        while self.stop_at is None or (self.offset < self.stop_at):
            self.upload_chunk()

    def upload_chunk(self):
        """
        Upload chunk of file.
        """
        self._check_not_terminated()
        self._retried = 0

        # Ensure that we have a URL, as this is behavior we allowed previously.
        # See https://github.com/tus/tus-py-client/issues/82.
        if not self.url:
            self.set_url(self.create_url())
            self.offset = 0
            self._offset_unknown = False

        if self._offset_unknown:
            self._resume()
        else:
            self._do_request()
        self._advance_offset()
        if self.upload_length_deferred and self.request.stream_eof:
            # The server may have stored only a part of the last chunk.
            self._set_final_length(self.request.upload_length)

    def terminate(self):
        """
        Delete the upload from the server, whether it is finished or not.

        If this returns, the upload is gone, and its URL is removed from the URL storage.
        If this raises an error, the upload may still exist, and you can call this again.
        Redirects are not followed. Failed requests are retried if `retries` is set.

        This uploader cannot upload anymore after this is called, even if it fails. Create a
        new one to upload the file again.

        The server must support the `termination` extension. Do not call this while the
        upload or another call of this is still running.

        :Raises:
            - TusCommunicationError: The server did not confirm that the upload is gone.
            - ValueError: There is no upload URL, because no upload was created, or its
                creation failed.
        """
        # Even if this fails, the server may still delete the upload later.
        self._terminated = True
        retries = self.retries
        while True:
            try:
                self._delete_upload(self.get_headers())
                break
            except TusCommunicationError:
                if retries <= 0:
                    raise
            retries -= 1
            time.sleep(self.retry_delay)
        self._forget_url()

    @catch_requests_error
    def create_url(self):
        """
        Return upload url.

        Makes request to tus server to create a new upload url for the required file upload.
        """
        resp = self.session.post(
            self._get_creation_url(),
            headers=self.get_url_creation_headers(),
            verify=self._requests_verify,
            cert=self.client_cert,
            # Also read the response if the session has stream=True. Otherwise,
            # it could block the connection for the next request.
            stream=False,
            **self._requests_timeout
        )
        url = resp.headers.get("location")
        if url is None:
            msg = "Attempt to retrieve create file url with status {}".format(
                resp.status_code
            )
            raise TusCommunicationError(msg, resp.status_code, resp.content)
        return self._get_upload_url(url)

    def _do_request(self):
        self.request = TusRequest(self)
        self._offset_unknown = True
        try:
            self.request.perform()
            _verify_upload(self.request, self.offset)
        except TusUploadFailed as error:
            self._retry_or_cry(error)
        else:
            self.offset = parse_offset(self.request.response_headers)
            self._offset_unknown = False

    def _resume(self):
        """
        Continue after an interrupted request, of which the server may have
        stored some data.
        """
        try:
            self.offset = self.get_offset()
        except TusCommunicationError as err:
            self._retry_or_cry(
                TusUploadFailed(err.args[0], err.status_code, err.response_content)
            )
        else:
            self._offset_unknown = False
            # Only the response may have been lost. Some servers reject a
            # PATCH request for an upload which is already complete.
            if self.stop_at is None or self.offset < self.stop_at:
                self._do_request()

    def _retry_or_cry(self, error):
        if self.retries > self._retried:
            time.sleep(self.retry_delay)

            self._retried += 1
            self._resume()
        else:
            raise error


class AsyncUploader(BaseUploader):
    # The default of aiohttp, which sends the other requests.
    _requests_timeout = {"timeout": 300}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    async def _get_offset_in_thread(self):
        # The request blocks, so it must not run on the event loop.
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None, self._request_offset, self.get_headers()
        )

    async def upload(self, stop_at: Optional[int] = None):
        """
        Perform file upload.

        Performs continous upload of chunks of the file. The size uploaded at each cycle is
        the value of the attribute 'chunk_size'.

        :Args:
            - stop_at (Optional[int]):
                Determines at what offset value the upload should stop. If not specified this
                defaults to the file size.
        """
        self.stop_at = self._limit_stop_at(stop_at)

        if not self.url:
            self.set_url(await self.create_url())
            self.offset = 0
            self._offset_unknown = False

        while self.stop_at is None or (self.offset < self.stop_at):
            await self.upload_chunk()

    async def upload_chunk(self):
        """
        Upload chunk of file.
        """
        self._check_not_terminated()
        self._retried = 0

        # Ensure that we have a URL, as this is behavior we allowed previously.
        # See https://github.com/tus/tus-py-client/issues/82.
        if not self.url:
            self.set_url(await self.create_url())
            self.offset = 0
            self._offset_unknown = False

        if self._offset_unknown:
            await self._resume()
        else:
            await self._do_request()
        self._advance_offset()
        if self.upload_length_deferred and self.request.stream_eof:
            # The server may have stored only a part of the last chunk.
            self._set_final_length(self.request.upload_length)

    async def terminate(self):
        """
        Delete the upload from the server, like `Uploader.terminate`.

        If you cancel this, for example with a timeout, the server may still delete the
        upload later.
        """
        # Even if this fails, the server may still delete the upload later.
        self._terminated = True
        retries = self.retries
        while True:
            try:
                # The request blocks, so it must not run on the event loop.
                await asyncio.get_event_loop().run_in_executor(
                    None, self._delete_upload, self.get_headers()
                )
                break
            except TusCommunicationError:
                if retries <= 0:
                    raise
            retries -= 1
            await asyncio.sleep(self.retry_delay)
        self._forget_url()

    async def create_url(self):
        """
        Return upload url.

        Makes request to tus server to create a new upload url for the required file upload.
        """
        creation_url = self._get_creation_url()
        try:
            ssl_ctx = ssl.create_default_context()
            if (self.client_cert is not None):
                if self.client_cert is str:
                    ssl_ctx.load_cert_chain(certfile=self.client_cert)
                else:
                    ssl_ctx.load_cert_chain(certfile=self.client_cert[0], keyfile=self.client_cert[1])
            conn = aiohttp.TCPConnector(ssl=ssl_ctx)
            async with aiohttp.ClientSession(connector=conn) as session:
                headers = self.get_url_creation_headers()
                verify_tls_cert = None if self.verify_tls_cert else False
                async with session.post(
                    creation_url, headers=headers, ssl=verify_tls_cert
                ) as resp:
                    url = resp.headers.get("location")
                    if url is None:
                        msg = (
                            "Attempt to retrieve create file url with status {}".format(
                                resp.status
                            )
                        )
                        raise TusCommunicationError(
                            msg, resp.status, await resp.content.read()
                        )
                    return self._get_upload_url(url)
        except aiohttp.ClientError as error:
            raise TusCommunicationError(error)
        except asyncio.TimeoutError as error:
            raise TusCommunicationError("Request timed out") from error

    async def _do_request(self):
        self.request = AsyncTusRequest(self)
        self._offset_unknown = True
        try:
            await self.request.perform()
            _verify_upload(self.request, self.offset)
        except TusUploadFailed as error:
            await self._retry_or_cry(error)
        else:
            self.offset = parse_offset(self.request.response_headers)
            self._offset_unknown = False

    async def _resume(self):
        """
        Continue after an interrupted request, of which the server may have
        stored some data.
        """
        try:
            self.offset = await self._get_offset_in_thread()
        except TusCommunicationError as err:
            await self._retry_or_cry(
                TusUploadFailed(err.args[0], err.status_code, err.response_content)
            )
        else:
            self._offset_unknown = False
            # Only the response may have been lost. Some servers reject a
            # PATCH request for an upload which is already complete.
            if self.stop_at is None or self.offset < self.stop_at:
                await self._do_request()

    async def _retry_or_cry(self, error):
        if self.retries > self._retried:
            await asyncio.sleep(self.retry_delay)

            self._retried += 1
            await self._resume()
        else:
            raise error

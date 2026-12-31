import asyncio
import io
import threading
import unittest
from unittest import mock

import aiohttp
import pytest
import requests
import responses
from aioresponses import CallbackResult, aioresponses

from tusclient import client, exceptions
from tusclient.request import TusRequest
from tusclient.uploader import Uploader

SERVER = "http://127.0.0.1/files/"
URL = SERVER + "upload"


class BrokenConnectionTest(unittest.TestCase):
    def setUp(self):
        self.client = client.TusClient(SERVER)

    @responses.activate
    def test_resume_keeps_connection_error_and_stored_url(self):
        responses.head(URL, body=requests.exceptions.ConnectionError("cut"))
        storage = mock.Mock()
        storage.get_item.return_value = URL

        with pytest.raises(exceptions.TusCommunicationError, match="cut"):
            self.client.uploader(
                "./LICENSE", store_url=True, url_storage=storage
            )
        storage.remove_item.assert_not_called()

    @responses.activate
    def test_store_url_with_file_stream(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "5"})
        storage = mock.Mock()
        storage.get_item.return_value = None

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), store_url=True, url_storage=storage
        )
        uploader.upload()

        self.assertEqual(responses.calls[-1].request.body, b"hello")
        self.assertEqual(storage.set_item.call_args[0][1], URL)

    @responses.activate
    def test_missing_upload_offset_is_retried(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, status=200)
        responses.head(URL, headers={"upload-offset": "2"})
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
        )
        uploader.upload()

        self.assertEqual(responses.calls[-1].request.body, b"llo")

    def test_async_missing_upload_offset(self):
        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            resps.patch(URL, status=200)

            uploader = self.client.async_uploader(file_stream=io.BytesIO(b"hello"))
            with pytest.raises(exceptions.TusUploadFailed, match="Upload-Offset"):
                asyncio.run(uploader.upload())

    @responses.activate
    def test_async_timeout_is_retried(self):
        responses.head(URL, headers={"upload-offset": "2"})
        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            resps.patch(URL, exception=asyncio.TimeoutError())
            resps.patch(URL, headers={"upload-offset": "5"})

            uploader = self.client.async_uploader(
                file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
            )
            asyncio.run(uploader.upload())

        self.assertEqual(uploader.offset, 5)

    def test_async_timeout_during_creation(self):
        with aioresponses() as resps:
            resps.post(SERVER, exception=asyncio.TimeoutError())

            uploader = self.client.async_uploader(file_stream=io.BytesIO(b"hello"))
            with pytest.raises(exceptions.TusCommunicationError, match="timed out"):
                asyncio.run(uploader.upload())

    @responses.activate
    def test_lost_response_of_finished_upload(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, headers={"upload-offset": "5"})
        responses.patch(URL, status=403)

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
        )
        uploader.upload()

        self.assertEqual(uploader.offset, 5)
        self.assertEqual(responses.calls[-1].request.method, "HEAD")

    @responses.activate
    def test_async_lost_response_of_finished_upload(self):
        responses.head(URL, headers={"upload-offset": "5"})
        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            resps.patch(URL, exception=aiohttp.ServerDisconnectedError())
            resps.patch(URL, status=403)

            uploader = self.client.async_uploader(
                file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
            )
            asyncio.run(uploader.upload())

        self.assertEqual(uploader.offset, 5)

    @responses.activate
    def test_upload_again_after_failure(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, headers={"upload-offset": "2"})
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(file_stream=io.BytesIO(b"hello"))
        with pytest.raises(exceptions.TusUploadFailed):
            uploader.upload()
        uploader.upload()

        self.assertEqual(responses.calls[-1].request.headers["upload-offset"], "2")
        self.assertEqual(responses.calls[-1].request.body, b"llo")

    @responses.activate
    def test_async_upload_again_after_finished_upload(self):
        responses.head(URL, headers={"upload-offset": "5"})
        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            resps.patch(URL, exception=aiohttp.ServerDisconnectedError())

            uploader = self.client.async_uploader(file_stream=io.BytesIO(b"hello"))
            with pytest.raises(exceptions.TusUploadFailed):
                asyncio.run(uploader.upload())
            asyncio.run(uploader.upload())

        self.assertEqual(uploader.offset, 5)

    def test_async_retry_does_not_block_event_loop(self):
        uploader = self.client.async_uploader(
            file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
        )

        async def upload():
            loop = asyncio.get_event_loop()
            other_task_ran = threading.Event()

            def request_offset(headers):
                loop.call_soon_threadsafe(other_task_ran.set)
                self.assertTrue(other_task_ran.wait(5))
                return 5

            uploader._request_offset = request_offset
            await uploader.upload()

        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            resps.patch(URL, exception=aiohttp.ServerDisconnectedError())
            asyncio.run(upload())

    @responses.activate
    def test_offset_of_failed_head_is_ignored(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, status=500, headers={"upload-offset": "5"})

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
        )
        with pytest.raises(exceptions.TusUploadFailed, match="status 500"):
            uploader.upload()

    @responses.activate
    def test_upload_again_uses_retries(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, headers={"upload-offset": "2"})
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
        )
        with pytest.raises(exceptions.TusUploadFailed):
            uploader.upload()
        uploader.upload()

        self.assertEqual(uploader.offset, 5)

    @responses.activate
    def test_async_upload_again_uses_retries(self):
        responses.head(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, headers={"upload-offset": "2"})
        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            resps.patch(URL, exception=aiohttp.ServerDisconnectedError())
            resps.patch(URL, headers={"upload-offset": "5"})

            uploader = self.client.async_uploader(
                file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
            )
            with pytest.raises(exceptions.TusUploadFailed):
                asyncio.run(uploader.upload())
            asyncio.run(uploader.upload())

        self.assertEqual(uploader.offset, 5)

    @responses.activate
    def test_offset_follows_redirects(self):
        responses.head(URL, status=307, headers={"location": URL + "2"})
        responses.head(URL + "2", headers={"upload-offset": "2"})

        uploader = self.client.uploader(file_stream=io.BytesIO(b"hello"), url=URL)

        self.assertEqual(uploader.offset, 2)

    @responses.activate
    def test_invalid_offsets(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "-1"})
        responses.head(URL, headers={"upload-offset": "2, 2"})
        responses.head(URL, headers={"upload-offset": "2"})
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), retries=2, retry_delay=0
        )
        uploader.upload()

        self.assertEqual(responses.calls[-1].request.body, b"llo")

    @responses.activate
    def test_new_upload_after_failure(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, status=410)
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(file_stream=io.BytesIO(b"hello"))
        with pytest.raises(exceptions.TusUploadFailed):
            uploader.upload()
        uploader.url = None
        uploader.upload()

        self.assertEqual(
            [call.request.method for call in responses.calls],
            ["POST", "PATCH", "POST", "PATCH"],
        )

    @responses.activate
    def test_async_retry_builds_headers_on_same_thread(self):
        responses.head(URL, headers={"upload-offset": "5"})
        uploader = self.client.async_uploader(
            file_stream=io.BytesIO(b"hello"), retries=1, retry_delay=0
        )
        threads = []
        get_headers = uploader.get_headers

        def get_headers_with_thread():
            threads.append(threading.current_thread())
            return get_headers()

        uploader.get_headers = get_headers_with_thread
        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            resps.patch(URL, exception=aiohttp.ServerDisconnectedError())
            asyncio.run(uploader.upload())

        self.assertEqual(uploader.offset, 5)
        self.assertEqual(set(threads), {threading.current_thread()})

    @responses.activate
    def test_offset_with_whitespace(self):
        responses.head(URL, headers={"upload-offset": "2 "})
        responses.patch(URL, headers={"upload-offset": "5 "})

        uploader = self.client.uploader(file_stream=io.BytesIO(b"hello"), url=URL)
        uploader.upload()

        self.assertEqual(uploader.offset, 5)

    @responses.activate
    def test_offset_of_unresolved_redirect_is_ignored(self):
        responses.head(URL, status=307, headers={"upload-offset": "5"})

        with pytest.raises(exceptions.TusCommunicationError, match="status 307"):
            self.client.uploader(file_stream=io.BytesIO(b"hello"), url=URL)

    @responses.activate
    def test_stop_at_beyond_end_of_file(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "5"})
        # Ends the test if the uploader does not stop by itself.
        responses.patch(URL, status=500)

        uploader = self.client.uploader(file_stream=io.BytesIO(b"hello"))
        uploader.upload(stop_at=1000)

        self.assertEqual(uploader.offset, 5)

    def test_async_upload_length_deferred(self):
        lengths = []

        def patch(_url, headers, **_kwargs):
            lengths.append(headers.get("upload-length"))
            offset = min(int(headers["upload-offset"]) + 3, 5)
            return CallbackResult(status=204, headers={"upload-offset": str(offset)})

        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": URL})
            # A third request fails, because it is not mocked.
            resps.patch(URL, callback=patch)
            resps.patch(URL, callback=patch)

            uploader = self.client.async_uploader(
                file_stream=io.BytesIO(b"hello"),
                chunk_size=3,
                upload_length_deferred=True,
            )
            asyncio.run(uploader.upload())

        self.assertEqual(lengths, [None, "5"])

    @responses.activate
    def test_deferred_length_is_not_sent_again_after_cut(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, headers={"upload-offset": "2", "upload-length": "5"})
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"),
            upload_length_deferred=True,
            retries=1,
            retry_delay=0,
        )
        uploader.upload()

        patches = [c.request for c in responses.calls if c.request.method == "PATCH"]
        self.assertEqual(
            [(p.headers.get("upload-length"), p.body) for p in patches],
            [("5", b"hello"), (None, b"llo")],
        )

    @responses.activate
    def test_length_zero_of_deferred_upload_is_ignored(self):
        responses.head(
            URL,
            headers={
                "upload-offset": "0",
                "upload-length": "0",
                "upload-defer-length": "1",
            },
        )

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), url=URL, upload_length_deferred=True
        )

        self.assertTrue(uploader.upload_length_deferred)
        self.assertIsNone(uploader.stop_at)

    @responses.activate
    def test_deferred_length_with_partly_stored_last_chunk(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "2"})
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), upload_length_deferred=True
        )
        uploader.upload()

        self.assertEqual(uploader.offset, 5)
        self.assertEqual(responses.calls[-1].request.body, b"llo")

    @responses.activate
    def test_no_progress(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "0"})
        # Ends the test if the uploader does not stop by itself.
        responses.patch(URL, status=500)

        uploader = self.client.uploader(file_stream=io.BytesIO(b"hello"))
        with pytest.raises(exceptions.TusUploadFailed, match="No progress"):
            uploader.upload()

    @responses.activate
    def test_offset_that_goes_back_is_a_failure(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "3"})
        responses.patch(URL, headers={"upload-offset": "0"})
        responses.patch(URL, status=500)

        uploader = self.client.uploader(file_stream=io.BytesIO(b"hello!"), chunk_size=3)
        with pytest.raises(exceptions.TusUploadFailed, match="No progress"):
            uploader.upload()

    @responses.activate
    def test_stop_at_beyond_end_of_file_that_shrank(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "2"})
        stream = io.BytesIO(b"hello")

        uploader = self.client.uploader(file_stream=stream)
        uploader.upload(stop_at=2)
        stream.truncate(2)
        with pytest.raises(exceptions.TusUploadFailed, match="No progress"):
            uploader.upload(stop_at=1000)

    def test_short_reads(self):
        class ShortReads(io.BytesIO):
            def read(self, size=-1):
                return super().read(min(size, 2))

        for deferred in (False, True):
            with responses.RequestsMock() as resps:
                resps.post(SERVER, headers={"location": URL})
                resps.patch(URL, headers={"upload-offset": "3"})
                resps.patch(URL, headers={"upload-offset": "5"})

                uploader = self.client.uploader(
                    file_stream=ShortReads(b"hello"),
                    chunk_size=3,
                    upload_length_deferred=deferred,
                )
                uploader.upload()

                self.assertEqual(
                    [call.request.body for call in resps.calls], [None, b"hel", b"lo"]
                )

    @responses.activate
    def test_stop_at_zero_with_deferred_length(self):
        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, headers={"upload-offset": "5"})

        uploader = self.client.uploader(
            file_stream=io.BytesIO(b"hello"), chunk_size=10, upload_length_deferred=True
        )
        uploader.upload(stop_at=0)

        self.assertEqual(uploader.offset, 5)

    @responses.activate
    def test_subclass_with_old_do_request(self):
        # Like pytransloadit 2.1.0, and like this class before 1.2.0.
        class OldUploader(Uploader):
            def _do_request(self):
                self.request = TusRequest(self)
                try:
                    self.request.perform()
                    if self.request.status_code != 204:
                        raise exceptions.TusUploadFailed("", self.request.status_code)
                except exceptions.TusUploadFailed as error:
                    self._retry_or_cry(error)

        responses.post(SERVER, headers={"location": URL})
        responses.patch(URL, status=204, headers={"upload-offset": "2"})
        responses.patch(URL, body=requests.exceptions.ConnectionError("cut"))
        responses.head(URL, headers={"upload-offset": "3"})
        responses.patch(URL, status=204, headers={"upload-offset": "5"})
        responses.patch(URL, status=204, headers={"upload-offset": "6"})
        # Ends the test if the offset does not advance.
        responses.patch(URL, status=500)

        uploader = OldUploader(
            file_stream=io.BytesIO(b"abcdef"),
            client=self.client,
            chunk_size=2,
            retries=1,
            retry_delay=0,
        )
        uploader.upload()

        self.assertEqual(
            [c.request.body for c in responses.calls if c.request.method == "PATCH"],
            [b"ab", b"cd", b"de", b"f"],
        )

    @responses.activate
    def test_subclass_with_own_request(self):
        class OwnUploader(Uploader):
            def _do_request(self):
                offset = self.offset + 1
                self.request = mock.Mock(
                    spec=["response_headers"],
                    response_headers={"upload-offset": str(offset)},
                )

        responses.post(SERVER, headers={"location": URL})
        uploader = OwnUploader(file_stream=io.BytesIO(b"abc"), client=self.client)
        uploader.upload()
        self.assertEqual(uploader.offset, 3)

        uploader.request = object()
        uploader._advance_offset()
        self.assertEqual(uploader.offset, 3)

    def upload_to_url(self, is_async, headers, **kwargs):
        with responses.RequestsMock() as resps:
            resps.head(URL, headers=headers)
            create = self.client.async_uploader if is_async else self.client.uploader
            uploader = create(file_stream=io.BytesIO(b"hello"), url=URL)
            # Saving the URL again must not change the result.
            uploader.set_url(uploader.url)
            # There is nothing to send, so other requests are not mocked.
            result = uploader.upload(**kwargs)
            if is_async:
                asyncio.run(result)

    def test_url_of_bigger_upload(self):
        for is_async in (False, True):
            for offset in ("5", "7", "9"):
                with self.subTest(is_async=is_async, offset=offset):
                    headers = {"upload-offset": offset, "upload-length": "9"}
                    with pytest.raises(exceptions.TusUploadFailed, match="9 bytes"):
                        self.upload_to_url(is_async, headers)

    def test_url_of_finished_upload(self):
        for is_async in (False, True):
            for headers in (
                {"upload-length": "5"},
                {},
                {"upload-defer-length": "1"},
                {"upload-length": "9", "upload-defer-length": "1"},
                {"upload-length": "invalid"},
            ):
                with self.subTest(is_async=is_async, headers=headers):
                    headers = dict(headers, **{"upload-offset": "5"})
                    self.upload_to_url(is_async, headers)
                    self.upload_to_url(is_async, headers, stop_at=3)

    def test_new_upload_after_url_of_bigger_upload(self):
        # The server may use the URL of the old upload again.
        for new_url in (URL, URL + "2"):
            with self.subTest(new_url=new_url), responses.RequestsMock() as resps:
                resps.head(URL, headers={"upload-offset": "7", "upload-length": "9"})
                resps.post(SERVER, headers={"location": new_url})
                resps.patch(new_url, headers={"upload-offset": "5"})

                uploader = self.client.uploader(file_stream=io.BytesIO(b"hello"), url=URL)
                self.assertEqual(uploader.offset, 7)
                with pytest.raises(exceptions.TusUploadFailed, match="different file"):
                    uploader.upload()
                uploader.url = None
                uploader.upload()
                uploader.upload()

                self.assertEqual(resps.calls[-1].request.body, b"hello")
                self.assertEqual(uploader.offset, 5)

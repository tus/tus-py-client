import asyncio
import io
import os
import tempfile
import threading
import unittest
from unittest import mock

import pytest
import requests
import responses
from aioresponses import aioresponses

from tusclient import client, exceptions
from tusclient.storage import filestorage

SERVER = "http://127.0.0.1/files/"
URL = SERVER + "upload"
NEW_URL = SERVER + "new"


class TerminateTest(unittest.TestCase):
    def setUp(self):
        self.client = client.TusClient(SERVER, headers={"foo": "bar"})
        self.responses = responses.RequestsMock(assert_all_requests_are_fired=False)
        self.responses.start()
        self.addCleanup(self.responses.stop, allow_assert=False)
        self.responses.head(URL, headers={"upload-offset": "2"})

    def make(self, url=URL, **kwargs):
        kwargs.setdefault("file_stream", io.BytesIO(b"hello"))
        return self.client.uploader(url=url, retry_delay=0, **kwargs)

    def run_method(self, method, *args):
        return method(*args)

    def terminate(self, uploader):
        self.responses.calls.reset()
        self.run_method(uploader.terminate)

    def check_new_upload(self, uploader, length="5", size=5):
        """Check that upload() starts at zero, and only uses the new URL."""
        self.responses.calls.reset()
        self.responses.post(SERVER, headers={"location": NEW_URL})
        self.responses.patch(NEW_URL, headers={"upload-offset": str(size)})
        self.run_method(uploader.upload)
        self.assertEqual(
            [(c.request.method, c.request.url) for c in self.responses.calls],
            [("POST", SERVER), ("PATCH", NEW_URL)],
        )
        self.assertEqual(self.responses.calls[1].request.headers["upload-offset"], "0")
        self.assertEqual(
            self.responses.calls[0].request.headers.get("upload-length"), length
        )
        self.assertEqual(len(self.responses.calls[1].request.body), size)
        self.assertEqual(uploader.url, NEW_URL)

    def methods(self):
        return [call.request.method for call in self.responses.calls]

    def storage(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        storage = filestorage.FileStorage(os.path.join(directory.name, "urls"))
        self.addCleanup(storage.close)
        return storage

    def stored(self, storage, **kwargs):
        return self.make(store_url=True, url_storage=storage, **kwargs)

    def test_deleted(self):
        self.responses.delete(URL, status=204)
        uploader = self.make()
        self.terminate(uploader)

        self.assertEqual(self.methods(), ["DELETE"])
        headers = self.responses.calls[0].request.headers
        self.assertEqual(headers["Tus-Resumable"], "1.0.0")
        self.assertEqual(headers["foo"], "bar")
        self.assertEqual(headers["Content-Length"], "0")
        self.assertIsNone(uploader.url)
        self.assertEqual(uploader.offset, 0)
        self.check_new_upload(uploader)

    def test_without_url(self):
        uploader = self.make(url=None, retries=3)
        with pytest.raises(ValueError):
            self.terminate(uploader)
        self.assertEqual(self.methods(), [])

    def test_twice(self):
        self.responses.delete(URL, status=204)
        uploader = self.make()
        self.terminate(uploader)
        with pytest.raises(ValueError):
            self.terminate(uploader)
        self.assertEqual(self.methods(), [])

    def test_already_gone(self):
        for status in (404, 410):
            with self.subTest(status=status):
                self.responses.upsert("HEAD", URL, headers={"upload-offset": "2"})
                storage = self.storage()
                uploader = self.stored(storage)
                key = uploader._get_fingerprint()
                self.responses.upsert("DELETE", URL, status=status)
                self.responses.upsert("HEAD", URL, status=status)
                self.terminate(uploader)

                self.assertEqual(self.methods(), ["DELETE", "HEAD"])
                self.assertIsNone(uploader.url)
                self.assertIsNone(storage.get_item(key))

    def test_not_found_but_upload_exists(self):
        """A server without the extension may not know the DELETE method."""
        self.responses.delete(URL, status=404)
        self.check_failure(404)

    def test_not_found_but_unknown_if_upload_exists(self):
        self.responses.delete(URL, status=404)
        for answer, status in (
            ({"status": 403}, 403),
            ({"status": 500}, 500),
            ({"status": 200}, 200),
            ({"body": requests.exceptions.ConnectionError("cut")}, None),
        ):
            with self.subTest(answer=answer):
                self.responses.upsert("HEAD", URL, headers={"upload-offset": "2"})
                self.check_failure(status, answer)

    def check_failure(self, status, head=None):
        storage = self.storage()
        uploader = self.stored(storage)
        key = uploader._get_fingerprint()
        if head:
            self.responses.upsert("HEAD", URL, **head)
        with pytest.raises(exceptions.TusCommunicationError) as error:
            self.terminate(uploader)

        self.assertEqual(error.value.status_code, status)
        self.assertEqual(uploader.url, URL)
        self.assertEqual(uploader.offset, 2)
        self.assertEqual(storage.get_item(key), URL)

    def test_failure(self):
        for status in (200, 202, 400, 401, 403, 405, 412, 423, 500, 503):
            with self.subTest(status=status):
                self.responses.upsert("DELETE", URL, status=status)
                self.check_failure(status)
                self.assertEqual(self.methods(), ["DELETE"])

    def test_lost_connection(self):
        for error in (
            requests.exceptions.ConnectionError("cut"),
            requests.exceptions.ReadTimeout("timed out"),
        ):
            with self.subTest(error=error):
                self.responses.upsert("DELETE", URL, body=error)
                self.check_failure(None)

    def test_redirect_is_not_followed(self):
        for status in (302, 307, 308):
            with self.subTest(status=status):
                self.responses.upsert(
                    "DELETE", URL, status=status, headers={"location": NEW_URL}
                )
                self.check_failure(status)
                self.assertEqual(self.methods(), ["DELETE"])

    def test_empty_upload_after_lost_answer(self):
        self.responses.upsert("HEAD", URL, headers={"upload-offset": "0"})
        uploader = self.make(file_stream=io.BytesIO())
        self.responses.delete(URL, body=requests.exceptions.ConnectionError("cut"))
        with pytest.raises(exceptions.TusCommunicationError):
            self.terminate(uploader)
        self.responses.upsert("HEAD", URL, status=404)
        with pytest.raises(exceptions.TusUploadFailed):
            self.run_method(uploader.upload)

    def test_upload_after_lost_answer(self):
        """The upload was complete, but it may be deleted now."""
        self.responses.upsert("HEAD", URL, headers={"upload-offset": "5"})
        uploader = self.make()
        self.run_method(uploader.upload)
        self.responses.delete(URL, body=requests.exceptions.ConnectionError("cut"))
        with pytest.raises(exceptions.TusCommunicationError):
            self.terminate(uploader)

        self.run_method(uploader.upload)
        self.assertEqual(uploader.offset, 5)

        with pytest.raises(exceptions.TusCommunicationError):
            self.terminate(uploader)
        self.responses.upsert("HEAD", URL, status=404)
        with pytest.raises(exceptions.TusUploadFailed):
            self.run_method(uploader.upload)

    def test_retries(self):
        self.responses.delete(URL, status=423)
        self.responses.delete(URL, status=500)
        self.responses.delete(URL, status=204)
        self.terminate(self.make(retries=2))
        self.assertEqual(self.methods(), ["DELETE"] * 3)

    def test_retries_are_used_up(self):
        self.responses.delete(URL, status=423)
        uploader = self.make(retries=2)
        with pytest.raises(exceptions.TusCommunicationError):
            self.terminate(uploader)
        self.assertEqual(self.methods(), ["DELETE"] * 3)

    def test_retry_after_lost_answer(self):
        uploader = self.make(retries=1)
        self.responses.delete(URL, body=requests.exceptions.ConnectionError("cut"))
        self.responses.delete(URL, status=404)
        self.responses.upsert("HEAD", URL, status=404)
        self.terminate(uploader)
        self.assertIsNone(uploader.url)

    def test_stored_url(self):
        self.responses.delete(URL, status=204)
        storage = self.storage()
        uploader = self.stored(storage)
        key = uploader._get_fingerprint()
        self.assertEqual(storage.get_item(key), URL)
        self.terminate(uploader)

        self.assertIsNone(storage.get_item(key))
        self.check_new_upload(uploader)
        self.assertEqual(storage.get_item(key), NEW_URL)

    def test_storage_fails(self):
        self.responses.delete(URL, status=204)
        storage = self.storage()
        uploader = self.stored(storage)
        with mock.patch.object(storage, "remove_item", side_effect=OSError):
            with pytest.raises(OSError):
                self.terminate(uploader)
        self.assertEqual(uploader.offset, 0)
        self.check_new_upload(uploader)

    def test_stored_url_of_other_upload_is_kept(self):
        self.responses.delete(URL, status=204)
        storage = self.storage()
        uploader = self.stored(storage)
        key = uploader._get_fingerprint()
        storage.set_item(key, NEW_URL)
        self.terminate(uploader)
        self.assertEqual(storage.get_item(key), NEW_URL)

    def test_stored_url_of_removed_file(self):
        self.responses.delete(URL, status=204)
        storage = self.storage()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "file")
            with open(path, "wb") as stream:
                stream.write(b"hello")
            uploader = self.stored(storage, file_stream=None, file_path=path)
            key = uploader._get_fingerprint()
        self.assertEqual(storage.get_item(key), URL)
        self.terminate(uploader)
        self.assertIsNone(storage.get_item(key))

    def test_after_interrupted_request(self):
        uploader = self.make()
        self.interrupt(uploader)
        self.assertTrue(uploader._offset_unknown)

        self.responses.delete(URL, status=204)
        self.terminate(uploader)
        self.check_new_upload(uploader)

    def interrupt(self, uploader):
        self.responses.patch(URL, body=requests.exceptions.ConnectionError("cut"))
        with pytest.raises(exceptions.TusUploadFailed):
            self.run_method(uploader.upload)

    def test_deferred_length(self):
        self.responses.delete(URL, status=204)
        uploader = self.make(upload_length_deferred=True, chunk_size=20)
        self.responses.patch(URL, headers={"upload-offset": "5"})
        self.run_method(uploader.upload)
        self.assertEqual(uploader.offset, 5)
        self.assertFalse(uploader.upload_length_deferred)
        self.terminate(uploader)
        self.assertTrue(uploader.upload_length_deferred)
        uploader.file_stream.seek(0)
        uploader.file_stream.write(b"hello world")
        self.check_new_upload(uploader, length=None, size=11)

    def test_deferred_length_of_unfinished_upload(self):
        self.responses.delete(URL, status=204)
        uploader = self.make(upload_length_deferred=True)
        self.terminate(uploader)
        self.assertTrue(uploader.upload_length_deferred)

    def test_connection_settings(self):
        self.responses.delete(URL, status=204)
        self.client.client_cert = ("cert", "key")
        uploader = self.make(verify_tls_cert=False, **self.settings)
        self.terminate(uploader)

        sent = self.responses.calls[0].request.req_kwargs
        self.assertEqual(sent["cert"], ("cert", "key"))
        self.assertIs(sent["verify"], False)
        self.assertIs(sent["stream"], False)
        self.assertEqual(sent["timeout"], self.timeout)

    settings = {"timeout": 7}
    timeout = 7


class SessionTest(unittest.TestCase):
    @responses.activate
    def test_session(self):
        responses.head(URL, headers={"upload-offset": "0"})
        responses.delete(URL, status=204)
        session = requests.Session()
        session.headers["from"] = "session"
        uploader = client.TusClient(SERVER).uploader(
            file_stream=io.BytesIO(b"hello"), url=URL, session=session
        )
        with mock.patch.object(session, "request", wraps=session.request) as request:
            uploader.terminate()

        self.assertNotIn("timeout", request.call_args[1])
        self.assertEqual(responses.calls[-1].request.headers["from"], "session")


class AsyncTerminateTest(TerminateTest):
    settings = {}
    timeout = 300

    def make(self, url=URL, **kwargs):
        kwargs.setdefault("file_stream", io.BytesIO(b"hello"))
        return self.client.async_uploader(url=url, retry_delay=0, **kwargs)

    def run_method(self, method, *args):
        return asyncio.run(method(*args))

    def check_new_upload(self, uploader, length="5", size=5):
        with aioresponses() as resps:
            resps.post(SERVER, headers={"location": NEW_URL})
            resps.patch(NEW_URL, headers={"upload-offset": str(size)})
            self.run_method(uploader.upload)
            sent = [
                (method, str(url), calls[0].kwargs["headers"])
                for (method, url), calls in resps.requests.items()
            ]
        self.assertEqual(
            [request[:2] for request in sent], [("POST", SERVER), ("PATCH", NEW_URL)]
        )
        self.assertEqual(sent[0][2].get("upload-length"), length)
        self.assertEqual(uploader.offset, size)
        self.assertEqual(sent[1][2]["upload-offset"], "0")
        self.assertEqual(uploader.url, NEW_URL)

    def interrupt(self, uploader):
        with aioresponses() as resps:
            resps.patch(URL, exception=asyncio.TimeoutError())
            with pytest.raises(exceptions.TusUploadFailed):
                self.run_method(uploader.upload)

    def test_deferred_length(self):
        self.responses.delete(URL, status=204)
        uploader = self.make(upload_length_deferred=True, chunk_size=20)
        with aioresponses() as resps:
            resps.patch(URL, headers={"upload-offset": "5"})
            self.run_method(uploader.upload)
        self.assertEqual(uploader.offset, 5)
        self.assertFalse(uploader.upload_length_deferred)
        self.terminate(uploader)
        self.assertTrue(uploader.upload_length_deferred)
        uploader.file_stream.seek(0)
        uploader.file_stream.write(b"hello world")
        self.check_new_upload(uploader, length=None, size=11)

    def test_does_not_block_the_event_loop(self):
        threads = []

        def answer(request):
            threads.append(threading.current_thread())
            return 204, {}, ""

        self.responses.add_callback("DELETE", URL, callback=answer)
        self.terminate(self.make())
        self.assertIsNot(threads[0], threading.current_thread())

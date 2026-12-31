import io
import socket
import threading
import time
import unittest
from contextlib import contextmanager
from unittest import mock

import pytest
import requests
import responses

from tusclient import client, exceptions

TIMEOUT = 0.5
# More than the system buffers for a connection that is not read.
BIG = 16 * 1024 * 1024


@contextmanager
def server(silent, reads=True, delay=0):
    """
    Serve uploads, but never answer requests with the method `silent`.

    With `reads=False`, the body of a PATCH request is not read either. With
    `delay`, it is read slowly, with a pause after each MB.
    """
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    listener.settimeout(0.05)
    url = "http://127.0.0.1:{}/files/".format(listener.getsockname()[1])
    stopped = threading.Event()

    def handle(connection):
        with connection, connection.makefile("rb") as stream:
            method = stream.readline().split(b" ")[0].decode()
            length = 0
            for line in iter(stream.readline, b"\r\n"):
                if not line:
                    return
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":")[1])
            missing = length
            while missing and reads:
                block = stream.read(min(missing, 2**20))
                if not block:
                    return
                missing -= len(block)
                stopped.wait(delay)
            if method == silent:
                stopped.wait()
                return
            answer = (
                "HTTP/1.1 204 No Content\r\nConnection: close\r\n"
                "Location: {}upload\r\nUpload-Offset: {}\r\n\r\n"
            )
            connection.sendall(answer.format(url, length).encode())

    def accept():
        while not stopped.is_set():
            try:
                connection = listener.accept()[0]
            except socket.timeout:
                continue
            connection.setblocking(True)
            threading.Thread(target=handle, args=(connection,), daemon=True).start()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield url
    finally:
        stopped.set()
        thread.join()
        listener.close()


def upload(server_url, data=b"hello", **kwargs):
    uploader = client.TusClient(server_url).uploader(
        file_stream=io.BytesIO(data), **kwargs
    )
    uploader.upload()
    return uploader


class TimeoutTest(unittest.TestCase):
    def check_silence(self, silent, data=b"hello", reads=True, **kwargs):
        with server(silent, reads) as url:
            if "url" in kwargs:
                kwargs["url"] = url + "upload"
            with pytest.raises(exceptions.TusCommunicationError, match="(?i)timed out"):
                upload(url, data, timeout=TIMEOUT, **kwargs)

    def test_silent_post(self):
        self.check_silence("POST")

    def test_silent_patch(self):
        self.check_silence("PATCH")

    def test_silent_head(self):
        self.check_silence("HEAD", url=True)

    def test_server_that_does_not_read(self):
        self.check_silence("PATCH", data=b"x" * BIG, reads=False)

    def test_slow_upload_may_take_longer_than_timeout(self):
        with server(None, delay=0.1) as url:
            start = time.monotonic()
            uploader = upload(url, b"x" * 2 * BIG, timeout=1.5)

            self.assertEqual(uploader.offset, 2 * BIG)
            self.assertGreater(time.monotonic() - start, 2)

    @responses.activate
    def test_async_offset_request_does_not_wait_forever(self):
        url = "http://127.0.0.1/files/"
        responses.head(url + "upload", headers={"upload-offset": "0"})
        client.TusClient(url).async_uploader(
            file_stream=io.BytesIO(b"hello"), url=url + "upload"
        )

        self.assertEqual(responses.calls[0].request.req_kwargs["timeout"], 300)

    @responses.activate
    def test_timeout_of_session_is_kept(self):
        url = "http://127.0.0.1/files/"
        responses.post(url, headers={"location": url + "upload"})
        responses.patch(url + "upload", headers={"upload-offset": "5"})
        session = requests.Session()
        with mock.patch.object(session, "request", wraps=session.request) as request:
            client.TusClient(url).uploader(
                file_stream=io.BytesIO(b"hello"), session=session
            ).upload()

        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            self.assertNotIn("timeout", call[1])

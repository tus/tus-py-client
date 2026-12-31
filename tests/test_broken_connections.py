import io
import unittest
from unittest import mock

import pytest
import requests
import responses

from tusclient import client, exceptions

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

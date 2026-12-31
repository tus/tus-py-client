### 1.5.0 / 2026-12-31

- Add `terminate()` to `Uploader` and `AsyncUploader`, to delete an upload from a server that supports the termination extension. It only returns if the server confirms that the upload is gone, and removes the URL from the URL storage. To upload the file again, create a new uploader.

### 1.4.0 / 2026-12-31

- Add the `timeout` option to `Uploader`. Without it, a server that accepts the connection but never answers blocks the uploader forever. It limits how long the connection may be silent, not how long an upload takes. With `AsyncUploader`, the request for the offset now stops after 5 minutes of silence.
- Raise `TusUploadFailed` if nothing is left to send, but the server expects a bigger file. This happens if `url` belongs to the upload of a different file. Before, `upload()` returned as if the file was uploaded.

If you upload a file that is still growing to such a `url`, `upload()` now also raises this error when everything written so far is sent.

### 1.3.0 / 2026-12-31

- With `store_url=True`, recognise a file by its path, the time of its last change and the server too, not only by its size and first 64 KB. Before, a different file with the same size and the same start was reported as uploaded, but it was never sent. The same happened if one storage was used for two servers.

After updating, uploads that were not finished start again once. A file that was moved, copied or changed also starts again. To keep the old way, pass `fingerprinter=tusclient.fingerprint.fingerprint.Fingerprint()`. Nothing changes if you use your own fingerprinter.

### 1.2.1 / 2026-12-31

- Fix subclasses of `Uploader` that override the internal `_do_request()`, such as in version 2.1.0 of the Transloadit Python SDK. With 1.2.0, they sent the same chunk again and again.

### 1.2.0 / 2026-12-31

- Add support for uploads whose length is not known in advance (`upload_length_deferred`) by @Deimvis in https://github.com/tus/tus-py-client/pull/96
- Add support for different checksum algorithms by @ferhatelmas in https://github.com/tus/tus-py-client/pull/116
- Add the `session` option, to use your own `requests.Session` in `Uploader`, and keep credentials of the server URL for absolute upload URLs, by @kvz in https://github.com/tus/tus-py-client/pull/120
- Fix resuming after a lost connection, also if `upload()` is called again after a failure, by @kvz in https://github.com/tus/tus-py-client/pull/117
- Fix endless loops, and uploads with a deferred length that could not be finished or were cut off, by @kvz in https://github.com/tus/tus-py-client/pull/119
- Start a new upload if the server no longer has the upload of a stored URL by @pandabear in https://github.com/tus/tus-py-client/pull/105

Errors to be aware of: `AsyncUploader` now raises `TusUploadFailed` or `TusCommunicationError` after a timeout instead of `asyncio.TimeoutError`, as `Uploader` already did. An upload that makes no progress now raises `TusUploadFailed`.

### 1.1.0 / 2024-11-29

- Add support for specifying client certificates for TLS by @quality-leftovers in [#85](https://github.com/tus/tus-py-client/pulls/85)

### 1.0.3 / 2023-12-13

- Add explicit test fixtures to fix tests on Windows by @nhairs in https://github.com/tus/tus-py-client/pull/91
- Remove unneeded `six` dependency (was used for Python 2) by @a-detiste in https://github.com/tus/tus-py-client/pull/90
- Fix calls to `upload_chunk` by @Acconut in https://github.com/tus/tus-py-client/pull/92

### 1.0.2 / 2023-11-30

- Remove unnecessary future install requirement [#81](https://github.com/tus/tus-py-client/pulls/81)
- Expose typing information (PEP 561) [#87](https://github.com/tus/tus-py-client/issues/87)

### 1.0.1 / 2023-06-20

- Fix bug preventing `verify_tls_cert` from being applied to `HEAD` requests (https://github.com/tus/tus-py-client/pull/80)
- Fix bug preventing empty files from being uploaded (https://github.com/tus/tus-py-client/pull/78)

### 1.0.0 / 2022-06-17

- Drop support for Python 2 (https://github.com/tus/tus-py-client/pull/35)
- Add support for asyncIO using AsyncUploader class (https://github.com/tus/tus-py-client/pull/35)
- Use only first block of the file for a finger print (https://github.com/tus/tus-py-client/pull/37)
- Allow all 2XX status code for an upload response (https://github.com/tus/tus-py-client/pull/44)

### 0.2.5 / 2020-06-5

### 0.2.4/ 2019-14-01

- Add support for tus upload-checksum header

### 0.2.3/ 2018-13-03

- Refine connection error handling
- Make long description render correctly on pypi.org
- Set default chunksize to largest possible number

### 0.2.2/ 2018-19-03

- Replace the use of PyCurl with builtin http.client
- Remove unwanted debug printing

### 0.2.1 / 2017-12-02

- Fix installtion and Doc autogeneration issue

### 0.2 / 2017-12-02

- Support for URL storage
- Use uploader without Client [#14](https://github.com/tus/tus-py-client/issues/14)

### 0.1.3 / 2017-11-15

- Fix installation issues, due to missing readme.

### 0.1.2 / 2017-10-27

- Fix PyCurl ssl error [#11](https://github.com/tus/tus-py-client/issues/11)

### 0.1.1 / 2017-10-12

- Support relative upload urls (Thank you @ciklop)
- Unpin requests library version (Thank you @peixian)
- Test against Python 3.6 (Thank you @thedrow)

### 0.1 / 2017-07-10

- Automatically retry a chunk upload on failure.
- Read tus server response content `uploader.request.response_content`.
- More http request details in Tus Exception.

### 0.1a2 / 2016-10-31

- Allow upload-metadata
- Upload files from file stream
- Better request error handling
- Cleaner retrieval of offset after chunk upload

### 0.1a1 / 2016-10-13

- Alpha release

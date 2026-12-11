"""A reply compressed in several zstd frames is read whole (`jobsearch/fetch/polite.py`, `_exchange`).

Found on 2.20.0: a big employer's careers API answered `Content-Encoding: zstd` in frames that ended on a chunk
boundary, and httpx's zstd decoder failed with "cannot use a decompressobj multiple times". The fetcher asks for the
encodings it can read whole (`gzip, deflate`), so a server never picks zstd."""

import httpx
import pytest
import zstandard

from app.jobsearch.fetch.polite import Fetcher

BODY = b'{"jobs": [' + b'{"id": 1}, ' * 50 + b'{"id": 2}]}'


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def _server(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/robots.txt":
        return httpx.Response(404)
    if "zstd" in request.headers.get("accept-encoding", ""):
        half = len(BODY) // 2
        frames = [zstandard.ZstdCompressor().compress(BODY[:half]), zstandard.ZstdCompressor().compress(BODY[half:])]
        return httpx.Response(200, headers={"Content-Encoding": "zstd"}, stream=_Chunks(frames))
    return httpx.Response(200, content=BODY)


@pytest.mark.asyncio
async def test_a_server_that_would_answer_in_zstd_frames_is_not_offered_zstd():
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(_server)), per_host_seconds=0)
    reply = await fetch.get("https://jobs.example/api")
    assert reply.content == BODY

"""A connection that fails in accept (WinError 64 and its kin) must not close the listening socket of a Proactor
server on Windows. Everything is made up and local."""

import asyncio
import sys

import pytest

from app import log_setup

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the Proactor loop is Windows' own")


def _fail_accept_once(loop, exc):
    """Make the loop's first accept answer with `exc`, the later ones the real thing."""
    real = loop._proactor.accept
    calls = []

    def accept(sock):
        calls.append(sock)
        if len(calls) == 1:
            f = loop.create_future()
            f.set_exception(exc)
            return f
        return real(sock)

    loop._proactor.accept = accept


async def _connect_after_failed_accept(exc, guard=True):
    loop = asyncio.get_running_loop()
    if guard:
        log_setup.install_accept_guard()
    loop.set_exception_handler(lambda *_: None)
    _fail_accept_once(loop, exc)
    got = loop.create_future()

    async def handle(reader, writer):
        got.set_result(await reader.readexactly(2))
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"hi")
        # A deadline that matters only when the connection never arrives; 0.25 s raced a loaded run (2.55.1 gate).
        return await asyncio.wait_for(got, 30)
    finally:
        server.close()


def _run(coro):
    loop = asyncio.ProactorEventLoop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _winerror(code):
    return OSError(0, "The specified network name is no longer available", None, code)


@pytest.mark.parametrize("exc", [_winerror(64), _winerror(1236), ConnectionResetError(), ConnectionAbortedError()])
def test_a_failed_accept_of_one_connection_keeps_the_server_listening(exc):
    assert _run(_connect_after_failed_accept(exc)) == b"hi"


def test_a_failed_accept_is_one_warning_without_a_traceback(caplog):
    caplog.set_level("WARNING", logger="app.log_setup")
    _run(_connect_after_failed_accept(_winerror(64)))
    records = [r for r in caplog.records if "accept" in r.getMessage()]
    assert len(records) == 1 and records[0].exc_info is None


@pytest.mark.parametrize("code", [1450, 10055, 121, 995, 5])
def test_any_other_accept_error_keeps_listening_after_a_short_backoff(code, monkeypatch):
    monkeypatch.setattr(log_setup, "_ACCEPT_BACKOFF", (0.01, 0.02))
    assert _run(_connect_after_failed_accept(_winerror(code))) == b"hi"


def test_the_backoff_for_other_errors_is_between_a_fifth_of_a_second_and_a_second():
    assert log_setup._ACCEPT_BACKOFF == (0.2, 1.0)


def test_a_closed_listening_socket_ends_the_accept_loop(caplog):
    async def scenario():
        loop = asyncio.get_running_loop()
        log_setup.install_accept_guard()
        loop.set_exception_handler(lambda *_: None)
        calls = []

        def accept(sock):
            calls.append(sock)
            f = loop.create_future()
            f.set_exception(_winerror(1450))
            sock.close()
            return f

        loop._proactor.accept = accept
        server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        await asyncio.sleep(0.05)
        server.close()
        return len(calls)

    assert _run(scenario()) == 1

"""The guard in conftest.py: on Windows a test may not send signal 0 or a console control signal with os.kill, because
CPython maps them to CTRL_C_EVENT, which reaches every process on the console and ended the nightly check."""

import os
import sys

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="signal 0 is a plain liveness probe off Windows")
def test_os_kill_with_signal_zero_is_refused_on_windows():
    with pytest.raises(AssertionError):
        os.kill(os.getpid(), 0)

"""
Runs milter-health.sh, the Kubernetes probe, against a real postconfirm.
"""

import signal
import socket
import subprocess
from pathlib import Path

from tests.test_shutdown import _free_port, start_postconfirm  # noqa: F401

SCRIPT = Path(__file__).parent.parent / "milter-health.sh"


def _healthy(port: int) -> bool:
    return subprocess.run([str(SCRIPT), str(port), "1"], timeout=15).returncode == 0


def test_passes_when_postconfirm_answers(start_postconfirm):  # noqa: F811
    proc, port = start_postconfirm()

    assert all(_healthy(port) for _ in range(5))
    assert proc.poll() is None


def test_fails_when_postconfirm_is_frozen(start_postconfirm):  # noqa: F811
    proc, port = start_postconfirm()
    proc.send_signal(signal.SIGSTOP)

    try:
        # a plain TCP check would still pass
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        assert not _healthy(port)
    finally:
        proc.send_signal(signal.SIGCONT)

    assert _healthy(port)


def test_fails_when_nothing_listens():
    assert not _healthy(_free_port())

"""Queued traces must survive the process exiting."""

import os
import socket
import subprocess
import sys
import threading
import textwrap
from pathlib import Path

import pytest

SDK = str(Path(__file__).resolve().parents[1])

# Replace the Redis write with a slow append to a file.
PREAMBLE = """
import multiprocessing as mp, sys, time
from llmobs import flush, observe, queue

def slow_write(event):
    time.sleep(0.2)
    with open(sys.argv[1], "a") as f:
        f.write(event.name + "\\n")

queue._write_event = slow_write

@observe(name="call")
def call():
    return "ok"
"""


def run(tmp_path, body, **env):
    out = tmp_path / "written"
    out.touch()
    script = tmp_path / "script.py"
    script.write_text(PREAMBLE + textwrap.dedent(body))
    result = subprocess.run(
        [sys.executable, str(script), str(out)],
        env={**os.environ, "PYTHONPATH": SDK, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return len(out.read_text().split()), result.stderr


def test_script_that_exits_at_once_keeps_its_traces(tmp_path):
    written, _ = run(tmp_path, "for _ in range(5): call()")

    assert written == 5


@pytest.mark.parametrize("method", ["fork", "spawn", "forkserver"])
def test_multiprocessing_child_keeps_its_traces(tmp_path, method):
    if sys.platform == "win32" and method != "spawn":
        pytest.skip("POSIX only")

    written, _ = run(
        tmp_path,
        f"""
        def child():
            queue._write_event = slow_write
            call()
            call()

        if __name__ == "__main__":
            call()
            p = mp.get_context("{method}").Process(target=child)
            p.start()
            p.join()
            assert p.exitcode == 0
        """,
    )

    assert written == 3


def test_flush_waits_for_queued_traces(tmp_path):
    written, _ = run(
        tmp_path,
        """
        call()
        assert flush() is True
        assert open(sys.argv[1]).read().split() == ["call"]
        """,
    )

    assert written == 1


def test_exit_delay_is_bounded(tmp_path):
    written, stderr = run(
        tmp_path,
        "for _ in range(50): call()",
        LLMOBS_FLUSH_TIMEOUT="0.5",
    )

    assert written < 50
    assert "unsent" in stderr


def test_real_redis_client_delivers_from_a_script_that_exits_at_once(tmp_path):
    """Nothing patched: importing or connecting late must not fail at exit."""
    server = socket.create_server(("127.0.0.1", 0))
    received = bytearray()

    def serve():
        conn, _ = server.accept()
        with conn:
            while chunk := conn.recv(65536):
                received.extend(chunk)
                if b"XADD" in chunk:
                    conn.sendall(b"$3\r\n1-0\r\n")
                elif b"HELLO" in chunk:
                    conn.sendall(b"%1\r\n$5\r\nproto\r\n:3\r\n")
                else:  # handshake commands, possibly several at once
                    conn.sendall(b"+OK\r\n" * max(1, chunk.count(b"\r\n*") + 1))

    threading.Thread(target=serve, daemon=True).start()
    script = tmp_path / "script.py"
    script.write_text(
        "from llmobs import observe\n"
        "@observe(name='real-write')\n"
        "def call():\n"
        "    return 'ok'\n"
        "call()\n"
    )

    result = subprocess.run(
        [sys.executable, str(script)],
        env={
            **os.environ,
            "PYTHONPATH": SDK,
            "LLMOBS_REDIS_HOST": "127.0.0.1",
            "LLMOBS_REDIS_PORT": str(server.getsockname()[1]),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    server.close()

    assert "Failed to write" not in result.stderr, result.stderr
    assert b"real-write" in received

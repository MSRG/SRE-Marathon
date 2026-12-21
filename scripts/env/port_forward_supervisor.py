"""Keep one kubectl port-forward running in its own session."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time


def prepare_session() -> None:
    """Close inherited file descriptors and start a new session."""
    for fd in range(3, 64):
        with contextlib.suppress(OSError):
            os.close(fd)
    with contextlib.suppress(OSError):
        os.setsid()


def main(argv: list[str]) -> None:
    pid_file, log_file, namespace, service, local_port, target_port = argv
    prepare_session()
    with open(log_file, "ab", buffering=0) as log:
        while True:
            proc = subprocess.Popen(
                ["kubectl", "port-forward", "-n", namespace, f"svc/{service}", f"{local_port}:{target_port}"],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            with open(pid_file, "w", encoding="utf-8") as handle:
                handle.write(f"{os.getpid()}\n{proc.pid}\n")
            proc.wait()
            log.write(b"reconnecting\n")
            time.sleep(2)


if __name__ == "__main__":
    main(sys.argv[1:])

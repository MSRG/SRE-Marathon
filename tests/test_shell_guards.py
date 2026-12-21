"""Phase 0 shell guards: the cluster lock, port readiness, and kubectl context."""

import os
import socket
import subprocess
import textwrap
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _function(name: str) -> str:
    lines = (ROOT / "scripts/env/port-forward.sh").read_text().splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(f"{name}()"))
    body = []
    for line in lines[start:]:
        body.append(line)
        if line == "}":
            break
    return "\n".join(body)


def test_a_closed_port_is_not_ready_and_an_open_one_is():
    port_open = _function("port_open")
    closed = subprocess.run(["bash", "-c", port_open + "\nport_open 1"], check=False)
    assert closed.returncode != 0

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    threading.Thread(target=listener.accept, daemon=True).start()
    try:
        opened = subprocess.run(["bash", "-c", port_open + f"\nport_open {port}"], check=False)
        assert opened.returncode == 0
    finally:
        listener.close()


def test_forward_supervisor_does_not_inherit_the_cluster_lock(tmp_path: Path):
    lock = tmp_path / "cluster-storm.lock"
    marker = tmp_path / "alive"
    supervisor = ROOT / "scripts/env/port_forward_supervisor.py"
    held = os.open(lock, os.O_RDWR | os.O_CREAT)
    child = subprocess.Popen(
        [
            "python3",
            "-c",
            "import importlib.util, os, sys, time\n"
            "spec = importlib.util.spec_from_file_location('supervisor', sys.argv[1])\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            "module.prepare_session()\n"
            "open(sys.argv[2], 'w').write(str(os.getpid()))\n"
            "time.sleep(30)\n",
            str(supervisor),
            str(marker),
        ],
        pass_fds=(held,),
    )
    os.close(held)
    try:
        for _ in range(40):
            if marker.exists():
                break
            time.sleep(0.05)
        assert marker.exists()
        listing = subprocess.run(["lsof", "-p", str(child.pid)], check=False, capture_output=True, text=True)
        assert str(lock) not in listing.stdout
    finally:
        child.kill()
        child.wait(timeout=5)


def test_sample_run_closes_lock_fds_before_port_forward():
    text = (ROOT / "harness/schedules/sample_run.sh").read_text()
    assert "port-forward.sh start 8>&- 9>&-" in text


def test_up_writes_nothing_when_kind_mirage_is_not_the_context(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    (bin_dir / "kind").write_text("#!/bin/sh\necho mirage\n")
    (bin_dir / "kubectl").write_text(
        textwrap.dedent(
            f"""\
            #!/bin/sh
            echo "kubectl $*" >> "{calls}"
            if [ "$1" = config ] && [ "$2" = get-contexts ]; then
              echo prod
              exit 0
            fi
            if [ "$1" = config ] && [ "$2" = current-context ]; then
              echo prod
              exit 0
            fi
            echo "MUTATION $*" >> "{calls}"
            exit 0
            """
        )
    )
    (bin_dir / "docker").write_text(f"#!/bin/sh\necho docker >> '{calls}'\nexit 0\n")
    for tool in ("kind", "kubectl", "docker"):
        os.chmod(bin_dir / tool, 0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    completed = subprocess.run(
        ["bash", str(ROOT / "scripts/env/up.sh")],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    log = calls.read_text() if calls.exists() else ""
    assert completed.returncode != 0
    assert "kind-mirage" in completed.stderr
    assert "MUTATION" not in log
    assert "apply" not in log
    assert "patch" not in log

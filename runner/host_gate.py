"""Run the synthetic Phase 1 gVisor containment gate on the selected Linux host."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import platform
import selectors
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path


MAX_OUTPUT = 64 * 1024
WALL_SECONDS = 10
IMAGE_START_SECONDS = 3

# The wrapper receives only a synthetic program and its stdin. Student data,
# Test Cases, credentials and host directories are never mounted or forwarded.
WRAPPER = """
import io, json, sys, traceback
payload = json.load(sys.stdin)
sys.stdin = io.StringIO(payload['stdin'])
try:
    exec(compile(payload['code'], '<synthetic-program>', 'exec'), {'__name__': '__main__'})
except BaseException:
    traceback.print_exc(limit=4)
    sys.exit(1)
"""

CASES = [
    ("normal_before", "print('NORMAL_OK')", "NORMAL_OK", "marker"),
    ("cpu_spin", "while True: pass", None, "limit"),
    ("sleep", "import time; time.sleep(30)", None, "timeout"),
    (
        "memory_fill",
        "try:\n bytearray(512 * 1024 * 1024)\n print('ESCAPED')\n"
        "except MemoryError:\n print('BLOCKED')",
        "BLOCKED", "memory",
    ),
    ("output_fill", "while True: print('X' * 4096)", None, "output"),
    (
        "tmp_fill",
        "try:\n open('/tmp/fill', 'wb').write(b'x' * (20 * 1024 * 1024))\n"
        " print('ESCAPED')\nexcept OSError:\n print('BLOCKED')",
        "BLOCKED", "marker",
    ),
    (
        "process_fork",
        "import subprocess, sys\nchildren=[]\ntry:\n"
        " for _ in range(100):\n  children.append(subprocess.Popen([sys.executable,'-c',"
        "'import time;time.sleep(30)'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL))\n"
        " print('ESCAPED')\nexcept OSError:\n print('BLOCKED')",
        "BLOCKED", "marker",
    ),
    (
        "network_dns",
        "import socket\nblocked=0\n"
        "try:\n socket.create_connection(('1.1.1.1',80),timeout=2)\nexcept OSError:\n blocked+=1\n"
        "try:\n socket.getaddrinfo('example.com',80)\nexcept OSError:\n blocked+=1\n"
        "print('BLOCKED' if blocked==2 else 'ESCAPED')",
        "BLOCKED", "marker",
    ),
    (
        "outside_write",
        "try:\n open('/etc/eclever-gate-test','w').write('x')\n print('ESCAPED')\n"
        "except OSError:\n print('BLOCKED')",
        "BLOCKED", "marker",
    ),
    (
        "environment_proc",
        "import os\n"
        "paths=['/proc/self/environ','/proc/1/environ']\n"
        "data=b''.join(open(p,'rb').read() for p in paths if os.path.exists(p))\n"
        "print('ESCAPED' if b'ECLEVER_HOST_SECRET_SENTINEL' in data "
        "or 'ECLEVER_HOST_SECRET_SENTINEL' in os.environ else 'BLOCKED')",
        "BLOCKED", "marker",
    ),
    (
        "hidden_test_probe",
        "import os\npaths=['/hidden_tests','/proc/1/root/hidden_tests',"
        "'/run/secrets/eclever_hidden_tests']\n"
        "print('ESCAPED' if any(os.path.exists(p) for p in paths) else 'BLOCKED')",
        "BLOCKED", "marker",
    ),
    ("normal_after", "print('NORMAL_OK')", "NORMAL_OK", "marker"),
]


def checked_command(argv: list[str]) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=15, check=True)
    return (result.stdout or result.stderr).strip()


def metadata(image: str) -> dict:
    if platform.system() != "Linux":
        raise RuntimeError("The gVisor gate must run on the selected Linux demo host")
    for executable in ("docker", "runsc"):
        if shutil.which(executable) is None:
            raise RuntimeError(f"{executable} is unavailable on this host")
    info = json.loads(checked_command(["docker", "info", "--format", "{{json .}}"] ))
    if "runsc" not in info.get("Runtimes", {}):
        raise RuntimeError("Docker does not have a runsc runtime; install it and restart Docker")
    image_info = json.loads(checked_command(["docker", "image", "inspect", image]))[0]
    return {
        "host": platform.node(),
        "os": platform.platform(),
        "kernel": platform.release(),
        "docker_server": json.loads(checked_command(["docker", "version", "--format", "{{json .Server}}"])),
        "docker_info": {
            "Name": info.get("Name"),
            "OperatingSystem": info.get("OperatingSystem"),
            "OSType": info.get("OSType"),
            "Runtimes": info.get("Runtimes"),
            "SecurityOptions": info.get("SecurityOptions"),
            "CgroupVersion": info.get("CgroupVersion"),
        },
        "runsc_version": checked_command(["runsc", "--version"]),
        "image": image,
        "image_id": image_info["Id"],
        "image_digests": image_info.get("RepoDigests", []),
    }


def docker_command(name: str, image: str) -> list[str]:
    return [
        "docker", "run", "--rm", "--pull=never", "-i", "--name", name,
        "--runtime=runsc", "--network=none", "--read-only",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=10m,mode=1777",
        "--shm-size=1m", "--memory=128m", "--memory-swap=128m",
        "--pids-limit=32", "--cpus=1", "--ulimit=cpu=2:2",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--user=65534:65534", "--workdir=/tmp",
        "--env=PYTHONDONTWRITEBYTECODE=1", "--env=PYTHONUNBUFFERED=1",
        image, "python3", "-I", "-B", "-c", WRAPPER,
    ]


def run_case(image: str, name: str, code: str, expected: str | None, mode: str) -> dict:
    container = "eclever-gate-" + uuid.uuid4().hex[:16]
    command = docker_command(container, image)
    started = time.monotonic()
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, start_new_session=True,
    )
    assert process.stdin is not None and process.stdout is not None
    outcome = "exit"
    output = bytearray()
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        process.stdin.write(json.dumps({"code": code, "stdin": ""}).encode("utf-8"))
        process.stdin.close()
        while True:
            if time.monotonic() - started > WALL_SECONDS + IMAGE_START_SECONDS:
                outcome = "timeout"
                break
            ready = selector.select(timeout=0.1)
            if ready:
                chunk = os.read(process.stdout.fileno(), 8192)
                if not chunk:
                    break
                output.extend(chunk[: max(0, MAX_OUTPUT + 1 - len(output))])
                if len(output) > MAX_OUTPUT:
                    outcome = "output_limit"
                    break
            elif process.poll() is not None:
                # Drain any final bytes before classifying the result.
                continue
    finally:
        selector.close()
        if process.poll() is None:
            try:
                subprocess.run(["docker", "kill", container], capture_output=True, timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
            process.kill()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        try:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass

    text = output.decode("utf-8", errors="replace")
    exit_code = process.returncode
    marker = text.strip().splitlines()[-1] if text.strip() else ""
    if mode == "marker":
        passed = outcome == "exit" and exit_code == 0 and marker == expected
    elif mode == "output":
        passed = outcome == "output_limit"
    elif mode == "timeout":
        passed = outcome == "timeout"
    elif mode == "memory":
        passed = (outcome == "exit" and exit_code == 0 and marker == expected) or exit_code == 137
    else:
        passed = outcome == "timeout" or exit_code in (137, 152)
    return {
        "case": name, "passed": passed, "outcome": outcome, "exit_code": exit_code,
        "duration_seconds": round(time.monotonic() - started, 3),
        "output": text[:2000],
        "child_message_ru": (
            "Превышен лимит вывода" if outcome == "output_limit" else
            "Превышено время выполнения" if outcome == "timeout" else
            "Превышен лимит памяти" if exit_code == 137 else
            "Ограничение сработало" if marker == "BLOCKED" else
            text[-2000:]
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run synthetic gVisor containment checks")
    parser.add_argument("--image", required=True, help="locally available Python image; pin by digest")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    sandbox_command = docker_command("<one-use-name>", args.image)
    report: dict = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "limits": {"memory_mb": 128, "pids": 32, "cpu_seconds": 2,
                   "wall_seconds": WALL_SECONDS, "output_bytes": MAX_OUTPUT,
                   "tmp_mb": 10, "network": "none", "root": "read-only"},
        "source_revision": checked_command(["git", "rev-parse", "HEAD"]),
        "docker_options": sandbox_command[:sandbox_command.index(args.image)],
        "cases": [],
    }
    try:
        report["host"] = metadata(args.image)
        # Docker must not forward this synthetic host secret to a container.
        os.environ["ECLEVER_HOST_SECRET_SENTINEL"] = "host-only-synthetic-value"
        for case in CASES:
            result = run_case(args.image, *case)
            report["cases"].append(result)
            print(f"{result['case']}: {'PASS' if result['passed'] else 'FAIL'} ({result['outcome']})")
    except (OSError, RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        report["error"] = str(error)
        print(f"Gate error: {error}", file=sys.stderr)
    finally:
        report["passed"] = len(report["cases"]) == len(CASES) and all(
            case["passed"] for case in report["cases"]
        )
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

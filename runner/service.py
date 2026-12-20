"""Internal Code Runner: one Python program per one-use gVisor sandbox."""

from __future__ import annotations

import json
import os
import secrets
import selectors
import subprocess
import time
from threading import BoundedSemaphore
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field


app = FastAPI(title="EClever internal Code Runner")
SLOTS = BoundedSemaphore(int(os.environ.get("RUNNER_SLOTS", "2")))
MAX_OUTPUT = 64 * 1024

WRAPPER = """
import io, json, sys, traceback
payload = json.load(sys.stdin)
sys.stdin = io.StringIO(payload['stdin'])
try:
    exec(compile(payload['code'], '<student-code>', 'exec'), {'__name__': '__main__'})
except BaseException:
    traceback.print_exc(limit=4)
    sys.exit(1)
"""


class Program(BaseModel):
    code: str = Field(max_length=65536)
    stdin: str = Field(max_length=65536)


def sandbox_command(name: str, image: str) -> list[str]:
    return [
        "docker", "run", "--rm", "--pull=never", "-i", "--name", name,
        "--runtime=runsc", "--network=none", "--read-only",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=10m,mode=1777", "--shm-size=1m",
        "--memory=128m", "--memory-swap=128m", "--pids-limit=32", "--cpus=1",
        "--ulimit=cpu=2:2", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--user=65534:65534", "--workdir=/tmp",
        "--env=PYTHONDONTWRITEBYTECODE=1", "--env=PYTHONUNBUFFERED=1",
        image, "python3", "-I", "-B", "-c", WRAPPER,
    ]


def run_sandbox(code: str, stdin: str) -> dict:
    image = os.environ.get("RUNNER_IMAGE", "")
    if "@sha256:" not in image:
        raise HTTPException(503, "Runner image must be pinned by digest")
    name = "eclever-check-" + uuid4().hex[:16]
    try:
        process = subprocess.Popen(
            sandbox_command(name, image), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
    except OSError:
        raise HTTPException(503, "Runner unavailable") from None
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    output = {"stdout": bytearray(), "stderr": bytearray()}
    payload = json.dumps({"code": code, "stdin": stdin}).encode("utf-8")
    sent = 0
    os.set_blocking(process.stdin.fileno(), False)
    selector = selectors.DefaultSelector()
    selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    started = time.monotonic()
    reason = "ok"
    try:
        while selector.get_map():
            if time.monotonic() - started > 10:
                reason = "time_limit"
                break
            for key, _ in selector.select(timeout=0.1):
                if key.data == "stdin":
                    try:
                        sent += os.write(key.fileobj.fileno(), payload[sent:sent + 8192])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        reason = "input_error"
                        break
                    if sent == len(payload):
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                    continue
                chunk = os.read(key.fileobj.fileno(), 8192)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                remaining = MAX_OUTPUT + 1 - sum(len(item) for item in output.values())
                output[key.data].extend(chunk[: max(0, remaining)])
                if sum(len(item) for item in output.values()) > MAX_OUTPUT:
                    reason = "output_limit"
                    break
            if reason != "ok":
                break
    finally:
        selector.close()
        if process.poll() is None:
            try:
                subprocess.run(["docker", "kill", name], capture_output=True, timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
            process.kill()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        try:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.returncode == 125:
        raise HTTPException(503, "gVisor sandbox failed to start")
    if reason == "input_error":
        raise HTTPException(503, "gVisor sandbox closed its input early")
    if process.returncode == 137 and reason == "ok":
        reason = "memory_limit"
    return {"stdout": output["stdout"].decode("utf-8", errors="replace")[:MAX_OUTPUT],
            "stderr": output["stderr"].decode("utf-8", errors="replace")[:2000],
            "exit_code": process.returncode, "reason": reason}


@app.post("/execute")
def execute(body: Program, x_runner_token: str | None = Header(default=None)):
    secret = os.environ.get("RUNNER_SERVICE_TOKEN")
    if not secret or not x_runner_token or not secrets.compare_digest(secret, x_runner_token):
        raise HTTPException(403, "Runner access denied")
    if not SLOTS.acquire(blocking=False):
        raise HTTPException(503, "runner_busy")
    try:
        return run_sandbox(body.code, body.stdin)
    finally:
        SLOTS.release()

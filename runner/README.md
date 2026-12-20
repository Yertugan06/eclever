# Internal Code Runner service

On the selected Linux environment, first complete ECL-40's gVisor host gate.
Pull a pinned Python image by digest, then set `RUNNER_IMAGE` to that exact
`python:3.12-slim@sha256:...` reference. Set a random
`RUNNER_SERVICE_TOKEN` shared with the backend and keep both values out of Git.
Start the service on a private localhost port:

```sh
uvicorn runner.service:app --host 127.0.0.1 --port 8765
```

Set the backend's `RUNNER_URL=http://127.0.0.1:8765` and the same token. The
service accepts only code and stdin over its authenticated internal API. It
starts a fresh `runsc` container for each Test Case with no network or host
mounts, a read-only root, 10 MB `/tmp`, 128 MB memory, 32 processes, a 2-second
CPU limit, a 10-second wall limit and 64 KB bounded output. The backend keeps
expected outputs and hidden Test Case visibility outside the runner.

The local CI checks the command configuration and API persistence with a fake
runner. It does not establish isolation; attach the real ECL-40 host report
before marking ECL-41 complete.

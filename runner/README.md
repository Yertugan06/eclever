# ECL-40: gVisor host gate

Run this on Yertugan's selected demo machine in Kazakhstan, using its Linux
environment. Start with a self-managed Docker Engine inside WSL2; use a Linux
VM on the same machine if gVisor cannot work there. This script refuses macOS
and a Docker Engine without the `runsc` runtime. Use synthetic programs only.

1. Install Docker Engine and gVisor `runsc`, then register `runsc` as a Docker
   runtime and restart Docker. Follow the [gVisor installation guide](https://gvisor.dev/docs/user_guide/install/)
   and [Docker quick start](https://gvisor.dev/docs/user_guide/quick_start/docker/).
2. Pull a pinned Python image, for example a `python:3.12-slim@sha256:...`
   reference. Keep its digest in the report. Check `docker info` for `runsc`.
3. Run `python3 runner/host_gate.py --image 'python:3.12-slim@sha256:...' --report gate-report.json`.
4. Review every case in the JSON report and attach it to the ECL-40 PR. Report
   the exact machine, OS, Docker, runsc and image versions and any failure.

The gate creates a fresh `runsc` container per synthetic program. Docker
receives no host mounts or Student data. Each container has no network, a
read-only root, 10 MB `/tmp`, 1 MB shared memory, 128 MB RAM with no extra swap,
at most 32 processes, one CPU, a 2-second CPU ulimit and a 10-second execution
limit (plus 3 seconds for container startup). The operator process caps output
at 64 KB and kills a container at the limit. The report shows the raw outcome
and a Russian child-readable message. A normal program must pass again after
the hostile suite.

The tool prepares evidence; the host gate passes only after all cases run on
the actual selected host and the report is reviewed. A laptop without Docker
and runsc provides no containment evidence. If both WSL2 and the Linux VM fail,
ECL-41 remains blocked until the security and performance gate is resolved.

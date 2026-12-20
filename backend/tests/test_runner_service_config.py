from runner.service import sandbox_command

from eclever import runner_client


def test_runner_uses_one_use_gvisor_with_decided_limits():
    command = sandbox_command("synthetic", "python@sha256:example")
    for flag in ("--rm", "--runtime=runsc", "--network=none", "--read-only",
                 "--memory=128m", "--memory-swap=128m", "--pids-limit=32",
                 "--ulimit=cpu=2:2", "--cap-drop=ALL", "--pull=never"):
        assert flag in command
    assert not any(item.startswith("--mount") or item.startswith("--volume") for item in command)


def test_runner_client_sends_no_expected_output_or_identity(monkeypatch):
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"stdout": "ok\n", "stderr": "", "exit_code": 0, "reason": "ok"}

    class FakeClient:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, json, headers):
            seen.update({"url": url, "json": json, "headers": headers})
            return FakeResponse()

    monkeypatch.setenv("RUNNER_URL", "http://127.0.0.1:8765")
    monkeypatch.setenv("RUNNER_SERVICE_TOKEN", "synthetic-only")
    monkeypatch.setattr(runner_client.httpx, "Client", FakeClient)
    result = runner_client.run_program("print(input())", "hello\n", 10)
    assert result.stdout == "ok\n"
    assert seen["json"] == {"code": "print(input())", "stdin": "hello\n"}

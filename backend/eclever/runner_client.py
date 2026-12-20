"""Internal HTTP adapter for the separate gVisor Code Runner service."""

from __future__ import annotations

from dataclasses import dataclass
import os
import time

import httpx


class RunnerBusy(Exception):
    pass


class RunnerUnavailable(Exception):
    pass


@dataclass(frozen=True)
class ProgramResult:
    stdout: str
    stderr: str
    exit_code: int | None
    reason: str


def run_program(code: str, stdin: str, timeout_seconds: float) -> ProgramResult:
    endpoint = os.environ.get("RUNNER_URL")
    token = os.environ.get("RUNNER_SERVICE_TOKEN")
    if not endpoint or not token:
        raise RunnerUnavailable("Runner service is not configured")
    try:
        with httpx.Client(timeout=timeout_seconds) as client:
            response = client.post(
                endpoint.rstrip("/") + "/execute",
                json={"code": code, "stdin": stdin},
                headers={"X-Runner-Token": token},
            )
    except httpx.TimeoutException:
        return ProgramResult("", "", None, "time_limit")
    except httpx.HTTPError as error:
        raise RunnerUnavailable("Runner service request failed") from error
    if response.status_code == 503:
        if response.json().get("detail") == "runner_busy":
            raise RunnerBusy()
        raise RunnerUnavailable("Runner service is unavailable")
    if response.status_code != 200:
        raise RunnerUnavailable("Runner service rejected the request")
    payload = response.json()
    return ProgramResult(
        stdout=payload["stdout"], stderr=payload["stderr"],
        exit_code=payload["exit_code"], reason=payload["reason"],
    )


def explain_error(stderr: str, reason: str) -> str:
    if reason == "time_limit":
        return "Программа выполнялась слишком долго. Проверь цикл или ожидание ввода."
    if reason == "memory_limit":
        return "Программа использовала слишком много памяти."
    if reason == "output_limit":
        return "Программа вывела слишком много текста."
    for name, message in (
        ("IndentationError", "Проверь отступы в коде."),
        ("SyntaxError", "Проверь скобки, кавычки и знаки в строке с ошибкой."),
        ("NameError", "Проверь имя переменной: оно должно совпадать с объявленным."),
        ("TypeError", "Проверь типы значений в выражении."),
        ("ZeroDivisionError", "Нельзя делить на ноль."),
    ):
        if name in stderr:
            return message
    return "Сравни вывод и проверь код ещё раз." if stderr else "Сравни фактический и ожидаемый вывод."


def evaluate_cases(code: str, cases: list[dict]) -> list[dict]:
    deadline = time.monotonic() + 10
    outcomes = []
    for case in cases:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result = ProgramResult("", "", None, "time_limit")
        else:
            result = run_program(code, case["stdin"], max(0.1, remaining))
        passed = result.reason == "ok" and result.exit_code == 0 and result.stdout == case["expected_output"]
        outcomes.append({"case_no": case["case_no"], "visible": case["visible"],
                         "stdin": case["stdin"], "expected_output": case["expected_output"],
                         "actual_output": result.stdout[:65536], "passed": passed,
                         "error_text": result.stderr[:2000],
                         "explanation_ru": explain_error(result.stderr, result.reason),
                         "reason": result.reason})
    return outcomes

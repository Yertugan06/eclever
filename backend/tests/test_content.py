import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from eclever.content import ContentError, manifest_digest, validate_manifest


FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "phase1-starter.json"


@pytest.fixture
def starter():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_starter_is_complete_and_reference_passes(starter):
    validate_manifest(starter)
    exercise = starter["sections"][0]["skills"][0]["exercises"][1]
    for case in exercise["test_cases"]:
        completed = subprocess.run(
            [sys.executable, "-I", "-c", exercise["reference_solution"]],
            input=case["stdin"], capture_output=True, text=True, timeout=2, check=True,
        )
        assert completed.stdout == case["expected_output"]


@pytest.mark.parametrize("change", [
    lambda m: m["sections"][0]["skills"][0]["exercises"][1].pop("test_cases"),
    lambda m: m["sections"][0]["skills"][0].update(prerequisites=["missing-skill"]),
    lambda m: m["sections"][0]["skills"][0].update(prerequisites=["print-text"]),
    lambda m: m["sections"][0]["skills"][0].pop("worked_example"),
    lambda m: m["sections"][0]["skills"][0]["exercises"][0].pop("fallback_hint_ru"),
    lambda m: m["sections"][0]["skills"][0]["exercises"][1].update(kind="predict"),
])
def test_incomplete_or_invalid_content_is_rejected(starter, change):
    change(starter)
    with pytest.raises(ContentError):
        validate_manifest(starter)


def test_digest_ignores_json_key_order(starter):
    reordered = json.loads(json.dumps(starter, sort_keys=True))
    assert manifest_digest(starter) == manifest_digest(reordered)

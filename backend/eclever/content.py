"""Validation for versioned course content before a publication transaction."""

from __future__ import annotations

import hashlib
import json
from typing import Any


class ContentError(ValueError):
    """An authored manifest is not safe to publish."""


KINDS = {"predict", "write", "fix", "modify"}


def _object(value: Any, place: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContentError(f"{place} must be an object")
    return value


def _list(value: Any, place: str) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise ContentError(f"{place} must be a nonempty array")
    return value


def _text(value: Any, place: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContentError(f"{place} must be nonempty text")
    return value


def _key(value: Any, place: str) -> str:
    key = _text(value, place)
    if not all(c.isascii() and (c.islower() or c.isdigit() or c == "-") for c in key):
        raise ContentError(f"{place} must use lowercase ASCII letters, digits and hyphens")
    if key.startswith("-") or key.endswith("-"):
        raise ContentError(f"{place} cannot start or end with a hyphen")
    return key


def validate_manifest(value: Any) -> dict[str, Any]:
    """Check references, required teaching material and checker data.

    A small reviewed starter is allowed here. The later production-size gate is
    separate from this Phase 1 publication path.
    """
    manifest = _object(value, "manifest")
    _key(manifest.get("manifest_version"), "manifest_version")
    sections = _list(manifest.get("sections"), "sections")
    section_keys: set[str] = set()
    skill_keys: set[str] = set()
    exercise_keys: set[str] = set()
    prerequisites: dict[str, set[str]] = {}
    seen_predict = False
    seen_code = False
    seen_root_skill = False

    for section in sections:
        section = _object(section, "section")
        section_key = _key(section.get("key"), "section.key")
        if section_key in section_keys:
            raise ContentError(f"duplicate section: {section_key}")
        section_keys.add(section_key)
        _text(section.get("title_ru"), f"section {section_key}.title_ru")
        for skill in _list(section.get("skills"), f"section {section_key}.skills"):
            skill = _object(skill, "skill")
            skill_key = _key(skill.get("key"), "skill.key")
            if skill_key in skill_keys:
                raise ContentError(f"duplicate skill: {skill_key}")
            skill_keys.add(skill_key)
            _text(skill.get("title_ru"), f"skill {skill_key}.title_ru")
            refs = skill.get("prerequisites")
            if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
                raise ContentError(f"skill {skill_key}.prerequisites must be an array of keys")
            if len(refs) != len(set(refs)):
                raise ContentError(f"skill {skill_key} repeats a prerequisite")
            prerequisites[skill_key] = set(refs)
            seen_root_skill |= not refs
            example = _object(skill.get("worked_example"), f"skill {skill_key}.worked_example")
            _text(example.get("code"), f"skill {skill_key}.worked_example.code")
            steps = _list(example.get("steps_ru"), f"skill {skill_key}.worked_example.steps_ru")
            for step in steps:
                _text(step, f"skill {skill_key}.worked_example.step")

            for exercise in _list(skill.get("exercises"), f"skill {skill_key}.exercises"):
                exercise = _object(exercise, "exercise")
                exercise_key = _key(exercise.get("key"), "exercise.key")
                if exercise_key in exercise_keys:
                    raise ContentError(f"duplicate exercise: {exercise_key}")
                exercise_keys.add(exercise_key)
                kind = exercise.get("kind")
                if kind not in KINDS:
                    raise ContentError(f"exercise {exercise_key}.kind is invalid")
                if type(exercise.get("difficulty")) is not int or exercise["difficulty"] not in (1, 2, 3):
                    raise ContentError(f"exercise {exercise_key}.difficulty must be 1, 2 or 3")
                _text(exercise.get("prompt_ru"), f"exercise {exercise_key}.prompt_ru")
                _text(exercise.get("fallback_hint_ru"), f"exercise {exercise_key}.fallback_hint_ru")
                if kind == "predict":
                    seen_predict = True
                    _text(exercise.get("starter_code"), f"exercise {exercise_key}.starter_code")
                    if not isinstance(exercise.get("expected_output"), str):
                        raise ContentError(f"exercise {exercise_key}.expected_output must be text")
                else:
                    seen_code = True
                    if not isinstance(exercise.get("starter_code"), str):
                        raise ContentError(f"exercise {exercise_key}.starter_code must be text")
                    _text(exercise.get("reference_solution"), f"exercise {exercise_key}.reference_solution")
                    tests = _list(exercise.get("test_cases"), f"exercise {exercise_key}.test_cases")
                    visible = False
                    hidden = False
                    for case in tests:
                        case = _object(case, "test case")
                        if not isinstance(case.get("stdin"), str) or not isinstance(case.get("expected_output"), str):
                            raise ContentError(f"exercise {exercise_key} test input/output must be text")
                        if type(case.get("visible")) is not bool:
                            raise ContentError(f"exercise {exercise_key} test visibility must be boolean")
                        visible |= case["visible"]
                        hidden |= not case["visible"]
                    if not (visible and hidden):
                        raise ContentError(f"exercise {exercise_key} requires visible and hidden tests")

    if not seen_root_skill or not seen_predict or not seen_code:
        raise ContentError("starter needs a prerequisite-free Skill, Predict and code Exercise")
    for skill_key, refs in prerequisites.items():
        if not refs <= skill_keys:
            raise ContentError(f"skill {skill_key} has an unknown prerequisite")
        if skill_key in refs:
            raise ContentError(f"skill {skill_key} depends on itself")

    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise ContentError("Skill Graph contains a cycle")
        if key in visited:
            return
        visiting.add(key)
        for ref in prerequisites[key]:
            visit(ref)
        visiting.remove(key)
        visited.add(key)

    for key in skill_keys:
        visit(key)
    return manifest


def canonical_json(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def manifest_digest(manifest: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(manifest).encode("utf-8")).hexdigest()

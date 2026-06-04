#!/usr/bin/env python3
"""Offline schema snapshot smoke for MyShell Studio project/list/run payloads.

The check is intentionally dependency-free and fixture-backed. It does not
start the backend, read cookies, call MyShell, or touch any live service.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "studio-schema-snapshot" / "snapshots.json"
DEFAULT_REPORT = REPO_ROOT / "reports" / "studio-schema-snapshot.json"


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_isoish(value: Any) -> bool:
    if not _is_non_empty_string(value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _require(mapping: dict[str, Any], path: str, errors: list[str], predicate=_is_non_empty_string) -> Any:
    current: Any = mapping
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            errors.append(f"missing {path}")
            return None
        current = current[part]
    if not predicate(current):
        errors.append(f"invalid {path}")
    return current


def _require_list(mapping: dict[str, Any], path: str, errors: list[str]) -> list[Any]:
    value = _require(mapping, path, errors, predicate=lambda item: isinstance(item, list))
    return value if isinstance(value, list) else []


def _require_dict(mapping: dict[str, Any], path: str, errors: list[str]) -> dict[str, Any]:
    value = _require(mapping, path, errors, predicate=lambda item: isinstance(item, dict))
    return value if isinstance(value, dict) else {}


def validate_project(project: dict[str, Any], prefix: str = "project") -> list[str]:
    errors: list[str] = []
    required_strings = (
        "projectId",
        "title",
        "prompt",
        "mode",
        "status",
        "createdAt",
        "updatedAt",
    )
    for key in required_strings:
        _require(project, key, errors, _is_isoish if key.endswith("At") else _is_non_empty_string)

    segments = _require_list(project, "segments", errors)
    jobs = _require_list(project, "jobs", errors)
    _require_dict(project, "graph", errors)

    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            errors.append(f"segments[{index}] is not an object")
            continue
        for key in ("id", "type", "prompt", "status", "authStatus", "createdAt", "updatedAt"):
            _require(segment, key, errors, _is_isoish if key.endswith("At") else _is_non_empty_string)
        _require_dict(segment, "evidence", errors)

    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            errors.append(f"jobs[{index}] is not an object")
            continue
        for key in ("jobId", "projectId", "segmentId", "pageId", "agentId", "status", "prompt", "createdAt", "updatedAt"):
            _require(job, key, errors, _is_isoish if key.endswith("At") else _is_non_empty_string)
        _require_dict(job, "evidence", errors)

    return [f"{prefix}.{error}" for error in errors]


def validate_project_create(payload: dict[str, Any]) -> list[str]:
    return validate_project(payload, "create")


def validate_project_list(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    projects = _require_list(payload, "projects", errors)
    count = payload.get("count")
    if not isinstance(count, int) or count != len(projects):
        errors.append("count must match projects length")
    for index, project in enumerate(projects):
        if not isinstance(project, dict):
            errors.append(f"projects[{index}] is not an object")
            continue
        errors.extend(validate_project(project, f"list.projects[{index}]"))
    return errors


def _events_by_name(payload: dict[str, Any], errors: list[str]) -> dict[str, dict[str, Any]]:
    raw_events = _require_list(payload, "events", errors)
    events: dict[str, dict[str, Any]] = {}
    for index, event in enumerate(raw_events):
        if not isinstance(event, dict):
            errors.append(f"events[{index}] is not an object")
            continue
        name = event.get("event")
        data = event.get("data")
        if not _is_non_empty_string(name):
            errors.append(f"events[{index}] missing event")
            continue
        if not isinstance(data, dict):
            errors.append(f"events[{index}] missing data object")
            continue
        events[name] = data
    return events


def validate_run_stream(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    events = _events_by_name(payload, errors)
    for name in ("meta", "route", "execution_request", "project", "done"):
        if name not in events:
            errors.append(f"missing event {name}")

    meta = events.get("meta", {})
    for key in ("projectId", "segmentId", "jobId"):
        _require(meta, key, errors)

    route = events.get("route", {})
    for key in ("executor", "api", "agentId", "action", "navigationPath"):
        _require(route, key, errors)
    _require_list(route, "routeParams", errors)
    _require_list(route, "missingRouteParams", errors)
    bot = _require_dict(route, "bot", errors)
    for key in ("slug", "name", "type"):
        _require(bot, key, errors)

    execution = events.get("execution_request", {})
    for key in ("executor", "api", "agentId", "navigationPath", "jobId", "segmentId", "botSlug", "prompt", "action"):
        _require(execution, key, errors)
    _require_dict(execution, "page", errors)
    _require_list(execution, "routeParams", errors)
    _require_list(execution, "missingRouteParams", errors)
    evidence = _require_dict(execution, "evidence", errors)
    if evidence.get("accepted") is not False and evidence.get("accepted") is not True:
        errors.append("execution_request.evidence.accepted must be boolean")

    project_wrapper = events.get("project", {})
    project = _require_dict(project_wrapper, "project", errors)
    if project:
        errors.extend(validate_project(project, "run.project"))

    done = events.get("done", {})
    for key in ("status", "projectId", "segmentId", "jobId"):
        _require(done, key, errors)

    return errors


VALIDATORS = {
    "project.create": validate_project_create,
    "project.list": validate_project_list,
    "studio.run": validate_run_stream,
}


def run_smoke(fixture_path: Path) -> dict[str, Any]:
    if not fixture_path.is_absolute():
        fixture_path = REPO_ROOT / fixture_path
    fixture_path = fixture_path.resolve()
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    snapshots = payload.get("snapshots")
    if not isinstance(snapshots, list):
        raise SystemExit(f"{fixture_path} must contain a snapshots array")

    cases: list[dict[str, Any]] = []
    unexpected_failures = 0
    unexpected_passes = 0
    expected_failures = 0

    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            unexpected_failures += 1
            cases.append({"name": "<invalid>", "status": "fail", "errors": ["snapshot is not an object"]})
            continue
        name = str(snapshot.get("name") or "<unnamed>")
        kind = str(snapshot.get("kind") or "")
        expect = str(snapshot.get("expect") or "pass")
        validator = VALIDATORS.get(kind)
        errors = [f"unknown kind {kind}"] if validator is None else validator(snapshot.get("payload") or {})
        passed_schema = not errors
        if expect == "fail" and errors:
            status = "expected_failure"
            expected_failures += 1
        elif expect == "fail" and not errors:
            status = "unexpected_pass"
            unexpected_passes += 1
        elif errors:
            status = "fail"
            unexpected_failures += 1
        else:
            status = "pass"
        cases.append(
            {
                "name": name,
                "kind": kind,
                "expect": expect,
                "status": status,
                "errors": errors,
                "checkedPaths": snapshot.get("checkedPaths", []),
                "passedSchema": passed_schema,
            }
        )

    return {
        "schemaSmoke": "myshell-studio-orchestrator",
        "checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "fixture": fixture_path.relative_to(REPO_ROOT).as_posix(),
        "summary": {
            "total": len(cases),
            "passed": sum(1 for case in cases if case["status"] == "pass"),
            "expectedFailures": expected_failures,
            "unexpectedFailures": unexpected_failures,
            "unexpectedPasses": unexpected_passes,
            "ok": unexpected_failures == 0 and unexpected_passes == 0,
        },
        "cases": cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate offline Studio schema snapshot fixtures.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--json", type=Path, default=DEFAULT_REPORT)
    args = parser.parse_args()

    report = run_smoke(args.fixture)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = report["summary"]
    print(
        "Studio schema snapshot smoke: "
        f"{summary['total']} fixtures checked, "
        f"{summary['unexpectedFailures']} unexpected failures, "
        f"{summary['unexpectedPasses']} unexpected passes"
    )
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

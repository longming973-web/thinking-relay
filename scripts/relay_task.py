from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


STATES = {
    "received", "routing", "planning-ready", "planning-sent", "manual-planning",
    "plan-received", "executing", "review-ready", "review-sent", "manual-review",
    "revising", "passed", "stopped", "failed",
}

TRANSITIONS = {
    "received": {"routing", "stopped", "failed"},
    "routing": {"planning-ready", "stopped", "failed"},
    "planning-ready": {"planning-sent", "manual-planning", "stopped", "failed"},
    "planning-sent": {
        "planning-sent", "manual-planning", "plan-received", "stopped", "failed"
    },
    "manual-planning": {"plan-received", "stopped", "failed"},
    "plan-received": {"executing", "stopped", "failed"},
    "executing": {"review-ready", "stopped", "failed"},
    "review-ready": {"review-sent", "manual-review", "stopped", "failed"},
    "review-sent": {
        "review-sent", "manual-review", "revising", "passed", "stopped", "failed"
    },
    "manual-review": {"revising", "passed", "stopped", "failed"},
    "revising": {"executing", "review-ready", "stopped", "failed"},
    "passed": set(),
    "stopped": set(),
    "failed": set(),
}

TEMPLATE_OUTPUTS = {
    "planning-request.md": "01-规划请求.md",
    "execution-record.md": "03-执行记录.md",
    "review-request.md": "04-复核请求.md",
}

COUNTERS = {
    "planning-sent": "planning_attempts",
    "review-sent": "review_attempts",
    "revising": "revision_count",
}

MAX_ATTEMPTS = 2


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            delete=False,
            dir=path.parent,
            encoding="utf-8",
            newline="\n",
            suffix=".tmp",
        ) as temporary:
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary_path = Path(temporary.name)
        temporary_path.replace(path)
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise


def _write_state(task_dir: Path, state: dict[str, Any]) -> None:
    content = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(task_dir / "state.json", content)


def _render_template(template: str, values: dict[str, str]) -> str:
    rendered = template
    for marker, value in values.items():
        rendered = rendered.replace("{{" + marker + "}}", value)
    return rendered


def _new_task_id(output_root: Path) -> str:
    stem = datetime.now(timezone.utc).strftime("relay-%Y%m%dT%H%M%S%fZ")
    task_id = stem
    suffix = 1
    while (output_root / task_id).exists():
        task_id = f"{stem}-{suffix}"
        suffix += 1
    return task_id


def create_task(
    project_root: Path,
    goal: str,
    acceptance: list[str],
    template_root: Path,
    output_root: Path | None = None,
) -> Path:
    project_root = Path(project_root).resolve()
    template_root = Path(template_root).resolve()
    if not project_root.is_dir():
        raise ValueError(f"Project root is not a directory: {project_root}")
    if not goal.strip():
        raise ValueError("Goal must not be empty")
    if not acceptance or any(not item.strip() for item in acceptance):
        raise ValueError("At least one non-empty acceptance item is required")

    destination = (
        Path(output_root).resolve()
        if output_root is not None
        else project_root / ".thinking-relay"
    )
    destination.mkdir(parents=True, exist_ok=True)
    task_id = _new_task_id(destination)
    task_dir = destination / task_id
    task_dir.mkdir()

    created_at = _now()
    state: dict[str, Any] = {
        "schema_version": 1,
        "task_id": task_id,
        "created_at": created_at,
        "updated_at": created_at,
        "project_root": str(project_root),
        "status": "received",
        "route": "relay",
        "handoff_mode": "automatic",
        "planning_attempts": 0,
        "review_attempts": 0,
        "revision_count": 0,
        "approved_files": [],
        "last_error": "",
    }
    values = {
        "TASK_ID": task_id,
        "GOAL": goal,
        "ACCEPTANCE": "\n".join(f"- {item}" for item in acceptance),
        "PROJECT_SUMMARY": str(project_root),
    }

    try:
        for template_name, output_name in TEMPLATE_OUTPUTS.items():
            template_path = template_root / template_name
            template = template_path.read_text(encoding="utf-8")
            _atomic_write_text(task_dir / output_name, _render_template(template, values))
        _atomic_write_text(task_dir / "02-规划结果.md", "")
        _atomic_write_text(task_dir / "05-复核结果.md", "")
        _write_state(task_dir, state)
    except Exception:
        for child in task_dir.iterdir():
            child.unlink()
        task_dir.rmdir()
        raise

    return task_dir.resolve()


def load_state(task_dir: Path) -> dict:
    task_dir = Path(task_dir).resolve()
    state = json.loads((task_dir / "state.json").read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("state.json must contain a JSON object")
    status = state.get("status")
    if status not in STATES:
        raise ValueError(f"Unknown state in state.json: {status}")
    return state


def transition_task(task_dir: Path, target: str, error: str = "") -> dict:
    task_dir = Path(task_dir).resolve()
    if target not in STATES:
        raise ValueError(f"Unknown state: {target}")

    current_state = load_state(task_dir)
    current = current_state["status"]
    if target not in TRANSITIONS[current]:
        raise ValueError(f"Illegal transition: {current} -> {target}")

    next_state = dict(current_state)
    counter_name = COUNTERS.get(target)
    if counter_name is not None:
        next_value = int(next_state[counter_name]) + 1
        if next_value > MAX_ATTEMPTS:
            raise ValueError(f"{counter_name} cannot exceed {MAX_ATTEMPTS}")
        next_state[counter_name] = next_value

    next_state["status"] = target
    next_state["last_error"] = error
    next_state["updated_at"] = _now()
    _write_state(task_dir, next_state)
    return next_state


def _normalize_relative_path(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Approved file must be a non-empty relative path")

    candidate = value.strip().replace("\\", "/")
    if candidate.startswith("/") or re.match(r"^[A-Za-z]:", candidate):
        raise ValueError(f"Approved file must be a relative path: {value}")

    parts: list[str] = []
    for part in candidate.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not parts:
                raise ValueError(f"Approved file must be a relative path inside project root: {value}")
            parts.pop()
            continue
        parts.append(part)

    if not parts:
        raise ValueError("Approved file must be a non-empty relative path")
    return "/".join(parts)


def approve_files(task_dir: Path, files: list[str]) -> dict:
    task_dir = Path(task_dir).resolve()
    state = load_state(task_dir)
    approved = state.get("approved_files", [])
    if not isinstance(approved, list):
        raise ValueError("approved_files must be a list")

    next_state = dict(state)
    normalized = [_normalize_relative_path(path) for path in [*approved, *files]]
    next_state["approved_files"] = sorted(set(normalized))
    next_state["updated_at"] = _now()
    _write_state(task_dir, next_state)
    return next_state


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage recoverable thinking relay tasks.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create")
    create.add_argument("--project-root", type=Path, required=True)
    create.add_argument("--goal", required=True)
    create.add_argument("--acceptance", action="append", required=True)
    create.add_argument("--template-root", type=Path)
    create.add_argument("--output-root", type=Path)

    transition = subparsers.add_parser("transition")
    transition.add_argument("--task-dir", type=Path, required=True)
    transition.add_argument("--to", choices=sorted(STATES), required=True)
    transition.add_argument("--error", default="")

    approve = subparsers.add_parser("approve-files")
    approve.add_argument("--task-dir", type=Path, required=True)
    approve.add_argument("--file", action="append", required=True)

    resume = subparsers.add_parser("resume")
    resume.add_argument("--task-dir", type=Path, required=True)
    return parser


def _success(task_dir: Path, state: dict) -> dict[str, Any]:
    return {
        "ok": True,
        "task_dir": str(Path(task_dir).resolve()),
        "status": state["status"],
        "state": state,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)

    try:
        if args.command == "create":
            template_root = args.template_root or Path(__file__).resolve().parents[1] / "assets" / "templates"
            task_dir = create_task(
                args.project_root,
                args.goal,
                args.acceptance,
                template_root,
                args.output_root,
            )
            state = load_state(task_dir)
        elif args.command == "transition":
            task_dir = args.task_dir
            state = transition_task(task_dir, args.to, args.error)
        elif args.command == "approve-files":
            task_dir = args.task_dir
            state = approve_files(task_dir, args.file)
        else:
            task_dir = args.task_dir
            state = load_state(task_dir)
    except Exception as exc:
        error_payload = {"ok": False, "error": str(exc)}
        print(json.dumps(error_payload, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 1

    print(json.dumps(_success(task_dir, state), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

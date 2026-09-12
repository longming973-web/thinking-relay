from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import TypedDict

from relay_task import STATES


DESTINATION = "https://chatgpt.com/"
VALIDATION_STAGES = {"planning-ready", "review-ready", "final"}
STAGE_STATUS = {
    "planning-ready": "planning-ready",
    "review-ready": "review-ready",
    "final": "passed",
}
STAGE_FILES = {
    "planning-ready": ("01-规划请求.md",),
    "review-ready": ("03-执行记录.md", "04-复核请求.md"),
    "final": ("05-复核结果.md",),
}
EXECUTION_HEADINGS = ("修改文件", "执行测试", "测试结果", "未解决问题")
PLACEHOLDERS = {"", "-", "*", "[]", "无内容", "待填写", "todo", "tbd", "n/a"}


class Finding(TypedDict):
    kind: str
    line: int
    masked_sample: str


ASSIGNMENT_RE = re.compile(
    r"(?i)\b(?P<name>[a-z0-9_-]*(?:api[_-]?key|access[_-]?token|auth[_-]?token|"
    r"secret[_-]?key|password|passwd|pwd|token)[a-z0-9_-]*)"
    r"\s*[:=]\s*(?:(?P<quote>[\"'])(?P<quoted>[^\r\n]*?)(?P=quote)|"
    r"(?P<bare>[^\s\"'`,;]+))"
)
BEARER_RE = re.compile(
    r"(?i)\bauthorization\s*:\s*bearer\s+(?P<value>[^\s\"'`,;]+)"
)
COOKIE_RE = re.compile(r"(?i)\bcookie\s*:\s*(?P<value>[^\r\n]+)")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----", re.I)
COMMON_KEY_RE = re.compile(
    r"(?i)(?<![a-z0-9])(?P<value>sk-[a-z0-9_-]{6,}|"
    r"gh[pousr]_[a-z0-9]{8,}|github_pat_[a-z0-9_]{8,}|"
    r"xox[baprs]-[a-z0-9-]{8,}|AKIA[A-Z0-9]{12,})"
)


def _mask(value: str) -> str:
    if len(value) <= 2:
        return "*" * len(value)
    if len(value) <= 6:
        return value[:1] + "*" * (len(value) - 2) + value[-1:]
    return value[:4] + "*" * max(3, len(value) - 6) + value[-2:]


def _assignment_kind(name: str) -> str:
    lowered = name.lower().replace("-", "_")
    if "password" in lowered or "passwd" in lowered or lowered.endswith("pwd"):
        return "password"
    if "token" in lowered:
        return "token"
    return "api_key"


def scan_text(text: str) -> list[Finding]:
    findings: list[Finding] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        value_spans: list[tuple[int, int]] = []

        for pattern, kind in ((BEARER_RE, "bearer_token"), (COOKIE_RE, "cookie")):
            for match in pattern.finditer(line):
                value = match.group("value").strip()
                value_spans.append(match.span("value"))
                findings.append({
                    "kind": kind,
                    "line": line_number,
                    "masked_sample": _mask(value),
                })

        for match in ASSIGNMENT_RE.finditer(line):
            value_group = "quoted" if match.group("quoted") is not None else "bare"
            span = match.span(value_group)
            if any(span[0] < end and start < span[1] for start, end in value_spans):
                continue
            value_spans.append(span)
            findings.append({
                "kind": _assignment_kind(match.group("name")),
                "line": line_number,
                "masked_sample": _mask(match.group(value_group)),
            })

        for match in PRIVATE_KEY_RE.finditer(line):
            findings.append({
                "kind": "private_key",
                "line": line_number,
                "masked_sample": _mask(match.group(0)),
            })

        for match in COMMON_KEY_RE.finditer(line):
            span = match.span("value")
            if any(span[0] < end and start < span[1] for start, end in value_spans):
                continue
            findings.append({
                "kind": "api_key",
                "line": line_number,
                "masked_sample": _mask(match.group("value")),
            })
    return findings


def _read_state(task_dir: Path) -> dict:
    state = json.loads((task_dir / "state.json").read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("state.json must contain a JSON object")
    return state


def _project_root(state: dict) -> Path:
    value = state.get("project_root")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("state.json project_root must be a non-empty path")
    root = Path(value).resolve()
    if not root.is_dir():
        raise ValueError(f"Project root is not a directory: {root}")
    return root


def _resolved_project_file(project_root: Path, requested: Path) -> tuple[Path, str]:
    candidate = requested if requested.is_absolute() else project_root / requested
    resolved = candidate.resolve()
    try:
        relative = resolved.relative_to(project_root)
    except ValueError as exc:
        raise ValueError(f"File is outside project_root: {requested}") from exc
    return resolved, relative.as_posix()


def build_send_preview(task_dir: Path, files: list[Path]) -> dict:
    task_dir = Path(task_dir).resolve()
    state = _read_state(task_dir)
    project_root = _project_root(state)
    approved = state.get("approved_files")
    if not isinstance(approved, list) or any(not isinstance(item, str) for item in approved):
        raise ValueError("state.json approved_files must be a list of relative paths")

    file_previews: list[dict] = []
    findings: list[Finding] = []
    for requested in files:
        resolved, relative = _resolved_project_file(project_root, Path(requested))
        if relative not in approved:
            raise ValueError(f"File is not present in approved_files: {relative}")
        if not resolved.is_file():
            raise FileNotFoundError(f"Approved file does not exist: {relative}")
        content = resolved.read_text(encoding="utf-8", errors="strict")
        findings.extend(scan_text(content))
        file_previews.append({
            "path": relative,
            "chars": len(content),
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        })

    return {
        "ok": not findings,
        "destination": DESTINATION,
        "files": file_previews,
        "findings": findings,
        "requires_confirmation": True,
    }


def _has_evidence(content: str) -> bool:
    for line in content.splitlines():
        normalized = line.strip()
        if not normalized or normalized.startswith("#"):
            continue
        normalized = re.sub(
            r"^(?:[-*+]\s*)?(?:\[\s*x?\s*\]\s*)?",
            "",
            normalized,
            flags=re.I,
        ).strip("-* `").strip()
        if normalized.lower() not in PLACEHOLDERS:
            return True
    return False


def _section_content(markdown: str, heading: str) -> str | None:
    pattern = re.compile(
        rf"(?m)^##[ \t]+{re.escape(heading)}[ \t]*\r?\n(?P<body>.*?)(?=^##[ \t]+|\Z)",
        re.S,
    )
    match = pattern.search(markdown)
    return match.group("body") if match else None


def validate_task(task_dir: Path, stage: str) -> dict:
    if stage not in VALIDATION_STAGES:
        raise ValueError(f"Unknown validation stage: {stage}")

    task_dir = Path(task_dir).resolve()
    state = _read_state(task_dir)
    errors: list[str] = []
    status = state.get("status")
    if status not in STATES:
        errors.append(f"state.json 状态无效: {status}")
    elif status != STAGE_STATUS[stage]:
        errors.append(f"阶段 {stage} 要求状态 {STAGE_STATUS[stage]}，当前状态为 {status}")

    contents: dict[str, str] = {}
    for filename in STAGE_FILES[stage]:
        path = task_dir / filename
        if not path.is_file():
            errors.append(f"缺少必需文件: {filename}")
            continue
        content = path.read_text(encoding="utf-8", errors="strict")
        contents[filename] = content
        if not _has_evidence(content):
            errors.append(f"必需文件没有有效证据: {filename}")

    if stage == "review-ready" and "03-执行记录.md" in contents:
        execution = contents["03-执行记录.md"]
        for heading in EXECUTION_HEADINGS:
            section = _section_content(execution, heading)
            if section is None or not _has_evidence(section):
                errors.append(f"执行记录缺少有效的{heading}证据")

    return {"ok": not errors, "stage": stage, "status": status, "errors": errors}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate thinking relay privacy and evidence.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan")
    scan.add_argument("--file", type=Path, required=True)

    preview = subparsers.add_parser("preview")
    preview.add_argument("--task-dir", type=Path, required=True)
    preview.add_argument("--file", type=Path, action="append", required=True)

    task = subparsers.add_parser("task")
    task.add_argument("--task-dir", type=Path, required=True)
    task.add_argument("--stage", choices=sorted(VALIDATION_STAGES), required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)

    try:
        if args.command == "scan":
            path = args.file.resolve()
            findings = scan_text(path.read_text(encoding="utf-8", errors="strict"))
            result = {"ok": not findings, "file": str(path), "findings": findings}
        elif args.command == "preview":
            result = build_send_preview(args.task_dir, args.file)
        else:
            result = validate_task(args.task_dir, args.stage)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

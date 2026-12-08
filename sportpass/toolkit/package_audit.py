"""No-deploy checks for Serverless handler and package inclusion safety."""

from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .audit import AuditIssue


_HANDLER_LINE = re.compile(r"(?m)^\s+handler:\s*(?P<handler>[A-Za-z0-9_./-]+)\s*$")


@dataclass(frozen=True, slots=True)
class HandlerTarget:
    stack: Path
    handler: str
    source: Path


def _package_patterns(text: str) -> list[str]:
    match = re.search(r"(?ms)^package:\s*\n(?P<body>.*?)(?=^functions:\s*$)", text)
    if not match:
        return []
    patterns: list[str] = []
    for line in match.group("body").splitlines():
        stripped = line.strip()
        if stripped.startswith("-"):
            value = stripped[1:].strip().strip("'\"")
            if value:
                patterns.append(value)
    return patterns


def _module_path(stack_dir: Path, handler: str) -> Path:
    module_name = handler.rsplit(".", 1)[0]
    return stack_dir / (module_name.replace(".", os.sep) + ".py")


def _matches_pattern(stack_dir: Path, candidate: Path, pattern: str) -> bool:
    pattern_path = os.path.normpath(str(stack_dir / pattern))
    candidate_path = os.path.normpath(str(candidate))
    return fnmatch.fnmatch(candidate_path, pattern_path)


def _is_packaged(stack_dir: Path, candidate: Path, patterns: list[str]) -> bool:
    # Serverless applies patterns in order: a later positive pattern can
    # re-include a file after an earlier broad exclusion such as !**.
    included = False
    for pattern in patterns:
        is_negative = pattern.startswith("!")
        value = pattern[1:] if is_negative else pattern
        if _matches_pattern(stack_dir, candidate, value):
            included = not is_negative
    return included


def handler_targets(path: str | Path) -> list[HandlerTarget]:
    stack = Path(path)
    text = stack.read_text(encoding="utf-8")
    stack_dir = stack.parent
    return [
        HandlerTarget(stack=stack, handler=match.group("handler"), source=_module_path(stack_dir, match.group("handler")))
        for match in _HANDLER_LINE.finditer(text)
    ]


def audit_package(path: str | Path) -> list[AuditIssue]:
    stack = Path(path)
    text = stack.read_text(encoding="utf-8")
    stack_dir = stack.parent
    patterns = _package_patterns(text)
    issues: list[AuditIssue] = []

    if not patterns:
        return [AuditIssue(str(stack), "package patterns are missing; Lambda contents cannot be reviewed")]

    for target in handler_targets(stack):
        if not target.source.is_file():
            issues.append(
                AuditIssue(
                    str(stack),
                    f"handler {target.handler} resolves to missing file {target.source.relative_to(stack_dir)}",
                )
            )
            continue
        if not _is_packaged(stack_dir, target.source, patterns):
            issues.append(
                AuditIssue(
                    str(stack),
                    f"handler {target.handler} is not included by package patterns",
                )
            )
    return issues


def audit_packages(paths: list[str | Path]) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    for path in paths:
        issues.extend(audit_package(path))
    return issues

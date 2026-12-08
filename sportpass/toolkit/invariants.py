"""Machine-checkable reliability invariants for future V2 changes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .audit import AuditIssue


def audit_invariants(
    manifest_path: str | Path = "toolkit/reliability_invariants.json",
    *,
    root: str | Path | None = None,
) -> list[AuditIssue]:
    manifest = Path(manifest_path)
    project_root = Path(root) if root is not None else manifest.parent.parent
    try:
        document: Any = json.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [AuditIssue(str(manifest), "reliability invariant manifest is missing")]
    except json.JSONDecodeError as error:
        return [AuditIssue(str(manifest), f"invalid reliability invariant JSON: {error.msg}")]

    checks = document.get("checks") if isinstance(document, dict) else None
    if not isinstance(checks, list):
        return [AuditIssue(str(manifest), "checks must be a list")]

    issues: list[AuditIssue] = []
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            issues.append(AuditIssue(str(manifest), f"invariant {index} must be an object"))
            continue
        name = str(check.get("name", index))
        file_name = check.get("file")
        if not isinstance(file_name, str):
            issues.append(AuditIssue(str(manifest), f"invariant {name} is missing file"))
            continue
        source_path = project_root / file_name
        try:
            source = source_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            issues.append(AuditIssue(str(source_path), f"invariant source is missing: {name}"))
            continue
        for required in check.get("must_contain", []):
            if not isinstance(required, str) or required not in source:
                issues.append(AuditIssue(str(source_path), f"reliability invariant failed ({name}): missing {required!r}"))
        for forbidden in check.get("must_not_contain", []):
            if isinstance(forbidden, str) and forbidden in source:
                issues.append(AuditIssue(str(source_path), f"reliability invariant failed ({name}): found forbidden {forbidden!r}"))
    return issues

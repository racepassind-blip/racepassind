"""Checks for an explicit cross-service privacy and retention contract."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .audit import AuditIssue


REQUIRED_SYSTEMS = {"core", "payments", "notifications", "object_storage", "logs"}


def audit_privacy(path: str | Path = "toolkit/data_lifecycle.json") -> list[AuditIssue]:
    manifest_path = Path(path)
    try:
        document: Any = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [AuditIssue(str(manifest_path), "data lifecycle manifest is missing")]
    except json.JSONDecodeError as error:
        return [AuditIssue(str(manifest_path), f"invalid data lifecycle JSON: {error.msg}")]

    records = document.get("records") if isinstance(document, dict) else None
    if not isinstance(records, list):
        return [AuditIssue(str(manifest_path), "records must be a list")]

    seen: set[str] = set()
    issues: list[AuditIssue] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            issues.append(AuditIssue(str(manifest_path), f"record {index} must be an object"))
            continue
        system = str(record.get("system", ""))
        seen.add(system)
        for field in ("owner", "data_classes", "retention", "deletion_behavior"):
            value = record.get(field)
            if not value or (isinstance(value, list) and not value):
                issues.append(AuditIssue(str(manifest_path), f"record {system or index} is missing {field}"))
        if str(record.get("retention", "")).lower() in {"forever", "retain_forever"}:
            issues.append(AuditIssue(str(manifest_path), f"record {system} cannot retain data forever without policy"))

    for system in sorted(REQUIRED_SYSTEMS - seen):
        issues.append(AuditIssue(str(manifest_path), f"data lifecycle coverage is missing for {system}"))
    return issues

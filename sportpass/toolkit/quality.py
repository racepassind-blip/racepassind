"""Repository quality-gate definition checks without executing project tools."""

from __future__ import annotations

import json
from pathlib import Path

from .audit import AuditIssue


def audit_quality(root: str | Path = ".") -> list[AuditIssue]:
    project_root = Path(root)
    frontend = project_root / "frontend"
    issues: list[AuditIssue] = []
    package_path = frontend / "package.json"
    if not package_path.is_file():
        return [AuditIssue(str(package_path), "V2 frontend package.json is missing")]

    try:
        package = json.loads(package_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        return [AuditIssue(str(package_path), f"invalid package.json: {error.msg}")]

    scripts = package.get("scripts", {})
    for name in ("lint", "typecheck", "test", "build"):
        if not isinstance(scripts, dict) or name not in scripts:
            issues.append(AuditIssue(str(package_path), f"frontend quality script is missing: {name}"))

    if not list(frontend.glob("eslint.config.*")):
        issues.append(AuditIssue(str(frontend), "frontend ESLint flat config is missing"))
    for required in ("tsconfig.app.json", "vitest.config.ts"):
        if not (frontend / required).is_file():
            issues.append(AuditIssue(str(frontend / required), "frontend quality configuration is missing"))

    for required in ("tests", "payment_service/tests", "notification_service/tests", "toolkit/tests"):
        if not (project_root / required).is_dir():
            issues.append(AuditIssue(str(project_root / required), "required V2 test suite is missing"))

    manifest = project_root / "toolkit/quality_gates.json"
    if not manifest.is_file():
        issues.append(AuditIssue(str(manifest), "quality gate command manifest is missing"))
    return issues

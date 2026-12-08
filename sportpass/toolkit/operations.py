"""Operational cost and safety signals for Serverless definitions."""

from __future__ import annotations

import re
from pathlib import Path

from .audit import AuditIssue


def audit_operations(path: str | Path) -> list[AuditIssue]:
    stack = Path(path)
    text = stack.read_text(encoding="utf-8")
    issues: list[AuditIssue] = []

    if re.search(r"(?m)^\s+VersioningConfiguration:\s*$", text) and not re.search(
        r"(?ms)^\s+VersioningConfiguration:\s*\n\s+Status:\s*Enabled.*?^\s+LifecycleConfiguration:", text
    ):
        issues.append(AuditIssue(str(stack), "versioned S3 storage has no lifecycle policy", severity="warning"))

    if re.search(r"(?m)^\s+ProjectionType:\s*ALL\s*$", text):
        issues.append(AuditIssue(str(stack), "DynamoDB GSI uses ALL projection; review duplicated cost and PII", severity="warning"))

    if "monthlyBudgetUsd" in text and re.search(r"budgetAlertEmail:.*''", text):
        issues.append(AuditIssue(str(stack), "budget alert recipient is optional; cost alerting may be disabled", severity="warning"))

    if re.search(r"(?m)^provider:\n(?:(?!^functions:).)*?^\s+timeout:\s*\S+", text, re.DOTALL) and not re.search(
        r"(?m)^\s+reservedConcurrency:\s*\S+", text
    ):
        issues.append(AuditIssue(str(stack), "no reserved concurrency is declared; review burst and cost isolation", severity="warning"))
    return issues


def audit_operations_all(paths: list[str | Path]) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    for path in paths:
        issues.extend(audit_operations(path))
    return issues

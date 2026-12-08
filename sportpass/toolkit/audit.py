"""Static, no-deploy checks for Serverless service definitions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class AuditIssue:
    path: str
    message: str
    severity: str = "error"


_QUEUE_BLOCK = re.compile(
    r"(?ms)^    (?P<name>[A-Za-z0-9]+):\n      Type: AWS::SQS::Queue\n      Properties:\n(?P<body>.*?)(?=^    \S+:|\Z)"
)
_SECRET_LITERAL = re.compile(
    r"(?mi)^\s+[A-Z0-9_]+(?:_SECRET|_TOKEN|_PASSWORD)\s*:\s*(?!\$\{(?:env|self|ssm):|Ref:|$)[^#\n]+"
)


def audit_serverless(path: str | Path) -> list[AuditIssue]:
    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8")
    issues: list[AuditIssue] = []

    required_patterns = {
        "runtime": r"(?m)^\s+runtime:\s*\S+",
        "memorySize": r"(?m)^\s+memorySize:\s*\S+",
        "timeout": r"(?m)^\s+timeout:\s*\S+",
        "logRetentionInDays": r"(?m)^\s+logRetentionInDays:\s*\S+",
        "PAY_PER_REQUEST": r"(?m)^\s+BillingMode:\s*PAY_PER_REQUEST\s*$",
    }
    for label, pattern in required_patterns.items():
        if not re.search(pattern, text):
            issues.append(AuditIssue(str(file_path), f"missing required {label}"))

    for match in _QUEUE_BLOCK.finditer(text):
        name = match.group("name")
        if name.lower().endswith("dlq"):
            continue
        body = match.group("body")
        if not re.search(r"(?m)^\s+VisibilityTimeout:\s*\S+", body):
            issues.append(AuditIssue(str(file_path), f"queue {name} has no VisibilityTimeout"))
        if "RedrivePolicy:" not in body:
            issues.append(AuditIssue(str(file_path), f"queue {name} has no RedrivePolicy"))

    for match in _SECRET_LITERAL.finditer(text):
        issues.append(AuditIssue(str(file_path), "secret-like configuration contains a literal value"))

    if not re.search(r"(?m)^\s*-\s+[^#\n]*toolkit", text):
        issues.append(AuditIssue(str(file_path), "shared toolkit is not included in the service package"))

    return issues


def audit_all(paths: list[str | Path]) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    for path in paths:
        issues.extend(audit_serverless(path))
    return issues

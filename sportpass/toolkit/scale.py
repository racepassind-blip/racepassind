"""Validate the versioned V2 load-test profiles without running traffic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .audit import AuditIssue


REQUIRED_PROFILES = {
    "registration-burst-1500",
    "last-seat-contention",
    "payment-polling-1500",
    "checkin-burst-500",
    "notification-fanout-1500",
    "two-organizer-concurrency",
}


def audit_scale(path: str | Path = "toolkit/load_profiles.json") -> list[AuditIssue]:
    profile_path = Path(path)
    try:
        document: Any = json.loads(profile_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [AuditIssue(str(profile_path), "load profile manifest is missing")]
    except json.JSONDecodeError as error:
        return [AuditIssue(str(profile_path), f"invalid load profile JSON: {error.msg}")]

    profiles = document.get("profiles") if isinstance(document, dict) else None
    if not isinstance(profiles, list):
        return [AuditIssue(str(profile_path), "profiles must be a list")]

    issues: list[AuditIssue] = []
    if document.get("runner") != "aws-distributed-load-testing-k6-native":
        issues.append(AuditIssue(str(profile_path), "runner must be aws-distributed-load-testing-k6-native"))
    script = document.get("script")
    if not isinstance(script, str) or not script:
        issues.append(AuditIssue(str(profile_path), "script must name the AWS k6 load-test script"))
    elif not (profile_path.parent.parent / script).is_file():
        issues.append(AuditIssue(str(profile_path), f"load-test script is missing: {script}"))
    names: set[str] = set()
    for index, profile in enumerate(profiles):
        if not isinstance(profile, dict):
            issues.append(AuditIssue(str(profile_path), f"profile {index} must be an object"))
            continue
        name = str(profile.get("name", ""))
        names.add(name)
        for field in ("clients", "duration_seconds", "target_p95_ms", "staging_only", "synthetic_data"):
            if field not in profile:
                issues.append(AuditIssue(str(profile_path), f"profile {name or index} is missing {field}"))
        if profile.get("staging_only") is not True:
            issues.append(AuditIssue(str(profile_path), f"profile {name or index} must be staging_only"))
        if profile.get("synthetic_data") is not True:
            issues.append(AuditIssue(str(profile_path), f"profile {name or index} must use synthetic_data"))
        if "production" in str(profile.get("environment", "")).lower():
            issues.append(AuditIssue(str(profile_path), f"profile {name} cannot target production"))
        if not isinstance(profile.get("clients"), int) or profile.get("clients", 0) <= 0:
            issues.append(AuditIssue(str(profile_path), f"profile {name or index} needs positive clients"))
        if not isinstance(profile.get("target_p95_ms"), int) or profile.get("target_p95_ms", 0) <= 0:
            issues.append(AuditIssue(str(profile_path), f"profile {name or index} needs positive target_p95_ms"))

    for required in sorted(REQUIRED_PROFILES - names):
        issues.append(AuditIssue(str(profile_path), f"required scalability profile is missing: {required}"))
    return issues

"""Read-only AWS observation helpers for Paseo and local operators."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from argparse import Namespace
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .audit import AuditIssue
from .logging import redact


DEFAULT_REGION = "ap-south-1"
DEFAULT_STAGE = "dev"
STACKS = {
    "core": "sportpass-{stage}",
    "payments": "sportpass-payment-service-{stage}",
    "notifications": "sportpass-notification-service-{stage}",
}
LOG_PREFIXES = {
    "core": "/aws/lambda/sportpass-{stage}-",
    "payments": "/aws/lambda/sportpass-payment-service-{stage}-",
    "notifications": "/aws/lambda/sportpass-notification-service-{stage}-",
}
_DURATION = re.compile(r"^(?P<value>[1-9][0-9]?)(?P<unit>[mhd])$")
_MAX_SINCE_SECONDS = 24 * 60 * 60


class OpsError(RuntimeError):
    """Raised when an observer operation is invalid or AWS reports a failure."""


def _region(value: str | None) -> str:
    selected = (value or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or DEFAULT_REGION).strip()
    if not re.fullmatch(r"[a-z0-9-]{1,32}", selected):
        raise OpsError("AWS region must be a simple AWS region name")
    return selected


def _stage(value: str | None) -> str:
    selected = (value or DEFAULT_STAGE).strip().lower()
    if selected != DEFAULT_STAGE:
        raise OpsError("observer operations are limited to the dev stage")
    return selected


def _profile(value: str | None) -> str | None:
    selected = (value or os.environ.get("AWS_PROFILE") or "").strip()
    if selected and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", selected):
        raise OpsError("AWS profile contains unsupported characters")
    return selected or None


def _duration_seconds(value: str) -> int:
    match = _DURATION.fullmatch(value.strip().lower())
    if not match:
        raise OpsError("--since must look like 15m, 2h, or 1d")
    amount = int(match.group("value"))
    multiplier = {"m": 60, "h": 60 * 60, "d": 24 * 60 * 60}[match.group("unit")]
    seconds = amount * multiplier
    if seconds > _MAX_SINCE_SECONDS:
        raise OpsError("--since cannot exceed 24 hours")
    return seconds


def aws_args(*parts: str, profile: str | None = None, region: str | None = None) -> list[str]:
    """Build an argv list without invoking a shell or interpolating commands."""

    command = ["aws", *parts]
    if profile:
        command.extend(["--profile", profile])
    command.extend(["--region", _region(region), "--output", "json"])
    return command


def run_aws(parts: Sequence[str], *, profile: str | None = None, region: str | None = None) -> Any:
    command = aws_args(*parts, profile=profile, region=region)
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or "AWS command failed"
        raise OpsError(f"AWS observer command failed ({completed.returncode}): {detail[:500]}")
    try:
        return json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as error:
        raise OpsError("AWS observer command returned non-JSON output") from error


def safe_json(value: Any) -> Any:
    """Redact sensitive keys and signed URLs before displaying AWS output."""

    return redact(value)


def observe_whoami(*, profile: str | None = None, region: str | None = None) -> dict[str, Any]:
    return safe_json(run_aws(["sts", "get-caller-identity"], profile=profile, region=region))


def observe_status(*, stage: str = DEFAULT_STAGE, profile: str | None = None, region: str | None = None) -> list[dict[str, Any]]:
    selected_stage = _stage(stage)
    results: list[dict[str, Any]] = []
    for service, template in STACKS.items():
        stack_name = template.format(stage=selected_stage)
        try:
            stacks = run_aws(["cloudformation", "describe-stacks", "--stack-name", stack_name], profile=profile, region=region)
            stack = (stacks.get("Stacks") or [{}])[0]
            results.append(
                safe_json(
                    {
                        "service": service,
                        "stack": stack_name,
                        "status": stack.get("StackStatus"),
                        "last_updated": stack.get("LastUpdatedTime") or stack.get("CreationTime"),
                        "outputs": stack.get("Outputs", []),
                    }
                )
            )
        except OpsError as error:
            results.append({"service": service, "stack": stack_name, "error": str(error)})
    return results


def observe_alarms(*, stage: str = DEFAULT_STAGE, profile: str | None = None, region: str | None = None) -> dict[str, Any]:
    _stage(stage)
    return safe_json(
        run_aws(
            ["cloudwatch", "describe-alarms", "--alarm-name-prefix", "sportpass-"],
            profile=profile,
            region=region,
        )
    )


def observe_logs(
    *,
    service: str,
    since: str = "15m",
    pattern: str | None = None,
    limit: int = 100,
    stage: str = DEFAULT_STAGE,
    profile: str | None = None,
    region: str | None = None,
) -> list[dict[str, Any]]:
    selected_stage = _stage(stage)
    if service not in LOG_PREFIXES:
        raise OpsError(f"service must be one of: {', '.join(sorted(LOG_PREFIXES))}")
    if not 1 <= limit <= 1000:
        raise OpsError("--limit must be between 1 and 1000")
    seconds = _duration_seconds(since)
    prefix = LOG_PREFIXES[service].format(stage=selected_stage)
    groups = run_aws(
        ["logs", "describe-log-groups", "--log-group-name-prefix", prefix],
        profile=profile,
        region=region,
    )
    start_time = str(int((time.time() - seconds) * 1000))
    entries: list[dict[str, Any]] = []
    for group in groups.get("logGroups", []):
        name = group.get("logGroupName")
        if not isinstance(name, str) or not name.startswith(prefix):
            continue
        args = ["logs", "filter-log-events", "--log-group-name", name, "--start-time", start_time, "--limit", str(limit)]
        if pattern:
            if len(pattern) > 160 or any(character in pattern for character in ("\n", "\r")):
                raise OpsError("--pattern must be a short single-line filter")
            args.extend(["--filter-pattern", pattern])
        result = run_aws(args, profile=profile, region=region)
        for event in result.get("events", []):
            entries.append(safe_json({"log_group": name, **event}))
    return entries


def run_ops(args: Namespace) -> int:
    profile = _profile(args.profile)
    region = _region(args.region)
    if args.ops_command == "whoami":
        result: Any = observe_whoami(profile=profile, region=region)
    elif args.ops_command == "status":
        result = observe_status(stage=args.stage, profile=profile, region=region)
    elif args.ops_command == "alarms":
        result = observe_alarms(stage=args.stage, profile=profile, region=region)
    elif args.ops_command == "logs":
        result = observe_logs(
            service=args.service,
            since=args.since,
            pattern=args.pattern,
            limit=args.limit,
            stage=args.stage,
            profile=profile,
            region=region,
        )
    else:
        raise OpsError(f"unsupported observer command: {args.ops_command}")
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    if isinstance(result, list) and any(isinstance(item, dict) and item.get("error") for item in result):
        return 2
    return 0


def audit_observer_policy(root: str | Path = ".") -> list[AuditIssue]:
    """Check that the committed observer policy remains metadata/log read-only."""

    base = Path(root)
    path = base / "infra/iam/observer-role-policy.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [AuditIssue(str(path), "observer role policy is missing")]
    except json.JSONDecodeError as error:
        return [AuditIssue(str(path), f"observer role policy is invalid JSON: {error.msg}")]

    statements = document.get("Statement") if isinstance(document, dict) else None
    if not isinstance(statements, list):
        return [AuditIssue(str(path), "observer role policy Statement must be a list")]

    issues: list[AuditIssue] = []
    allowed_mutations = re.compile(r"^(?:Create|Put|Update|Delete|Send|Receive|Invoke|Pass|Attach|Detach|Set|Tag|Untag|Execute|Purge|Change)")
    explicit_denies: set[str] = set()
    for statement in statements:
        if not isinstance(statement, dict):
            issues.append(AuditIssue(str(path), "observer role policy contains a non-object statement"))
            continue
        actions = statement.get("Action", [])
        if isinstance(actions, str):
            actions = [actions]
        if statement.get("Effect") == "Deny":
            explicit_denies.update(str(action) for action in actions)
        if statement.get("Effect") == "Allow":
            for action in actions:
                action_name = str(action).split(":", 1)[-1]
                if action_name == "*" or allowed_mutations.match(action_name):
                    issues.append(AuditIssue(str(path), f"observer policy allows mutation action {action}"))
    for required in ("secretsmanager:GetSecretValue", "lambda:InvokeFunction", "dynamodb:Scan", "sqs:ReceiveMessage"):
        if required not in explicit_denies:
            issues.append(AuditIssue(str(path), f"observer policy must explicitly deny {required}"))
    return issues

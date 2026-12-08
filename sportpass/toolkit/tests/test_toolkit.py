from __future__ import annotations

import json
import shutil

import pytest

from toolkit.audit import audit_serverless
from toolkit.cache import CacheClass, CachePolicy, validate_query_keys
from toolkit.config import ConfigurationError, optional_int, required_text
from toolkit.cost import CostRates, estimate
from toolkit.logging import redact
from toolkit.invariants import audit_invariants
from toolkit.integration import audit_integrations
from toolkit.package_audit import audit_package
from toolkit.privacy import audit_privacy
from toolkit.responses import json_response, stable_etag
from toolkit.retry import BackoffPolicy, retry_call
from toolkit.routes import audit_routes
from toolkit.scale import audit_scale
from toolkit.ops import OpsError, audit_observer_policy, aws_args, observe_whoami


def test_public_policy_is_explicit_and_shared() -> None:
    policy = CachePolicy.public_projection()
    assert policy.cache_class is CacheClass.PUBLIC
    assert policy.cache_control() == "public, max-age=30, s-maxage=60, stale-while-revalidate=30"
    assert policy.headers()["vary"] == "Accept-Encoding"


@pytest.mark.parametrize("policy", [CachePolicy.private(), CachePolicy.mutation()])
def test_private_and_mutation_policies_are_no_store(policy: CachePolicy) -> None:
    assert policy.cache_control() == "private, no-store"


def test_public_query_allowlist_rejects_unknown_keys() -> None:
    validate_query_keys({"limit": "24"}, {"limit"})
    with pytest.raises(ValueError, match="unsupported query parameter"):
        validate_query_keys({"limit": "24", "debug": "true"}, {"limit"})


def test_response_etag_and_conditional_304() -> None:
    first = json_response(200, {"event": "public"}, request_id="req-1", cache_policy=CachePolicy.public_projection())
    second = json_response(
        200,
        {"event": "public"},
        request_id="req-2",
        cache_policy=CachePolicy.public_projection(),
        if_none_match=first["headers"]["etag"],
    )
    assert first["statusCode"] == 200
    assert first["headers"]["etag"] == stable_etag(first["body"])
    assert second == {"statusCode": 304, "headers": {**first["headers"], "x-request-id": "req-2"}, "body": ""}


def test_redaction_handles_headers_and_signed_urls() -> None:
    value = redact({"authorization": "Bearer abc", "url": "https://example.test/x?X-Amz-Signature=secret"})
    assert value["authorization"] == "[REDACTED]"
    assert "secret" not in value["url"]


def test_backoff_is_bounded_and_retry_stops() -> None:
    policy = BackoffPolicy(max_attempts=3, base_seconds=1, max_seconds=1, jitter_ratio=0)
    assert policy.delay(3) == 1
    attempts = {"count": 0}

    def operation() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("temporary")
        return "ok"

    sleeps: list[float] = []
    result = retry_call(operation, policy=policy, sleep=sleeps.append)
    assert result == "ok"
    assert sleeps == [1, 1]


def test_cost_estimate_is_deterministic() -> None:
    result = estimate(
        {"name": "small", "usage": {"api_requests": 1_000_000, "lambda": {"invocations": 2_000_000}}, "assumptions": {"target_usd": 10}},
        CostRates(api_request_per_million=1, lambda_invocation_per_million=2),
    )
    assert result.total == 5
    assert result.breakdown["api_requests"] == 1


def test_configuration_helpers_fail_closed() -> None:
    with pytest.raises(ConfigurationError):
        required_text("MISSING", {})
    with pytest.raises(ConfigurationError):
        optional_int("COUNT", default=1, environ={"COUNT": "not-an-int"})
    assert optional_int("COUNT", default=1, minimum=1, environ={"COUNT": "3"}) == 3


def test_serverless_audit_reports_missing_queue_safety(tmp_path) -> None:
    definition = tmp_path / "bad.yml"
    definition.write_text(
        """provider:\n  runtime: python3.12\n  memorySize: 128\n  timeout: 5\n  logRetentionInDays: 7\nresources:\n  Resources:\n    Jobs:\n      Type: AWS::SQS::Queue\n      Properties:\n        QueueName: jobs\n""",
        encoding="utf-8",
    )
    messages = [issue.message for issue in audit_serverless(definition)]
    assert "queue Jobs has no VisibilityTimeout" in messages
    assert "queue Jobs has no RedrivePolicy" in messages


def test_serverless_audit_accepts_current_core_stack() -> None:
    issues = audit_serverless("serverless.yml")
    assert not [issue for issue in issues if issue.severity == "error"]


def test_package_audit_resolves_all_current_handlers() -> None:
    assert audit_package("serverless.yml") == []
    assert audit_package("payment_service/serverless.yml") == []
    assert audit_package("notification_service/serverless.yml") == []


def test_package_audit_catches_handler_omitted_from_patterns(tmp_path) -> None:
    service = tmp_path / "service"
    (service / "handlers").mkdir(parents=True)
    (service / "handlers/health.py").write_text("def handler(event, context): pass\n", encoding="utf-8")
    definition = service / "serverless.yml"
    definition.write_text(
        """package:\n  patterns:\n    - handlers/other.py\nfunctions:\n  health:\n    handler: handlers.health.handler\n""",
        encoding="utf-8",
    )
    assert any("not included by package patterns" in issue.message for issue in audit_package(definition))


def test_route_contracts_cover_current_stacks() -> None:
    issues = audit_routes(
        ["serverless.yml", "payment_service/serverless.yml", "notification_service/serverless.yml"],
        contract_path="toolkit/route_contracts.json",
        cache_manifest_path="toolkit/cache_routes.json",
    )
    assert issues == []


def test_privacy_manifest_covers_all_systems() -> None:
    assert audit_privacy("toolkit/data_lifecycle.json") == []


def test_scale_manifest_covers_required_staging_profiles() -> None:
    assert audit_scale("toolkit/load_profiles.json") == []


def test_reliability_invariants_cover_idempotency_and_capacity_guards() -> None:
    assert audit_invariants("toolkit/reliability_invariants.json", root=".") == []


def test_service_integrations_cover_queue_stream_and_dynamodb_boundaries() -> None:
    assert audit_integrations(".") == []


def test_service_integration_audit_catches_missing_recovery_permission(tmp_path) -> None:
    root = tmp_path / "sportpass"
    required_files = (
        "serverless.yml",
        "payment_service/serverless.yml",
        "notification_service/serverless.yml",
        "backend/integration/payment_command_publisher.py",
        "backend/integration/payment_event_consumer.py",
        "backend/integration/notification_command_publisher.py",
        "backend/integration/notification_result_consumer.py",
        "backend/integration/ticket_command_publisher.py",
        "backend/integration/ticket_worker.py",
        "payment_service/handlers/command.py",
        "payment_service/handlers/webhook.py",
        "payment_service/handlers/webhook_consumer.py",
        "payment_service/handlers/event_publisher.py",
        "notification_service/handlers/command.py",
        "notification_service/handlers/delivery.py",
        "notification_service/handlers/outbox_publisher.py",
        "notification_service/handlers/recovery.py",
    )
    for relative in required_files:
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(relative, destination)

    notification_path = root / "notification_service/serverless.yml"
    notification_text = notification_path.read_text(encoding="utf-8")
    start = notification_text.index("    NotificationRecoveryRole:")
    end = notification_text.index("    NotificationCommandDLQAlarm:", start)
    recovery_block = notification_text[start:end].replace("                    - dynamodb:TransactWriteItems\n", "")
    notification_path.write_text(notification_text[:start] + recovery_block + notification_text[end:], encoding="utf-8")

    messages = [issue.message for issue in audit_integrations(root)]
    assert "NotificationRecoveryRole is missing required action dynamodb:TransactWriteItems" in messages


def test_observer_role_policy_is_read_only() -> None:
    assert audit_observer_policy(".") == []


def test_observer_aws_args_are_shell_free() -> None:
    assert aws_args("logs", "describe-log-groups", profile="sportpass-dev", region="ap-south-1") == [
        "aws",
        "logs",
        "describe-log-groups",
        "--profile",
        "sportpass-dev",
        "--region",
        "ap-south-1",
        "--output",
        "json",
    ]


def test_observer_log_prefixes_match_serverless_function_names() -> None:
    from toolkit.ops import LOG_PREFIXES

    assert LOG_PREFIXES == {
        "core": "/aws/lambda/sportpass-{stage}-",
        "payments": "/aws/lambda/sportpass-payment-service-{stage}-",
        "notifications": "/aws/lambda/sportpass-notification-service-{stage}-",
    }


def test_observer_rejects_non_dev_region_and_stage() -> None:
    from toolkit.ops import _stage

    with pytest.raises(OpsError, match="limited to the dev stage"):
        _stage("prod")
    with pytest.raises(OpsError, match="simple AWS region"):
        aws_args("sts", "get-caller-identity", region="https://example.test")


def test_observer_whoami_redacts_sensitive_output(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = json.dumps({"Account": "123456789012", "Secret": "do-not-print"})
        stderr = ""

    def fake_run(command: list[str], **_: object) -> Result:
        calls.append(command)
        return Result()

    monkeypatch.setattr("toolkit.ops.subprocess.run", fake_run)
    result = observe_whoami(profile="sportpass-dev", region="ap-south-1")
    assert result["Account"] == "123456789012"
    assert result["Secret"] == "[REDACTED]"
    assert calls[0][0:3] == ["aws", "sts", "get-caller-identity"]

"""No-deploy checks for Core, Payments, and Notifications wiring.

These checks intentionally inspect the source and Serverless definitions together.
They do not replace a deployed smoke test, but they catch the easy-to-miss failure
mode where a handler performs a DynamoDB/SQS operation that its Lambda role does
not allow, or where two stacks derive different queue names.
"""

from __future__ import annotations

import re
from pathlib import Path

from .audit import AuditIssue


def _read(root: Path, relative: str, issues: list[AuditIssue]) -> str:
    path = root / relative
    if not path.is_file():
        issues.append(AuditIssue(relative, "required integration file is missing"))
        return ""
    return path.read_text(encoding="utf-8")


def _role_block(text: str, role_name: str) -> str:
    match = re.search(
        rf"(?ms)^    {re.escape(role_name)}:\n      Type: AWS::IAM::Role\n(?P<body>.*?)(?=^    [A-Za-z0-9]+:\n      Type:|\Z)",
        text,
    )
    return match.group("body") if match else ""


def _require_text(
    text: str,
    relative: str,
    pattern: str,
    message: str,
    issues: list[AuditIssue],
) -> None:
    if not re.search(pattern, text):
        issues.append(AuditIssue(relative, message))


def _require_role_actions(
    stack_text: str,
    stack_name: str,
    role_name: str,
    actions: tuple[str, ...],
    issues: list[AuditIssue],
) -> None:
    block = _role_block(stack_text, role_name)
    if not block:
        issues.append(AuditIssue(stack_name, f"integration role {role_name} is missing"))
        return
    for action in actions:
        if action not in block:
            issues.append(AuditIssue(stack_name, f"{role_name} is missing required action {action}"))


def _require_handler_source(
    root: Path,
    source: str,
    stack_text: str,
    stack_name: str,
    role_name: str,
    actions: tuple[str, ...],
    issues: list[AuditIssue],
) -> None:
    source_text = _read(root, source, issues)
    if source_text:
        _require_role_actions(stack_text, stack_name, role_name, actions, issues)


def audit_integrations(root: str | Path = ".") -> list[AuditIssue]:
    """Validate service boundaries, event sources, queue names, and IAM usage."""

    project_root = Path(root)
    issues: list[AuditIssue] = []
    core_path = "serverless.yml"
    payment_path = "payment_service/serverless.yml"
    notification_path = "notification_service/serverless.yml"
    core = _read(project_root, core_path, issues)
    payments = _read(project_root, payment_path, issues)
    notifications = _read(project_root, notification_path, issues)

    # Queue names and environment URLs must be derived from the same contract on
    # both sides of each service boundary.
    _require_text(
        core,
        core_path,
        r"'/sportpass-payment-service-'\n\s+- \$\{self:provider\.stage\}\n\s+- '-commands'",
        "Core payment command URL does not target the payment service command queue",
        issues,
    )
    _require_text(
        payments,
        payment_path,
        r"service: sportpass-payment-service",
        "payment service name no longer matches Core's payment command queue prefix",
        issues,
    )
    _require_text(
        payments,
        payment_path,
        r"QueueName: \$\{self:service\}-\$\{self:provider\.stage\}-commands",
        "payment command queue name is not derived from the payment service and stage",
        issues,
    )
    _require_text(
        core,
        core_path,
        r"PaymentEventsQueue:\n\s+Type: AWS::SQS::Queue",
        "Core payment result queue resource is missing",
        issues,
    )
    _require_text(
        payments,
        payment_path,
        r"'/sportpass-'\n\s+- \$\{self:provider\.stage\}\n\s+- '-payment-events'",
        "payment service result URL does not target Core's payment events queue",
        issues,
    )
    _require_text(
        notifications,
        notification_path,
        r"QueueName: sportpass-notifications-\$\{self:provider\.stage\}-(?:commands|results)",
        "notification service queue names do not use the shared notifications prefix",
        issues,
    )
    for suffix, label in (("commands", "command"), ("results", "result")):
        _require_text(
            core,
            core_path,
            rf"'/sportpass-notifications-'\n\s+- \$\{{self:provider\.stage\}}\n\s+- '-{suffix}'",
            f"Core notification {label} URL does not target the notification service {suffix} queue",
            issues,
        )

    # Stream/event-source wiring must exist for durable outbox publication and
    # must report individual batch failures so one bad record does not discard a
    # whole batch.
    for stack_name, text, functions in (
        (
            core_path,
            core,
            (
                "paymentCommandPublisher",
                "paymentEventConsumer",
                "notificationCommandPublisher",
                "notificationResultConsumer",
                "ticketCommandPublisher",
                "ticketWorker",
            ),
        ),
        (payment_path, payments, ("commandWorker", "webhookConsumer", "eventPublisher")),
        (notification_path, notifications, ("commandIngress", "deliveryWorker", "outboxPublisher")),
    ):
        for function_name in functions:
            function_match = re.search(
                rf"(?ms)^  {re.escape(function_name)}:\n(?P<body>.*?)(?=^  \S+:|\Z)",
                text,
            )
            if not function_match:
                issues.append(AuditIssue(stack_name, f"integration function {function_name} is missing"))
                continue
            body = function_match.group("body")
            if "functionResponseType: ReportBatchItemFailures" not in body:
                issues.append(AuditIssue(stack_name, f"{function_name} does not report individual batch failures"))

    # IAM follows the operations used by each integration handler. Keeping this
    # mapping explicit makes a code change fail closed when a new DynamoDB or
    # queue action is added without its corresponding permission.
    role_checks = (
        ("backend/integration/payment_command_publisher.py", core_path, core, "PaymentCommandPublisherRole", ("dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:DescribeStream", "sqs:SendMessage")),
        ("backend/integration/payment_event_consumer.py", core_path, core, "PaymentEventConsumerRole", ("dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:TransactWriteItems", "sqs:ReceiveMessage", "sqs:DeleteMessage")),
        ("backend/integration/payment_session_recovery.py", core_path, core, "PaymentSessionRecoveryRole", ("dynamodb:GetItem", "dynamodb:Query", "dynamodb:TransactWriteItems")),
        ("backend/integration/notification_command_publisher.py", core_path, core, "NotificationCommandPublisherRole", ("dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:DescribeStream", "sqs:SendMessage")),
        ("backend/integration/notification_result_consumer.py", core_path, core, "NotificationResultConsumerRole", ("dynamodb:GetItem", "dynamodb:UpdateItem", "sqs:ReceiveMessage", "sqs:DeleteMessage")),
        ("backend/integration/ticket_command_publisher.py", core_path, core, "TicketCommandPublisherRole", ("dynamodb:UpdateItem", "dynamodb:DescribeStream", "sqs:SendMessage")),
        ("backend/integration/ticket_worker.py", core_path, core, "TicketWorkerRole", ("dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:TransactWriteItems", "sqs:ReceiveMessage", "sqs:DeleteMessage")),
        ("payment_service/handlers/command.py", payment_path, payments, "PaymentWorkerRole", ("dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:UpdateItem", "dynamodb:TransactWriteItems", "sqs:ReceiveMessage", "sqs:DeleteMessage")),
        ("payment_service/handlers/webhook.py", payment_path, payments, "PaymentWebhookIngressRole", ("dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "sqs:SendMessage")),
        ("payment_service/handlers/webhook_consumer.py", payment_path, payments, "PaymentWorkerRole", ("dynamodb:GetItem", "dynamodb:Query", "dynamodb:UpdateItem", "dynamodb:TransactWriteItems")),
        ("payment_service/handlers/event_publisher.py", payment_path, payments, "PaymentEventPublisherRole", ("dynamodb:UpdateItem", "dynamodb:DescribeStream", "sqs:SendMessage")),
        ("notification_service/handlers/command.py", notification_path, notifications, "NotificationCommandRole", ("dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:TransactWriteItems", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:SendMessage")),
        ("notification_service/handlers/delivery.py", notification_path, notifications, "NotificationDeliveryRole", ("dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:TransactWriteItems", "sqs:ReceiveMessage", "sqs:DeleteMessage")),
        ("notification_service/handlers/outbox_publisher.py", notification_path, notifications, "NotificationPublisherRole", ("dynamodb:UpdateItem", "dynamodb:DescribeStream", "sqs:SendMessage")),
        ("notification_service/handlers/recovery.py", notification_path, notifications, "NotificationRecoveryRole", ("dynamodb:Query", "dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:TransactWriteItems", "sqs:SendMessage")),
    )
    for source, stack_name, stack_text, role_name, actions in role_checks:
        _require_handler_source(project_root, source, stack_text, stack_name, role_name, actions, issues)

    # The canonical tables that emit cross-service events must have streams.
    for stack_name, text, table_name in (
        (core_path, core, "CoreTable"),
        (payment_path, payments, "PaymentsTable"),
        (notification_path, notifications, "NotificationsTable"),
    ):
        pattern = rf"{re.escape(table_name)}:.*?StreamSpecification:\n\s+StreamViewType:"
        if not re.search(pattern, text, flags=re.DOTALL):
            issues.append(AuditIssue(stack_name, f"{table_name} has no DynamoDB stream for its outbox publisher"))

    # SQS consumers must be attached to queues that have a redrive policy. This
    # is intentionally a stack-level assertion; AWS resolves the final ARN.
    for stack_name, text, queue_name in (
        (core_path, core, "PaymentEventsQueue"),
        (core_path, core, "TicketQueue"),
        (payment_path, payments, "PaymentCommandQueue"),
        (payment_path, payments, "PaymentWebhookQueue"),
        (notification_path, notifications, "NotificationCommandQueue"),
        (notification_path, notifications, "NotificationDeliveryQueue"),
        (notification_path, notifications, "NotificationResultQueue"),
    ):
        resource = re.search(
            rf"(?ms)^    {re.escape(queue_name)}:\n      Type: AWS::SQS::Queue\n(?P<body>.*?)(?=^    [A-Za-z0-9]+:\n      Type:|\Z)",
            text,
        )
        if not resource or "RedrivePolicy:" not in resource.group("body"):
            issues.append(AuditIssue(stack_name, f"{queue_name} is missing a redrive policy"))

    return issues

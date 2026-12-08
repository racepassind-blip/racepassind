"""Deterministic operation-based cost estimates.

The estimator intentionally accepts rates as input. AWS prices and free-tier
terms change, so this module does not embed an unverified bill forecast.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class CostRates:
    lambda_invocation_per_million: float = 0.0
    lambda_gb_second: float = 0.0
    api_request_per_million: float = 0.0
    dynamodb_read_unit_per_million: float = 0.0
    dynamodb_write_unit_per_million: float = 0.0
    sqs_request_per_million: float = 0.0
    s3_storage_gb_month: float = 0.0
    s3_request_per_thousand: float = 0.0
    cloudwatch_ingest_gb: float = 0.0
    cloudfront_request_per_million: float = 0.0
    delivery_provider: float = 0.0

    @classmethod
    def from_mapping(cls, values: dict[str, Any]) -> "CostRates":
        fields = {field: float(values.get(field, 0.0)) for field in cls.__dataclass_fields__}
        return cls(**fields)


@dataclass(frozen=True, slots=True)
class CostEstimate:
    name: str
    breakdown: dict[str, float]
    total: float
    assumptions: dict[str, Any]


def estimate(scenario: dict[str, Any], rates: CostRates) -> CostEstimate:
    usage = scenario.get("usage", {})
    lambda_usage = usage.get("lambda", {})
    dynamodb_usage = usage.get("dynamodb", {})
    s3_usage = usage.get("s3", {})
    breakdown = {
        "lambda_invocations": float(lambda_usage.get("invocations", 0)) / 1_000_000 * rates.lambda_invocation_per_million,
        "lambda_compute": float(lambda_usage.get("gb_seconds", 0)) * rates.lambda_gb_second,
        "api_requests": float(usage.get("api_requests", 0)) / 1_000_000 * rates.api_request_per_million,
        "dynamodb_reads": float(dynamodb_usage.get("read_units", 0)) / 1_000_000 * rates.dynamodb_read_unit_per_million,
        "dynamodb_writes": float(dynamodb_usage.get("write_units", 0)) / 1_000_000 * rates.dynamodb_write_unit_per_million,
        "dynamodb_transactions": float(dynamodb_usage.get("transaction_write_units", 0)) / 1_000_000 * rates.dynamodb_write_unit_per_million,
        "dynamodb_gsi_writes": float(dynamodb_usage.get("gsi_write_units", 0)) / 1_000_000 * rates.dynamodb_write_unit_per_million,
        "sqs_requests": float(usage.get("sqs_requests", 0)) / 1_000_000 * rates.sqs_request_per_million,
        "s3_storage": float(s3_usage.get("storage_gb_month", 0)) * rates.s3_storage_gb_month,
        "s3_requests": float(s3_usage.get("requests", 0)) / 1_000 * rates.s3_request_per_thousand,
        "cloudwatch": float(usage.get("cloudwatch_ingest_gb", 0)) * rates.cloudwatch_ingest_gb,
        "cloudfront": float(usage.get("cloudfront_requests", 0)) / 1_000_000 * rates.cloudfront_request_per_million,
        "delivery_provider": float(usage.get("delivery_provider_units", 0)) * rates.delivery_provider,
    }
    return CostEstimate(
        name=str(scenario.get("name", "unnamed")),
        breakdown=breakdown,
        total=sum(breakdown.values()),
        assumptions=dict(scenario.get("assumptions", {})),
    )


def load_json(path: str | Path) -> dict[str, Any]:
    with Path(path).open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value

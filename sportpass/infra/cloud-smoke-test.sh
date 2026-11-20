#!/usr/bin/env bash

set -euo pipefail

region="${AWS_REGION:-ap-south-1}"
stage="dev"

api_endpoint() {
  local api_name="$1"
  aws apigatewayv2 get-apis \
    --region "$region" \
    --query "Items[?Name=='${api_name}'].ApiEndpoint | [0]" \
    --output text
}

check_health() {
  local label="$1"
  local endpoint="$2"
  if [[ -z "$endpoint" || "$endpoint" == "None" ]]; then
    echo "Missing $label API endpoint" >&2
    exit 1
  fi
  curl --fail --silent --show-error --max-time 20 "${endpoint%/}/health" >/dev/null
  echo "$label health check passed"
}

# Serverless Framework's default HTTP API name is "${stage}-${service}".
check_health "Notifications" "$(api_endpoint "${stage}-sportpass-notification-service")"
check_health "Payments" "$(api_endpoint "${stage}-sportpass-payment-service")"
check_health "Core" "$(api_endpoint "${stage}-sportpass")"

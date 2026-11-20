#!/usr/bin/env bash

set -euo pipefail

service_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
serverless_bin="$service_dir/node_modules/.bin/serverless"
stage="dev"

if [[ ! -x "$serverless_bin" ]]; then
  echo "Pinned Serverless CLI not found. npm ci must run before deployment." >&2
  exit 2
fi

cd "$service_dir"
python3 infra/cloud_preflight.py --stage "$stage"

for secret_name in "$TICKET_SIGNING_SECRET_NAME" "$CASHFREE_SECRET_NAME"; do
  aws secretsmanager describe-secret --region "${AWS_REGION:-ap-south-1}" --secret-id "$secret_name" >/dev/null
done

echo "Deploying Notifications to AWS dev..."
(cd notification_service && "$serverless_bin" deploy --stage "$stage")

echo "Deploying Payments to AWS dev..."
(cd payment_service && "$serverless_bin" deploy --stage "$stage")

echo "Deploying SportPass Core to AWS dev..."
(cd "$service_dir" && "$serverless_bin" deploy --stage "$stage")

echo "Cloud dev deployment completed. Running read-only health checks..."
bash infra/cloud-smoke-test.sh

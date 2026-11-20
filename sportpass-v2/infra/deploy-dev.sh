#!/usr/bin/env bash

set -euo pipefail

service_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
stage="${1:-dev}"
serverless_bin="$service_dir/node_modules/.bin/serverless"

if [[ "$stage" != "dev" ]]; then
  echo "This helper only deploys the disposable dev stage. Use an explicit release process for staging/prod." >&2
  exit 2
fi

if [[ "${SPORTPASS_CONFIRM_DEV_DEPLOY:-}" != "YES" ]]; then
  echo "Refusing to deploy. Set SPORTPASS_CONFIRM_DEV_DEPLOY=YES when you are ready to create AWS dev resources." >&2
  exit 2
fi

if [[ ! -x "$serverless_bin" ]]; then
  echo "Pinned Serverless CLI not found. Run npm ci from sportpass-v2 first." >&2
  exit 2
fi

cd "$service_dir"
python3 infra/cloud_preflight.py --stage "$stage"

for secret_name in "$TICKET_SIGNING_SECRET_NAME" "$CASHFREE_SECRET_NAME"; do
  aws secretsmanager describe-secret --region "${AWS_REGION:-ap-south-1}" --secret-id "$secret_name" >/dev/null
done

echo "Deploying Notifications first..."
(cd notification_service && "$serverless_bin" deploy --stage "$stage")

echo "Deploying Payments second..."
(cd payment_service && "$serverless_bin" deploy --stage "$stage")

echo "Deploying SportPass Core last..."
(cd "$service_dir" && "$serverless_bin" deploy --stage "$stage")

echo "Dev deployment completed. Review the three Serverless output blocks before connecting the frontend."

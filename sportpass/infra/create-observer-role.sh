#!/usr/bin/env bash

set -euo pipefail

role_name="${SPORTPASS_OBSERVER_ROLE_NAME:-SportPassDevObserverRole}"
policy_name="${SPORTPASS_OBSERVER_POLICY_NAME:-SportPassDevObserverReadOnly}"
account_id="${SPORTPASS_AWS_ACCOUNT_ID:-}"
principal_arn="${PASEO_SOURCE_PRINCIPAL_ARN:-}"
region="${AWS_REGION:-ap-south-1}"

if [[ "${SPORTPASS_CONFIRM_OBSERVER_ROLE:-}" != "YES" ]]; then
  echo "Refusing to create the observer role. Set SPORTPASS_CONFIRM_OBSERVER_ROLE=YES." >&2
  exit 2
fi
if [[ ! "$account_id" =~ ^[0-9]{12}$ ]]; then
  echo "SPORTPASS_AWS_ACCOUNT_ID must be a 12-digit AWS account ID." >&2
  exit 2
fi
if [[ ! "$principal_arn" =~ ^arn:aws:iam::[0-9]{12}:(user|role)/[A-Za-z0-9+=,.@_-]+$ ]]; then
  echo "PASEO_SOURCE_PRINCIPAL_ARN must be an IAM user or role ARN." >&2
  exit 2
fi
if [[ "$region" != "ap-south-1" ]]; then
  echo "This observer role setup is limited to the SportPass dev region ap-south-1." >&2
  exit 2
fi

if aws iam get-role --role-name "$role_name" --region "$region" >/dev/null 2>&1; then
  echo "Role $role_name already exists; refusing to modify it." >&2
  exit 3
fi

trust_document="$(python3 - "$principal_arn" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path("infra/iam/observer-role-trust-policy.json")
document = json.loads(path.read_text(encoding="utf-8"))
document["Statement"][0]["Principal"]["AWS"] = sys.argv[1]
print(json.dumps(document, separators=(",", ":")))
PY
)"

policy_document="$(python3 - "$account_id" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path("infra/iam/observer-role-policy.json")
document = json.loads(path.read_text(encoding="utf-8"))
for statement in document["Statement"]:
    resources = statement.get("Resource")
    if isinstance(resources, list):
        statement["Resource"] = [item.replace("__AWS_ACCOUNT_ID__", sys.argv[1]) for item in resources]
print(json.dumps(document, separators=(",", ":")))
PY
)"

aws iam create-role \
  --role-name "$role_name" \
  --description "Read-only SportPass dev observer role for Paseo" \
  --assume-role-policy-document "$trust_document" \
  --max-session-duration 3600 \
  --tags Key=Project,Value=SportPass Key=Environment,Value=dev Key=Access,Value=observer \
  --region "$region" >/dev/null

aws iam put-role-policy \
  --role-name "$role_name" \
  --policy-name "$policy_name" \
  --policy-document "$policy_document" \
  --region "$region" >/dev/null

aws iam get-role --role-name "$role_name" --region "$region" --query 'Role.Arn' --output text

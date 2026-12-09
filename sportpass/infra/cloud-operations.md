# SportPass cloud operations with Paseo

This runbook is the operating contract for inspecting the disposable SportPass
dev environment from Paseo. It does not authorize staging or production access.

## Boundaries

- `SportPassDevObserverRole` is read-only and separate from the GitHub deploy role.
- `SportPassDevDeployerRole` is a separate dev-only write role for explicitly
  authorized code-only Lambda releases. Never add deployment or invocation
  permissions to the observer role.
- The observer role can inspect stack/function/API metadata, CloudWatch metrics,
  alarms, queue/table metadata, and sanitized Lambda logs.
- It cannot read secret values, read DynamoDB items, receive/delete SQS messages,
  invoke Lambda, or mutate AWS resources.
- Do not claim a control is active until the role and an actual dev session verify it.

## Local session

Use a short-lived AWS IAM Identity Center or role-assumed profile. Do not use
long-lived keys in GitHub, this repository, or agent prompts.

```text
export AWS_PROFILE=sportpass-dev
export AWS_REGION=ap-south-1
python3 -m toolkit ops whoami
```

The identity output must show the intended dev account and an ARN ending in
`SportPassDevObserverRole` (or the approved role path).

## Read-only checks

Run these from `sportpass/`:

```text
python3 -m toolkit ops status --stage dev
python3 -m toolkit ops logs --service core --since 15m
python3 -m toolkit ops logs --service payments --since 15m --pattern 'ERROR'
python3 -m toolkit ops logs --service notifications --since 1h --limit 200
python3 -m toolkit ops alarms --stage dev
```

The toolkit uses argument arrays, not a shell, limits log windows to 24 hours,
limits results, and redacts sensitive keys and signed URLs before printing.

## Deployment and quick Lambda changes

For a code-only Lambda fix, use this order:

1. Run focused tests, route/quality checks, and package validation locally.
2. Direct-deploy the affected dev Lambda(s) with the separate
   `SportPassDevDeployerRole`.
3. Verify the live function metadata and endpoint/logs with the observer role.
4. Commit and push the verified source to `sportpassindia/main`.

Use the existing manually dispatched **Deploy SportPass dev to AWS** workflow
for infrastructure, IAM, API Gateway, dependency-packaging, or multi-stack
changes, or when the direct deployer role is unavailable. Do not trigger a
redundant full workflow after a verified code-only direct deploy unless it is
explicitly requested.

Direct deployment does not authorize Lambda invocation or data access. Keep
the direct role scoped to the disposable `sportpass-dev-*` functions and the
minimum update actions required by the chosen packaging method. The observer
role remains the only local verification role.

## Failure handling

When an AWS command fails, stop. Record the service, stage, region, safe command,
exit code, stack/function/log group, and request or correlation ID. Report the
observed error and the next human action. Do not retry payments, refunds,
webhooks, notification sends, queue messages, or provider calls blindly.

Never paste secret values, access keys, authorization headers, participant data,
payment payloads, or presigned URLs into Paseo or issue comments.

## Destructive operations

The observer role cannot perform destructive operations. Do not use `remove`,
`delete-stack`, `delete-table`, `purge-queue`, bucket deletion, or resource
replacement commands during observation. Any future cleanup requires a separately
reviewed human-approved procedure with the exact target, impact, backup/restore
plan, and reason recorded first.

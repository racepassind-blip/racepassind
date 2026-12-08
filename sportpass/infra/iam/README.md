# Paseo AWS observer role

`SportPassDevObserverRole` is a dev-only, read-only role for Paseo and local
operators. It is intentionally separate from the GitHub Actions deployment role.

The role can inspect CloudWatch, Lambda, CloudFormation, API Gateway, DynamoDB
table metadata, SQS queue metadata, CloudWatch alarms/metrics, and Secrets
Manager metadata. It cannot read secret values, read DynamoDB items, receive SQS
messages, invoke Lambda, or create/update/delete resources.

## Create once from an AWS administrator session

Use a short-lived administrator or IAM Identity Center session. Do not put the
source credentials in the repository or GitHub:

```text
AWS_PROFILE=<admin-profile> \
AWS_REGION=ap-south-1 \
SPORTPASS_AWS_ACCOUNT_ID=<12-digit-account-id> \
PASEO_SOURCE_PRINCIPAL_ARN=arn:aws:iam::<account-id>:role/<human-or-sso-source-role> \
SPORTPASS_CONFIRM_OBSERVER_ROLE=YES \
bash infra/create-observer-role.sh
```

The script refuses non-dev configuration and refuses to modify an existing
role. Replace `__AWS_ACCOUNT_ID__` and `__PASEO_SOURCE_PRINCIPAL_ARN__` only at
execution time; committed policy files contain no account-specific credentials.

After creation, configure the local `sportpass-dev` profile to assume the role
using the approved short-lived source profile. Verify without displaying secret
values:

```text
AWS_PROFILE=sportpass-dev aws sts get-caller-identity
AWS_PROFILE=sportpass-dev python3 -m toolkit ops whoami
AWS_PROFILE=sportpass-dev python3 -m toolkit ops status --stage dev
```

The observer policy is a metadata/logging contract, not evidence that the role
has been created or that AWS permissions have been evaluated. Confirm the first
session in the AWS console or with `sts get-caller-identity`.

## GitHub Actions Serverless deployment role

The manually dispatched **Deploy SportPass dev to AWS** workflow uses the role
configured by the `SPORTPASS_DEV_AWS_ROLE_ARN` repository variable. Keep this
role separate from `SportPassDevObserverRole` and scope its permissions to the
three disposable dev CloudFormation stacks and their declared resources.

The Core stack declares a lifecycle configuration on
`sportpass-dev-tickets`. Its deployment policy must include this bucket-level
statement:

```json
{
  "Sid": "ManageSportPassTicketBucketLifecycle",
  "Effect": "Allow",
  "Action": "s3:PutLifecycleConfiguration",
  "Resource": "arn:aws:s3:::sportpass-dev-tickets"
}
```

This is a CloudFormation deployment permission, not a Lambda runtime
permission. Do not add it to the observer role, ticket worker, ticket retention
role, or bucket policy, and do not broaden the role to `s3:*`.

The Core stack also manages lifecycle configuration on the private organization
media bucket. Add this separate bucket-scoped statement to the same deployment
role:

```json
{
  "Sid": "ManageSportPassOrganizationMediaBucketLifecycle",
  "Effect": "Allow",
  "Action": "s3:PutLifecycleConfiguration",
  "Resource": "arn:aws:s3:::sportpass-dev-organization-media"
}
```

This is also a CloudFormation deployment permission only; it is not required by
the organization or merchandise Lambda runtime roles.

## Separate direct dev deployer role

For explicitly authorized code-only Lambda iteration, use a separate
`SportPassDevDeployerRole`; never add these permissions to
`SportPassDevObserverRole`. Scope its resource ARNs to the disposable
`sportpass-dev-*` functions and keep it unable to read DynamoDB items, secrets,
or receive queue messages.

The minimum direct ZIP-update actions are typically:

- `lambda:GetFunction`
- `lambda:GetFunctionConfiguration`
- `lambda:UpdateFunctionCode`

Add `lambda:UpdateFunctionConfiguration`, `lambda:PublishVersion`, or
`lambda:UpdateAlias` only when the chosen release command needs them. If the
artifact is stored in S3, grant `s3:GetObject` only for the dev deployment
artifact prefix. Use the existing GitHub OIDC deployment role for Serverless
or CloudFormation stack changes, IAM/API Gateway changes, dependency
packaging, or multi-stack releases.

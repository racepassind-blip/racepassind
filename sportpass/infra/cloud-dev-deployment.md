# Cloud dev deployment

The SportPass development loop is cloud-based. Use the faster direct path for
code-only Lambda fixes and reserve the full workflow for changes that affect
infrastructure or packaging:

1. Edit code locally and run focused tests, route/quality checks, and package
   validation.
2. For code-only Lambda changes, direct-deploy the affected dev function(s) with
   the separate `SportPassDevDeployerRole`.
3. Verify the live function and endpoint/logs with `SportPassDevObserverRole`.
4. Commit and push the verified source to `sportpassindia/main`.
5. For infrastructure, IAM, API Gateway, dependency-packaging, or multi-stack
   changes, commit the change and run **Deploy SportPass dev to AWS** from
   GitHub Actions. The Ubuntu runner installs the pinned Serverless CLI and builds the Python
   Lambda bundle on Linux. Docker Desktop is not required on the developer
   laptop.
6. GitHub Actions deploys Notifications, Payments, and Core in that order;
   read-only `/health` checks run against all three API Gateway endpoints.

The workflow is manual (`workflow_dispatch`) until the first dev deployment is
verified. This avoids an AWS write on every push while the account-level
permissions and SES/Cashfree gates are being established.

## Cashfree outbound egress

The Payments `commandWorker` is the only rebuild function that calls Cashfree.
`webhookIngress` receives and verifies Cashfree callbacks; it does not need a
Cashfree allowlisted outbound address. The Core stack, frontend, SQS publishers,
and notification stack must never receive Cashfree secrets.

The deployed startup default does not require a Cashfree egress path for
refunds: Core holds refund jobs, and an admin completes them in the Cashfree
Dashboard. The Payments command worker still needs outbound access for hosted
checkout creation and any future automatic provider operations. If automatic
refund mode is explicitly re-enabled later, provision the worker in private
subnets with a default route to a public-subnet NAT Gateway. Assign a reserved
Elastic IP to each NAT Gateway, allow outbound TCP 443 in the worker security
group, and add those public IPv4 addresses to the matching Cashfree Payment
Gateway account/environment. Keep
the NAT, route-table, subnet, security-group and Elastic IP identifiers in the
deployment environment or infrastructure account; they are configuration, not
provider secrets. Use one NAT/EIP per availability zone when the payment worker
must remain available through an AZ failure.

This repository does not claim that the AWS egress path is provisioned or that
the addresses are currently allowlisted. The deployment gate is: verify the
deployed worker's public egress from the intended environment, add every active
address in Cashfree, then exercise checkout creation and payment reconciliation.
Only after fixed egress is approved should an automatic refund be exercised. A
Cashfree `ip_not_whitelisted` response is retryable and
must remain recoverable through the original command/refund ID.

## Frontend on Cloudflare Pages

The frontend is a static React/Vite application, so it will be hosted
separately on Cloudflare Pages. Connect the repository to Cloudflare Pages with
these settings:

- Root directory: `sportpass/frontend`
- Build command: `npm run build`
- Build output directory: `dist`
- Node.js: 22
- Custom domain: `dev.sportpassindia.com`

Cashfree hosted-checkout returns use the stable `/checkout` path. The frontend
uses the event-scoped session pointer saved before launch to restore the original
checkout and verify the existing registration; it does not create a new order on
return. Keep the provider return URL on this path even though the normal booking
route includes an event ID.

Core builds emailed ticket links from `SPORTPASS_PUBLIC_SITE_URL`; when it is
unset, the deployed `SPORTPASS_STAGE` selects the matching SportPass site host
(`dev.sportpassindia.com` for the cloud-dev stack and the root domain for
production). This keeps emailed guest tickets on the same environment as the
registration and ticket API.

Set these Pages environment variables for the production environment:

```text
VITE_COGNITO_REGION=ap-south-1
VITE_COGNITO_USER_POOL_CLIENT_ID=<UserPoolClientId from the Core stack>
VITE_API_BASE_URL=<Core API Gateway endpoint>
```

These `VITE_*` values are intentionally public browser configuration. Never put
Cashfree credentials, ticket-signing material, WhatsApp tokens, AWS keys, or
Secrets Manager values in Cloudflare Pages variables. Pages can build on pushes
through its Git integration; the AWS workflow remains responsible only for the
three backend stacks. Use the stable custom domain for CORS rather than a
changing preview URL, then set `SPORTPASS_DEV_ALLOWED_ORIGIN` to
`https://dev.sportpassindia.com`.

## AWS Secrets Manager contract

The V2 admin page at `/admin/communication` creates the notification
configuration documents on the first save in `ap-south-1`. The browser sends a
write-only form to the Core admin API, and the API creates or updates only the
three allowlisted Secrets Manager names. The response contains readiness flags
only, never a credential value.

The values are JSON objects, and the names below must match the deployment
variables or the workflow defaults:

| Secret name | JSON keys | Used by |
| --- | --- | --- |
| `sportpass/dev/core/ticket-signing` | `TICKET_SIGNING_SECRET` | Core check-in API and ticket worker |
| `sportpass/dev/payments/cashfree` | `CASHFREE_CLIENT_ID`, `CASHFREE_CLIENT_SECRET` | Payment worker and Cashfree webhook ingress |
| `sportpass/dev/notifications/config` | `NOTIFICATION_FROM_EMAIL`, optional reply-to/sender name | SES sender configuration |
| `sportpass/dev/notifications/resend` | `RESEND_API_KEY`, `RESEND_FROM_EMAIL` | Resend email delivery when selected |
| `sportpass/dev/notifications/whatsapp` | `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_GRAPH_API_VERSION`, `WHATSAPP_TEST_TEMPLATE_NAME`, `WHATSAPP_TICKET_TEMPLATE_NAME`, `WHATSAPP_TICKET_TEMPLATE_LANGUAGE`, `WHATSAPP_TICKET_TEMPLATE_VARIABLE_NAME`, `WHATSAPP_WEBHOOK_VERIFY_TOKEN`, `WHATSAPP_BUSINESS_ACCOUNT_ID`, `WHATSAPP_APP_SECRET` | Optional WhatsApp delivery and Meta callback/template configuration |

The ticket signing value should be a randomly generated value of at least 32
characters. Do not place these values in GitHub variables, repository files,
Lambda environment variables, logs, or the Serverless configuration. Lambda
roles receive only `secretsmanager:GetSecretValue` for their service-specific
secret name pattern. The secret loader caches the value for the lifetime of a
Lambda execution environment and never logs it.

Non-secret configuration remains normal deployment configuration: AWS region,
stage, API origin, Cashfree sandbox/production mode, Cashfree merchant account
identifier, and payment return URL. The Payments stack derives its default
webhook URL from its own API Gateway endpoint (`/webhooks/cashfree`); an
explicit `CASHFREE_WEBHOOK_URL` may still override it for a custom endpoint.
Set
`SPORTPASS_DEV_PAYMENT_MERCHANT_ACCOUNT_ID` to the same value as
`CASHFREE_CLIENT_ID` in the `CASHFREE_SECRET_NAME` document. The core stack
uses that identifier only to bind its payment command to the payment-service
account; it never receives the Cashfree secret itself.

SES sending uses the Notifications Lambda execution role. The role needs
`ses:SendEmail` for ordinary messages and `ses:SendRawEmail` for confirmation
messages that include the PDF ticket; it does not need an SES API key in
Secrets Manager. To use Resend, save both the
API key and the Resend-specific `from` value in the Resend section, select
Resend as primary or secondary, and enable email only after the readiness badge
is green. The sender identity must be verified by the selected provider. The
worker uses Resend's idempotency key for retries and does not blindly fail over
after an ambiguous provider response.

Guest V2 confirmation and claim credentials use the deployment-only
`GUEST_CREDENTIAL_KEY` environment value. Set the GitHub Actions secret
`SPORTPASS_DEV_GUEST_CREDENTIAL_KEY` to a randomly generated value of at least
32 characters before deploying the Core stack. Do not place it in the frontend,
repository, logs, or Cloudflare Pages variables; rotating it invalidates existing
guest credentials and should be treated as an operational migration.

## GitHub configuration

Create these GitHub Actions values for the repository:

- Variable `SPORTPASS_DEV_AWS_ROLE_ARN`: the dev deployment role trusted by
  GitHub's OIDC provider.
- Secret `SERVERLESS_ACCESS_KEY`: the Serverless Framework v4 access key.
- Secret `SPORTPASS_DEV_GUEST_CREDENTIAL_KEY`: stable HMAC material for V2 guest
  confirmation and one-time claim credentials.
- Variables `SPORTPASS_DEV_ALLOWED_ORIGIN` and
  `SPORTPASS_DEV_BUDGET_ALERT_EMAIL`.
- Optional notification secret-name variables
  `NOTIFICATION_CONFIG_SECRET_NAME`, `NOTIFICATION_RESEND_SECRET_NAME`, and
  `NOTIFICATION_WHATSAPP_SECRET_NAME` must be supplied consistently to both
  Core and Notifications when custom names are used.
- Optional variables for reply-to, Cashfree mode/API version/webhook URL, and
  WhatsApp configuration. The workflow defaults Cashfree to sandbox and uses
  the secret names shown above.

The OIDC trust policy must restrict `sts:AssumeRoleWithWebIdentity` to this
repository and the intended deployment branch or environment. The role needs
the least privilege required to update the three dev CloudFormation stacks,
their declared resources, and to describe the two required Secrets Manager
secrets. The Notifications stack also declares three SQS DLQ alarms, so the
deployment role must be able to create/update and remove only those alarms.
These are deployment-role permissions, not permissions for any Lambda runtime
role. Add this statement to the role policy, replacing `<account-id>` if the
dev account changes:

```json
{
  "Sid": "ManageSportPassNotificationDlqAlarms",
  "Effect": "Allow",
  "Action": [
    "cloudwatch:PutMetricAlarm",
    "cloudwatch:DeleteAlarms",
    "cloudwatch:DescribeAlarms"
  ],
  "Resource": "arn:aws:cloudwatch:ap-south-1:<account-id>:alarm:sportpass-notification-service-dev-*"
}
```

`cloudwatch:PutMetricAlarm` is the permission required by the failed create
operation. `DeleteAlarms` covers stack updates/removal, and
`DescribeAlarms` supports deployment reconciliation. Do not grant these
actions to the notification delivery, command, publisher, or recovery Lambda
roles. Do not use long-lived AWS access keys in GitHub.

The Core stack also manages the lifecycle configuration on the private ticket
bucket. The GitHub Actions deployment role therefore needs this bucket-level
statement; the resource is the bucket ARN without `/*`:

```json
{
  "Sid": "ManageSportPassTicketBucketLifecycle",
  "Effect": "Allow",
  "Action": "s3:PutLifecycleConfiguration",
  "Resource": "arn:aws:s3:::sportpass-dev-tickets"
}
```

This belongs only to the role configured by `SPORTPASS_DEV_AWS_ROLE_ARN`, which
CloudFormation uses for the Serverless stack deployment. Do not add it to the
ticket worker, ticket retention Lambda, observer role, or bucket policy, and do
not replace it with broad `s3:*` access. The lifecycle rules remain required for
noncurrent ticket versions, expired delete markers, and incomplete uploads.

The Core stack also manages lifecycle configuration on the private organization
media bucket. Add this separate bucket-level statement to the same GitHub
deployment role:

```json
{
  "Sid": "ManageSportPassOrganizationMediaBucketLifecycle",
  "Effect": "Allow",
  "Action": "s3:PutLifecycleConfiguration",
  "Resource": "arn:aws:s3:::sportpass-dev-organization-media"
}
```

Keep this permission on the deployment role only; the organization and
merchandise Lambda runtime roles do not need bucket lifecycle-management access.

## What is deliberately not automated yet

- No production or staging deployment is present in this workflow.
- Cloudflare Pages project creation and custom-domain association remain a
  one-time Cloudflare dashboard setup; subsequent frontend pushes can use Pages
  Git integration.
- SES sandbox approval, domain verification, Cashfree credentials/webhook
  configuration, and WhatsApp template approval remain provider gates.

The existing `infra/deploy-dev.sh` helper remains a local/manual compatibility
path. The GitHub workflow uses `infra/deploy-cloud-dev.sh`, which does not
accept raw secret values and verifies the required Secrets Manager metadata
before deploying.

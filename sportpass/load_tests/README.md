# SportPass AWS load testing

These tests are designed to run from AWS using the AWS Distributed Load
Testing solution with k6 scripts on Amazon ECS/Fargate. Use Native mode so the
script controls the traffic shape. The existing SportPass V2 `dev` environment
is the default target; staging can be used later with the same safeguards.

## Safety rules

- Run only against the non-production `dev` or `staging` stack.
- Use synthetic accounts, synthetic recipients, Cashfree sandbox, and stubbed
  email/WhatsApp providers.
- Set `SP_TARGET_ENV=dev` and
  `SP_CONFIRM_NONPROD=I_UNDERSTAND_NONPROD_ONLY`.
- Never put Cognito passwords, provider secrets, payment credentials, or real
  recipient data in the script or uploaded archive.
- Do not run mutation profiles until the dev/staging event, capacity, identity
  tokens, and cleanup plan are documented.
- Stop a test when error rate, throttling, queue age, cost, or invariant
  violations exceed the profile limits.

## Script inputs

The k6 script in `k6/sportpass.js` reads these values from the runner:

| Variable | Required | Purpose |
| --- | --- | --- |
| `SP_TARGET_ENV` | yes | Must be `dev` or `staging` |
| `SP_CONFIRM_NONPROD` | yes | Must be `I_UNDERSTAND_NONPROD_ONLY` |
| `SP_BASE_URL` | yes | Non-production API base URL |
| `SP_PROFILE` | yes | Profile name from `toolkit/load_profiles.json` |
| `SP_EVENT_ID` | for event profiles | Synthetic dev/staging event ID |
| `SP_BEARER_TOKEN` | for protected profiles | Short-lived dev/staging test token |
| `SP_REGISTRATION_JSON` | registration profile | Schema-valid synthetic registration body |
| `SP_CHECKIN_JSON` | check-in profile | Schema-valid synthetic check-in body |
| `SP_ENABLE_MUTATIONS` | mutation profiles | Must be `YES_NONPROD_ONLY` |

Pass protected values as runner parameters or AWS Secrets Manager references;
do not put them in Git.

## AWS execution

1. Select the AWS Distributed Load Testing solution in the approved
   non-production account and region. Do not deploy or change SportPass from
   this runbook.
2. Upload `k6/sportpass.js` as a k6 Native-mode test script.
3. Select one profile from `toolkit/load_profiles.json` and pass only matching
   variables.
4. Observe API Gateway, Lambda, DynamoDB, SQS, CloudWatch, and provider-sandbox
   metrics during the run.
5. Record p50/p95/p99 latency, arrival rate, status distribution, Lambda
   throttles/errors, DynamoDB conflicts/throttles, queue age/DLQ depth, cost,
   and invariant results.
6. Drain queues and delete synthetic data before signing off the profile.

The local toolkit validates the profile manifest but does not create AWS
resources or send traffic:

```bash
PYTHONPATH=. python -m toolkit check-scale
```


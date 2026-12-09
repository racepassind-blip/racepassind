# SportPass implementation instructions

Before changing SportPass cloud-rebuild code or infrastructure, read `engineering-standard.md`,
`product-specification.md`,
`launch-requirements.md`, `dynamodb-design.md` and `transaction-design.md` in this
directory. Follow the applicable MUST requirements and update affected design
documents with implementation changes. Read `parity-and-verification.md` before
migration or feature-parity work. Parent repository instructions still apply.

For AWS observation or Paseo work, also read `infra/cloud-operations.md` and
the observer-role contract under `infra/iam/`. Use the observer role only for
dev metadata, metrics, alarms, and sanitized logs. Explicitly authorized
code-only dev Lambda fixes may use the separate least-privilege
`SportPassDevDeployerRole`, followed by live verification and then commit/push.
Keep infrastructure, IAM, API Gateway, dependency-packaging, and multi-stack
deployments on the existing GitHub Actions path; never add deploy or invoke
permissions to the observer role.

Do not claim security controls, CI gates or AWS configuration are enforced until
implemented and verified. Report unimplemented requirements and observed failures.
No deployment, production migration or external writes without user authorization.

# SportPass implementation instructions

Before changing SportPass cloud-rebuild code or infrastructure, read `engineering-standard.md`,
`product-specification.md`,
`launch-requirements.md`, `dynamodb-design.md` and `transaction-design.md` in this
directory. Follow the applicable MUST requirements and update affected design
documents with implementation changes. Read `parity-and-verification.md` before
migration or feature-parity work. Parent repository instructions still apply.

Do not claim security controls, CI gates or AWS configuration are enforced until
implemented and verified. Report unimplemented requirements and observed failures.
No deployment, production migration or external writes without user authorization.

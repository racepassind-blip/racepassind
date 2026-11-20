# SportPass India repository guidance

Before making repository changes, read and follow:

`.kiro/steering/architecture-and-portability.md`

That file is the current SportPass product and architecture specification. Treat
it as the canonical project guidance for implemented roles, event flows,
waitlists, sports, payments, refunds, merchandise, communication, privacy,
security, portability, and verification expectations.

Use the live code, migrations, tests, and deployment files as the source of
truth for what is actually implemented. When implementation changes materially,
update the `.kiro` specification in the same scope or report the documentation
follow-up explicitly. Preserve tenant isolation, payment/accounting invariants,
privacy controls, and provider boundaries. Run focused verification relevant to
the changed area and report observed failures or unavailable dependencies.

Do not commit, push, deploy, change production data, or perform external writes
unless the user explicitly requests that action.

For SportPass cloud-rebuild work, including shared code changed for the rebuild,
also read and follow `sportpass/engineering-standard.md` and the design
documents listed in `sportpass/AGENTS.md`. These are rebuild implementation
requirements; they do not silently replace the canonical PostgreSQL architecture.

"""Command line entry point for SportPass toolkit checks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .audit import audit_all
from .cost import CostRates, estimate, load_json
from .operations import audit_operations_all
from .package_audit import audit_packages
from .privacy import audit_privacy
from .quality import audit_quality
from .routes import audit_routes
from .scale import audit_scale
from .invariants import audit_invariants
from .integration import audit_integrations
from .ops import OpsError, audit_observer_policy, run_ops


DEFAULT_STACKS = [
    "serverless.yml",
    "payment_service/serverless.yml",
    "notification_service/serverless.yml",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SportPass serverless cost and reuse toolkit")
    subparsers = parser.add_subparsers(dest="command", required=True)

    audit_parser = subparsers.add_parser("audit", help="audit Serverless definitions without deploying")
    audit_parser.add_argument("paths", nargs="*", default=DEFAULT_STACKS)

    estimate_parser = subparsers.add_parser("estimate", help="estimate operation costs from explicit inputs")
    estimate_parser.add_argument("scenario")
    estimate_parser.add_argument("--rates", required=True)

    cache_parser = subparsers.add_parser("check-cache", help="validate the cache route manifest")
    cache_parser.add_argument("manifest", default="toolkit/cache_routes.json", nargs="?")

    package_parser = subparsers.add_parser("check-package", help="verify toolkit files and Lambda handler packaging")
    package_parser.add_argument("root", default=".", nargs="?")

    routes_parser = subparsers.add_parser("check-routes", help="validate route cache and mutation contracts")
    routes_parser.add_argument("root", default=".", nargs="?")

    quality_parser = subparsers.add_parser("check-quality", help="validate V2 quality-gate definitions")
    quality_parser.add_argument("root", default=".", nargs="?")

    privacy_parser = subparsers.add_parser("check-privacy", help="validate cross-service data lifecycle coverage")
    privacy_parser.add_argument("manifest", default="toolkit/data_lifecycle.json", nargs="?")

    operations_parser = subparsers.add_parser("check-operations", help="report cost and operational safety signals")
    operations_parser.add_argument("paths", nargs="*", default=DEFAULT_STACKS)

    subparsers.add_parser("check-all", help="run every no-deploy toolkit check")

    scale_parser = subparsers.add_parser("check-scale", help="validate non-production scalability profiles")
    scale_parser.add_argument("manifest", default="toolkit/load_profiles.json", nargs="?")

    subparsers.add_parser("check-invariants", help="check idempotency and transaction safety invariants")
    integration_parser = subparsers.add_parser("check-integrations", help="validate Core/Payments/Notifications wiring")
    integration_parser.add_argument("root", default=".", nargs="?")

    ops_policy_parser = subparsers.add_parser("check-ops-policy", help="validate the read-only AWS observer role contract")
    ops_policy_parser.add_argument("root", default=".", nargs="?")

    ops_parser = subparsers.add_parser("ops", help="run read-only AWS observer commands")
    ops_parser.add_argument("--profile", default=None, help="AWS profile; defaults to AWS_PROFILE")
    ops_parser.add_argument("--region", default=None, help="AWS region; defaults to AWS_REGION or ap-south-1")
    ops_parser.add_argument("--stage", default="dev", help="deployment stage; only dev is permitted")
    ops_subparsers = ops_parser.add_subparsers(dest="ops_command", required=True)
    for ops_command, help_text in (
        ("whoami", "show the current AWS caller identity"),
        ("status", "show the three dev CloudFormation stack statuses"),
        ("alarms", "show SportPass CloudWatch alarms"),
    ):
        command_parser = ops_subparsers.add_parser(ops_command, help=help_text)
        command_parser.add_argument("--profile", default=argparse.SUPPRESS, help="AWS profile; defaults to AWS_PROFILE")
        command_parser.add_argument("--region", default=argparse.SUPPRESS, help="AWS region; defaults to AWS_REGION or ap-south-1")
        command_parser.add_argument("--stage", default=argparse.SUPPRESS, help="deployment stage; only dev is permitted")
    logs_parser = ops_subparsers.add_parser("logs", help="show bounded, redacted Lambda log events")
    logs_parser.add_argument("--profile", default=argparse.SUPPRESS, help="AWS profile; defaults to AWS_PROFILE")
    logs_parser.add_argument("--region", default=argparse.SUPPRESS, help="AWS region; defaults to AWS_REGION or ap-south-1")
    logs_parser.add_argument("--stage", default=argparse.SUPPRESS, help="deployment stage; only dev is permitted")
    logs_parser.add_argument("--service", required=True, choices=("core", "payments", "notifications"))
    logs_parser.add_argument("--since", default="15m")
    logs_parser.add_argument("--pattern", default=None)
    logs_parser.add_argument("--limit", default=100, type=int)

    args = parser.parse_args(argv)
    if args.command == "check-all":
        root = Path(".")
        checks = [
            ("audit", audit_all(DEFAULT_STACKS)),
            ("package", audit_packages([root / path for path in DEFAULT_STACKS])),
            (
                "routes",
                audit_routes(
                    [root / path for path in DEFAULT_STACKS],
                    contract_path=root / "toolkit/route_contracts.json",
                    cache_manifest_path=root / "toolkit/cache_routes.json",
                ),
            ),
            ("quality", audit_quality(root)),
            ("privacy", audit_privacy(root / "toolkit/data_lifecycle.json")),
            ("scale", audit_scale(root / "toolkit/load_profiles.json")),
            ("invariants", audit_invariants(root / "toolkit/reliability_invariants.json", root=root)),
            ("integrations", audit_integrations(root)),
            ("operations", audit_operations_all(DEFAULT_STACKS)),
            ("ops-policy", audit_observer_policy(root)),
        ]
        has_error = False
        for name, issues in checks:
            if not issues:
                print(f"{name}: OK")
                continue
            for issue in issues:
                print(f"{name}: {issue.severity}: {issue.path}: {issue.message}")
            has_error = has_error or any(issue.severity == "error" for issue in issues)
        return 1 if has_error else 0

    if args.command == "audit":
        issues = audit_all(args.paths)
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "estimate":
        rates = CostRates.from_mapping(load_json(args.rates))
        document = load_json(args.scenario)
        profiles = document.get("profiles")
        scenarios = profiles if isinstance(profiles, list) else [document]
        results = [estimate(item, rates) for item in scenarios if isinstance(item, dict)]
        print(json.dumps([
            {"name": result.name, "breakdown": result.breakdown, "total": result.total, "assumptions": result.assumptions}
            for result in results
        ], indent=2, sort_keys=True))
        return 0

    if args.command == "check-routes":
        root = Path(args.root)
        issues = audit_routes(
            [root / path for path in DEFAULT_STACKS],
            contract_path=root / "toolkit/route_contracts.json",
            cache_manifest_path=root / "toolkit/cache_routes.json",
        )
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("route contracts OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "check-quality":
        issues = audit_quality(args.root)
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("quality gate definitions OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "check-privacy":
        issues = audit_privacy(args.manifest)
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("privacy lifecycle manifest OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "check-scale":
        issues = audit_scale(args.manifest)
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("scalability profiles OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "check-invariants":
        issues = audit_invariants("toolkit/reliability_invariants.json", root=".")
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("reliability invariants OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "check-integrations":
        issues = audit_integrations(args.root)
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("service integrations OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "check-ops-policy":
        issues = audit_observer_policy(args.root)
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("observer role policy OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    if args.command == "ops":
        try:
            return run_ops(args)
        except OpsError as error:
            print(f"error: {error}")
            return 2

    if args.command == "check-operations":
        issues = audit_operations_all(args.paths)
        for issue in issues:
            print(f"{issue.severity}: {issue.path}: {issue.message}")
        if not issues:
            print("operational controls OK")
        return 1 if any(issue.severity == "error" for issue in issues) else 0

    root = Path(args.manifest if args.command == "check-cache" else args.root)
    if args.command == "check-cache":
        manifest = load_json(root)
        public = set(manifest.get("public", []))
        private = set(manifest.get("private", []))
        overlap = sorted(public & private)
        if overlap:
            print(f"error: cache routes overlap: {', '.join(overlap)}")
            return 1
        print(f"cache manifest OK: {len(public)} public, {len(private)} private")
        return 0

    required = [
        root / "toolkit/__init__.py",
        root / "toolkit/cache.py",
        root / "toolkit/responses.py",
        root / "toolkit/cost.py",
        root / "toolkit/audit.py",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        for path in missing:
            print(f"error: missing toolkit file: {path}")
        return 1
    issues = audit_packages([root / path for path in DEFAULT_STACKS])
    for issue in issues:
        print(f"{issue.severity}: {issue.path}: {issue.message}")
    if issues:
        return 1 if any(issue.severity == "error" for issue in issues) else 0
    print("toolkit package and Lambda handler packaging OK")
    return 0

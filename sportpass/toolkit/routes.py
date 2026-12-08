"""Route contract checks for cache, authorization, and mutation safety."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .audit import AuditIssue


_FUNCTION_BLOCK = re.compile(
    r"(?ms)^  (?P<name>[A-Za-z0-9_]+):\s*\n(?P<body>.*?)(?=^  [A-Za-z0-9_]+:\s*$|\Z)"
)
_HTTP_EVENT = re.compile(
    r"(?ms)^\s+method:\s*(?P<method>[A-Za-z]+)\s*$.*?^\s+path:\s*(?P<path>[^\s#]+)\s*$"
)


@dataclass(frozen=True, slots=True)
class Route:
    stack: Path
    function: str
    method: str
    path: str

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"


def extract_routes(path: str | Path) -> list[Route]:
    stack = Path(path)
    text = stack.read_text(encoding="utf-8")
    functions = text.split("\nfunctions:", 1)[-1].split("\nresources:", 1)[0]
    routes: list[Route] = []
    for function in _FUNCTION_BLOCK.finditer(functions):
        for event in _HTTP_EVENT.finditer(function.group("body")):
            routes.append(
                Route(
                    stack=stack,
                    function=function.group("name"),
                    method=event.group("method").upper(),
                    path=event.group("path").strip("'\""),
                )
            )
    return routes


def _load_json(path: str | Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def _manifest_routes(manifest: dict[str, Any]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for category in ("public", "private", "mutation"):
        raw = manifest.get(category, [])
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise ValueError(f"cache manifest {category!r} must be a list of strings")
        result[category] = set(raw)
    return result


def _route_class(route_key: str, manifest_routes: dict[str, set[str]], defaults: dict[str, str]) -> str:
    for category, routes in manifest_routes.items():
        if route_key in routes:
            return category
    method = route_key.split(" ", 1)[0]
    return defaults.get(method, "private")


def audit_routes(
    stack_paths: list[str | Path],
    *,
    contract_path: str | Path = "toolkit/route_contracts.json",
    cache_manifest_path: str | Path = "toolkit/cache_routes.json",
) -> list[AuditIssue]:
    contract = _load_json(contract_path)
    cache_manifest = _manifest_routes(_load_json(cache_manifest_path))
    defaults = contract.get("method_defaults", {})
    if not isinstance(defaults, dict):
        return [AuditIssue(str(contract_path), "method_defaults must be an object")]
    defaults = {str(key).upper(): str(value) for key, value in defaults.items()}

    overlap = sorted(set.intersection(*cache_manifest.values())) if cache_manifest.values() else []
    issues: list[AuditIssue] = [
        AuditIssue(str(cache_manifest_path), f"cache routes overlap: {', '.join(overlap)}")
        for _ in [0]
        if overlap
    ]
    all_routes = [route for stack in stack_paths for route in extract_routes(stack)]
    route_keys = {route.key for route in all_routes}

    for category, entries in cache_manifest.items():
        for entry in sorted(entries - route_keys):
            issues.append(AuditIssue(str(cache_manifest_path), f"{category} route is not defined by any stack: {entry}"))

    public_routes = contract.get("public_routes", [])
    sensitive_tokens = [str(token).lower() for token in contract.get("sensitive_path_tokens", [])]
    if not isinstance(public_routes, list) or not all(isinstance(item, str) for item in public_routes):
        issues.append(AuditIssue(str(contract_path), "public_routes must be a list of strings"))
        public_routes = []
    for entry in public_routes:
        if entry not in route_keys:
            issues.append(AuditIssue(str(contract_path), f"public route is not defined by any stack: {entry}"))
            continue
        method, route_path = entry.split(" ", 1)
        if method != "GET":
            issues.append(AuditIssue(str(contract_path), f"public route must use GET: {entry}"))
        if any(token in route_path.lower() for token in sensitive_tokens):
            issues.append(AuditIssue(str(contract_path), f"sensitive path cannot be public: {entry}"))

    for route in all_routes:
        category = _route_class(route.key, cache_manifest, defaults)
        if category == "public" and route.method != "GET":
            issues.append(AuditIssue(str(route.stack), f"non-GET route is classified public: {route.key}"))
        if route.method in {"POST", "PUT", "PATCH", "DELETE"} and category != "mutation":
            issues.append(AuditIssue(str(route.stack), f"mutation route is not marked mutation/no-store: {route.key}"))

    return issues

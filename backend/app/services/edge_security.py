"""Read-only Cloudflare security feed. Credentials never leave the backend."""
import datetime as dt
import os
import threading
import time

import httpx

from app.services.observability_service import _hash_value
from app.services.security_signals import source_label

_lock = threading.Lock()
_cache = None
_expires = 0


def edge_snapshot():
    global _cache, _expires
    token = os.getenv("CLOUDFLARE_ANALYTICS_TOKEN", "")
    zone = os.getenv("CLOUDFLARE_ZONE_ID", "")
    if not token or not zone:
        return {"status": "not_configured", "events": [], "message": "Cloudflare feed is not connected. Edge-blocked requests are outside application coverage."}
    with _lock:
        if _cache is not None and time.monotonic() < _expires:
            return _cache
        now = dt.datetime.now(dt.timezone.utc)
        query = """query ListFirewallEvents($zoneTag: string, $filter: FirewallEventsAdaptiveFilter_InputObject) {
          viewer { zones(filter: {zoneTag: $zoneTag}) {
            firewallEventsAdaptive(limit: 100, orderBy: [datetime_DESC], filter: $filter) {
              datetime action clientIP source
            }
          }}
        }"""
        try:
            response = httpx.post("https://api.cloudflare.com/client/v4/graphql",
                headers={"Authorization": f"Bearer {token}"}, timeout=6,
                json={"query": query, "variables": {"zoneTag": zone, "filter": {
                    "datetime_geq": (now-dt.timedelta(hours=24)).isoformat(), "datetime_leq": now.isoformat()}}})
            response.raise_for_status()
            body = response.json()
            zones = (body.get("data") or {}).get("viewer", {}).get("zones", [])
            if body.get("errors") or not zones:
                raise ValueError("Cloudflare query unavailable")
            events = zones[0]["firewallEventsAdaptive"]
            _cache = {"status": "connected", "checkedAt": now.isoformat(),
                "message": "Latest 100 sampled Cloudflare security events from the last 24 hours. This is not a complete request count.",
                "events": [{"time": e["datetime"], "action": e["action"], "ruleSource": e["source"],
                    "source": source_label(_hash_value(f"network:{e['clientIP']}")) if e.get("clientIP") else "Unknown source"} for e in events]}
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            _cache = {"status": "unavailable", "events": [], "message": "Cloudflare could not be read. Check the token, zone permissions and plan access; application monitoring continues."}
        _expires = time.monotonic() + 60
        return _cache

"""Explainable, source-grouped signals; none of these establish compromise."""
import datetime as dt

from sqlalchemy import func, select

from models import TrafficEvent as E


def source_label(value):
    return f"Source {value[:12]}" if value else "Unknown source"


def alerts(db, start, end):
    # Fixed ten-minute windows keep unrelated failures days apart separate.
    epoch = func.extract("epoch", E.created_at) if db.bind.dialect.name == "postgresql" else func.strftime("%s", E.created_at)
    bucket = func.floor(epoch / 600)
    count = func.count(E.id)
    rules = {
        "auth_failure": (5, 20, "Repeated login failures", "Review login activity and edge rate limits; a shared network can include multiple users."),
        "rate_limited": (20, 100, "Repeated rate limiting", "Check the affected endpoint and traffic baseline before tightening limits."),
        "suspicious_probe": (3, 10, "Sensitive-path scanning", "Review targeted paths and response codes; successful responses need investigation."),
    }
    result = []
    for signal, (threshold, high, title, advice) in rules.items():
        rows = db.execute(select(E.network_hash, bucket.label("window"), count.label("count"),
            func.min(E.created_at), func.max(E.created_at), func.count(func.distinct(E.path)))
            .where(E.created_at >= start, E.created_at < end, E.event_type == "request",
                   E.threat_type == signal, E.network_hash.is_not(None))
            .group_by(E.network_hash, bucket).having(count >= threshold)
            .order_by(count.desc()).limit(100)).all()
        for source, window, hits, first, last, paths in rows:
            result.append({"id": f"{source[:12]}-{signal}-{window}", "source": source_label(source),
                "severity": "high" if hits >= high else "medium", "title": title,
                "count": hits, "firstSeen": first.isoformat(), "lastSeen": last.isoformat(),
                "reason": f"{hits} {signal.replace('_', ' ')} events across {paths} paths in one 10-minute window (threshold: {threshold}).",
                "advice": advice})
    return sorted(result, key=lambda x: (x["severity"] == "high", x["count"]), reverse=True)

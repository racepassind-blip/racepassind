"""Delete expired ticket PDFs from the private ticket bucket."""

from __future__ import annotations

import os
import re
import time
from typing import Any


_RETENTION_KEY = re.compile(r"^tickets/[^/]+/[^/]+/expires-(\d+)/[^/]+/ticket-v\d+\.pdf$")


def handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    import boto3

    bucket = _required_environment("TICKETS_BUCKET")
    now_epoch = int(time.time())
    s3 = boto3.client("s3")
    deleted = 0
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix="tickets/"):
        contents = page.get("Contents") if isinstance(page, dict) else None
        if not isinstance(contents, list):
            continue
        for item in contents:
            key = item.get("Key") if isinstance(item, dict) else None
            if not isinstance(key, str):
                continue
            if key.endswith(".png") or _expired_ticket_key(key, now_epoch):
                s3.delete_object(Bucket=bucket, Key=key)
                deleted += 1
    return {"deleted": deleted}


def _expired_ticket_key(key: str, now_epoch: int) -> bool:
    match = _RETENTION_KEY.fullmatch(key)
    return match is not None and now_epoch >= int(match.group(1))


def _required_environment(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value

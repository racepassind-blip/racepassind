from __future__ import annotations

import sys

from backend.integration import ticket_retention_worker


class FakePaginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kwargs):
        return self.pages


class FakeS3:
    def __init__(self, pages):
        self.pages = pages
        self.deleted = []

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        return FakePaginator(self.pages)

    def delete_object(self, **kwargs):
        self.deleted.append(kwargs)


def test_retention_worker_deletes_due_pdfs_and_legacy_pngs(monkeypatch):
    now = 2_000_000_000
    due = now - 1
    future = now + 1
    s3 = FakeS3([{
        "Contents": [
            {"Key": f"tickets/org-1/event-1/expires-{due}/registration-1/ticket-v1.pdf"},
            {"Key": f"tickets/org-1/event-2/expires-{future}/registration-2/ticket-v1.pdf"},
            {"Key": "tickets/org-1/registration-3/ticket-v1.png"},
        ]
    }])
    monkeypatch.setenv("TICKETS_BUCKET", "tickets")
    monkeypatch.setattr(ticket_retention_worker, "time", type("Clock", (), {"time": staticmethod(lambda: now)}))

    # The handler imports boto3 at runtime; inject the client module through
    # the test module's import path without requiring AWS credentials.
    class Boto3:
        @staticmethod
        def client(name):
            assert name == "s3"
            return s3

    monkeypatch.setitem(sys.modules, "boto3", Boto3)
    result = ticket_retention_worker.handler({}, None)

    assert result == {"deleted": 2}
    assert {item["Key"] for item in s3.deleted} == {
        f"tickets/org-1/event-1/expires-{due}/registration-1/ticket-v1.pdf",
        "tickets/org-1/registration-3/ticket-v1.png",
    }

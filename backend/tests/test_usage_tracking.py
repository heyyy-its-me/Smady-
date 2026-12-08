"""User-scoped, idempotent usage ledger regression tests."""
import os
import sys
from pathlib import Path
from uuid import UUID

import asyncio
from sqlalchemy.dialects import postgresql

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "public",
}.items():
    os.environ.setdefault(key, value)

from usage import record_usage_event  # noqa: E402


class FakeDB:
    def __init__(self): self.statements = []
    async def execute(self, statement): self.statements.append(statement)


def test_usage_is_linked_to_one_user_and_deduped_by_activity_source():
    db = FakeDB()
    user_id = UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb")
    asyncio.run(record_usage_event(db, user_id=user_id, customer_id=None,
        activity_type="leads_generated", source_key="run-123", quantity=42))
    statement = db.statements[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    assert compiled.params["user_id"] == user_id
    assert compiled.params["quantity"] == 42
    conflict = statement._post_values_clause
    assert conflict.constraint_target == "uq_usage_events_activity_source"
    assert "quantity" in conflict.update_values_to_set


def test_negative_usage_quantity_is_clamped_to_zero():
    db = FakeDB()
    asyncio.run(record_usage_event(db, user_id=UUID(int=1), customer_id=None,
        activity_type="emails_sent", source_key="event-1", quantity=-3))
    assert db.statements[0].compile(dialect=postgresql.dialect()).params["quantity"] == 0

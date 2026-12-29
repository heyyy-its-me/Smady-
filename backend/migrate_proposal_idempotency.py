"""Install proposal idempotency indexes after checking for existing collisions.

This reviewed one-off migration is intentionally not run at application startup.
Resolve any reported duplicate keys before retrying it; the script never deletes
or merges proposal records.
"""
import asyncio
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import text

load_dotenv(Path(__file__).parent / ".env")

from database import engine  # noqa: E402


async def main():
    async with engine.begin() as connection:
        result_duplicates = await connection.execute(text(
            "SELECT user_id, request_id FROM public.proposal_results "
            "WHERE request_id IS NOT NULL "
            "GROUP BY user_id, request_id HAVING COUNT(*) > 1 LIMIT 1"
        ))
        if result_duplicates.first():
            raise RuntimeError(
                "Duplicate proposal_results user/request keys exist; reconcile them before migration"
            )

        review_duplicates = await connection.execute(text(
            "SELECT meeting_id FROM public.proposal_review_log "
            "WHERE meeting_id IS NOT NULL "
            "GROUP BY meeting_id HAVING COUNT(*) > 1 LIMIT 1"
        ))
        if review_duplicates.first():
            raise RuntimeError(
                "Duplicate proposal_review_log meeting keys exist; reconcile them before migration"
            )

        await connection.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_proposal_results_user_request "
            "ON public.proposal_results (user_id, request_id) "
            "WHERE request_id IS NOT NULL"
        ))
        await connection.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_proposal_review_log_meeting_id "
            "ON public.proposal_review_log (meeting_id) "
            "WHERE meeting_id IS NOT NULL"
        ))


if __name__ == "__main__":
    asyncio.run(main())

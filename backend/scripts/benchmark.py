"""Run from backend with python -m scripts.benchmark WORKSPACE_SLUG."""
import argparse
import asyncio
import json

from sqlalchemy import select, text
from models.database import ApiSession, api_engine
from models.identity import organizations
from models.tenant import organization_scope
from services.benchmark import benchmark


async def main(slug, days):
    try:
        async with api_engine.connect() as conn:
            org = await conn.scalar(select(organizations.c.id).where(organizations.c.slug == slug))
        if org is None:
            raise SystemExit("Workspace not found")
        with organization_scope(org):
            async with ApiSession() as db:
                await db.execute(text("START TRANSACTION READ ONLY"))
                print(json.dumps(await benchmark(db, days), indent=2))
    finally:
        await api_engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("slug")
    parser.add_argument("--days", type=int, choices=[7, 30, 90, 365], default=30)
    args = parser.parse_args()
    asyncio.run(main(args.slug, args.days))

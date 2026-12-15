"""Regression: the first reads of a fresh install must not race on the default policy.

Found by the spec 005 packaged smoke: two first-page requests on an empty database both saw
no ``policy`` row, both inserted the default, and the loser returned HTTP 500
(``UNIQUE constraint failed: policy.id``). ``get_policy`` now recovers by reading the row
the other request created.
"""

from __future__ import annotations

import asyncio

from hangar.persistence import repositories as repo_store
from hangar.persistence.db import create_all, get_sessionmaker
from hangar.persistence.models import PolicyRow


async def test_get_policy_recovers_when_a_concurrent_request_created_the_row() -> None:
    await create_all()
    sm = get_sessionmaker()
    async with sm() as other:
        await repo_store.save_policy(other, repo_store.default_policy())

    async with sm() as session:
        real_get = session.get
        calls = {"n": 0}

        async def stale_first_read(entity, ident, **kw):
            # get_policy's read and save_policy's read both happen "before" the other
            # request committed, so the insert collides with the row that now exists.
            if entity is PolicyRow and calls["n"] < 2:
                calls["n"] += 1
                return None
            return await real_get(entity, ident, **kw)

        session.get = stale_first_read
        policy = await repo_store.get_policy(session)

    assert policy.id == "default"
    assert calls["n"] == 2


async def test_concurrent_first_reads_all_succeed() -> None:
    await create_all()
    sm = get_sessionmaker()

    async def read() -> str:
        async with sm() as session:
            return (await repo_store.get_policy(session)).id

    assert await asyncio.gather(*(read() for _ in range(8))) == ["default"] * 8

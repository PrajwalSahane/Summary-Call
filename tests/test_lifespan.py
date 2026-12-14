"""Application failures must release the shared database connection budget."""
import asyncio
import importlib

import pytest

from accounting import storage


@pytest.mark.parametrize('failure', [None, 'startup', 'request', 'worker'])
async def test_lifespan_closes_database_even_on_failure(monkeypatch, failure, billing_db):
    main = importlib.import_module('main')
    events = []

    async def initialize():
        events.append('init')
        if failure == 'startup':
            raise RuntimeError('startup')

    async def worker():
        events.append('worker')
        try:
            if failure == 'worker':
                raise RuntimeError('worker')
            await asyncio.Event().wait()
        finally:
            events.append('worker_stopped')

    async def close():
        events.append('close')

    monkeypatch.setattr(main.security, '_secret', lambda: None)
    monkeypatch.setattr(storage, 'initialize', lambda: None)
    monkeypatch.setattr(main.database, 'init_db', initialize)
    monkeypatch.setattr(main.database, 'close_pool', close)
    monkeypatch.setattr(main.billing_service, 'worker', worker)
    from unittest.mock import AsyncMock
    from accounting import durable_jobs
    monkeypatch.setattr(main,'accounting_pool',AsyncMock(return_value=billing_db.pool))
    async def process_worker(pool):
        await asyncio.Event().wait()
    monkeypatch.setattr(durable_jobs,'worker',process_worker)

    async def run():
        async with main.lifespan(main.app):
            await asyncio.sleep(0)
            if failure == 'request':
                raise RuntimeError('request')

    if failure:
        with pytest.raises(RuntimeError, match=failure):
            await run()
    else:
        await run()
    assert events == (['init', 'close'] if failure == 'startup' else
                      ['init', 'worker', 'worker_stopped', 'close'])

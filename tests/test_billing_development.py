from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from accounting import entitlements as ent


@pytest.mark.asyncio
async def test_local_max_preserves_usage_and_processing_caps(monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.delenv('RENDER', raising=False)
    monkeypatch.setenv('BILLING_TEST_FIRM_NAME', 'Test firm')
    monkeypatch.setenv('BILLING_TEST_UNTIL', (now + timedelta(days=1)).isoformat())
    conn = AsyncMock()
    conn.fetchrow.side_effect = [None, {'name': 'Max', 'limits': ent.plan_limits('max')}]
    conn.fetchval.side_effect = ['Test firm', 150, 1]
    result = await ent.status(conn, 7)
    assert result['effective_limit'] == -1
    assert result['remaining_units'] is None
    assert result['used_units'] == 150
    assert result['period_id'] is None
    assert result['provider'] == 'local_testing'
    assert result['operational_limits'] == ent.operational_limits(True)
    conn.execute.assert_not_called()
    assert not ent.development_max_enabled('Other firm', now)
    monkeypatch.setenv('APP_ENV', 'production')
    assert not ent.development_max_enabled('Test firm', now)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('RENDER', 'true')
    assert not ent.development_max_enabled('Test firm', now)
    monkeypatch.delenv('RENDER')
    for expiry in [now.isoformat(), 'invalid', '2027-01-01']:
        monkeypatch.setenv('BILLING_TEST_UNTIL', expiry)
        assert not ent.development_max_enabled('Test firm', now)

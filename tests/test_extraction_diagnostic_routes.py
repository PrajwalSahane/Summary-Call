"""Private evidence follows authorized deletion, never failed/foreign deletion."""
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException
import pytest

import main
from accounting import extraction_diagnostics as diagnostics


@pytest.mark.asyncio
async def test_statement_diagnostics_deleted_only_after_authorized_success(monkeypatch):
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'firm_id': 7}))
    ownership = AsyncMock(side_effect=HTTPException(403, 'Other firm'))
    monkeypatch.setattr(main, '_require_statement_owned', ownership)
    source = AsyncMock(return_value={'file_name': 'billing-source.pdf'})
    monkeypatch.setattr(main.database, 'get_statement_by_id_for_firm', source)
    delete = AsyncMock()
    monkeypatch.setattr(main.database, 'delete_statement', delete)
    cleanup = Mock()
    monkeypatch.setattr(diagnostics, 'delete_source', cleanup)
    with pytest.raises(HTTPException):
        await main.remove_statement(1)
    source.assert_not_awaited()
    delete.assert_not_awaited()
    cleanup.assert_not_called()
    ownership.side_effect = None
    delete.side_effect = ValueError('Posted entries')
    with pytest.raises(HTTPException):
        await main.remove_statement(1)
    cleanup.assert_not_called()
    delete.side_effect = None
    await main.remove_statement(1)
    source.assert_awaited_with(1, 7)
    cleanup.assert_called_once_with('billing-source.pdf')


@pytest.mark.asyncio
async def test_company_diagnostics_survive_accounting_deletion_guard(monkeypatch):
    monkeypatch.setattr(main, '_get_caller_info', AsyncMock(return_value={'firm_id': 7}))
    monkeypatch.setattr(main, '_require_company_owned', AsyncMock())
    delete = AsyncMock(side_effect=ValueError('Company has statements'))
    monkeypatch.setattr(main.database, 'delete_company', delete)
    cleanup = Mock()
    monkeypatch.setattr(diagnostics, 'delete_company', cleanup)
    with pytest.raises(HTTPException):
        await main.remove_company(10)
    cleanup.assert_not_called()
    delete.side_effect = None
    await main.remove_company(10)
    cleanup.assert_called_once_with(10)

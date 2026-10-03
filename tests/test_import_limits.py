import io
import re
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from openpyxl import Workbook

from accounting.imports import bank_import, ImportProblem, MAX_RECORDS


def workbook():
    book = Workbook()
    book.active.append(['Date', 'Narration', 'Debit', 'Credit', 'Balance'])
    book.active.append(['2026-04-01', 'Rent', 100, None, 900])
    book.active.append(['2026-04-02', 'Client', None, 200, 1100])
    target = io.BytesIO()
    book.save(target)
    book.close()
    return target.getvalue()


def replace_sheet(raw, edit):
    target = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as source, ZipFile(target, 'w', ZIP_DEFLATED) as output:
        for item in source.infolist():
            content = source.read(item)
            if item.filename == 'xl/worksheets/sheet1.xml':
                content = edit(content.decode()).encode()
            output.writestr(item, content)
    return target.getvalue()


def test_understated_workbook_dimensions_do_not_drop_transactions():
    raw = replace_sheet(workbook(), lambda text: re.sub(r'<dimension ref="[^"]+"', '<dimension ref="A1:A1"', text))
    result = bank_import(raw, 'bank.xlsx')
    assert [row['Amount'] for row in result['transactions']] == [100, 200]
    assert [row['source_row'] for row in result['transactions']] == [2, 3]


@pytest.mark.parametrize('reference', ['A999999', 'ZZZ1', 'ZZZZZZZZ1'])
def test_forged_cell_bounds_are_rejected_before_grid_allocation(reference):
    raw = replace_sheet(workbook(), lambda text: text.replace('r="A1"', f'r="{reference}"'))
    with pytest.raises(ImportProblem, match='cell is outside'):
        bank_import(raw, 'oversized.xlsx')


def test_workbook_dtd_is_rejected_without_expanding_entities():
    raw = replace_sheet(workbook(), lambda text: '<!DOCTYPE worksheet [<!ENTITY secret "never-expand">]>' + text)
    with pytest.raises(ImportProblem, match='valid XLSX'):
        bank_import(raw, 'entities.xlsx')


def test_missing_workbook_parts_are_an_import_error():
    target = io.BytesIO()
    with ZipFile(target, 'w') as output:
        output.writestr('unrelated.txt', 'synthetic')
    with pytest.raises(ImportProblem, match='valid XLSX'):
        bank_import(target.getvalue(), 'wrong.xlsx')


def test_csv_record_limit_fails_before_validating_all_excess_rows():
    raw = b'Date,Narration,Debit,Credit\n' + b'2026-04-01,Rent,100,\n' * (MAX_RECORDS + 1)
    with pytest.raises(ImportProblem, match='10,000 records'):
        bank_import(raw, 'large.csv')


def test_csv_column_limit_and_errors_remain_bounded():
    with pytest.raises(ImportProblem, match='500 columns'):
        bank_import(b','.join([b'Header'] * 501), 'wide.csv')
    raw = b'Date,Narration,Debit,Credit\n' + b'not-a-date,Rent,100,\n' * 1000
    with pytest.raises(ImportProblem) as error:
        bank_import(raw, 'invalid.csv')
    assert 'row 16:' in str(error.value) and 'row 17:' not in str(error.value)


def test_xlsx_record_limit_counts_across_sheets(monkeypatch):
    from accounting import imports
    monkeypatch.setattr(imports, 'MAX_RECORDS', 1)
    book = Workbook()
    for sheet in [book.active, book.create_sheet()]:
        sheet.append(['Date', 'Narration', 'Debit', 'Credit'])
        sheet.append(['2026-04-01', 'Rent', 100, None])
    target = io.BytesIO()
    book.save(target)
    book.close()
    with pytest.raises(ImportProblem, match='10,000 records'):
        bank_import(target.getvalue(), 'bank.xlsx')


@pytest.mark.asyncio
async def test_request_record_limit_stops_later_matching_and_cleans_sources(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from accounting import processing
    monkeypatch.setattr(processing, 'MAX_RECORDS', 1)
    parser = lambda *_: {'extracted': {}, 'transactions': [{}], 'validation_report': {}}
    match = AsyncMock()
    with pytest.raises(Exception) as error:
        await processing.extract_bank([('one.csv', b'first'), ('two.csv', b'second')], 1, '', str(tmp_path),
                                      AsyncMock(), parser, match, 'synthetic-job')
    assert error.value.status_code == 413
    assert match.await_count == 1
    assert [path.name for path in tmp_path.iterdir()] == ['.storage.lock']

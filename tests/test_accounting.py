import io
from decimal import Decimal
import pytest
from openpyxl import Workbook
from accounting.imports import ImportProblem, bank_import, iso_date, money
from bridge_server import _interpret_tally_import_response


def test_money_rejects_corruption():
    assert money('₹1,23,456.78') == Decimal('123456.78')
    assert money('(100)') == -100
    for x in ['NaN', 'Infinity', '1O0', 'three']:
        with pytest.raises(ImportProblem): money(x)


def test_dates():
    assert iso_date('31/03/2026') == '2026-03-31'
    with pytest.raises(ImportProblem): iso_date('31/02/2026')


def test_bank_csv():
    result = bank_import(b'Date,Narration,Debit,Credit,Balance\n01/04/2026,Rent,100,,900\n02/04/2026,Client,,200,1100\n', 'a.csv')
    assert [r['Type'] for r in result['transactions']] == ['Withdrawal', 'Deposit']
    assert result['transactions'][1]['Amount'] == 200


def test_bank_ambiguous_direction_is_not_guessed():
    with pytest.raises(ImportProblem, match='direction'):
        bank_import(b'Date,Narration,Amount\n01/04/2026,Client,100\n', 'a.csv')


def test_bank_bad_row_is_not_silently_dropped():
    with pytest.raises(ImportProblem, match='row 3'):
        bank_import(b'Date,Narration,Debit,Credit\n01/04/2026,Rent,100,\n02/04/2026,Bad,abc,\n', 'a.csv')


def test_multisheet_bank():
    wb = Workbook(); wb.active.append(['Cover'])
    ws = wb.create_sheet('Bank'); ws.append(['Date', 'Narration', 'Debit', 'Credit']); ws.append(['2026-04-01', 'Rent', 100, 0])
    data = io.BytesIO(); wb.save(data)
    assert len(bank_import(data.getvalue(), 'a.xlsx')['transactions']) == 1


@pytest.mark.parametrize('body', ['', '<RESPONSE><ERRORS>1</ERRORS><CREATED>1</CREATED></RESPONSE>', '<RESPONSE/>', '<html>error</html>'])
def test_bridge_does_not_accept_ambiguous_or_partial_results(body):
    assert _interpret_tally_import_response(200, body, 'vouchers')[0] is False


def test_bridge_accepts_confirmed_import():
    assert _interpret_tally_import_response(200, '<RESPONSE><ERRORS>0</ERRORS><CREATED>1</CREATED></RESPONSE>', 'vouchers')[0]


def test_invalid_workbook_is_an_actionable_import_error():
    with pytest.raises(ImportProblem, match='valid XLSX'):
        bank_import(b'not a workbook', 'bad.xlsx')




def test_bank_journal_blocks_concurrent_and_ambiguous_reposting(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from posting_journal import reserve, finish, lookup, PostingConflict
    xml = '<ENVELOPE><SVCURRENTCOMPANY>Disposable Books</SVCURRENTCOMPANY><VOUCHER REMOTEID="bank-1"><AMOUNT>10.00</AMOUNT></VOUCHER></ENVELOPE>'
    path = tmp_path / 'posting.sqlite3'
    def attempt():
        try:
            return reserve(xml, 'http://127.0.0.1:9000', path)
        except PostingConflict:
            return None
    with ThreadPoolExecutor(max_workers=4) as executor:
        outcomes = list(executor.map(lambda _: attempt(), range(4)))
    winners = [item for item in outcomes if item is not None]
    assert len(winners) == 1
    ticket, cached = winners[0]
    assert cached is None
    finish(ticket, {'ok': False, 'error': 'Synthetic ambiguous result'})
    with pytest.raises(PostingConflict):
        reserve(xml, 'http://127.0.0.1:9000', path)
    assert lookup(xml, 'http://127.0.0.1:9000', path) is None


def test_bank_journal_replays_confirmed_result_without_second_write(tmp_path):
    from posting_journal import reserve, finish, PostingConflict
    xml = '<ENVELOPE><SVCURRENTCOMPANY>Disposable Books</SVCURRENTCOMPANY><VOUCHER REMOTEID="bank-2"><AMOUNT>10.00</AMOUNT></VOUCHER></ENVELOPE>'
    path = tmp_path / 'posting.sqlite3'
    ticket, _ = reserve(xml, 'http://127.0.0.1:9000', path)
    result = {'ok': True, 'data': {'diagnostics': {'created': 1}}}
    finish(ticket, result)
    assert reserve(xml, 'http://127.0.0.1:9000', path) == (None, result)
    with pytest.raises(PostingConflict):
        reserve(xml.replace('10.00', '11.00'), 'http://127.0.0.1:9000', path)

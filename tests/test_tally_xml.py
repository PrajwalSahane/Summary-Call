"""Server-built Tally XML matches the previous browser bytes for the shared fixture."""
import json
from decimal import Decimal
from pathlib import Path

from accounting.bank_posting import validate_xml
from accounting.tally_xml import build_master_xml, build_tally_xml


def test_voucher_xml_matches_the_browser_contract_fixture():
    fixture = json.loads((Path(__file__).parent / 'fixtures/bank_posting_contract.json').read_text())
    options = fixture['options']
    result = build_tally_xml(
        fixture['rows'], parts=options['parts'], tally_company=options['config']['tallyCompany'],
        include_sv_range=options['importOptions']['includeSvRange'],
        party_ledger=options['ledgerDefaults']['partyLedger'],
        bank_ledger=options['ledgerDefaults']['bankLedger'],
        auto_create=options['ledgerDefaults']['autoCreate'],
        statement_from=options['statementFrom'], statement_to=options['statementTo'])
    assert result['bad_date_rows'] == []
    assert result['xml'] == fixture['xml']
    assert result['xml'].count('<VOUCHER ') == len(fixture['rows'])
    assert '<LEDGER NAME=' not in result['xml']


def test_built_voucher_passes_and_a_changed_amount_does_not():
    row = {'id': 1, 'statement_id': 1, 'tx_type': 'Payment', 'direction': 'Withdrawal',
           'amount': Decimal('1.00'), 'tx_date': '2026-04-01', 'narration': 'Entry 1', 'ledger': 'Supplier'}
    xml = build_tally_xml([row], parts='vouchers_only', tally_company='QA Company', bank_ledger='QA Bank')['xml']
    validate_xml(xml, 'QA Company', 1, [row])
    try:
        validate_xml(xml.replace('<AMOUNT>-1.00</AMOUNT>', '<AMOUNT>-1.01</AMOUNT>'), 'QA Company', 1, [row])
    except ValueError:
        return
    raise AssertionError('A changed amount must be rejected')


def test_master_xml_escapes_and_rejects_an_incomplete_ledger():
    xml = build_master_xml(company='A & <Co>', name='A & <LEDGER>"', action='Create',
                           parent='Sundry Creditors', state='A & <State>', opening_balance='90071992547409.93')
    assert 'A &amp; &lt;LEDGER&gt;&quot;' in xml
    assert xml.count('<LEDGER ') == 1
    assert '<LEDSTATENAME>A &amp; &lt;State&gt;</LEDSTATENAME>' in xml
    assert '<OPENINGBALANCE>90071992547409.93</OPENINGBALANCE>' in xml
    altered = build_master_xml(company='Books', name='New Supplier', action='Alter',
                               original_name='Old Supplier', parent='Sundry Creditors')
    assert 'NAME="Old Supplier" ACTION="Alter"' in altered
    assert '<NAME>New Supplier</NAME>' in altered
    try:
        build_master_xml(company='', name='Cash', parent='Cash-in-Hand')
    except ValueError as exc:
        assert 'Company' in str(exc)
    else:
        raise AssertionError('A blank company must be rejected')

"""Tally import XML built once on the server.

Voucher envelopes match the previous browser builder for the same rows and
options. Ledger-master envelopes are a separate import and are never mixed
into a reserved posting batch.
"""
from datetime import date, datetime, timedelta
import re
from xml.sax.saxutils import escape

from pydantic import BaseModel, ConfigDict, Field

from accounting.imports import iso_date


class MasterXmlBody(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    company: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=256)
    action: str = 'Create'
    original_name: str = ''
    parent: str = ''
    gstin: str = ''
    state: str = ''
    opening_balance: str | None = None
    bill_wise: bool = False


PRIMARY_GROUPS = frozenset({
    'Capital Account', 'Loans (Liability)', 'Current Liabilities', 'Suspense A/c',
    'Sundry Creditors', 'Duties & Taxes', 'Provisions',
    'Fixed Assets', 'Investments', 'Current Assets', 'Misc. Expenses (ASSET)',
    'Sundry Debtors', 'Bank Accounts', 'Cash-in-Hand', 'Stock-in-Hand', 'Loans & Advances (Asset)',
    'Sales Accounts', 'Direct Incomes', 'Indirect Incomes',
    'Purchase Accounts', 'Direct Expenses', 'Indirect Expenses',
    'Branch / Divisions', 'Reserves & Surplus', 'Secured Loans', 'Unsecured Loans',
    'Bank OD A/c', 'Deposits (Asset)',
})

_MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
_NAMED_DATE = re.compile(r'^(\d{1,2})-([A-Za-z]{3,9})-(\d{2}|\d{4})$')


def xml_escape(value):
    return escape(str(value or ''), {'"': '&quot;'})


def _master_escape(value):
    return xml_escape(value).replace("'", '&apos;')


def safe_ledger_name(name):
    cleaned = (name or '').strip()
    if cleaned in PRIMARY_GROUPS:
        return f'{cleaned} A/c'
    return cleaned


def infer_ledger_parent(name, bank_parent, party_parent):
    label = (name or '').strip()
    folded = label.lower()
    bank_group = (bank_parent or '').strip() or 'Bank Accounts'
    party_group = (party_parent or '').strip() or 'Sundry Creditors'
    if folded in ('cash', 'petty cash') or 'cash-in-hand' in folded:
        return 'Cash-in-Hand'
    if ('bank' in folded or folded == 'bank account' or ' od ' in folded or ' o/d' in folded or folded.endswith(' bank')):
        return bank_group
    if re.search(r'miscellaneous expenses?', folded):
        return 'Indirect Expenses'
    if re.search(r'(^| )(rent|salary|wage|subscription|hosting|utility|utilities|charges|fees)( |$)', label, re.I) and not re.search(r'income', label, re.I):
        return 'Indirect Expenses'
    if re.search(r'\bexpense\b', label, re.I) and not re.search(r'income', label, re.I):
        return 'Indirect Expenses'
    if re.search(r'income|revenue|\bsales\b|dividend', label, re.I):
        return 'Indirect Incomes'
    if 'interest' in folded and 'income' in folded:
        return 'Indirect Incomes'
    if re.search(r'debtor|customer|receivable', folded) or 'sundry debtors' in folded:
        return 'Sundry Debtors'
    if re.search(r'creditor|supplier|vendor|payable', folded) or 'sundry creditors' in folded:
        return 'Sundry Creditors'
    if re.search(r'dut(y|ies)|\bgst\b|\btds\b|\bcess\b|tax\b', folded):
        return 'Duties & Taxes'
    if re.search(r'loan|borrowing|emi|mortgage', folded):
        return 'Unsecured Loans'
    if re.search(r'capital|partner|drawing|proprietor|promoter', folded):
        return 'Capital Account'
    if re.search(r'fixed asset|equipment|computer|vehicle|furniture', folded):
        return 'Fixed Assets'
    if re.search(r'investment|mutual fund|equity|shares|demat', folded):
        return 'Investments'
    return party_group


def _calendar_ymd(year, month, day):
    try:
        found = date(year, month, day)
    except ValueError:
        return ''
    return f'{found.year:04d}{found.month:02d}{found.day:02d}'


def _excel_serial(serial):
    if not isinstance(serial, int) or not 25000 <= serial <= 120000:
        return ''
    found = date(1899, 12, 30) + timedelta(days=serial)
    if not 1980 <= found.year <= 2100:
        return ''
    return _calendar_ymd(found.year, found.month, found.day)


def tally_ymd(value):
    """Dates accepted by the previous browser builder, as yyyymmdd."""
    if value is None or isinstance(value, bool):
        return ''
    if isinstance(value, (date, datetime)):
        return _calendar_ymd(value.year, value.month, value.day)
    if isinstance(value, int):
        return _excel_serial(value)
    if isinstance(value, float):
        if value != int(value):
            return ''
        return _excel_serial(int(value))
    text = str(value).strip()
    if not text:
        return ''
    if re.fullmatch(r'\d{5,7}', text):
        return _excel_serial(int(text))
    if re.fullmatch(r'\d{8}', text):
        return _calendar_ymd(int(text[:4]), int(text[4:6]), int(text[6:8]))
    match = re.fullmatch(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', text)
    if match:
        return _calendar_ymd(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    match = re.fullmatch(r'(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})', text)
    if match:
        return _calendar_ymd(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    match = re.fullmatch(r'(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2})', text)
    if match:
        return _calendar_ymd(2000 + int(match.group(3)), int(match.group(2)), int(match.group(1)))
    named = _NAMED_DATE.fullmatch(text)
    if named:
        month = next((index for index, name in enumerate(_MONTHS, 1) if name.lower() == named.group(2)[:3].lower()), 0)
        year = int(named.group(3))
        if year < 100:
            year += 2000
        if month:
            return _calendar_ymd(year, month, int(named.group(1)))
    try:
        return iso_date(text).replace('-', '')
    except Exception:
        return ''


def tally_word_date(ymd):
    if not re.fullmatch(r'\d{8}', ymd or ''):
        return ''
    year, month, day = int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])
    if not _calendar_ymd(year, month, day):
        return ''
    return f'{day}-{_MONTHS[month - 1]}-{year}'


def posting_amounts(amount, withdrawal):
    text = str(amount).strip()
    match = re.fullmatch(r'([+-]?)(\d+)(?:\.(\d{1,2}))?', text)
    if not match:
        raise ValueError('A positive bank transaction amount is required')
    cents = int(match.group(2)) * 100 + int((match.group(3) or '').ljust(2, '0'))
    if match.group(1) == '-':
        cents = -cents
    cents = abs(cents)
    if cents <= 0:
        raise ValueError('A positive bank transaction amount is required')
    formatted = f'{cents // 100}.{cents % 100:02d}'
    if withdrawal:
        return f'-{formatted}', formatted, 'Yes', 'No'
    return formatted, f'-{formatted}', 'No', 'Yes'


def _direction(row):
    direction = str(row.get('direction') or '').strip()
    if direction in ('Deposit', 'Withdrawal'):
        return direction
    kind = row.get('tx_type')
    if kind == 'Contra Withdrawal':
        return 'Withdrawal'
    if kind == 'Contra Deposit':
        return 'Deposit'
    if kind == 'Payment':
        return 'Withdrawal'
    if kind == 'Receipt':
        return 'Deposit'
    return ''


def _voucher_type(kind):
    kind = str(kind or 'Payment').strip()
    if kind in ('Contra Deposit', 'Contra Withdrawal'):
        return 'Contra'
    return kind


def bad_date_rows(rows):
    bad = []
    for index, row in enumerate(rows):
        if not tally_ymd(row.get('tx_date')):
            bad.append({'index': index + 1, 'id': row.get('id'), 'sl_no': row.get('sl_no'), 'raw': row.get('tx_date')})
    return bad


def build_tally_xml(rows, *, parts='all', tally_company='', include_sv_range=True,
                    party_ledger='', bank_ledger='', party_parent='Sundry Creditors',
                    bank_parent='Bank Accounts', auto_create=False, existing_ledgers=None,
                    statement_from=None, statement_to=None):
    """Return ``{'xml', 'bad_date_rows'}`` using the browser builder's bytes."""
    include_masters = parts != 'vouchers_only'
    include_vouchers = parts != 'masters_only'
    messages = []
    party_names, bank_names = [], []
    seen_party, seen_bank = set(), set()
    for row in rows:
        party = safe_ledger_name((row.get('ledger') or '').strip() or party_ledger)
        bank = safe_ledger_name((row.get('_bankLedger') or '').strip() or bank_ledger)
        if party and party not in seen_party:
            seen_party.add(party)
            party_names.append(party)
        if bank and bank not in seen_bank:
            seen_bank.add(bank)
            bank_names.append(bank)
        if not include_vouchers:
            continue
        direction = _direction(row)
        if not direction:
            raise ValueError(f"Select Debit or Credit for transaction {row.get('id')} before posting.")
        party_amount, bank_amount, party_debit, bank_debit = posting_amounts(row.get('amount'), direction == 'Withdrawal')
        kind = _voucher_type(row.get('tx_type'))
        ymd = tally_ymd(row.get('tx_date'))
        remote_id = f"pvs-stmt{row.get('statement_id') or 0}-tx{row.get('id')}"
        messages.append(
            '      <TALLYMESSAGE xmlns:UDF="TallyUDF">\n'
            f'        <VOUCHER VCHTYPE="{xml_escape(kind)}" ACTION="Create" OBJVIEW="Accounting Voucher View" REMOTEID="{xml_escape(remote_id)}">\n'
            f'          <DATE>{ymd}</DATE>\n'
            f'          <EFFECTIVEDATE>{ymd}</EFFECTIVEDATE>\n'
            f'          <NARRATION>{xml_escape(row.get("narration") or "")}</NARRATION>\n'
            f'          <VOUCHERTYPENAME>{xml_escape(kind)}</VOUCHERTYPENAME>\n'
            f'          <PARTYLEDGERNAME>{xml_escape(party)}</PARTYLEDGERNAME>\n'
            f'          <REMOTEID>{xml_escape(remote_id)}</REMOTEID>\n'
            f'          <GUID>{xml_escape(remote_id)}</GUID>\n'
            '          <ALLLEDGERENTRIES.LIST>\n'
            f'            <LEDGERNAME>{xml_escape(party)}</LEDGERNAME>\n'
            f'            <ISDEEMEDPOSITIVE>{party_debit}</ISDEEMEDPOSITIVE>\n'
            f'            <AMOUNT>{party_amount}</AMOUNT>\n'
            '          </ALLLEDGERENTRIES.LIST>\n'
            '          <ALLLEDGERENTRIES.LIST>\n'
            f'            <LEDGERNAME>{xml_escape(bank)}</LEDGERNAME>\n'
            f'            <ISDEEMEDPOSITIVE>{bank_debit}</ISDEEMEDPOSITIVE>\n'
            f'            <AMOUNT>{bank_amount}</AMOUNT>\n'
            '          </ALLLEDGERENTRIES.LIST>\n'
            '        </VOUCHER>\n'
            '      </TALLYMESSAGE>'
        )
    dates = [tally_ymd(row.get('tx_date')) for row in rows]
    dates.extend(tally_ymd(value) for value in (statement_from, statement_to))
    dates = [item for item in dates if item]
    static = []
    if (tally_company or '').strip():
        static.append(f'        <SVCURRENTCOMPANY>{xml_escape(tally_company.strip())}</SVCURRENTCOMPANY>')
    if include_sv_range and dates:
        static.append(f'        <SVFROMDATE>{tally_word_date(min(dates))}</SVFROMDATE>')
        static.append(f'        <SVTODATE>{tally_word_date(max(dates))}</SVTODATE>')
    if static:
        desc = '    <DESC>\n      <STATICVARIABLES>\n' + '\n'.join(static) + '\n      </STATICVARIABLES>\n    </DESC>'
    else:
        desc = '    <DESC></DESC>'
    masters = []
    if auto_create and include_masters:
        known = {str(item.get('name') if isinstance(item, dict) else item).strip().lower() for item in (existing_ledgers or [])}
        for name, parent in [(item, infer_ledger_parent(item, bank_parent, party_parent)) for item in [*bank_names, *party_names]]:
            if not name or name.lower() in known:
                continue
            known.add(name.lower())
            masters.append(
                '      <TALLYMESSAGE xmlns:UDF="TallyUDF">\n'
                f'        <LEDGER NAME="{xml_escape(name)}" ACTION="Create">\n'
                f'          <NAME>{xml_escape(name)}</NAME>\n'
                f'          <PARENT>{xml_escape(parent)}</PARENT>\n'
                '        </LEDGER>\n'
                '      </TALLYMESSAGE>'
            )
    master_block = ('\n'.join(masters) + '\n') if masters else ''
    voucher_block = '\n'.join(messages)
    data = f'{master_block if include_masters else ""}{voucher_block if include_vouchers else ""}'
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ENVELOPE>\n'
        '  <HEADER>\n'
        '    <VERSION>1</VERSION>\n'
        '    <TALLYREQUEST>Import</TALLYREQUEST>\n'
        '    <TYPE>Data</TYPE>\n'
        '    <ID>Vouchers</ID>\n'
        '  </HEADER>\n'
        '  <BODY>\n'
        f'{desc}\n'
        '    <DATA>\n'
        f'{data}\n'
        '    </DATA>\n'
        '  </BODY>\n'
        '</ENVELOPE>'
    )
    return {'xml': xml, 'bad_date_rows': bad_date_rows(rows)}


def build_master_xml(*, company, name, action='Create', original_name='', parent='',
                     gstin='', state='', opening_balance=None, bill_wise=False):
    """Ledger master envelope previously built in the browser."""
    company, name = (company or '').strip(), (name or '').strip()
    if not company or not name:
        raise ValueError('Company and master name are required')
    if action not in ('Create', 'Alter'):
        raise ValueError('Unsupported action')
    if action == 'Alter' and not (original_name or '').strip():
        raise ValueError('Choose an existing master to edit')
    if not (parent or '').strip():
        raise ValueError('Select a ledger group')
    if gstin and not re.fullmatch(r'\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]', gstin):
        raise ValueError('GSTIN format is invalid')
    fields = f'<NAME>{_master_escape(name)}</NAME><PARENT>{_master_escape(parent)}</PARENT><ISBILLWISEON>{"Yes" if bill_wise else "No"}</ISBILLWISEON>'
    if gstin:
        fields += f'<PARTYGSTIN>{_master_escape(gstin)}</PARTYGSTIN>'
    if state:
        fields += f'<LEDSTATENAME>{_master_escape(state)}</LEDSTATENAME>'
    if opening_balance not in ('', None):
        text = str(opening_balance).strip()
        match = re.fullmatch(r'([+-]?)(\d+)(?:\.(\d{1,2}))?', text)
        if not match:
            raise ValueError('Use an amount with at most two decimal places')
        cents = int(match.group(2)) * 100 + int((match.group(3) or '').ljust(2, '0'))
        if match.group(1) == '-':
            cents = -cents
        sign = '-' if cents < 0 else ''
        cents = abs(cents)
        fields += f'<OPENINGBALANCE>{sign}{cents // 100}.{cents % 100:02d}</OPENINGBALANCE>'
    label = original_name if action == 'Alter' else name
    return (
        '<?xml version="1.0" encoding="UTF-8"?><ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>'
        '<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES>'
        f'<SVCURRENTCOMPANY>{_master_escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA>'
        f'<TALLYMESSAGE><LEDGER NAME="{_master_escape(label)}" ACTION="{action}">{fields}</LEDGER></TALLYMESSAGE>'
        '</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>'
    )


def posting_options_from_account(account, company, statement, *, include_sv_range=True):
    """Options for the voucher envelope stored on a posting batch."""
    return {
        'parts': 'vouchers_only',
        'tally_company': company,
        'include_sv_range': include_sv_range,
        'bank_ledger': account['tally_ledger'],
        'statement_from': statement.get('from_date'),
        'statement_to': statement.get('to_date'),
    }

"""Deterministic tabular imports. Invalid financial cells never silently become zero."""
import csv
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import ZipFile, BadZipFile
from contextlib import closing

from defusedxml.ElementTree import iterparse, ParseError
from defusedxml.common import DefusedXmlException

MAX_RECORDS = 10_000
MAX_SOURCE_ROWS = 100_000
MAX_COLUMNS = 500
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_EXPANDED_BYTES = 150 * 1024 * 1024


class ImportProblem(ValueError):
    pass


def money(value, default='0'):
    if value is None or str(value).strip() in ('', '-', '—'):
        value = default
    text = re.sub(r'^(?:₹|INR|Rs\.?)\s*', '', str(value).strip().replace(',', ''), flags=re.I)
    text = re.sub(r'\s*(?:INR|Rs\.?)$', '', text, flags=re.I).replace('₹', '').strip()
    negative = text.startswith('(') and text.endswith(')')
    text = re.sub(r'\s*(Cr|Dr)\.?$', '', text, flags=re.I).strip('() ')
    try:
        amount = Decimal(text)
        if not amount.is_finite():
            raise InvalidOperation
        if amount != amount.quantize(Decimal('.01')):
            raise ImportProblem('Use an amount with at most two decimal places')
        return (-amount if negative else amount).quantize(Decimal('.01'))
    except (InvalidOperation, ValueError):
        raise ImportProblem(f'Invalid amount: {str(value)[:60]}') from None


def quantity(value):
    try:
        number = Decimal(str(value or 0).replace(',', ''))
        if not number.is_finite(): raise InvalidOperation
        return number
    except InvalidOperation:
        raise ImportProblem('Invalid quantity or unit rate') from None


DAY_FIRST_FORMATS = ('%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d/%m/%y', '%d-%m-%y', '%d.%m.%y')
MONTH_FIRST_FORMATS = ('%m/%d/%Y', '%m-%d-%Y', '%m.%d.%Y', '%m/%d/%y', '%m-%d-%y', '%m.%d.%y')
NAMED_FORMATS = ('%d-%b-%Y', '%d %b %Y', '%d-%b-%y', '%d %b %y', '%d %B %Y', '%d-%B-%Y', '%d %B %y',
                 '%b %d %Y', '%B %d %Y', '%b-%d-%Y', '%d/%b/%Y', '%d/%b/%y')
_NUMERIC_CELL_DATE = re.compile(r'^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{2}|\d{4})(?:[ T].*)?$')


def column_day_first(values):
    """Decide a whole column's numeric date order; DD/MM unless MM/DD is proven."""
    first_big = second_big = False
    for value in values:
        if isinstance(value, (date, datetime, int, float)):
            continue
        match = _NUMERIC_CELL_DATE.match(str(value or ''))
        if match:
            first, second = int(match[1]), int(match[2])
            first_big |= first > 12
            second_big |= second > 12 and first <= 12
    return not (second_big and not first_big)


def iso_date(value, day_first=True):
    if isinstance(value, (date, datetime)):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Excel serial date (only real numeric cells, never numeric text).
        if value == int(value) and 30000 <= value <= 60000:
            return (date(1899, 12, 30) + timedelta(days=int(value))).strftime('%Y-%m-%d')
        raise ImportProblem(f'Invalid date: {str(value)[:60]} (use DD/MM/YYYY or YYYY-MM-DD)')
    text = str(value or '').strip()
    clean = re.sub(r'(?<=\d)(?:st|nd|rd|th)\b', '', text, flags=re.I)
    clean = re.sub(r'\s*,\s*', ' ', clean).strip()
    clean = re.sub(r'\s+', ' ', clean)
    time_less = re.sub(r'(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:\s*[AP]M)?(?:Z|[+-]\d{2}:?\d{2})?)$', '', clean, flags=re.I)
    numeric = MONTH_FIRST_FORMATS if not day_first else DAY_FIRST_FORMATS
    for candidate in dict.fromkeys((clean, time_less)):
        for fmt in ('%Y-%m-%d', '%Y%m%d', '%Y/%m/%d', *numeric, *NAMED_FORMATS):
            try:
                return datetime.strptime(candidate, fmt).strftime('%Y-%m-%d')
            except ValueError:
                pass
    for fmt in ():
        try:
            return datetime.strptime(text, fmt).strftime('%Y-%m-%d')
        except ValueError:
            pass
    raise ImportProblem(f'Invalid date: {text[:60]} (use DD/MM/YYYY or YYYY-MM-DD)')


def key(value):
    return re.sub(r'[^a-z0-9]', '', str(value or '').lower())


def _check_workbook(raw):
    """Reject XML bombs and false dimensions before openpyxl allocates a grid."""
    from openpyxl.utils.cell import column_index_from_string
    namespace = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    rows = cells = row_cells = sheets_count = 0
    with ZipFile(io.BytesIO(raw)) as archive:
        if sum(part.file_size for part in archive.infolist()) > MAX_EXPANDED_BYTES:
            raise ImportProblem('Workbook expands beyond the 150 MB limit')
        for part in archive.infolist():
            if not part.filename.endswith('.xml'):
                continue
            with archive.open(part) as source:
                root = None
                for event, element in iterparse(source, events=('start', 'end'), forbid_dtd=True):
                    if event == 'start':
                        if root is None:
                            root = element
                        if element.tag == namespace + 'sheet':
                            sheets_count += 1
                            if sheets_count > 50:
                                raise ImportProblem('Limit each workbook to 50 sheets')
                        if element.tag == namespace + 'row':
                            rows += 1
                            row_cells = 0
                            if rows > MAX_SOURCE_ROWS or not 1 <= int(element.get('r', rows)) <= MAX_SOURCE_ROWS:
                                raise ImportProblem('Limit each workbook to 100,000 source rows')
                        if element.tag == namespace + 'c':
                            cells += 1
                            row_cells += 1
                            if row_cells > MAX_COLUMNS:
                                raise ImportProblem('Limit each sheet to 500 columns')
                            reference = element.get('r')
                            if reference:
                                match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,5})', reference)
                                if not match or int(match[2]) > MAX_SOURCE_ROWS or column_index_from_string(match[1]) > MAX_COLUMNS:
                                    raise ImportProblem('Workbook cell is outside the 100,000 row / 500 column limit')
                            if cells > 1_000_000:
                                raise ImportProblem('Limit each workbook to 1,000,000 source cells')
                    else:
                        element.clear()
                        root.clear()


def sheets(raw, filename):
    """Yield rows lazily; the caller closes this generator even when a limit fails."""
    ext = Path(filename).suffix.lower()
    if ext == '.csv':
        text = None
        if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
            text = raw.decode('utf-16')
        elif b'\x00' in raw[:400]:
            head = raw[:400]
            text = raw.decode('utf-16-le' if head[1::2].count(0) > head[0::2].count(0) else 'utf-16-be')
        if text is None:
            try:
                text = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = raw.decode('cp1252')
        text = text.lstrip('\ufeff')
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=',;\t|')
        except csv.Error:
            dialect = csv.excel
        first_line = text.split('\n', 1)[0]
        counts = {d: first_line.count(d) for d in (',', ';', '\t', '|')}
        best = max(counts, key=counts.get)
        if counts[best] and counts.get(dialect.delimiter, 0) < counts[best]:
            class _Detected(csv.excel):
                delimiter = best
            dialect = _Detected
        yield 'CSV', csv.reader(io.StringIO(text), dialect)
        return
    if ext == '.xlsx':
        from openpyxl import load_workbook
        try:
            _check_workbook(raw)
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        except ImportProblem:
            raise
        except (BadZipFile, KeyError, ValueError, ParseError, DefusedXmlException):
            raise ImportProblem('This is not a valid XLSX workbook') from None
        try:
            for ws in wb.worksheets:
                # Actual cell bounds were checked above. Producer-supplied dimensions
                # may understate the sheet and would silently discard transactions.
                ws.reset_dimensions()
                yield ws.title, ws.iter_rows(values_only=True)
        finally:
            wb.close()
        return
    if ext == '.xls':
        try:
            import xlrd
        except ImportError:
            raise ImportProblem('Legacy XLS support requires xlrd; save as XLSX or CSV until it is installed') from None
        try:
            wb = xlrd.open_workbook(file_contents=raw, on_demand=True)
        except xlrd.XLRDError as exc:
            raise ImportProblem('This is not a valid legacy XLS workbook') from exc
        try:
            if wb.nsheets > 50:
                raise ImportProblem('Limit each workbook to 50 sheets')
            for index in range(wb.nsheets):
                ws = wb.sheet_by_index(index)
                if ws.nrows > MAX_SOURCE_ROWS or ws.ncols > MAX_COLUMNS:
                    raise ImportProblem('Sheet exceeds 100,000 rows or 500 columns')
                yield ws.name, ([xlrd.xldate_as_datetime(c.value, wb.datemode) if c.ctype == xlrd.XL_CELL_DATE else c.value
                                for c in row] for row in ws.get_rows())
                wb.unload_sheet(index)
        finally:
            wb.release_resources()
        return
    raise ImportProblem('Use CSV, XLSX or XLS')


ALIASES = {
    'date': ('date', 'transactiondate', 'txndate', 'trandate', 'transdate', 'txndt', 'trandt', 'transactiondt', 'valuedate', 'valuedt', 'postingdate', 'bookingdate'),
    'description': ('description', 'narration', 'particulars', 'transactiondetails', 'details', 'remarks', 'transactionremarks', 'transactiondescription', 'narrative', 'remark', 'memo', 'memodetails'),
    'debit': ('debit', 'debitamount', 'debitamt', 'debitinr', 'dramount', 'dramt', 'withdrawal', 'withdrawals', 'withdrawalamount', 'withdrawalamt', 'withdrawalinr', 'withdrawalamtinr', 'paidout', 'withdrawalamtdr', 'outgoing', 'moneyout'),
    'credit': ('credit', 'creditamount', 'creditamt', 'creditinr', 'cramount', 'cramt', 'deposit', 'deposits', 'depositamount', 'depositamt', 'depositinr', 'depositamtinr', 'paidin', 'depositamtcr', 'incoming', 'moneyin'),
    'amount': ('amount', 'transactionamount', 'amountinr', 'txnamount', 'amt'),
    'direction': ('type', 'direction', 'drcr', 'debitcredit', 'crdr', 'drcrindicator', 'transactiontype'),
    'balance': ('balance', 'closingbalance', 'runningbalance', 'balanceinr', 'ledgerbalance', 'availablebalance', 'closingbal', 'balanceamt', 'balanceamount'),
    'reference': ('reference', 'referenceno', 'referencenumber', 'chequeno', 'chqrefno', 'chqno', 'refno', 'chequerefno', 'refchqno', 'utr', 'transactionid'),
}
BALANCE_ROW = re.compile(r'^\s*(?:opening\s+balance|balance\s+b/?f|brought\s+forward|b/f|closing\s+balance|carried\s+forward|c/f|balance\s+c/?f)\b', re.I)
HEADER_SCAN_ROWS = 50
EXTENDED_HEADER_SCAN_ROWS = 100


def columns(row, aliases):
    cells = [key(c) for c in row]
    return {name: next((i for alias in opts for i, c in enumerate(cells) if c == alias), None) for name, opts in aliases.items()}


def bank_import(raw, filename):
    if len(raw) > MAX_FILE_BYTES:
        raise ImportProblem('File exceeds 25 MiB')
    with closing(sheets(raw, filename)) as source:
        return _bank_rows(source)


def _blank(value):
    return value is None or str(value).strip() in ('', '-', '—')


def _marker(value):
    match = re.search(r'\b(Dr|Cr)\.?\s*$', str(value or ''), re.I)
    return None if not match else ('Withdrawal' if match[1].lower() == 'dr' else 'Deposit')


def _physical_order(transactions):
    """Keep source order for same-day rows: oldest-first as-is, newest-first reversed."""
    dates = [tx['Date'] for tx in transactions]
    if all(a <= b for a, b in zip(dates, dates[1:])):
        return transactions, 'physical'
    if all(a >= b for a, b in zip(dates, dates[1:])):
        return transactions[::-1], 'reversed_physical'
    return sorted(transactions, key=lambda tx: tx['Date']), 'date_sorted'


def _tabular_summary(transactions):
    def signed(tx):
        return tx['Amount'] if tx['Type'] == 'Deposit' else -tx['Amount']
    summary = {'total_debits': sum((tx['Amount'] for tx in transactions if tx['Type'] == 'Withdrawal'), Decimal('0.00')),
               'total_credits': sum((tx['Amount'] for tx in transactions if tx['Type'] == 'Deposit'), Decimal('0.00')),
               'opening_balance': None, 'closing_balance': None}
    if transactions and transactions[0].get('Balance') is not None:
        summary['opening_balance'] = transactions[0]['Balance'] - signed(transactions[0])
    if transactions and transactions[-1].get('Balance') is not None:
        summary['closing_balance'] = transactions[-1]['Balance']
    return summary


def _bank_rows(source):
    pending = []
    errors = []
    source_rows = 0
    coverage = []
    identities, currencies = set(), set()
    opening_balances = []
    for sheet, rows in source:
        mapping = None
        nonempty = False
        coverage.append({"sheet":sheet,"parsed":False,"rows":0})
        account_column = currency_column = None
        sheet_pending = []
        # A deeper header search is safe only while no earlier sheet produced a table.
        scan_limit = HEADER_SCAN_ROWS if any(item['parsed'] for item in coverage[:-1]) else EXTENDED_HEADER_SCAN_ROWS
        def cell(row, name):
            i = mapping[name]
            return row[i] if i is not None and i < len(row) else None
        for n, row in enumerate(rows, 1):
            source_rows += 1
            nonempty = nonempty or any(str(c or '').strip() for c in row)
            coverage[-1]['nonempty'] = nonempty
            if source_rows > MAX_SOURCE_ROWS or len(row) > MAX_COLUMNS:
                raise ImportProblem('Import exceeds 100,000 source rows or 500 columns')
            if mapping is None:
                if n > scan_limit:
                    continue
                cols = columns(row, ALIASES)
                if cols['date'] is not None and cols['description'] is not None and any(cols[x] is not None for x in ('amount', 'credit', 'debit')):
                    mapping = cols
                    coverage[-1].update(parsed=True,header_row=n)
                    account_column=next((i for i,v in enumerate(row) if key(v) in ('account','accountnumber','accountno')),None)
                    currency_column=next((i for i,v in enumerate(row) if key(v) in ('currency','currencycode')),None)
                continue
            if not any(str(c or '').strip() for c in row):
                continue
            if account_column is not None and account_column<len(row) and str(row[account_column] or '').strip():
                identities.add(str(row[account_column]).strip())
            if currency_column is not None and currency_column<len(row) and str(row[currency_column] or '').strip():
                currencies.add(str(row[currency_column]).strip().upper())
            desc = str(cell(row, 'description') or '').strip()
            if key(cell(row, 'date')) in ALIASES['date']:
                continue
            values_blank = all(_blank(cell(row, name)) for name in ('debit', 'credit', 'amount'))
            if BALANCE_ROW.search(desc) and values_blank:
                # Dated or undated opening/closing rows carry a balance, never a transaction.
                if re.search(r'opening|brought|b/?f', desc, re.I) and not _blank(cell(row, 'balance')):
                    try:
                        opening_balances.append(money(cell(row, 'balance')))
                    except ImportProblem as exc:
                        errors.append(f'{sheet} row {n}: {exc}')
                continue
            if not cell(row, 'date') and re.search(r'opening|closing|total|brought forward|carried forward', desc, re.I):
                continue
            if _blank(cell(row, 'date')) and desc and values_blank and _blank(cell(row, 'balance')) and sheet_pending:
                # Wrapped narration continuation of the previous transaction.
                sheet_pending[-1]['desc'] += ' ' + desc
                continue
            if len(pending) + len(sheet_pending) >= MAX_RECORDS:
                raise ImportProblem('Limit each import to 10,000 records')
            sheet_pending.append({'sheet': sheet, 'n': n, 'raw_date': cell(row, 'date'), 'desc': desc,
                                  'debit': cell(row, 'debit'), 'credit': cell(row, 'credit'), 'amount': cell(row, 'amount'),
                                  'direction': cell(row, 'direction'), 'balance': cell(row, 'balance'), 'reference': cell(row, 'reference')})
        pending.extend(sheet_pending)
    transactions = []
    day_first = {}
    for sheet in {item['sheet'] for item in pending}:
        day_first[sheet] = column_day_first(item['raw_date'] for item in pending if item['sheet'] == sheet)
    signed_sheets = set()
    for item in pending:
        try:
            if not _blank(item['amount']) and money(item['amount']) < 0:
                signed_sheets.add(item['sheet'])
        except ImportProblem:
            pass
    for item in pending:
        sheet, n, desc = item['sheet'], item['n'], item['desc']
        try:
            dt = iso_date(item['raw_date'], day_first=day_first[sheet])
            debit, credit = money(item['debit']), money(item['credit'])
            if debit < 0 or credit < 0 or (debit and credit):
                raise ImportProblem('Debit and credit must be nonnegative, with only one populated')
            if debit or credit:
                amount, direction = (debit, 'Withdrawal') if debit else (credit, 'Deposit')
            else:
                amount = money(item['amount'])
                direction_text = key(item['direction'])
                suffix = _marker(item['amount'])
                if direction_text in ('dr', 'debit', 'withdrawal', 'payment', 'd'):
                    direction = 'Withdrawal'
                elif direction_text in ('cr', 'credit', 'deposit', 'receipt', 'c'):
                    direction = 'Deposit'
                elif suffix:
                    if amount < 0:
                        raise ImportProblem('Amount has both a minus sign and a Dr/Cr marker')
                    direction = suffix
                elif amount < 0:
                    direction = 'Withdrawal'
                elif sheet in signed_sheets:
                    # The column visibly uses signs (negatives present): positive = credit.
                    direction = 'Deposit'
                else:
                    raise ImportProblem('Amount needs an explicit debit/credit direction')
                amount = abs(amount)
            if not amount:
                raise ImportProblem('Zero-value transaction')
            if not desc:
                raise ImportProblem('Missing narration')
            balance = item['balance']
            balance = None if balance in (None, '') else money(balance)
            if balance is not None and re.search(r'dr\.?$', str(item['balance']), re.I):
                balance = -abs(balance)
            next(c for c in coverage if c['sheet'] == sheet)['rows'] += 1
            transactions.append({'Date': dt, 'Description': desc, 'Amount': amount, 'Balance': balance, 'Type': direction, 'Suggested_VoucherType': 'Receipt' if direction == 'Deposit' else 'Payment', 'Reference_Number': str(item['reference'] or ''), 'Clean_Entity_Name': desc, 'source_sheet': sheet, 'source_row': n})
        except ImportProblem as exc:
            errors.append(f'{sheet} row {n}: {exc}')
            if len(errors) >= 15:
                raise ImportProblem('Fix these rows before importing: ' + '; '.join(errors)) from None
    if currencies - {'INR','₹'}:
        raise ImportProblem('Only INR statements are supported; split or convert the source outside this application')
    if len(identities)>1 or sum(item['rows']>0 for item in coverage)>1:
        raise ImportProblem('Import one bank account and transaction sheet per statement; split this workbook')
    if errors:
        raise ImportProblem('Fix these rows before importing: ' + '; '.join(errors[:15]))
    if not transactions:
        raise ImportProblem('No bank transactions found. Include Date, Narration, Debit/Credit or Amount + Type headers.')
    transactions, order = _physical_order(transactions)
    from AI.statement_math_validator import validate_and_autocorrect
    result = validate_and_autocorrect(transactions, {}, enable_autocorrect=False)
    if order == 'date_sorted' and result['report'].get('status') == 'FAILED':
        # Mixed same-day ordering: never reorder into a balance chain we cannot prove.
        pass
    summary = _tabular_summary(result['transactions'])
    if opening_balances:
        if summary['opening_balance'] is not None and opening_balances[0] != summary['opening_balance']:
            errors.append('Opening balance row does not match the first running balance')
            raise ImportProblem('Fix these rows before importing: ' + '; '.join(errors))
        summary['opening_balance'] = opening_balances[0]
    report = result['report']
    report['sheet_coverage'] = coverage
    report['tabular_context_required'] = True
    report['transaction_order'] = order
    report['extracted_summary'] = {k: v for k, v in summary.items() if v is not None}
    from accounting.extraction_review import tabular_review
    report['review'] = tabular_review(summary, balances_verified=all(tx.get('Balance') is not None for tx in result['transactions']))
    return {'extracted': {'Currency':'INR' if currencies else '', 'Account_Number':next(iter(identities),''), 'Statement_from_date': transactions[0]['Date'], 'Statement_to_date': transactions[-1]['Date']}, 'transactions': result['transactions'], 'validation_report': report}

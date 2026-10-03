"""Deterministic tabular imports. Invalid financial cells never silently become zero."""
import csv
import io
import re
from datetime import date, datetime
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
    text = str(value).strip().replace(',', '').replace('₹', '').replace('INR', '').strip()
    negative = text.startswith('(') and text.endswith(')')
    text = re.sub(r'\s*(Cr|Dr)\.?$', '', text, flags=re.I).strip('() ')
    try:
        amount = Decimal(text)
        if not amount.is_finite():
            raise InvalidOperation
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


def iso_date(value):
    if isinstance(value, (date, datetime)):
        return value.strftime('%Y-%m-%d')
    text = str(value or '').strip()
    for fmt in ('%Y-%m-%d', '%Y%m%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d-%b-%Y', '%d %b %Y', '%d/%m/%y', '%d-%m-%y', '%Y-%m-%d %H:%M:%S'):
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
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('cp1252')
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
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
    'date': ('date', 'transactiondate', 'txndate', 'valuedate', 'postingdate'),
    'description': ('description', 'narration', 'particulars', 'transactiondetails', 'details', 'remarks', 'memo', 'memodetails'),
    'debit': ('debit', 'debitamount', 'withdrawal', 'withdrawals', 'withdrawalamount', 'paidout', 'withdrawalamtdr', 'outgoing', 'moneyout'),
    'credit': ('credit', 'creditamount', 'deposit', 'deposits', 'depositamount', 'paidin', 'depositamtcr', 'incoming', 'moneyin'),
    'amount': ('amount', 'transactionamount'),
    'direction': ('type', 'direction', 'drcr', 'debitcredit', 'crdr'),
    'balance': ('balance', 'closingbalance', 'runningbalance', 'balanceinr', 'ledgerbalance', 'availablebalance'),
    'reference': ('reference', 'referenceno', 'referencenumber', 'chequeno', 'chqrefno', 'utr'),
}


def columns(row, aliases):
    cells = [key(c) for c in row]
    return {name: next((i for alias in opts for i, c in enumerate(cells) if c == alias), None) for name, opts in aliases.items()}


def bank_import(raw, filename):
    if len(raw) > MAX_FILE_BYTES:
        raise ImportProblem('File exceeds 25 MiB')
    with closing(sheets(raw, filename)) as source:
        return _bank_rows(source)


def _bank_rows(source):
    transactions = []
    errors = []
    source_rows = 0
    for sheet, rows in source:
        mapping = None
        def cell(row, name):
            i = mapping[name]
            return row[i] if i is not None and i < len(row) else None
        for n, row in enumerate(rows, 1):
            source_rows += 1
            if source_rows > MAX_SOURCE_ROWS or len(row) > MAX_COLUMNS:
                raise ImportProblem('Import exceeds 100,000 source rows or 500 columns')
            if mapping is None:
                if n > 50:
                    break
                cols = columns(row, ALIASES)
                if cols['date'] is not None and cols['description'] is not None and any(cols[x] is not None for x in ('amount', 'credit', 'debit')):
                    mapping = cols
                continue
            if not any(str(c or '').strip() for c in row):
                continue
            desc = str(cell(row, 'description') or '').strip()
            if key(cell(row, 'date')) in ALIASES['date']:
                continue
            if not cell(row, 'date') and re.search(r'opening|closing|total|brought forward|carried forward', desc, re.I):
                continue
            if len(transactions) >= MAX_RECORDS:
                raise ImportProblem('Limit each import to 10,000 records')
            try:
                dt = iso_date(cell(row, 'date'))
                debit, credit = money(cell(row, 'debit')), money(cell(row, 'credit'))
                if debit < 0 or credit < 0 or (debit and credit):
                    raise ImportProblem('Debit and credit must be nonnegative, with only one populated')
                if debit or credit:
                    amount, direction = (debit, 'Withdrawal') if debit else (credit, 'Deposit')
                else:
                    amount = money(cell(row, 'amount'))
                    direction_text = key(cell(row, 'direction'))
                    if direction_text in ('dr', 'debit', 'withdrawal', 'payment'):
                        direction = 'Withdrawal'
                    elif direction_text in ('cr', 'credit', 'deposit', 'receipt'):
                        direction = 'Deposit'
                    elif amount < 0:
                        direction = 'Withdrawal'
                    else:
                        raise ImportProblem('Amount needs an explicit debit/credit direction')
                    amount = abs(amount)
                if not amount:
                    raise ImportProblem('Zero-value transaction')
                if not desc:
                    raise ImportProblem('Missing narration')
                balance = cell(row, 'balance')
                balance = None if balance in (None, '') else money(balance)
                if balance is not None and re.search(r'dr\.?$', str(cell(row, 'balance')), re.I):
                    balance = -abs(balance)
                transactions.append({'Date': dt, 'Description': desc, 'Amount': amount, 'Balance': balance, 'Type': direction, 'Suggested_VoucherType': 'Receipt' if direction == 'Deposit' else 'Payment', 'Reference_Number': str(cell(row, 'reference') or ''), 'Clean_Entity_Name': desc, 'source_sheet': sheet, 'source_row': n})
            except ImportProblem as exc:
                errors.append(f'{sheet} row {n}: {exc}')
                if len(errors) >= 15:
                    raise ImportProblem('Fix these rows before importing: ' + '; '.join(errors)) from None
    if errors:
        raise ImportProblem('Fix these rows before importing: ' + '; '.join(errors[:15]))
    if not transactions:
        raise ImportProblem('No bank transactions found. Include Date, Narration, Debit/Credit or Amount + Type headers.')
    transactions.sort(key=lambda tx: tx['Date'])
    from AI.statement_math_validator import validate_and_autocorrect
    result = validate_and_autocorrect(transactions, {}, enable_autocorrect=False)
    return {'extracted': {'Statement_from_date': transactions[0]['Date'], 'Statement_to_date': transactions[-1]['Date']}, 'transactions': result['transactions'], 'validation_report': result['report']}

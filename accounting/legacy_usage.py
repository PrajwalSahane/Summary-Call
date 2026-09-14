"""Historical invoice identity compatibility for billing migration 002 only."""
import hashlib
import json
from accounting.imports import ImportProblem, iso_date, key, money, quantity

KINDS = {"purchase", "sales", "credit_note", "debit_note"}

def normalize(doc, kind=None):
    kind = kind or doc.get('kind', 'purchase')
    if not isinstance(kind, str) or kind not in KINDS:
        raise ImportProblem('Invalid document type')
    if not isinstance(doc.get('items', []), list) or any(not isinstance(i, dict) for i in doc.get('items', [])):
        raise ImportProblem('Items must be a list of item records')
    if not isinstance(doc.get('tax_ledgers') or {}, dict):
        raise ImportProblem('Tax ledgers must map tax names to ledger names')
    out = {**doc, 'kind': kind}
    for name in ('party', 'gstin', 'invoice_no', 'ledger', 'account_ledger', 'place_of_supply'):
        out[name] = str(out.get(name) or '').strip()
    out['gstin'] = out['gstin'].upper()
    out['date'] = iso_date(out.get('date'))
    for name in ('taxable_value', 'igst', 'cgst', 'sgst', 'cess', 'round_off'):
        out[name] = float(money(out.get(name)))
    total = sum(money(out[n]) for n in ('taxable_value', 'igst', 'cgst', 'sgst', 'cess', 'round_off'))
    out['total_amount'] = float(money(out.get('total_amount'), str(total)))
    out['items'] = [{**item, 'name': str(item.get('name') or '').strip(), 'quantity': float(quantity(item.get('quantity'))), 'rate': float(quantity(item.get('rate'))), 'amount': float(money(item.get('amount'))), 'unit': str(item.get('unit') or '').strip()} for item in out.get('items', [])]
    out['tax_ledgers'] = out.get('tax_ledgers') or {}
    return out


def fingerprint(doc):
    # Invoice identity, not amount: changing an amount must not bypass duplicate detection.
    dt = iso_date(doc.get('date'))
    financial_year = int(dt[:4]) - (1 if int(dt[5:7]) < 4 else 0)
    identity = [doc['kind'], doc.get('gstin') or key(doc.get('party')), key(doc.get('invoice_no')), financial_year]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

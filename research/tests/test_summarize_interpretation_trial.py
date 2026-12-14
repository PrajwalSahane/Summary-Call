import copy
import unittest

from scripts.summarize_interpretation_trial import canonical_transactions, printed_summary, financial_fields_verified


class SummarizerBehaviorTest(unittest.TestCase):
    def test_financial_field_change_is_detectable(self):
        row = {"transactions": [{"date": "01/01/2026", "amount": "10.00", "direction": "Deposit", "balance": "10.00", "description": "x", "reference_number": "r", "ignored": "same"}]}
        changed = copy.deepcopy(row)
        changed["transactions"][0]["amount"] = "11.00"
        self.assertNotEqual(canonical_transactions(row), canonical_transactions(changed))

    def test_printed_and_normalized_totals_are_distinct_with_reversals(self):
        row = {'summary': {'total_debits': '110.00'},
               'summary_evidence': {'printed_summary': {'total_debits': '90.00'}},
               'transactions': [{'source_reversal': {'column': 'debit', 'amount': '-20.00'}}]}
        self.assertEqual(printed_summary(row)['total_debits'], '90.00')
        changed = copy.deepcopy(row)
        changed['transactions'][0].pop('source_reversal')
        self.assertNotEqual(canonical_transactions(row), canonical_transactions(changed))
        self.assertFalse(financial_fields_verified(row))


if __name__ == "__main__":
    unittest.main()

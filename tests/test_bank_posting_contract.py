"""The paired Node test regenerates this fixture using the actual frontend builder."""
import json
from pathlib import Path

from accounting.bank_posting import validate_xml


def test_frontend_bank_xml_passes_the_backend_reservation_contract():
    fixture = json.loads((Path(__file__).parent / 'fixtures/bank_posting_contract.json').read_text())
    validate_xml(fixture['xml'], fixture['company'], fixture['statement_id'], fixture['rows'])

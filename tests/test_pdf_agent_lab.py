"""Lab boundaries: genuine source binding, no paid calls, isolated parser execution."""
from copy import deepcopy
from decimal import Decimal
import os
from types import SimpleNamespace

import fitz
import pytest

from experiments.pdf_agent_lab.agent import Action, Agent, finalize
from experiments.pdf_agent_lab.budget import Budget, BudgetStop
from experiments.pdf_agent_lab.common import digest, read_json, write_json
from experiments.pdf_agent_lab.corpus import select, verify_splits
from experiments.pdf_agent_lab.gateway import Gateway
from experiments.pdf_agent_lab.pdf_tools import PDFTools
from experiments.pdf_agent_lab.registry import Registry
from experiments.pdf_agent_lab.sandbox import Sandbox, snapshot_sources
from experiments.pdf_agent_lab.validation import bind_summary, score_result, validate_candidate


def statement(path, pages=1, rotation=0, crop=False, opening=1000):
    with fitz.open() as document:
        for number in range(pages):
            page = document.new_page(width=600, height=500)
            page.insert_text((30, 35), 'Example Bank')
            page.insert_text((30, 55), 'Account Number: 00112233')
            for x, label in [(30, 'Date'), (150, 'Description'), (320, 'Debit'), (440, 'Balance')]:
                page.insert_text((x, 90), label)
            for x, text in [(30, '02/04/2026'), (150, 'Supplier invoice'), (320, '10.00'), (440, f'{opening-10*(number+1):.2f}')]:
                page.insert_text((x, 130), text)
            if number == pages - 1:
                for y, text in [(200, f'Opening Balance: {opening:.2f}'),
                                (225, f'Closing Balance: {opening-10*pages:.2f}'),
                                (250, f'Total Debit: {pages*10:.2f}')]:
                    page.insert_text((30, y), text)
            if crop:
                page.set_cropbox(fitz.Rect(10, 10, 590, 490))
            page.set_rotation(rotation)
        document.save(path)


PARSER = '''
def extract(pdf):
    from accounting.statement_fields import parse_date
    rows = []
    for page in range(1, len(pdf.doc)+1):
        words = pdf.words(page)
        header = next(w for w in words if w['text'] == 'Debit')
        date = next(w for w in words if parse_date(w['text']))
        line = sorted([w for w in words if abs(w['bbox'][1]-date['bbox'][1]) < 2], key=lambda w:w['bbox'][0])
        date, desc1, desc2, amount, balance = line
        def evidence(*items):
            return {'ids':[w['id'] for w in items], 'derived':False}
        rows.append({'date':date['text'], 'description':desc1['text']+' '+desc2['text'],
          'amount':amount['text'], 'balance':balance['text'], 'direction':'Withdrawal', 'reference_number':None,
          'evidence':{'date':evidence(date), 'description':evidence(desc1,desc2),
          'amount':evidence(amount), 'balance':evidence(balance),
          'direction':{'ids':[header['id'],amount['id']], 'derived':True, 'rule':'debit_column'}}})
    return {'transactions':rows, 'processed_pages':list(range(1,len(pdf.doc)+1)), 'excluded':[]}
'''


def expected_candidate(pdf):
    # This is a trusted static test fixture, never model-generated code.
    namespace = {}
    exec(PARSER, namespace)
    return namespace['extract'](pdf)


@pytest.mark.parametrize('pages', [1, 2, 10, 100, 500])
def test_every_page_bound_without_page_count_in_parser(tmp_path, pages):
    path = tmp_path / 'statement.pdf'
    statement(path, pages, opening=100000)
    pdf = PDFTools(path)
    result = validate_candidate(pdf, expected_candidate(pdf))
    assert result['valid'], result['errors']
    assert len(result['transactions']) == pages
    assert result['financial_consistent']
    assert result['transactions'][-1]['page_number'] == pages
    if pages > 1:
        broken = expected_candidate(pdf)
        broken['transactions'].pop()
        assert not validate_candidate(pdf, broken)['valid']
    pdf.close()


@pytest.mark.parametrize('rotation,crop', [(0, False), (90, False), (180, True), (270, True)])
def test_readers_share_coordinates_and_ids_are_stable(tmp_path, rotation, crop):
    path = tmp_path / 'source.pdf'
    statement(path, rotation=rotation, crop=crop)
    pdf = PDFTools(path)
    words = pdf.read_region(1)['items']
    other = pdf.read_region(1, engine='pdfplumber')['items']
    for word in words:
        matching = [w for w in other if w['text'] == word['text']]
        assert matching, word
        assert min(abs(word['bbox'][0] - w['bbox'][0]) for w in matching) < 1
        assert min(abs(word['bbox'][1] - w['bbox'][1]) for w in matching) < 5
    assert pdf.render(1)['scale'] > 0
    assert pdf.chars(1)[0]['id'] == 'p1c0'
    assert pdf.search('Account')['total'] == 1
    assert pdf.words(1) == words
    pdf.close()


def test_wrong_values_duplicates_and_wrong_ids_are_rejected(tmp_path):
    path = tmp_path / 'source.pdf'
    statement(path, 2)
    pdf = PDFTools(path)
    candidate = expected_candidate(pdf)
    for field, value in [('amount', '11.00'), ('balance', '9999.00'), ('description', 'Invented narration')]:
        broken = deepcopy(candidate)
        broken['transactions'][0][field] = value
        assert not validate_candidate(pdf, broken)['valid']
    broken = deepcopy(candidate)
    broken['transactions'].append(deepcopy(broken['transactions'][0]))
    assert not validate_candidate(pdf, broken)['valid']
    broken['transactions'][0]['evidence']['amount']['ids'] = ['p1w99999']
    assert not validate_candidate(pdf, broken)['valid']
    broken = deepcopy(candidate)
    broken['processed_pages'] = [1]
    assert not validate_candidate(pdf, broken)['valid']
    pdf.close()


def test_summary_binds_values_and_does_not_repair_arithmetic(tmp_path):
    path = tmp_path / 'source.pdf'
    statement(path)
    pdf = PDFTools(path)
    words = pdf.words(1)
    account = next(w for w in words if w['text'] == '00112233')
    closing = [w for w in words if w['text'] == '990.00'][-1]
    raw = {'fields': {'account_number': {'value': '00112233', 'ids': [account['id']]},
                      'closing_balance': {'value': '990.00', 'ids': [closing['id']]}}}
    summary = bind_summary(pdf, raw)
    result = finalize(pdf, expected_candidate(pdf), summary)
    assert result['accepted']
    raw['fields']['closing_balance']['value'] = '991.00'
    assert bind_summary(pdf, raw)['summary_errors']
    assert expected_candidate(pdf)['transactions'][0]['balance'] == '990.00'
    pdf.close()


def test_budget_survives_restart_and_blocks_unknown_usage(tmp_path):
    path = tmp_path / 'budget.sqlite'
    budget = Budget(path, usd_inr=100)
    request = budget.reserve('.01', 'smoke', 'test')
    restarted = Budget(path, usd_inr=100)
    with pytest.raises(BudgetStop, match='unknown'):
        restarted.reserve('.01', 'comparison', 'next')
    assert budget.settle(request, {'cost': '.005', 'prompt_tokens': 10})
    assert money_sum(budget.records()) == Decimal('.55')
    request = restarted.reserve('.01', 'smoke', 'uncertain')
    assert not restarted.settle(request, {})
    with pytest.raises(BudgetStop):
        Budget(path).reserve('.01', 'comparison', 'new')


def money_sum(records):
    return sum((Decimal(r['actual']) for r in records if r['actual']), Decimal(0))


def test_budget_caps_and_invalid_prices(tmp_path):
    budget = Budget(tmp_path / 'budget.sqlite', usd_inr=100)
    with pytest.raises(BudgetStop):
        budget.reserve('4.55', 'comparison', 'too_large')
    with pytest.raises(BudgetStop):
        budget.reserve('.46', 'smoke', 'too_large_for_phase')
    with pytest.raises(ValueError):
        Budget(tmp_path / 'wrong.sqlite', limit_inr=501)
    with pytest.raises(ValueError):
        budget.reserve('NaN', 'smoke', 'invalid')
    request = budget.reserve('.01', 'smoke', 'overrun')
    assert not budget.settle(request, {'cost': '.02'})
    with pytest.raises(BudgetStop):
        budget.reserve('.01', 'smoke', 'after_overrun')


def test_manifest_groups_are_not_split_and_selection_tests_reuse():
    records = [{'sha256': f'{family}{n}', 'family': family, 'statement_group': f'{family}:{n}',
                'page_count': n, 'classification': 'digital'} for family in ('A', 'B', 'C') for n in range(1, 8)]
    chosen = select({'records': records}, 6)['records']
    assert len(chosen) == 6
    assert {r['split'] for r in chosen} == {'learn', 'dev', 'holdout'}
    broken = deepcopy(chosen)
    broken[-1]['statement_group'] = broken[0]['statement_group']
    with pytest.raises(ValueError, match='crosses_splits'):
        verify_splits(broken)


def test_registry_is_immutable_and_reuses_different_page_counts(tmp_path):
    first, longer = tmp_path / 'one.pdf', tmp_path / 'two.pdf'
    statement(first, opening=1000)
    statement(longer, pages=2, opening=3000)
    pdf, other = PDFTools(first), PDFTools(longer)
    registry = Registry(tmp_path / 'registry')
    identifier = registry.save(PARSER, [pdf, other], family='test', source_hashes=[pdf.sha])
    assert registry.match(other) is None
    registry.freeze(identifier, development_passes=[other.sha])
    assert registry.match(other)['id'] == identifier
    value = read_json(registry.root / f'{identifier}.json')
    assert 'page_count' not in str(value['profiles'])
    value['code'] += '\n# tampered'
    write_json(registry.root / f'{identifier}.json', value)
    with pytest.raises(ValueError, match='modified'):
        registry.load(identifier)
    pdf.close()
    other.close()


def test_unverified_gold_never_passes_and_printed_math_is_separate():
    row = {'date': '01/04/2026', 'description': 'Transfer', 'direction': 'Withdrawal',
           'amount': '10', 'balance': '500', 'reference_number': None}
    candidate = {'accepted': False, 'transactions': [row], 'summary': {'opening_balance': '1000'}}
    gold = deepcopy(candidate)
    scored = score_result(candidate, gold, {})
    assert scored['transaction_exact']
    assert scored['printed_inconsistencies']
    assert scored['exact'] is False and scored['status'] == 'partially_scored'
    assert score_result(candidate, None, {})['exact'] is None
    candidate['transactions'][0]['amount'] = '11'
    assert not score_result(candidate, gold, {})['transaction_exact']


def test_build_context_excludes_secrets_gold_and_application_databases(tmp_path):
    hashes = snapshot_sources(tmp_path / 'source')
    assert hashes
    assert not any('.env' in p or 'fixtures' in p or p.endswith('.pdf') or p.startswith('Database/') for p in hashes)
    command = Sandbox().command(__file__, 'test')
    for flag in ('--network=none', '--read-only', '--user=65534:65534', '--cap-drop=ALL', '--memory=2g', '--pids-limit=64'):
        assert flag in command


@pytest.mark.asyncio
async def test_agent_loop_uses_tools_then_separate_summary(tmp_path):
    path = tmp_path / 'source.pdf'
    statement(path)
    pdf = PDFTools(path)
    class FakeGateway:
        def __init__(self):
            self.actions = iter([{'tool': 'inventory', 'arguments': {}},
                                 {'tool': 'run_python', 'arguments': {'code': PARSER}},
                                 {'tool': 'finish', 'arguments': {}}])
        async def json(self, messages, **kwargs):
            assert kwargs['stage'] == 'agent'
            return next(self.actions)
    sandbox = SimpleNamespace(run=lambda path, code: {'result': expected_candidate(pdf), 'peak_rss_kib': 123})
    outcome = await Agent(pdf, sandbox, FakeGateway(), tmp_path / 'trace').run()
    assert outcome['status'] == 'complete' and outcome['tool_calls'] == 2
    assert len(read_json(tmp_path / 'trace/trace.json')) == 3
    with pytest.raises(ValueError):
        Action.model_validate({'tool': 'shell', 'arguments': {'cmd': 'anything'}})
    pdf.close()


@pytest.mark.asyncio
async def test_gateway_reserves_before_request_and_pins_provider(tmp_path, monkeypatch):
    budget = Budget(tmp_path / 'budget.sqlite')
    gateway = Gateway(budget, tmp_path, key='dedicated-fake-test-key')
    gateway.endpoint = {'context_length': 8192, 'pricing': {'prompt': '.0000001', 'completion': '.0000004'}}
    async def send(body, **kwargs):
        assert budget.records()[-1]['state'] == 'reserved'
        assert body['provider']['allow_fallbacks'] is False
        assert kwargs['max_retries'] == 0 and kwargs['retry_connect'] is False
        return {'usage': {'cost': '.0001'}, 'choices': [{'finish_reason': 'stop', 'message': {'content': '{"ok":true}'}}]}
    gateway.send = send
    assert await gateway.json([{'role': 'user', 'content': 'JSON'}], stage='test') == {'ok': True}
    assert budget.records()[-1]['state'] == 'complete'
    monkeypatch.delenv('PDF_AGENT_LAB_API_KEY', raising=False)
    monkeypatch.setenv('OPENROUTER_API_KEY', 'application-key-must-not-be-used')
    with pytest.raises(ValueError, match='PDF_AGENT_LAB_API_KEY_required'):
        Gateway(budget, tmp_path)


@pytest.mark.skipif(os.environ.get('PDF_AGENT_LAB_DOCKER_TESTS') != '1', reason='explicit local Docker test opt-in required')
def test_real_container_blocks_network_source_writes_and_credentials(tmp_path):
    path = tmp_path / 'source.pdf'
    statement(path, 2)
    path.chmod(0o600)
    sandbox = Sandbox()
    code = '''
def extract(pdf):
    import os, socket
    checks = {'uid':os.getuid(), 'secret':bool(os.environ.get('PDF_AGENT_LAB_API_KEY'))}
    try:
        open('/input.pdf','wb')
        checks['source_readonly'] = False
    except OSError:
        checks['source_readonly'] = True
    try:
        socket.create_connection(('1.1.1.1',443), timeout=.2)
        checks['network_blocked'] = False
    except OSError:
        checks['network_blocked'] = True
    checks['pages'] = len(pdf.doc)
    return checks
'''
    before = digest(path.read_bytes())
    result = sandbox.run(path, code=code)['result']
    assert result == {'uid': 65534, 'secret': False, 'source_readonly': True, 'network_blocked': True, 'pages': 2}
    assert digest(path.read_bytes()) == before
    candidate = sandbox.run(path, code=PARSER)['result']
    pdf = PDFTools(path)
    assert validate_candidate(pdf, candidate)['valid']
    pdf.close()
    with pytest.raises(TimeoutError, match='timeout'):
        Sandbox(timeout=2).run(path, code='def extract(pdf):\n    while True: pass')


def test_explicit_unknown_hold_preserves_caps_and_blocks_new_unknowns(tmp_path):
    path = tmp_path / 'held.sqlite'
    budget = Budget(path, limit_inr=10)
    request = budget.reserve('.05', 'comparison', 'lost')
    budget.hold_unknown(request, authorization='User approved keeping full reservation')
    restarted = Budget(path, limit_inr=10)
    held = restarted.records()[0]
    assert held['actual'] is None and held['state'] == 'held_unknown'
    assert Decimal(held['reserved']) == Decimal('5.50')
    with pytest.raises(BudgetStop, match='not_run_budget'):
        restarted.reserve('.05', 'comparison', 'over_cap')
    next_request = restarted.reserve('.01', 'comparison', 'allowed')
    with pytest.raises(BudgetStop, match='usage_unknown'):
        restarted.reserve('.01', 'comparison', 'new_unknown_blocks')
    restarted.settle(next_request, {'cost': '.01'})
    assert restarted.records()[0]['actual'] is None
    phase = Budget(tmp_path / 'phase.sqlite')
    lost = phase.reserve('.45', 'smoke', 'lost')
    phase.hold_unknown(lost, authorization='Approved')
    with pytest.raises(BudgetStop, match='not_run_budget'):
        phase.reserve('.01', 'smoke', 'phase_cap')


def test_unused_repeatability_allocation_can_fund_comparison_but_not_exceed_cap(tmp_path):
    budget = Budget(tmp_path / 'rollover.sqlite')
    first = budget.reserve('3.5', 'comparison', 'first')
    budget.hold_unknown(first, authorization='Approved maximum hold')
    second = budget.reserve('.8', 'comparison', 'unused_repeatability')
    budget.hold_unknown(second, authorization='Approved maximum hold')
    assert sum(Decimal(r['reserved']) for r in budget.records()) == Decimal('473.00')
    with pytest.raises(BudgetStop, match='not_run_budget'):
        budget.reserve('.3', 'comparison', 'over_original_cap')

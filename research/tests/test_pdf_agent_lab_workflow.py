"""Replay controlled model actions through the real lab orchestration, without AI spend."""
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from experiments.pdf_agent_lab import runner
from experiments.pdf_agent_lab.common import file_hash, read_json, write_json
from experiments.pdf_agent_lab.pdf_tools import PDFTools
from experiments.pdf_agent_lab.validation import SUMMARY_FIELDS, score_result, validate_candidate
from test_pdf_agent_lab import PARSER, expected_candidate, statement


def test_direction_and_totals_cannot_be_changed_to_look_valid(tmp_path):
    path = tmp_path / 'statement.pdf'
    statement(path)
    pdf = PDFTools(path)
    candidate = expected_candidate(pdf)
    candidate['transactions'][0]['direction'] = 'Deposit'
    assert not validate_candidate(pdf, candidate)['valid']
    candidate = expected_candidate(pdf)
    candidate['summary'] = {'total_debits': '11.00'}
    checked = validate_candidate(pdf, candidate)
    assert checked['valid'] and not checked['financial_consistent'] and not checked['accepted']
    pdf.close()


def test_missing_rows_still_count_as_scored_failures():
    gold = {'transactions': [{'date': '01/04/2026', 'description': 'Invoice', 'amount': '10',
            'direction': 'Withdrawal', 'balance': '990', 'reference_number': None, 'page_number': 1,
            'source_rects': [{'page': 1, 'x': .1, 'y': .1, 'w': .7, 'h': .1}]}],
            'meta': {key: None for key in SUMMARY_FIELDS}}
    audit = {'reviewer': 'independent test author', 'verified_at': '2026-10-02',
             'rendered_pages_verified': True, 'geometry_verified': True}
    result = score_result({'transactions': [], 'meta': deepcopy(gold['meta'])}, gold, audit)
    assert result['status'] == 'scored' and result['exact'] is False
    assert result['detail']['missing_rows'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('render_failure', [False, True])
async def test_compare_learns_freezes_and_reuses_without_agent_calls(tmp_path, monkeypatch, render_failure):
    records = []
    for count, split in ((1, 'learn'), (2, 'dev'), (10, 'holdout')):
        path = tmp_path / f'{count}.pdf'
        statement(path, count, opening=10000)
        records.append({'id': split, 'path': str(path), 'sha256': file_hash(path), 'classification': 'digital',
                        'family': 'Example', 'statement_group': split, 'split': split, 'page_count': count})
    manifest = tmp_path / 'manifest.json'
    write_json(manifest, {'records': records})
    calls = []
    if render_failure:
        def fail_render(*args, **kwargs):
            raise ValueError('deliberate_drawing_failure')
        monkeypatch.setattr(PDFTools, 'render', fail_render)
    class FakeGateway:
        def __init__(self, budget, root, **kwargs):
            self.budget, self.turns = budget, {}
        async def capabilities(self):
            pass
        async def smoke(self):
            pass
        async def json(self, messages, *, stage, **kwargs):
            calls.append((self.owner, stage))
            token = self.budget.reserve('.01', self.phase, self.owner + ':' + stage)
            self.budget.settle(token, {'cost': '.001'})
            if stage == 'agent':
                turn = self.turns.get(self.owner, 0)
                self.turns[self.owner] = turn + 1
                return [{'tool': 'run_python', 'arguments': {'code': PARSER}},
                        {'tool': 'finish', 'arguments': {}}][turn]
            split = self.owner.split('-')[1]
            source = next(r for r in records if r['id'] == split)
            pdf = PDFTools(source['path'])
            words = [w for page in range(1, len(pdf.doc)+1) for w in pdf.words(page)]
            account = next(w for w in words if w['text'] == '00112233')
            closing = [w for w in words if w['text'] == f'{10000-10*source["page_count"]:.2f}'][-1]
            pdf.close()
            return {'fields': {'account_number': {'value': account['text'], 'ids': [account['id']]},
                               'closing_balance': {'value': closing['text'], 'ids': [closing['id']]}}}
    class FakeSandbox:
        def __init__(self, image):
            pass
        def run(self, path, code=None):
            pdf = PDFTools(path)
            try:
                return {'result': expected_candidate(pdf), 'peak_rss_kib': 100}
            finally:
                pdf.close()
    monkeypatch.setenv('PDF_AGENT_LAB_API_KEY', 'fake-dedicated-key')
    monkeypatch.setattr(runner, 'Gateway', FakeGateway)
    monkeypatch.setattr(runner, 'Sandbox', FakeSandbox)
    def metadata(root, image):
        value = {'image_id': 'fake-immutable-image', 'source_hashes': {}}
        write_json(root / 'provenance.json', value)
        return value
    monkeypatch.setattr(runner, 'source_metadata', metadata)
    args = SimpleNamespace(output=tmp_path/'run', manifest=manifest, arms=['C', 'D'], image='fake',
                           registry=None, budget_ledger=tmp_path/'budget.sqlite', budget_inr=Decimal(500),
                           usd_inr=Decimal(100), model='fake', provider='fake', mode='compare', repeats=False)
    await runner.run(args)
    results = read_json(tmp_path/'run/results.json')
    assert len(results) == 6
    assert all(bool(r.get('diagnostic_error')) == render_failure for r in results)
    assert all(r['status'] == 'accepted' for r in results), results
    assert ('D-holdout-r0', 'summary') in calls
    assert ('D-holdout-r0', 'agent') not in calls
    held = next(r for r in results if r['arm'] == 'D' and r['split'] == 'holdout')
    assert held['rows'] == 10 and held['requests'] == 1
    assert held['summary_cost_inr'] == held['cost_inr']
    assert all(r['score']['status'] == 'unscored' for r in results)
    assert not read_json(tmp_path/'run/summary.json')['recommend_D_on_observed_sample']
    assert (tmp_path/'run/report.html').exists()
    # Resume only learning attempts, restoring the parser without a second learning call.
    write_json(tmp_path/'run/results.json', [r for r in results if r['split'] == 'learn'])
    calls.clear()
    args.resume_from, args.output = tmp_path/'run', tmp_path/'resumed'
    await runner.run(args)
    resumed = read_json(args.output/'results.json')
    assert len(resumed) == 6
    assert not any(owner.endswith('-learn-r0') for owner, stage in calls)
    assert next(r for r in resumed if r['arm'] == 'D' and r['split'] == 'holdout')['rows'] == 10



@pytest.mark.asyncio
async def test_existing_recipe_arm_uses_unchanged_classifier_and_local_store(tmp_path, monkeypatch):
    from accounting import layout_guidance
    from accounting.local_statement import extract_local_statement
    from accounting.statement_hints import read_evidence
    from test_statement_recipes import statement as recipe_statement, classification
    path = tmp_path / 'recipe.pdf'
    recipe_statement(path)
    pdf = PDFTools(path)
    phases = []
    async def fake_classify(packet, contract, record):
        phases.append(packet['phase'])
        return contract.model_validate(classification(packet)).model_dump()
    class Reader:
        def run(self, path, *, request):
            result = read_evidence(path) if request['strategy'] == 'evidence' else extract_local_statement(
                path, strategy=request['strategy'], hints=request.get('hints'))
            return {'result': result}
    gateway = SimpleNamespace(config=SimpleNamespace(BANK_AI_PROVIDER='openrouter', OPENROUTER_MODEL='fake',
                              BANK_LOCAL_TIMEOUT_SECONDS=60))
    monkeypatch.setattr(layout_guidance, 'generate_structure', fake_classify)
    result = await runner.recipe_baseline(pdf, gateway, Reader(), tmp_path)
    assert phases == ['summary', 'recipe']
    assert len(result['transactions']) == 3
    assert result['recipe_extraction']['blockers'] == ['recipe_verification_required']
    assert result['review_required'] and not result['accepted']
    assert list((tmp_path/'recipe-store').glob('recipe-*.json'))
    pdf.close()


@pytest.mark.asyncio
async def test_baseline_overlay_accepts_decimal_strings(tmp_path, monkeypatch):
    path = tmp_path / 'one.pdf'
    statement(path)
    pdf = PDFTools(path)
    candidate = expected_candidate(pdf)
    candidate['transactions'] = validate_candidate(pdf, candidate)['transactions']
    candidate['accepted'] = True
    for row in candidate['transactions']:
        for rect in row['source_rects']:
            for field in ('x', 'y', 'w', 'h'):
                rect[field] = str(rect[field])
    pdf.close()
    manifest = tmp_path / 'manifest.json'
    write_json(manifest, {'records': [{'id':'one', 'path':str(path), 'sha256':file_hash(path),
       'classification':'digital', 'family':'test', 'statement_group':'one', 'split':'document_only'}]})
    class FakeSandbox:
        def __init__(self, image):
            pass
        def run(self, path):
            return {'result':candidate, 'peak_rss_kib':100}
    monkeypatch.setattr(runner, 'Sandbox', FakeSandbox)
    monkeypatch.setattr(runner, 'source_metadata', lambda root, image: {'image_id':'fake'})
    args = SimpleNamespace(output=tmp_path/'run', manifest=manifest, arms=['A'], image='fake',
                           registry=None, mode='compare', repeats=False)
    await runner.run(args)
    row = read_json(tmp_path/'run/results.json')[0]
    assert row['status'] == 'accepted' and 'diagnostic_error' not in row
    assert (tmp_path/'run/A-one-r0/overlay.png').exists()


def test_end_to_end_pass_requires_every_gate(tmp_path):
    from experiments.pdf_agent_lab.agent import finalize
    from experiments.pdf_agent_lab.validation import end_to_end_result
    path = tmp_path / 'complete.pdf'
    statement(path)
    pdf = PDFTools(path)
    try:
        candidate = finalize(pdf, expected_candidate(pdf), {
            'meta': {'account_number': '00112233'},
            'summary': {'opening_balance': '1000.00', 'closing_balance': '990.00',
                        'total_debits': '10.00', 'total_credits': '0.00'},
            'summary_errors': [], 'summary_evidence_truncated': False})
    finally:
        pdf.close()
    row = {'arm': 'C', 'status': 'accepted', 'score': {'status': 'scored', 'exact': True}}
    charges = [{'stage': 'C-example:summary', 'state': 'complete', 'actual': '0.01'}]
    assert end_to_end_result(row, candidate, charges)['status'] == 'passed'
    assert end_to_end_result(row, candidate, [])['status'] == 'unverified'
    assert end_to_end_result({**row, 'score': {'status': 'unscored'}}, candidate, charges)['status'] == 'unverified'
    assert end_to_end_result({**row, 'score': {'status': 'partially_scored', 'exact': False}}, candidate, charges)['status'] == 'unverified'
    assert end_to_end_result({**row, 'score': {'status': 'scored', 'exact': False}}, candidate, charges)['status'] == 'failed'
    assert end_to_end_result({**row, 'diagnostic_error': 'overlay_failed'}, candidate, charges)['status'] == 'failed'
    assert end_to_end_result(row, candidate, [{**charges[0], 'actual': None}])['status'] == 'failed'
    for field, value in [('review_required', True), ('summary_incomplete', True),
                         ('summary_errors', ['unsupported_total']), ('summary_evidence_truncated', True)]:
        assert end_to_end_result(row, {**candidate, field: value}, charges)['status'] == 'failed'
    missing_total = deepcopy(candidate)
    missing_total['summary'].pop('total_credits')
    assert end_to_end_result(row, missing_total, charges)['status'] == 'failed'
    partial = deepcopy(candidate)
    partial['validation']['financial_report']['status'] = 'PARTIAL'
    assert end_to_end_result(row, partial, charges)['status'] == 'failed'
    corrupt = deepcopy(candidate)
    corrupt['validation']['errors'] = ['uncovered_possible_transactions']
    assert end_to_end_result(row, corrupt, charges)['status'] == 'failed'
    assert end_to_end_result({**row, 'status': 'not_run_budget'}, {}, [])['status'] == 'not_run'


def test_report_does_not_promote_old_acceptances_to_end_to_end_pass(tmp_path):
    from experiments.pdf_agent_lab.report import report
    rows = [{'arm': arm, 'id': arm, 'family': 'example', 'split': 'holdout', 'sha256': 'source',
             'status': 'accepted', 'score': {'status': 'scored', 'exact': arm != 'B'},
             'elapsed_seconds': 1, 'cost_inr': '1' if arm == 'D' else '2', 'artifact': arm,
             'rows': 1} for arm in ('B', 'C', 'D')]
    result = report(tmp_path, rows, [])
    assert result['arms']['D']['end_to_end'] == {'unverified': 1}
    assert not result['recommend_D_on_observed_sample']
    assert 'end_to_end_status' in (tmp_path / 'results.csv').read_text().splitlines()[0]


def test_audited_absent_optional_metadata_allows_null_or_omission():
    row = {'date': '01/04/2026', 'description': 'Invoice', 'amount': '10',
           'direction': 'Withdrawal', 'balance': '990', 'reference_number': None, 'page_number': 1,
           'source_rects': [{'page': 1, 'x': .1, 'y': .2, 'w': .5, 'h': .03}]}
    gold = {'transactions': [row], 'meta': {key: None for key in SUMMARY_FIELDS}}
    gold['meta'].update(account_number='00112233', closing_balance='990')
    audit = {'reviewer': 'independent test author', 'verified_at': '2026-10-02',
             'rendered_pages_verified': True, 'geometry_verified': True}
    candidate = {'transactions': [deepcopy(row)], 'meta': {'account_number': '00112233'},
                 'summary': {'closing_balance': '990'}}
    assert score_result(candidate, gold, audit)['exact'] is True
    candidate['meta']['branch'] = 'invented'
    assert score_result(candidate, gold, audit)['exact'] is False
    candidate['meta'].pop('branch')
    candidate['summary'].pop('closing_balance')
    assert score_result(candidate, gold, audit)['exact'] is False


@pytest.mark.asyncio
async def test_authorized_interrupted_requests_hold_max_and_allow_next_case(tmp_path, monkeypatch):
    records = []
    for count in (1, 2):
        path = tmp_path / f'{count}.pdf'
        statement(path, count)
        records.append({'id': str(count), 'path': str(path), 'sha256': file_hash(path),
                        'classification': 'digital', 'family': 'Example',
                        'statement_group': str(count), 'split': 'document_only'})
    manifest = tmp_path / 'manifest.json'
    write_json(manifest, {'records': records})
    class FakeGateway:
        def __init__(self, budget, root, **kwargs):
            self.budget = budget
        async def capabilities(self):
            pass
        async def smoke(self):
            pass
    async def interrupted(pdf, gateway, *args):
        gateway.budget.reserve('.01', 'comparison', gateway.owner)
        raise RuntimeError('provider completion is uncertain')
    monkeypatch.setenv('PDF_AGENT_LAB_API_KEY', 'fake-test-key')
    monkeypatch.setattr(runner, 'Gateway', FakeGateway)
    monkeypatch.setattr(runner, 'recipe_baseline', interrupted)
    monkeypatch.setattr(runner, 'source_metadata', lambda *args: {'image_id': 'fake'})
    args = SimpleNamespace(output=tmp_path/'run', manifest=manifest, arms=['B'], image='fake',
                           registry=None, budget_ledger=tmp_path/'budget.sqlite', budget_inr=Decimal(500),
                           usd_inr=Decimal(100), model='fake', provider='fake', mode='compare', repeats=False,
                           hold_unknown_authorization='User approved full holds for remaining benchmark')
    await runner.run(args)
    charges = runner.Budget(args.budget_ledger).records()
    assert len(charges) == 2
    assert all(r['state'] == 'held_unknown' and r['actual'] is None for r in charges)
    assert sum(Decimal(r['reserved']) for r in charges) == Decimal('2.20')
    assert all(r['status'] == 'error' and r['cost_inr'] is None for r in read_json(args.output/'results.json'))

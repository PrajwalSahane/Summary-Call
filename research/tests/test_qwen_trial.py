"""The offline comparison must reject changed fixtures before inference."""
import json
from types import SimpleNamespace

import pytest

from scripts import trial_qwen_slm as trial


@pytest.mark.asyncio
async def test_qwen_trial_rejects_changed_pdf_before_inference(tmp_path, monkeypatch):
    from accounting import local_recovery

    async def unexpected(*args, **kwargs):
        raise AssertionError('Inference must not start with a changed source')

    monkeypatch.setattr(local_recovery, 'extract_local_candidates', unexpected)
    pdf = tmp_path / 'source.pdf'
    pdf.write_bytes(b'changed source')
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'records': [{'id': 'changed', 'path': pdf.name, 'sha256': '0' * 64}]}))
    args = SimpleNamespace(manifest=[manifest], id=None, output=tmp_path / 'results.jsonl')
    with pytest.raises(ValueError, match='Source checksum mismatch: changed'):
        await trial.evaluate(args)
    assert not args.output.exists()


def test_qwen_pin_preserves_runtime_and_uses_distinct_weights():
    spark = json.loads((trial.ROOT / 'scripts/fixtures/local_slm_runtime.json').read_text())
    assert trial.PIN['runtime_sha256'] == spark['runtime_sha256']
    assert trial.PIN['model_sha256'] != spark['model_sha256']
    assert trial.PIN['model'] == 'Qwen3.5-4B-Q4_K_M'
    assert trial.TRIAL_DIR != trial.ROOT / 'var/local-slm'


@pytest.mark.asyncio
async def test_qwen_trial_scores_inline_labels_and_flags_wrong_acceptance(tmp_path, monkeypatch):
    from accounting import local_recovery

    expected = {'date': '01/03/2026', 'amount': '10.00', 'direction': 'Withdrawal', 'balance': '90.00'}

    async def swapped(*args, **kwargs):
        return {'accepted': True, 'reasons': [], 'transactions': [{**expected, 'direction': 'Deposit'}]}

    monkeypatch.setattr(local_recovery, 'extract_local_candidates', swapped)
    pdf = tmp_path / 'source.pdf'
    pdf.write_bytes(b'offline scorer fixture')
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'records': [{'id': 'swapped', 'path': pdf.name,
        'sha256': trial.runtime.digest(pdf), 'expected_route': 'local', 'gold': {'rows': [expected]}}]}))
    args = SimpleNamespace(manifest=[manifest], id=None, output=tmp_path / 'results.jsonl', url='http://127.0.0.1:18081')
    await trial.evaluate(args)
    result = json.loads(args.output.read_text())
    assert result['wrong_accepted']
    assert result['score']['known_incorrect']

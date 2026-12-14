import test from 'node:test'
import assert from 'node:assert/strict'
import { printedStatementSummary, hasSignedReversals, statementValidationLabel, statementValidationProblem } from '../src/utils/statementValidation.js'

const printed = { total_debits: '654993.02', total_credits: '679427.00' }
const entries = { total_debits: '655087.95', total_credits: '679521.93' }
const legacy = {
    validator_version: 2, status: 'PASSED OK', extracted_summary: entries,
    extraction: { summary_evidence: { normalization: 'signed_column_reversals', printed_summary: printed } },
}

test('existing HDFC imports show the PDF totals and a qualified status without reimporting', () => {
    assert.equal(hasSignedReversals(legacy), true)
    assert.deepEqual(printedStatementSummary(legacy), printed)
    assert.equal(statementValidationLabel(legacy), 'Reconciled with reversals')
})

test('new and rechecked reports retain separately edited printed totals', () => {
    const corrected = { total_debits: '654993.03', total_credits: '679427.00' }
    const report = { ...legacy, status: 'FAILED', extracted_summary: corrected, normalized_summary: entries }
    assert.deepEqual(printedStatementSummary(report), corrected)
    assert.equal(statementValidationLabel(report), 'FAILED')
    const missingEvidence = { ...report, normalized_summary: undefined, checks: { summary_basis: 'printed_source' } }
    assert.deepEqual(printedStatementSummary(missingEvidence), corrected)
})

test('partial or failed reports never acquire a reconciled label', () => {
    for (const status of ['PARTIAL', 'FAILED']) assert.equal(statementValidationLabel({ ...legacy, status }), status)
    assert.equal(statementValidationLabel({ ...legacy, status: 'RECONCILED' }), 'Reconciled with reversals')
    assert.equal(statementValidationLabel({ validator_version: 2, status: 'PASSED OK', extracted_summary: entries }), 'PASSED OK')
    assert.equal(hasSignedReversals({ extracted_summary: printed, computed_summary: entries }), false)
    assert.deepEqual(printedStatementSummary({}), {})
})


test('stale and historical reports require rechecking, known failures block posting', () => {
    assert.equal(statementValidationLabel({ ...legacy, validator_version: undefined }), 'Recheck required')
    assert.match(statementValidationProblem(legacy, 'STALE'), /Recheck/)
    assert.match(statementValidationProblem({ ...legacy, checks: { transaction_count: { ok: false } } }), /Resolve/)
    assert.equal(statementValidationProblem({ ...legacy, status: 'PARTIAL', checks: { transaction_count: { ok: null } } }), '')
    assert.match(statementValidationProblem({ validator_version: 2, status: 'BALANCES MATCH', checks: {} }, 'BALANCES MATCH'), /passbook or bank app/)
})

test('recipe and summary evidence problems survive a good balance status', () => {
    const base = { validator_version: 2, status: 'PASSED OK', checks: {} }
    assert.match(statementValidationProblem({ ...base, extraction: { recipe: { blockers: ['recipe_verification_required'] } } }), /source verification/)
    assert.match(statementValidationProblem({ ...base, extraction: { recipe: { blockers: ['summary_request_failed'] } } }), /details could not be verified/)
})


test('financial pass stays green while format review independently blocks posting', async () => {
    const { statementFinancialPass } = await import('../src/utils/statementValidation.js')
    const report = { validator_version: 2, status: 'PASSED OK', checks: { recipe_evidence: { ok: false, scope: 'posting' } }, extraction: { recipe: { blockers: ['recipe_verification_required'] } } }
    assert.equal(statementFinancialPass(report), true)
    assert.match(statementValidationProblem(report), /source review/)
    assert.equal(statementFinancialPass({ ...report, checks: { total_debits: { ok: false } } }), false)
    assert.equal(statementFinancialPass(report, 'STALE'), false)
})

test('source review uses actionable wording without exposing internal diagnostics', async () => {
    const { sourceReviewIssueLabel } = await import('../src/utils/statementValidation.js')
    assert.match(sourceReviewIssueLabel({ reason: 'needs_ocr' }), /add any missing entries/)
    assert.match(sourceReviewIssueLabel({ reason: 'summary_request_failed', category: 'summary' }), /Retry/)
    assert.match(sourceReviewIssueLabel({ reason: 'summary_not_found', category: 'summary' }), /whether this total appears/)
    for (const reason of ['running_balance_mismatch', 'invalid_local_result', 'config_evidence_unavailable']) {
        const label = sourceReviewIssueLabel({ reason })
        assert.doesNotMatch(label, /mismatch|invalid|config|_/i)
        assert.match(label, /Review/)
    }
})

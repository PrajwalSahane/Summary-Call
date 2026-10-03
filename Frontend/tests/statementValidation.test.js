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
})

test('recipe and summary evidence problems survive a good balance status', () => {
    const base = { validator_version: 2, status: 'PASSED OK', checks: {} }
    assert.match(statementValidationProblem({ ...base, extraction: { recipe: { blockers: ['recipe_verification_required'] } } }), /source verification/)
    assert.match(statementValidationProblem({ ...base, extraction: { recipe: { blockers: ['summary_request_failed'] } } }), /details could not be verified/)
})

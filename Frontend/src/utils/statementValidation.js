export function printedStatementSummary(report) {
    if (report.normalized_summary || report.checks?.summary_basis === 'printed_source') return report.extracted_summary || {}
    return report.extraction?.summary_evidence?.printed_summary || report.extracted_summary || {}
}

export function hasSignedReversals(report) {
    return report.extraction?.summary_evidence?.normalization === 'signed_column_reversals'
}

export function statementValidationLabel(report, status = report.status) {
    if (status === 'STALE' || report.validator_version !== 2) return 'Recheck required'
    if (hasSignedReversals(report) && ['PASSED OK', 'RECONCILED'].includes(status)) return 'Reconciled with reversals'
    return status || ''
}

export function statementValidationProblem(report, status = report.status) {
    const blockers = report.extraction?.recipe?.blockers || []
    if (blockers.includes('recipe_verification_required'))
        return 'This new statement format needs source verification before entries can be verified or posted.'
    if (blockers.length)
        return 'Statement details could not be verified against the PDF. Reprocess the statement after resolving the extraction issue.'
    if (report.validator_version !== 2 || !['PARTIAL', 'PASSED OK', 'RECONCILED', 'FAILED'].includes(status) || report.status !== status)
        return 'Recheck statement balances before verifying or posting entries.'
    if (status === 'FAILED' || Object.values(report.checks || {}).some(check => check?.ok === false))
        return 'Resolve the statement discrepancies before verifying or posting entries.'
    return ''
}

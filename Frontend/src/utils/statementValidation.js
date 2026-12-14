export function printedStatementSummary(report) {
    if (report.normalized_summary || report.checks?.summary_basis === 'printed_source') return report.extracted_summary || {}
    return report.extraction?.summary_evidence?.printed_summary || report.extracted_summary || {}
}

export function hasSignedReversals(report) {
    return report.extraction?.summary_evidence?.normalization === 'signed_column_reversals'
}

export function statementValidationLabel(report, status = report.status) {
    if (status === 'STALE' || report.validator_version !== 2) return 'Recheck required'
    if (report.review?.label === 'Reviewed — totals unavailable') return report.review.label
    if (status === 'BALANCES MATCH') return 'Balances match'
    if (hasSignedReversals(report) && ['PASSED OK', 'RECONCILED'].includes(status)) return 'Reconciled with reversals'
    return status || ''
}

export function statementValidationProblem(report, status = report.status) {
    const blockers = report.extraction?.recipe?.blockers || []
    if (report.validator_version !== 2 || !['PARTIAL', 'PASSED OK', 'RECONCILED', 'FAILED', 'BALANCES MATCH'].includes(status) || report.status !== status)
        return 'Recheck statement balances before verifying or posting entries.'
    if (status === 'BALANCES MATCH')
        return 'Every balance matches. Confirm the first and last balance against your passbook or bank app before posting.'
    if (status === 'FAILED')
        return 'Resolve the statement discrepancies before verifying or posting entries.'
    if (report.review) {
        if (!report.review.permission_to_post) return 'Resolve the source review issues before verifying or posting entries.'
        if (!Object.values(report.checks || {}).some(check => check?.ok === false && check.scope !== 'posting')) return ''
    }
    if (blockers.length && report.checks?.recipe_evidence?.scope === 'posting')
        return 'Financial validation is separate from source review. The extraction still needs source review before verifying or posting entries.'
    if (blockers.some(reason => reason !== 'recipe_verification_required'))
        return 'Statement details could not be verified against the PDF. Reprocess the statement after resolving the extraction issue.'
    if (blockers.includes('recipe_verification_required'))
        return 'This new statement format needs source verification before entries can be verified or posted.'
    if (Object.values(report.checks || {}).some(check => check?.ok === false))
        return 'Resolve the statement discrepancies before verifying or posting entries.'
    return ''
}

// Financial reconciliation is independent of approval to reuse a new format.
export function statementFinancialPass(report, status = report.status) {
    return report.validator_version === 2 && report.status === status &&
        ['PASSED OK', 'RECONCILED'].includes(status) &&
        !Object.values(report.checks || {}).some(check => check?.ok === false && check.scope !== 'posting')
}

export function sourceReviewIssueLabel(issue) {
    if (['source_blank_optional_field', 'blank_optional_field'].includes(issue.reason)) return 'Check the empty transaction details'
    if (issue.reason === 'summary_request_failed') return 'Statement totals could not be read. Retry or check the PDF.'
    if (issue.reason === 'summary_not_found') return 'Check whether this total appears in the statement'
    if (issue.category === 'summary') return 'Check this statement total against the PDF'
    if (issue.reason === 'needs_ocr') return 'Review this page and add any missing entries'
    if (issue.reason === 'ocr_failed') return 'This page could not be read. Check it against the statement.'
    if (issue.reason === 'ocr_page_budget' || issue.reason === 'ocr_time_budget') return 'This statement is too long to read automatically. Review the remaining pages.'
    if (issue.reason === 'confirm_balance_span') return 'Every balance matches. Confirm the first and last balance against your passbook or bank app.'
    if (issue.category === 'format' || issue.reason === 'legacy_evidence_unknown') return 'Check the entries against the original statement'
    return 'Review this section for missing or incomplete entries'
}

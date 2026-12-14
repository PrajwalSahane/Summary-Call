const PLAN_LIMIT_CODE = 'plan_limit_exceeded'

export function isPlanLimitError(err) {
    if (err?.code === PLAN_LIMIT_CODE) return true
    return /Upgrade on Billing|plan allows|limit would be exceeded|Monthly limit|Annual limit|transaction limit|upload limit/i.test(err?.message || '')
}

// Only customer-facing copy reaches upload rows; diagnostic details stay on the error.
export function planLimitRowCopy(err) {
    if (err?.action === 'retry' && isPlanLimitError(err)) {
        return { title: 'Upload expired', detail: 'This upload is no longer available. Retry to upload the file again.' }
    }
    if (isPlanLimitError(err)) {
        return {
            title: 'Plan allowance reached',
            detail: err?.action === 'review_jobs'
                ? 'Your statements are prepared and saved for seven days. Open Billing & usage to add capacity and continue.'
                : 'Check your remaining allowance in Billing & usage before uploading more statements.',
        }
    }
    if (err?.code === 'processing_limit_exceeded') {
        const details = {
            concurrency: 'Another import is still in progress. Please wait a few minutes before trying again.',
            daily_attempts: 'You have reached today’s import allowance. Please try again tomorrow.',
            daily_pages: err?.action === 'split_upload'
                ? 'These files exceed your daily uploaded source page allowance. Upload fewer pages at a time.'
                : 'You have reached today’s page allowance. Upload fewer pages or try again tomorrow.',
            pending_storage: 'Review your pending imports in Billing & usage to make room for more statements.',
        }
        return { title: 'Import allowance reached', detail: details[err?.detail?.reason] || 'Please wait before trying again, or check your allowance in Billing & usage.' }
    }
    if (['pdf_password_required', 'pdf_password_incorrect'].includes(err?.code)) {
        return { title: err.code === 'pdf_password_required' ? 'PDF password required' : 'Incorrect PDF password',
            detail: 'Enter the PDF password below, then select Retry.' }
    }
    if (err?.code === 'full_ai_extraction_disabled') {
        return { title: 'Local extraction needs review',
            detail: 'Full-AI extraction is temporarily paused. This statement needs a local parser review before it can be imported.' }
    }
    if (err?.action === 'review_jobs') {
        return { title: 'Processing needs attention', detail: 'Open Saved processing jobs to review this attempt. Retrying saved input requires confirmation because another provider charge is possible.' }
    }
    if (err?.code === 'processing_interrupted') {
        return { title: 'Import interrupted', detail: 'We could not confirm completion. Wait five minutes, then retry to check your statement.' }
    }
    if (['invalid_import', 'provider_response_invalid'].includes(err?.code)) {
        return { title: 'File needs checking', detail: 'We could not read this statement reliably. Check the file or upload a fresh copy from your bank.' }
    }
    if (err?.code === 'processing_access_denied') {
        return { title: 'Company access needed', detail: 'Ask your administrator to check your access to this company before retrying.' }
    }
    if (err?.code === 'processing_record_limit') {
        return { title: 'Statement is too large', detail: 'Upload a shorter statement with up to 10,000 transactions.' }
    }
    if (err?.code === 'processing_storage_limit') {
        return { title: 'Import allowance reached', detail: 'Review your pending imports in Billing & usage before uploading more files.' }
    }
    const fileErrors = {
        'File exceeds 25 MiB': 'Choose a file of up to 25 MiB.',
        'File is empty': 'This file is empty. Choose a statement downloaded from your bank.',
        'PDF password is too long': 'Use a PDF password of up to 1,024 characters.',
        'Invalid PDF': 'This PDF could not be opened. Download a fresh copy from your bank.',
        'Limit each PDF to 500 pages': 'Split this PDF into files of up to 500 pages each.',
    }
    if (fileErrors[err?.message]) return { title: 'File needs checking', detail: fileErrors[err.message] }
    return {
        title: err?.processingFailed ? 'Unable to prepare statement' : 'Unable to confirm import',
        detail: err?.processingFailed
            ? 'We could not prepare this statement. Please try again later. If it continues, contact your administrator.'
            : 'Check your connection and retry. We will check your existing upload before starting again.',
    }
}

export function uploadErrorFields(err) {
    const copy = planLimitRowCopy(err)
    return {
        error: copy.detail,
        errorTitle: copy.title,
        errorCode: err?.code || null,
        errorAction: err?.action || (isPlanLimitError(err) ? 'upgrade' : 'retry'),
    }
}

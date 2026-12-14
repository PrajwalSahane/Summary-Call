function key() {
    const user = JSON.parse(localStorage.getItem('pvs_user') || '{}')
    return `pvs_upload_requests:${user.firm_id}:${user.id}`
}
export function savedUploadRequests() {
    try { return JSON.parse(localStorage.getItem(key()) || '[]') } catch { return [] }
}
export function rememberUpload(requestKey, fields) {
    try {
        const saved = savedUploadRequests().filter(row => row.requestKey !== requestKey)
        // Store only the request association and display name, never File objects or passwords.
        saved.push({ requestKey, name: fields.name, jobId: fields.jobId || null })
        localStorage.setItem(key(), JSON.stringify(saved.slice(-100)))
    } catch { /* The authorized server jobs list remains available. */ }
}
export function forgetUpload(requestKey) {
    try { localStorage.setItem(key(), JSON.stringify(savedUploadRequests().filter(row => row.requestKey !== requestKey))) } catch { /* optional display history */ }
}

import { savedUploadRequests, forgetUpload } from '../utils/uploadAssociations'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { savedJobsApi } from '../api'

export default function SavedJobs() {
    const [jobs, setJobs] = useState([])
    const [deleted, setDeleted] = useState([])
    const [message, setMessage] = useState('')
    const [refresh, setRefresh] = useState(0)
    useEffect(() => {
        let active = true
        const load = () => savedJobsApi.list().then(r => { if (active) setJobs(r.data.items) }).catch(e => { if (active) setMessage(e.message) })
        load()
        const timer = setInterval(load, 10000)
        return () => { active = false; clearInterval(timer) }
    }, [refresh])
    async function action(job, retry) {
        if (retry && !window.confirm('Retry saved input? An interrupted provider request may already have been charged. Another attempt can incur an additional charge.')) return
        try { await (retry ? savedJobsApi.retry(job.job_id) : savedJobsApi.cancel(job.job_id)); setRefresh(n => n + 1) }
        catch (e) { setMessage(e.message) }
    }
    async function restore(id) {
        try { await savedJobsApi.restore(id); setDeleted((await savedJobsApi.deleted()).data.items); setMessage('Draft restored. Open Bank statements to review it.') }
        catch (e) { setMessage(e.message) }
    }
    const unadmitted = savedUploadRequests().filter(request => !request.jobId && !jobs.some(job => job.request_key === request.requestKey))
    return <details className="source-review"><summary>Saved processing jobs and deleted drafts</summary>
        <p>Admitted jobs survive reload. Files that were still waiting to upload must be selected again. Cancelling cannot reverse provider work already sent.</p>
        <ul>{unadmitted.map(request => <li key={request.requestKey}>{request.name} — admission was not confirmed. Check the saved jobs list before reselecting this file. <button type="button" onClick={() => { forgetUpload(request.requestKey); setRefresh(n => n + 1) }}>Dismiss</button></li>)}</ul>
        <ul>{jobs.map(job => <li key={job.job_id}>{job.kind} — {job.status} {job.job_stage} {job.result?.[0]?.id && <Link to={`/review/${job.result[0].id}`}>Review</Link>}
            {['failed', 'retry_required', 'cancelled'].includes(job.status) && <button onClick={() => action(job, true)}>Retry saved input</button>}
            {['queued', 'processing', 'retry_required'].includes(job.status) && <button onClick={() => action(job, false)}>Cancel</button>}</li>)}</ul>
        <button onClick={() => savedJobsApi.deleted().then(r => setDeleted(r.data.items)).catch(e => setMessage(e.message))}>View deleted drafts</button>
        <ul>{deleted.map(row => <li key={row.id}>{row.file_name} — restore until {new Date(row.restore_until).toLocaleDateString()} {!row.source_purged_at && Date.parse(row.restore_until) > Date.now() && <button onClick={() => restore(row.id)}>Restore</button>}</li>)}</ul>
        <p role="status">{message}</p></details>
}

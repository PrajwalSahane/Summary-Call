/* Manual browser harness: synthetic files, mocked HTTP, no providers or Tally. */
import { createRoot } from 'react-dom/client'
import { MemoryRouter, Routes, Route, Outlet } from 'react-router-dom'
import Layout from '../src/Layout'
import Statements from '../src/pages/Statements'
import { TallyContext, ThemeContext, ToastContext } from '../src/contexts'
import api from '../src/api'
import '../src/index.css'

const jobs = new Map(), requests = []
let interrupt = false, fileSequence = 0, allowLogout = false
localStorage.setItem('pvs_user', JSON.stringify({ first_name: 'Synthetic', firm_name: 'Disposable QA', role: 'admin' }))
localStorage.setItem('pvs_token', 'synthetic-local-test')
window.fetch = () => Promise.reject(new Error('External traffic disabled in this harness'))
window.confirm = message => { document.getElementById('probe-result').textContent = message; return allowLogout }
api.defaults.adapter = async config => {
    if (config.signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    requests.push({ method: config.method, url: config.url, key: config.headers['Idempotency-Key'] })
    let data = {}
    if (config.url === '/companies') data = [{ id: 1, name: 'Synthetic Company', tally_company_name: 'Synthetic Company' }]
    else if (config.url.includes('/tally/')) data = { items: [] }
    else if (config.url.startsWith('/statements?')) data = { items: [], total: 0 }
    else if (config.url.startsWith('/statements/upload-async')) {
        const id = `job-${jobs.size + 1}`
        jobs.set(id, false)
        data = { job_id: id, status: 'processing' }
    } else if (config.url.startsWith('/billing/jobs/')) {
        if (interrupt) throw Object.assign(new Error('Connection interrupted'), { config, response: { status: 503, data: {} } })
        const id = config.url.split('/').pop()
        data = jobs.get(id) ? { status: 'complete', result: [{ id: jobs.size, total: 1 }] } : { status: 'processing', job_progress: 30 }
    } else throw new Error(`Unmocked request: ${config.url}`)
    return { data, status: 200, headers: {}, config }
}
function addFiles() {
    const input = document.querySelector('input[type="file"]'), transfer = new DataTransfer()
    for (let i = 0; i < 2; i++) transfer.items.add(new File(['Date,Narration,Debit,Credit,Balance\n2026-04-01,Synthetic,,10,1010'], `synthetic-${++fileSequence}.csv`, { type: 'text/csv' }))
    input.files = transfer.files
    input.dispatchEvent(new Event('change', { bubbles: true }))
}
export function Tools() {
    return <div style={{ position: 'fixed', bottom: 0, left: 0, zIndex: 99999, background: '#fff', border: '2px solid #555', padding: 8, fontSize: 14 }}>
        <button onClick={addFiles}>QA: add two synthetic files</button>
        <button onClick={() => { for (const id of jobs.keys()) jobs.set(id, true) }}>QA: complete submitted jobs</button>
        <button onClick={() => { interrupt = !interrupt }}>QA: toggle connection failure</button>
        <button onClick={() => { const event = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(event); document.getElementById('probe-result').textContent = event.defaultPrevented ? 'Reload warning active' : 'No unsent-file warning' }}>QA: check reload warning</button>
        <button onClick={() => { allowLogout = true }}>QA: allow logout</button>
        <button onClick={() => { document.getElementById('probe-result').textContent = JSON.stringify({ jobs: [...jobs], uploads: requests.filter(r => r.method === 'post'), reads: requests.filter(r => r.url.startsWith('/billing/jobs/')).length }) }}>QA: show requests</button>
        <output id="probe-result" style={{ display: 'block', maxWidth: '95vw' }} />
    </div>
}
createRoot(document.getElementById('root')).render(
    <ThemeContext.Provider value={{ theme: 'light', toggle: () => {} }}><ToastContext.Provider value={() => {}}>
        <TallyContext.Provider value={{ activeCompany: 'Synthetic Company', companiesCache: [], bridgeHealth: { ok: false }, tallyPing: { ok: false } }}>
            <MemoryRouter initialEntries={['/statements']}><Routes>
                <Route element={<Layout><Outlet /></Layout>}>
                    <Route path="/statements" element={<Statements />} />
                    <Route path="/dashboard" element={<h1>QA navigation destination</h1>} />
                </Route>
                <Route path="/login" element={<h1>Signed out; upload windows unmounted</h1>} />
            </Routes><Tools /></MemoryRouter>
        </TallyContext.Provider>
    </ToastContext.Provider></ThemeContext.Provider>,
)

// Run against local Vite with Playwright on NODE_PATH. All API and Tally requests are mocked.
// Optional: ACCOUNTING_PREVIEW_URL and ACCOUNTING_BROWSER_EXECUTABLE.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
const { chromium } = createRequire(import.meta.url)('playwright')
const origin = new URL(process.env.ACCOUNTING_PREVIEW_URL || 'http://127.0.0.1:5183').origin
assert.ok(['localhost', '127.0.0.1'].includes(new URL(origin).hostname), 'Use a local preview')
const browser = await chromium.launch({ headless: true, executablePath: process.env.ACCOUNTING_BROWSER_EXECUTABLE || undefined })
try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
    await context.addInitScript(() => {
        localStorage.setItem('pvs_user', JSON.stringify({ id: 1, firm_id: 7, first_name: 'Demo', role: 'admin' }))
    })
    let phase = 'failed'
    let finishPosting
    let signalPosting
    const postingStarted = new Promise(resolve => { signalPosting = resolve })
    const postingResult = new Promise(resolve => { finishPosting = resolve })
    const requests = { statement: 0, rows: 0, posting: 0, mutations: 0 }
    const row = { id: 1, revision: 1, tx_date: '2026-09-01', narration: 'Synthetic bank receipt', amount: '60.00', tx_type: 'Receipt', direction: 'Deposit', ledger: 'Sales', is_saved: 1 }
    await context.route('**/*', async route => {
        const url = new URL(route.request().url())
        const reply = (data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) })
        if (url.origin !== origin) return reply({}, 503)
        if (!url.pathname.startsWith('/api/')) return route.continue()
        if (url.pathname === '/api/auth/refresh') return reply({ token: 'synthetic-test-only' })
        if (route.request().method() !== 'GET') requests.mutations++
        const fail = () => reply({ detail: 'timeout of 30000ms exceeded; internal connection details' }, 503)
        if (url.pathname === '/api/statements/111') {
            requests.statement++
            return ['failed', 'rows-only'].includes(phase) ? fail() : reply({ id: 111, company_id: 10, company_name: 'Synthetic Trading', tally_company_name: 'Synthetic Trading', bank_name: 'Demo Bank', from_date: '2026-09-01', to_date: '2026-09-30' })
        }
        if (url.pathname === '/api/bank-review/111') {
            requests.rows++
            return phase === 'failed' ? fail() : reply({ items: [row], total: 1, page: 1, counts: { entries: 1, pending: 0, verified: 1, matching_verified: 1, debits: '0.00', credits: '60.00' } })
        }
        if (url.pathname === '/api/bank-review/111/posting/pending') {
            requests.posting++
            if (phase === 'recovering') { signalPosting(); await postingResult }
            if (phase === 'pending') return reply({ items: [{ token: 'synthetic-token', company: 'Synthetic Trading', transaction_ids: [1] }] })
            return phase === 'recovering' ? reply({ items: [] }) : fail()
        }
        if (url.pathname === '/api/bank-review/111/export') return reply({ detail: 'Export temporarily unavailable.' }, 503)
        if (url.pathname.includes('entity-ledger')) return reply([])
        return reply({ items: [] })
    })
    const page = await context.newPage()
    page.setDefaultTimeout(10000)
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const post = page.getByRole('button', { name: 'Post to Tally', exact: true })
    const retry = page.getByRole('button', { name: 'Retry loading', exact: true })
    await page.goto(`${origin}/review/111`)
    await retry.waitFor()
    assert.equal(await post.isDisabled(), true)
    assert.match(await page.locator('.reference-statement-context').innerText(), /unavailable/)
    assert.doesNotMatch(await page.locator('.workspace-notice--error').innerText(), /30000|timeout|internal/)

    phase = 'rows-only'
    await retry.click()
    await retry.waitFor()
    await page.getByText(row.narration, { exact: true }).waitFor()
    assert.equal(await post.isDisabled(), true, 'Rows alone must not enable posting')
    assert.match(await page.locator('.workspace-notice--error').innerText(), /full statement/)
    assert.ok(requests.statement >= 2 && requests.posting >= 2, 'Retry reloads header and posting status as well as rows')

    phase = 'posting-only'
    await retry.click()
    await retry.waitFor()
    assert.match(await page.locator('.reference-statement-context').innerText(), /Synthetic Trading/)
    assert.match(await page.locator('.workspace-notice--error').innerText(), /posting status/)
    assert.equal(await post.isDisabled(), true, 'Failed posting status still blocks posting')

    phase = 'recovering'
    await retry.click()
    await postingStarted
    assert.equal(await post.isDisabled(), true, 'An in-flight status check still blocks posting')
    assert.equal(await page.getByRole('button', { name: 'Retrying…', exact: true }).isDisabled(), true)
    finishPosting()
    await page.locator('.workspace-notice--error').waitFor({ state: 'detached' })
    assert.equal(await post.isDisabled(), false)
    assert.doesNotMatch(await page.locator('.reference-statement-context').innerText(), /Loading|unavailable/)

    // A successful row refresh must not erase an unrelated failed action.
    await page.getByText('More options', { exact: true }).click()
    await page.getByRole('button', { name: 'Export CSV', exact: true }).click()
    await page.getByText('Export temporarily unavailable.', { exact: true }).waitFor()
    await page.getByLabel('Rows per page').selectOption('25')
    await page.getByText(row.narration, { exact: true }).waitFor()
    assert.equal(await page.getByText('Export temporarily unavailable.', { exact: true }).count(), 1)

    phase = 'pending'
    await page.reload()
    await page.getByText('1 transactions awaiting posting confirmation', { exact: true }).waitFor()
    assert.equal(await post.isDisabled(), true, 'A pending posting batch must remain blocked after a successful load')
    assert.equal(requests.mutations, 0, 'Retrying loading must never submit or replay a posting')
    assert.deepEqual(errors, [])
    console.log('Passed: partial-load retry, header recovery, stale-error clearing, posting guards, independent action errors, and read-only retries.')
} finally {
    await browser.close()
}

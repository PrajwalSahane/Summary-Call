// Run against local Vite with Playwright on NODE_PATH. All APIs and bridge calls are mocked.
// Optional: ACCOUNTING_PREVIEW_URL and ACCOUNTING_BROWSER_EXECUTABLE.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
const { chromium } = createRequire(import.meta.url)('playwright')
const origin = new URL(process.env.ACCOUNTING_PREVIEW_URL || 'http://127.0.0.1:5183').origin
assert.ok(['localhost', '127.0.0.1'].includes(new URL(origin).hostname), 'Use a local preview')
const browser = await chromium.launch({ headless: true, executablePath: process.env.ACCOUNTING_BROWSER_EXECUTABLE || undefined })
try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' })
    await context.addInitScript(() => {
        localStorage.setItem('pvs_user', JSON.stringify({ id: 1, firm_id: 7, first_name: 'Demo', role: 'admin' }))
        localStorage.setItem('pvs_active_tally_company', 'Acme Trading')
        localStorage.setItem('pvs_theme', 'dark')
    })
    const uploads = []
    const complete = new Set()
    const polls = new Set()
    const companies = [{ id: 10, name: 'Acme Trading' }, { id: 20, name: 'Beta Industries' }]
    await context.route('**/*', async route => {
        const request = route.request()
        const url = new URL(request.url())
        const reply = (data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) })
        if (url.origin !== origin) return reply({}, 503)
        if (!url.pathname.startsWith('/api/')) return route.continue()
        if (url.pathname === '/api/auth/refresh') return reply({ token: 'synthetic-test-only' })
        if (url.pathname === '/api/companies') return reply(companies)
        if (url.pathname === '/api/tally/masters/companies') return reply({ items: companies })
        if (url.pathname === '/api/statements') return reply({ items: [], total: 0 })
        if (url.pathname === '/api/statements/upload-async') {
            uploads.push({ company: url.searchParams.get('company_id'), key: request.headers()['idempotency-key'] })
            return reply({ job_id: `job-${uploads.length}`, status: 'processing' }, 202)
        }
        if (url.pathname.startsWith('/api/billing/jobs/')) {
            const id = url.pathname.split('/').pop()
            polls.add(id)
            return complete.has(id)
                ? reply({ status: 'complete', result: [{ id: Number(id.split('-')[1]), total: 184 }] })
                : reply({ status: 'processing', job_progress: 66, job_stage: 'Internal model batches 55/74' })
        }
        return reply({})
    })
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    page.setDefaultTimeout(10000)
    const file = name => ({ name, mimeType: 'application/pdf', buffer: Buffer.from('Synthetic statement') })
    const waitForPoll = async id => {
        const until = Date.now() + 10000
        while (!polls.has(id) && Date.now() < until) await new Promise(resolve => setTimeout(resolve, 50))
        assert.ok(polls.has(id), `${id} must start without waiting for earlier uploads`)
    }
    await page.goto(`${origin}/statements?upload=1`)
    await page.locator('input[type=file]').setInputFiles(file('first.pdf'))
    await page.getByRole('button', { name: 'Import statement', exact: true }).click()
    await waitForPoll('job-1')
    assert.equal(await page.locator('.import-footer button').count(), 0, 'No footer minimize button')
    await page.getByRole('button', { name: 'Minimize import', exact: true }).click()
    await page.getByRole('button', { name: 'Upload New', exact: true }).click()
    await page.getByRole('heading', { name: 'Import bank statements', exact: true }).waitFor()
    assert.equal(await page.locator('dialog .import-file').count(), 0)
    await page.locator('.import-company .form-control').click()
    await page.getByRole('button', { name: 'Beta Industries', exact: true }).click()
    await page.locator('input[type=file]').setInputFiles(file('second.pdf'))
    await page.getByRole('button', { name: 'Import statement', exact: true }).click()
    await waitForPoll('job-2')
    assert.equal(uploads.length, 2)
    assert.deepEqual(uploads.map(upload => upload.company), ['10', '20'])
    assert.notEqual(uploads[0].key, uploads[1].key)
    await page.getByRole('button', { name: 'Minimize import', exact: true }).click()
    assert.equal(await page.locator('.statement-import-pill').count(), 2)
    const first = page.getByRole('button', { name: 'Open import for first.pdf', exact: true })
    const second = page.getByRole('button', { name: 'Open import for second.pdf', exact: true })
    const firstBounds = await first.boundingBox()
    const secondBounds = await second.boundingBox()
    assert.ok(firstBounds.y + firstBounds.height <= secondBounds.y, 'Progress entries must not overlap')
    await page.setViewportSize({ width: 390, height: 844 })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false)
    await first.click()
    assert.match(await page.locator('dialog').innerText(), /first.pdf/)
    assert.match(await page.locator('.import-company-context').innerText(), /Acme Trading/)
    assert.doesNotMatch(await page.locator('dialog').innerText(), /second.pdf|Internal model|batches/)
    await page.getByRole('button', { name: 'Minimize import', exact: true }).click()
    complete.add('job-2')
    await second.getByText('Ready to review', { exact: true }).waitFor()
    assert.match(await first.innerText(), /Preparing statements/)
    await second.click()
    await page.getByRole('heading', { name: 'Your statement is ready', exact: true }).waitFor()
    await page.getByRole('button', { name: 'Close import', exact: true }).click()
    assert.equal(await page.locator('.statement-import-pill').count(), 1, 'Closing second keeps first mounted')
    await page.getByRole('button', { name: 'Upload one now', exact: true }).click()
    await page.getByRole('heading', { name: 'Import bank statements', exact: true }).waitFor()
    await page.getByRole('button', { name: 'Cancel', exact: true }).click()
    complete.add('job-1')
    await first.getByText('Ready to review', { exact: true }).waitFor()
    await first.click()
    await page.getByRole('heading', { name: 'Your statement is ready', exact: true }).waitFor()
    assert.match(await page.locator('dialog').innerText(), /first.pdf/)
    assert.equal(uploads.length, 2, 'Restoring or closing must not resubmit files')
    assert.deepEqual(errors, [])
    console.log('Passed: independent uploads, companies and completion; both upload entry points; minimize/restore; no footer button; mobile layout.')
} finally {
    await browser.close()
}

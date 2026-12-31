// Local UI regression check. Every API and bridge request is intercepted; no real account is used.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
const { chromium } = createRequire(import.meta.url)('playwright')
const origin = new URL(process.env.ACCOUNTING_PREVIEW_URL || 'http://127.0.0.1:5183').origin
assert.ok(['localhost', '127.0.0.1'].includes(new URL(origin).hostname), 'Use a local preview')
const browser = await chromium.launch({ headless: true, executablePath: process.env.ACCOUNTING_BROWSER_EXECUTABLE || undefined })
try {
    const context = await browser.newContext({ viewport: { width: 1680, height: 1100 }, reducedMotion: 'reduce' })
    await context.addInitScript(() => {
        localStorage.setItem('pvs_user', JSON.stringify({ id: 1, firm_id: 7, first_name: 'Demo', role: 'admin', firm_name: 'Demo workspace' }))
        localStorage.setItem('pvs_theme', 'light')
    })
    const banks = ['Central Bank of India', 'Equitas Small Finance Bank Limited', 'Bank of Maharashtra', 'HDFC Bank', 'ICICI Bank', 'Axis Bank', 'State Bank of India']
    const original = banks.map((bank, index) => ({
        id: index + 1, bank_name: bank, company_name: index % 2 ? 'Acme Trading' : 'Beta Industries',
        account_no: '123456780' + index, total: [156, 2226, 908, 128, 0, 0, 157][index],
        from_date: index === 4 ? null : '2025-09-11', to_date: index === 4 ? null : '2026-03-11',
        completed_at: index < 4 || index === 6 ? '2026-09-13T10:21:00Z' : null,
        status: index === 4 ? 'processing' : index === 5 ? 'failed' : 'complete',
        job_progress: 66, duplicate_of: index === 6 ? 1 : null,
    }))
    let records = [...original]
    let failList = false
    let failDelete = false
    let failPoll = true
    let delayedSearch = null
    const queries = []
    const mutations = []
    await context.route('**/*', async route => {
        const request = route.request()
        const url = new URL(request.url())
        const reply = (data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) })
        if (url.origin !== origin) return reply({}, 503)
        if (!url.pathname.startsWith('/api/')) return route.continue()
        if (url.pathname === '/api/auth/refresh') return reply({ token: 'synthetic-test-only' })
        if (url.pathname === '/api/statements') {
            const q = Object.fromEntries(url.searchParams)
            queries.push(q)
            if (failList) return reply({ detail: 'Internal database connection stack trace' }, 503)
            if (q.search === 'slow') {
                delayedSearch = () => reply({ items: [], total: 0 })
                return
            }
            const items = records.filter(item =>
                (!q.search || `${item.bank_name} ${item.company_name} ${item.account_no}`.toLowerCase().includes(q.search.toLowerCase())) &&
                (!q.status || item.status === q.status) &&
                (q.tx_min === undefined || item.total >= Number(q.tx_min)) &&
                (q.tx_max === undefined || item.total <= Number(q.tx_max)))
            return reply({ items: items.slice((q.page - 1) * q.page_size, q.page * q.page_size), total: items.length })
        }
        if (/\/statements\/\d+\/processing-status$/.test(url.pathname)) {
            if (failPoll) return reply({ detail: 'Internal polling failure' }, 503)
            const item = records.find(item => item.id === Number(url.pathname.split('/')[3]))
            return reply(item)
        }
        if (/\/statements\/\d+$/.test(url.pathname) && request.method() === 'DELETE') {
            mutations.push(url.pathname)
            if (failDelete) return reply({ detail: 'Internal delete exception' }, 503)
            records = records.filter(item => item.id !== Number(url.pathname.split('/').pop()))
            return reply({ ok: true })
        }
        return reply({})
    })
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    page.setDefaultTimeout(10000)
    const rows = page.locator('.library-table tbody tr')
    const waitRows = async count => {
        await page.waitForFunction(expected => document.querySelectorAll('.library-table tbody tr').length === expected, count)
    }
    const refresh = async () => {
        const response = page.waitForResponse(response => new URL(response.url()).pathname === '/api/statements')
        await page.getByRole('button', { name: 'Refresh statements', exact: true }).click()
        await response
        await page.getByRole('button', { name: 'Refresh statements', exact: true }).waitFor({ state: 'visible' })
    }
    await page.goto(`${origin}/statements`)
    await waitRows(7)
    await page.screenshot({ path: '/tmp/accounting-library-desktop.png', fullPage: true })
    assert.equal(await page.getByRole('link', { name: 'Possible duplicate' }).getAttribute('href'), '/review/1')
    assert.doesNotMatch(await page.locator('.statement-library').innerText(), /stack trace|Internal|batches|job_id/)
    assert.match(await rows.nth(4).innerText(), /Period not available/)
    for (const width of [1920, 1280, 1151, 1100, 1024, 1000, 900, 800, 768, 640, 390, 320]) {
        await page.setViewportSize({ width, height: 1000 })
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `No horizontal overflow at ${width}px`)
        if (width === 1280) await page.screenshot({ path: '/tmp/accounting-library-laptop.png', fullPage: true })
        if (width === 390) await page.screenshot({ path: '/tmp/accounting-library-mobile.png', fullPage: true })
    }
    await page.setViewportSize({ width: 1680, height: 1100 })
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'dark'))
    await page.screenshot({ path: '/tmp/accounting-library-dark.png', fullPage: true })
    await page.evaluate(() => document.documentElement.setAttribute('data-theme', 'light'))
    await page.getByRole('button', { name: 'Ready to review', exact: true }).click()
    await waitRows(5)
    assert.equal(queries.at(-1).status, 'complete')
    await page.getByRole('button', { name: 'Needs attention', exact: true }).click()
    await waitRows(1)
    assert.equal(queries.at(-1).status, 'failed')
    await page.getByRole('button', { name: 'All statements', exact: true }).click()
    await waitRows(7)
    await page.getByRole('searchbox', { name: 'Search statements' }).fill('Acme')
    await waitRows(3)
    assert.equal(queries.at(-1).search, 'Acme')
    await page.getByRole('searchbox', { name: 'Search statements' }).fill('slow')
    await page.waitForFunction(() => document.querySelector('.library-results-heading').textContent.includes('Loading'))
    await page.getByRole('searchbox', { name: 'Search statements' }).fill('Central')
    await waitRows(1)
    assert.ok(delayedSearch)
    await delayedSearch()
    await page.waitForTimeout(100)
    assert.match(await rows.innerText(), /Central Bank/)
    await page.getByRole('button', { name: 'Clear filters', exact: true }).click()
    await waitRows(7)
    await page.getByRole('button', { name: 'Filters', exact: true }).click()
    await page.getByRole('spinbutton', { name: 'Transactions from' }).fill('200')
    await page.getByRole('spinbutton', { name: 'Transactions to' }).fill('100')
    await page.getByRole('button', { name: 'Apply filters' }).click()
    await page.getByRole('alert').filter({ hasText: 'Maximum transactions' }).waitFor()
    await page.getByRole('spinbutton', { name: 'Transactions to' }).fill('2500')
    await page.getByLabel('Statement period from').fill('2025-01-01')
    await page.getByLabel('Processed date to').fill('2026-09-30')
    await page.screenshot({ path: '/tmp/accounting-library-filters.png', fullPage: true })
    for (const width of [800, 390, 320]) {
        await page.setViewportSize({ width, height: 1000 })
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `Filters fit at ${width}px`)
    }
    await page.setViewportSize({ width: 1680, height: 1100 })
    await page.getByRole('button', { name: 'Apply filters' }).click()
    await waitRows(2)
    assert.equal(queries.at(-1).tx_min, '200')
    assert.equal(queries.at(-1).tx_max, '2500')
    assert.equal(queries.at(-1).period_from, '2025-01-01')
    assert.equal(queries.at(-1).completed_to, '2026-09-30')
    await page.getByRole('button', { name: 'Remove Transactions filter' }).click()
    await waitRows(7)
    await page.getByRole('button', { name: 'Clear filters', exact: true }).click()
    await waitRows(7)
    records = Array.from({ length: 21 }, (_, index) => ({ ...original[index % 7], id: index + 1 }))
    await refresh()
    await waitRows(10)
    await page.getByRole('button', { name: 'Next page', exact: true }).click()
    await page.waitForFunction(() => document.querySelector('.library-pagination nav > span').textContent === '2 / 3')
    await page.getByRole('button', { name: 'Next page', exact: true }).click()
    await waitRows(1)
    assert.equal(queries.at(-1).page, '3')
    await page.locator('.library-row-menu summary').click()
    await page.getByRole('button', { name: 'Delete statement', exact: true }).click()
    await page.getByRole('button', { name: 'Cancel', exact: true }).click()
    assert.equal(mutations.length, 0, 'Cancel does not delete')
    await page.locator('.library-row-menu summary').click()
    await page.getByRole('button', { name: 'Delete statement', exact: true }).click()
    failDelete = true
    await page.getByRole('dialog').getByRole('button', { name: 'Delete statement', exact: true }).click()
    await page.getByText('This statement could not be deleted. Please try again.').waitFor()
    assert.doesNotMatch(await page.getByRole('dialog').innerText(), /Internal/)
    failDelete = false
    await page.getByRole('dialog').getByRole('button', { name: 'Delete statement', exact: true }).click()
    await waitRows(10)
    assert.equal(queries.at(-1).page, '2', 'Delete last row returns to the previous page')
    await page.getByRole('button', { name: 'Processing', exact: true }).click()
    await waitRows(3)
    assert.equal(queries.at(-1).page, '1', 'Status filter resets pagination')
    failPoll = false
    records = records.map(item => ({ ...item, status: 'complete' }))
    await page.getByRole('heading', { name: 'No statements found', exact: true }).waitFor()
    await page.getByRole('button', { name: 'Clear filters', exact: true }).first().click()
    await waitRows(10)
    await page.getByRole('combobox', { name: 'Rows per page' }).selectOption('20')
    await waitRows(20)
    assert.equal(queries.at(-1).page_size, '20')
    failList = true
    await refresh()
    await page.getByRole('button', { name: 'Try again', exact: true }).waitFor()
    assert.doesNotMatch(await page.locator('.statement-library').innerText(), /stack trace|Internal/)
    failList = false
    await page.getByRole('button', { name: 'Try again', exact: true }).click()
    await waitRows(20)
    assert.equal(await page.getByRole('alert').count(), 0)
    assert.deepEqual(errors, [])
    console.log('Passed: responsive light/dark layouts, status/search/date/transaction filters, stale response recovery, pagination, delete confirmation/retry, processing completion, safe errors and load retry.')
} finally { await browser.close() }

// Auto-detect transaction category from narration text
const RULES = [
    { cat: 'Salary', color: '#10b981', bg: 'rgba(16,185,129,0.12)', re: /salary|payroll|ctc|increment|stipend/i },
    { cat: 'Rent', color: '#f59e0b', bg: 'rgba(245,158,11,0.12)', re: /rent|lease|landlord|hostel/i },
    { cat: 'Tax / GST', color: '#f43f5e', bg: 'rgba(244,63,94,0.12)', re: /gst|tds|tax|it dept|income ?tax/i },
    { cat: 'Transfer', color: '#6366f1', bg: 'rgba(99,102,241,0.12)', re: /neft|imps|rtgs|transfer|upi/i },
    { cat: 'Utilities', color: '#22d3ee', bg: 'rgba(34,211,238,0.12)', re: /electric|water|gas|bill|bses|bescom|mseb/i },
    { cat: 'Insurance', color: '#a78bfa', bg: 'rgba(167,139,250,0.12)', re: /insurance|lic|bajaj|tata aig|hdfc ergo/i },
    { cat: 'Investment', color: '#34d399', bg: 'rgba(52,211,153,0.12)', re: /mutual fund|sip|fd|rd|fixed dep|invest/i },
    { cat: 'Loan / EMI', color: '#fb923c', bg: 'rgba(251,146,60,0.12)', re: /emi|loan|repayment|home loan|car loan/i },
    { cat: 'ATM / Cash', color: '#64748b', bg: 'rgba(100,116,139,0.12)', re: /atm|cash withdrawal|cdm/i },
    { cat: 'Interest', color: '#78716c', bg: 'rgba(120,113,108,0.12)', re: /interest|int :|od limit|od charge/i },
]

export function detectCategory(narration = '') {
    for (const r of RULES) {
        if (r.re.test(narration)) return r
    }
    return { cat: 'Other', color: '#94a3b8', bg: 'rgba(148,163,184,0.1)' }
}

/** Build once per statement; checking every row must not re-sort the statement. */
export function createAnomalyDetector(allTx) {
    const amounts = allTx.map(t => t.amount).filter(Boolean).sort((a, b) => a - b)
    const median = amounts[Math.floor(amounts.length / 2)] || 0
    const duplicates = new Map()
    for (const tx of allTx) {
        let group = duplicates
        for (const value of [tx.tx_date, tx.amount, tx.tx_type]) {
            if (!group.has(value)) group.set(value, new Map())
            group = group.get(value)
        }
        group.set(tx.id, true)
    }
    return tx => {
        const flags = []
        const ids = duplicates.get(tx.tx_date)?.get(tx.amount)?.get(tx.tx_type)
        if (!Number.isNaN(tx.amount) && ids && (ids.size > 1 || !ids.has(tx.id))) {
            flags.push('Possible duplicate')
        }
        if (tx.amount > median * 5 && tx.amount > 10000) flags.push('Unusually large')
        if (tx.amount > 0 && tx.amount % 10000 === 0) flags.push('Round amount')
        return flags
    }
}

const inrNumber = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 })

export function fmtINR(n) {
    if (n == null) return '–'
    return '₹' + inrNumber.format(typeof n === 'string' ? n.trim().replace(/^[-+]/, '') : Math.abs(n))
}

/** Display ISO date/time as DD-MM-YYYY, h:mm AM/PM (local). */
export function fmtDateTime(d) {
    if (d == null || d === '') return '–'
    const dt = new Date(d)
    if (Number.isNaN(dt.getTime())) return '–'
    const datePart = fmtDate(d)
    const timePart = dt.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', hour12: true })
    return `${datePart}, ${timePart}`
}

/** Display date as DD-MM-YYYY (hyphen-separated, zero-padded). Storage format unchanged. */
export function fmtDate(d) {
    if (d == null || d === '') return '–'
    const s = String(d).trim()
    if (!s) return '–'
    let m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/)
    if (m) {
        return `${String(m[3]).padStart(2, '0')}-${String(m[2]).padStart(2, '0')}-${m[1]}`
    }
    m = s.match(/^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})$/)
    if (m) {
        return `${String(m[1]).padStart(2, '0')}-${String(m[2]).padStart(2, '0')}-${m[3]}`
    }
    m = s.match(/^(\d{4})(\d{2})(\d{2})$/)
    if (m) return `${m[3]}-${m[2]}-${m[1]}`
    return s
}

export const LEDGER_LIST = [
    'Cash', 'Bank', 'Sales', 'Purchase', 'Sundry Debtors', 'Sundry Creditors',
    'Duties & Taxes', 'Indirect Expenses', 'Direct Expenses', 'Capital Account',
    'Loans (Liability)', 'Fixed Assets', 'Salary Payable', 'Rent Expense',
    'Interest Income', 'Interest Expense', 'Miscellaneous Expense', 'Miscellaneous Expenses',
]

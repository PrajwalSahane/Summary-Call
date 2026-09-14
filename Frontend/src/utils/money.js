/** Exact cents for financial comparisons and XML. API money arrives as decimal strings. */
export function moneyCents(value) {
    const match = String(value).trim().match(/^([+-]?)(\d+)(?:\.(\d{1,2}))?$/)
    if (!match) throw new Error('Use an amount with at most two decimal places')
    const cents = BigInt(match[2]) * 100n + BigInt((match[3] || '').padEnd(2, '0'))
    return match[1] === '-' ? -cents : cents
}

export function moneyText(cents) {
    const absolute = cents < 0n ? -cents : cents
    return `${cents < 0n ? '-' : ''}${absolute / 100n}.${String(absolute % 100n).padStart(2, '0')}`
}

export function positiveAmount(value) {
    try { return moneyCents(value) > 0n } catch { return false }
}

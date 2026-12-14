import { moneyCents, moneyText } from './money.js'

/** Tally XML: debits are negative, credits positive (Tally developer payment sample). */
export function bankPostingAmounts(amount, withdrawal) {
    const parsed = moneyCents(amount)
    const value = parsed < 0n ? -parsed : parsed
    if (value <= 0n)
        throw new Error('A positive bank transaction amount is required')
    const formatted = moneyText(value)
    return {
        party: withdrawal ? `-${formatted}` : formatted,
        bank: withdrawal ? formatted : `-${formatted}`,
        partyDebit: withdrawal ? 'Yes' : 'No',
        bankDebit: withdrawal ? 'No' : 'Yes',
    }
}

export function eligibleBankRows(rows) {
    return rows.filter(
        (row) => row.verified && !row.posting_batch_id && !row.tally_pushed_at && row.tally_synced !== 1 && row.tally_synced !== true,
    )
}

/** Browser requests dispatch; the enrolled bridge alone reports the result. */
export async function submitBankPosting({ request, config, prepare, send, status }) {
    const batch = await prepare(request)
    let result
    try { result = await send(batch.token, config) }
    catch (error) { result = { ok: false, message: error.message } }
    const outcome = await status(batch.token)
    return { batch, result, outcome }
}

/** A linked statement company must agree with the explicitly selected Tally company. */
export function bankPostingCompanyError(linkedCompany, selectedCompany) {
    const expected = String(linkedCompany || '').trim()
    const selected = String(selectedCompany || '').trim()
    if (!selected) return 'Select a Tally company before posting.'
    if (expected && expected !== selected)
        return `This statement is linked to "${expected}". Select that company in the Tally connection settings before posting.`
    return ''
}

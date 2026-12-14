import { bankPostingAmounts } from './bankPosting.js'
import {
    getTallyBridgeConfig,
    getTallyLedgerDefaults,
    getTallyImportXmlOptions,
    TALLY_PRIMARY_GROUPS,
} from '../tallyBridge.js'

export const VCH_TYPES = ['Payment', 'Receipt', 'Contra', 'Journal', 'Sales', 'Purchase']

export function normalizeVchType(t) {
    // Fold legacy split-contra values into the standard 'Contra' type.
    if (t === 'Contra Deposit' || t === 'Contra Withdrawal') return 'Contra'
    return t
}

export function bankRowDirection(row) {
    const d = (row?.direction || '').trim()
    if (d === 'Deposit' || d === 'Withdrawal') return d
    if (row?.tx_type === 'Contra Withdrawal') return 'Withdrawal'
    if (row?.tx_type === 'Contra Deposit') return 'Deposit'
    return directionForVchType(row?.tx_type) || ''
}

export function normalizeBankReviewRow(row) {
    return { ...row, direction: bankRowDirection(row), tx_type: normalizeVchType(row.tx_type), verified: row.is_saved === 1 }
}

/** Direction is authoritative; legacy split Contra types retain their original column. */
export function isDebitRow(row) {
    return bankRowDirection(row) === 'Withdrawal'
}

/** Money direction implied by a voucher type, or null when it doesn't imply one. */
export function directionForVchType(t) {
    if (t === 'Payment') return 'Withdrawal'
    if (t === 'Receipt') return 'Deposit'
    return null
}

/** Tally master voucher types — not PVS UI labels (TP often misreports other failures as “date missing”). */
function tallyImportVoucherTypeName(ourType) {
    const t = String(ourType || 'Payment').trim()
    if (t === 'Contra Deposit' || t === 'Contra Withdrawal') return 'Contra'
    return t
}

/** Bank/statement dates → yyyymmdd for Tally &lt;DATE&gt; (shared with import range). */
export function parseTxDateToYYYYMMDD(d) {
    const pad = (n) => String(n).padStart(2, '0')
    const fromExcelSerial = (serial) => {
        if (!Number.isFinite(serial) || serial < 1 || serial > 1000000) return ''
        const epochMs = Date.UTC(1899, 11, 30) + Math.floor(serial) * 86400000
        const dt = new Date(epochMs)
        if (Number.isNaN(dt.getTime())) return ''
        const y = dt.getUTCFullYear()
        if (y < 1980 || y > 2100) return ''
        return `${y}${pad(dt.getUTCMonth() + 1)}${pad(dt.getUTCDate())}`
    }
    if (d == null) return ''
    if (typeof d === 'number' && Number.isFinite(d)) {
        if (d >= 25000 && d <= 120000) {
            const ymd = fromExcelSerial(d)
            if (ymd && isValidCalendarYYYYMMDD(ymd)) return ymd
        }
    }
    const s = String(d).trim()
    if (!s) return ''
    if (/^\d{5,7}$/.test(s)) {
        const n = parseInt(s, 10)
        if (n >= 25000 && n <= 120000) {
            const ymd = fromExcelSerial(n)
            if (ymd && isValidCalendarYYYYMMDD(ymd)) return ymd
        }
    }
    if (/^\d{8}$/.test(s)) {
        if (isValidCalendarYYYYMMDD(s)) return s
        return ''
    }
    let m = s.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/)
    if (m) {
        const ymd = `${m[1]}${pad(m[2])}${pad(m[3])}`
        return isValidCalendarYYYYMMDD(ymd) ? ymd : ''
    }
    m = s.match(/^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})$/)
    if (m) {
        const ymd = `${m[3]}${pad(m[2])}${pad(m[1])}`
        return isValidCalendarYYYYMMDD(ymd) ? ymd : ''
    }
    m = s.match(/^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2})$/)
    if (m) {
        const ymd = `20${m[3]}${pad(m[2])}${pad(m[1])}`
        return isValidCalendarYYYYMMDD(ymd) ? ymd : ''
    }
    const dt = new Date(s)
    if (!Number.isNaN(dt.getTime())) {
        const ymd = `${dt.getFullYear()}${pad(dt.getMonth() + 1)}${pad(dt.getDate())}`
        return isValidCalendarYYYYMMDD(ymd) ? ymd : ''
    }
    return ''
}

/** Tally STATICVARIABLES SVFROMDATE / SVTODATE use D-MMM-YYYY (e.g. 1-Apr-2008), not yyyymmdd. */
export function yyyymmddToDMmmYYYY(ymd) {
    if (!/^\d{8}$/.test(ymd)) return ''
    const y = parseInt(ymd.slice(0, 4), 10)
    const mo = parseInt(ymd.slice(4, 6), 10)
    const d = parseInt(ymd.slice(6, 8), 10)
    if (mo < 1 || mo > 12 || d < 1 || d > 31) return ''
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    const dt = new Date(y, mo - 1, d)
    if (dt.getFullYear() !== y || dt.getMonth() !== mo - 1 || dt.getDate() !== d) return ''
    return `${d}-${months[mo - 1]}-${y}`
}

/** Reject impossible calendar dates (Tally often returns bogus "Voucher date is missing" for bad yyyymmdd). */
function isValidCalendarYYYYMMDD(ymd) {
    if (!/^\d{8}$/.test(ymd)) return false
    const y = parseInt(ymd.slice(0, 4), 10)
    const mo = parseInt(ymd.slice(4, 6), 10) - 1
    const d = parseInt(ymd.slice(6, 8), 10)
    const dt = new Date(y, mo, d)
    return dt.getFullYear() === y && dt.getMonth() === mo && dt.getDate() === d
}

export function collectBadTallyDateRows(rows) {
    const badDateRows = []
    rows.forEach((r, i) => {
        const ymd = parseTxDateToYYYYMMDD(r.tx_date)
        if (!ymd) badDateRows.push({ index: i + 1, id: r.id, sl_no: r.sl_no, raw: r.tx_date })
    })
    return badDateRows
}

/**
 * Tally rejects ledgers under the wrong primary group (e.g. "Cash" under Sundry Creditors).
 * Infer a sensible default parent from the ledger name when auto-creating masters.
 */
function inferLedgerParentForMasters(name, bankParent, partyParent) {
    const n = (name || '').trim()
    const l = n.toLowerCase()
    const bp = (bankParent || '').trim() || 'Bank Accounts'
    const pp = (partyParent || '').trim() || 'Sundry Creditors'

    if (l === 'cash' || l === 'petty cash' || l.includes('cash-in-hand')) return 'Cash-in-Hand'
    if (
        l.includes('bank') ||
        l === 'bank account' ||
        l.includes(' od ') ||
        l.includes(' o/d') ||
        l.endsWith(' bank')
    )
        return bp
    if (/miscellaneous expenses?/.test(l)) return 'Indirect Expenses'
    if (
        /(^| )(rent|salary|wage|subscription|hosting|utility|utilities|charges|fees)( |$)/i.test(n) &&
        !/income/i.test(n)
    )
        return 'Indirect Expenses'
    if (/\bexpense\b/i.test(n) && !/income/i.test(n)) return 'Indirect Expenses'
    if (/income|revenue|\bsales\b|dividend/i.test(n)) return 'Indirect Incomes'
    if (/interest/.test(l) && /income/.test(l)) return 'Indirect Incomes'
    if (/debtor|customer|receivable/.test(l) || /\bsundry debtors\b/.test(l)) return 'Sundry Debtors'
    if (/creditor|supplier|vendor|payable/.test(l) || /\bsundry creditors\b/.test(l))
        return 'Sundry Creditors'
    if (/dut(y|ies)|\bgst\b|\btds\b|\bcess\b|tax\b/.test(l)) return 'Duties & Taxes'
    if (/loan|borrowing|emi|mortgage/.test(l)) return 'Unsecured Loans'
    if (/capital|partner|drawing|proprietor|promoter/.test(l)) return 'Capital Account'
    if (/fixed asset|equipment|computer|vehicle|furniture/.test(l)) return 'Fixed Assets'
    if (/investment|mutual fund|equity|shares|demat/.test(l)) return 'Investments'
    return pp
}

export function buildTallyXML(rows, opts = {}) {
    const parts = opts.parts || 'all'
    const badDateRows = collectBadTallyDateRows(rows)
    const tallyCompany = ((opts.config || getTallyBridgeConfig()).tallyCompany || '').trim()
    const { includeSvRange } = opts.importOptions || getTallyImportXmlOptions()
    const {
        partyLedger: defParty,
        bankLedger: defBank,
        partyParent,
        bankParent,
        autoCreate,
    } = opts.ledgerDefaults || getTallyLedgerDefaults()

    const xmlEsc = (s) =>
        (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
    const xmlEscAttr = (s) =>
        (s || '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

    // Tally resolves names matching a Primary GROUP to that group, not a ledger
    // (so a voucher referencing "Sundry Creditors" yields "Ledger ... does not exist!"
    // even after we created a ledger by that name). Rename collisions to "<name> A/c"
    // for *both* the LEDGER master and the voucher references.
    const safeLedgerName = (name) => {
        const n = (name || '').trim()
        if (!n) return n
        return TALLY_PRIMARY_GROUPS.has(n) ? `${n} A/c` : n
    }

    // Track every unique ledger name we reference so we can pre-create them in Tally.
    const partyLedgers = new Set()
    const bankLedgers = new Set()
    const includeMasters = parts !== 'vouchers_only'
    const includeVouchers = parts !== 'masters_only'

    rows.forEach((r) => {
        const party = safeLedgerName((r.ledger || '').trim() || defParty)
        const bank = safeLedgerName((r._bankLedger || '').trim() || defBank)
        if (party) partyLedgers.add(party)
        if (bank) bankLedgers.add(bank)
    })

    // Stable per-row REMOTEID/GUID. Dropping the in-array index `i` makes the GUID
    // survive filter / sort changes, which is what makes Tally treat a re-push as the
    // same voucher (duplicate-ignore today, ACTION="Alter" in a follow-up).
    const remoteIdFor = (r) => `pvs-stmt${r.statement_id || 0}-tx${r.id}`

    // One <TALLYMESSAGE> per voucher — required by Tally's import parser.
    const voucherMessages = includeVouchers
        ? rows
              .map((r) => {
                  if (!bankRowDirection(r)) throw new Error(`Select Debit or Credit for transaction ${r.id} before posting.`)
                  const isDebit = isDebitRow(r)
                  const postingAmounts = bankPostingAmounts(r.amount, isDebit)
                  const party = safeLedgerName((r.ledger || '').trim() || defParty)
                  const bank = safeLedgerName((r._bankLedger || '').trim() || defBank)
                  const narration = xmlEsc(r.narration || '')
                  const vch = r.tx_type || 'Payment'
                  const vchTally = tallyImportVoucherTypeName(vch)
                  const dateStr = parseTxDateToYYYYMMDD(r.tx_date)
                  const rid = remoteIdFor(r)

                  return `      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <VOUCHER VCHTYPE="${xmlEscAttr(vchTally)}" ACTION="Create" OBJVIEW="Accounting Voucher View" REMOTEID="${xmlEscAttr(rid)}">
          <DATE>${dateStr}</DATE>
          <EFFECTIVEDATE>${dateStr}</EFFECTIVEDATE>
          <NARRATION>${narration}</NARRATION>
          <VOUCHERTYPENAME>${xmlEsc(vchTally)}</VOUCHERTYPENAME>
          <PARTYLEDGERNAME>${xmlEsc(party)}</PARTYLEDGERNAME>
          <REMOTEID>${xmlEsc(rid)}</REMOTEID>
          <GUID>${xmlEsc(rid)}</GUID>
          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>${xmlEsc(party)}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>${postingAmounts.partyDebit}</ISDEEMEDPOSITIVE>
            <AMOUNT>${postingAmounts.party}</AMOUNT>
          </ALLLEDGERENTRIES.LIST>
          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>${xmlEsc(bank)}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>${postingAmounts.bankDebit}</ISDEEMEDPOSITIVE>
            <AMOUNT>${postingAmounts.bank}</AMOUNT>
          </ALLLEDGERENTRIES.LIST>
        </VOUCHER>
      </TALLYMESSAGE>`
              })
              .join('\n')
        : ''

    // Import session range: TallyHelp uses SVFROMDATE / SVTODATE in D-MMM-YYYY inside STATICVARIABLES.
    // Without this, HTTP import can fail with a bogus "Voucher date is missing" even when Alt+F2 looks wide enough.
    let minYmd = null
    let maxYmd = null
    const bump = (ymd) => {
        if (!ymd || !/^\d{8}$/.test(ymd)) return
        if (minYmd == null || ymd < minYmd) minYmd = ymd
        if (maxYmd == null || ymd > maxYmd) maxYmd = ymd
    }
    rows.forEach((r) => bump(parseTxDateToYYYYMMDD(r.tx_date)))
    if (opts.statementFrom) bump(parseTxDateToYYYYMMDD(opts.statementFrom))
    if (opts.statementTo) bump(parseTxDateToYYYYMMDD(opts.statementTo))
    const fromWord = minYmd ? yyyymmddToDMmmYYYY(minYmd) : ''
    const toWord = maxYmd ? yyyymmddToDMmmYYYY(maxYmd) : ''
    const svRange =
        includeSvRange && fromWord && toWord
            ? `        <SVFROMDATE>${fromWord}</SVFROMDATE>
        <SVTODATE>${toWord}</SVTODATE>`
            : ''
    const svcBlock = tallyCompany
        ? `        <SVCURRENTCOMPANY>${xmlEsc(tallyCompany)}</SVCURRENTCOMPANY>`
        : ''
    const staticInner = [svcBlock, svRange].filter(Boolean).join('\n')
    const descStatic = staticInner.trim()
        ? `    <DESC>
      <STATICVARIABLES>
${staticInner}
      </STATICVARIABLES>
    </DESC>`
        : '    <DESC></DESC>'

    // ── Optional ledger pre-creation ────────────────────────────────────────────
    // Tally rejects vouchers whose ledger doesn't exist. With autoCreate on, we
    // prepend a LEDGER master per unique safe-name with a sensible PARENT group.
    // Only names absent from the freshly fetched company ledgers may be created.
    const ledgerMasters = []
    if (autoCreate && includeMasters) {
        const seen = new Set((opts.existingLedgers || []).map(item => String(item.name || item).trim().toLowerCase()))
        const pushLedger = (name, parent) => {
            if (!name) return
            const key = name.toLowerCase()
            if (seen.has(key)) return
            seen.add(key)
            ledgerMasters.push(`      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <LEDGER NAME="${xmlEscAttr(name)}" ACTION="Create">
          <NAME>${xmlEsc(name)}</NAME>
          <PARENT>${xmlEsc(parent)}</PARENT>
        </LEDGER>
      </TALLYMESSAGE>`)
        }
        bankLedgers.forEach((n) => pushLedger(n, inferLedgerParentForMasters(n, bankParent, partyParent)))
        partyLedgers.forEach((n) => pushLedger(n, inferLedgerParentForMasters(n, bankParent, partyParent)))
    }
    const masterBlock = ledgerMasters.length ? ledgerMasters.join('\n') + '\n' : ''

    const dataBody = `${includeMasters ? masterBlock : ''}${includeVouchers ? voucherMessages : ''}`

    const xml = `<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Import</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>Vouchers</ID>
  </HEADER>
  <BODY>
${descStatic}
    <DATA>
${dataBody}
    </DATA>
  </BODY>
</ENVELOPE>`
    return { xml, badDateRows }
}


export function blankBankDetails(row) {
    const fields = []
    if (!String(row.narration ?? '').trim()) fields.push('narration')
    if (row.balance == null || String(row.balance).trim() === '') fields.push('running balance')
    return fields
}

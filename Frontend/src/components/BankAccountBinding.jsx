import { useEffect, useState } from 'react'
import PropTypes from 'prop-types'
import { bankAccountsApi } from '../api'

export default function BankAccountBinding({ statementId, companyId, revision, onChange, onReload }) {
    const [accounts, setAccounts] = useState([])
    const [current, setCurrent] = useState(null)
    const [selected, setSelected] = useState('')
    const [form, setForm] = useState({ label: '', account_identifier: '', currency: 'INR', tally_ledger: '' })
    const [message, setMessage] = useState('')
    const [busy, setBusy] = useState(false)
    useEffect(() => {
        let active = true
        Promise.all([bankAccountsApi.list(companyId), bankAccountsApi.current(statementId)]).then(([list, bound]) => {
            if (!active) return
            setAccounts(list.data); setCurrent(bound.data); setSelected(bound.data.id ? String(bound.data.id) : '')
            onChange(bound.data.id && bound.data.bank_account_revision === bound.data.revision ? bound.data : null)
        }).catch(e => { if (active) setMessage(e.message) })
        return () => { active = false }
    }, [statementId, companyId, revision, onChange])
    async function create(event) {
        event.preventDefault(); setBusy(true)
        try { const { data } = await bankAccountsApi.create(companyId, form); setAccounts(previous => [...previous, data]); setSelected(String(data.id)); setMessage('Account added. Confirm it for this statement.') }
        catch (e) { setMessage(e.message) }
        finally { setBusy(false) }
    }
    async function revise() {
        const account = accounts.find(item => String(item.id) === selected)
        if (!account) return
        const ledger = window.prompt('Exact Tally bank ledger for this account. All statements must reconfirm the revised mapping.', account.tally_ledger)
        if (!ledger?.trim() || ledger === account.tally_ledger) return
        setBusy(true)
        try { await bankAccountsApi.update(companyId, account.id, { ...account, tally_ledger: ledger }); await onReload(); setMessage('Mapping revised. Reconfirm before verification or posting.') }
        catch (e) { setMessage(e.message) }
        finally { setBusy(false) }
    }
    async function bind() {
        const account = accounts.find(item => String(item.id) === selected)
        if (!account) return
        setBusy(true)
        try { await bankAccountsApi.bind(statementId, { account_id: account.id, account_revision: account.revision, expected_revision: current.statement_revision }); await onReload(); setMessage('Account confirmed. Verify the entries before posting.') }
        catch (e) { setMessage(e.message) }
        finally { setBusy(false) }
    }
    return <section className="source-review"><h3>Statement bank account</h3><p>Confirm the account and INR currency against the source. Posting uses this account’s Tally bank ledger.</p>
        <select aria-label="Bank account" value={selected} onChange={e => setSelected(e.target.value)}><option value="">Choose an account</option>{accounts.map(a => <option key={a.id} value={a.id}>{a.label} — {a.account_identifier} → {a.tally_ledger}</option>)}</select>
        <button className="btn btn-secondary" disabled={busy || !selected} onClick={bind}>Confirm account and INR currency</button>
        <button type="button" disabled={busy || !selected} onClick={revise}>Revise ledger mapping</button>
        <details><summary>Add a bank account</summary><form onSubmit={create}>{[['label', 'Account label'], ['account_identifier', 'Full account identity or a unique label for a masked account'], ['tally_ledger', 'Exact Tally bank ledger']].map(([key, label]) => <label key={key}>{label}<input required maxLength={key === 'tally_ledger' ? 256 : 100} value={form[key]} onChange={e => setForm({ ...form, [key]: e.target.value })} /></label>)}<button className="btn btn-primary" disabled={busy}>Add INR account</button></form></details>
        <p role="status">{message}</p></section>
}
BankAccountBinding.propTypes = { statementId: PropTypes.oneOfType([PropTypes.string, PropTypes.number]).isRequired, companyId: PropTypes.number.isRequired, revision: PropTypes.number, onChange: PropTypes.func.isRequired, onReload: PropTypes.func.isRequired }

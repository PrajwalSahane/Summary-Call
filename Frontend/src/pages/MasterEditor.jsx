import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Database, Save, ArrowUpRight } from 'lucide-react'
import { companiesApi, tallyMastersApi } from '../api'
import { getTallyBridgeConfig, tallyImportXmlViaBridge } from '../tallyBridge'
import { useTally } from '../contexts'
import { EmptyState, Notice, PageHeader } from '../components/WorkspaceUI'
import './workspace.css'

const blank = {
    name: '',
    originalName: '',
    parent: '',
    gstin: '',
    state: '',
    openingBalance: '',
    billWise: false,
}
export default function MasterEditor() {
    const { activeCompany } = useTally()
    const [companies, setCompanies] = useState([])
    const [form, setForm] = useState({ company: activeCompany || '', type: 'LEDGER', action: 'Create', ...blank })
    const [masters, setMasters] = useState([])
    const [groups, setGroups] = useState([])
    const [busy, setBusy] = useState(false)
    const [loading, setLoading] = useState(true)
    const [loadingMasters, setLoadingMasters] = useState(false)
    const [error, setError] = useState('')
    const [success, setSuccess] = useState('')
    const [retry, setRetry] = useState(0)
    const set = (k, v) => {
        setSuccess('')
        setForm((f) => ({ ...f, [k]: v }))
    }
    const changeContext = (k, v) => {
        setError('')
        setSuccess('')
        setForm((f) => ({ ...f, ...blank, [k]: v }))
    }
    const loadCompanies = useCallback(async () => {
        setLoading(true)
        setError('')
        try {
            setCompanies((await companiesApi.list()).data)
        } catch (e) {
            setError(e.message)
        } finally {
            setLoading(false)
        }
    }, [])
    useEffect(() => {
        loadCompanies()
    }, [loadCompanies])
    const { company: masterCompany, type: masterType } = form
    useEffect(() => {
        let active = true
        setMasters([])
        setGroups([])
        setLoadingMasters(Boolean(masterCompany))
        if (masterCompany) {
            const company = masterCompany
            const load = async () => {
                try {
                    const [m, g] = await Promise.all([
                        tallyMastersApi.listLedgers(company),
                        tallyMastersApi.listGroups(company),
                    ])
                    if (active) {
                        setMasters(m.data.items || [])
                        setGroups(g.data.items || [])
                    }
                } catch (e) {
                    if (active) setError(e.message)
                } finally {
                    if (active) setLoadingMasters(false)
                }
            }
            load()
        }
        return () => {
            active = false
        }
    }, [masterCompany, masterType, retry])
    function chooseExisting(name) {
        const row = masters.find((m) => m.name === name)
        const meta = row?.metadata || {}
        setSuccess('')
        setForm((f) => ({
            ...f,
            ...blank,
            originalName: name,
            name,
            parent: row?.parent || '',
            gstin: meta.gstin || '',
            state: meta.state || meta.state_name || '',
            billWise: ['yes', 'true', '1'].includes(String(meta.is_billwise_on).toLowerCase()),
        }))
    }
    async function submit(e) {
        e.preventDefault()
        setBusy(true)
        setError('')
        setSuccess('')
        try {
            const { data } = await tallyMastersApi.masterXml({
                company: form.company, name: form.name, action: form.action, original_name: form.originalName,
                parent: form.parent, gstin: form.gstin, state: form.state,
                opening_balance: form.openingBalance === '' || form.openingBalance == null ? null : String(form.openingBalance),
                bill_wise: Boolean(form.billWise),
            })
            const xml = data.xml
            const result = await tallyImportXmlViaBridge(xml, getTallyBridgeConfig(), {
                importKind: 'masters',
            })
            if (!result.ok) throw new Error(result.message)
            setSuccess(`Tally accepted ${form.name}. Pull masters in Tally workspace to refresh your lists.`)
            setForm((f) => ({ ...f, ...blank }))
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }
    const boundCompanies = companies.filter((c) => c.tally_company_name)
    return (
        <div className="accounting-workspace master-editor-workspace">
            <PageHeader eyebrow="MASTER MANAGEMENT"
                title="Set up Tally accounts"
                description="Create or update the ledgers used to post bank transactions to Tally."
            >
                <Link className="btn btn-ghost" to="/tally">
                    <Database size={15} />
                    Browse Tally masters
                </Link>
            </PageHeader>
            {error && (
                <Notice tone="error">
                    {error}
                    <button
                        className="text-link"
                        disabled={loading || loadingMasters}
                        onClick={() => {
                            if (!companies.length) loadCompanies()
                            else {
                                setError('')
                                setRetry((n) => n + 1)
                            }
                        }}
                    >
                        Retry loading lists
                    </button>
                </Notice>
            )}
            {success && (
                <Notice tone="success">
                    {success}
                    <Link className="text-link" to="/tally">
                        Open Tally workspace
                    </Link>
                </Notice>
            )}
            <div className="master-layout">
                <form className="master-form-card" onSubmit={submit}>
                    <fieldset disabled={busy}>
                        <legend className="sr-only">Tally master details</legend>
                        <div className="form-section-heading">
                            <span className="section-number">01</span>
                            <div>
                                <h3>Destination and action</h3>
                                <p>Choose the company and the kind of master you need.</p>
                            </div>
                        </div>
                        <div className="workspace-fields">
                            <label>
                                Company
                                <select
                                    required
                                    disabled={loading}
                                    value={form.company}
                                    onChange={(e) => changeContext('company', e.target.value)}
                                >
                                    <option value="">
                                        {loading ? 'Loading companies…' : 'Choose bound company'}
                                    </option>
                                    {boundCompanies.map((c) => (
                                        <option key={c.id} value={c.tally_company_name}>
                                            {c.name}
                                        </option>
                                    ))}
                                </select>
                            </label>
                            <label>
                                Master type
                                <select
                                    value={form.type}
                                    onChange={(e) => changeContext('type', e.target.value)}
                                >
                                    <option value="LEDGER">Ledger</option>
                                </select>
                            </label>
                            <label>
                                Action
                                <select
                                    value={form.action}
                                    onChange={(e) => changeContext('action', e.target.value)}
                                >
                                    <option value="Create">Create new</option>
                                    <option value="Alter">Edit existing</option>
                                </select>
                            </label>
                        </div>
                        {!loading && !boundCompanies.length && (
                            <EmptyState
                                title="Connect a company first"
                                description="Bind your company to Tally before creating masters."
                            >
                                <Link className="btn btn-ghost" to="/tally">
                                    Set up company
                                </Link>
                            </EmptyState>
                        )}
                        {form.company && (
                            <>
                                <div className="form-section-heading">
                                    <span className="section-number">02</span>
                                    <div>
                                        <h3>Master details</h3>
                                        <p>
                                            {loadingMasters
                                                ? 'Loading your current Tally lists…'
                                                : form.type === 'UNIT'
                                                  ? 'Use the unit name as it should appear in Tally.'
                                                  : 'Use current groups and ledgers for consistent books.'}
                                        </p>
                                    </div>
                                </div>
                                <div className="workspace-fields">
                                    {form.action === 'Alter' && (
                                        <label>
                                            Existing master
                                            <select
                                                required
                                                disabled={loadingMasters}
                                                value={form.originalName}
                                                onChange={(e) => chooseExisting(e.target.value)}
                                            >
                                                <option value="">Choose existing master</option>
                                                {masters.map((m) => (
                                                    <option key={m.name}>{m.name}</option>
                                                ))}
                                            </select>
                                        </label>
                                    )}
                                    <label>
                                        Name
                                        <input
                                            required
                                            value={form.name}
                                            onChange={(e) => set('name', e.target.value)}
                                            placeholder={
                                                'Enter ledger name'
                                            }
                                        />
                                    </label>
                                    {form.type !== 'UNIT' && (
                                        <label>
                                            Parent group
                                            <input
                                                list="master-groups"
                                                value={form.parent}
                                                onChange={(e) => set('parent', e.target.value)}
                                                placeholder="Choose or enter a group"
                                            />
                                        </label>
                                    )}
                                    {form.type === 'LEDGER' && (
                                        <>
                                            <label>
                                                GSTIN (optional)
                                                <input
                                                    maxLength={15}
                                                    value={form.gstin}
                                                    onChange={(e) =>
                                                        set('gstin', e.target.value.toUpperCase())
                                                    }
                                                    placeholder="15-character GSTIN"
                                                />
                                            </label>
                                            <label>
                                                State (optional)
                                                <input value={form.state} onChange={(e) => set('state', e.target.value)} placeholder="e.g. Maharashtra" />
                                            </label>
                                            <label>
                                                Opening balance
                                                <input
                                                    type="number"
                                                    step="0.01"
                                                    value={form.openingBalance}
                                                    onChange={(e) => set('openingBalance', e.target.value)}
                                                    placeholder="Optional"
                                                />
                                                <small className="muted">Use Tally’s signed value. Leave blank to keep unchanged.</small>
                                            </label>
                                        </>
                                    )}
                                </div>
                                {form.type === 'LEDGER' && (
                                    <label className="checkbox-label">
                                        <input
                                            type="checkbox"
                                            checked={form.billWise}
                                            onChange={(e) => set('billWise', e.target.checked)}
                                        />
                                        <span>
                                            Enable bill-wise accounting
                                            <small>
                                                Track receivables and payables against individual bills.
                                            </small>
                                        </span>
                                    </label>
                                )}
                                {form.action === 'Alter' && !loadingMasters && !masters.length && (
                                    <Notice>
                                        No masters are available yet. Pull the latest lists in Tally
                                        workspace.
                                    </Notice>
                                )}
                                <datalist id="master-groups">
                                    {groups.map((g) => (
                                        <option key={g.name} value={g.name} />
                                    ))}
                                </datalist>
                                <div className="master-submit">
                                    <span className="workspace-help">
                                        Changes will be sent to <strong>{form.company}</strong>.
                                    </span>
                                    <button
                                        className="btn btn-primary"
                                        disabled={
                                            busy ||
                                            loadingMasters ||
                                            (form.action === 'Alter' && !form.originalName)
                                        }
                                    >
                                        <Save size={15} />
                                        {busy
                                            ? 'Sending to Tally…'
                                            : form.action === 'Alter'
                                              ? 'Save changes in Tally'
                                              : 'Create master in Tally'}
                                    </button>
                                </div>
                            </>
                        )}
                    </fieldset>
                </form>
                <aside className="master-aside">
                    <h3>Keep your books in sync</h3>
                    <ol>
                        <li>Connect the bridge and open the destination company in Tally.</li>
                        <li>Pull current masters before editing an existing record.</li>
                        <li>Refresh the lists after saving so your next bank posting uses the latest names.</li>
                    </ol>
                    <Link className="text-link" to="/settings">
                        Connection settings
                        <ArrowUpRight size={14} />
                    </Link>
                </aside>
            </div>
        </div>
    )
}

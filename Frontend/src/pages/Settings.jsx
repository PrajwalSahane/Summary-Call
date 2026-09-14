import { Link, useSearchParams } from 'react-router-dom'
import { Notice, PageHeader } from '../components/WorkspaceUI'
import { useState, useEffect } from 'react'
import {
    Building2,
    Copy,
    Check,
    Trash2,
    Pencil,
    UserRound,
    ShieldCheck,
    PlugZap,
    BookOpen,
    Sun,
    Moon,
} from 'lucide-react'
import TallyBridgeSettingsPanel from '../TallyBridgeSettingsPanel'
import { useTheme, useToast } from '../contexts'
import { companiesApi, entityLedgerApi, profileApi } from '../api'
import '../styles/settings-mapping.css'

const TABS = [
    { id: 'profile', icon: UserRound, label: 'Profile' },
    { id: 'security', icon: ShieldCheck, label: 'Security' },
    { id: 'firm', icon: Building2, label: 'Firm & invitations' },
    { id: 'bridge', icon: PlugZap, label: 'Tally connection' },
    { id: 'ledger', icon: BookOpen, label: 'Ledger mapping' },
]

function LedgerMemoryTab() {
    const toast = useToast()
    const [companies, setCompanies] = useState([])
    const [companyId, setCompanyId] = useState('')
    const [mappings, setMappings] = useState([])
    const [loadingCompanies, setLoadingCompanies] = useState(true)
    const [loading, setLoading] = useState(false)
    const [busy, setBusy] = useState(false)
    const [editRow, setEditRow] = useState(null)
    const [editLedger, setEditLedger] = useState('')
    const [entity, setEntity] = useState('')
    const [ledger, setLedger] = useState('')
    const [error, setError] = useState('')
    const [companyError, setCompanyError] = useState('')
    const [companyRetry, setCompanyRetry] = useState(0)
    const [revision, setRevision] = useState(0)

    useEffect(() => {
        let active = true
        setLoadingCompanies(true)
        setCompanyError('')
        companiesApi
            .list()
            .then((r) => {
                if (!active) return
                setCompanies(r.data || [])
                if (r.data?.length) setCompanyId((current) => current || String(r.data[0].id))
            })
            .catch((e) => {
                if (active) setCompanyError(e.message || 'Could not load companies.')
            })
            .finally(() => {
                if (active) setLoadingCompanies(false)
            })
        return () => {
            active = false
        }
    }, [companyRetry])

    useEffect(() => {
        let active = true
        setMappings([])
        setEditRow(null)
        setEditLedger('')
        setError('')
        setLoading(Boolean(companyId))
        if (!companyId) return
        entityLedgerApi
            .list(companyId)
            .then((r) => {
                if (active) setMappings(r.data || [])
            })
            .catch((e) => {
                if (active) setError(e.message || 'Could not load ledger mappings.')
            })
            .finally(() => {
                if (active) setLoading(false)
            })
        return () => {
            active = false
        }
    }, [companyId, revision])

    async function saveMapping(event) {
        event.preventDefault()
        if (busy || loading || !companyId || !entity.trim() || !ledger.trim()) return
        const name = entity.trim()
        if (mappings.some((mapping) => mapping.entity_name.toLowerCase() === name.toLowerCase())) {
            setError('A mapping for this name already exists. Edit its ledger in the table below.')
            return
        }
        setBusy(true)
        setError('')
        try {
            await entityLedgerApi.save({
                company_id: Number(companyId),
                entity_name: name,
                ledger_name: ledger.trim(),
            })
            setEntity('')
            setLedger('')
            setRevision((current) => current + 1)
            toast('Ledger mapping added.', 'success')
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }

    async function saveEdit(entityName) {
        if (busy || !editLedger.trim()) return
        setBusy(true)
        setError('')
        try {
            await entityLedgerApi.update({
                company_id: Number(companyId),
                entity_name: entityName,
                ledger_name: editLedger.trim(),
            })
            setMappings((current) =>
                current.map((mapping) =>
                    mapping.entity_name === entityName
                        ? { ...mapping, ledger_name: editLedger.trim() }
                        : mapping,
                ),
            )
            setEditRow(null)
            toast('Ledger mapping updated.', 'success')
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }

    async function removeMapping(entityName) {
        if (busy || !confirm(`Delete the ledger mapping for "${entityName}"?`)) return
        setBusy(true)
        setError('')
        try {
            await entityLedgerApi.delete(companyId, entityName)
            setMappings((current) => current.filter((mapping) => mapping.entity_name !== entityName))
            toast('Ledger mapping deleted.', 'success')
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }

    return (
        <div className="ledger-mapping-settings">
            <p className="workspace-help">
                Save a party or narration name and its Tally ledger. GodValley suggests the ledger when the
                same name appears in future imports.
            </p>
            <label className="ledger-mapping-company">
                Company
                <select
                    className="form-control"
                    disabled={busy || loadingCompanies}
                    value={companyId}
                    onChange={(e) => {
                        setCompanyId(e.target.value)
                        setEntity('')
                        setLedger('')
                    }}
                >
                    {!companies.length && (
                        <option value="">
                            {loadingCompanies ? 'Loading companies…' : 'No companies available'}
                        </option>
                    )}
                    {companies.map((company) => (
                        <option key={company.id} value={company.id}>
                            {company.name}
                        </option>
                    ))}
                </select>
            </label>
            {companyError && (
                <Notice tone="error">
                    {companyError}
                    <button
                        className="text-link"
                        disabled={loadingCompanies || busy}
                        onClick={() => setCompanyRetry((current) => current + 1)}
                    >
                        Retry companies
                    </button>
                </Notice>
            )}
            {!loadingCompanies && !companyError && !companies.length && (
                <Notice>
                    Add a company before saving ledger mappings.
                    <Link className="text-link" to="/tally/company">
                        Set up a company
                    </Link>
                </Notice>
            )}
            {companyId && (
                <form className="ledger-mapping-form" onSubmit={saveMapping} aria-label="Add ledger mapping">
                    <label>
                        Party or narration name
                        <input
                            className="form-control"
                            required
                            maxLength={255}
                            disabled={busy || loading}
                            value={entity}
                            onChange={(event) => setEntity(event.target.value)}
                            placeholder="e.g. Evergreen Supplies"
                        />
                    </label>
                    <label>
                        Tally ledger
                        <input
                            className="form-control"
                            required
                            maxLength={255}
                            disabled={busy || loading}
                            value={ledger}
                            onChange={(event) => setLedger(event.target.value)}
                            placeholder="Exact ledger name in Tally"
                        />
                    </label>
                    <button
                        className="btn btn-primary"
                        disabled={busy || loading || !entity.trim() || !ledger.trim()}
                    >
                        Add mapping
                    </button>
                </form>
            )}
            {error && (
                <Notice tone="error">
                    {error}
                    <button
                        className="text-link"
                        disabled={loading || busy}
                        onClick={() => setRevision((current) => current + 1)}
                    >
                        Refresh mappings
                    </button>
                </Notice>
            )}
            {loading ? (
                <div className="ledger-mapping-empty" role="status">
                    Loading ledger mappings…
                </div>
            ) : companyId && !mappings.length ? (
                <div className="ledger-mapping-empty">
                    No saved mappings. Add a party or narration name above to create the first suggestion.
                </div>
            ) : (
                mappings.length > 0 && (
                    <div className="table-wrap">
                        <table className="table-flat ledger-mapping-table">
                            <thead>
                                <tr>
                                    {[
                                        'Party / narration',
                                        'Tally ledger',
                                        'Matches',
                                        'Last used',
                                        'Actions',
                                    ].map((heading) => (
                                        <th key={heading} scope="col">
                                            {heading}
                                        </th>
                                    ))}
                                </tr>
                            </thead>
                            <tbody>
                                {mappings.map((mapping) => (
                                    <tr key={mapping.entity_name}>
                                        <td>{mapping.entity_name}</td>
                                        <td>
                                            {editRow === mapping.entity_name ? (
                                                <input
                                                    className="form-control"
                                                    aria-label={`Ledger for ${mapping.entity_name}`}
                                                    maxLength={255}
                                                    disabled={busy}
                                                    value={editLedger}
                                                    onChange={(event) => setEditLedger(event.target.value)}
                                                />
                                            ) : (
                                                mapping.ledger_name
                                            )}
                                        </td>
                                        <td className="ledger-mapping-count">{mapping.match_count ?? 1}</td>
                                        <td>
                                            {mapping.last_used
                                                ? new Date(mapping.last_used).toLocaleDateString('en-IN')
                                                : '—'}
                                        </td>
                                        <td>
                                            <div className="ledger-mapping-actions">
                                                {editRow === mapping.entity_name ? (
                                                    <>
                                                        <button
                                                            className="btn btn-primary btn-sm"
                                                            disabled={busy || !editLedger.trim()}
                                                            onClick={() => saveEdit(mapping.entity_name)}
                                                        >
                                                            Save
                                                        </button>
                                                        <button
                                                            className="btn btn-ghost btn-sm"
                                                            disabled={busy}
                                                            onClick={() => setEditRow(null)}
                                                        >
                                                            Cancel
                                                        </button>
                                                    </>
                                                ) : (
                                                    <>
                                                        <button
                                                            className="icon-button"
                                                            aria-label={`Edit mapping for ${mapping.entity_name}`}
                                                            disabled={busy}
                                                            onClick={() => {
                                                                setEditRow(mapping.entity_name)
                                                                setEditLedger(mapping.ledger_name)
                                                            }}
                                                        >
                                                            <Pencil size={16} />
                                                        </button>
                                                        <button
                                                            className="icon-button"
                                                            aria-label={`Delete mapping for ${mapping.entity_name}`}
                                                            disabled={busy}
                                                            onClick={() => removeMapping(mapping.entity_name)}
                                                        >
                                                            <Trash2 size={16} />
                                                        </button>
                                                    </>
                                                )}
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                )
            )}
        </div>
    )
}

function FirmTab() {
    const toast = useToast()
    const [copied, setCopied] = useState(false)
    const user = (() => {
        try {
            return JSON.parse(localStorage.getItem('pvs_user'))
        } catch {
            return null
        }
    })()

    async function copy() {
        if (!user?.invite_code) return
        try {
            await navigator.clipboard.writeText(user.invite_code)
            setCopied(true)
            setTimeout(() => setCopied(false), 2000)
        } catch {
            toast('Could not copy the invite code. Select the code and copy it manually.', 'error')
        }
    }

    return (
        <div style={{ maxWidth: 480 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 20 }}>
                <Building2 size={20} color="var(--indigo)" />
                <div>
                    <div
                        style={{
                            fontSize: 'var(--text-sm)',
                            color: 'var(--text-3)',
                            fontWeight: 700,
                            textTransform: 'uppercase',
                        }}
                    >
                        Firm name
                    </div>
                    <div style={{ fontWeight: 800, fontSize: 'var(--text-base)' }}>
                        {user?.firm_name || 'Unnamed firm'}
                    </div>
                </div>
            </div>
            {user?.invite_code && (
                <div>
                    <div
                        style={{
                            fontSize: 'var(--text-sm)',
                            color: 'var(--text-3)',
                            fontWeight: 700,
                            textTransform: 'uppercase',
                            marginBottom: 6,
                        }}
                    >
                        Invite code
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                        <span
                            style={{
                                fontSize: 22,
                                fontWeight: 900,
                                letterSpacing: 4,
                                fontFamily: 'monospace',
                                color: 'var(--indigo)',
                            }}
                        >
                            {user.invite_code}
                        </span>
                        <button onClick={copy} className="btn btn-ghost btn-xs">
                            {copied ? <Check size={13} /> : <Copy size={13} />}
                            {copied ? 'Copied' : 'Copy'}
                        </button>
                    </div>
                    <p style={{ fontSize: 'var(--text-md)', color: 'var(--text-3)', marginTop: 8 }}>
                        Share with staff so they can join your firm during registration.
                    </p>
                </div>
            )}
        </div>
    )
}

function ProfileTab() {
    const toast = useToast()
    const stored = (() => {
        try {
            return JSON.parse(localStorage.getItem('pvs_user'))
        } catch {
            return null
        }
    })()
    const [firstName, setFirstName] = useState(stored?.first_name || stored?.name?.split(' ')[0] || '')
    const [lastName, setLastName] = useState(
        stored?.last_name || stored?.name?.split(' ').slice(1).join(' ') || '',
    )
    const [saving, setSaving] = useState(false)

    async function save() {
        if (saving) return
        if (!firstName.trim()) {
            toast('First name is required', 'error')
            return
        }
        setSaving(true)
        try {
            const payload = { first_name: firstName, last_name: lastName }
            const r = await profileApi.update(payload)
            const next = {
                ...stored,
                ...r.data,
                name: `${firstName.trim()} ${lastName.trim()}`.trim(),
                first_name: firstName.trim(),
                last_name: lastName.trim(),
            }
            localStorage.setItem('pvs_user', JSON.stringify(next))
            toast('Profile updated', 'success')
        } catch (e) {
            toast(e.message, 'error')
        } finally {
            setSaving(false)
        }
    }

    return (
        <div className="profile-fields">
            <div className="form-group profile-field-full">
                <label className="form-label" htmlFor="profile-email">
                    Email
                </label>
                <input id="profile-email" className="form-control" value={stored?.email || ''} disabled />
            </div>
            <div className="form-group">
                <label className="form-label" htmlFor="profile-first">
                    First name
                </label>
                <input
                    id="profile-first"
                    className="form-control"
                    value={firstName}
                    onChange={(e) => setFirstName(e.target.value)}
                />
            </div>
            <div className="form-group">
                <label className="form-label" htmlFor="profile-last">
                    Last name
                </label>
                <input
                    id="profile-last"
                    className="form-control"
                    value={lastName}
                    onChange={(e) => setLastName(e.target.value)}
                />
            </div>
            <button className="btn btn-primary" onClick={save} disabled={saving}>
                {saving ? 'Saving…' : 'Save profile'}
            </button>
        </div>
    )
}

function SecurityTab() {
    const [currentPassword, setCurrentPassword] = useState('')
    const [password, setPassword] = useState('')
    const [confirmation, setConfirmation] = useState('')
    const [busy, setBusy] = useState(false)
    const [error, setError] = useState('')
    const [done, setDone] = useState(false)
    async function changePassword(event) {
        event.preventDefault()
        if (busy) return
        setError('')
        setDone(false)
        if (password !== confirmation) {
            setError('The new passwords do not match.')
            return
        }
        setBusy(true)
        try {
            const { data } = await profileApi.update({ password, current_password: currentPassword })
            if (data.token) localStorage.setItem('pvs_token', data.token)
            if (data.refresh_token) localStorage.setItem('pvs_refresh_token', data.refresh_token)
            setPassword('')
            setCurrentPassword('')
            setConfirmation('')
            setDone(true)
        } catch (e) {
            setError(e.message)
        } finally {
            setBusy(false)
        }
    }
    return (
        <form onSubmit={changePassword} className="security-form">
            <p className="workspace-help">
                Use a unique password with 12–128 characters. Changing it signs out your other sessions.
                Google-only accounts continue to use Google sign-in.
            </p>
            {error && <Notice tone="error">{error}</Notice>}
            {done && <Notice tone="success">Password updated. Other sessions have been signed out.</Notice>}
            <div className="profile-fields">
                <label className="form-group profile-field-full">
                    Current password
                    <input
                        className="form-control"
                        type="password"
                        autoComplete="current-password"
                        required
                        maxLength={1024}
                        value={currentPassword}
                        onChange={(e) => setCurrentPassword(e.target.value)}
                    />
                </label>
                <label className="form-group">
                    New password
                    <input
                        className="form-control"
                        type="password"
                        autoComplete="new-password"
                        required
                        minLength={12}
                        maxLength={128}
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                    />
                </label>
                <label className="form-group">
                    Confirm new password
                    <input
                        className="form-control"
                        type="password"
                        autoComplete="new-password"
                        required
                        minLength={12}
                        maxLength={128}
                        value={confirmation}
                        onChange={(e) => setConfirmation(e.target.value)}
                    />
                </label>
                <button className="btn btn-primary" disabled={busy}>
                    {busy ? 'Updating…' : 'Update password'}
                </button>
            </div>
        </form>
    )
}

export default function Settings() {
    const [params] = useSearchParams()
    const { theme, toggle } = useTheme()
    const tab = TABS.some((t) => t.id === params.get('tab')) ? params.get('tab') : 'profile'
    return (
        <div className="settings-workspace">
            <PageHeader
                eyebrow="WORKSPACE PREFERENCES"
                title="Settings"
                description="Manage your profile, firm and Tally connection."
            />
            <nav className="workspace-tabs" aria-label="Settings sections">
                {TABS.map((item) => (
                    <Link
                        key={item.id}
                        to={`/settings?tab=${item.id}`}
                        aria-current={tab === item.id ? 'page' : undefined}
                    >
                        <item.icon size={16} aria-hidden="true" />
                        {item.label}
                    </Link>
                ))}
            </nav>
            <div className="settings-columns">
                <section>
                    {tab === 'bridge' ? (
                        <TallyBridgeSettingsPanel mode="page" />
                    ) : (
                        <div className="card card-pad">
                            <h2 className="settings-panel-title">{TABS.find((t) => t.id === tab).label}</h2>
                            {tab === 'firm' && <FirmTab />}
                            {tab === 'ledger' && <LedgerMemoryTab />}
                            {tab === 'profile' && <ProfileTab />}
                            {tab === 'security' && <SecurityTab />}
                        </div>
                    )}
                </section>
                <aside className="settings-aside">
                    <div className="card card-pad">
                        <h2>Appearance</h2>
                        <p>Choose your preferred workspace theme.</p>
                        <button className="btn btn-ghost" onClick={toggle}>
                            {theme === 'dark' ? (
                                <Sun size={16} aria-hidden="true" />
                            ) : (
                                <Moon size={16} aria-hidden="true" />
                            )}
                            {theme === 'dark' ? 'Light theme' : 'Dark theme'}
                        </button>
                    </div>
                    <div className="card card-pad">
                        <h2>Workspace tools</h2>
                        <Link to="/tally/manage">Manage Tally masters</Link>
                        <Link to="/billing">Billing & usage</Link>
                    </div>
                </aside>
            </div>
        </div>
    )
}

import { useState, useEffect, useCallback } from 'react'
import { Link } from 'react-router-dom'
import { RefreshCw, Trash2, Users } from 'lucide-react'
import { useToast } from '../contexts'
import { usersApi, billingApi } from '../api'
import { EmptyState, Modal, Notice, PageHeader } from '../components/WorkspaceUI'
import { fmtDate } from '../utils'
import './workspace.css'

export default function UserManagement() {
    const toast = useToast()
    const [users, setUsers] = useState([])
    const [loading, setLoading] = useState(true)
    const [confirm, setConfirm] = useState(null)
    const [seatInfo, setSeatInfo] = useState(null)
    const [busy, setBusy] = useState(null)
    const [error, setError] = useState('')
    const me = (() => {
        try {
            return JSON.parse(localStorage.getItem('pvs_user'))
        } catch {
            return null
        }
    })()
    const load = useCallback(async () => {
        setLoading(true)
        setError('')
        try {
            const [usersRes, statusRes] = await Promise.all([usersApi.list(), billingApi.status()])
            setUsers(usersRes.data)
            setSeatInfo(statusRes.data)
        } catch (e) {
            setError(e.message || 'Could not load your team.')
        } finally {
            setLoading(false)
        }
    }, [])
    useEffect(() => {
        load()
    }, [load])
    async function update(user, patch) {
        if (user.id === me?.id || busy !== null) return
        setBusy(user.id)
        setError('')
        try {
            await usersApi.update(user.id, patch)
            setUsers((current) => current.map((u) => (u.id === user.id ? { ...u, ...patch } : u)))
            toast('Team member updated', 'success')
        } catch (e) {
            setError(e.message || 'Could not update this team member.')
        } finally {
            setBusy(null)
        }
    }
    async function deleteUser() {
        if (!confirm || busy !== null) return
        setBusy(confirm.id)
        setError('')
        try {
            await usersApi.remove(confirm.id)
            setUsers((current) => current.filter((u) => u.id !== confirm.id))
            toast('Team member removed', 'success')
            setConfirm(null)
        } catch (e) {
            setError(e.message || 'Could not remove this team member.')
        } finally {
            setBusy(null)
        }
    }
    const maxUsers = seatInfo?.max_users ?? seatInfo?.limits?.max_users ?? seatInfo?.limits?.users_max ?? null
    const usersUsed = users.length
    const seatsFull = typeof maxUsers === 'number' && maxUsers >= 0 && usersUsed >= maxUsers
    return (
        <div className="accounting-workspace team-workspace">
            <PageHeader eyebrow="TEAM & ACCESS"
                title="Team members"
                description="Manage access to your firm’s accounting workspace."
            >
                <button className="btn btn-ghost" onClick={load} disabled={loading || busy !== null}>
                    <RefreshCw size={15} className={loading ? 'spin' : ''} />
                    Refresh
                </button>
                <Link className="btn btn-primary" to="/settings?tab=firm">
                    <Users size={15} />
                    Invite your team
                </Link>
            </PageHeader>
            {error && !confirm && (
                <Notice tone="error">
                    {error}
                    <button className="text-link" disabled={loading || busy !== null} onClick={load}>
                        Try again
                    </button>
                </Notice>
            )}
            <div className="document-metrics">
                {[
                    {
                        label: 'Team members',
                        value: users.length,
                        detail:
                            maxUsers != null && maxUsers >= 0
                                ? `${usersUsed} of ${maxUsers} seats used`
                                : 'Members in your firm',
                    },
                    {
                        label: 'Active members',
                        value: users.filter((u) => u.is_active !== 0).length,
                        detail: 'Can access this workspace',
                    },
                    {
                        label: 'Workspace admins',
                        value: users.filter((u) => u.role === 'admin').length,
                        detail: 'Manage team access and billing',
                    },
                ].map(({ label, value, detail }) => (
                    <div className="metric-card" key={label}>
                        <p className="metric-label">{label}</p>
                        <strong>{loading || error ? '—' : value}</strong>
                        <small>{detail}</small>
                    </div>
                ))}
            </div>
            <section className="document-library" aria-label="Team directory">
                <div className="filter-panel-heading">
                    <span>
                        <Users size={16} />
                        Your team
                    </span>
                </div>
                {loading ? (
                    <EmptyState loading title="Loading your team" />
                ) : !users.length ? (
                    <EmptyState
                        title={error ? 'Team details are unavailable' : 'No team members to display'}
                        description={
                            error
                                ? 'Try again when your connection is restored.'
                                : 'Use your firm’s invite code to bring colleagues into the workspace.'
                        }
                    />
                ) : (
                    <div className="workspace-table">
                        <table>
                            <thead>
                                <tr>
                                    {['Member', 'Role', 'Access', 'Joined', 'Actions'].map((h) => (
                                        <th key={h} scope="col">
                                            {h}
                                        </th>
                                    ))}
                                </tr>
                            </thead>
                            <tbody>
                                {users.map((user) => {
                                    const isMe = user.id === me?.id
                                    const name =
                                        [user.first_name, user.last_name].filter(Boolean).join(' ') ||
                                        user.email
                                    return (
                                        <tr key={user.id}>
                                            <td>
                                                <div className="team-identity">
                                                    <span className="user-avatar" aria-hidden="true">
                                                        {[user.first_name?.[0], user.last_name?.[0]]
                                                            .filter(Boolean)
                                                            .join('')
                                                            .toUpperCase() || '?'}
                                                    </span>
                                                    <span>
                                                        <strong>
                                                            {name}
                                                            {isMe && <span className="team-you">You</span>}
                                                        </strong>
                                                        <small>{user.email}</small>
                                                    </span>
                                                </div>
                                            </td>
                                            <td>
                                                <select
                                                    aria-label={`Role for ${name}`}
                                                    value={user.role}
                                                    disabled={isMe || busy !== null}
                                                    onChange={(e) => update(user, { role: e.target.value })}
                                                >
                                                    <option value="admin">Admin</option>
                                                    <option value="tax_professional">Staff</option>
                                                </select>
                                            </td>
                                            <td>
                                                <button
                                                    className={`status-pill access-toggle status-pill--${user.is_active !== 0 ? 'success' : 'danger'}`}
                                                    disabled={isMe || busy !== null}
                                                    aria-label={`${user.is_active !== 0 ? 'Suspend' : 'Activate'} ${name}`}
                                                    onClick={() =>
                                                        update(user, {
                                                            is_active: user.is_active !== 0 ? 0 : 1,
                                                        })
                                                    }
                                                >
                                                    {busy === user.id
                                                        ? 'Updating…'
                                                        : user.is_active !== 0
                                                          ? 'Active'
                                                          : 'Suspended'}
                                                </button>
                                            </td>
                                            <td className="nowrap">{fmtDate(user.created_at)}</td>
                                            <td>
                                                {!isMe && (
                                                    <button
                                                        className="icon-button"
                                                        disabled={busy !== null}
                                                        aria-label={`Remove ${name}`}
                                                        onClick={() => {
                                                            setError('')
                                                            setConfirm(user)
                                                        }}
                                                    >
                                                        <Trash2 size={16} />
                                                    </button>
                                                )}
                                            </td>
                                        </tr>
                                    )
                                })}
                            </tbody>
                        </table>
                    </div>
                )}
            </section>
            <Notice>
                {seatsFull ? (
                    <>
                        <strong>All seats are in use.</strong> Upgrade your plan or remove a member before
                        inviting someone new.{' '}
                        <Link className="text-link" to="/billing">
                            View plans
                        </Link>
                    </>
                ) : (
                    <>
                        New members can join using your firm’s invite code and will start as Staff. Suspend
                        access to keep their account and history. Your firm must retain at least one admin.
                    </>
                )}
            </Notice>
            {confirm && (
                <Modal
                    label="Remove team member"
                    busy={busy !== null}
                    onClose={() => setConfirm(null)}
                    className="confirmation-modal"
                >
                    <header className="dialog-header">
                        <h2>Remove {confirm.first_name}?</h2>
                    </header>
                    <div className="dialog-body">
                        <p className="workspace-help">
                            This permanently removes their account from your firm. Their uploaded statements
                            and transactions will remain.
                        </p>
                        {error && <Notice tone="error">{error}</Notice>}
                    </div>
                    <footer className="dialog-footer">
                        <button
                            className="btn btn-ghost"
                            disabled={busy !== null}
                            onClick={() => setConfirm(null)}
                        >
                            Keep member
                        </button>
                        <button className="btn btn-danger" disabled={busy !== null} onClick={deleteUser}>
                            <Trash2 size={15} />
                            {busy !== null ? 'Removing…' : 'Remove member'}
                        </button>
                    </footer>
                </Modal>
            )}
        </div>
    )
}

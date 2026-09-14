import { useState, useEffect, useCallback } from 'react'
import { Link } from 'react-router-dom'
import {
    FileText,
    ArrowUpRight,
    ArrowRight,
    RefreshCw,
    UploadCloud,
    Clock3,
    CheckCircle2,
    Layers,
    PlugZap,
    Landmark,
    ShieldCheck,
} from 'lucide-react'
import { dashboardApi } from '../api'
import { useTally } from '../contexts'
import { fmtDate } from '../utils'
import { EmptyState, Notice, PageHeader, StatusBadge } from '../components/WorkspaceUI'

const count = (value) =>
    Number.isFinite(Number(value)) && value != null ? Number(value).toLocaleString('en-IN') : '—'

export default function Dashboard() {
    const [stats, setStats] = useState(null)
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState('')
    const { bridgeHealth, tallyPing, activeCompany } = useTally()
    const connected = bridgeHealth.ok && tallyPing.ok
    const load = useCallback(async () => {
        setLoading(true)
        setError('')
        try {
            setStats((await dashboardApi.stats()).data)
        } catch (e) {
            setError(e.message)
        } finally {
            setLoading(false)
        }
    }, [])
    useEffect(() => {
        load()
    }, [load])
    const recent = Array.isArray(stats?.recent_activity) ? stats.recent_activity : []
    const metrics = [
        {
            label: 'Bank statements',
            value: stats?.statements_all_time,
            note: `${count(stats?.statements_this_month)} uploaded this month`,
            icon: FileText,
            tone: 'indigo',
        },
        {
            label: 'Extracted entries',
            value: stats?.transactions_extracted,
            note: 'Across your bank statements',
            icon: Layers,
            tone: 'cyan',
        },
        {
            label: 'Pending review',
            value: stats?.transactions_pending,
            note: 'Bank entries awaiting verification',
            icon: Clock3,
            tone: 'yellow',
        },
        {
            label: 'Posted to Tally',
            value: stats?.transactions_pushed,
            note: 'Bank entries successfully posted',
            icon: CheckCircle2,
            tone: 'green',
        },
    ]
    return (
        <div className="overview-workspace">
            <PageHeader eyebrow="WORKSPACE OVERVIEW"
                title="Overview"
                description="Monitor your imports, review pending work and keep your books up to date."
            >
                <button className="btn btn-ghost" onClick={load} disabled={loading}>
                    <RefreshCw size={16} className={loading ? 'spin' : ''} /> Refresh
                </button>
                <Link className="btn btn-primary" to="/statements?upload=1">
                    <UploadCloud size={17} /> Upload statement
                </Link>
            </PageHeader>
            {error && (
                <Notice tone="error">
                    {error}
                    <button className="text-link" onClick={load} disabled={loading}>
                        Retry
                    </button>
                </Notice>
            )}
            <section className="overview-metrics" aria-label="Bank processing overview" aria-busy={loading}>
                {metrics.map(({ label, value, note, icon: Icon, tone }) => (
                    <div className="overview-metric" key={label}>
                        <div className="metric-heading">
                            <span>{label}</span>
                            <span className={`metric-symbol metric-symbol--${tone}`}>
                                <Icon size={18} />
                            </span>
                        </div>
                        <strong>{count(value)}</strong>
                        <p>{note}</p>
                    </div>
                ))}
            </section>
            <div className="overview-columns">
                <div className="overview-main">
                    <section className="card review-queue">
                        <div className="card-heading">
                            <div>
                                <h2>Review queue</h2>
                                <p>Pending work across your firm</p>
                            </div>
                            <span className="section-caption">All companies</span>
                        </div>
                        <div className="queue-list">
                            {[
                                {
                                    label: 'Bank entries',
                                    detail: 'Verify accounts and transaction details',
                                    value: stats?.transactions_pending,
                                    to: '/statements',
                                    icon: Landmark,
                                },
                            ].map(({ label, detail, value, to, icon: Icon }) => (
                                <Link className="queue-row" to={to} key={to}>
                                    <span className="queue-icon">
                                        <Icon size={19} />
                                    </span>
                                    <span className="queue-copy">
                                        <strong>{label}</strong>
                                        <small>{detail}</small>
                                    </span>
                                    <span className={`queue-count${value > 0 ? ' has-pending' : ''}`}>
                                        {count(value)}
                                    </span>
                                    <ArrowUpRight size={17} />
                                </Link>
                            ))}
                        </div>
                    </section>
                    <section className="card">
                        <div className="card-heading">
                            <div>
                                <h2>Recent statements</h2>
                                <p>Your latest bank statement imports</p>
                            </div>
                            <Link className="text-link" to="/statements">
                                View all <ArrowRight size={15} />
                            </Link>
                        </div>
                        {loading && !stats ? (
                            <EmptyState loading title="Loading recent statements…" />
                        ) : !stats ? (
                            <EmptyState
                                title="Recent statements unavailable"
                                description="Refresh this page to try again."
                            />
                        ) : !recent.length ? (
                            <EmptyState
                                title="No statements yet"
                                description="Upload a bank statement to start reviewing your entries."
                            >
                                <Link className="btn btn-primary" to="/statements?upload=1">
                                    Upload statement
                                </Link>
                            </EmptyState>
                        ) : (
                            <div className="table-wrap">
                                <table className="table-flat dashboard-activity">
                                    <thead>
                                        <tr>
                                            <th scope="col">Statement / company</th>
                                            <th scope="col">Entries</th>
                                            <th scope="col">Status</th>
                                            <th scope="col">
                                                <span className="sr-only">Review</span>
                                            </th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {recent.slice(0, 5).map((row) => (
                                            <tr key={row.id}>
                                                <td>
                                                    <Link className="activity-file" to={`/review/${row.id}`}>
                                                        <span className="file-symbol">
                                                            <FileText size={19} />
                                                        </span>
                                                        <span>
                                                            <strong title={row.file_name}>
                                                                {row.file_name ||
                                                                    row.company_name ||
                                                                    `Statement ${row.id}`}
                                                            </strong>
                                                            <small>
                                                                {row.company_name || row.bank_name}
                                                                {row.created_at
                                                                    ? ` · ${fmtDate(row.created_at)}`
                                                                    : ''}
                                                            </small>
                                                        </span>
                                                    </Link>
                                                </td>
                                                <td className="numeric">{count(row.total)}</td>
                                                <td>
                                                    <StatusBadge status={row.status} />
                                                </td>
                                                <td>
                                                    <Link
                                                        className="text-link"
                                                        to={`/review/${row.id}`}
                                                        aria-label={`Review ${row.file_name || 'statement'}`}
                                                    >
                                                        <ArrowUpRight size={17} />
                                                    </Link>
                                                </td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        )}
                    </section>
                </div>
                <aside className="overview-aside">
                    <section className="card card-pad connection-card">
                        <div className="aside-heading">
                            <span className="metric-symbol metric-symbol--indigo">
                                <PlugZap size={20} />
                            </span>
                            <h2>Tally connection</h2>
                        </div>
                        <span className={`connection-state${connected ? ' is-connected' : ''}`}>
                            <span />
                            {connected ? 'Connected' : 'Not connected'}
                        </span>
                        <p>{activeCompany || 'Connect your Tally company to post verified entries.'}</p>
                        <Link className="btn btn-ghost" to="/settings?tab=bridge">
                            Manage connection <ArrowUpRight size={15} />
                        </Link>
                    </section>
                    <section className="card card-pad workspace-shortcuts">
                        <h2>Quick access</h2>
                        <Link to="/tally/company">
                            <Layers size={17} /> Companies & masters <ArrowRight size={15} />
                        </Link>
                    </section>
                    <div className="review-note">
                        <ShieldCheck size={18} />
                        <p>
                            Only verified entries are sent to Tally. Review totals and account allocations
                            before posting.
                        </p>
                    </div>
                </aside>
            </div>
        </div>
    )
}

import SavedJobs from './components/SavedJobs'
import { authApi } from './api'
import { useTally, useToast, useTheme, UploadContext } from './contexts'
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import PropTypes from 'prop-types'
import { useNavigate, useLocation, Link } from 'react-router-dom'
import {
    FileText,
    LogOut,
    Mountain,
    ChevronLeft,
    ChevronRight,
    Settings,
    RefreshCw,
    LayoutDashboard,
    Menu,
    X,
    Building2,
    Users,
    CreditCard,
    Moon,
    Sun,
} from 'lucide-react'
const StatementUpload = lazy(() => import('./components/StatementUpload'))
import PageErrorBoundary from './components/PageErrorBoundary'
import { Modal } from './components/WorkspaceUI'

const navigation = [
    {
        to: '/dashboard',
        icon: LayoutDashboard,
        label: 'Overview',
        group: 'Accounting',
        paths: ['/dashboard'],
    },
    {
        to: '/statements',
        icon: FileText,
        label: 'Bank statements',
        group: 'Accounting',
        paths: ['/statements', '/review'],
    },
    {
        to: '/tally/company',
        icon: Building2,
        label: 'Companies & masters',
        group: 'Workspace',
        paths: ['/tally'],
    },
    { to: '/users', icon: Users, label: 'Team members', group: 'Workspace', paths: ['/users'], admin: true },
    { to: '/billing', icon: CreditCard, label: 'Billing & usage', group: 'Workspace', paths: ['/billing'] },
    { to: '/settings', icon: Settings, label: 'Settings', group: 'Workspace', paths: ['/settings'] },
]
const COLLAPSED_KEY = 'pvs_sidebar_collapsed'

export default function Layout({ children }) {
    const navigate = useNavigate()
    const { theme, toggle } = useTheme()
    const { pathname } = useLocation()
    const [uploads, setUploads] = useState([])
    const [activeUploadId, setActiveUploadId] = useState(null)
    const [uploadVersion, setUploadVersion] = useState(0)
    const hasUnsubmitted = uploads.some(upload => upload.hasUnsubmitted)
    const openUpload = useCallback(() => {
        const id = crypto.randomUUID()
        setUploads(current => [...current, { id, hasUnsubmitted: false }])
        setActiveUploadId(id)
    }, [])
    const pendingUpload = useCallback((id, hasUnsubmitted) => {
        setUploads(current => current.map(upload => upload.id === id ? { ...upload, hasUnsubmitted } : upload))
    }, [])
    function closeUpload(id) {
        setUploads(current => current.filter(upload => upload.id !== id))
        setActiveUploadId(current => current === id ? null : current)
    }
    const uploadPath = useRef(pathname)
    useEffect(() => {
        if (uploadPath.current !== pathname) setActiveUploadId(null)
        uploadPath.current = pathname
    }, [pathname])
    useEffect(() => {
        if (!hasUnsubmitted) return
        const warn = event => { event.preventDefault(); event.returnValue = '' }
        window.addEventListener('beforeunload', warn)
        return () => window.removeEventListener('beforeunload', warn)
    }, [hasUnsubmitted])
    const [mobileOpen, setMobileOpen] = useState(false)
    const [collapsed, setCollapsed] = useState(() => {
        try {
            return localStorage.getItem(COLLAPSED_KEY) === 'true'
        } catch {
            return false
        }
    })
    const user = (() => {
        try {
            return JSON.parse(localStorage.getItem('pvs_user'))
        } catch {
            return null
        }
    })()
    const name = user?.name || [user?.first_name, user?.last_name].filter(Boolean).join(' ') || 'Your account'
    const initials = name
        .split(' ')
        .map((w) => w[0])
        .join('')
        .slice(0, 2)
        .toUpperCase()
    const section = navigation.find((item) =>
        item.paths.some((path) => pathname === path || pathname.startsWith(`${path}/`)),
    )
    const current =
        {
            '/tally/manage': 'Set up Tally accounts',
            '/billing': 'Billing & usage',
            '/users': 'Team members',
        }[pathname] ||
        (pathname.startsWith('/review/')
            ? 'Statement review'
              : pathname.startsWith('/tally')
                ? 'Companies & masters'
                : section?.label || 'Home')
    useEffect(() => {
        window.scrollTo({ top: 0, left: 0, behavior: 'instant' })
    }, [pathname])
    useEffect(() => {
        document.title = `${current} · GodValley`
    }, [current])
    function toggleCollapse() {
        setCollapsed(!collapsed)
        try {
            localStorage.setItem(COLLAPSED_KEY, String(!collapsed))
        } catch {
            /* Navigation does not depend on stored preferences. */
        }
    }
    async function logout() {
        if (hasUnsubmitted && !window.confirm('Some files have not finished uploading. Signing out will discard these browser-held files. Sign out anyway?')) return
        try { await authApi.logout() } catch { window.alert('Sign out could not be confirmed. Try again when connected.'); return }
        localStorage.removeItem('pvs_token')
        localStorage.removeItem('pvs_refresh_token')
        localStorage.removeItem('pvs_user')
        setMobileOpen(false)
        navigate('/login')
    }
    function renderNavigation(compact = false) {
        return (
            <>
                <Link
                    to="/dashboard"
                    className="brand"
                    onClick={() => setMobileOpen(false)}
                    aria-label="GodValley overview"
                >
                    <span className="brand-mark">
                        <Mountain size={20} />
                    </span>
                    {!compact && (
                        <span>
                            <strong>GodValley</strong>
                            <small>godvalley.ai</small>
                        </span>
                    )}
                </Link>
                <nav className="navigation-groups" aria-label="Main navigation">
                    {['Accounting', 'Workspace'].map((group) => (
                        <div className="nav-section" key={group}>
                            {!compact && <h2 className="nav-section-title">{group}</h2>}
                            {navigation
                                .filter(
                                    (item) => item.group === group && (!item.admin || user?.role === 'admin'),
                                )
                                .map(({ to, icon: Icon, label }) => (
                                    <Link
                                        key={to}
                                        to={to}
                                        aria-label={label}
                                        aria-current={section?.to === to ? 'page' : undefined}
                                        title={compact ? label : undefined}
                                        className={`nav-link${section?.to === to ? ' active' : ''}`}
                                        onClick={() => setMobileOpen(false)}
                                    >
                                        <Icon size={18} aria-hidden="true" />
                                        {!compact && <span>{label}</span>}
                                    </Link>
                                ))}
                        </div>
                    ))}
                </nav>
                <div className="sidebar-account">
                    <span className="user-avatar" aria-hidden="true">
                        {initials}
                    </span>
                    {!compact && (
                        <div className="account-identity">
                            <strong>{name}</strong>
                            <small>{user?.role === 'admin' ? 'Admin' : 'Team member'}</small>
                        </div>
                    )}
                    <button className="icon-button" aria-label="Sign out" title="Sign out" onClick={logout}>
                        <LogOut size={17} />
                    </button>
                </div>
            </>
        )
    }
    return (
        <UploadContext.Provider value={{ openUpload, uploadVersion }}>
        <div className={`app-shell${collapsed ? ' app-shell--compact' : ''}`}>
            <a className="skip-link" href="#main-content">
                Skip to content
            </a>
            <aside className="app-sidebar">
                {renderNavigation(collapsed)}
                <button
                    className="sidebar-collapse"
                    onClick={toggleCollapse}
                    aria-label={collapsed ? 'Expand menu' : 'Collapse menu'}
                >
                    {collapsed ? (
                        <ChevronRight size={16} />
                    ) : (
                        <>
                            <ChevronLeft size={16} />
                            Collapse menu
                        </>
                    )}
                </button>
            </aside>
            {mobileOpen && (
                <Modal label="Navigation" onClose={() => setMobileOpen(false)} className="mobile-navigation">
                    <button
                        className="icon-button mobile-nav-close"
                        aria-label="Close navigation"
                        onClick={() => setMobileOpen(false)}
                    >
                        <X size={20} />
                    </button>
                    {renderNavigation()}
                </Modal>
            )}
            <header className="app-topbar">
                <button
                    className="icon-button mobile-menu"
                    aria-label="Open navigation"
                    aria-expanded={mobileOpen}
                    onClick={() => setMobileOpen(true)}
                >
                    <Menu size={21} />
                </button>
                <div className="topbar-breadcrumb">
                    <span className="workspace-crumb">{user?.firm_name || 'Workspace'}</span>
                    <ChevronRight className="workspace-crumb" size={14} />
                    <span className="crumb-current">{current}</span>
                </div>
                <div className="topbar-actions">
                    <TallyConnection />
                    <button
                        className="icon-button theme-control"
                        onClick={toggle}
                        aria-label={theme === 'dark' ? 'Use light theme' : 'Use dark theme'}
                        title="Switch theme"
                    >
                        {theme === 'dark' ? <Sun size={18} /> : <Moon size={18} />}
                    </button>
                </div>
            </header>
            <main
                id="main-content"
                tabIndex={-1}
                className={`page-root${pathname.startsWith('/review/') ? ' page-root--flush' : ''}`}
            >
                <SavedJobs />
                <PageErrorBoundary resetKey={pathname}>{children}</PageErrorBoundary>
            </main>
            <Suspense fallback={null}><div className="statement-imports">{uploads.map(({ id }) => <StatementUpload key={id} uploadId={id} minimized={activeUploadId !== id} onPendingChange={pendingUpload} onMinimize={() => setActiveUploadId(null)} onRestore={() => setActiveUploadId(id)} onClose={() => closeUpload(id)} onSuccess={() => setUploadVersion(version => version + 1)} />)}</div></Suspense>
        </div>
        </UploadContext.Provider>
    )
}
Layout.propTypes = { children: PropTypes.node }

function TallyConnection() {
    const {
        bridgeHealth,
        tallyPing,
        refreshHealth,
        activeCompany,
        setActiveCompany,
        autoSyncMinutes,
        setAutoSyncMinutes,
        companiesCache,
        syncAllMasters,
    } = useTally()
    const toast = useToast()
    const [open, setOpen] = useState(false)
    const [busy, setBusy] = useState(false)
    const connected = bridgeHealth.ok && tallyPing.ok
    async function act(task) {
        setBusy(true)
        try {
            await task()
        } catch (e) {
            toast(e.message || 'Could not update the Tally connection.', 'error')
        } finally {
            setBusy(false)
        }
    }
    return (
        <>
            <button
                className={`connection-pill simple-connection${connected ? ' is-connected' : ''}`}
                onClick={() => setOpen(true)}
                aria-label={connected ? 'Tally connected. Open connection settings' : 'Connect Tally'}
            >
                <span className="connection-dot" />
                <span>{connected ? 'Tally connected' : 'Connect Tally'}</span>
            </button>
            {open && (
                <Modal
                    label="Connect Tally"
                    busy={busy}
                    onClose={() => setOpen(false)}
                    className="connection-settings-modal"
                >
                    <header className="dialog-header">
                        <div>
                            <h2>Connect Tally</h2>
                            <p>Open Tally on this computer, then choose the company you want to use.</p>
                        </div>
                        <button
                            className="icon-button"
                            aria-label="Close connection settings"
                            disabled={busy}
                            onClick={() => setOpen(false)}
                        >
                            <X size={19} />
                        </button>
                    </header>
                    <div className="dialog-body">
                        <p className="workspace-help">
                            {connected
                                ? 'Tally is connected.'
                                : 'Tally is not connected yet. You can continue checking your files.'}
                        </p>
                        <div className="connection-settings-fields">
                            <label>
                                Company in Tally
                                <select
                                    className="topbar-company"
                                    value={activeCompany || ''}
                                    disabled={busy}
                                    onChange={(e) => {
                                        const value = e.target.value
                                        act(() =>
                                            value === '__sync__' ? syncAllMasters() : setActiveCompany(value),
                                        )
                                    }}
                                >
                                    <option value="">Choose a company</option>
                                    {(companiesCache || []).map((c) => (
                                        <option key={c.name} value={c.name}>
                                            {c.name}
                                        </option>
                                    ))}
                                    {activeCompany &&
                                        !(companiesCache || []).some((c) => c.name === activeCompany) && (
                                            <option value={activeCompany}>{activeCompany}</option>
                                        )}
                                    <option value="__sync__">Get companies from Tally</option>
                                </select>
                            </label>
                            <details className="simple-details">
                                <summary>Automatic updates</summary>
                                <label>
                                    Refresh company and account lists
                                    <select
                                        className="topbar-cadence"
                                        disabled={busy}
                                        value={String(autoSyncMinutes || 0)}
                                        onChange={(e) => {
                                            const value = Number(e.target.value)
                                            act(() => setAutoSyncMinutes(value))
                                        }}
                                    >
                                        <option value="0">Only when I choose</option>
                                        <option value="5">Every 5 minutes</option>
                                        <option value="15">Every 15 minutes</option>
                                        <option value="60">Every hour</option>
                                    </select>
                                </label>
                            </details>
                        </div>
                        <Link className="text-link" to="/settings?tab=bridge" onClick={() => setOpen(false)}>
                            Open connection setup
                        </Link>
                    </div>
                    <footer className="dialog-footer">
                        <button
                            className="btn btn-ghost"
                            disabled={busy || bridgeHealth.loading}
                            onClick={() => act(refreshHealth)}
                        >
                            <RefreshCw size={15} className={busy ? 'spin' : ''} />
                            Check connection
                        </button>
                        <button className="btn btn-primary" disabled={busy} onClick={() => setOpen(false)}>
                            Done
                        </button>
                    </footer>
                </Modal>
            )}
        </>
    )
}

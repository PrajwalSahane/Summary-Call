import { clientConfig } from '../config.js'
import { Modal } from '../components/WorkspaceUI'
import { useToast, useTheme } from '../contexts'
import PropTypes from 'prop-types'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { motion, AnimatePresence } from 'framer-motion'
import { GoogleLogin, useGoogleOAuth } from '@react-oauth/google'
import { CheckCircle2, FileCheck2, ShieldCheck, ArrowLeft, Check, Copy, Mountain, Eye, EyeOff } from 'lucide-react'
import { authApi } from '../api'

const googleClientId = clientConfig.googleClientId
const googleConfigured = Boolean(googleClientId)

function GoogleSignInButton({ onSuccess, onError, disabled }) {
    const { scriptLoadedSuccessfully } = useGoogleOAuth()
    return <div className="auth-google-button" inert={disabled ? '' : undefined} aria-busy={disabled}>
        {scriptLoadedSuccessfully ? <GoogleLogin onSuccess={onSuccess} onError={onError} text="continue_with" shape="rectangular" size="large" /> : <p className="auth-hint">Google sign-in hasn’t loaded. You can use your email and password below.</p>}
    </div>
}

function parseGoogleJwt(token) {
    try {
        const payload = token.split('.')[1]
        const json = atob(payload.replace(/-/g, '+').replace(/_/g, '/'))
        return JSON.parse(json)
    } catch {
        return {}
    }
}

function needsGoogleFirmSetup(message) {
    const m = String(message || '').toLowerCase()
    return m.includes('firm_name') || m.includes('invite_code') || m.includes('new google account')
}

function SegmentToggle({ value, onChange, options }) {
    return (
        <div className="auth-segment" role="group" aria-label="Account setup">
            {options.map(([key, label]) => (
                <button
                    key={key}
                    type="button"

                    aria-pressed={value === key}
                    className={`auth-segment-btn${value === key ? ' active' : ''}`}
                    onClick={() => onChange(key)}
                >
                    {label}
                </button>
            ))}
        </div>
    )
}

function InviteSuccessView({ code, buttonLabel, onContinue }) {
    const toast = useToast()
    const [copied, setCopied] = useState(false)

    async function copyCode() {
        try {
            await navigator.clipboard.writeText(code)
            setCopied(true)
            toast('Invite code copied', 'success')
            setTimeout(() => setCopied(false), 2000)
        } catch {
            toast('Could not copy code', 'error')
        }
    }

    return (
        <div className="auth-success">
            <div className="auth-success-icon" aria-hidden="true">
                <Check size={22} strokeWidth={2.5} />
            </div>
            <h2 id="invite-success-title" className="auth-success-title">Your firm is ready</h2>
            <p className="auth-success-text">
                Share this invite code so your team can join your workspace.
            </p>
            <div className="auth-invite-code-wrap">
                <code className="auth-invite-code" aria-label={`Invite code: ${code}`}>{code}</code>
                <button
                    type="button"
                    className="auth-invite-copy"
                    onClick={copyCode}
                    aria-label={copied ? 'Copied' : 'Copy invite code'}
                >
                    {copied ? <Check size={15} /> : <Copy size={15} />}
                    {copied ? 'Copied' : 'Copy'}
                </button>
            </div>
            <button className="auth-pill-btn auth-pill-btn--primary w-full" type="button" onClick={onContinue}>
                {buttonLabel}
            </button>
        </div>
    )
}

function AuthSubmitButton({ loading, loadingLabel, children }) {
    return (
        <button className="auth-pill-btn auth-pill-btn--primary w-full" type="submit" disabled={loading}>
            {loading ? <span className="spinner" aria-hidden="true" /> : null}
            {loading ? loadingLabel : children}
        </button>
    )
}

export default function Login() {
    useEffect(() => { document.title = 'Sign in · GodValley' }, [])
    const navigate = useNavigate()
    const toast = useToast()
    const { setTheme } = useTheme()
    const [tab, setTab] = useState('login')
    const [loading, setLoading] = useState(false)
    const [showPw, setShowPw] = useState(false)
    const [regMode, setRegMode] = useState('create')
    const [inviteSuccess, setInviteSuccess] = useState('')
    const [form, setForm] = useState({ first_name: '', last_name: '', email: '', password: '', mobile: '', firm_name: '', invite_code: '' })

    const [googlePending, setGooglePending] = useState(null)
    const [googleRegMode, setGoogleRegMode] = useState('create')
    const [googleFirmName, setGoogleFirmName] = useState('')
    const [googleInviteCode, setGoogleInviteCode] = useState('')
    const [googleInviteSuccess, setGoogleInviteSuccess] = useState('')

    const set = (k, v) => setForm(f => ({ ...f, [k]: v }))

    function completeLogin(data) {
        localStorage.setItem('pvs_token', data.token)
        if (data.refresh_token) localStorage.setItem('pvs_refresh_token', data.refresh_token)
        localStorage.setItem('pvs_user', JSON.stringify(data.user))
        if (data.user?.theme_preference) {
            setTheme(data.user.theme_preference)
        }
        toast(`Welcome back, ${data.user.name}!`, 'success')
        navigate('/dashboard')
    }

    async function doLogin(e) {
        e.preventDefault()
        if (!form.email || !form.password) { toast('Fill all fields', 'error'); return }
        setLoading(true)
        try {
            const { data } = await authApi.login({ email: form.email, password: form.password })
            completeLogin(data)
        } catch (e) { toast(e.message, 'error') }
        finally { setLoading(false) }
    }

    async function doRegister(e) {
        e.preventDefault()
        if (!form.first_name || !form.email || !form.password) { toast('Fill all required fields', 'error'); return }
        if (form.password.length < 12 || form.password.length > 128) { toast('Use a password between 12 and 128 characters', 'error'); return }
        if (regMode === 'create' && !form.firm_name.trim()) { toast('Enter your firm name', 'error'); return }
        if (regMode === 'join' && !form.invite_code.trim()) { toast('Enter the invite code from your admin', 'error'); return }
        setLoading(true)
        try {
            const payload = {
                first_name: form.first_name, last_name: form.last_name,
                email: form.email, password: form.password, mobile: form.mobile,
                ...(regMode === 'create' ? { firm_name: form.firm_name } : { invite_code: form.invite_code }),
            }
            const { data } = await authApi.register(payload)
            if (regMode === 'create' && data.invite_code) {
                setInviteSuccess(data.invite_code)
            } else {
                toast('Account created! Please login.', 'success')
                setTab('login')
            }
        } catch (e) { toast(e.message, 'error') }
        finally { setLoading(false) }
    }

    async function handleGoogleSuccess(credentialResponse) {
        const id_token = credentialResponse?.credential
        if (!id_token) {
            toast('Google sign-in failed', 'error')
            return
        }
        setLoading(true)
        try {
            const { data } = await authApi.googleLogin({ id_token })
            completeLogin(data)
            setGooglePending(null)
        } catch (e) {
            if (needsGoogleFirmSetup(e.message)) {
                const claims = parseGoogleJwt(id_token)
                setGooglePending({
                    id_token,
                    email: claims.email || '',
                    first_name: claims.given_name || (claims.name || '').split(' ')[0] || '',
                    last_name: claims.family_name || (claims.name || '').split(' ').slice(1).join(' ') || '',
                })
                setGoogleRegMode('create')
                setGoogleFirmName('')
                setGoogleInviteCode('')
            } else {
                toast(e.message, 'error')
            }
        } finally {
            setLoading(false)
        }
    }

    async function completeGoogleFirmSetup(e) {
        e.preventDefault()
        if (!googlePending?.id_token) return
        if (googleRegMode === 'create' && !googleFirmName.trim()) {
            toast('Enter your firm name', 'error')
            return
        }
        if (googleRegMode === 'join' && !googleInviteCode.trim()) {
            toast('Enter the invite code from your admin', 'error')
            return
        }
        setLoading(true)
        try {
            const payload = {
                id_token: googlePending.id_token,
                first_name: googlePending.first_name,
                last_name: googlePending.last_name,
                ...(googleRegMode === 'create'
                    ? { firm_name: googleFirmName.trim() }
                    : { invite_code: googleInviteCode.trim() }),
            }
            const { data } = await authApi.googleLogin(payload)
            if (googleRegMode === 'create' && data.invite_code) {
                localStorage.setItem('pvs_token', data.token)
                if (data.refresh_token) localStorage.setItem('pvs_refresh_token', data.refresh_token)
                localStorage.setItem('pvs_user', JSON.stringify(data.user))
                if (data.user?.theme_preference) {
                    setTheme(data.user.theme_preference)
                }
                setGoogleInviteSuccess(data.invite_code)
                setGooglePending(null)
            } else {
                completeLogin(data)
                setGooglePending(null)
            }
        } catch (err) {
            toast(err.message, 'error')
        } finally {
            setLoading(false)
        }
    }

    return (
        <div className="auth-page">
            <div className="auth-shell">
                <header className="auth-hero">
                    <div className="auth-brand">
                        <div className="sidebar-logo-mark auth-brand-mark" aria-hidden="true">
                            <Mountain size={16} />
                        </div>
                        <span className="auth-brand-name">GodValley</span>
                    </div>
                    <p className="auth-tagline">Your accounting workspace, connected.</p>
                    <div className="auth-pitch"><p className="auth-eyebrow">YOUR BOOKS. ONE CLEAR VIEW.</p><h2>Less paperwork.<br />More clarity.</h2><p>Process your bank statements, review the details, and keep your Tally books in step.</p><ul><li><FileCheck2 size={18} />Bank statements in one place</li><li><CheckCircle2 size={18} />Review and verify before posting</li><li><ShieldCheck size={18} />Statement history at your fingertips</li></ul></div>
                </header>

                <motion.div
                    className="auth-card"
                    initial={{ opacity: 0, y: 10 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ duration: 0.25 }}
                >
                    {tab === 'login' ? (
                        <>
                            <h1 className="auth-title">Welcome back</h1>
                            <p className="auth-subtitle">Sign in to continue to your accounting workspace.</p>

                            <div className="auth-form auth-form--login">
                                {googleConfigured && <><GoogleSignInButton
                                    onSuccess={handleGoogleSuccess}
                                    onError={() => toast('Google sign-in failed', 'error')}
                                    disabled={loading}
                                /><div className="auth-divider" aria-hidden="true"><span>OR</span></div></>}

                                <form className="auth-form-fields" onSubmit={doLogin}>
                                    <label className="auth-form-label" htmlFor="login-email">Work email</label>
                                    <input
                                        required
                                        id="login-email"
                                        className="auth-pill-input"
                                        type="email"
                                        placeholder="Email address"
                                        value={form.email}
                                        onChange={e => set('email', e.target.value)}
                                        autoComplete="email"
                                        autoFocus
                                    />

                                    <label className="auth-form-label" htmlFor="login-password">Password</label>
                                    <div className="auth-password-wrap">
                                        <input
                                            required
                                            id="login-password"
                                            className="auth-pill-input"
                                            type={showPw ? 'text' : 'password'}
                                            placeholder="Password"
                                            value={form.password}
                                            onChange={e => set('password', e.target.value)}
                                            autoComplete="current-password"
                                        />
                                        <button
                                            type="button"
                                            className="auth-password-toggle"
                                            onClick={() => setShowPw(p => !p)}
                                            aria-label={showPw ? 'Hide password' : 'Show password'}
                                        >
                                            {showPw ? <EyeOff size={16} /> : <Eye size={16} />}
                                        </button>
                                    </div>

                                    <AuthSubmitButton loading={loading} loadingLabel="Signing in…">
                                        Sign in
                                    </AuthSubmitButton>
                                </form>

                                <p className="auth-footer">
                                    Don&apos;t have an account?{' '}
                                    <button type="button" className="auth-footer-link" onClick={() => setTab('register')}>
                                        Sign up
                                    </button>
                                </p>
                            </div>
                        </>
                    ) : (
                        <>
                            <button
                                type="button"
                                className="auth-back"
                                onClick={() => setTab('login')}
                            >
                                <ArrowLeft size={14} aria-hidden="true" />
                                Back to sign in
                            </button>

                            <h1 className="auth-title">Create account</h1>
                            <p className="auth-subtitle">Set up your firm or join with an invite code</p>

                            <form className="auth-form auth-form--register" onSubmit={doRegister}>
                                {inviteSuccess ? (
                                    <InviteSuccessView
                                        code={inviteSuccess}
                                        buttonLabel="Continue to Login"
                                        onContinue={() => { setInviteSuccess(''); setTab('login') }}
                                    />
                                ) : (
                                    <>
                                        <SegmentToggle
                                            value={regMode}
                                            onChange={setRegMode}
                                            options={[['create', 'Start my firm'], ['join', 'Join with code']]}
                                        />

                                        <div className="grid-2">
                                            <input
                                                id="reg-first-name" aria-label="First name"
                                                className="auth-pill-input"
                                                placeholder="First name"
                                                value={form.first_name}
                                                onChange={e => set('first_name', e.target.value)}
                                                autoComplete="given-name"
                                            />
                                            <input
                                                id="reg-last-name" aria-label="Last name"
                                                className="auth-pill-input"
                                                placeholder="Last name"
                                                value={form.last_name}
                                                onChange={e => set('last_name', e.target.value)}
                                                autoComplete="family-name"
                                            />
                                        </div>

                                        <input
                                            id="reg-email" aria-label="Email address"
                                            className="auth-pill-input"
                                            type="email"
                                            placeholder="Email address"
                                            value={form.email}
                                            onChange={e => set('email', e.target.value)}
                                            autoComplete="email"
                                        />

                                        <input
                                            id="reg-mobile" aria-label="Mobile number (optional)"
                                            className="auth-pill-input"
                                            type="tel"
                                            placeholder="Mobile (optional)"
                                            value={form.mobile}
                                            onChange={e => set('mobile', e.target.value)}
                                            autoComplete="tel"
                                        />

                                        <input
                                            id="reg-password" aria-label="Password"
                                            className="auth-pill-input"
                                            type="password"
                                            placeholder="Password (12–128 characters)"
                                            value={form.password}
                                            onChange={e => set('password', e.target.value)}
                                            autoComplete="new-password"
                                        />

                                        {regMode === 'create' ? (
                                            <div className="auth-field-group">
                                                <input
                                                    id="reg-firm" aria-label="Firm name"
                                                    className="auth-pill-input"
                                                    placeholder="Firm name"
                                                    value={form.firm_name}
                                                    onChange={e => set('firm_name', e.target.value)}
                                                />
                                                <p className="auth-hint">You&apos;ll become the admin and receive an invite code.</p>
                                            </div>
                                        ) : (
                                            <div className="auth-field-group">
                                                <input
                                                    id="reg-invite" aria-label="Invite code"
                                                    className="auth-pill-input auth-invite-input"
                                                    placeholder="Invite code"
                                                    maxLength={6}
                                                    value={form.invite_code}
                                                    onChange={e => set('invite_code', e.target.value.toUpperCase())}
                                                />
                                                <p className="auth-hint">Ask your firm admin for this code.</p>
                                            </div>
                                        )}

                                        <AuthSubmitButton
                                            loading={loading}
                                            loadingLabel={regMode === 'create' ? 'Creating firm…' : 'Joining firm…'}
                                        >
                                            {regMode === 'create' ? 'Create account' : 'Join firm'}
                                        </AuthSubmitButton>

                                        <p className="auth-footer">
                                            Already have an account?{' '}
                                            <button type="button" className="auth-footer-link" onClick={() => setTab('login')}>
                                                Sign in
                                            </button>
                                        </p>
                                    </>
                                )}
                            </form>
                        </>
                    )}
                </motion.div>
            </div>

            <AnimatePresence>
                {googlePending ? (
                    <Modal label="Complete your account" busy={loading} onClose={() => { setGooglePending(null) }} className="auth-native-modal">
                        <motion.div
                            className="auth-card auth-card--modal"
                            initial={{ opacity: 0, y: 12, scale: 0.98 }}
                            animate={{ opacity: 1, y: 0, scale: 1 }}
                            exit={{ opacity: 0, y: 8, scale: 0.98 }}
                            transition={{ duration: 0.2 }}
                        >
                            <div className="auth-modal-header">
                                <div>
                                    <h2 id="google-firm-title" className="auth-modal-title">Complete your account</h2>
                                    <p className="auth-modal-text">
                                        Signed in as <strong>{googlePending.email}</strong>
                                    </p>
                                </div>
                                <button
                                    type="button"
                                    className="auth-modal-close"
                                    aria-label="Close"
                                    disabled={loading}
                                    onClick={() => setGooglePending(null)}
                                >
                                    ×
                                </button>
                            </div>
                            <form className="auth-form auth-form--modal" onSubmit={completeGoogleFirmSetup}>
                                <SegmentToggle
                                    value={googleRegMode}
                                    onChange={setGoogleRegMode}
                                    options={[['create', 'Start my firm'], ['join', 'Join with code']]}
                                />

                                {googleRegMode === 'create' ? (
                                    <div className="auth-field-group">
                                        <input
                                            id="google-firm" aria-label="Firm name"
                                            className="auth-pill-input"
                                            placeholder="Firm name"
                                            value={googleFirmName}
                                            onChange={e => setGoogleFirmName(e.target.value)}
                                            autoFocus
                                        />
                                        <p className="auth-hint">You&apos;ll become the admin and receive an invite code.</p>
                                    </div>
                                ) : (
                                    <div className="auth-field-group">
                                        <input
                                            id="google-invite" aria-label="Invite code"
                                            className="auth-pill-input auth-invite-input"
                                            placeholder="Invite code"
                                            maxLength={6}
                                            value={googleInviteCode}
                                            onChange={e => setGoogleInviteCode(e.target.value.toUpperCase())}
                                            autoFocus
                                        />
                                        <p className="auth-hint">Ask your firm admin for this code.</p>
                                    </div>
                                )}

                                <div className="auth-modal-actions">
                                    <button
                                        type="button"
                                        className="auth-pill-btn auth-pill-btn--outline"
                                        disabled={loading}
                                        onClick={() => setGooglePending(null)}
                                    >
                                        Cancel
                                    </button>
                                    <button type="submit" className="auth-pill-btn auth-pill-btn--primary auth-modal-submit" disabled={loading}>
                                        {loading ? <span className="spinner" aria-hidden="true" /> : null}
                                        {loading ? 'Setting up…' : (googleRegMode === 'create' ? 'Create firm' : 'Join firm')}
                                    </button>
                                </div>
                            </form>
                        </motion.div>
                    </Modal>
                ) : null}
            </AnimatePresence>

            <AnimatePresence>
                {googleInviteSuccess ? (
                    <Modal label="Your firm is ready" busy={loading} onClose={() => { setGoogleInviteSuccess(''); navigate('/dashboard') }} className="auth-native-modal">
                        <motion.div
                            className="auth-card auth-card--modal"
                            initial={{ opacity: 0, y: 12, scale: 0.98 }}
                            animate={{ opacity: 1, y: 0, scale: 1 }}
                            exit={{ opacity: 0, y: 8, scale: 0.98 }}
                            transition={{ duration: 0.2 }}
                        >
                            <InviteSuccessView
                                code={googleInviteSuccess}
                                buttonLabel="Go to Dashboard"
                                onContinue={() => { setGoogleInviteSuccess(''); navigate('/dashboard') }}
                            />
                        </motion.div>
                    </Modal>
                ) : null}
            </AnimatePresence>
        </div>
    )
}

GoogleSignInButton.propTypes = { onSuccess: PropTypes.func, onError: PropTypes.func, disabled: PropTypes.bool }
SegmentToggle.propTypes = { value: PropTypes.string, onChange: PropTypes.func.isRequired, options: PropTypes.arrayOf(PropTypes.arrayOf(PropTypes.string)).isRequired }
InviteSuccessView.propTypes = { code: PropTypes.string, buttonLabel: PropTypes.string, onContinue: PropTypes.func.isRequired }
AuthSubmitButton.propTypes = { loading: PropTypes.bool, loadingLabel: PropTypes.string, children: PropTypes.node }

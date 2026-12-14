import { useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { authApi } from '../api'
import { appPath } from '../config.js'

export default function AccountRecovery() {
    const [link] = useState(() => new URLSearchParams(window.location.hash.slice(1)))
    const { state } = useLocation()
    const [email, setEmail] = useState(state?.email || '')
    const [password, setPassword] = useState('')
    const [message, setMessage] = useState('')
    const [busy, setBusy] = useState(false)
    const token = link.get('token')
    const invitation = link.get('action') === 'invite'
    async function submit(event) {
        event.preventDefault()
        setBusy(true)
        try {
            const { data } = token ? await authApi.complete({ token, password }) : await authApi.recovery(email, state?.recoveryToken)
            setMessage(data.message)
            setPassword('')
            if (token) window.history.replaceState(null, '', appPath('/account'))
        } catch (error) { setMessage(error.message) }
        finally { setBusy(false) }
    }
    return <main className="page-content" style={{ maxWidth: 600, margin: '3rem auto', padding: 24 }}>
        <h1>{invitation ? 'Workspace invitation' : token ? 'Verify your email and choose a password' : 'Recover or verify your account'}</h1>
        {invitation ? <p>Use this one-time invitation when registering with the email that received it: <code style={{ overflowWrap: 'anywhere' }}>{token}</code></p> :
            <form onSubmit={submit}>
                <p>{token ? 'Continue only if you intended to create or recover this account. Choosing a fresh password revokes previous access.' : 'We will email a link if this address is eligible.'}</p>
                <label>{token ? 'New password' : 'Email'}<input className="form-input" type={token ? 'password' : 'email'} required minLength={token ? 12 : undefined} maxLength={token ? 128 : 254} value={token ? password : email} onChange={e => token ? setPassword(e.target.value) : setEmail(e.target.value)} autoComplete={token ? 'new-password' : 'email'} /></label>
                <button className="btn btn-primary" disabled={busy}>{busy ? 'Please wait…' : token ? 'Verify and save password' : 'Send recovery link'}</button>
                {!token && <button type="button" className="btn btn-secondary" disabled={busy || !email} onClick={async () => {
                    setBusy(true)
                    try { setMessage((await authApi.resendVerification(email)).data.message) }
                    catch (error) { setMessage(error.message) }
                    finally { setBusy(false) }
                }}>Resend registration verification</button>}
            </form>}
        <p role="status">{message}</p><Link to="/login">Back to sign in</Link>
    </main>
}

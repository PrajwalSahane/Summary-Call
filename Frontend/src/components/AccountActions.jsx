import { useState } from 'react'
import { GoogleLogin } from '@react-oauth/google'
import { authApi } from '../api'
import { clientConfig } from '../config'

export function Invitations() {
    const [email, setEmail] = useState('')
    const [items, setItems] = useState([])
    const [message, setMessage] = useState('')
    const [busy, setBusy] = useState(false)
    async function send(event) {
        event.preventDefault(); setBusy(true)
        try { await authApi.invite(email); setItems((await authApi.invitations()).data); setMessage('Invitation queued. Sending again revokes the earlier invitation.') }
        catch (e) { setMessage(e.message) }
        finally { setBusy(false) }
    }
    async function revoke(id) {
        try { await authApi.revokeInvitation(id); setItems((await authApi.invitations()).data) }
        catch (e) { setMessage(e.message) }
    }
    return <section><h3>Email invitations</h3><form onSubmit={send}><label>Recipient email<input className="form-input" type="email" required value={email} onChange={e => setEmail(e.target.value)} /></label><button className="btn btn-primary" disabled={busy}>Send invitation</button></form>
        <button className="btn btn-ghost" onClick={() => authApi.invitations().then(r => setItems(r.data)).catch(e => setMessage(e.message))}>Refresh invitations</button>
        <ul>{items.map(item => <li key={item.id}>{item.email} — {item.consumed_at ? 'accepted' : item.revoked_at ? 'revoked' : 'pending'} {!item.revoked_at && !item.consumed_at && <button onClick={() => revoke(item.id)}>Revoke</button>}</li>)}</ul><p role="status">{message}</p></section>
}

export function GoogleLink() {
    const [password, setPassword] = useState('')
    const [message, setMessage] = useState('')
    async function link(response) {
        try {
            const { data } = await authApi.linkGoogle({ id_token: response.credential, password })
            localStorage.setItem('pvs_token', data.token)
            localStorage.setItem('pvs_user', JSON.stringify(data.user))
            setPassword(''); setMessage('Google linked. Previous sessions were revoked.')
        } catch (e) { setMessage(e.message) }
    }
    if (!clientConfig.googleClientId) return null
    return <section><h3>Link Google to this verified account</h3><label>Current password<input className="form-input" type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} /></label>
        <GoogleLogin onSuccess={link} onError={() => setMessage('Google sign-in failed')} /><p role="status">{message}</p></section>
}

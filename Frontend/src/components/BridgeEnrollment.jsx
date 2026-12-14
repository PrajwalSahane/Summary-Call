import { useEffect, useState } from 'react'
import { bridgeEnrollmentApi } from '../api'
import { getTallyBridgeConfig, enrollBridge } from '../tallyBridge'

export default function BridgeEnrollment() {
    const [bridges, setBridges] = useState([])
    const [message, setMessage] = useState('')
    const [busy, setBusy] = useState(false)
    const admin = (() => { try { return JSON.parse(localStorage.getItem('pvs_user'))?.role === 'admin' } catch { return false } })()
    useEffect(() => { bridgeEnrollmentApi.list().then(r => setBridges(r.data)).catch(e => setMessage(e.message)) }, [])
    async function pair() {
        setBusy(true)
        try {
            const { data } = await bridgeEnrollmentApi.start()
            await enrollBridge(data.token, getTallyBridgeConfig())
            setBridges((await bridgeEnrollmentApi.list()).data)
            setMessage('Bridge enrolled. Posting results will be reported directly to your firm.')
        } catch (e) { setMessage(e.message) }
        finally { setBusy(false) }
    }
    async function revoke(id) {
        setBusy(true)
        try { await bridgeEnrollmentApi.revoke(id); setBridges((await bridgeEnrollmentApi.list()).data) }
        catch (e) { setMessage(e.message) }
        finally { setBusy(false) }
    }
    return <section className="settings-card"><h3>Firm bridge enrollment</h3><p>Save the pairing token shown by your upgraded local bridge before enrolling it.</p>
        {admin && <button className="btn btn-primary" disabled={busy} onClick={pair}>Enroll this bridge</button>}
        <ul>{bridges.map(bridge => <li key={bridge.id}>{bridge.name} — {bridge.revoked_at ? 'revoked' : 'active'} {admin && !bridge.revoked_at && <button className="btn btn-ghost" disabled={busy} onClick={() => revoke(bridge.id)}>Revoke</button>}</li>)}</ul>
        <p role="status">{message}</p></section>
}

import { useCallback, useEffect, useState } from 'react'
import { billingApi, usersApi } from '../api'
import { Notice } from '../components/WorkspaceUI'
import { useToast } from '../contexts'
import { Check, FileText, ShieldCheck, Sparkles, Users } from 'lucide-react'
import '../styles/billing.css'

const number = value => value == null || value < 0 ? 'Unlimited' : Number(value).toLocaleString('en-IN')
const date = value => value ? new Date(value).toLocaleDateString('en-IN') : 'Lifetime'

let checkoutScript
function loadCheckout() {
    if (window.Razorpay) return Promise.resolve()
    if (!checkoutScript) checkoutScript = new Promise((resolve, reject) => {
        const script = document.createElement('script')
        script.src = 'https://checkout.razorpay.com/v1/checkout.js'
        script.onload = resolve
        script.onerror = () => { checkoutScript = null; reject(new Error('Could not load checkout')) }
        document.body.appendChild(script)
    })
    return checkoutScript
}

export default function Billing() {
    const toast = useToast()
    const [data, setData] = useState(null)
    const [error, setError] = useState('')
    const [busy, setBusy] = useState(false)
    const [target, setTarget] = useState('')
    const [retained, setRetained] = useState([])
    const [confirming, setConfirming] = useState(false)
    const user = (() => { try { return JSON.parse(localStorage.getItem('pvs_user')) || {} } catch { return {} } })()
    const isAdmin = user.role === 'admin'
    const refresh = useCallback(async () => {
        try {
            const [status, plans, addons, members, payments] = await Promise.all([
                billingApi.status(), billingApi.plans(), billingApi.addons(),
                isAdmin ? usersApi.list() : Promise.resolve({ data: [] }),
                isAdmin ? billingApi.payments() : Promise.resolve({ data: [] }),
            ])
            setData({ status: status.data, plans: plans.data, addons: addons.data, members: members.data, payments: payments.data })
            setError('')
        } catch (e) { setError(e.message || 'Billing is unavailable') }
    }, [isAdmin])
    useEffect(() => { refresh() }, [refresh])
    useEffect(() => {
        if (!confirming) return undefined
        const timer = setInterval(refresh, 5000)
        const stop = setTimeout(() => setConfirming(false), 120000)
        return () => { clearInterval(timer); clearTimeout(stop) }
    }, [confirming, refresh])

    async function checkout(body) {
        setBusy(true)
        try {
            const response = await billingApi.checkoutRazorpay(body)
            await loadCheckout()
            new window.Razorpay({ ...response.data, name: 'GodValley Accounting',
                handler: () => { setConfirming(true); toast('Payment confirmation pending. Access updates after server verification.', 'info'); refresh() },
            }).open()
        } catch (e) { toast(e.message, 'error') }
        finally { setBusy(false) }
    }
    async function change() {
        setBusy(true)
        try {
            await billingApi.change({ plan_code: target, retained_members: retained })
            setTarget(''); await refresh()
            toast('Renewal change recorded. Check whether fresh authorization is required.', 'info')
        } catch (e) { toast(e.message, 'error') }
        finally { setBusy(false) }
    }
    async function receipt(id) {
        try {
            const response = await billingApi.receipt(id)
            const url = URL.createObjectURL(response.data)
            const link = document.createElement('a')
            link.href = url; link.download = 'payment-receipt.txt'; link.click()
            setTimeout(() => URL.revokeObjectURL(url), 1000)
        } catch (e) { toast(e.message, 'error') }
    }
    async function release(id) {
        setBusy(true)
        try {
            const response = await billingApi.release(id)
            toast(response.data.status === 'complete' ? 'Batch released. Open Statements to review it.' : 'This batch still needs more capacity.', 'info')
            await refresh()
        } catch (e) { toast(e.message, 'error') }
        finally { setBusy(false) }
    }
    const status = data?.status
    const members = Array.isArray(data?.members) ? data.members : data?.members?.users || []
    const cap = data?.plans.find(plan => plan.code === target)?.limits?.max_users || 1
    return <div className="billing-page">
        <header className="billing-hero">
            <p className="billing-hero__eyebrow">Billing & plans</p>
            <h1 className="billing-hero__title">Simple pricing for accounting firms</h1>
            <p className="billing-hero__subtitle">AI bank statement extraction with Tally integration for accounting firms — smart categorization, team workflows, and annual plans to match your volume.</p>
            <div className="billing-trust-row"><span className="billing-trust-item"><ShieldCheck size={14} />Annual plans · Cancel renewal anytime</span></div>
        </header>
        {error && <Notice tone="error">{error}</Notice>}
        {!status && !error && <p>Loading billing…</p>}
        {status && <>
            {confirming && <Notice>Payment confirmation pending. This page checks the server automatically for two minutes.</Notice>}
            {status.pending_change && <Notice>Renewal change: {status.pending_change.target_plan} · {status.pending_change.state.replaceAll('_', ' ')} · {date(status.pending_change.effective_at)}. UPI plan changes require fresh checkout after the current term ends.</Notice>}
            <div className="billing-plans-grid">
                {[...data.plans].sort((a, b) => a.price_inr - b.price_inr).map(plan => <section className={`billing-plan-card ${plan.code === status.plan_code ? 'billing-plan-card--current' : ''} ${plan.code === 'pro' ? 'billing-plan-card--featured' : ''}`} key={plan.code}>
                    <div className="billing-plan-card__badges">
                        {plan.code === status.plan_code && <span className="billing-plan-badge billing-plan-badge--current">Current</span>}
                        {plan.code === 'pro' && <span className="billing-plan-badge billing-plan-badge--popular"><Sparkles size={12} />Popular</span>}
                    </div>
                    <div className="billing-plan-card__body"><h2 className="billing-plan-name">{plan.name}</h2>
                        <p className="billing-plan-price"><span className="billing-plan-price__amount">{plan.code === 'free' ? 'Free' : `₹${number(plan.price_inr)}`}</span>{plan.code !== 'free' && <span className="billing-plan-price__period">/year</span>}</p>
                        <ul className="billing-plan-highlights">
                            <li><Users size={14} />{plan.limits.max_users === 1 ? '1 user' : `1 admin + ${plan.limits.max_users - 1} users`}</li>
                            <li><FileText size={14} />{number(plan.limits.units_limit)} transactions{plan.code !== 'free' && ' / year'}</li>
                        </ul>
                        <ul className="billing-plan-features">
                            <li><Check size={15} className="billing-plan-check" /><span className="billing-plan-feature--bold">{number(plan.limits.units_limit)} transactions {plan.code === 'free' ? '(lifetime)' : '/ year'}</span></li>
                            <li><Check size={15} className="billing-plan-check" /><span className="billing-plan-feature--bold">{plan.limits.max_users} active {plan.limits.max_users === 1 ? 'seat' : 'seats'}</span></li>
                            {['Bank statement upload (PDF, Excel, CSV)', 'AI transaction extraction', 'Review, filter, verify & categorize', 'Export and post vouchers to Tally', ...(['plus', 'pro'].includes(plan.code) ? ['+10,000 units available — ₹999'] : []), ...(plan.code === 'max' ? ['Unlimited business units; processing safeguards apply'] : [])].map(feature => <li key={feature}><Check size={15} className="billing-plan-check" /><span>{feature}</span></li>)}
                        </ul>
                    </div>
                    <div className="billing-plan-card__footer">
                        {plan.code === status.plan_code ? <p className="billing-active-label">Your active plan</p> : isAdmin && status.plan_code !== 'free' ?
                            <button className="btn btn-primary" disabled={busy || (status.pending_change && status.pending_change.state !== 'applied')} onClick={() => { setTarget(plan.code); setRetained([status.caller_user_id]) }}>Change at renewal</button> :
                            isAdmin && plan.code !== 'free' ? <button className="btn btn-primary" disabled={busy || !plan.razorpay_available} onClick={() => checkout({ plan_code: plan.code })}>{plan.razorpay_available ? 'Pay with Razorpay' : 'Checkout unavailable'}</button> : <p>{isAdmin ? 'Included' : 'Ask your firm admin to change plans'}</p>}
                    </div>
                </section>)}
            </div>
            <p className="billing-plan-note">Final INR prices. One bank transaction uses one unit; review, edits, export and posting use no additional units.</p>
            <div className="billing-current-card">
                <div><span>Current plan</span><h2>{status.plan_name}</h2><p>Period ends: {date(status.current_period_end)}</p></div>
                <div><span>Shared units used</span><strong>{number(status.used_units)} / {number(status.effective_limit)}</strong><p>{number(status.addon_units)} add-on units included</p></div>
                <div><span>Active seats</span><strong>{status.users_used} / {status.max_users}</strong></div>
            </div>
            <div className="billing-refresh"><button className="btn btn-ghost btn-sm" onClick={refresh} disabled={busy}>Refresh billing</button></div>
            {target && <section className="card"><h2>{target === 'free' ? 'Cancel at term end' : `Change to ${target} at renewal`}</h2>
                <p>Select up to {cap} members who retain access, including your admin account. Other members will be suspended at the change.</p>
                {members.filter(member => member.is_active === 1).map(member => <label key={member.id} style={{ display: 'block' }}><input type="checkbox" checked={retained.includes(member.id)} disabled={member.id === status.caller_user_id} onChange={event => setRetained(previous => event.target.checked ? [...previous, member.id] : previous.filter(id => id !== member.id))} /> {member.first_name} {member.last_name}</label>)}
                <p>UPI and eMandate changes end the old subscription and require a new authorization after expiry.</p>
                <button className="btn btn-primary" disabled={busy || retained.length > cap} onClick={change}>Schedule change</button>
                <button className="btn btn-ghost" onClick={() => setTarget('')}>Close</button>
            </section>}
            {['plus', 'pro'].includes(status.plan_code) && data.addons.map(addon => <section className="billing-addon-callout" key={addon.code}><div><h2>10,000 additional units · ₹999</h2><p>Unused capacity expires on {date(status.current_period_end)}.</p></div>{isAdmin && <button className="btn btn-primary" disabled={busy || !addon.razorpay_available} onClick={() => checkout({ addon: addon.code })}>Buy capacity</button>}</section>)}
            {!!status.held_jobs?.length && <section className="card"><h2>Processing and held batches</h2>{status.held_jobs.map(job => <div key={job.job_id}><p>{job.status} · {job.required_units} units required · expires {date(job.expires_at)}</p>{job.status === 'held' && <button className="btn btn-primary" disabled={busy} onClick={() => release(job.job_id)}>Release batch</button>}</div>)}</section>}
            <section className="card"><h2>Processing safeguards</h2><p>All plans, including Max: 25 MiB/file, 10 files and 100 MiB/request, 500 pages/file, 10,000 records/import. Jobs have a 30-minute deadline; held results expire after seven days.</p>
                <p>Your plan: {status.operational_limits?.concurrency} concurrent jobs, {status.operational_limits?.attempts} attempts and {status.operational_limits?.pages} uploaded source pages per UTC day; {Math.round((status.operational_limits?.storage_bytes || 0) / 1024 / 1024)} MiB pending storage.</p>
            </section>
            {isAdmin && <section className="card"><h2>Payment history</h2><p>Final INR amounts. Payment confirmation is required before capacity is granted.</p>{data.payments.length ? data.payments.map(payment => <p key={payment.id}>{date(payment.created_at)} · {payment.product} · ₹{number(payment.amount / 100)} · {payment.state} {payment.state === 'paid' && <button className="btn btn-ghost" onClick={() => receipt(payment.id)}>Receipt</button>}</p>) : <p>No payments yet.</p>}</section>}
            <footer className="billing-support">Questions about plans or add-ons? Ask your firm admin to upgrade, or check Settings for support options.</footer>
        </>}
    </div>
}

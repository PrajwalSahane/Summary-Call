/**
 * Value helpers for `UploadCompanyPicker` (pvs-* / tally-* keys + orphan filter).
 */

/** Tally master rows from cache that are not yet linked on any PVS company row. */
export function tallyOnlyFromCache(companies, tallyCacheItems) {
    const linked = new Set(
        (companies || [])
            .map(c => (c.tally_company_name || '').trim().toLowerCase())
            .filter(Boolean),
    )
    return (tallyCacheItems || []).filter(tc => {
        const n = (tc?.name || '').trim()
        if (!n) return false
        return !linked.has(n.toLowerCase())
    })
}

export function pvsSelectValue(id) {
    return `pvs-${id}`
}

export function tallySelectValue(name) {
    return `tally-${encodeURIComponent(String(name || '').trim())}`
}

/** @returns {{ kind: 'none' } | { kind: 'pvs', id: string } | { kind: 'tally', name: string }} */
export function parseCompanySelectValue(raw) {
    const v = String(raw || '')
    if (!v) return { kind: 'none' }
    if (v.startsWith('pvs-')) return { kind: 'pvs', id: v.slice(4) }
    if (v.startsWith('tally-')) {
        try {
            const name = decodeURIComponent(v.slice(6))
            return name ? { kind: 'tally', name } : { kind: 'none' }
        } catch {
            return { kind: 'none' }
        }
    }
    return { kind: 'none' }
}

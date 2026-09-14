const escape = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&apos;')

export function masterXml({ company, type, action, name, originalName, parent, gstin, state, openingBalance, billWise }) {
    if (!company?.trim() || !name?.trim()) throw new Error('Company and master name are required')
    if (type !== 'LEDGER') throw new Error('Unsupported master type')
    if (!['Create', 'Alter'].includes(action)) throw new Error('Unsupported action')
    if (action === 'Alter' && !originalName?.trim()) throw new Error('Choose an existing master to edit')
    if (type === 'LEDGER' && !parent?.trim()) throw new Error('Select a ledger group')
    if (gstin && !/^\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]$/.test(gstin)) throw new Error('GSTIN format is invalid')
    if (openingBalance !== '' && openingBalance != null && !Number.isFinite(Number(openingBalance))) throw new Error('Opening balance is invalid')
    let fields = `<NAME>${escape(name)}</NAME>`
    if (type === 'LEDGER') {
        fields += `<PARENT>${escape(parent)}</PARENT><ISBILLWISEON>${billWise ? 'Yes' : 'No'}</ISBILLWISEON>`
        if (gstin) fields += `<PARTYGSTIN>${escape(gstin)}</PARTYGSTIN>`
        if (state) fields += `<LEDSTATENAME>${escape(state)}</LEDSTATENAME>`
        if (openingBalance !== '' && openingBalance != null) fields += `<OPENINGBALANCE>${Number(openingBalance).toFixed(2)}</OPENINGBALANCE>`
    }
    return `<?xml version="1.0" encoding="UTF-8"?><ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>${escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA><TALLYMESSAGE><${type} NAME="${escape(action === 'Alter' ? originalName : name)}" ACTION="${action}">${fields}</${type}></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>`
}

// Count the entry's entire static JS dependency graph so splitting a vendor file
// cannot hide startup cost. Lazy route chunks are deliberately excluded.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { gzipSync } from 'node:zlib'

const manifest = JSON.parse(readFileSync(new URL('../dist/.vite/manifest.json', import.meta.url)))
const visited = new Set()
let bytes = 0
let compressed = 0
function visit(key) {
    if (visited.has(key)) return
    visited.add(key)
    const chunk = manifest[key]
    assert.ok(chunk, `Missing manifest chunk: ${key}`)
    if (chunk.file.endsWith('.js')) {
        const data = readFileSync(new URL(`../dist/${chunk.file}`, import.meta.url))
        bytes += data.length
        compressed += gzipSync(data).length
    }
    for (const dependency of chunk.imports || []) visit(dependency)
}
const entries = Object.entries(manifest).filter(([, chunk]) => chunk.isEntry)
assert.ok(entries.length, 'Build has no entry point')
for (const [key] of entries) visit(key)
console.log(`Startup JavaScript: ${(bytes / 1000).toFixed(2)} kB; ${(compressed / 1000).toFixed(2)} kB gzip`)
assert.ok(compressed <= 150_000, 'Startup JavaScript exceeds the 150 kB gzip budget. Review eager imports before raising the budget.')

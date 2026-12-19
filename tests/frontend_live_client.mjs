// Invoke the unmodified frontend API module through the real Vite proxy.
// One JSON request on stdin, one JSON result on stdout; UTF-8 throughout.
import fs from 'node:fs'
import { createHash } from 'node:crypto'
import * as api from '../frontend/src/api.js'

const options = JSON.parse(fs.readFileSync(0, 'utf8'))
const nativeFetch = globalThis.fetch
globalThis.fetch = (path, init) => nativeFetch(new URL(path, options.base), {
  ...init, signal: init?.signal ?? AbortSignal.timeout(150000),
})
try {
  let result
  if (options.method === 'downloadArtifact') {
    // Test the real download code with a Blob sink instead of a browser save dialog.
    let blob, filename, clicked = false
    URL.createObjectURL = (value) => { blob = value; return 'blob:diagnostic' }
    URL.revokeObjectURL = () => {}
    const anchor = { click() { clicked = true; filename = this.download }, remove() {} }
    globalThis.document = { body: { appendChild() {} }, createElement() { return anchor } }
    await api.downloadArtifact(...options.args)
    const bytes = Buffer.from(await blob.arrayBuffer())
    result = { bytes: bytes.length, sha256: createHash('sha256').update(bytes).digest('hex'),
      filename, clicked, xml_root: bytes.toString('utf8').replace(/<\?.*?\?>/s, '').trim().match(/^<(\w+)/)?.[1] ?? null }
  } else result = await api[options.method](...options.args)
  process.stdout.write(JSON.stringify({ ok: true, result }))
} catch (error) {
  process.stdout.write(JSON.stringify({ ok: false, error_type: error.name, error: error.message }))
  process.exitCode = 1
}

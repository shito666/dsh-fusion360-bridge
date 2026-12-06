/**
 * File-protocol client for the DSHBridge add-in that runs inside Fusion 360.
 *
 * The add-in polls `<queueDir>/f360-bridge/inbox/*.cmd.json` every 2 seconds,
 * executes the command on Fusion's main thread and writes
 * `<queueDir>/f360-bridge/outbox/<id>.result.json`.  This module speaks exactly
 * that protocol from the Node side: atomic command writes, a single in-flight
 * request per bridge, bounded polling and diagnostics that point at the real
 * cause when Fusion does not answer.
 *
 * No Python, no shell, no external process.
 */
import { promises as fsp } from 'node:fs'
import path from 'node:path'
import { randomBytes } from 'node:crypto'

export const BRIDGE_DIR = 'f360-bridge'
export const DEFAULT_TIMEOUT_MS = 60_000
export const DEFAULT_POLL_MS = 500
export const MAX_RESULT_BYTES = 1_000_000

const ID_RE = /^[A-Za-z0-9._-]{1,120}$/

export class BridgeError extends Error {
  constructor(message, details = {}) {
    super(message)
    this.name = 'BridgeError'
    this.details = details
  }
}

export class BridgeTimeoutError extends BridgeError {
  constructor(message, details = {}) {
    super(message, details)
    this.name = 'BridgeTimeoutError'
  }
}

/** Timestamped, collision-resistant command id: `cmd-YYYYMMDD-HHMMSSmmm-xxxx`. */
export function newCommandId(now = new Date()) {
  const p = (n, w = 2) => String(n).padStart(w, '0')
  const stamp =
    `${now.getFullYear()}${p(now.getMonth() + 1)}${p(now.getDate())}-` +
    `${p(now.getHours())}${p(now.getMinutes())}${p(now.getSeconds())}${p(now.getMilliseconds(), 3)}`
  return `cmd-${stamp}-${randomBytes(2).toString('hex')}`
}

/** Resolve the workspace that the add-in uses by default. */
export function defaultQueueDir(platform = process.platform, env = process.env, home = undefined) {
  const h = home || (env.USERPROFILE || env.HOME || '')
  if (platform === 'win32') return path.join(h, 'Documents', 'deepseek-harness', 'default-workspace')
  return path.join(h, 'Documents', 'deepseek-harness', 'default-workspace')
}

export class FusionBridge {
  /**
   * @param {object} [options]
   * @param {string} [options.queueDir] workspace folder that holds `f360-bridge/`
   * @param {number} [options.timeoutMs] default per-request timeout
   * @param {number} [options.pollIntervalMs]
   * @param {number} [options.maxResultBytes]
   */
  constructor(options = {}) {
    const queueDir = options.queueDir || defaultQueueDir()
    this.queueDir = path.resolve(queueDir)
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS
    this.pollIntervalMs = options.pollIntervalMs ?? DEFAULT_POLL_MS
    this.maxResultBytes = options.maxResultBytes ?? MAX_RESULT_BYTES
    this._tail = Promise.resolve()
  }

  get root() { return path.join(this.queueDir, BRIDGE_DIR) }
  get inboxDir() { return path.join(this.root, 'inbox') }
  get outboxDir() { return path.join(this.root, 'outbox') }
  get processedDir() { return path.join(this.root, 'processed') }
  get stuckDir() { return path.join(this.root, '_stuck') }
  get logFile() { return path.join(this.root, 'bridge.log') }
  get lockFile() { return path.join(this.root, 'bridge.lock') }

  async ensureDirectories() {
    for (const dir of [this.inboxDir, this.outboxDir, this.processedDir]) {
      await fsp.mkdir(dir, { recursive: true })
    }
  }

  _commandPath(id) {
    return path.join(this.inboxDir, `${id}.cmd.json`)
  }

  _inflightPath(id) {
    return path.join(this.inboxDir, `${id}.cmd.json.inflight`)
  }

  _resultPath(id) {
    return path.join(this.outboxDir, `${id}.result.json`)
  }

  /** Write one command file atomically (temp file + rename). */
  async writeCommand(command) {
    await this.ensureDirectories()
    const id = typeof command.id === 'string' && ID_RE.test(command.id) ? command.id : newCommandId()
    const payload = { ...command, id }
    const target = this._commandPath(id)
    const tmp = path.join(this.inboxDir, `.${id}.${process.pid}.${randomBytes(3).toString('hex')}.tmp`)
    await fsp.writeFile(tmp, JSON.stringify(payload, null, 2), 'utf8')
    await fsp.rename(tmp, target)
    return payload
  }

  async readResult(id) {
    if (!ID_RE.test(id)) throw new BridgeError(`invalid command id: ${id}`)
    let raw
    try {
      raw = await fsp.readFile(this._resultPath(id), 'utf8')
    } catch (err) {
      if (err.code === 'ENOENT') return undefined
      throw err
    }
    let result
    try {
      result = JSON.parse(raw)
    } catch {
      return { id, status: 'error', output: 'result file is not valid JSON yet', raw }
    }
    if (Buffer.byteLength(raw, 'utf8') > this.maxResultBytes) {
      result.truncated = true
      result.output = String(result.output ?? '').slice(0, this.maxResultBytes)
    }
    return result
  }

  async waitFor(id, timeoutMs = this.timeoutMs) {
    const deadline = Date.now() + timeoutMs
    for (;;) {
      const result = await this.readResult(id)
      if (result) return result
      if (Date.now() >= deadline) return undefined
      await sleep(this.pollIntervalMs)
    }
  }

  /**
   * Serialize requests so the bridge never sees two commands from this
   * process at once (the add-in is serial anyway; this keeps diagnostics sane).
   */
  _locked(fn) {
    const run = this._tail.then(fn, fn)
    this._tail = run.then(() => undefined, () => undefined)
    return run
  }

  /** Send one command and wait for its result. */
  request(command, options = {}) {
    const timeoutMs = options.timeoutMs ?? this.timeoutMs
    return this._locked(async () => {
      const payload = await this.writeCommand(command)
      const result = await this.waitFor(payload.id, timeoutMs)
      if (!result) throw new BridgeTimeoutError(
        `TIMEOUT waiting ${timeoutMs} ms for ${payload.id}`,
        await this._timeoutDetails(payload.id),
      )
      return result
    })
  }

  async _timeoutDetails(id) {
    const details = { id, command: this._commandPath(id), result: this._resultPath(id) }
    details.inFlight = await exists(this._inflightPath(id))
    details.state = await this.state()
    details.hint = details.inFlight
      ? 'The add-in claimed this command but has not answered yet. Fusion may still be ' +
        'working (a cold first document can take 30 s or more). Wait longer and check ' +
        'f360_state before re-sending; do not re-run modelling work blindly with the ' +
        'same id.'
      : 'The add-in did not claim the command. Usually Fusion 360 is not running, or the ' +
        'DSHBridge add-in is not enabled (Utilities > Add-Ins > DSHBridge).'
    return details
  }

  async state() {
    const [pending, inflight, quarantined, results, raw] = await Promise.all([
      listNames(this.inboxDir, /\.cmd\.json$/),
      listNames(this.inboxDir, /\.cmd\.json\.inflight$/),
      listNames(this.stuckDir, /\.cmd\.json(\.inflight)?$/),
      listNames(this.outboxDir, /\.result\.json$/),
      this.logTail(),
    ])
    const logLines = raw.split(/\r?\n/).filter(Boolean)
    const lastLogLine = logLines.length ? logLines[logLines.length - 1] : ''
    const lock = await readText(this.lockFile)
    // A "started in Fusion" line followed by a later "stopped after" line means
    // the add-in unloaded; anything else with a live pid means it is running.
    const startedAt = raw.lastIndexOf('started in Fusion')
    const stoppedAt = raw.lastIndexOf('stopped after')
    const running = startedAt > stoppedAt
    return {
      queueDir: this.queueDir,
      running,
      lastLogLine,
      bridgePid: lock ? Number(lock.trim()) || lock.trim() : null,
      pendingCommands: pending.length,
      inFlightCommands: inflight.length,
      quarantinedCommands: quarantined.length,
      resultFiles: results.length,
    }
  }

  async lastLogLine() {
    const raw = await this.logTail()
    if (!raw) return ''
    const lines = raw.split(/\r?\n/).filter(Boolean)
    return lines.length ? lines[lines.length - 1] : ''
  }

  /** Last ~256 KB of bridge.log (enough for the last start/stop transition). */
  async logTail(limitBytes = 262_144) {
    let handle
    try {
      handle = await fsp.open(this.logFile, 'r')
      const { size } = await handle.stat()
      const start = Math.max(0, size - limitBytes)
      const buffer = Buffer.alloc(size - start)
      await handle.read(buffer, 0, buffer.length, start)
      return buffer.toString('utf8')
    } catch (err) {
      if (err.code === 'ENOENT') return ''
      throw err
    } finally {
      await handle?.close()
    }
  }

  async ping(options = {}) {
    return this.request(withoutUndefined({ action: 'ping', document: options.document }),
      { timeoutMs: options.timeoutMs })
  }

  async documents(options = {}) {
    return this.request({ action: 'documents' }, { timeoutMs: options.timeoutMs })
  }

  async exec({ code, file, document, timeoutMs }) {
    if ((code && file) || (!code && !file)) {
      throw new BridgeError('f360_exec needs exactly one of "code" or "file"')
    }
    return this.request(withoutUndefined({ action: 'exec', code, file, document }), { timeoutMs })
  }

  async exportMesh({ path: outputPath, body, document, timeoutMs }) {
    return this.request(withoutUndefined({ action: 'export', path: outputPath, body, document }), { timeoutMs })
  }

  async probe() {
    const result = await this.ping({ timeoutMs: 10_000 })
    return result
  }
}

/** Human/agent readable summary of a result file. */
export function formatResult(result) {
  const lines = [`status: ${result.status}`, `id: ${result.id}`]
  if (result.durationSec !== undefined) lines.push(`duration: ${result.durationSec}s`)
  if (result.targetDocument) lines.push(`document: ${result.targetDocument}`)
  if (result.paused !== undefined) lines.push(`paused: ${result.paused}`)
  if (result.recovered) lines.push('recovered: true (interrupted in an earlier run; never re-executed)')
  if (result.documents && Array.isArray(result.documents)) {
    lines.push('documents:')
    for (const doc of result.documents) {
      const name = typeof doc === 'string' ? doc : doc.name
      const active = typeof doc === 'object' && doc.active
      lines.push(`  ${active ? '* ' : '  '}${name}`)
    }
  }
  const output = String(result.output ?? '').trim()
  if (output) {
    lines.push('--- output ---')
    lines.push(output.length > 8_000 ? `${output.slice(0, 8_000)}\n… (truncated)` : output)
  }
  // dsh_emit(**kwargs) values are the structured answer most scripts rely on;
  // they arrive in the `emit` field and would otherwise be invisible to the agent.
  if (result.emit && typeof result.emit === 'object' && Object.keys(result.emit).length > 0) {
    lines.push('--- emit ---')
    const emit = JSON.stringify(result.emit, null, 2)
    lines.push(emit.length > 8_000 ? `${emit.slice(0, 8_000)}\n… (truncated)` : emit)
  }
  if (result.error) {
    lines.push('--- error ---')
    lines.push(String(result.error))
  }
  return lines.join('\n')
}

export function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function withoutUndefined(obj) {
  const out = {}
  for (const [key, value] of Object.entries(obj)) {
    if (value !== undefined) out[key] = value
  }
  return out
}

async function listNames(dir, pattern) {
  try {
    const names = await fsp.readdir(dir)
    return names.filter((name) => pattern.test(name))
  } catch (err) {
    if (err.code === 'ENOENT') return []
    throw err
  }
}

async function readText(file) {
  try {
    return await fsp.readFile(file, 'utf8')
  } catch (err) {
    if (err.code === 'ENOENT') return ''
    throw err
  }
}

async function exists(file) {
  try {
    await fsp.access(file)
    return true
  } catch {
    return false
  }
}

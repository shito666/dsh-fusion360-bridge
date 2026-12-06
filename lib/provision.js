/**
 * Provision the DSHBridge add-in into the folder Fusion 360 loads user
 * add-ins from, and locate the Fusion executable.
 *
 * Host plugin code runs in-process, outside the workspace sandbox, so plain
 * `node:fs` writes to %APPDATA% are allowed here.
 */
import { promises as fsp } from 'node:fs'
import path from 'node:path'
import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'

export const ADDIN_NAME = 'DSHBridge'
export const ADDIN_FILES = ['DSHBridge.py', 'DSHBridge.manifest', 'bridge_core.py']
export const ADDIN_SOURCE_DIR = fileURLToPath(new URL('../addin/', import.meta.url))

export function userAddinsRoot(env = process.env) {
  return path.join(env.APPDATA || path.join(env.USERPROFILE || '', 'AppData', 'Roaming'),
    'Autodesk', 'Autodesk Fusion 360', 'API', 'AddIns')
}

export function installedAddinDir(env = process.env) {
  return path.join(userAddinsRoot(env), ADDIN_NAME)
}

/** `%LOCALAPPDATA%\Autodesk\webdeploy\production\*` (newest first). */
export async function webdeployProductions(env = process.env) {
  const root = path.join(env.LOCALAPPDATA || path.join(env.USERPROFILE || '', 'AppData', 'Local'),
    'Autodesk', 'webdeploy', 'production')
  let entries = []
  try {
    entries = await fsp.readdir(root, { withFileTypes: true })
  } catch (err) {
    if (err.code === 'ENOENT') return []
    throw err
  }
  const dirs = []
  for (const entry of entries) {
    if (!entry.isDirectory()) continue
    const dir = path.join(root, entry.name)
    if (await fileExists(path.join(dir, 'Fusion360.exe'))) dirs.push(dir)
  }
  return dirs
}

/** Newest installed Fusion360.exe, or undefined when Fusion is not installed. */
export async function findFusionExe(env = process.env) {
  const dirs = await webdeployProductions(env)
  return dirs.length ? path.join(dirs[dirs.length - 1], 'Fusion360.exe') : undefined
}

export async function internalAddinDir(env = process.env) {
  const dirs = await webdeployProductions(env)
  return dirs.length ? path.join(dirs[dirs.length - 1], 'API', 'InternalAddins', ADDIN_NAME) : undefined
}

export async function manifestVersion(sourceDir = ADDIN_SOURCE_DIR) {
  try {
    const text = await fsp.readFile(path.join(sourceDir, 'DSHBridge.manifest'), 'utf8')
    const match = /"version"\s*:\s*"([^"]+)"/.exec(text)
    return match ? match[1] : undefined
  } catch {
    return undefined
  }
}

export async function sha256File(file) {
  const hash = createHash('sha256')
  hash.update(await fsp.readFile(file))
  return hash.digest('hex')
}

/**
 * Copy the bundled add-in into Fusion's user AddIns folder when it differs.
 * @returns {Promise<{targetDir: string, version?: string, changed: string[], skipped: boolean}>}
 */
export async function provisionAddin(options = {}) {
  const sourceDir = options.sourceDir || ADDIN_SOURCE_DIR
  const targetDir = options.targetDir || installedAddinDir()
  const force = Boolean(options.force)
  const version = await manifestVersion(sourceDir)
  const changed = []
  await fsp.mkdir(targetDir, { recursive: true })
  for (const name of ADDIN_FILES) {
    const src = path.join(sourceDir, name)
    const dst = path.join(targetDir, name)
    const [a, b] = await Promise.all([sha256File(src), fileExists(dst) ? sha256File(dst) : ''])
    if (force || a !== b) {
      await fsp.copyFile(src, dst)
      changed.push(name)
    }
  }
  // A stale __pycache__ can shadow patched sources; Fusion rewrites it on load.
  // Only touch it when sources actually changed.
  if (changed.length > 0) {
    const pycache = path.join(targetDir, '__pycache__')
    if (await fileExists(pycache)) {
      await fsp.rm(pycache, { recursive: true, force: true })
    }
    await fsp.writeFile(
      path.join(targetDir, '.dsh-provision.json'),
      JSON.stringify({ version, files: ADDIN_FILES, provisionedAt: new Date().toISOString() }, null, 2),
      'utf8',
    )
  }
  return { targetDir, version, changed, skipped: changed.length === 0 }
}

export async function provisionState(targetDir = installedAddinDir()) {
  const state = { installed: false, version: undefined, files: {}, sourceVersion: await manifestVersion() }
  const marker = await readJson(path.join(targetDir, '.dsh-provision.json'))
  if (marker) {
    state.version = marker.version
    state.provisionedAt = marker.provisionedAt
  }
  // Without a marker (e.g. provisioned by hand or by an older version), fall
  // back to the manifest that is actually installed.
  state.version ??= await manifestVersion(targetDir)
  for (const name of ADDIN_FILES) {
    const file = path.join(targetDir, name)
    if (await fileExists(file)) {
      state.installed = true
      state.files[name] = true
    } else {
      state.files[name] = false
    }
  }
  return state
}

async function readJson(file) {
  try {
    return JSON.parse(await fsp.readFile(file, 'utf8'))
  } catch {
    return undefined
  }
}

async function fileExists(file) {
  try {
    await fsp.access(file)
    return true
  } catch {
    return false
  }
}

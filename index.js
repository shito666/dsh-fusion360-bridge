/**
 * dsh-fusion360-bridge — a DeepSeek Harness Host bundle that lets agents drive
 * Autodesk Fusion 360.
 *
 * The bundle ships the DSHBridge Fusion add-in, provisions it into Fusion's
 * user AddIns folder on first use, and registers `f360_*` tools that speak a
 * file-based command protocol with the running add-in. No Python, no manual
 * JSON writing, no second server.
 */
import { spawn } from 'node:child_process'
import { existsSync, readFileSync, mkdirSync } from 'node:fs'
import { dirname, isAbsolute, join } from 'node:path'
import { FusionBridge, formatResult, defaultQueueDir } from './lib/fusion.js'
import {
  ADDIN_SOURCE_DIR,
  findFusionExe,
  installedAddinDir,
  manifestVersion,
  provisionAddin,
  provisionState,
} from './lib/provision.js'

export const name = 'dsh-fusion360-bridge'
export const inject = ['tools']

const NOT_RUNNING_HINT =
  'The bridge add-in did not answer. In Fusion 360 make sure the DSHBridge add-in is ' +
  'enabled: Utilities > Add-Ins (or Shift+S) > Add-Ins tab > DSHBridge > Run. ' +
  'If Fusion is not running, start it with f360_launch_fusion or launch it yourself; ' +
  'the add-in then starts automatically. First document creation after a cold start ' +
  'can take 30-60 s, so wait and retry f360_ping before assuming a failure.'

/**
 * Compile the author-facing parameter map into a plain JSON Schema object.
 * Kept local so this Host-only bundle imports nothing from the Harness: a bundle
 * installed from a workspace directory resolves modules from that directory,
 * where the Harness packages are not available.
 */
function compileParameters(parameters = {}) {
  const properties = {}
  const required = []
  for (const [key, spec] of Object.entries(parameters)) {
    const node = { type: spec.type }
    if (spec.description) node.description = spec.description
    if (spec.enum) node.enum = [...spec.enum]
    properties[key] = node
    if (spec.required === true) required.push(key)
  }
  const schema = { type: 'object', properties, additionalProperties: false }
  if (required.length > 0) schema.required = required
  return schema
}

function validateArguments(parameters, args) {
  const violations = []
  if (args === null || typeof args !== 'object' || Array.isArray(args)) {
    return ['expected a JSON object argument map']
  }
  for (const [key, spec] of Object.entries(parameters)) {
    const value = args[key]
    if (value === undefined || value === null) {
      if (spec.required === true) violations.push(`${key} is required`)
      continue
    }
    const valid =
      spec.type === 'string' ? typeof value === 'string'
        : spec.type === 'number' ? typeof value === 'number' && Number.isFinite(value)
          : spec.type === 'integer' ? Number.isInteger(value)
            : spec.type === 'boolean' ? typeof value === 'boolean'
              : true
    if (!valid) violations.push(`${key} must be ${spec.type}`)
  }
  const known = new Set(Object.keys(parameters))
  for (const key of Object.keys(args)) {
    if (!known.has(key)) violations.push(`unknown argument "${key}"`)
  }
  return violations
}

/** Minimal local equivalent of the Harness `defineTool` helper (no imports). */
function defineTool(options) {
  return {
    name: options.name,
    description: options.description,
    parameters: compileParameters(options.parameters),
    output: {
      schema: options.output.schema,
      render: options.output.render,
    },
    async execute(args) {
      const violations = validateArguments(options.parameters ?? {}, args ?? {})
      if (violations.length > 0) throw new Error(`invalid arguments: ${violations.join('; ')}`)
      return options.execute(args ?? {})
    },
  }
}

/**
 * @param {object} ctx cordis context
 * @param {object} [config] bundle row config
 */
export function apply(ctx, config = {}) {
  const queueDir = config.queueDir || defaultQueueDir()
  const timeoutMs = Number.isFinite(config.timeoutMs) ? config.timeoutMs : 60_000
  const autoProvision = config.autoProvision !== false
  // Safety switches. Conservative defaults: cloud documents, closing documents,
  // overwriting export files and launching Fusion are all user opt-ins.
  const allowCloudDocuments = config.allowCloudDocuments === true
  const allowCloseDocuments = config.allowCloseDocuments === true
  const allowOverwriteExport = config.allowOverwriteExport === true
  const allowLaunchFusion = config.allowLaunchFusion !== false
  const bridge = new FusionBridge({ queueDir, timeoutMs })

  let provisionError
  let lastProvision

  async function ensureAddin(force = false) {
    if (!autoProvision && !force) return provisionState()
    try {
      lastProvision = await provisionAddin({ force })
      provisionError = undefined
    } catch (error) {
      provisionError = error instanceof Error ? error.message : String(error)
    }
    return provisionState()
  }

  async function addinSummary() {
    const state = await provisionState()
    const sourceVersion = await manifestVersion()
    return { ...state, sourceVersion, provisionError }
  }

  async function stateText() {
    let state
    try {
      state = await bridge.state()
    } catch (error) {
      state = { error: error instanceof Error ? error.message : String(error) }
    }
    const addin = await addinSummary()
    const exe = await findFusionExe()
    const lines = ['Fusion 360 bridge']
    lines.push(`queue dir: ${queueDir}`)
    if (state.error) {
      lines.push(`bridge: error reading state — ${state.error}`)
    } else {
      lines.push(`bridge: ${state.running ? 'running' : 'not running (add-in unloaded or Fusion closed)'}`)
      lines.push(`bridge pid: ${state.bridgePid ?? '(none)'}`)
      lines.push(`pending: ${state.pendingCommands}  in-flight: ${state.inFlightCommands}  ` +
        `quarantined: ${state.quarantinedCommands}  result files: ${state.resultFiles}`)
      lines.push(`last log: ${state.lastLogLine || '(empty)'}`)
    }
    lines.push('')
    lines.push(`add-in installed: ${addin.installed ? `yes (v${addin.version ?? '?'})` : 'no'} ` +
      `at ${installedAddinDir()}`)
    lines.push(`add-in bundled version: ${addin.sourceVersion ?? '?'} (source: ${ADDIN_SOURCE_DIR})`)
    if (addin.provisionError) lines.push(`provision error: ${addin.provisionError}`)
    lines.push(`fusion executable: ${exe ?? '(not found)'}`)
    if (state.error || !state.running) {
      lines.push(NOT_RUNNING_HINT)
    }
    return lines.join('\n')
  }

  function resultText(result) {
    return formatResult(result)
  }

  function bridgeTimeout(seconds, fallback) {
    return Number.isFinite(seconds) && seconds > 0 ? Math.round(seconds * 1000) : fallback
  }

  // Best-effort guards for f360_exec. They are not a sandbox: a script that goes
  // through `adsk.core.Application.get()` can bypass them. They exist so the
  // conservative defaults catch accidents (touching a cloud document, dropping
  // unsaved work) instead of surprising a new user.
  const DOCUMENTS_SNAPSHOT = [
    '_dsh_open_documents = set()',
    'for _dsh_index in range(app.documents.count):',
    '    _dsh_doc = app.documents.item(_dsh_index)',
    '    if _dsh_doc is not None:',
    '        _dsh_open_documents.add(_dsh_doc.name)',
  ].join('\n')

  const CLOUD_GUARD = [
    '_dsh_active = app.activeDocument',
    'if _dsh_active is not None and getattr(_dsh_active, "dataFile", None) is not None:',
    '    raise RuntimeError(',
    '        "cloud documents are disabled by config allowCloudDocuments=false; "',
    '        "open a local design or enable the switch")',
  ].join('\n')

  const CLOSE_GUARD = [
    '_dsh_remaining = set()',
    'for _dsh_index in range(app.documents.count):',
    '    _dsh_doc = app.documents.item(_dsh_index)',
    '    if _dsh_doc is not None:',
    '        _dsh_remaining.add(_dsh_doc.name)',
    '_dsh_closed = sorted(_dsh_open_documents - _dsh_remaining)',
    'if _dsh_closed:',
    '    raise RuntimeError(',
    '        "command closed document(s) %s; closing is disabled by config "',
    '        "allowCloseDocuments=false" % (_dsh_closed,))',
  ].join('\n')

  function guardExecSource(source) {
    if (allowCloudDocuments && allowCloseDocuments) return source
    const parts = []
    if (!allowCloseDocuments) parts.push(DOCUMENTS_SNAPSHOT)
    if (!allowCloudDocuments) parts.push(CLOUD_GUARD)
    parts.push(source)
    if (!allowCloseDocuments) parts.push(CLOSE_GUARD)
    return parts.join('\n')
  }

  function readExecFile(execFile) {
    const resolved = isAbsolute(execFile) ? execFile : join(queueDir, execFile)
    return readFileSync(resolved, 'utf8')
  }

  const tools = [
    defineTool({
      name: 'f360_state',
      description:
        'Inspect the Fusion 360 bridge: whether Fusion/the DSHBridge add-in is running, queue ' +
        'directories, in-flight and quarantined command counts, the last bridge log line, the ' +
        'installed add-in version, and the detected Fusion executable.',
      parameters: {},
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute() {
        return stateText()
      },
    }),

    defineTool({
      name: 'f360_ping',
      description:
        'Check that the DSHBridge add-in inside Fusion 360 answers, and report the Fusion ' +
        'version, the active document, and the open documents. Pass "document" to only check ' +
        'whether a specific document is open and reachable.',
      parameters: {
        document: {
          type: 'string',
          description: 'Optional document name that must be open in Fusion.',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args) {
        try {
          const result = await bridge.ping({ document: args.document, timeoutMs: 15_000 })
          return resultText(result)
        } catch (error) {
          throw new Error(`${error instanceof Error ? error.message : String(error)}\n\n${NOT_RUNNING_HINT}`)
        }
      },
    }),

    defineTool({
      name: 'f360_documents',
      description:
        'List the documents currently open in Fusion 360 and mark the active one. Use this ' +
        'before modelling so a command targets the intended document.',
      parameters: {},
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute() {
        const result = await bridge.documents({ timeoutMs: 15_000 })
        return resultText(result)
      },
    }),

    defineTool({
      name: 'f360_exec',
      description:
        'Execute Python inside Fusion 360 against the active document. Pass exactly one of ' +
        '"code" (a Python snippet) or "file" (a .py file path, absolute or relative to the ' +
        'workspace). Available names inside the snippet include app, ui, adsk, core, fusion, ' +
        'design, root, dsh_emit(key=value, ...) to return JSON, dsh_body()/dsh_component() helpers, and ' +
        'dsh_bbox(body). Pass "document" to activate a specific open document first; commands ' +
        'run serially on Fusion\'s main thread. Emit a small JSON summary (dsh_emit) instead of ' +
        'printing walls of numbers.',
      parameters: {
        code: {
          type: 'string',
          description: 'Python source executed inside Fusion (equivalent to --code).',
        },
        file: {
          type: 'string',
          description: 'Path to a Python script executed inside Fusion (equivalent to --file).',
        },
        document: {
          type: 'string',
          description: 'Optional document name to activate before executing.',
        },
        timeoutSec: {
          type: 'number',
          description: 'Seconds to wait for a result (default 120).',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args) {
        const hasCode = typeof args.code === 'string' && args.code.trim().length > 0
        const hasFile = typeof args.file === 'string' && args.file.trim().length > 0
        if (hasCode === hasFile) {
          throw new Error('f360_exec needs exactly one of "code" or "file"')
        }
        let source
        if (hasCode) {
          source = args.code
        } else {
          try {
            source = readExecFile(args.file)
          } catch (error) {
            throw new Error(
              `cannot read script file "${args.file}": ${error instanceof Error ? error.message : String(error)}`,
            )
          }
        }
        const result = await bridge.exec({
          code: guardExecSource(source),
          document: args.document,
          timeoutMs: bridgeTimeout(args.timeoutSec, 120_000),
        })
        return resultText(result)
      },
    }),

    defineTool({
      name: 'f360_export',
      description:
        'Export the active Fusion 360 document (or a named body) to a file, for example a ' +
        '.step or .f3d path understood by Fusion\'s export manager.',
      parameters: {
        path: {
          type: 'string',
          required: true,
          description: 'Absolute output path, e.g. C:\\work\\part.step',
        },
        body: {
          type: 'string',
          description: 'Optional body name to export instead of the whole design.',
        },
        document: {
          type: 'string',
          description: 'Optional document name to activate before exporting.',
        },
        timeoutSec: {
          type: 'number',
          description: 'Seconds to wait for a result (default 120).',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args) {
        const resolved = isAbsolute(args.path) ? args.path : join(queueDir, args.path)
        if (!allowOverwriteExport && existsSync(resolved)) {
          throw new Error(
            `refusing to overwrite existing file "${resolved}". Set config.allowOverwriteExport=true ` +
              'or choose a new output name.',
          )
        }
        mkdirSync(dirname(resolved), { recursive: true })
        const result = await bridge.exportMesh({
          path: resolved,
          body: args.body,
          document: args.document,
          timeoutMs: bridgeTimeout(args.timeoutSec, 120_000),
        })
        return resultText(result)
      },
    }),

    defineTool({
      name: 'f360_provision_addin',
      description:
        'Copy the bundled DSHBridge add-in into Fusion\'s user AddIns folder and report the ' +
        'installed version. Run this after updating the bundle; restart Fusion afterwards so ' +
        'the new add-in code loads.',
      parameters: {
        force: {
          type: 'boolean',
          description: 'Rewrite the files even when their hashes already match.',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args) {
        const state = await ensureAddin(args.force === true)
        const lines = [
          `target: ${installedAddinDir()}`,
          `installed: ${state.installed ? 'yes' : 'no'}`,
          `version: ${state.version ?? '(unknown)'}`,
          lastProvision
            ? `changed files: ${lastProvision.changed.length > 0 ? lastProvision.changed.join(', ') : 'none'}`
            : undefined,
          provisionError ? `error: ${provisionError}` : undefined,
          'Restart Fusion 360 if the add-in was already loaded, then check f360_state.',
        ].filter((line) => line !== undefined)
        return lines.join('\n')
      },
    }),

    defineTool({
      name: 'f360_launch_fusion',
      description:
        'Launch Autodesk Fusion 360 in the background and wait until the DSHBridge add-in ' +
        'answers. Use when Fusion is not running yet.',
      parameters: {
        waitSec: {
          type: 'number',
          description: 'How long to wait for the bridge to answer (default 180).',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      async execute(args) {
        if (!allowLaunchFusion) {
          throw new Error(
            'launching Fusion 360 is disabled by config allowLaunchFusion=false. Start Fusion ' +
              'yourself, or enable the switch.',
          )
        }
        const exe = config.fusionExe || (await findFusionExe())
        if (!exe) {
          throw new Error('Fusion 360 executable not found under %LOCALAPPDATA%\\Autodesk\\' +
            'webdeploy\\production. Install Fusion 360 or set config.fusionExe.')
        }
        const child = spawn(exe, [], { detached: true, stdio: 'ignore', windowsHide: false })
        child.unref()
        await ensureAddin(false)
        const deadline = Date.now() + bridgeTimeout(args.waitSec, 180_000)
        let last
        while (Date.now() < deadline) {
          try {
            const result = await bridge.ping({ timeoutMs: 5_000 })
            if (result.status === 'ok') {
              return `Fusion started and the bridge is answering.\n\n${resultText(result)}`
            }
            last = result
          } catch (error) {
            last = error instanceof Error ? error.message : String(error)
          }
          await new Promise((resolve) => setTimeout(resolve, 3_000))
        }
        return `Fusion was launched from ${exe}, but the bridge did not answer in time.\n` +
          `Last result: ${typeof last === 'string' ? last : JSON.stringify(last)}\n\n${NOT_RUNNING_HINT}`
      },
    }),
  ]

  for (const tool of tools) ctx.tools.register(tool)
}

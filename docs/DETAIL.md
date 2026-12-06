# Fusion 360 bridge

Drive a running **Autodesk Fusion 360** session from DeepSeek Harness: sketch, extrude, fillet,
chamfer, build surfaces, measure, and export — all through regular tool calls.

## What it adds

This bundle provisions the `DSHBridge` add-in into Fusion's user AddIns folder and registers
seven tools:

- `f360_state` — bridge health, queue paths, pending and in-flight commands, add-in version.
- `f360_ping` — confirm Fusion answers, and optionally that a document is open.
- `f360_documents` — list open documents and mark the active one.
- `f360_exec` — execute Python in Fusion, optionally targeting a specific open document.
- `f360_export` — export the active document or a body to a new file.
- `f360_provision_addin` — refresh the bundled add-in on disk.
- `f360_launch_fusion` — start Fusion and wait for the bridge.

## Permissions and safety defaults

The agent runs code inside **your** Fusion session with your account, so the bundle ships with
conservative defaults:

| Capability | Default | Config key |
| --- | --- | --- |
| Act on a cloud (`dataFile`-backed) document | **refused** | `allowCloudDocuments: true` to opt in |
| Command that closes an open document | **refused** (guarded pre/post script) | `allowCloseDocuments: true` to opt in |
| `f360_export` overwriting an existing file | **refused** | `allowOverwriteExport: true` to opt in |
| `f360_launch_fusion` starting Fusion | allowed | `allowLaunchFusion: false` to disable |

These are best-effort guards, **not a sandbox** — code that calls
`adsk.core.Application.get()` directly can bypass them. Model in a document you can afford to
lose. The plugin makes no network requests and collects no telemetry; see the README section
"Read this before installing" and [SECURITY.md](../SECURITY.md).

## Requirements

- Windows with Autodesk Fusion 360 installed.
- The DSHBridge add-in run once in **Utilities > Add-Ins** — Fusion offers no supported external
  way to start it, and it is installed with `runOnStartup: false` so it never starts by itself.
  Tick **Run on Startup** for it in the same dialog to skip the manual step on later launches.
- DeepSeek Harness `>= 0.2.2-rc.5 < 0.3.0`. No Python is needed on the host: code runs in
  Fusion's own embedded interpreter.

## Quick start

1. Open a document in Fusion 360.
2. Call `f360_state`, then `f360_ping`.
3. Call `f360_exec` with a Python snippet; return structured data with `dsh_emit(key=value, ...)`.

## Limitations

- Commands run serially on Fusion's main thread; long modelling operations can outlast a tool
  timeout, so check `f360_state` for in-flight commands before retrying.
- With several documents open, pass the `document` argument so a command fails instead of acting
  on the wrong document.
- Windows-only. The bridge is not affiliated with Autodesk.

Full documentation: see the package README.

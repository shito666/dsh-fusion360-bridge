# Security policy

## What this plugin is, security-wise

`dsh-fusion360-bridge` lets an AI agent execute Python **inside your running Fusion 360 session**,
with your Fusion account. The add-in runs the code on Fusion's own main thread through the Fusion
API. This has consequences you should accept before installing:

- Code executed through `f360_exec` runs with **your** Fusion permissions. It can read, modify, and
  export any design you can open in that session, including documents on a signed-in cloud hub.
- The add-in's safety switches (`allowCloudDocuments`, `allowCloseDocuments`,
  `allowOverwriteExport`) are **best-effort guards, not a sandbox**. Direct use of
  `adsk.core.Application.get()` bypasses them.
- Closing a document through the Fusion API can discard unsaved changes. Fusion has no
  cross-API undo.
- Code run inside Fusion can make network requests. If you run the agent on content you do not
  trust, expect prompt-injection risk; keeping Fusion offline while working removes most of it.

The plugin itself does not phone home: it makes no network requests and collects no telemetry.
Command, result and log files are written only under `queueDir/f360-bridge/`.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Instead:

1. Open a private security advisory on the GitHub repository, or
2. Email the maintainer listed in `package.json` with:
   - affected version (`f360_state` output),
   - Harness version and Fusion build,
   - a minimal reproduction (snippet that runs through `f360_exec`),
   - impact: what an attacker could do with the flaw.

You can expect an acknowledgement within a few days and a fix or mitigation in the next release.
Please give the maintainer a reasonable window before public disclosure.

## Supported versions

Only the latest published release receives security fixes. Because Fusion changes its API between
releases, always confirm the current Fusion version against the tested versions in the README.

# -*- coding: utf-8 -*-
"""DSHBridge core: a file-driven command bridge that runs inside Autodesk Fusion 360.

Protocol
--------
Command files  : {workspace}\\f360-bridge\\inbox\\*.cmd.json
Result files   : {workspace}\\f360-bridge\\outbox\\*.result.json
Bridge log     : {workspace}\\f360-bridge\\bridge.log

A command file holds either one command object or a list of them:

    {"id": "outbox-0001", "action": "exec", "code": "print(1+1)"}
    {"id": "outbox-0002", "action": "save_as", "path": "...\\a.step"}
    {"id": "outbox-0003", "action": "ping"}
    {"id": "outbox-0004", "action": "quit"}

Everything the command prints, plus ``emit`` values, the environment snapshot
and any traceback, is written back into a matching ``*.result.json``.

This module must only be imported from inside Fusion's embedded Python
interpreter, because ``adsk`` exists nowhere else.
"""

import ast
import builtins
import json
import os
import sys
import tempfile
import threading
import time
import types
import traceback
from datetime import datetime

PLUGIN_VERSION = '1.6.1'
TIMER_INTERVAL_SECONDS = 2.0
MAX_INLINE_OUTPUT = 60000
CUSTOM_EVENT_ID = 'DSHBridgePump'

# Fusion runs this add-in outside the DSH sandbox, so the absolute fallback is safe.
_WORKSPACE_FALLBACK = os.path.join(
    os.path.expanduser('~'), 'Documents', 'deepseek-harness', 'default-workspace')

_LOG_PATH = None

_APP = None
_UI = None
_QUEUE = None
_TIMER = None
_TIMER_HANDLER = None
_PAUSED = False
_STOPPING = False
_LAUNCHED_AT = time.time()
_EXEC_COUNT = 0
_LAST_RESULT_ID = None

# Guards the process-wide stdout/stderr swap performed for every command.
_EXEC_LOCK = threading.RLock()


# ---------------------------------------------------------------- utilities

def _workspace():
    env = os.environ.get('DSH_F360_WORKSPACE')
    if env:
        return env
    return _WORKSPACE_FALLBACK


def _require_dir(path):
    if not os.path.isdir(path):
        os.makedirs(path)
    return path


def _bridge_root():
    return _require_dir(os.path.join(_workspace(), 'f360-bridge'))


def _inbox_dir():
    return _require_dir(os.path.join(_bridge_root(), 'inbox'))


def _outbox_dir():
    return _require_dir(os.path.join(_bridge_root(), 'outbox'))


def _processed_dir():
    return _require_dir(os.path.join(_bridge_root(), 'processed'))


def _stuck_dir():
    """Quarantine for command files that could not be answered + archived normally."""
    return _require_dir(os.path.join(_bridge_root(), '_stuck'))


def _log_file():
    return os.path.join(_bridge_root(), 'bridge.log')


def log(message):
    """Append to the bridge log, falling back to a temp file when the workspace
    is not writable. Failures go to stderr and are never raised."""
    line = '%s  %s' % (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), message)
    errors = []
    for path in (_log_file(), _fallback_log_file()):
        try:
            handle = open(path, 'a', encoding='utf-8')
            try:
                handle.write(line + '\n')
            finally:
                handle.close()
            return
        except Exception as exc:
            errors.append('%s (%s)' % (path, exc))
    try:
        sys.stderr.write('DSHBridge log failed: %s\n' % '; '.join(errors))
    except Exception:
        pass


def _fallback_log_file():
    """A log path that does not depend on the DSH workspace being writable."""
    return os.path.join(tempfile.gettempdir(), 'dshbridge.log')


def _now_iso():
    return datetime.now().isoformat(timespec='seconds')


def _write_text(path, text):
    """Write atomically so the poller never reads a half-written file."""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as handle:
        handle.write(text)
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass
    os.replace(tmp, path)


def _write_json(path, data):
    _write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def _decode(value):
    """Repair strings Fusion returns with mangled code points.

    Fusion hands back UTF-8 bytes decoded as latin-1 for some locale strings
    (e.g. "无标题" arrives as "æ\x97\xa0æ\xa0\x87é¢\x98"). Re-encoding as latin-1
    and decoding as UTF-8 restores the original when that is the case.
    """
    if not isinstance(value, str):
        return value
    try:
        repaired = value.encode('latin-1').decode('utf-8')
        return repaired
    except Exception:
        return value


def _jsonable(value, depth=0):
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, float) and (value != value or value in (float('inf'), float('-inf'))):
            return str(value)
        return value
    if depth > 5:
        return '<max-depth:%s>' % type(value).__name__
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item, depth + 1) for item in value]
    if isinstance(value, dict):
        return dict((str(key), _jsonable(item, depth + 1)) for key, item in value.items())
    for attr in ('asArray', 'value', 'name', 'objectType'):
        member = getattr(value, attr, None)
        if callable(member):
            try:
                return _jsonable(member(), depth + 1)
            except Exception:
                continue
    return '<%s>' % type(value).__name__


def timestamp_for_filename():
    return datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3]


# ------------------------------------------------------------ api injection

def _import_adsk():
    import adsk.core
    import adsk.fusion
    return adsk.core, adsk.fusion


def _snapshot_environment():
    """Best-effort read-only snapshot of the active design."""
    try:
        core, fusion = _import_adsk()
    except Exception as exc:
        return {'error': 'cannot import adsk inside bridge snapshot: %s' % exc}

    snapshot = {}
    try:
        doc = _APP.activeDocument
        snapshot['document'] = _decode(getattr(doc, 'name', None))
        try:
            snapshot['documentPath'] = doc.dataFile.path if doc.dataFile else None
        except Exception:
            snapshot['documentPath'] = None
        snapshot['isSaved'] = bool(doc.isSaved)
    except Exception as exc:
        snapshot['document'] = '<error: %s>' % exc

    try:
        design = fusion.Design.cast(_APP.activeProduct)
    except Exception as exc:
        return dict(snapshot, designError=str(exc))

    if not design:
        snapshot['product'] = 'not a Fusion design (no active design)'
        return snapshot

    snapshot['product'] = design.productType
    try:
        units = design.unitsManager
        snapshot['units'] = units.defaultLengthUnits
    except Exception:
        pass

    try:
        root = design.rootComponent
        snapshot['component'] = _decode(root.name)
        # Fusion's Component exposes bRepBodies; 'bodies' does not exist there.
        bodies = getattr(root, 'bRepBodies', None) or getattr(root, 'bodies', None)
        snapshot['bodies'] = bodies.count if bodies is not None else None
        snapshot['occurrences'] = root.occurrences.count
        snapshot['sketches'] = root.sketches.count
        snapshot['features'] = root.features.count
        volume = 0.0
        if bodies is not None:
            for index in range(bodies.count):
                body = bodies.item(index)
                try:
                    if body.isSolid:
                        volume += float(body.volume)
                except Exception:
                    pass
        snapshot['volumeCm3'] = round(volume, 6)
    except Exception as exc:
        snapshot['componentError'] = str(exc)

    return snapshot


def _open_documents():
    """Every open document handle, in the order Fusion lists them."""
    documents = []
    try:
        collection = _APP.documents
        for index in range(collection.count):
            try:
                documents.append(collection.item(index))
            except Exception:
                continue
    except Exception:
        pass
    return documents


def _document_summaries():
    """Names and flags of every open document (read-only; safe to call anywhere)."""
    try:
        active_name = _APP.activeDocument.name
    except Exception:
        active_name = None
    summaries = []
    for doc in _open_documents():
        summary = {}
        try:
            summary['name'] = _decode(doc.name)
        except Exception as exc:
            summary['name'] = '<error: %s>' % exc
        summary['active'] = bool(summary['name'] == active_name)
        for attr in ('isSaved', 'isModified'):
            try:
                summary[attr] = bool(getattr(doc, attr))
            except Exception:
                pass
        try:
            summary['documentType'] = _decode(doc.objectType)
        except Exception:
            pass
        summaries.append(summary)
    return summaries


def _activate_target_document(command):
    """Switch Fusion to the document a command is addressed to.

    Returns the requested document name, or ``None`` when the command does not
    name one (legacy behaviour: whatever document happens to be active).

    It raises instead of falling back to the active document: a command meant for
    document A must never be applied to document B just because B was in front
    when the command was picked up. Fusion exposes no setter for
    ``Application.activeDocument``; ``Document.activate()`` is the supported way.
    """
    name = command.get('document')
    if name is None:
        return None
    if not isinstance(name, str) or not name.strip():
        raise RuntimeError("'document' must be a non-empty document name string")
    wanted = name.strip()

    active = getattr(_APP, 'activeDocument', None)
    try:
        if active is not None and active.name == wanted:
            return wanted
    except Exception:
        pass

    match = None
    for doc in _open_documents():
        try:
            if doc.name == wanted:
                match = doc
                break
        except Exception:
            continue
    if match is None:
        names = [summary.get('name') or '?' for summary in _document_summaries()]
        raise RuntimeError(
            'target document %r is not open. Open documents: %s. Open it first, '
            'or omit "document" to use the active document.'
            % (wanted, ', '.join(names) if names else '<none>'))
    try:
        match.activate()
    except Exception as exc:
        raise RuntimeError('cannot activate document %r: %s' % (wanted, exc))
    try:
        now = _APP.activeDocument.name
    except Exception:
        now = None
    if now != wanted:
        raise RuntimeError(
            'activation of %r did not take effect (active document is %r)'
            % (wanted, now))
    return wanted


def _bounding_box(data):
    """Bounding box of the bodies listed by ``data`` (defaults to the active design)."""
    core, fusion = _import_adsk()
    bodies = []

    request = data.get('bodies')
    if request == 'selection' or (isinstance(request, str) and request.startswith('selection')):
        if not _UI:
            raise RuntimeError('no user interface available for selection')
        selection = _UI.activeSelections
        for index in range(selection.count):
            body = fusion.BRepBody.cast(selection.item(index).entity)
            if body:
                bodies.append(body)

    if not bodies:
        design = fusion.Design.cast(_APP.activeProduct)
        if not design:
            return {'bodies': [], 'count': 0, 'note': 'no active Fusion design'}
        root = design.rootComponent
        all_bodies = request in (None, 'all', 'design')
        if all_bodies:
            for index in range(root.bodies.count):
                bodies.append(root.bodies.item(index))
            for occurrence_index in range(root.occurrences.count):
                occurrence = root.occurrences.item(occurrence_index)
                for index in range(occurrence.bRepBodies.count):
                    bodies.append(occurrence.bRepBodies.item(index))

    entries = []
    low = [None, None, None]
    high = [None, None, None]
    for body in bodies:
        box = body.boundingBox
        entry = {
            'name': body.name,
            'min': [round(float(v), 6) for v in (box.minPoint.x, box.minPoint.y, box.minPoint.z)],
            'max': [round(float(v), 6) for v in (box.maxPoint.x, box.maxPoint.y, box.maxPoint.z)],
        }
        entry['size'] = [round(entry['max'][axis] - entry['min'][axis], 6) for axis in range(3)]
        entries.append(entry)
        for axis in range(3):
            low[axis] = entry['min'][axis] if low[axis] is None else min(low[axis], entry['min'][axis])
            high[axis] = entry['max'][axis] if high[axis] is None else max(high[axis], entry['max'][axis])
    return {
        'bodies': entries,
        'count': len(entries),
        'min': low,
        'max': high,
        'size': None if low[0] is None else [round(high[axis] - low[axis], 6) for axis in range(3)],
    }


# ------------------------------------------------------------- code execution

_BLOCKED_MODULES = ('subprocess', 'ctypes', 'multiprocessing', 'socket', 'shutil.rmtree')

# Read-only convenience imports handed to every command (no need to import them).
_SAFE_MODULE_NAMES = ('json', 'math', 'os', 'sys', 'time', 'traceback')


def _guarded_builtins(allowed):
    """A builtins mapping whose ``__import__`` enforces the module guard.

    ``exec`` installs the caller's ``__builtins__`` into the command namespace,
    so replacing it here is what actually makes the guard effective - patching
    the interpreter-wide ``builtins`` module does not work because the mapping
    is captured before the patch.
    """
    namespace = dict(vars(builtins))
    real_import = builtins.__import__
    allow = tuple(allowed or ())

    def guarded_import(name, *args, **kwargs):
        if any(name == item or name.startswith(item + '.') for item in allow):
            return real_import(name, *args, **kwargs)
        if any(name == item or name.startswith(item + '.') for item in _BLOCKED_MODULES):
            raise ImportError(
                'module %r is blocked by DSHBridge; list it in allow_imports to override' % name)
        return real_import(name, *args, **kwargs)

    namespace['__import__'] = guarded_import
    return namespace


def _tokenize_name(value):
    name = str(value).strip()
    if not name or name.lower() in ('none', 'select', 'design', 'all'):
        return None
    return name


def _active_component():
    _, fusion = _import_adsk()
    design = fusion.Design.cast(_APP.activeProduct)
    if not design:
        raise RuntimeError('no active Fusion design')
    if design.activeEditObject:
        return design.activeEditObject
    return design.rootComponent


def _find_body(name):
    _, fusion = _import_adsk()
    token = _tokenize_name(name)
    if token is None:
        return None
    component = _active_component()
    try:
        bodies = component.bRepBodies
    except Exception:
        bodies = component.bodies
    for index in range(bodies.count):
        candidate = bodies.item(index)
        if candidate.name == token:
            return candidate
    raise RuntimeError('body not found: %s' % token)


def _export(entity_token, path):
    """Export either the whole active design or one body, chosen by entity token."""
    _, fusion = _import_adsk()
    design = fusion.Design.cast(_APP.activeProduct)
    if not design:
        raise RuntimeError('no active Fusion design')
    export_manager = design.exportManager

    token = entity_token or None
    lower = path.lower()
    if lower.endswith('.step') or lower.endswith('.stp'):
        options = export_manager.createSTEPExportOptions(path, token)
    elif lower.endswith('.stl'):
        options = export_manager.createSTLExportOptions(path, token)
    elif lower.endswith('.iges') or lower.endswith('.igs'):
        options = export_manager.createIGESExportOptions(path, token)
    elif lower.endswith('.obj'):
        options = export_manager.createOBJExportOptions(path, token)
    elif lower.endswith('.sat'):
        options = export_manager.createSATExportOptions(path, token)
    elif lower.endswith('.smt'):
        options = export_manager.createSMTExportOptions(path, token)
    elif lower.endswith('.f3d') or lower.endswith('.f3z'):
        options = export_manager.createFusionArchiveExportOptions(path)
    elif lower.endswith('.usdz'):
        options = export_manager.createUSDZExportOptions(path)
    else:
        raise RuntimeError('unsupported export extension: %s' % path)

    ok = export_manager.execute(options)
    return True if ok is None else bool(ok)


# ----------------------------------------------------------------- the queue

class _BridgeQueue:
    def __init__(self):
        self._emitted = {}

    # -- helpers ---------------------------------------------------------
    def _command_files(self):
        try:
            names = os.listdir(_inbox_dir())
        except OSError:
            return []
        names = [name for name in names if name.endswith('.cmd.json')]
        names.sort()
        return [os.path.join(_inbox_dir(), name) for name in names]

    def _result_path(self, command_id):
        return os.path.join(_outbox_dir(), '%s.result.json' % command_id)

    def _already_answered(self, command_id):
        return os.path.exists(self._result_path(command_id))

    def _answer(self, command_id, status, output, extra=None):
        payload = {
            'id': command_id,
            'status': status,
            'finishedAt': _now_iso(),
            'engine': 'DSHBridge %s' % PLUGIN_VERSION,
            'fusionVersion': _fusion_version(),
            'output': output[-MAX_INLINE_OUTPUT:],
        }
        if extra:
            payload.update(extra)
        try:
            _write_json(self._result_path(command_id), payload)
        except Exception as exc:
            log('failed to write result for %s: %s' % (command_id, exc))
        return payload

    def _archive(self, path):
        name = os.path.basename(path)
        # A claimed file is called <name>.cmd.json.inflight; strip that suffix so
        # the archived name still reads as the original command file.
        if name.endswith('.inflight'):
            name = name[:-len('.inflight')]
        target = os.path.join(_processed_dir(), '%s.%s.done' % (timestamp_for_filename(), name))
        try:
            os.replace(path, target)
        except OSError as exc:
            log('could not archive %s: %s' % (os.path.basename(path), exc))
            try:
                os.remove(path)
            except OSError:
                pass

    # -- crash recovery --------------------------------------------------
    def _orphan_files(self):
        """Files claimed by an earlier instance that died before answering."""
        try:
            names = os.listdir(_inbox_dir())
        except OSError:
            return []
        names = [name for name in names if name.endswith('.cmd.json.inflight')]
        names.sort()
        return [os.path.join(_inbox_dir(), name) for name in names]

    def _command_ids_in(self, path):
        """Command ids stored in a command file; [] when it cannot be read."""
        try:
            with open(path, 'r', encoding='utf-8-sig') as handle:
                payload = json.loads(handle.read())
        except Exception:
            return []
        commands = payload if isinstance(payload, list) else [payload]
        ids = []
        for command in commands:
            if isinstance(command, dict) and command.get('id'):
                ids.append(command['id'])
        return ids

    def recover_orphans(self):
        """Answer and quarantine commands left in flight by a dead instance.

        ``_command_files`` only collects ``*.cmd.json``, so a file renamed to
        ``<name>.cmd.json.inflight`` by ``_claim`` is invisible to the pump. When
        the process dies mid-command (Fusion closed, add-in unloaded) that command
        is never answered and never retried: the caller only sees a bare timeout,
        with nothing anywhere saying why. This sweep runs once per add-in start and
        converts the silent loss into an explicit error result.

        The command is deliberately NOT re-executed: an interrupted modelling
        operation must not be applied a second time. Re-submit it with a new id
        when it should run again.
        """
        recovered = []
        for path in self._orphan_files():
            name = os.path.basename(path)
            stem = name[:-len('.cmd.json.inflight')]
            ids = self._command_ids_in(path) or [stem]
            for command_id in ids:
                if self._already_answered(command_id):
                    continue
                self._answer(
                    command_id, 'error',
                    'command %s was claimed by a previous DSHBridge instance and never '
                    'completed (Fusion 360 was closed, or the add-in was unloaded, while '
                    'it was running). It was NOT re-executed, because an interrupted '
                    'modelling operation must not be applied twice. Re-submit it with a '
                    'new id to run it again.' % command_id,
                    {'recovered': True, 'orphanFile': name})
            target = os.path.join(_stuck_dir(), '%s.%s' % (timestamp_for_filename(), name))
            moved = False
            try:
                os.replace(path, target)
                moved = True
            except OSError as exc:
                log('could not quarantine %s: %s' % (name, exc))
                try:
                    os.remove(path)
                except OSError:
                    pass
            log('recovered orphaned command file %s (ids=%s, quarantined=%s)'
                % (name, ','.join(ids), moved))
            recovered.append(name)
        return recovered

    # -- handlers --------------------------------------------------------
    def _cmd_exec(self, command):
        code = command.get('code')
        if code is None:
            code = command.get('source')
        path = command.get('file')
        if code is None and path:
            if not os.path.isabs(path):
                path = os.path.join(_workspace(), path)
            with open(path, 'r', encoding='utf-8') as handle:
                code = handle.read()
        if code is None:
            raise RuntimeError("exec command needs a 'code' or 'file' field")
        return self._run_code(code, command)

    def _run_code(self, code, command):
        core, fusion = _import_adsk()
        self._emitted = {}
        module = ast.parse(code, filename='<dsh command>')

        ns = {
            '__name__': '__dsh_command__',
            'app': _APP,
            'ui': _UI,
            'adsk': types.ModuleType('adsk'),
            'core': core,
            'fusion': fusion,
            'dsh_emit': lambda **kwargs: self._emitted.update(kwargs),
            'dsh_body': _find_body,
            'dsh_bbox': _bounding_box,
            'dsh_component': _active_component,
            'dsh_export': _export,
        }
        ns['adsk'].core = core
        ns['adsk'].fusion = fusion
        ns['design'] = fusion.Design.cast(_APP.activeProduct)
        ns['root'] = ns['design'].rootComponent if ns['design'] else None
        ns['workspace'] = _workspace()
        for module_name in _SAFE_MODULE_NAMES:
            try:
                ns[module_name] = __import__(module_name)
            except Exception:
                pass

        ns['__builtins__'] = _guarded_builtins(command.get('allow_imports'))

        exec(compile(module, '<dsh command>', 'exec'), ns)

        extra = {}
        if self._emitted:
            extra['emit'] = _jsonable(self._emitted)
        return extra

    def _cmd_save_as(self, command):
        _, fusion = _import_adsk()
        design = fusion.Design.cast(_APP.activeProduct)
        if not design:
            raise RuntimeError('no active Fusion design to export')

        path = command.get('path')
        if not path:
            raise RuntimeError("save_as needs a 'path'")
        path = os.path.abspath(path)
        directory = os.path.dirname(path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)

        body = _find_body(command.get('body'))
        token = body.entityToken if body else None
        _export(token, path)

        if not os.path.exists(path):
            raise RuntimeError('export reported success but no file appeared at %s' % path)
        size = os.path.getsize(path)
        if size <= 0:
            raise RuntimeError('exported file is empty: %s' % path)

        print('exported %s bytes -> %s%s' % (size, path, ' (body %s)' % body.name if body else ''))
        warning = None
        try:
            workspace = os.path.abspath(_workspace())
        except Exception:
            workspace = None
        if workspace and not path.lower().startswith(workspace.lower()):
            warning = 'exported outside the DSH workspace; the harness may not be able to read it directly'
            print('WARNING: ' + warning)
        result = {
            'path': path,
            'bytes': size,
            'body': body.name if body else '<active design>',
        }
        if warning:
            result['warning'] = warning
        return result

    def _cmd_ping(self, _command):
        print('pong from %s' % _fusion_version())
        try:
            active = _APP.activeDocument.name
        except Exception:
            active = None
        return {
            'paused': _PAUSED,
            'execCount': _EXEC_COUNT,
            'uptimeSeconds': round(time.time() - _LAUNCHED_AT, 1),
            'lastResultId': _LAST_RESULT_ID,
            'processId': os.getpid(),
            'activeDocument': active,
            'documents': [summary.get('name') for summary in _document_summaries()],
        }

    def _cmd_documents(self, _command):
        """List the open documents and which one is active (read-only)."""
        active = None
        try:
            active = _APP.activeDocument.name
        except Exception:
            pass
        documents = _document_summaries()
        print('%d document(s) open, active = %s' % (len(documents), active))
        for summary in documents:
            print('  %s %s' % ('*' if summary.get('active') else ' ', summary.get('name')))
        return {'documents': documents, 'activeDocument': active}


    def _cmd_pause(self, command):
        global _PAUSED
        _PAUSED = bool(command.get('paused', True))
        print('paused = %s' % _PAUSED)
        return {'paused': _PAUSED}

    def _cmd_quit(self, _command):
        """Not implemented on purpose: see README for how to unload the add-in."""
        raise RuntimeError(
            'quit is not supported from a command file; disable DSHBridge in '
            'Utilities > Add-Ins (or Fusion will invoke its stop() handler)')

    # -- dispatch --------------------------------------------------------
    def _dispatch(self, command):
        action = (command.get('action') or 'exec').lower()
        if action in ('exec', 'run', 'python'):
            return self._cmd_exec(command)
        if action in ('save_as', 'export'):
            return self._cmd_save_as(command)
        if action == 'ping':
            return self._cmd_ping(command)
        if action == 'pause':
            return self._cmd_pause(command)
        if action == 'quit':
            return self._cmd_quit(command)
        if action in ('documents', 'docs', 'list_documents'):
            return self._cmd_documents(command)
        raise RuntimeError('unknown action: %s' % action)

    def _process_file(self, path):
        global _EXEC_COUNT, _LAST_RESULT_ID
        name = os.path.basename(path)
        try:
            # utf-8-sig so a stray BOM (e.g. from PowerShell's Set-Content) does
            # not make the whole command file unparseable.
            with open(path, 'r', encoding='utf-8-sig') as handle:
                raw = handle.read()
        except Exception as exc:
            log('cannot read %s: %s' % (name, exc))
            return

        try:
            payload = json.loads(raw)
        except Exception as exc:
            command_id = name.replace('.cmd.json', '')
            if not self._already_answered(command_id):
                self._answer(command_id, 'error', 'invalid JSON in %s: %s' % (name, exc))
            self._archive(path)
            return

        # Take the file out of the inbox BEFORE executing it. If execution ever
        # raises a BaseException (SystemExit, a Fusion error that unwinds oddly),
        # the file would otherwise stay in the inbox and be retried every pump
        # tick, forever, silently. One command is answered exactly once.
        inflight = self._claim(path)
        if inflight is None:
            return

        commands = payload if isinstance(payload, list) else [payload]
        answers = []
        for index, command in enumerate(commands):
            if not isinstance(command, dict):
                continue
            command_id = command.get('id') or '%s-%d' % (name.replace('.cmd.json', ''), index)
            if self._already_answered(command_id):
                continue
            if _PAUSED:
                self._answer(command_id, 'paused', 'bridge is paused; command not executed')
                continue
            try:
                self._dispatch_one(command_id, command)
            except BaseException:
                # Never let one bad command wedge the queue. Record it and move on.
                text = traceback.format_exc()
                log('execution of %s raised out of the dispatcher (file kept as %s):\n%s'
                    % (command_id, os.path.basename(inflight), text))
                try:
                    self._answer(command_id, 'error', text, {'aborted': True})
                except Exception:
                    pass
        # Archive the file from where it actually lives. _claim() renamed it to
        # <name>.cmd.json.inflight, so passing the original `path` here used to
        # match nothing: every command run by 1.5.0 was deleted instead of
        # recorded in processed/.
        if os.path.exists(inflight):
            self._archive(inflight)
            if os.path.exists(inflight):
                # Archiving failed; never leave an orphan for the next sweep.
                try:
                    os.remove(inflight)
                except OSError:
                    pass

    def _claim(self, path):
        """Atomically move an inbox file to <name>.inflight. Returns new path or None."""
        inflight = path + '.inflight'
        try:
            os.replace(path, inflight)
            return inflight
        except OSError as exc:
            log('cannot claim %s: %s' % (os.path.basename(path), exc))
            return None

    def _dispatch_one(self, command_id, command):
        global _EXEC_COUNT, _LAST_RESULT_ID
        # Serialise execution: the stdout/stderr swap below is process-wide, so
        # two overlapping runs would interleave into each other's buffer and
        # produce scrambled tracebacks.
        with _EXEC_LOCK:
            self._dispatch_locked(command_id, command)

    def _dispatch_locked(self, command_id, command):
        global _EXEC_COUNT, _LAST_RESULT_ID
        _EXEC_COUNT += 1
        _LAST_RESULT_ID = command_id
        started = time.time()
        requested_document = command.get('document')
        log('run %s action=%s%s' % (
            command_id, command.get('action', 'exec'),
            ' document=%s' % requested_document if requested_document else ''))

        buffer = _OutputBuffer()
        extra = {}
        status = 'ok'
        old_stdout, old_stderr = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = buffer, buffer
        try:
            try:
                # Switch to the document this command is addressed to inside the
                # serialised window, right before execution. A command meant for
                # document A must never run against whichever document B happens
                # to be in front, so an unknown target is an error, not a fallback.
                target_document = _activate_target_document(command)
                if target_document is not None:
                    extra['targetDocument'] = target_document
                result = self._dispatch(command)
                if isinstance(result, dict):
                    extra.update(result)
            except Exception:
                status = 'error'
                buffer.write(traceback.format_exc())
            except BaseException:
                # SystemExit / KeyboardInterrupt from user code must not escape
                # and skip the result write.
                status = 'error'
                buffer.write(traceback.format_exc())
        finally:
            sys.stdout, sys.stderr = old_stdout, old_stderr

        extra['durationSec'] = round(time.time() - started, 2)
        if command.get('with_environment', True):
            extra['environment'] = _snapshot_environment()
        answer = self._answer(command_id, status, buffer.value(), extra)
        log('done %s status=%s duration=%ss' % (command_id, status, answer.get('durationSec')))

    # -- timer pump ------------------------------------------------------
    def pump(self):
        if _STOPPING:
            return
        for path in self._command_files():
            if _STOPPING:
                return
            try:
                self._process_file(path)
            except Exception:
                log('unhandled error while processing %s:\n%s' % (path, traceback.format_exc()))


class _OutputBuffer:
    def __init__(self):
        self._parts = []

    def write(self, text):
        if text:
            self._parts.append(text)

    def flush(self):
        pass

    def value(self):
        return ''.join(self._parts)


def _fusion_version():
    try:
        return _APP.version
    except Exception:
        return 'unknown'


# ------------------------------------------------------------------ lifecycle

def _startup_report(step, exc=None):
    """Write a startup breadcrumb to every log target. Never raises."""
    text = 'startup step: %s' % step
    if exc is not None:
        text += ' FAILED: %r' % (exc,)
    log(text)
    if exc is not None:
        log(traceback.format_exc())


def _instance_lock_path():
    return os.path.join(_bridge_root(), 'bridge.lock')


def _process_alive(pid):
    """True when a process with this pid currently exists."""
    if not pid:
        return False
    if pid == os.getpid():
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259                   # STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return True   # cannot tell -> assume alive, stay safe


def _claim_single_instance():
    """Take the bridge lock unless a live instance already holds it."""
    path = _instance_lock_path()
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            holder = int((handle.read() or '0').strip() or 0)
    except Exception:
        holder = 0

    if holder and holder != os.getpid() and _process_alive(holder):
        log('refusing to start: pid %s already owns %s' % (holder, path))
        return False

    if holder and holder != os.getpid():
        log('taking over a stale bridge lock from pid %s' % holder)

    try:
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('%s' % os.getpid())
    except Exception as exc:
        log('could not write instance lock: %s' % exc)
    return True


def start(ui):
    """Called from the add-in entry point with ``context.ui``.

    Every step is logged individually so a failure can be located from the log
    alone. The log falls back to the system temp directory when the workspace
    cannot be written to.
    """
    global _APP, _UI, _QUEUE, _TIMER, _TIMER_HANDLER, _STOPPING

    _startup_report('enter pid=%s python=%s' % (os.getpid(), sys.version.split()[0]))
    _startup_report('workspace resolved = %s' % _workspace())

    core, _ = _import_adsk()
    _startup_report('imported adsk.core')
    _APP = core.Application.get()
    _UI = ui
    _startup_report('application obtained, version = %s' % _fusion_version())

    _STOPPING = False

    # Guard against two copies of the add-in running at once. That happens when
    # the same add-in is deployed both to the user folder and to InternalAddins,
    # or when the user enables it while a start-at-startup copy is already live.
    # Two pollers on one inbox corrupt results with interleaved tracebacks, so
    # refuse to start instead of racing.
    if not _claim_single_instance():
        _startup_report('ABORTED: another DSHBridge instance is already running '
                        '(see %s)' % _instance_lock_path())
        return

    for label, getter in (('bridge root', _bridge_root), ('inbox', _inbox_dir),
                          ('outbox', _outbox_dir), ('processed', _processed_dir)):
        path = getter()
        _startup_report('%s ready = %s' % (label, path))

    _QUEUE = _BridgeQueue()

    # A previous instance may have died holding a claimed command file. Those are
    # invisible to the pump, so report + quarantine them before draining the queue;
    # otherwise they are lost silently and the caller only sees a timeout.
    try:
        orphans = _QUEUE.recover_orphans()
        if orphans:
            _startup_report('recovered %d orphaned command file(s): %s'
                            % (len(orphans), ', '.join(orphans)))
    except Exception:
        log('orphan recovery failed:\n%s' % traceback.format_exc())

    # Correct CustomEvent usage (verified against adsk/core.py):
    #   event = app.registerCustomEvent(eventId)   -> CustomEvent instance
    #   event.add(handler)                         -> one argument only
    #   app.fireCustomEvent(eventId)               -> fired from a worker thread
    # A worker thread fires the event every TIMER_INTERVAL_SECONDS, which runs
    # the handler back on Fusion's main thread. We never touch the API from the
    # worker thread itself.
    try:
        _TIMER = _APP.registerCustomEvent(CUSTOM_EVENT_ID)
        if _TIMER is None:
            raise RuntimeError('registerCustomEvent returned None (id already in use?)')
        _TIMER_HANDLER = _make_pump_handler(core, _QUEUE)
        added = _TIMER.add(_TIMER_HANDLER)
        _startup_report('custom event %r registered, handler added=%s' % (CUSTOM_EVENT_ID, added))
        _start_event_pump_thread()
        _startup_report('pump thread started (fires every %.1fs)' % TIMER_INTERVAL_SECONDS)
        # Drain anything already queued right now, so a command that was waiting
        # before the add-in was enabled does not depend on the timer working.
        try:
            _QUEUE.pump()
            _startup_report('initial queue drain done')
        except Exception:
            log('initial queue drain failed:\n%s' % traceback.format_exc())
    except Exception:
        # Log it and keep the add-in alive; the main thread will retry the event
        # registration path on the next toggle. Never touch the API off-thread.
        try:
            log('startup step: custom event registration FAILED')
            log(traceback.format_exc())
        except Exception:
            pass

    log('=' * 60)
    log('DSHBridge %s started in Fusion %s (pid %s)' % (PLUGIN_VERSION, _fusion_version(), os.getpid()))
    log('workspace = %s' % _workspace())
    log('inbox     = %s' % _inbox_dir())
    log('python    = %s' % sys.version.split()[0])
    log('polling every %.1fs' % TIMER_INTERVAL_SECONDS)


def _start_event_pump_thread():
    """Fire the custom event on a timer so the handler runs on the main thread."""

    def _loop():
        while not _STOPPING:
            time.sleep(TIMER_INTERVAL_SECONDS)
            if _STOPPING:
                return
            try:
                _APP.fireCustomEvent(CUSTOM_EVENT_ID)
            except Exception:
                log('fireCustomEvent failed:\n%s' % traceback.format_exc())
                return

    thread = threading.Thread(target=_loop, name='DSHBridgeTimer')
    thread.daemon = True
    thread.start()
    return thread


def stop():
    global _STOPPING, _PAUSED
    if _STOPPING:
        return
    _STOPPING = True
    try:
        if _TIMER and _TIMER_HANDLER:
            _TIMER.remove(_TIMER_HANDLER)
    except Exception:
        pass
    try:
        if _APP:
            _APP.unregisterCustomEvent(CUSTOM_EVENT_ID)
    except Exception:
        pass
    try:
        path = _instance_lock_path()
        with open(path, 'r', encoding='utf-8') as handle:
            if int((handle.read() or '0').strip() or 0) == os.getpid():
                os.remove(path)
    except Exception:
        pass
    log('DSHBridge stopped after %.0fs uptime, %d commands executed'
        % (time.time() - _LAUNCHED_AT, _EXEC_COUNT))


def _make_pump_handler(core, queue):
    """Build a CustomEventHandler subclass at runtime.

    Fusion's API is SWIG-director based: the handler must inherit from
    ``adsk.core.CustomEventHandler`` and call its ``__init__`` so the C++ side
    gets a valid director. A plain Python class with a ``notify`` method is
    rejected with "argument 2 of type CustomEventHandler *".
    """

    class _PumpHandler(core.CustomEventHandler):
        def __init__(self):
            core.CustomEventHandler.__init__(self)

        def notify(self, args):
            try:
                queue.pump()
            except Exception:
                log('pump failure:\n%s' % traceback.format_exc())

    return _PumpHandler()

# -*- coding: utf-8 -*-
"""Fusion 360 add-in entry point. Fusion imports this module and calls run()/stop()."""

import os
import sys
import tempfile
import traceback

import adsk.core

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_CORE = None
_ERROR = None
try:
    import bridge_core as _CORE
except Exception:
    _ERROR = traceback.format_exc()


def _record(text):
    """Persist a diagnostic even before the bridge core is usable."""
    paths = []
    try:
        paths.append(os.path.join(tempfile.gettempdir(), 'dshbridge-boot.log'))
    except Exception:
        pass
    for path in paths:
        try:
            with open(path, 'a', encoding='utf-8') as handle:
                handle.write(text + '\n')
        except Exception:
            pass


def _ui_of(app):
    try:
        return app.userInterface
    except Exception:
        return None


def run(context):
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = _ui_of(app)
        if _ERROR is not None:
            _record('bridge_core import failed:\n' + _ERROR)
            if ui:
                ui.messageBox('DSHBridge failed to import bridge_core.py:\n\n' + _ERROR)
            return
        try:
            _CORE.start(ui)
        except Exception:
            text = traceback.format_exc()
            _record('start() failed:\n' + text)
            if ui:
                ui.messageBox(
                    'DSHBridge failed to start:\n\n%s\n\n'
                    'Diagnostics were written to %s' % (
                        text, os.path.join(tempfile.gettempdir(), 'dshbridge-boot.log')))
    except Exception:
        _record('run() failed:\n' + traceback.format_exc())
        if ui:
            ui.messageBox('DSHBridge failed to start:\n\n' + traceback.format_exc())


def stop(context):
    try:
        if _CORE is not None:
            _CORE.stop()
    except Exception:
        _record('stop() failed:\n' + traceback.format_exc())

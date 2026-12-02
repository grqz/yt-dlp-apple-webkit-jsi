#!/usr/bin/env python3
"""Run the plugin's challenge-solving payload inside a real WebKit (WebKitGTK) view.

WKWebView itself only exists on Apple platforms, but WebKitGTK is the same engine and
exposes the same ``window.webkit.messageHandlers`` bridge, so this reproduces the
plugin's JS path (SCRIPT_TEMPL wrapper, console bridged to log messages) on Linux.

Two phases, because they need different interpreters:

  1. build  -- needs yt-dlp + this plugin (any python):
        python misc/webkitgtk_jsc_test.py build --player /tmp/player.js --out /tmp/stdin.js
     add --no-bundled to use the script from yt-dlp-ejs instead of the patched one
     (that combination fails with `a.addOnDisposeCallback is not a function` on 0.8.x)

  2. run    -- needs PyGObject + WebKitGTK 4.1 (system python) and a display:
        LIBGL_ALWAYS_SOFTWARE=1 GDK_GL=software xvfb-run -a \
            python3 misc/webkitgtk_jsc_test.py run /tmp/stdin.js

The script exits 0 when every n and sig request was solved.
"""
from __future__ import annotations

import json
import pathlib
import sys
import types

from typing import cast as py_typecast

# allow running from a source checkout (yt-dlp's plugin loader intercepts yt_dlp_plugins)
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


def build(argv: list[str]) -> int:
    from yt_dlp.extractor.youtube.jsc._builtin.ejs import EJSBaseJCP, ScriptType, vendor

    from yt_dlp_plugins.extractor import ytjsc
    from yt_dlp_plugins.webkit_jsi.lib.consts import SCRIPT_PHOLDER, SCRIPT_TEMPL

    no_bundled = '--no-bundled' in argv
    pairs = [arg for arg in argv if arg != '--no-bundled']
    args = dict(zip(pairs[::2], pairs[1::2]))
    player = pathlib.Path(args['--player']).read_text(encoding='utf-8')
    out = pathlib.Path(args.get('--out', '/tmp/plugin_stdin.js'))
    challenges = {
        'n': args.get('--n', 'I5P88dZf1aydkp8j,y5aNOxY9hLFGLFgL').split(','),
        'sig': args.get('--sig', 'abcdefghijklmnop').split(','),
    }

    class Logger:
        def trace(self, *a):
            pass

        def debug(self, *a):
            pass

        def info(self, *a):
            pass

        def warning(self, *a):
            print('WARNING:', *a, file=sys.stderr)

        error = warning

    provider = object.__new__(ytjsc.AppleWebKitJCP)
    provider.logger = py_typecast(ytjsc.AbstractLogger, Logger())
    provider.is_dev = False
    provider._available = True
    provider._SCRIPT_VERSION = vendor.VERSION
    provider._ALLOWED_HASHES = EJSBaseJCP._ALLOWED_HASHES
    provider.ie = py_typecast(ytjsc._IEWithAttr, types.SimpleNamespace(
        cache=types.SimpleNamespace(load=lambda *a: None, store=lambda *a: None)))
    provider._bundled_core = provider._init_bundled_core()
    if no_bundled:
        # reproduce the unfixed behaviour with the script from yt-dlp-ejs
        provider._bundled_core = None

    core = provider._get_script(ScriptType.CORE)
    lib = provider._get_script(ScriptType.LIB)
    print(f'core: {core.source.value}/{core.variant.value} v{core.version} {core.hash[:12]}')
    print(f'lib : {lib.source.value}/{lib.variant.value} v{lib.version} {lib.hash[:12]}')

    # identical to EJSBaseJCP._construct_stdin
    data = {
        'type': 'player',
        'player': player,
        'requests': [{'type': kind, 'challenges': values} for kind, values in challenges.items()],
        'output_preprocessed': False,
    }
    stdin = f'''\
{lib.code}
Object.assign(globalThis, lib);
{core.code}
console.log(JSON.stringify(jsc({json.dumps(data)})));
'''
    # identical to WKJSE_Webview.execute_js -> api.py
    out.write_text(SCRIPT_TEMPL.replace(SCRIPT_PHOLDER, stdin), encoding='utf-8')
    print(f'wrote {out} ({out.stat().st_size} bytes)')
    return 0


def run(argv: list[str]) -> int:
    import gi

    gi.require_version('Gtk', '3.0')
    gi.require_version('WebKit2', '4.1')
    from gi.repository import GLib, Gtk, WebKit2

    source = pathlib.Path(argv[0]).read_text(encoding='utf-8')
    # WKWebView wraps evaluateJavaScript in a function body (top level `return` is allowed);
    # WebKitGTK evaluates as a program, so wrap it and report uncaught errors ourselves.
    source = (
        'void (async () => {\n'
        'const __wk = window.webkit;\n'
        "const __report = (m) => { try { __wk.messageHandlers.wkjs_err.postMessage({logType: 5, argsArr: [String(m)]}); } catch (e) {} };\n"
        "window.addEventListener('error', (e) => __report(e.message));\n"
        "window.addEventListener('unhandledrejection', (e) => __report((e.reason && e.reason.message) || e.reason));\n"
        f'{source}\n'
        '})()'
    )

    messages: list[dict] = []
    failures: list[str] = []

    def on_message(_manager, value):
        try:
            if hasattr(value, 'get_js_value'):  # WebKit2.JavascriptResult on older API
                value = value.get_js_value()
            messages.append(json.loads(value.to_json(0)))
        except Exception as exc:  # noqa: BLE001
            failures.append(f'message decode failed: {exc!r}')

    window = Gtk.OffscreenWindow()
    view = WebKit2.WebView()
    window.add(view)
    window.show_all()

    ucm = view.get_user_content_manager()
    for channel in ('wkjs_log', 'wkjs_err'):
        ucm.register_script_message_handler(channel)
        ucm.connect(f'script-message-received::{channel}', on_message)

    loop = GLib.MainLoop()
    GLib.timeout_add_seconds(300, lambda: (failures.append('timeout'), loop.quit(), False)[-1])

    def start():
        def finished(view, result, _data):
            try:
                view.evaluate_javascript_finish(result)
            except GLib.Error as exc:
                failures.append(f'evaluate failed: {exc.message}')
            GLib.timeout_add(500, lambda: (loop.quit(), False)[-1])

        view.evaluate_javascript(source, -1, None, None, None, finished, None)

    view.connect('load-changed', lambda view, event: start() if event == WebKit2.LoadEvent.FINISHED else None)
    view.load_html('<!DOCTYPE html><html lang="en"><head><title></title></head><body></body></html>',
                   'https://www.youtube.com/watch?v=yt-dlp-wins')
    loop.run()

    errors = []
    payload = None
    for message in messages:
        args = message.get('argsArr') or []
        text = ' '.join(args)
        print(f'[logType={message.get("logType")}] {text[:300]}')
        if message.get('logType') == 5:
            errors.append(text)
        elif message.get('logType') == 2 and args:
            try:
                payload = json.loads(args[0])
            except ValueError:
                pass

    if payload:
        for response in payload['responses']:
            print('  ->', response['type'], len(response.get('data') or {}), 'entries')
    for failure in failures:
        print('FAILURE:', failure)

    ok = (
        not failures
        and payload is not None
        and payload.get('type') == 'result'
        and all(response['type'] == 'result' for response in payload['responses'])
    )
    print('RESULT:', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[1] not in ('build', 'run'):
        print(__doc__)
        return 2
    return build(sys.argv[2:]) if sys.argv[1] == 'build' else run(sys.argv[2:])


if __name__ == '__main__':
    sys.exit(main())

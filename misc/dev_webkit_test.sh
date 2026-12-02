#!/bin/sh
# Build the plugin's challenge payload and run it in WebKitGTK (JavaScriptCore).
#   PLAYER=/path/to/player.js misc/dev_webkit_test.sh [--no-bundled]
set -eu
cd "$(dirname "$0")/.."

PLAYER=${PLAYER:-/tmp/e7620c75-main.js}
OUT=${OUT:-/tmp/plugin_stdin.js}
EXTRA=${1:-}

.venv/bin/python misc/webkitgtk_jsc_test.py build --player "$PLAYER" --out "$OUT" $EXTRA

LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe GDK_GL=software \
WEBKIT_DISABLE_COMPOSITING_MODE=1 \
    xvfb-run -a --server-args="-screen 0 1280x1024x24" \
    /usr/bin/python3 misc/webkitgtk_jsc_test.py run "$OUT"

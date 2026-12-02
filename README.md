A pure Python yt-dlp-plugin that uses Apple WebKit to solve Youtube N/Sig, should work on most modern apple devices.

[PO Token](<https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide#youtube-po-token-guide>) support is built in: PO Tokens are generated in WebKit through YouTube's BotGuard VM, with no external service or JS runtime needed (see [PO Tokens](#po-tokens)).

# Installing

## Requirements
1. Python. CPython 3.10+ and PyPy 3.11+ are supported. Other implementations and versions might or might not work.
2. A device with Apple's operating system. This plugin _should_ work on iOS/iPadOS 14.0+, and MacOS 11.0+, on x86\_64 or arm64. Other apple's operating systems might or might not work.
3. yt-dlp `2025.11.12` or above.

## Installing the plugin

The master branch is for development. It's not recommended to install from master. A new release is published on GitHub and PyPI when a new feature or fix is added.

**pip/pipx**

If yt-dlp is installed through `pip` or `pipx`, you can install the plugin with the following:

```
pipx inject yt-dlp yt-dlp-apple-webkit-jsi
```
or

```
python3 -m pip install -U yt-dlp-apple-webkit-jsi
```

**Manual**

1. Go to the [latest release](<https://github.com/grqz/yt-dlp-apple-webkit-jsi/releases/latest>)
2. Find `yt-dlp-apple-webkit-jsi.zip` and download it to one of the [yt-dlp plugin locations](<https://github.com/yt-dlp/yt-dlp#installing-plugins>)

    - User Plugins
        - `${XDG_CONFIG_HOME}/yt-dlp/plugins`
        - `~/.yt-dlp/plugins/`
    
    - System Plugins
       -  `/etc/yt-dlp/plugins/`
       -  `/etc/yt-dlp-plugins/`
    
    - Executable location
        - Binary: where `<root-dir>/yt-dlp`, `<root-dir>/yt-dlp-plugins/`

For more locations and methods, see [installing yt-dlp plugins](<https://github.com/yt-dlp/yt-dlp#installing-plugins>)

---

If installed correctly, you should see the provider's version in `yt-dlp -v` output (the plugin version below might not be up-to-date):

    [debug] [youtube] [jsc] JS Challenge Providers: bun (unavailable), deno (unavailable), jsinterp (unavailable), node (unavailable), apple-webkit-jsi-0.0.8 (external)

# Bundled challenge solver script

yt-dlp-ejs 0.8.0, the current release, drops the player's top level inheritance calls (`g.z(Sub, Base)`) when it preprocesses the player JS. Players that instantiate such a class at top level then abort with

    TypeError: a.addOnDisposeCallback is not a function

and neither the n nor the sig challenge is solved, so yt-dlp ends up with storyboard images only (upstream: [yt-dlp/ejs#79](<https://github.com/yt-dlp/ejs/issues/79>), fixed on master by [yt-dlp/ejs#80](<https://github.com/yt-dlp/ejs/pull/80>)).

Since no fixed EJS release exists yet, this plugin ships a patched core script (`yt_dlp_plugins/webkit_jsi/lib/scripts/yt.solver.core.min.js`) built from yt-dlp/ejs with that fix, and prefers it over the one from `yt-dlp-ejs` while yt-dlp expects EJS 0.8.x. The lib script (meriyah/astring) is still taken from your `yt-dlp-ejs` installation, which must stay installed.

To rebuild the bundled script against a newer yt-dlp/ejs checkout (it needs its `node_modules`, i.e. `npm ci`/`pnpm install`):

```
EJS_SRC=/path/to/ejs node misc/build_solver_core.mjs yt_dlp_plugins/webkit_jsi/lib/scripts/yt.solver.core.min.js
```

# Testing the solver without an Apple device

WKWebView only exists on Apple platforms, but [WebKitGTK](<https://webkitgtk.org/>) runs the same
JavaScriptCore engine and exposes the same `window.webkit.messageHandlers` bridge, so the plugin's
JS payload (the `SCRIPT_TEMPL` wrapper plus the EJS scripts) can be exercised on Linux:

```
# 1. build the exact payload execute_js() would evaluate (needs yt-dlp + this plugin)
python misc/webkitgtk_jsc_test.py build --player /tmp/player.js --out /tmp/stdin.js

# 2. run it in WebKitGTK (needs PyGObject + WebKitGTK 4.1 + a display; xvfb works headless)
LIBGL_ALWAYS_SOFTWARE=1 GDK_GL=software xvfb-run -a \
    python3 misc/webkitgtk_jsc_test.py run /tmp/stdin.js
```

`player.js` is the player JS under test, e.g.
`curl -o /tmp/player.js https://www.youtube.com/s/player/<player_id>/player_ias.vflset/en_US/base.js`.
Exits 0 when every n/sig request was solved. Pass `--no-bundled` to the build step to swap in the
script from `yt-dlp-ejs` and confirm what the bug looks like before the fix.

This does not cover the Objective-C/`ctypes` side of the plugin (WebKit.framework, WKWebView,
`WKUserContentController`, runloop behaviour) — only the JavaScript.

# PO Tokens

The plugin registers a yt-dlp [PO Token provider](<https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide>)
named `apple-webkit-jsi`, so no external provider (bgutil) and no separate JS runtime is required:

1. YouTube's homepage is fetched and its BotGuard challenge extracted (a `ytAtN` payload, refreshed every 30 minutes).
2. The challenge interpreter is loaded in the same WebKit webview used for n/sig, and the VM produces a
   BotGuard response.
3. The response is exchanged for an integrity token, and a PO Token is minted in WebKit, bound to the
   visitor data / video id / data sync id that yt-dlp asks for.

All HTTP goes through yt-dlp's own request layer, so proxies, cookies, source address and
`--no-check-certificates` behave as usual. Tokens are cached by yt-dlp's `webpo` cache spec.

Check the selection with `-v`:

    [debug] [youtube] [pot] PO Token Providers: bgutil:http-1.2.1 (external), bgutil:script-1.2.1 (external), apple-webkit-jsi-0.2.0 (external)

Disable it with `--extractor-args "youtube:pot_trace=true"` to see details, or use
`--extractor-args "youtube:fetch_pot=never"` to turn PO Tokens off entirely.

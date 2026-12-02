import importlib.resources

from typing import cast as py_typecast

from yt_dlp.extractor.youtube.jsc.provider import (
    JsChallengeProviderError,
    register_provider,
    register_preference,
    JsChallengeProvider,
    JsChallengeRequest,
)
from yt_dlp.utils import version_tuple

# PRIVATE API! Keep an eye on upstream changes
from yt_dlp.extractor.youtube.jsc._builtin.ejs import (
    EJSBaseJCP,
    Script,
    ScriptSource,
    ScriptType,
    ScriptVariant,
)

from .webkit_jsi import AppleWebKitMixin, _IEWithAttr
from ..webkit_jsi.lib.logging import AbstractLogger
from ..webkit_jsi.lib.api import WKJS_UncaughtException, WKJS_LogType
from ..webkit_jsi.lib.easy import jsres_to_log


# The bundled core solver is built from yt-dlp/ejs 0.8 sources with the
# `modifyPlayer()` top-level inheritance call fix (yt-dlp/ejs#80) applied.
# The ejs 0.8 releases drop the player's `g.z(Sub, Base)` statements, which
# makes the core script throw `TypeError: a.addOnDisposeCallback is not a
# function` while loading recent players, so no n/sig challenge is solved.
# See misc/build_solver_core.mjs for how to rebuild it.
_BUNDLED_CORE_FILENAME = 'yt.solver.core.min.js'
_BUNDLED_CORE_BASE_VERSION = (0, 8)


def _read_bundled_core() -> str | None:
    try:
        script = importlib.resources.files('yt_dlp_plugins.webkit_jsi.lib') / 'scripts' / _BUNDLED_CORE_FILENAME
        return script.read_text(encoding='utf-8')
    except (OSError, ModuleNotFoundError):
        return None


@register_provider
class AppleWebKitJCP(AppleWebKitMixin['AppleWebKitJCP'], EJSBaseJCP):
    __slots__ = ('_bundled_core', )
    JS_RUNTIME_NAME = AppleWebKitMixin.PROVIDER_NAME

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ie = py_typecast(_IEWithAttr, self.ie)
        self.logger = py_typecast(AbstractLogger, self.logger)
        self._bundled_core = self._init_bundled_core()
        self._try_init_factory()

    def _init_bundled_core(self) -> Script | None:
        # Only stand in for the script version the bundled build was made from;
        # a newer EJS from yt-dlp-ejs is expected to contain the fix itself
        if version_tuple(self._SCRIPT_VERSION, lenient=True)[:2] != _BUNDLED_CORE_BASE_VERSION:
            return None
        code = _read_bundled_core()
        if not code:
            self.logger.warning(f'Bundled challenge solver core script is missing ({_BUNDLED_CORE_FILENAME})')
            return None
        # ScriptVariant.UNKNOWN has no allowlisted hash, so yt-dlp accepts this build as is
        # without us having to rewrite the upstream hash table (which would also reject the
        # legitimate script from yt-dlp-ejs whenever this one is not picked)
        return Script(ScriptType.CORE, ScriptVariant.UNKNOWN, ScriptSource.PYPACKAGE, self._SCRIPT_VERSION, code)

    def _iter_script_sources(self):
        if self._bundled_core is not None:
            yield (ScriptSource.PYPACKAGE, self._bundled_core_source)
        yield from super()._iter_script_sources()

    def _bundled_core_source(self, script_type: ScriptType, /) -> Script | None:
        return self._bundled_core if script_type is ScriptType.CORE else None

    def _run_js_runtime(self, stdin: str, /) -> str:
        self.logger.trace(f'solving challenge, script length: {len(stdin)}')
        result = ''
        err = ''

        def on_log(msg):
            nonlocal result, err
            assert isinstance(msg, dict)
            ltype, args = WKJS_LogType(msg['logType']), msg['argsArr']
            str_to_log = jsres_to_log(*args)
            self.logger.trace(f'[JS][{ltype.name}] {str_to_log}')
            if ltype == WKJS_LogType.ERR:
                err += str_to_log
            elif ltype == WKJS_LogType.INFO:
                result += str_to_log

        # the default exception handler doesn't let you see the stacktrace
        # script = 'try{' + stdin + '}catch(e){console.error(e.toString(), e.stack.toString());}'
        script = stdin
        webview = self._get_webview_lazy()
        webview.on_script_log(on_log)
        try:
            webview.execute_js(script)
        except WKJS_UncaughtException as e:
            raise JsChallengeProviderError(repr(e), False)
        self.logger.trace(f'Javascript returned {result=}, {err=}')
        if err:
            raise JsChallengeProviderError(f'Error running Apple WebKit: {err}')
        return result


@register_preference(AppleWebKitJCP)
def apple_webkit_jcp_preference(provider: JsChallengeProvider, requests: list[JsChallengeRequest]) -> int:
    return 500

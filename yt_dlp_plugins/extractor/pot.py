import contextlib
import json
import re
import time
from typing import cast as py_typecast

from yt_dlp.extractor.youtube.pot.provider import (
    PoTokenContext,
    PoTokenProvider,
    PoTokenProviderError,
    PoTokenProviderRejectedRequest,
    PoTokenRequest,
    PoTokenResponse,
    provider_bug_report_message,
    register_preference,
    register_provider,
)
from yt_dlp.extractor.youtube.pot.utils import WEBPO_CLIENTS, get_webpo_content_binding
from yt_dlp.networking import Request

from ..webkit_jsi.lib.api import WKJS_LogType, WKJS_UncaughtException
from .webkit_jsi import AppleWebKitMixin, _IEWithAttr

# BotGuard / WebPO endpoints and keys. The API key is the public key used by
# Google's own web clients and by every other BotGuard implementation
# (https://github.com/LuanRT/BGUtils); YouTube rejects the page's own keys here.
_GOOG_API_KEY = 'AIzaSyDyT5W0Jh49F30Pqqtyfdf7pDLFKLJoAnw'
_GENERATE_IT_URL = 'https://jnn-pa.googleapis.com/$rpc/google.internal.waa.v1.Waa/GenerateIT'
_INTERPRETER_BASE = 'https:'
_REQUEST_KEY = 'O43z0dpjhgX20SCx4KAo'
_HOMEPAGE_URL = 'https://www.youtube.com/'
_CHALLENGE_TTL = 1800
# BotGuard only hands out a trustworthy response when it runs in a youtube.com document;
# in a blank webview YouTube answers GenerateIT with a fallback token instead of an
# integrity token ([null, 43200, null, "<fallback>"]).
_PAGE_URL = 'https://www.youtube.com/watch?v=yt-dlp-wins'
_PAGE_HTML = (
    '<!DOCTYPE html><html lang="en"><head><title></title></head><body></body></html>')  # the homepage challenge is short lived; refetch well within its lifetime
_RESULT_PREFIX = '__awj_pot_result__'
_DEFAULT_UA = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36')


@register_provider
class AppleWebKitPTP(AppleWebKitMixin['AppleWebKitPTP'], PoTokenProvider):
    __slots__ = ('_bg_cache', '_js_log', '_page_ready')
    PROVIDER_NAME = AppleWebKitMixin.PROVIDER_NAME
    _SUPPORTED_CONTEXTS = (PoTokenContext.GVS, PoTokenContext.PLAYER, PoTokenContext.SUBS)
    _SUPPORTED_CLIENTS = WEBPO_CLIENTS
    # all requests go through _request_webpage
    _SUPPORTED_EXTERNAL_REQUEST_FEATURES = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ie = py_typecast(_IEWithAttr, self.ie)
        self._bg_cache = {}
        self._js_log = []
        self._page_ready = False
        self._try_init_factory()

    # region: BotGuard challenge

    def _fetch_text(self, url, pot_request, *, data=None, headers=None):
        request = Request(
            url, data=json.dumps(data).encode() if data is not None else None,
            headers={'user-agent': self._user_agent(pot_request), **(headers or {})})
        try:
            response = self._request_webpage(request, pot_request, note=False)
        except Exception as e:
            detail = ''
            response = getattr(e, 'response', None)
            if response is not None:
                with contextlib.suppress(Exception):
                    detail = response.read().decode('utf-8', 'replace')[:300]
            raise PoTokenProviderError(f'Request to {url} failed: {e!r} {detail}') from e
        try:
            return response.read().decode('utf-8', 'replace')
        finally:
            response.close()

    def _user_agent(self, pot_request):
        return (pot_request.innertube_context.get('client', {}).get('userAgent')
                or _DEFAULT_UA)

    def _get_challenge(self, pot_request):
        now = time.monotonic()
        cached = self._bg_cache.get('challenge')
        if cached and cached[0] > now:
            return cached[1]

        self.logger.debug('Fetching a BotGuard challenge')
        html = self._fetch_text(_HOMEPAGE_URL, pot_request, headers={'accept-language': 'en-US,en;q=0.7'})

        ytcfg = re.search(r'ytcfg\.set\((\{.+?\})\);', html, re.S)
        att = re.search(r'window\.ytAtN\(\s*(\{[\s\S]*?\})\s*\)', html)
        if not ytcfg or not att:
            raise PoTokenProviderError(
                f'Could not extract the BotGuard challenge from {_HOMEPAGE_URL}'
                f'{provider_bug_report_message(self)}')

        payload = self._loose_json(att.group(1))
        challenge = (payload.get('R') or {}).get('bgChallenge') or {}
        interpreter_url = (challenge.get('interpreterUrl') or {}).get(
            'privateDoNotAccessOrElseTrustedResourceUrlWrappedValue')
        if not challenge.get('program') or not challenge.get('globalName') or not interpreter_url:
            raise PoTokenProviderError(
                f'Incomplete BotGuard challenge in {_HOMEPAGE_URL}{provider_bug_report_message(self)}')

        interpreter = self._fetch_text(_INTERPRETER_BASE + interpreter_url, pot_request)
        data = {
            'program': challenge['program'],
            'globalName': challenge['globalName'],
            'interpreter': interpreter,
            'ytcfg': json.loads(ytcfg.group(1)),
        }
        self._bg_cache['challenge'] = (now + _CHALLENGE_TTL, data)
        return data

    @staticmethod
    def _loose_json(text):
        """Parse the JS object literal YouTube embeds (bgutils' parseLooseJSON)."""
        text = re.sub(r'\\x([0-9A-Fa-f]{2})', lambda m: chr(int(m.group(1), 16)), text)
        text = re.sub(r',\s*([}\]])', r'\1', text)
        text = re.sub(r"'((?:[^'\\]|\\.)*)'", lambda m: json.dumps(m.group(1).replace("\\'", "'")), text)
        text = re.sub(r'([{,])\s*([A-Za-z0-9_$]+)\s*:', r'\1"\2":', text)
        data = json.loads(text)
        for key, value in list(data.items()):
            if isinstance(value, str) and value.strip()[:1] in ('{', '['):
                with contextlib.suppress(ValueError):
                    data[key] = json.loads(value)
        return data

    # endregion: BotGuard challenge

    # region: JS execution

    def _on_script_log(self, msg):
        assert isinstance(msg, dict)
        ltype, args = WKJS_LogType(msg['logType']), msg['argsArr']
        for arg in args:
            if isinstance(arg, str):
                self._js_log.append((ltype, arg))

    def _run_js(self, body, *, action, timeout=60.0):
        """Run an async JS body in the webview and return its logged JSON payload."""
        del self._js_log[:]
        webview = self._get_webview_lazy()
        webview.on_script_log(self._on_script_log)
        script = (
            'try {\n'
            f'{body}\n'
            '} catch (e) { console.error(String((e && e.stack) || e)); }\n'
            "console.log('__awj_pot_done__');\n"
        )
        try:
            webview.execute_js(script)
        except WKJS_UncaughtException as e:
            raise PoTokenProviderError(f'{action} failed in Apple WebKit: {e!r}') from e

        deadline = time.monotonic() + timeout
        reported = 0
        while True:
            logs = list(self._js_log)
            for ltype, text in logs[reported:]:
                if ltype is WKJS_LogType.ERR and text.strip():
                    raise PoTokenProviderError(
                        f'{action} failed in Apple WebKit: {text.strip()[:500]}')
            reported = len(logs)
            payloads = [text[len(_RESULT_PREFIX):] for ltype, text in logs
                        if ltype is WKJS_LogType.INFO and text.startswith(_RESULT_PREFIX)]
            if payloads:
                try:
                    return json.loads(payloads[-1])
                except ValueError:
                    raise PoTokenProviderError(
                        f'{action} returned unreadable data{provider_bug_report_message(self)}') from None
            if any(ltype is WKJS_LogType.INFO and text.strip() == '__awj_pot_done__' for ltype, text in logs):
                raise PoTokenProviderError(
                    f'{action} produced no result{provider_bug_report_message(self)}')
            if time.monotonic() > deadline:
                raise PoTokenProviderError(
                    f'{action} timed out in Apple WebKit{provider_bug_report_message(self)}')
            time.sleep(0.05)

    def _ensure_page(self, webview):
        """BotGuard needs a real youtube.com document, not a blank webview."""
        if self._page_ready:
            return
        self.logger.debug('Loading a youtube.com document for BotGuard')
        webview.navigate_to(_PAGE_URL, _PAGE_HTML)
        self._page_ready = True

    def _load_vm(self, challenge, action):
        body = f'''
globalThis.yt = {{ config_: {json.dumps(challenge['ytcfg'])} }};
if (typeof window !== 'undefined') window.yt = globalThis.yt;
new Function({json.dumps(challenge['interpreter'])})();
const vm = globalThis[{json.dumps(challenge['globalName'])}];
if (!vm || typeof vm.a !== 'function') throw new Error('BotGuard VM did not load');
let resolveSetup;
const setupPromise = new Promise((resolve) => {{ resolveSetup = resolve; }});
const setup = (asyncSnapshot, shutdown, passEvent) => resolveSetup({{ asyncSnapshot, shutdown, passEvent }});
const noop = () => {{}};
await vm.a({json.dumps(challenge['program'])}, setup, true, undefined, noop,
    [[], []], undefined, false, [noop, noop, noop, noop, noop]);
const vmFns = await setupPromise;
const webPoSignalOutput = [];
const botguardResponse = await new Promise((resolve, reject) => {{
    const pending = vmFns.asyncSnapshot(resolve, [undefined, undefined, webPoSignalOutput, undefined]);
    if (pending && pending.catch) pending.catch(reject);
}});
if (!botguardResponse) throw new Error('Empty BotGuard response');
globalThis.__apple_webkit_jsi_pot = {{ webPoSignalOutput }};
console.log('__awj_pot_result__' + JSON.stringify({{ response: botguardResponse }}));
'''
        result = self._run_js(body, action=action)
        if not result.get('response'):
            raise PoTokenProviderError(f'{action} produced no BotGuard response{provider_bug_report_message(self)}')
        return result['response']

    def _mint(self, integrity_token, content_binding, action):
        token_b64 = integrity_token.replace('-', '+').replace('_', '/')
        body = f'''
const state = globalThis.__apple_webkit_jsi_pot;
if (!state || !state.webPoSignalOutput || typeof state.webPoSignalOutput[0] !== 'function')
    throw new Error('BotGuard minter is not available');
const integrityToken = Uint8Array.from(atob({json.dumps(token_b64)}), (c) => c.charCodeAt(0));
const mint = await state.webPoSignalOutput[0](integrityToken);
if (typeof mint !== 'function') throw new Error('BotGuard minter creation failed');
const minted = await mint(new TextEncoder().encode({json.dumps(content_binding)}));
if (!minted || !minted.length) throw new Error('Empty PO Token');
let binary = '';
for (const byte of minted) binary += String.fromCharCode(byte);
console.log('__awj_pot_result__' + JSON.stringify({{
    token: btoa(binary).replace(/\\+/g, '-').replace(/\\//g, '_'),
}}));
'''
        result = self._run_js(body, action=action)
        token = result.get('token')
        if not token:
            raise PoTokenProviderError(f'{action} produced no PO Token{provider_bug_report_message(self)}')
        return token

    # endregion: JS execution

    def _real_request_pot(self, request: PoTokenRequest) -> PoTokenResponse:
        content_binding, binding_type = get_webpo_content_binding(request)
        if not content_binding:
            raise PoTokenProviderRejectedRequest(
                f'No WebPO content binding for this request ({self.PROVIDER_NAME})')
        self.logger.debug(
            'Generating a PO Token bound to '
            f'{binding_type.value if binding_type else "unknown"}')

        self._ensure_page(self._get_webview_lazy())
        challenge = self._get_challenge(request)
        botguard_response = self._load_vm(challenge, 'BotGuard snapshot')

        raw = self._fetch_text(
            _GENERATE_IT_URL, request, data=[_REQUEST_KEY, botguard_response],
            headers={
                'content-type': 'application/json+protobuf',
                'x-goog-api-key': _GOOG_API_KEY,
                'x-user-agent': 'grpc-web-javascript/0.1',
            })
        try:
            integrity = json.loads(raw)
        except ValueError:
            raise PoTokenProviderError(
                f'Unexpected GenerateIT response: {raw[:120]!r}{provider_bug_report_message(self)}') from None
        fields = [*list(integrity), None, None, None]
        integrity_token, ttl, _refresh, fallback_token = fields[:4]
        if not isinstance(integrity_token, str) or not integrity_token:
            if fallback_token:
                raise PoTokenProviderError(
                    'YouTube returned a fallback token instead of an integrity token: the BotGuard '
                    f'response was not trusted (page context){provider_bug_report_message(self)}')
            raise PoTokenProviderError(
                f'GenerateIT did not return an integrity token '
                f'(response fields: {[type(f).__name__ for f in fields]}){provider_bug_report_message(self)}')

        po_token = self._mint(integrity_token, content_binding, 'PO Token minting')
        self.logger.info(f'PO Token generated ({len(po_token)} chars)')
        return PoTokenResponse(
            po_token=po_token,
            expires_at=int(time.time()) + ttl if isinstance(ttl, int) else None,
        )


@register_preference(AppleWebKitPTP)
def apple_webkit_ptp_preference(provider: PoTokenProvider, request: PoTokenRequest) -> int:
    # prefer this over any other provider: it needs no external service
    return 500

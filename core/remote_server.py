"""Локальный Wi-Fi пульт TimerOFF: HTTP-сервер, токен доступа и состояние таймера.

Сервер живёт в отдельном потоке и никогда не трогает Qt-объекты напрямую:
команды уходят через сигналы (queued connection), а состояние обновляет
провайдер, вызываемый в главном потоке по QTimer.
"""

from __future__ import annotations

import json
import secrets
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from config import ActionMode
from core import i18n
from core.i18n import tr

PORT_MIN = 1024
PORT_MAX = 65535
PORT_SCAN_LIMIT = 50
MAX_BODY_BYTES = 64 * 1024

StateProvider = Callable[[], dict[str, object]]


def detect_lan_ip() -> str:
    """IPv4-адрес компьютера в локальной сети без отправки реального трафика."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.connect(("8.8.8.8", 80))
            except OSError:
                sock.connect(("10.255.255.255", 1))
            address = sock.getsockname()[0]
            if address and not address.startswith("127."):
                return str(address)
    except OSError:
        pass
    try:
        address = socket.gethostbyname(socket.gethostname())
        if address and not address.startswith("127."):
            return address
    except OSError:
        pass
    return "127.0.0.1"


def _clamp_port(value: object) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 8765
    return max(PORT_MIN, min(PORT_MAX - PORT_SCAN_LIMIT, number))


def _read_int(value: object, low: int, high: int) -> int | None:
    """Целое из JSON-значения в пределах; всё остальное — None."""
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if number < low or number > high:
        return None
    return number


def _read_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "on", "yes"):
            return True
        if lowered in ("0", "false", "off", "no"):
            return False
    return None


class _RemoteHTTPServer(ThreadingHTTPServer):
    """Потоковый HTTP-сервер с ссылкой на владельца RemoteServer."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16
    remote: "RemoteServer"


class _RemoteHandler(BaseHTTPRequestHandler):
    """Тихий обработчик: страница пульта, манифест, иконка и JSON API."""

    server_version = "TimerOFFRemote/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 5

    def log_message(self, format: str, *args: object) -> None:
        pass

    @property
    def _remote(self) -> "RemoteServer":
        return self.server.remote  # type: ignore[attr-defined]

    def _query(self) -> dict[str, list[str]]:
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)

    def _authorized(self, query: dict[str, list[str]]) -> bool:
        supplied = self.headers.get("X-Token", "")
        if not supplied:
            values = query.get("t")
            supplied = values[0] if values else ""
        if not supplied:
            return False
        try:
            supplied_bytes = supplied.encode("utf-8")
            expected_bytes = self._remote.token.encode("utf-8")
        except (UnicodeError, AttributeError, TypeError):
            return False
        return bool(supplied_bytes) and secrets.compare_digest(supplied_bytes, expected_bytes)

    def _send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD" and data:
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _send_json(self, payload: dict[str, object], status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(data, "application/json; charset=utf-8", status)

    def _send_text(self, text: str, status: int = 200) -> None:
        self._send_bytes(text.encode("utf-8"), "text/plain; charset=utf-8", status)

    def _send_empty(self, status: int) -> None:
        try:
            self.send_response(status)
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = self._query()
        if path == "/favicon.ico":
            self._send_empty(204)
            return
        if not self._authorized(query):
            self._send_text(tr("remote.msg.forbidden"), 403)
            return
        if path in ("/", "/index.html"):
            self._send_bytes(
                self._remote.page_html().encode("utf-8"),
                "text/html; charset=utf-8",
            )
            return
        if path == "/manifest.json":
            self._send_bytes(
                self._remote.manifest().encode("utf-8"),
                "application/manifest+json; charset=utf-8",
            )
            return
        if path == "/icon.svg":
            self._send_bytes(
                self._remote.icon_svg().encode("utf-8"), "image/svg+xml; charset=utf-8"
            )
            return
        if path == "/api/state":
            self._send_json(self._remote.public_state())
            return
        self._send_text(tr("remote.msg.not_found"), 404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        query = self._query()
        if not self._authorized(query):
            self._send_text(tr("remote.msg.forbidden"), 403)
            return
        if parsed.path != "/api/command":
            self._send_text(tr("remote.msg.not_found"), 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json({"ok": False, "message": tr("remote.msg.empty")}, 400)
            return
        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, OSError):
            self._send_json({"ok": False, "message": tr("remote.msg.bad_json")}, 400)
            return
        if not isinstance(payload, dict):
            self._send_json({"ok": False, "message": tr("remote.msg.expected_object")}, 400)
            return
        ok, message = self._remote.handle_command(payload.get("action"), payload)
        self._send_json({"ok": ok, "message": message}, 200 if ok else 400)


class RemoteServer(QObject):
    """Мост между HTTP-потоком и Qt: команды сигналами, состояние — снимком."""

    start_requested = pyqtSignal(int)
    add_time_requested = pyqtSignal(int)
    pause_toggle_requested = pyqtSignal()
    cancel_requested = pyqtSignal()
    mode_requested = pyqtSignal(object)
    volume_requested = pyqtSignal(int)
    turn_off_monitors_requested = pyqtSignal()
    download_toggle_requested = pyqtSignal(bool)

    def __init__(self, config: object, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._server: _RemoteHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._shutdown_thread: threading.Thread | None = None
        self._state: dict[str, object] = {}
        self._state_lock = threading.Lock()
        self._provider: StateProvider | None = None
        self._port = 0
        self._pull_timer = QTimer(self)
        self._pull_timer.setInterval(1000)
        self._pull_timer.timeout.connect(self._pull_state)

    @property
    def token(self) -> str:
        return str(getattr(self._config, "remote_token", "") or "")

    @property
    def is_running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int:
        return self._port

    def set_state_provider(self, provider: StateProvider) -> None:
        self._provider = provider
        self._pull_state()

    def set_state(self, state: dict[str, object]) -> None:
        with self._state_lock:
            self._state = dict(state)

    def snapshot(self) -> dict[str, object]:
        with self._state_lock:
            return dict(self._state)

    def public_state(self) -> dict[str, object]:
        state = self.snapshot()
        state["server_time"] = int(time.time())
        return state

    def start(self, host: str = "0.0.0.0") -> int:
        """Запускает сервер на первом свободном порту; возвращает фактический порт."""
        if self._server is not None:
            return self._port
        pending = self._shutdown_thread
        if pending is not None and pending.is_alive():
            pending.join(timeout=2.0)
        self._shutdown_thread = None
        base = _clamp_port(getattr(self._config, "remote_port", 8765))
        upper = min(PORT_MAX, base + PORT_SCAN_LIMIT)
        server: _RemoteHTTPServer | None = None
        for port in range(base, upper + 1):
            try:
                server = _RemoteHTTPServer((host, port), _RemoteHandler)
                break
            except OSError:
                server = None
        if server is None:
            raise OSError(tr("remote.port_busy"))
        server.remote = self
        self._server = server
        self._port = int(server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="TimerOFFRemote",
            daemon=True,
        )
        self._thread.start()
        self._pull_state()
        self._pull_timer.start()
        if host == "0.0.0.0" and self._port != getattr(self._config, "remote_port", 0):
            self._config.remote_port = self._port  # type: ignore[attr-defined]
            save = getattr(self._config, "save", None)
            if callable(save):
                try:
                    save()
                except OSError:
                    pass
        return self._port

    def stop(self) -> None:
        """Останавливает пульт, не блокируя GUI-поток ожиданием serve_forever."""
        self._pull_timer.stop()
        server = self._server
        thread = self._thread
        self._server = None
        self._thread = None
        self._port = 0
        if server is not None:
            closer = threading.Thread(
                target=self._shutdown_server,
                args=(server, thread),
                name="TimerOFFRemoteStop",
                daemon=True,
            )
            self._shutdown_thread = closer
            closer.start()

    @staticmethod
    def _shutdown_server(
        server: _RemoteHTTPServer,
        thread: threading.Thread | None,
    ) -> None:
        try:
            server.shutdown()
        except OSError:
            pass
        try:
            server.server_close()
        except OSError:
            pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def url(self, host: str | None = None) -> str:
        address = host or detect_lan_ip()
        return f"http://{address}:{self._port}/?t={urllib.parse.quote(self.token)}"

    def manifest(self) -> str:
        token = urllib.parse.quote(self.token)
        return json.dumps(
            {
                "name": tr("remote.manifest.name"),
                "short_name": "TimerOFF",
                "description": tr("remote.manifest.description"),
                "start_url": f"/?t={token}",
                "scope": "/",
                "display": "standalone",
                "orientation": "portrait",
                "background_color": "#0D1117",
                "theme_color": "#0D1117",
                "icons": [
                    {
                        "src": f"/icon.svg?t={token}",
                        "sizes": "any",
                        "type": "image/svg+xml",
                        "purpose": "any maskable",
                    }
                ],
            },
            ensure_ascii=False,
        )

    def icon_svg(self) -> str:
        return _ICON_SVG.replace("__ACCENT__", self._accent())

    def page_html(self) -> str:
        lang = i18n.get_language()
        str_map = {
            "mode_names": {
                "shutdown": tr("remote.mode.shutdown"),
                "sleep": tr("remote.mode.sleep"),
                "reboot": tr("remote.mode.reboot"),
            },
            "state_running": tr("remote.state.running"),
            "state_waiting": tr("remote.state.waiting"),
            "state_paused": tr("remote.state.paused"),
            "btn_pause": tr("remote.btn.pause"),
            "btn_resume": tr("remote.btn.resume"),
            "toast_done": tr("remote.toast.done"),
            "toast_error": tr("remote.toast.error"),
            "toast_no_connection": tr("remote.toast.no_connection"),
            "toast_no_response": tr("remote.toast.no_response"),
            "confirm_stop": tr("remote.confirm.stop"),
            "download_hint": tr("remote.hint.download"),
            "waiting": tr("remote.waiting"),
            "direction_in": tr("remote.direction.in"),
            "direction_out": tr("remote.direction.out"),
            "unit_mb_s": tr("units.mb_s"),
            "unit_mbit_s": tr("units.mbit_s"),
            "online": tr("remote.online"),
            "offline": tr("remote.offline"),
        }
        replacements = {
            "{{LANG}}": lang,
            "{{TITLE}}": tr("remote.title"),
            "{{BRAND_SUB}}": tr("remote.brand_sub"),
            "{{ONLINE}}": tr("remote.online"),
            "{{STATE_WAITING}}": tr("remote.state.waiting"),
            "{{MODE_NAME_SHUTDOWN}}": tr("remote.mode.shutdown"),
            "{{PAUSE_BTN}}": tr("remote.btn.pause"),
            "{{STOP_BTN}}": tr("remote.btn.stop"),
            "{{SECTION_MODE}}": tr("remote.section.mode"),
            "{{MODE_BTN_SHUTDOWN}}": tr("remote.mode_btn.shutdown"),
            "{{MODE_BTN_SLEEP}}": tr("remote.mode_btn.sleep"),
            "{{MODE_BTN_REBOOT}}": tr("remote.mode_btn.reboot"),
            "{{SECTION_TIMER}}": tr("remote.section.timer"),
            "{{ADD15}}": tr("remote.add15"),
            "{{ADD30}}": tr("remote.add30"),
            "{{ADD60}}": tr("remote.add60"),
            "{{MINUTES_LABEL}}": tr("remote.label.minutes"),
            "{{UNIT_MIN}}": tr("remote.unit.min"),
            "{{START_BTN}}": tr("remote.btn.start"),
            "{{HINT_PRESETS}}": tr("remote.hint.presets"),
            "{{SECTION_VOLUME}}": tr("remote.section.volume"),
            "{{VOLUME_LABEL}}": tr("remote.label.volume"),
            "{{SECTION_SCREEN}}": tr("remote.section.screen"),
            "{{SCREEN_BTN}}": tr("remote.btn.screen_off"),
            "{{HINT_SCREEN}}": tr("remote.hint.screen"),
            "{{SECTION_DOWNLOAD}}": tr("remote.section.download"),
            "{{HINT_DOWNLOAD}}": tr("remote.hint.download"),
            "__STR_JSON__": json.dumps(str_map, ensure_ascii=False),
            "__ACCENT__": self._accent(),
            "__TOKEN_URI__": urllib.parse.quote(self.token),
            "__TOKEN__": json.dumps(self.token),
        }
        html = _PAGE_HTML
        for token, value in replacements.items():
            html = html.replace(token, value)
        return html

    def _accent(self) -> str:
        accent = str(self.snapshot().get("accent") or "#58A6FF")
        if len(accent) == 7 and accent.startswith("#"):
            return accent
        return "#58A6FF"

    def _pull_state(self) -> None:
        if self._provider is None:
            return
        try:
            state = self._provider()
        except Exception:
            return
        if isinstance(state, dict):
            self.set_state(state)

    def handle_command(self, action: object, payload: dict[str, object]) -> tuple[bool, str]:
        """Проверяет команду из JSON и ставит её в очередь главного потока."""
        if not isinstance(action, str):
            return False, tr("remote.msg.need_action")
        if action == "start":
            minutes = _read_int(payload.get("minutes"), 1, 1440)
            if minutes is None:
                return False, tr("remote.msg.minutes_range")
            mode = payload.get("mode")
            if isinstance(mode, str):
                try:
                    self.mode_requested.emit(ActionMode(mode))
                except ValueError:
                    return False, tr("remote.msg.unknown_mode")
            self.start_requested.emit(minutes * 60)
            return True, tr("remote.msg.started", minutes=minutes)
        if action == "add_time":
            minutes = _read_int(payload.get("minutes"), 1, 1440)
            if minutes is None:
                return False, tr("remote.msg.minutes_range")
            self.add_time_requested.emit(minutes * 60)
            return True, tr("remote.msg.added", minutes=minutes)
        if action == "toggle_pause":
            if not bool(self.snapshot().get("active")):
                return False, tr("remote.msg.not_running")
            self.pause_toggle_requested.emit()
            return True, tr("remote.msg.pause_toggled")
        if action == "cancel":
            self.cancel_requested.emit()
            return True, tr("remote.msg.stopped")
        if action == "set_mode":
            mode = payload.get("mode")
            if not isinstance(mode, str):
                return False, tr("remote.msg.need_mode")
            try:
                self.mode_requested.emit(ActionMode(mode))
            except ValueError:
                return False, tr("remote.msg.unknown_mode")
            return True, tr("remote.msg.mode_changed")
        if action == "set_volume":
            volume = _read_int(payload.get("value"), 0, 100)
            if volume is None:
                return False, tr("remote.msg.volume_range")
            self.volume_requested.emit(volume)
            return True, tr("remote.msg.volume_set", volume=volume)
        if action == "turn_off_monitors":
            self.turn_off_monitors_requested.emit()
            return True, tr("remote.msg.screens_off")
        if action == "download_toggle":
            enabled = _read_bool(payload.get("enabled"))
            if enabled is None:
                return False, tr("remote.msg.need_bool")
            self.download_toggle_requested.emit(enabled)
            return True, tr("remote.msg.download_on") if enabled else tr("remote.msg.download_off")
        return False, tr("remote.msg.unknown_action")


_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="14" fill="#11151D"/>
<circle cx="32" cy="34" r="19" fill="none" stroke="__ACCENT__" stroke-width="5"/>
<rect x="25" y="5" width="14" height="6" rx="2" fill="__ACCENT__"/>
<rect x="29" y="8" width="6" height="6" rx="1.5" fill="__ACCENT__"/>
<path d="M32 34 L40 25" stroke="#F3F5F9" stroke-width="4.5" stroke-linecap="round"/>
</svg>"""

_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="{{LANG}}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0D1117">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="TimerOFF">
<title>{{TITLE}}</title>
<link rel="manifest" href="/manifest.json?t=__TOKEN_URI__">
<link rel="icon" type="image/svg+xml" href="/icon.svg?t=__TOKEN_URI__">
<link rel="apple-touch-icon" href="/icon.svg?t=__TOKEN_URI__">
<style>
:root {
  --accent: __ACCENT__;
  --bg: #0D1117;
  --card: #161B22;
  --card-hi: #1C2330;
  --line: rgba(255, 255, 255, 0.08);
  --text: #F3F5F9;
  --muted: #8B95A7;
  --danger: #FF6B6B;
  --sleep: #A371F7;
  --reboot: #FF7A45;
}
* { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
html, body { margin: 0; min-height: 100%; }
body {
  background:
    radial-gradient(120% 70% at 50% -10%, color-mix(in srgb, var(--accent) 22%, transparent), transparent 62%),
    var(--bg);
  color: var(--text);
  font-family: "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif;
  padding: env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);
}
.app { width: 100%; max-width: 520px; margin: 0 auto; padding: 18px 16px 36px; }
header { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 16px; }
.brand { display: flex; align-items: baseline; gap: 7px; font-size: 15px; font-weight: 800; letter-spacing: 0.4px; }
.brand .mark { color: var(--accent); font-size: 20px; line-height: 1; }
.brand .sub { color: var(--muted); font-size: 11px; font-weight: 600; letter-spacing: 1px; text-transform: uppercase; }
.head-right { display: flex; align-items: center; gap: 10px; }
.net { font-size: 11px; font-weight: 600; color: var(--muted); white-space: nowrap; }
.net.online { color: var(--accent); }
.net.offline { color: var(--danger); }
.clock { font-family: "Cascadia Mono", Consolas, monospace; font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 18px; padding: 15px; margin-bottom: 12px; }
.card h2 { margin: 0; font-size: 11px; font-weight: 700; letter-spacing: 1px; text-transform: uppercase; color: var(--muted); }
.hero { background: linear-gradient(160deg, var(--card-hi), var(--card)); border: 1px solid var(--line); border-radius: 22px; padding: 18px; margin-bottom: 12px; }
.hero-top { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 6px; }
.state { font-size: 13px; font-weight: 700; color: var(--muted); }
.state.live { color: var(--accent); }
.state.paused { color: var(--sleep); }
.mode-name { font-size: 11px; font-weight: 600; color: var(--muted); }
.time { font-family: "Cascadia Mono", Consolas, monospace; font-size: clamp(42px, 15vw, 66px); font-weight: 600; letter-spacing: -1px; line-height: 1.05; font-variant-numeric: tabular-nums; text-align: center; margin: 6px 0 10px; }
.progress { height: 4px; border-radius: 2px; background: rgba(255,255,255,0.07); overflow: hidden; margin-bottom: 14px; }
.progress span { display: block; height: 100%; width: 0; background: var(--accent); border-radius: 2px; transition: width 0.45s linear; }
.hero-actions { display: flex; gap: 8px; }
.btn { appearance: none; border: 1px solid var(--line); background: var(--card-hi); color: var(--text); border-radius: 12px; min-height: 46px; padding: 0 16px; font-family: inherit; font-size: 14px; font-weight: 700; cursor: pointer; transition: filter 0.15s ease, opacity 0.15s ease; }
.btn:active { filter: brightness(1.22); }
.btn:disabled { opacity: 0.38; cursor: default; }
.btn.primary { background: var(--accent); border-color: var(--accent); color: #0D1117; flex: 1; }
.btn.danger { background: transparent; border-color: rgba(255,107,107,0.4); color: var(--danger); flex: 0 0 auto; }
.mode { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-top: 12px; }
.mode button { min-height: 42px; border-radius: 11px; border: 1px solid var(--line); background: transparent; color: var(--muted); font-family: inherit; font-size: 12px; font-weight: 700; cursor: pointer; }
.mode button.active { color: var(--text); background: var(--card-hi); border-color: var(--accent); }
.mode button.active[data-mode="sleep"] { border-color: var(--sleep); color: #D8C4FF; }
.mode button.active[data-mode="reboot"] { border-color: var(--reboot); color: #FFC1A8; }
.presets { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-top: 12px; }
.presets button { min-height: 44px; border-radius: 11px; border: 1px solid var(--line); background: transparent; color: var(--text); font-family: inherit; font-size: 14px; font-weight: 700; cursor: pointer; }
.custom { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.custom input { width: 84px; min-height: 46px; border-radius: 11px; border: 1px solid var(--line); background: var(--bg); color: var(--text); font-family: inherit; font-size: 18px; font-weight: 700; text-align: center; }
.custom span { color: var(--muted); font-size: 13px; }
.custom .btn { flex: 1; }
.hint { margin: 10px 0 0; color: var(--muted); font-size: 11px; line-height: 1.45; }
.vol-head { display: flex; align-items: center; justify-content: space-between; }
.vol-head span { font-size: 12px; color: var(--accent); font-weight: 700; }
input[type="range"] { width: 100%; margin: 14px 0 2px; accent-color: var(--accent); }
.row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.switch { position: relative; width: 46px; height: 26px; flex: 0 0 auto; }
.switch input { position: absolute; opacity: 0; width: 100%; height: 100%; margin: 0; cursor: pointer; }
.switch span { position: absolute; inset: 0; border-radius: 20px; background: rgba(255,255,255,0.11); transition: background 0.15s ease; pointer-events: none; }
.switch span::after { content: ""; position: absolute; width: 20px; height: 20px; left: 3px; top: 3px; border-radius: 50%; background: #FFFFFF; transition: transform 0.16s ease; }
.switch input:checked + span { background: var(--accent); }
.switch input:checked + span::after { transform: translateX(20px); }
.toast { position: fixed; left: 50%; bottom: calc(24px + env(safe-area-inset-bottom)); transform: translate(-50%, 12px); background: var(--card-hi); border: 1px solid var(--line); color: var(--text); padding: 11px 16px; border-radius: 12px; font-size: 13px; font-weight: 600; opacity: 0; pointer-events: none; transition: opacity 0.18s ease, transform 0.18s ease; max-width: calc(100vw - 40px); text-align: center; }
.toast.show { opacity: 1; transform: translate(-50%, 0); }
.toast.error { border-color: rgba(255,107,107,0.5); color: #FFB4B4; }
@media (prefers-reduced-motion: reduce) { .progress span, .toast, .switch span::after { transition: none; } }
</style>
</head>
<body>
<div class="app">
  <header>
    <div class="brand"><span class="mark">&#9719;</span>TimerOFF<span class="sub">{{BRAND_SUB}}</span></div>
    <div class="head-right"><span id="net" class="net online">{{ONLINE}}</span><span id="clock" class="clock">--:--</span></div>
  </header>

  <section class="hero">
    <div class="hero-top">
      <span id="stateLabel" class="state">{{STATE_WAITING}}</span>
      <span id="modeLabel" class="mode-name">{{MODE_NAME_SHUTDOWN}}</span>
    </div>
    <div id="time" class="time">00:00:00</div>
    <div class="progress"><span id="bar"></span></div>
    <div class="hero-actions">
      <button id="pauseBtn" class="btn primary" disabled>{{PAUSE_BTN}}</button>
      <button id="stopBtn" class="btn danger" disabled>{{STOP_BTN}}</button>
    </div>
  </section>

  <section class="card">
    <h2>{{SECTION_MODE}}</h2>
    <div class="mode" id="modeGroup">
      <button data-mode="shutdown">{{MODE_BTN_SHUTDOWN}}</button>
      <button data-mode="sleep">{{MODE_BTN_SLEEP}}</button>
      <button data-mode="reboot">{{MODE_BTN_REBOOT}}</button>
    </div>
  </section>

  <section class="card">
    <h2>{{SECTION_TIMER}}</h2>
    <div class="presets">
      <button data-add="15">{{ADD15}}</button>
      <button data-add="30">{{ADD30}}</button>
      <button data-add="60">{{ADD60}}</button>
    </div>
    <div class="custom">
      <input id="minutes" type="number" min="1" max="1440" inputmode="numeric" value="30" aria-label="{{MINUTES_LABEL}}">
      <span>{{UNIT_MIN}}</span>
      <button id="startBtn" class="btn primary">{{START_BTN}}</button>
    </div>
    <p class="hint">{{HINT_PRESETS}}</p>
  </section>

  <section class="card">
    <div class="vol-head"><h2>{{SECTION_VOLUME}}</h2><span id="volLabel">--</span></div>
    <input id="volume" type="range" min="0" max="100" step="1" value="50" aria-label="{{VOLUME_LABEL}}">
  </section>

  <section class="card">
    <h2>{{SECTION_SCREEN}}</h2>
    <button id="screenBtn" class="btn">{{SCREEN_BTN}}</button>
    <p class="hint">{{HINT_SCREEN}}</p>
  </section>

  <section class="card">
    <div class="row"><h2>{{SECTION_DOWNLOAD}}</h2><label class="switch"><input id="download" type="checkbox"><span></span></label></div>
    <p id="downloadHint" class="hint">{{HINT_DOWNLOAD}}</p>
  </section>

  <div id="toast" class="toast"></div>
</div>
<script>
const TOKEN = __TOKEN__;
const STR = __STR_JSON__;
let token = TOKEN;
let state = { active: false, paused: false, remaining: 0, total: 0, mode: "shutdown", volume: null, download: false, mbps: 0, download_direction: "in" };
let draggingVolume = false;
let fetching = false;
let toastTimer = null;
let volumeTimer = null;

const $ = (id) => document.getElementById(id);
const pad = (value) => String(value).padStart(2, "0");

function initToken() {
  try {
    const url = new URL(window.location.href);
    const fromUrl = url.searchParams.get("t");
    if (fromUrl) {
      token = fromUrl;
      localStorage.setItem("timeroff_token", fromUrl);
      url.searchParams.delete("t");
      history.replaceState(null, "", url.pathname + (url.search || ""));
      return;
    }
    token = localStorage.getItem("timeroff_token") || TOKEN;
  } catch (error) {
    token = TOKEN;
  }
}

function formatTime(total) {
  let seconds = Math.max(0, Math.floor(Number(total) || 0));
  const hours = Math.floor(seconds / 3600);
  seconds %= 3600;
  const minutes = Math.floor(seconds / 60);
  return pad(hours) + ":" + pad(minutes) + ":" + pad(seconds % 60);
}

function setOnline(online) {
  const net = $("net");
  net.textContent = online ? STR.online : STR.offline;
  net.className = "net " + (online ? "online" : "offline");
}

function showToast(message, ok) {
  const toast = $("toast");
  toast.textContent = message;
  toast.classList.toggle("error", !ok);
  toast.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("show"), 2400);
}

function api(path, options) {
  const url = new URL(path, window.location.origin);
  url.searchParams.set("t", token);
  return fetch(url.toString(), Object.assign({ cache: "no-store" }, options || {}));
}

async function fetchState() {
  if (fetching) return;
  fetching = true;
  try {
    let response = await api("/api/state");
    if (response.status === 403 && token !== TOKEN) {
      token = TOKEN;
      try { localStorage.setItem("timeroff_token", TOKEN); } catch (error) { /* нет доступа */ }
      response = await api("/api/state");
    }
    if (!response.ok) throw new Error("state");
    render(await response.json());
    setOnline(true);
  } catch (error) {
    setOnline(false);
  } finally {
    fetching = false;
  }
}

async function command(action, extra, quiet) {
  const payload = Object.assign({ action: action }, extra || {});
  try {
    const response = await api("/api/command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await response.json().catch(() => ({ ok: false, message: STR.toast_no_response }));
    if (!quiet) showToast(data.message || (data.ok ? STR.toast_done : STR.toast_error), !!data.ok);
    if (data.ok) fetchState();
    return !!data.ok;
  } catch (error) {
    setOnline(false);
    if (!quiet) showToast(STR.toast_no_connection, false);
    return false;
  }
}

function render(next) {
  state = next || state;
  const active = !!state.active;
  const paused = !!state.paused;
  const remaining = Number(state.remaining) || 0;
  const total = Number(state.total) || 0;

  $("time").textContent = formatTime(active ? remaining : 0);
  const label = $("stateLabel");
  label.textContent = active ? (paused ? STR.state_paused : STR.state_running) : STR.state_waiting;
  label.className = "state" + (active ? (paused ? " paused" : " live") : "");
  $("bar").style.width = active && total > 0
    ? Math.max(0, Math.min(100, remaining / total * 100)).toFixed(2) + "%"
    : "0%";
  $("pauseBtn").disabled = !active;
  $("pauseBtn").textContent = paused ? STR.btn_resume : STR.btn_pause;
  $("stopBtn").disabled = !active;

  const mode = STR.mode_names[state.mode] ? state.mode : "shutdown";
  $("modeLabel").textContent = STR.mode_names[mode];
  document.querySelectorAll("#modeGroup button").forEach((button) => {
    button.classList.toggle("active", button.dataset.mode === mode);
  });

  if (typeof state.volume === "number") {
    $("volLabel").textContent = state.volume + "%";
    if (!draggingVolume) $("volume").value = String(state.volume);
  } else {
    $("volLabel").textContent = "--";
  }

  $("download").checked = !!state.download;
  if (state.download) {
    const mbps = Math.max(0, Number(state.mbps) || 0);
    const megabytes = mbps < 1 ? mbps.toFixed(2) : mbps.toFixed(1);
    const direction = state.download_direction === "out" ? STR.direction_out : STR.direction_in;
    const speedText = megabytes + " " + STR.unit_mb_s + " · " + (mbps * 8).toFixed(1) + " " + STR.unit_mbit_s;
    $("downloadHint").textContent = STR.waiting.replace("{direction}", direction).replace("{speed}", speedText);
  } else {
    $("downloadHint").textContent = STR.download_hint;
  }
}

function tickClock() {
  const now = new Date();
  $("clock").textContent = pad(now.getHours()) + ":" + pad(now.getMinutes());
}

function sendVolume() {
  const value = Math.max(0, Math.min(100, Number($("volume").value) || 0));
  $("volLabel").textContent = value + "%";
  command("set_volume", { value: value }, true);
}

$("pauseBtn").addEventListener("click", () => command("toggle_pause"));
$("stopBtn").addEventListener("click", () => {
  if (state.active && !confirm(STR.confirm_stop)) return;
  command("cancel");
});
$("startBtn").addEventListener("click", () => {
  const minutes = Math.max(1, Math.min(1440, Math.round(Number($("minutes").value) || 30)));
  $("minutes").value = String(minutes);
  command("start", { minutes: minutes, mode: state.mode || "shutdown" });
});
document.querySelectorAll(".presets button").forEach((button) => {
  button.addEventListener("click", () => command("add_time", { minutes: Number(button.dataset.add) }));
});
document.querySelectorAll("#modeGroup button").forEach((button) => {
  button.addEventListener("click", () => {
    state.mode = button.dataset.mode;
    render(state);
    command("set_mode", { mode: button.dataset.mode });
  });
});
$("volume").addEventListener("input", () => {
  draggingVolume = true;
  $("volLabel").textContent = $("volume").value + "%";
  clearTimeout(volumeTimer);
  volumeTimer = setTimeout(sendVolume, 180);
});
$("volume").addEventListener("change", () => {
  draggingVolume = false;
  clearTimeout(volumeTimer);
  sendVolume();
});
$("screenBtn").addEventListener("click", () => command("turn_off_monitors"));
$("download").addEventListener("change", () => {
  command("download_toggle", { enabled: $("download").checked });
});
window.addEventListener("online", fetchState);
window.addEventListener("offline", () => setOnline(false));

initToken();
tickClock();
setInterval(tickClock, 1000);
fetchState();
setInterval(fetchState, 1000);
</script>
</body>
</html>
"""
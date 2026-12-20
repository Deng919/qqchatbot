"""Windows desktop window for the existing local QQ Digest application."""

from __future__ import annotations

import json
import hashlib
import socket
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from typing import Callable

import uvicorn

from .archive import Archive
from .candidates import CandidateService
from .config import ConfigError, load_config
from .runtime_paths import cache_root
from .desktop_settings import DesktopBridge
from .knowledge import KnowledgeWriter
from .web.app import create_app


from .distribution import is_public_distribution

DESKTOP_BACKEND_ID = "2026-12-20-candidate-grouping" + ('-cockpit-only' if is_public_distribution() else '')


def resolve_config_path(install_dir: Path) -> Path:
    """Resolve the real data configuration next to the EXE or source checkout."""
    install_dir = Path(install_dir).resolve()
    launcher = install_dir / "launcher.json"
    if launcher.is_file():
        configured = json.loads(launcher.read_text(encoding="utf-8"))["config_path"]
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = install_dir / path
    else:
        path = install_dir / "config" / "config.yaml"
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"找不到 QQ Digest 配置文件：{path}")
    return path


def service_ready(url: str) -> bool:
    try:
        address = urlsplit(url)
        if address.hostname == '127.0.0.1' and local_port_available(address.port or 80):
            return False
        with urllib.request.urlopen(url + "healthz", timeout=1.5) as response:
            return json.load(response) == {"status": "ok"}
    except (OSError, ValueError, urllib.error.URLError):
        return False


def webview_storage_path(config_path: Path) -> Path:
    # Cookies are shared across localhost ports. Separate installations by their
    # resolved configuration, keeping the profile stable across edits and upgrades.
    identity = str(Path(config_path).resolve()).casefold().encode("utf-8")
    return cache_root() / "WebView2Profiles" / hashlib.sha256(identity).hexdigest()[:24]


def config_signature(config_path: Path) -> str:
    path = Path(config_path).resolve()
    return hashlib.sha256(str(path).casefold().encode("utf-8") + b"\0" + path.read_bytes()).hexdigest()


def matching_service(url: str, config_path: Path) -> bool:
    if not service_ready(url):
        return False
    try:
        with urllib.request.urlopen(url + "desktop-info", timeout=1.5) as response:
            info = json.load(response)
            return (info.get("config_signature") == config_signature(config_path)
                    and info.get("settings_api_version") == 1
                    and info.get("backend_id") == DESKTOP_BACKEND_ID)
    except (OSError, ValueError, urllib.error.URLError):
        return False


def available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def local_port_available(port: int) -> bool:
    with socket.socket() as sock:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(('127.0.0.1', port))
            return True
        except OSError:
            return False


@dataclass
class DesktopService:
    url: str
    server: uvicorn.Server | None = None
    thread: Thread | None = None

    @property
    def owned(self) -> bool:
        return self.server is not None

    @classmethod
    def connect(
        cls, url: str, *, probe: Callable[[str], bool] = service_ready,
        make_server: Callable[[], uvicorn.Server], timeout: float = 20,
    ) -> DesktopService:
        if probe(url):
            return cls(url=url)
        server = make_server()
        thread = Thread(target=server.run, name="qq-digest-desktop-server", daemon=True)
        thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if probe(url):
                return cls(url=url, server=server, thread=thread)
            if not thread.is_alive():
                raise RuntimeError("本地服务启动失败；请检查端口和配置")
            time.sleep(0.1)
        server.should_exit = True
        thread.join(timeout=3)
        raise TimeoutError("本地服务启动超时")

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
            if self.thread is not None:
                self.thread.join(timeout=5)


def make_server(config_path: Path, *, port: int | None = None,
                bridge: DesktopBridge | None = None) -> uvicorn.Server:
    config = load_config(config_path)
    session_secret = config.resolve_session_secret()
    if not session_secret:
        raise ConfigError("Session secret 未设置")
    archive = Archive.open(config.archive_path)
    archive.seed_groups(config.groups)
    web_app = create_app(
        archive=archive,
        candidates=CandidateService(archive),
        knowledge=KnowledgeWriter(config.resolve_knowledge_paths()),
        password_hash=config.security.web_password_hash,
        session_secret=session_secret,
        session_hours=config.security.session_hours,
        config=config,
        config_path=config_path,
        desktop_login=bridge is not None,
    )
    web_app.state.desktop_config_signature = config_signature(config_path)
    web_app.state.desktop_settings_api_version = 1
    web_app.state.desktop_backend_id = DESKTOP_BACKEND_ID
    web_app.state.desktop_bridge = bridge
    if bridge is not None:
        bridge._operations = web_app.state.operations
    return uvicorn.Server(uvicorn.Config(
        web_app, host="127.0.0.1", port=port or config.web.port,
        log_level="warning", access_log=False,
    ))


def show_window(runtime: DesktopService, *, gui, storage_path: Path,
                bridge: DesktopBridge | None = None, start_url: str | None = None) -> None:
    storage_path.mkdir(parents=True, exist_ok=True)
    gui.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    backup_stop = Event()
    backup_thread = None
    try:
        window = gui.create_window(
            "QQ Digest", start_url or runtime.url, width=1280, height=820,
            min_size=(820, 600), background_color="#f6f7f4", text_select=True,
        )
        if bridge is not None:
            bridge._window = window
            callback = getattr(bridge, '_startup_callback', None)
            if callback is not None:
                window.events.loaded += callback
            if hasattr(bridge, "run_backup_schedule"):
                backup_thread = Thread(target=bridge.run_backup_schedule,
                                       args=(backup_stop,), name="qq-digest-backup", daemon=True)
                backup_thread.start()
        gui.start(private_mode=False, storage_path=str(storage_path))
    finally:
        backup_stop.set()
        if backup_thread is not None:
            backup_thread.join(timeout=5)
        runtime.stop()
        release_claim = getattr(bridge, 'release_update_claim', None)
        if release_claim is not None:
            release_claim()


def main() -> int:
    try:
        from . import background_sync
        if sys.argv[1:] == [background_sync.ARGUMENT]:
            return background_sync.run(Path(sys.executable).resolve())
        from .desktop_updates import STATE_DIR
        update_mode = None
        if len(sys.argv) == 3 and sys.argv[1] in {'--update-worker', '--update-start', '--update-recover'}:
            state_dir = Path(sys.argv[2]).resolve()
            if state_dir != STATE_DIR.resolve():
                raise ValueError('更新状态目录无效')
            update_mode = sys.argv[1]
            if update_mode == '--update-worker':
                from .desktop_update_worker import worker_main
                return worker_main(state_dir)
        import webview

        install_dir = (
            Path(sys.executable).resolve().parent
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1]
        )
        config_path = resolve_config_path(install_dir)
        config = load_config(config_path)
        if getattr(sys, 'frozen', False) and not update_mode:
            try:
                background_sync.ensure_started(Path(sys.executable))
            except OSError:
                pass  # The window and its own periodic collection remain available.
        bridge = DesktopBridge(install_dir, config_path, Path(sys.executable), gui=webview)
        if update_mode in {'--update-start', '--update-recover'}:
            from .desktop_update_worker import acknowledge_start
            bridge._startup_callback = lambda: acknowledge_start(state_dir, install_dir, config_path, DESKTOP_BACKEND_ID, recovery=update_mode == '--update-recover')
        preferred_url = f"http://127.0.0.1:{config.web.port}/"
        if matching_service(preferred_url, config_path):
            runtime = DesktopService(url=preferred_url)
        else:
            port = config.web.port if local_port_available(config.web.port) else available_port()
            runtime = DesktopService.connect(
                f"http://127.0.0.1:{port}/",
                make_server=lambda: make_server(config_path, port=port, bridge=bridge),
            )
        bridge._owns_service = runtime.owned
        bridge._runtime_url = runtime.url
        from .web.desktop_session import desktop_start_url
        show_window(runtime, gui=webview, bridge=bridge,
                    start_url=desktop_start_url(runtime.url, config.resolve_session_secret()),
                    storage_path=webview_storage_path(config_path))
        return 0
    except Exception as exc:
        if len(sys.argv) > 1 and sys.argv[1] in {'--background-sync', '--update-worker', '--update-start', '--update-recover'}:
            # The worker owns failure reporting; a modal dialog would prevent timeout recovery.
            return 1
        message = f"QQ Digest 桌面版启动失败：\n{exc}"
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "QQ Digest", 0x10)
        else:
            print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Run a history capture in a dedicated launch of the installed Discord App."""

from __future__ import annotations

import atexit
from contextlib import closing, suppress
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
from time import monotonic
from urllib.parse import urlsplit

import psutil
from playwright.sync_api import Error as PlaywrightError, sync_playwright

from .tracker import DesktopTracker, ORIGINS, _id


class NativeTracking:
    def __init__(self, settings: dict, group_id: str, guild_id: str | None = None, *,
                 restart_discord: bool = False, through_known: bool = False, download_attachments: bool = True):
        group_id = _id(group_id)
        self.tracker = DesktopTracker(settings, group_id, download_attachments=download_attachments)
        try:
            self.guild_id = _id(guild_id) if guild_id else _archived_guild(settings["store_path"], self.tracker.source.source_id, group_id)
        except BaseException:
            self.tracker.stop()
            raise
        self.target_url = f"https://discord.com/channels/{self.guild_id}/{group_id}"
        self.restart_discord = restart_discord
        self.through_known = through_known
        self.phase = "starting"
        self.client_status = ""
        self.error = ""
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.tracker.start(clipboard=False)
        atexit.register(self.stop)
        try:
            self._thread.start()
        except BaseException:
            atexit.unregister(self.stop)
            self.tracker.stop()
            raise

    def wait(self) -> None:
        while self._thread.is_alive():
            self._thread.join(timeout=0.5)

    def stop(self) -> None:
        self._cancel.set()
        self.wait()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def status(self) -> dict:
        details = self.tracker.status()
        return {**details, "status": self.phase, "client_status": self.client_status, "error": self.error}

    def _run(self) -> None:
        process = None
        executable = None
        restore = False
        final_status = "complete"
        try:
            executable, existing = _desktop_process(self.tracker.source.desktop_path)
            if existing is not None:
                if not self.restart_discord:
                    raise ValueError("Discord 正在运行。要自动启动追踪，请允许重启 Discord。")
                existing.terminate()
                restore = True
                existing.wait(timeout=10)
            if self._cancel.is_set():
                return
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            process = subprocess.Popen(
                [str(executable), f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1"],
                cwd=executable.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            restore = True
            self.phase = "opening_discord"
            if self._wait_for_renderer(process, port):
                self._capture(port)
        except (OSError, RuntimeError, ValueError, psutil.Error, PlaywrightError, subprocess.SubprocessError) as exc:
            final_status = "failed"
            self.error = str(exc) if isinstance(exc, ValueError) else f"Discord 自动追踪失败（{type(exc).__name__}）"
        finally:
            try:
                if process is not None and process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
                if restore and executable is not None:
                    subprocess.Popen([str(executable), self.target_url.replace("https://discord.com", "discord://-")],
                                     cwd=executable.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                final_status = "failed"
                self.error = "请检查 Discord App 是否已恢复正常启动"
            finally:
                self.phase = "saving_attachments"
                self.tracker.stop(cancel_downloads=self._cancel.is_set())
                self.phase = "stopped" if self._cancel.is_set() and final_status != "failed" else final_status
                atexit.unregister(self.stop)

    def _wait_for_renderer(self, process, port: int) -> bool:
        native = psutil.Process(process.pid)
        deadline = monotonic() + 25
        while not self._cancel.is_set() and monotonic() < deadline and process.poll() is None:
            listeners = [c for c in native.net_connections("tcp") if c.status == psutil.CONN_LISTEN and c.laddr.port == port]
            if listeners:
                if any(c.laddr.ip != "127.0.0.1" for c in listeners):
                    raise ValueError("Discord 调试连接未绑定到本机回环")
                return True
            self._cancel.wait(0.25)
        if self._cancel.is_set():
            return False
        raise ValueError("Discord 未开启本机渲染器连接")

    def _capture(self, port: int) -> None:
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=10000)
            discovery = browser.new_browser_cdp_session()
            page = None
            deadline = monotonic() + 40
            while not self._cancel.is_set() and monotonic() < deadline:
                discovery.send("Target.getTargets")
                targets = [p for c in browser.contexts for p in c.pages if _origin(p.url) in ORIGINS]
                if len(targets) == 1:
                    page = targets[0]
                    break
                if len(targets) > 1:
                    raise ValueError("Discord 打开了多个候选窗口，无法安全定位消息列表")
                self._cancel.wait(0.25)
            if self._cancel.is_set():
                return
            if page is None:
                raise ValueError("Discord App 没有打开可追踪的窗口")
            if not page.url.startswith(self.target_url):
                page.goto(self.target_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function("!!window.webpackChunkdiscord_app && !!document.querySelector('[data-list-id=chat-messages]')",
                                   timeout=35000)
            if _origin(page.url) not in ORIGINS or urlsplit(page.url).path.rstrip("/") != urlsplit(self.target_url).path:
                raise ValueError("Discord 未打开指定频道，请检查账号权限和帖子地址")
            dialogs = []

            def handle_dialog(dialog):
                dialogs.append(dialog.message)
                dialog.dismiss()

            page.on("dialog", handle_dialog)
            try:
                if page.evaluate(self.tracker.script(auto_scroll=True, through_known=self.through_known)) is False:
                    raise ValueError("Discord 未能卸载上一轮追踪")
                self.phase = "tracking"
                deadline = monotonic() + 600
                while not self._cancel.is_set() and monotonic() < deadline:
                    if dialogs:
                        raise ValueError("当前 Discord 画面无法启动追踪，请确认帖子已完全打开")
                    self.client_status = page.evaluate("document.getElementById('dht-ctrl-status')?.textContent ?? ''")
                    if self.client_status == "Reached End":
                        return
                    if self.client_status in {"Error", "Disconnected"}:
                        raise ValueError("Discord 追踪模块无法写入本机归档")
                    if self.client_status == "No Messages":
                        raise ValueError("Discord 已打开目标，但追踪模块未读到消息列表")
                    self._cancel.wait(0.35)
                if not self._cancel.is_set():
                    raise ValueError("达到单轮追踪时限，已保存收到的消息")
            finally:
                with suppress(PlaywrightError):
                    page.evaluate("() => window.DISCORD_DESKTOP_READER_UNLOAD?.()")


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _archived_guild(store_path: str, source_id: str, group_id: str) -> str:
    path = Path(store_path).resolve()
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT json_extract(metadata_json,'$.guild_id') FROM reader_groups WHERE source_id=? AND group_id=?",
                             (source_id, group_id)).fetchone()
            if row and row[0] == "@me":
                return "@me"
            if row and row[0]:
                return _id(row[0])
    raise ValueError("请同时提供该帖子的服务器 ID")


def _desktop_process(profile: Path) -> tuple[Path, psutil.Process | None]:
    if os.name != "nt":
        raise ValueError("Discord App 自动启动目前支持 Windows")
    app_names = {"discord": "Discord.exe", "discordptb": "DiscordPTB.exe", "discordcanary": "DiscordCanary.exe"}
    exe_name = app_names.get(profile.name.casefold())
    if exe_name is None:
        raise ValueError("无法从当前本地配置识别 Discord Windows 安装")
    install = (Path(os.environ["LOCALAPPDATA"]) / exe_name[:-4]).resolve()
    matches = []
    for process in psutil.process_iter(["exe", "cmdline"]):
        exe, args = process.info["exe"], process.info["cmdline"]
        if not exe or not args or any(arg.startswith("--type=") for arg in args[1:]):
            continue
        path = Path(exe)
        if path.name.casefold() == exe_name.casefold() and path.parent.parent == install:
            matches.append((path, process))
    if len(matches) > 1:
        raise ValueError("发现多个 Discord 主进程，请先关闭多余实例")
    if matches:
        return matches[0]
    packaged = list(install.glob(f"app-*/{exe_name}"))
    if not packaged:
        raise ValueError("找不到 Discord App 的本地安装")
    return max(packaged, key=lambda p: p.stat().st_mtime_ns), None

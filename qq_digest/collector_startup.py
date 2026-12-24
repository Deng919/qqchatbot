"""Explicit, user-requested start for the local collectors behind QQ Digest.

The archive MCP only browses archived messages otherwise.  This module is the
side-effecting path used by its ``start_collection`` tool: it makes sure the
QQ Digest background message-sync worker and the Windows Task Scheduler task
hosting the WeChat group archive collector are running.  It reads collector
status metadata only and never message content.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from . import background_sync
from .source_health import _wechat_status

WECHAT_ARCHIVE_TASK = 'QQDigest-WeChatArchive'
QQ_START_TIMEOUT_SECONDS = 10.0
WECHAT_START_TIMEOUT_SECONDS = 20.0


def _desktop_executable() -> Path:
    """The executable of the desktop release currently registered by QQ Digest."""
    from .desktop_releases import ReleaseRegistry
    from .desktop_updates import STATE_DIR
    from .runtime_paths import release_root

    state = ReleaseRegistry(release_root(), STATE_DIR).read_state()
    current = state['versions'].get(state['current'])
    if not isinstance(current, dict) or not current.get('path'):
        raise RuntimeError('没有已登记的桌面版本，无法定位 QQ 后台同步程序')
    executable = Path(current['path']) / 'QQDigestDesktop.exe'
    if not executable.is_file():
        raise RuntimeError('当前登记的桌面版本缺少 QQDigestDesktop.exe')
    return executable


def _ensure_qq() -> dict[str, Any]:
    executable = _desktop_executable()
    running_before = background_sync.running(executable)
    registered_before = background_sync.registered(executable)
    if running_before and registered_before:
        return {'running': True, 'autostart': True, 'changed': False}
    background_sync.set_enabled(executable, True)
    deadline = time.monotonic() + QQ_START_TIMEOUT_SECONDS
    while not background_sync.running(executable) and time.monotonic() < deadline:
        time.sleep(0.25)
    running = background_sync.running(executable)
    result = {'running': running, 'autostart': background_sync.registered(executable), 'changed': True}
    if not running:
        result['message'] = '已尝试启动 QQ 后台同步，但未检测到运行中的后台进程'
    return result


def _wechat_status_paths(config: Any) -> list[Path]:
    paths: list[Path] = []
    for source in getattr(config, 'wechat_sources', ()):
        path = Path(source.archive_path).resolve().parent / 'status.json'
        if path not in paths:
            paths.append(path)
    return paths


def _process_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == 'win32':
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))) and exit_code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        import os
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wechat_healthy(paths: list[Path]) -> bool:
    now = datetime.now(timezone.utc)
    for path in paths:
        category, last_success = _wechat_status(path, now)
        if category is not None or last_success is None:
            return False
        if not _process_alive(_wechat_file_state(path).get('pid')):
            return False
    return True


def _wechat_file_state(path: Path) -> dict[str, Any]:
    try:
        status = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(status, dict):
        return {}
    return {key: status.get(key) for key in ('state', 'updated_at', 'last_success_at', 'pid')}


def _ensure_wechat(config: Any) -> dict[str, Any]:
    paths = _wechat_status_paths(config)
    if not paths:
        return {'configured': False, 'running': False, 'changed': False}
    snapshot = _wechat_file_state(paths[0])
    if _wechat_healthy(paths):
        return {'configured': True, 'running': True, 'changed': False,
                'state': snapshot.get('state'), 'updated_at': snapshot.get('updated_at')}
    try:
        completed = subprocess.run(
            ['schtasks.exe', '/Run', '/TN', WECHAT_ARCHIVE_TASK],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {'configured': True, 'running': False, 'changed': False,
                'state': snapshot.get('state'), 'updated_at': snapshot.get('updated_at'),
                'message': f'无法调用 Windows 任务计划程序：{type(exc).__name__}'}
    if completed.returncode != 0:
        return {'configured': True, 'running': False, 'changed': False,
                'state': snapshot.get('state'), 'updated_at': snapshot.get('updated_at'),
                'message': '无法启动微信采集器的 Windows 计划任务'}
    deadline = time.monotonic() + WECHAT_START_TIMEOUT_SECONDS
    healthy = False
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if _wechat_healthy(paths):
            healthy = True
            break
    snapshot = _wechat_file_state(paths[0])
    result = {'configured': True, 'running': healthy, 'changed': True,
              'state': snapshot.get('state'), 'updated_at': snapshot.get('updated_at')}
    if not healthy:
        result['message'] = '已触发微信采集器，但尚未等到新的心跳'
    return result


def start_collection(config: Any) -> dict[str, Any]:
    """Ensure both local collectors are running; called only on explicit request."""
    result: dict[str, Any] = {'ok': True}
    try:
        qq = _ensure_qq()
    except Exception as exc:
        qq = {'running': False, 'autostart': False, 'changed': False,
              'message': f'QQ 后台同步启动失败：{type(exc).__name__}: {str(exc)[:160]}'}
    result['qq'] = qq
    if not qq.get('running'):
        result['ok'] = False
    try:
        wechat = _ensure_wechat(config)
    except Exception as exc:
        wechat = {'configured': False, 'running': False, 'changed': False,
                  'message': f'微信采集器启动失败：{type(exc).__name__}: {str(exc)[:160]}'}
    result['wechat'] = wechat
    if wechat.get('configured') and not wechat.get('running'):
        result['ok'] = False
    return result

"""Read-only source diagnostics from persisted, observable collection signals.

Never invokes collectors, key extraction, AI, or writes reminder state. Public
fields are an allowlist; source paths and raw errors remain inside this module.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path


_DETAILS = {
    'keys_unavailable': ('解密材料不可用', '检查本地来源和已授权的解密材料，再到群聊页更新消息。'),
    'format_incompatible': ('读取格式不兼容', '检查读取适配规则与本地数据库格式，再更新消息。'),
    'paused': ('来源采集已暂停', '检查来源采集器的暂停状态及绑定配置，恢复后再更新消息。'),
    'stale': ('采集端长时间未更新', '可补导本机记录。新消息需等待微信来源恢复。'),
    'other': ('来源暂不可用', '检查本地来源的可用状态与读取设置，再到群聊页更新消息。'),
}
_SUCCESS = {'active', 'manual_repair_completed'}
_FAILED = {'failed', 'adapter_incompatible', 'source_unavailable', 'error'}
_JOB_TYPES = ('message_sync', 'daily_digest', 'history_inspection', 'history_inspection_partial')


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _iso(value):
    parsed = _time(value)
    return parsed.isoformat() if parsed else None


def _category(error):
    text = str(error or '').lower()
    if any(marker in text for marker in (
        'keys_unavailable', 'no_key_found', '未能提取任何数据库密钥', '密钥不可用',
        '密钥失效', '密钥校验失败', '解密失败', 'decryption failed', 'hmac verification failed',
    )):
        return 'keys_unavailable'
    if any(marker in text for marker in (
        'no such table', 'no such column', 'file is not a database', 'malformed',
        'schema_mismatch', 'unsupported schema', '格式不兼容', '缺少采集所需列', '缺少表',
    )):
        return 'format_incompatible'
    return 'other'


def _qq_refresh_failure(connection, refresh_signal):
    """Only actual source publication can recover a failed global refresh."""
    placeholders = ','.join('?' for _ in _JOB_TYPES)
    failure = connection.execute(
        f"""SELECT * FROM jobs WHERE job_type IN ({placeholders})
            AND status IN ('failed','partial_success')
            AND (instr(error,'数据库刷新失败')>0 OR instr(error,'database refresh failed')>0)
            ORDER BY julianday(COALESCE(finished_at,started_at)) DESC,job_id DESC LIMIT 1""",
        _JOB_TYPES,
    ).fetchone()
    if failure is None:
        return None
    failed_at = _time(failure['started_at']) or _time(failure['finished_at'])
    if (refresh_signal and refresh_signal['refreshed_at'] and failed_at
            and refresh_signal['refreshed_at'] > failed_at):
        return None
    return failure


def _qq_refresh_signal(output_dir, now):
    try:
        with (Path(output_dir) / 'source-refresh.json').open('rb') as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            return None
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get('version') not in (1, 2):
            return None
        started = _time(payload.get('started_at'))
        refreshed = _time(payload.get('refreshed_at'))
        checked = _time(payload.get('checked_at')) if payload['version']==2 else refreshed
        state = payload.get('state') if payload['version']==2 else 'ok'
        if (state not in ('ok','failed') or not started or not checked
                or not started <= checked <= now + timedelta(minutes=5)):
            return None
        if state=='ok' and not refreshed:
            return None
        if refreshed and refreshed > checked:
            return None
        return {'state':state,'started_at':started,'checked_at':checked,
                'refreshed_at':refreshed,
                'error_code':payload.get('error_code') if payload.get('error_code') in _DETAILS else 'other'}
    except (OSError, UnicodeError, ValueError):
        return None


def _wechat_status(path, now):
    try:
        with path.open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            return 'other', None
        status = json.loads(raw)
        if not isinstance(status, dict):
            return 'other', None
    except FileNotFoundError:
        # Older/never-started sources have no heartbeat contract to assess.
        return None, None
    except (OSError, UnicodeError, ValueError):
        return 'other', None
    state = status.get('state')
    updated = _time(status.get('updated_at'))
    last_success = _iso(status.get('last_success_at'))
    if state == 'paused':
        category = _category(status.get('error'))
        return ('paused' if category == 'other' else category), last_success
    if state in {'running', 'idle'}:
        if updated is None or updated > now + timedelta(minutes=5):
            return 'other', last_success
        # updated_at is emitted only after a successful poll, including a
        # zero-message poll. latest_message_time is deliberately irrelevant.
        return ('stale' if now - updated > timedelta(minutes=5) else None), updated.isoformat()
    if updated and now - updated > timedelta(minutes=5):
        return 'stale', last_success
    if state == 'retrying' or status.get('error'):
        return _category(status.get('error')), last_success
    return None, last_success


def _wechat_source_id(status_path):
    return 'wechat-' + hashlib.sha256(str(status_path).casefold().encode()).hexdigest()[:24]


def wechat_source_states(config):
    now = datetime.now(timezone.utc)
    states = {}
    result = {}
    for source in getattr(config, 'wechat_sources', ()):
        path = Path(source.archive_path).resolve().parent / 'status.json'
        if path not in states:
            category, latest = _wechat_status(path, now)
            states[path] = {
                'id': _wechat_source_id(path),
                'state': category or ('ok' if latest else 'unknown'),
            }
        result[source.group_id] = states[path]
    return result


def source_health(archive, config, *, now=None):
    """Summarize enabled configured sources without changing database state."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    result = {'sources': [], 'issues': []}
    if config is None:
        return result
    connection = archive.connection
    rows = [dict(row) for row in connection.execute(
        """SELECT g.group_id,s.status,s.error,s.updated_at,s.last_success_at
           FROM groups g LEFT JOIN sync_state s USING(group_id) WHERE g.enabled=1"""
    )]
    by_id = {row['group_id']: row for row in rows}
    sources = []
    qq_rows = [row for row in rows if row['group_id'] > 0]
    if config.ntqq.enabled and config.ntqq.db_dir and qq_rows:
        sources.append(('qq', 'qq', 'QQ', qq_rows, None))
    wechat_paths = {}
    for source in config.wechat_sources:
        if source.group_id not in by_id:
            continue
        path = Path(source.archive_path).resolve().parent / 'status.json'
        wechat_paths.setdefault(path, []).append(by_id[source.group_id])
    for path, groups in wechat_paths.items():
        # Opaque stable source identity; never expose configuration source keys.
        sources.append((_wechat_source_id(path), 'wechat', '微信', groups, path))
    for source_id, platform, label, groups, status_path in sources:
        successes = [_time(row['last_success_at']) for row in groups]
        latest = max((value for value in successes if value), default=None)
        last_success = latest.isoformat() if latest else None
        categories = set()
        for row in groups:
            if row['status'] not in _SUCCESS and (row['error'] or row['status'] in _FAILED):
                categories.add(_category(row['error']))
        if platform == 'qq':
            signal = _qq_refresh_signal(config.ntqq.db_dir, now)
            failure = _qq_refresh_failure(connection, signal)
            if signal:
                last_success = signal['refreshed_at'].isoformat() if signal['refreshed_at'] else None
                if signal['state']=='failed':
                    categories.add(signal['error_code'])
            if failure is not None:
                categories.add(_category(failure['error']))
                failed_at = _time(failure['started_at']) or _time(failure['finished_at'])
                # Do not label re-imports of unchanged cached files as a
                # successful read after a known source refresh failure.
                before = [value for value in successes if value and failed_at and value < failed_at]
                if signal and signal['refreshed_at'] and failed_at and signal['refreshed_at'] < failed_at:
                    before.append(signal['refreshed_at'])
                last_success = max(before).isoformat() if before else None
        else:
            category, last_success = _wechat_status(status_path, now)
            if category:
                categories.add(category)
        result['sources'].append({
            'id': source_id, 'platform': platform, 'label': label,
            'state': 'unavailable' if categories else 'ok' if last_success else 'unknown',
            'last_success_at': last_success,
        })
        for category in sorted(categories):
            title, advice = _DETAILS[category]
            result['issues'].append({
                'id': source_id + ':' + category, 'source_id': source_id,
                'platform': platform, 'label': label, 'category': category,
                'title': title, 'advice': advice, 'last_success_at': last_success,
                'action_url': '/groups',
            })
    return result

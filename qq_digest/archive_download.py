"""Save an already readable local attachment tied to a specific archived message."""
from __future__ import annotations

from datetime import datetime
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
from zoneinfo import ZoneInfo

from .attachment_sources import attachment_id, attachment_references
from .sender_identity import _metadata
from .storage_files import safe_path


def _references(meta, depth=0):
    yield from attachment_references(meta)
    nested = meta.get('forward_messages')
    if isinstance(nested, list) and depth < 5:
        for entry in nested:
            if isinstance(entry, dict):
                yield from _references(entry, depth + 1)


def _filename(value):
    name = PureWindowsPath(str(value or '')).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')
    if not name or re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]',
                                name.split('.')[0].rstrip(), re.I):
        name = '附件_' + name
    return Path(name).stem[:120] + Path(name).suffix[:20]


def _candidate_paths(ref, config, group_id, month, configured_roots):
    roots = list(configured_roots)
    if group_id > 0 and config.ntqq.qq_number > 0:
        data = (Path.home() / 'Documents' / 'Tencent Files' / str(config.ntqq.qq_number)
                / 'nt_qq' / 'nt_data')
        roots.extend((data / 'File', data / 'Pic'))
    allowed = []
    for root in roots:
        try:
            allowed.append(safe_path(root))
        except (OSError, ValueError):
            continue

    reference = Path(str(ref.get('path') or ref.get('local_path') or ''))
    if reference.is_absolute() and not str(reference).startswith(('\\\\', '//')):
        try:
            path = safe_path(reference)
            if any(path.is_relative_to(root) for root in allowed):
                yield path
        except (OSError, ValueError):
            pass
    name = _filename(ref.get('name'))
    for root in allowed:
        try:
            months = sorted((child for child in root.iterdir()
                             if re.fullmatch(r'\d{4}-\d{2}', child.name) and child.name != month), reverse=True)
        except OSError:
            months = []
        for candidate in (root / name, root / month / name, *(child / name for child in months[:240])):
            try:
                yield safe_path(candidate, root)
            except (OSError, ValueError):
                continue
    if group_id > 0 and ref['kind'] == 'image':
        from .attachments import AttachmentService
        cached = AttachmentService(None, config)._image_cache(ref)
        if cached is not None:
            try:
                yield safe_path(cached)
            except (OSError, ValueError):
                pass


def _save_verified(source, destination, name, md5, *, image=False):
    if not stat.S_ISREG(source.stat().st_mode):
        return None
    temp = None
    try:
        digest = hashlib.md5()
        size = 0
        with source.open('rb') as original, tempfile.NamedTemporaryFile(
            dir=destination, prefix='.qqdigest-', suffix='.part', delete=False
        ) as output:
            temp = Path(output.name)
            for chunk in iter(lambda: original.read(1024 * 1024), b''):
                digest.update(chunk)
                output.write(chunk)
                size += len(chunk)
        if digest.hexdigest() != md5:
            return None
        if image:
            from PIL import Image

            extensions = {'PNG': '.png', 'JPEG': '.jpg', 'GIF': '.gif', 'WEBP': '.webp'}
            try:
                with Image.open(temp) as original:
                    ext = extensions.get(original.format)
                    if ext is None:
                        return None
                    original.verify()
            except (OSError, SyntaxError, Image.DecompressionBombError):
                return None
            name = Path(name).stem + ext
        target_name = Path(name)
        for number in range(1000):
            target = destination / (name if number == 0 else f'{target_name.stem} ({number}){target_name.suffix}')
            try:
                if os.name == 'nt':
                    temp.rename(target)
                else:
                    os.link(temp, target)
                return target, size
            except FileExistsError:
                continue
        raise OSError('同名附件过多')
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def save_attachment(config, row, requested_id, destination, configured_roots):
    refs = [ref for ref in _references(_metadata(row['content_json']))
            if attachment_id(ref) == requested_id]
    if not refs:
        raise ValueError('原消息中找不到指定的可核对附件')
    group_id, msg_id = row['group_id'], row['msg_id']
    month = datetime.fromisoformat(row['timestamp']).astimezone(ZoneInfo(config.summary.timezone)).strftime('%Y-%m')
    io_error = False
    for ref in refs:
        for path in dict.fromkeys(_candidate_paths(ref, config, group_id, month, configured_roots)):
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            try:
                directory = safe_path(destination)
                directory.mkdir(parents=True, exist_ok=True)
            except (OSError, ValueError):
                return {'status': 'failed', 'message': '下载目录不可用，请检查 MCP 的下载目录设置'}
            name = _filename(ref.get('name'))
            try:
                saved = _save_verified(path, directory, name, str(ref['md5']).lower(),
                                       image=ref['kind'] == 'image')
            except OSError:
                io_error = True
                continue
            if saved is not None:
                target, size = saved
                return {'status': 'saved', 'group_id': group_id, 'msg_id': msg_id,
                        'name': target.name, 'path': str(target), 'size_bytes': size}
    if io_error:
        return {'status': 'failed', 'group_id': group_id, 'msg_id': msg_id,
                'message': '无法读取原件或写入下载目录，请检查本机文件和目录后重试'}
    return {'status': 'unavailable', 'group_id': group_id, 'msg_id': msg_id,
            'message': '本机没有可读取且与归档校验一致的原件，请回到原消息检查附件'}

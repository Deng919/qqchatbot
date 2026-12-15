"""User-initiated QQ avatar updates. Ordinary reads only touch the local cache."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tempfile

import httpx
from PIL import Image

from . import runtime_paths
from .storage_files import safe_path

_LIMIT = 512 * 1024


def qq_groups(connection):
    return [row[0] for row in connection.execute(
        'SELECT group_id FROM groups g WHERE group_id > 0 AND NOT EXISTS '
        '(SELECT 1 FROM group_sources s WHERE s.group_id=g.group_id)')]


def _path(config, group_id):
    if config is None or type(group_id) is not int or group_id <= 0:
        raise ValueError('需要 QQ 群')
    owner = config.ntqq.qq_number or str(config.archive_path.resolve())
    key = sha256(f'{owner}/{group_id}'.encode()).hexdigest()
    root = runtime_paths.cache_root()
    return safe_path(root / 'group-avatars' / (key + '.png'), root)


def cached_avatar(config, group_id):
    try:
        path = _path(config, group_id)
        if path.is_file() and path.stat().st_size <= _LIMIT:
            data = path.read_bytes()
            if data.startswith(b'\x89PNG\r\n\x1a\n'):
                return data
    except (OSError, ValueError):
        pass
    return None


def _update(client, config, group_id):
    try:
        path = _path(config, group_id)
        with client.stream('GET', f'https://p.qlogo.cn/gh/{group_id}/{group_id}/100') as response:
            if response.status_code != 200 or not response.headers.get('content-type','').startswith('image/'):
                return False
            raw = bytearray()
            for chunk in response.iter_bytes():
                if len(raw) + len(chunk) > _LIMIT:
                    return False
                raw.extend(chunk)
        with Image.open(BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP', 'GIF']) as image:
            if max(image.size) > 1024 or min(image.size) < 16:
                return False
            image.thumbnail((100, 100))
            avatar = image.convert('RGBA')
            avatar.info.clear()
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
        try:
            avatar.save(temp, format='PNG')
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        return True
    except (httpx.HTTPError, OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        return False


def refresh_avatars(config, group_ids):
    with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
        with ThreadPoolExecutor(max_workers=4) as pool:
            updated = sum(pool.map(lambda gid: _update(client, config, gid), group_ids))
    return {'total': len(group_ids), 'updated': updated}

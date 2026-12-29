"""Save verified plaintext files from source-specific local roots."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile

from .wechat_reader import WeChatReader


def _name(value):
    name = PureWindowsPath(str(value or "attachment")).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not name or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                                name.split(".")[0].rstrip(), re.I):
        name = "attachment_" + name
    return Path(name).stem[:120] + Path(name).suffix[:20]


def _local_path(path):
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("invalid local path")
    for segment in (path, *path.parents):
        try:
            entry = segment.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & 0x400:
            raise ValueError("linked attachment path is not allowed")
    return path.resolve()


def _candidates(settings, source, row, ref):
    raw = str(ref.get("path") or ref.get("local_path") or "")
    config = next((item for item in settings["sources"]
                   if item.get("source_id", f"qq:{item.get('account_id')}") == row["source_id"]), {})
    roots = [Path(value) for value in config.get("attachment_roots", [])]
    if isinstance(source, WeChatReader) and source.archive.source.account_dir:
        account_dir = source.archive.source.account_dir
        roots.extend((account_dir / "msg" / "file", account_dir / "msg" / "attach"))
    for root in roots:
        try:
            root = _local_path(root)
            if raw:
                path = _local_path(Path(raw))
                if path.is_relative_to(root):
                    yield path
        except (OSError, ValueError):
            continue
    if isinstance(source, WeChatReader) and source.archive.source.account_dir and ref["kind"] == "file":
        # The native provider already indexes the account's local file cache.
        match = source.attachments.inspect({**ref, "path": "", "local_path": ""})
        if match.status == "available":
            path = _local_path(Path(match.path))
            if path.is_relative_to(_local_path(source.archive.source.account_dir / "msg" / "file")):
                yield path


def _copy(source, directory, filename, expected):
    if not stat.S_ISREG(source.stat().st_mode):
        return None
    temp = None
    size = 0
    try:
        digest = hashlib.md5()
        with source.open("rb") as original, tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
            temp = Path(output.name)
            for chunk in iter(lambda: original.read(1024 * 1024), b""):
                digest.update(chunk)
                output.write(chunk)
                size += len(chunk)
        if digest.hexdigest() != expected:
            return None
        for n in range(1000):
            target = directory / (filename if n == 0 else f"{Path(filename).stem} ({n}){Path(filename).suffix}")
            try:
                if os.name == "nt":
                    temp.rename(target)
                else:
                    os.link(temp, target)
                return {"status": "saved", "path": str(target), "name": target.name, "size_bytes": size}
            except FileExistsError:
                continue
        raise OSError("too many duplicate filenames")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def save_local_attachment(settings, source, row, ref):
    unavailable = {"status": "unavailable", "message": "本机未找到可核对的附件原件"}
    materialize = getattr(source, "materialize_attachment", None)
    if callable(materialize):
        directory = _local_path(Path(settings.get("download_dir") or Path.home() / "Downloads" / "QQWeChatReader-Attachments"))
        try:
            cached = _local_path(Path(materialize(ref)))
            directory.mkdir(parents=True, exist_ok=True)
            filename = _name(ref.get("name") or cached.name)
            target = directory / filename
            for n in range(1000):
                candidate = target if n == 0 else directory / f"{target.stem} ({n}){target.suffix}"
                if not candidate.exists():
                    candidate.write_bytes(cached.read_bytes())
                    return {"status": "saved", "path": str(candidate), "name": candidate.name,
                            "size_bytes": candidate.stat().st_size}
            return {"status": "unavailable", "message": "下载目录中同名附件过多"}
        except (OSError, ValueError, RuntimeError):
            return {"status": "unavailable", "message": "Discord 附件下载失败"}
    expected = str(ref.get("md5") or "").lower()
    if source is None or not re.fullmatch("[0-9a-f]{32}", expected):
        return unavailable
    directory = _local_path(Path(settings.get("download_dir") or Path.home() / "Downloads" / "QQWeChatReader-Attachments"))
    try:
        for candidate in _candidates(settings, source, row, ref):
            if candidate.suffix.casefold() == ".dat" and ref["kind"] == "image":
                continue
            if candidate.is_file():
                directory.mkdir(parents=True, exist_ok=True)
                saved = _copy(candidate, directory, _name(ref.get("name") or candidate.name), expected)
                if saved:
                    return saved
    except (OSError, ValueError):
        return unavailable
    return unavailable

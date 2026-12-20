"""Local WeChat attachment source used by :class:`WeChatReader`.

The message archive and the WeChat client cache are separate stores.  This
provider joins them only when an attachment is explicitly requested.  It does
not scan or copy media while messages are being read.
"""

from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path
import struct
import time
from typing import Any, Callable, Iterable

from .attachments import AttachmentResolution, AttachmentResolver, AttachmentUnavailable


V1_MAGIC = b"\x07\x08\x05\x56\x02\x05"
V2_MAGIC = b"\x07\x08\x56\x32\x08\x07"


class WeChatNativeAttachmentProvider(AttachmentResolver):
    """Resolve attachments from one local WeChat account directory.

    ``image_key_provider`` is intentionally injectable.  The native bridge can
    provide the key obtained from the currently bound Weixin process without
    making the standalone reader depend on that bridge or on its process
    internals.  ``cfg_dword`` plus ``wxid`` is an offline alternative used by
    WeChat 4.x when those two values are already available.
    """

    def __init__(
        self,
        account_dir: str | Path,
        cache_dir: str | Path | None = None,
        *,
        group_ids: Iterable[str] = (),
        wxid: str = "",
        image_key: str | bytes | None = None,
        xor_key: int | None = None,
        cfg_dword: int | None = None,
        image_key_provider: Callable[[dict[str, Any]], Any] | None = None,
    ):
        self.account_dir = Path(account_dir).expanduser().resolve()
        self.wxid = str(wxid or "")
        self.group_ids = tuple(str(item) for item in group_ids if str(item))
        self.image_key = image_key
        self.xor_key = xor_key
        self.cfg_dword = cfg_dword
        self.image_key_provider = image_key_provider
        self._image_index: dict[str, list[Path]] | None = None
        self._file_index: dict[str, list[Path]] | None = None
        self._image_index_at = 0.0
        self._file_index_at = 0.0
        roots = [self.account_dir / "msg" / "attach", self.account_dir / "msg" / "file"]
        super().__init__(cache_dir=cache_dir, allowed_roots=roots)

    def inspect(self, reference: dict[str, Any]) -> AttachmentResolution:
        source = self._find_source(reference)
        if source is None:
            return AttachmentResolution(status="remote_only" if reference.get("remote_available") else "missing",
                                        reason="微信本地附件缓存中没有匹配文件")
        # Encrypted .dat bytes are not the image/file bytes.  We report the
        # source as available and perform decryption/integrity checks only when
        # materialize() is explicitly called.
        expected = str(reference.get("md5") or "").lower()
        if expected and not _looks_like_md5(expected) and reference.get("kind") != "image":
            expected = ""
        return AttachmentResolution(
            status="available", path=str(source), size=source.stat().st_size,
            mime_type=mimetypes.guess_type(str(reference.get("name") or source.name))[0] or "",
            reason="本地微信附件缓存",
        )

    def materialize(self, reference: dict[str, Any], *, name: str | None = None) -> Path:
        if self.cache_dir is None:
            raise AttachmentUnavailable("attachment cache is not configured")
        source = self._find_source(reference)
        if source is None:
            raise AttachmentUnavailable("微信本地附件缓存中没有匹配文件")
        kind = str(reference.get("kind") or "file").lower()
        if kind == "image" and source.suffix.lower() == ".dat":
            data = self._decrypt_dat(source, reference)
            self._verify_md5(data, reference)
            extension = _image_extension(data) or ".img"
            filename = name or (Path(str(reference.get("name") or "image")).stem + extension)
            return self._write_bytes(data, filename)
        expected = str(reference.get("md5") or "").lower()
        if expected and _looks_like_md5(expected) and _md5_file(source) != expected:
            raise AttachmentUnavailable("微信附件 MD5 与归档元数据不一致")
        filename = name or _safe_name(str(reference.get("name") or source.name))
        return self._copy_to_cache(source, filename)

    def _find_source(self, reference: dict[str, Any]) -> Path | None:
        raw_path = str(reference.get("path") or reference.get("local_path") or "").strip()
        if raw_path:
            candidate = Path(raw_path).expanduser()
            if candidate.is_file() and self._allowed(candidate.resolve()):
                return candidate.resolve()
        kind = str(reference.get("kind") or "file").lower()
        if kind == "image":
            return self._find_image(reference)
        return self._find_file(reference)

    def _find_image(self, reference: dict[str, Any]) -> Path | None:
        md5 = str(reference.get("md5") or "").lower()
        if not _looks_like_md5(md5):
            return None
        names = (md5 + "_h.dat", md5 + ".dat", md5 + "_t.dat")
        index = self._get_image_index()
        for wanted in names:
            hits = index.get(wanted.lower(), ())
            if hits:
                return hits[0]
        # The WeChat client can finish writing an attachment after the reader
        # has already inspected another message. Refresh once on a miss so a
        # long-running reader does not keep a stale filesystem index forever.
        if self._image_index is not None and time.monotonic() - self._image_index_at >= 30:
            self._image_index = None
            index = self._get_image_index()
            for wanted in names:
                hits = index.get(wanted.lower(), ())
                if hits:
                    return hits[0]
        return None

    def _find_file(self, reference: dict[str, Any]) -> Path | None:
        if not (self.account_dir / "msg" / "file").is_dir():
            return None
        name = _safe_name(str(reference.get("name") or ""))
        if not name:
            return None
        expected_size = reference.get("size")
        try:
            expected_size = int(expected_size) if expected_size is not None else None
        except (TypeError, ValueError):
            expected_size = None
        for hit in self._get_file_index().get(name.casefold(), ()):
            if expected_size is not None and hit.stat().st_size != expected_size:
                continue
            return hit
        if self._file_index is not None and time.monotonic() - self._file_index_at >= 30:
            self._file_index = None
            for hit in self._get_file_index().get(name.casefold(), ()):
                if expected_size is not None and hit.stat().st_size != expected_size:
                    continue
                return hit
        return None

    def _get_image_index(self) -> dict[str, list[Path]]:
        if self._image_index is None:
            index: dict[str, list[Path]] = {}
            base = self.account_dir / "msg" / "attach"
            if base.is_dir():
                for hit in base.rglob("*.dat"):
                    if hit.is_file():
                        index.setdefault(hit.name.casefold(), []).append(hit.resolve())
            self._image_index = index
            self._image_index_at = time.monotonic()
        return self._image_index

    def _get_file_index(self) -> dict[str, list[Path]]:
        if self._file_index is None:
            index: dict[str, list[Path]] = {}
            base = self.account_dir / "msg" / "file"
            if base.is_dir():
                for hit in base.rglob("*"):
                    if hit.is_file():
                        index.setdefault(hit.name.casefold(), []).append(hit.resolve())
            self._file_index = index
            self._file_index_at = time.monotonic()
        return self._file_index

    def _decrypt_dat(self, path: Path, reference: dict[str, Any]) -> bytes:
        data = path.read_bytes()
        if data.startswith(V2_MAGIC):
            if len(data) < 15:
                raise AttachmentUnavailable("微信图片 .dat 头部不完整")
            aes_size, xor_size = struct.unpack_from("<II", data, 6)
            aes_block_size = aes_size + (16 - aes_size % 16) if aes_size % 16 else aes_size + 16
            offset = 15
            if offset + aes_block_size > len(data) or xor_size > len(data) - offset - aes_block_size:
                raise AttachmentUnavailable("微信图片 .dat 长度字段无效")
            key, derived_xor = self._image_keys(reference)
            if not key:
                raise AttachmentUnavailable("waiting_for_wechat_key")
            try:
                from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
                decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
                plain = decryptor.update(data[offset:offset + aes_block_size]) + decryptor.finalize()
            except Exception as exc:
                raise AttachmentUnavailable(f"微信图片 AES 解密失败: {type(exc).__name__}") from exc
            pad = plain[-1] if plain else 0
            if 1 <= pad <= 16 and plain.endswith(bytes([pad]) * pad):
                plain = plain[:-pad]
            xor = self.xor_key if self.xor_key is not None else derived_xor
            tail = bytes(value ^ (xor & 0xFF) for value in data[-xor_size:]) if xor_size else b""
            output = plain + data[offset + aes_block_size:len(data) - xor_size] + tail
            return _strip_image_footer(output)
        if data.startswith(V1_MAGIC):
            xor = self.xor_key if self.xor_key is not None else self._xor_from_cfg()
            if xor is None:
                raise AttachmentUnavailable("waiting_for_wechat_key")
            return bytes(value ^ (xor & 0xFF) for value in data[22:])
        for candidate in (0x88, 0x30, 0xFF, 0xE9):
            output = bytes(value ^ candidate for value in data)
            if _image_extension(output):
                return output
        raise AttachmentUnavailable("无法识别微信图片格式")

    def _image_keys(self, reference: dict[str, Any]) -> tuple[bytes | None, int]:
        value = self.image_key
        if self.image_key_provider is not None:
            try:
                provided = self.image_key_provider(reference)
                if isinstance(provided, tuple):
                    value = provided[0]
                    if len(provided) > 1 and provided[1] is not None:
                        return _normalise_key(value), int(provided[1])
                elif provided:
                    value = provided
            except Exception as exc:
                raise AttachmentUnavailable(f"微信图片密钥提供者失败: {type(exc).__name__}") from exc
        if value:
            return _normalise_key(value), self._xor_from_cfg() or 0
        if self.cfg_dword is not None and self.wxid:
            derived = hashlib.md5(f"{int(self.cfg_dword)}{self.wxid}".encode("utf-8")).digest()[:16]
            return derived, self._xor_from_cfg() or 0
        return None, self._xor_from_cfg() or 0

    def _xor_from_cfg(self) -> int | None:
        return (int(self.cfg_dword) & 0xFF) if self.cfg_dword is not None else None

    def _verify_md5(self, data: bytes, reference: dict[str, Any]) -> None:
        expected = str(reference.get("md5") or "").lower()
        if expected and _looks_like_md5(expected) and hashlib.md5(data).hexdigest() != expected:
            raise AttachmentUnavailable("解密后的微信图片 MD5 与归档元数据不一致")

    def _write_bytes(self, data: bytes, filename: str) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        destination = (self.cache_dir / _safe_name(filename)).resolve()
        if not self._under(destination, self.cache_dir):
            raise AttachmentUnavailable("attachment name escapes cache directory")
        if destination.exists() and _hash_bytes(destination.read_bytes()) == _hash_bytes(data):
            return destination
        temporary = destination.with_name(destination.name + ".part")
        temporary.write_bytes(data)
        temporary.replace(destination)
        return destination

    def _copy_to_cache(self, source: Path, filename: str) -> Path:
        return self._write_bytes(source.read_bytes(), filename)

    def _allowed(self, path: Path) -> bool:
        return any(self._under(path, root) for root in self.allowed_roots)


def _looks_like_md5(value: str) -> bool:
    return len(value) == 32 and all(char in "0123456789abcdef" for char in value)


def _normalise_key(value: str | bytes | None) -> bytes | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value if len(value) == 16 else None
    text = str(value).strip()
    if len(text) == 32:
        try:
            return bytes.fromhex(text)
        except ValueError:
            pass
    raw = text.encode("ascii", "ignore")
    return raw if len(raw) == 16 else None


def _safe_name(value: str) -> str:
    value = Path(value).name.strip() or "attachment"
    return "".join(char if char not in '<>:/\\|?*\"' and ord(char) >= 32 else "_" for char in value)


def _image_extension(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"GIF8"):
        return ".gif"
    if data.startswith(b"RIFF"):
        return ".webp"
    if data.startswith(b"wxgf"):
        return ".wxgf"
    return ""


def _strip_image_footer(data: bytes) -> bytes:
    for ending in (b"\xff\xd9", b"\x49\x45\x4e\44\xae\x42\x60\x82"):
        if data.endswith(ending):
            return data
        position = data.rfind(ending)
        if position > 0 and len(data) - position - len(ending) <= 32:
            return data[:position + len(ending)]
    return data


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

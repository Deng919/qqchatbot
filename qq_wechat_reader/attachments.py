"""Lazy, local-only attachment inspection and materialization."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import mimetypes
from pathlib import Path
import shutil
from typing import Any, Iterable


class AttachmentUnavailable(RuntimeError):
    """The requested attachment is not present in an allowed local source."""


@dataclass(frozen=True)
class AttachmentResolution:
    status: str
    path: str = ""
    size: int | None = None
    sha256: str = ""
    mime_type: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
            "mime_type": self.mime_type,
            "reason": self.reason,
        }


class AttachmentResolver:
    """Resolve local attachment references without downloading by default.

    ``inspect`` only checks an existing local file. ``materialize`` is the
    explicit operation that copies an available file into the rebuildable
    cache directory. Remote-only references remain remote-only until a source
    adapter supplies a local file.
    """

    def __init__(self, cache_dir: str | Path | None = None,
                 allowed_roots: Iterable[str | Path] = ()):
        self.cache_dir = Path(cache_dir).resolve() if cache_dir else None
        self.allowed_roots = tuple(Path(root).resolve() for root in allowed_roots)

    def inspect(self, reference: dict[str, Any]) -> AttachmentResolution:
        raw_path = str(reference.get("path") or reference.get("local_path") or "").strip()
        if not raw_path:
            return AttachmentResolution(
                status="remote_only" if reference.get("remote_available") else "missing",
                reason="no local path in the archive",
            )
        path = Path(raw_path).expanduser()
        if not path.is_absolute() or not path.is_file():
            return AttachmentResolution(status="missing", reason="local file does not exist")
        path = path.resolve()
        if self.allowed_roots and not any(self._under(path, root) for root in self.allowed_roots):
            return AttachmentResolution(status="rejected", reason="path is outside allowed attachment roots")
        digest = _hash_file(path)
        expected = str(reference.get("md5") or "").lower()
        if expected and len(expected) == 32 and _md5_file(path) != expected:
            return AttachmentResolution(status="mismatch", path=str(path), reason="MD5 does not match archive metadata")
        return AttachmentResolution(
            status="available", path=str(path), size=path.stat().st_size,
            sha256=digest, mime_type=mimetypes.guess_type(path.name)[0] or "",
        )

    def resolve_message(self, message) -> list[dict[str, Any]]:
        """Return attachment metadata enriched with local availability."""
        resolved = []
        for reference in message.attachments:
            item = dict(reference)
            item["resolution"] = self.inspect(item).to_dict()
            resolved.append(item)
        return resolved

    def materialize(self, reference: dict[str, Any], *, name: str | None = None) -> Path:
        """Copy one already-local attachment into the temporary cache."""
        if self.cache_dir is None:
            raise AttachmentUnavailable("attachment cache is not configured")
        resolution = self.inspect(reference)
        if resolution.status != "available":
            raise AttachmentUnavailable(resolution.reason or resolution.status)
        source = Path(resolution.path)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        filename = name or str(reference.get("name") or source.name or "attachment")
        destination = (self.cache_dir / filename).resolve()
        if not self._under(destination, self.cache_dir):
            raise AttachmentUnavailable("attachment name escapes cache directory")
        if destination.exists() and _hash_file(destination) == resolution.sha256:
            return destination
        temporary = destination.with_name(destination.name + ".part")
        shutil.copyfile(source, temporary)
        if _hash_file(temporary) != resolution.sha256:
            temporary.unlink(missing_ok=True)
            raise AttachmentUnavailable("cached attachment failed integrity check")
        temporary.replace(destination)
        return destination

    @staticmethod
    def _under(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

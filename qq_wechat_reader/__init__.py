"""Standalone local readers for QQ and WeChat message archives.

The package contains source adapters, a normalized message model, incremental
sync state and a small SQLite store. It deliberately has no dependency on the
QQ Digest web application or summary pipeline.
"""

from .models import GroupRecord, MessageRecord, SenderRecord, SourceHealth
from .protocol import MessageSource, ReaderError
from .service import ReaderService
from .store import MessageStore
from .attachments import AttachmentResolution, AttachmentResolver, AttachmentUnavailable
from .wechat_reader import WeChatReader
from .wechat_native import WeChatNativeAttachmentProvider
from .runtime import UnifiedArchiveRuntime
from .worker import run as run_archive_worker
from .adapters import DiscordDesktopReader, DiscordDesktopSourceConfig

__all__ = [
    "GroupRecord",
    "MessageRecord",
    "MessageSource",
    "MessageStore",
    "ReaderError",
    "ReaderService",
    "SenderRecord",
    "SourceHealth",
    "AttachmentResolution",
    "AttachmentResolver",
    "AttachmentUnavailable",
    "WeChatReader",
    "WeChatNativeAttachmentProvider",
    "UnifiedArchiveRuntime",
    "run_archive_worker",
    "DiscordDesktopReader",
    "DiscordDesktopSourceConfig",
]


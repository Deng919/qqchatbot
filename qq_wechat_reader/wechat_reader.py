"""Unified WeChat reader facade.

Message records come from the archive snapshot. Attachment bytes are resolved
only when requested through the injected local attachment provider.
"""

from __future__ import annotations

from .adapters.wechat import WeChatArchiveReader, WeChatSourceConfig
from .attachments import AttachmentResolver, AttachmentUnavailable
from .wechat_native import WeChatNativeAttachmentProvider


class WeChatReader:
    """One public reader for archived messages and lazy attachments."""

    platform = "wechat"

    def __init__(self, source: WeChatSourceConfig, attachment_provider=None):
        self.archive = WeChatArchiveReader(source)
        if attachment_provider is not None:
            self.attachments = attachment_provider
        elif source.account_dir:
            self.attachments = WeChatNativeAttachmentProvider(
                source.account_dir,
                source.attachment_cache_dir,
                group_ids=(source.native_group_id,),
                wxid=source.wxid,
                image_key=source.image_key,
                xor_key=source.xor_key,
                cfg_dword=source.cfg_dword,
            )
        else:
            self.attachments = AttachmentResolver()
        self.source_id = self.archive.source_id
        self.account_id = self.archive.account_id

    def discover_groups(self):
        return self.archive.discover_groups()

    def read_messages(self, group_id, start, end):
        return self.archive.read_messages(group_id, start, end)

    def health(self):
        return self.archive.health()

    def attachment_status(self, message):
        return self.attachments.resolve_message(message)

    def load_attachment(self, message, index=0):
        if index < 0 or index >= len(message.attachments):
            raise AttachmentUnavailable("attachment index is out of range")
        return self.attachments.materialize(message.attachments[index])

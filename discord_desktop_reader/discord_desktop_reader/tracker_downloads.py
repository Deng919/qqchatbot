"""Save files linked by Discord's native attachment records."""

from __future__ import annotations

import mimetypes
from time import monotonic
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .attachments import AttachmentUnavailable, discord_attachment_path


class _RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_attachment(provider, reference: dict, max_bytes: int, user_agent: str) -> str | None:
    if provider.archived_path(reference) is not None:
        return None
    url = reference.get("url") or ""
    if not discord_attachment_path(url, reference["id"]):
        raise AttachmentUnavailable("附件地址与 Discord 附件记录不匹配")
    size = reference.get("size")
    if size is None or not 0 <= size <= max_bytes:
        raise AttachmentUnavailable("附件大小超出归档范围")

    opener = build_opener(ProxyHandler({}), _RejectRedirect())
    deadline = monotonic() + 60
    headers = {"Accept-Encoding": "identity", "User-Agent": user_agent}
    with opener.open(Request(url, headers=headers), timeout=10) as response:
        length = response.headers.get("Content-Length")
        sent_size = int(length) if length is not None else None
        if response.status != 200 or (sent_size is not None and not 0 <= sent_size <= max_bytes):
            raise AttachmentUnavailable("附件响应不完整或超过归档大小限制")
        image = reference.get("kind") == "image"
        expected_type = reference.get("content_type") or mimetypes.guess_type(reference["name"])[0] or ""
        response_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().casefold()
        different_format = (image and expected_type.startswith("image/") and response_type.startswith("image/")
                            and response_type != expected_type.casefold())
        if not image and sent_size not in (None, size):
            raise AttachmentUnavailable("附件原件大小与 Discord 记录不符")

        def chunks(limit, expected):
            received = 0
            while chunk := response.read1(min(1024 * 1024, limit - received + 1)):
                received += len(chunk)
                if received > limit or monotonic() > deadline:
                    raise AttachmentUnavailable("附件读取超出大小或时间限制")
                yield chunk
            if expected is not None and received != expected:
                raise AttachmentUnavailable("附件原件未传输完整")

        if image and (sent_size != size or different_format):
            data = b"".join(chunks(sent_size if sent_size is not None else max_bytes, sent_size))
            if len(data) != size or different_format:
                if provider.archived_copy(reference):
                    return None
                provider.save_image_copy(reference, data)
                return "usable_copy"
            provider.materialize(reference, body=data)
        else:
            provider.materialize(reference, body=chunks(size, size))
    return "original"

"""Save files linked by Discord's native attachment records."""

from __future__ import annotations

from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .attachments import AttachmentUnavailable


class _RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_attachment(provider, reference: dict, max_bytes: int, user_agent: str) -> bool:
    if provider.archived_path(reference) is not None:
        return False
    url = reference.get("url") or ""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in {"cdn.discordapp.com", "media.discordapp.net"}:
        raise AttachmentUnavailable("附件地址不属于 Discord CDN")
    segments = parts.path.split("/", 4)
    if (len(segments) != 5 or segments[1] != "attachments" or not segments[2].isascii()
            or not segments[2].isdecimal() or segments[3] != reference["id"] or not segments[4]):
        raise AttachmentUnavailable("附件地址与 Discord 附件记录不匹配")
    size = reference.get("size")
    if size is None or not 0 <= size <= max_bytes:
        raise AttachmentUnavailable("附件大小超出归档范围")

    opener = build_opener(ProxyHandler({}), _RejectRedirect())
    deadline = monotonic() + 60
    headers = {"Accept-Encoding": "identity", "User-Agent": user_agent}
    with opener.open(Request(url, headers=headers), timeout=10) as response:
        sent_size = response.headers.get("Content-Length")
        if response.status != 200 or (sent_size is not None and int(sent_size) != size):
            raise AttachmentUnavailable("附件原件大小与 Discord 记录不符")

        def chunks():
            remaining = size
            while chunk := response.read1(min(1024 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0 or monotonic() > deadline:
                    raise AttachmentUnavailable("附件读取超出大小或时间限制")
                yield chunk
            if remaining:
                raise AttachmentUnavailable("附件原件未传输完整")

        provider.materialize(reference, body=chunks())
    return True

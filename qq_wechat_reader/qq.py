"""NTQQ local database collector.

Reads group messages from decrypted NTQQ SQLite databases.  Requires the
databases to be decrypted beforehand (the QQ client encrypts them at rest).
See docs/superpowers/plans/2026-08-24-qq-digest-mvp.md for setup.

Safety: opens databases in read-only URI mode, never writes to them.
"""

from __future__ import annotations

import base64
import binascii
import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .normalized import NormalizedMessage
from .identity import SenderIdentityResolver, same_sender
from .protocol import ReaderError

class CollectionIncompleteError(ReaderError):
    pass
from .protobuf import extract_message_text


_META_COLUMNS = '"40001","40020","40021","40027","40050"'


def _merge_identity(previous, incoming):
    if (previous.timestamp != incoming.timestamp or previous.group_id != incoming.group_id
            or previous.msg_id != incoming.msg_id
            or not same_sender(previous.content_json, previous.sender_qq, incoming.content_json, incoming.sender_qq)):
        return None
    metadata = dict(previous.content_json)
    for key in ('sender_name', 'sender_uid', 'sender_card', 'sender_nickname'):
        if incoming.content_json.get(key) and not metadata.get(key):
            metadata[key] = incoming.content_json[key]
    return previous.model_copy(update={'content_json': metadata, 'sender_qq': previous.sender_qq or incoming.sender_qq})


class NTQQCollector:
    """Collect messages from decrypted NTQQ local databases.

    Args:
        db_dir: Directory containing decrypted databases (nt_msg.db,
                group_info.db, etc.).
        qq_number: The QQ account number (used for path resolution only).
        timezone_name: Timezone for returned timestamps.
    """

    def __init__(
        self,
        db_dir: str | Path,
        qq_number: int = 0,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self.db_dir = Path(db_dir)
        self.qq_number = qq_number
        self.timezone = ZoneInfo(timezone_name)
        self._group_names: dict[int, str] | None = None
        self._identities = None
        self._identity_stamp = None

    def _prepare_identities(self):
        paths=[self.db_dir/name for name in ('group_info.db','profile_info.db','nt_msg.db')]
        def stamp_for(path):
            try:
                info=path.stat();return info.st_mtime_ns,info.st_size
            except OSError:return None
        stamp=tuple(stamp_for(path) for path in paths)
        if self._identities is None or stamp!=self._identity_stamp:
            self._identities=SenderIdentityResolver(self.db_dir);self._identity_stamp=stamp

    def _resolve_sender(self,message):
        if self._identities is None:self._prepare_identities()
        return self._identities.enrich(message)

    # ------------------------------------------------------------------
    # Group discovery
    # ------------------------------------------------------------------

    def group_names(self) -> dict[int, str]:
        """Read the group directory without opening any message database."""
        self._load_group_names()
        return dict(self._group_names or {})

    def discover_groups(self) -> list[dict]:
        """Return groups from group_info.db with message counts.

        Each dict has: group_id, name, latest_message_at, message_count_30d.
        """
        self._load_group_names()
        assert self._group_names is not None

        cutoff_ts = int(datetime.now(self.timezone).timestamp()) - 30 * 24 * 60 * 60
        gid_counts: dict[int, int] = {}
        gid_latest_ts: dict[int, int] = {}
        use_searchable = (self.db_dir / "group_msg_fts.db").exists()
        msg_db = self._open_fts_db() if use_searchable else self._open_msg_db()
        try:
            if use_searchable:
                cursor = msg_db.execute(
                    'SELECT "40021","40050" FROM group_msg_fts ORDER BY rowid DESC'
                )
            else:
                cursor = msg_db.execute(
                    f"SELECT {_META_COLUMNS} FROM group_msg_table ORDER BY rowid DESC"
                )
            for row in cursor:
                peer = row[0] if use_searchable else row[2]
                ts = row[1] if use_searchable else row[4]
                peer = peer or ""
                ts = ts or 0
                if peer and str(peer).isdigit() and ts >= cutoff_ts:
                    gid = int(peer)
                    gid_counts[gid] = gid_counts.get(gid, 0) + 1
                    if ts > gid_latest_ts.get(gid, 0):
                        gid_latest_ts[gid] = ts
        except sqlite3.DatabaseError as exc:
            source = "全文库" if use_searchable else "消息库"
            raise CollectionIncompleteError(
                f"群列表{source}统计不完整: {exc}"
            ) from exc
        finally:
            msg_db.close()

        groups: list[dict] = []
        for group_id, name in self._group_names.items():
            count = gid_counts.get(group_id, 0)
            latest_ts = gid_latest_ts.get(group_id, 0)
            latest_dt = (
                datetime.fromtimestamp(latest_ts, tz=self.timezone)
                if latest_ts
                else None
            )
            groups.append(
                {
                    "group_id": group_id,
                    "name": name,
                    "latest_message_at": latest_dt,
                    "message_count_30d": count,
                }
            )
        return groups

    # ------------------------------------------------------------------
    # Message collection
    # ------------------------------------------------------------------

    def collect(
        self, group_id: int, start: datetime, end: datetime
    ) -> Iterable[NormalizedMessage]:
        """Yield NormalizedMessage objects for the given group and time window.

        Current NTQQ versions persist searchable message text in
        group_msg_fts.db. Older versions are supported through the legacy
        protobuf BLOB path in nt_msg.db.
        """
        self._prepare_identities()
        if (self.db_dir / "group_msg_fts.db").exists():
            messages=list(self._collect_searchable(group_id,start,end))
            by_id={message.msg_id:message for message in messages}
            if (self.db_dir/'nt_msg.db').is_file():
                try:
                    connection=self._open_msg_db()
                    try:rows=self._scan_metadata(connection,group_id,int(start.timestamp()),int(end.timestamp()))
                    finally:connection.close()
                    indexed = {(str(row[0]), row[3]): row for row in rows}
                    for message in messages:
                        row = indexed.get((message.msg_id, int(message.timestamp.timestamp())))
                        if not row or not same_sender(message.content_json, message.sender_qq,
                                                      {'sender_uid': row[4]}, row[2]):
                            message.content_json['attachment_source_unavailable'] = True
                        elif isinstance(row[5], int):
                            message.content_json['message_sequence'] = row[5]
                    for message in self._fetch_blobs(rows,group_id,datetime.now(self.timezone)):
                        previous = by_id.get(message.msg_id)
                        if previous is None:
                            if message.content_json.get('attachments') or message.content_json.get('forward_messages'):
                                by_id[message.msg_id] = message
                            continue
                        merged = _merge_identity(previous, message)
                        if merged is not None:
                            for key in ('attachments', 'forward_messages'):
                                if message.content_json.get(key):
                                    merged.content_json[key] = message.content_json[key]
                            by_id[message.msg_id] = merged
                except (sqlite3.Error,CollectionIncompleteError):
                    for message in messages:message.content_json['attachment_source_unavailable']=True
            else:
                for message in messages:
                    message.content_json['attachment_source_unavailable'] = True
            if (self.db_dir / 'nt_msg_media.db').is_file():
                try:
                    for message in self._collect_message_media(group_id, start, end):
                        previous = by_id.get(message.msg_id)
                        if previous is None:
                            if message.text or message.content_json.get('attachments') or message.content_json.get('forward_messages'):
                                by_id[message.msg_id] = message
                        elif (previous := _merge_identity(previous, message)) is not None:
                            metadata = dict(previous.content_json)
                            used_recovery = 'message_sequence' not in metadata
                            metadata.setdefault('message_sequence', message.content_json['message_sequence'])
                            refs = list(metadata.get('attachments', []))
                            authoritative = {ref.get('kind') for ref in refs if ref.get('md5')}
                            recovered = message.content_json.get('attachments', [])
                            recovered_kinds = {ref.get('kind') for ref in recovered if ref.get('md5')}
                            refs = [ref for ref in refs if ref.get('md5') or ref.get('kind') not in recovered_kinds]
                            added_refs = [ref for ref in recovered if ref.get('kind') not in authoritative]
                            refs.extend(added_refs)
                            used_recovery = used_recovery or bool(added_refs)
                            if refs:
                                metadata['attachments'] = refs
                            if not metadata.get('forward_messages') and message.content_json.get('forward_messages'):
                                metadata['forward_messages'] = message.content_json['forward_messages']
                                used_recovery = True
                            if used_recovery:
                                metadata['attachment_source_unavailable'] = True
                            by_id[message.msg_id] = previous.model_copy(update={'content_json': metadata})
                except (sqlite3.Error, ValueError, TypeError, KeyError):
                    pass
            # The media index can be newer than the decrypted message snapshot.
            # It also retains pure-image messages absent from the text index.
            try:
                for message in self._collect_indexed_images(group_id, start, end):
                    previous = by_id.get(message.msg_id)
                    if previous is None:
                        by_id[message.msg_id] = message
                    elif (previous := _merge_identity(previous, message)) is not None:
                        by_id[message.msg_id] = previous
                        refs = list(previous.content_json.get('attachments', []))
                        # The message element is authoritative when both source
                        # snapshots already supply image identities for this ID.
                        if any(ref.get('kind') == 'image' and ref.get('md5') for ref in refs):
                            continue
                        known = {ref.get('md5') for ref in refs if ref.get('kind') == 'image'}
                        for ref in message.content_json['attachments']:
                            if ref['md5'] not in known:
                                refs.append({**ref, 'key': f"image:{ref['md5']}:{len(refs)}"})
                                known.add(ref['md5'])
                        by_id[message.msg_id] = previous.model_copy(update={
                            'content_json': {**previous.content_json, 'attachments': refs}})
            except sqlite3.Error:
                for message in by_id.values():
                    message.content_json['attachment_source_unavailable'] = True
            yield from sorted(by_id.values(),key=lambda message:(message.timestamp,message.msg_id))
            return

        start_ts = int(start.timestamp())
        end_ts = int(end.timestamp())
        now = datetime.now(self.timezone)

        msg_db = self._open_msg_db()
        try:
            matching_rows = self._scan_metadata(msg_db, group_id, start_ts, end_ts)
        finally:
            msg_db.close()

        yield from self._fetch_blobs(matching_rows, group_id, now)

    def _collect_message_media(
        self, group_id: int, start: datetime, end: datetime
    ) -> Iterable[NormalizedMessage]:
        path = self.db_dir / 'nt_msg_media.db'
        connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
        try:
            rows = connection.execute(
                'SELECT msg_id,timestamp,sender_uid,sender_qq,message_sequence,text,kind,content_json '
                'FROM message_media WHERE group_id=? AND timestamp>=? AND timestamp<=? '
                'ORDER BY timestamp,msg_id',
                (group_id, int(start.timestamp()), int(end.timestamp())),
            )
            for mid, ts, uid, sender, sequence, text, kind, metadata in rows:
                content = json.loads(metadata)
                for ref in content.get('attachments', []):
                    ref['origin'] = 'ntqq_message_media'
                if not text and content.get('attachments'):
                    text = ''.join('[图片]' if ref['kind']=='image' else '[文件]' for ref in content['attachments'])
                if not text and content.get('forward_messages'):
                    text = '[转发]'
                content.update(sender_uid=uid, message_sequence=sequence, attachment_source_unavailable=True)
                yield self._resolve_sender(NormalizedMessage(
                    msg_id=mid, group_id=group_id, sender_qq=sender,
                    timestamp=datetime.fromtimestamp(ts, self.timezone),
                    message_type=self._map_kind(kind), text=text, content_json=content,
                    source_id='ntqq_message_media', collected_at=datetime.now(self.timezone)))
        finally:
            connection.close()

    def _collect_indexed_images(
        self, group_id: int, start: datetime, end: datetime
    ) -> Iterable[NormalizedMessage]:
        """Read explicit group-image records with exact message IDs and MD5s.

        Current QQ stores the 16-byte digest as base64 in this index. Neither
        image filenames nor neighboring text messages establish an association.
        """
        path = self.db_dir / 'files_in_chat.db'
        if not path.is_file():
            return
        connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
        messages: dict[str, NormalizedMessage] = {}
        now = datetime.now(self.timezone)
        try:
            rows = connection.execute(
                'SELECT "40001","40020","40050","45402","45403","45406" '
                'FROM files_in_chat_table WHERE "40021"=? AND "40010"=2 '
                'AND "45002"=2 AND "40050">=? AND "40050"<=? '
                'ORDER BY "40050","40001","45001"',
                (str(group_id), int(start.timestamp()), int(end.timestamp())),
            )
            for msg_id, sender_uid, timestamp, name, local_path, encoded_md5 in rows:
                if not isinstance(encoded_md5, (str, bytes)):
                    continue
                try:
                    digest = base64.b64decode(encoded_md5, validate=True)
                except (ValueError, binascii.Error):
                    continue
                if len(digest) != 16:
                    continue
                message = messages.get(str(msg_id))
                moment = datetime.fromtimestamp(int(timestamp), tz=self.timezone)
                uid = str(sender_uid or '')
                if message is None:
                    sender_qq = int(uid) if uid.isdigit() else None
                    message = self._resolve_sender(NormalizedMessage(
                        msg_id=str(msg_id), group_id=group_id, sender_qq=sender_qq,
                        timestamp=moment, message_type='file', text='[图片]',
                        content_json={'sender_uid': uid, 'attachments': []},
                        source_id='ntqq_media_index', collected_at=now,
                    ))
                    messages[message.msg_id] = message
                if message.timestamp != moment or message.content_json.get('sender_uid') != uid:
                    continue
                refs = message.content_json['attachments']
                md5 = digest.hex()
                if len(refs) < 100 and not any(ref['md5'] == md5 for ref in refs):
                    refs.append({'key': f'image:{md5}:{len(refs)}', 'kind': 'image', 'origin':'ntqq_media_index',
                        'name': str(name or '图片')[:200], 'path': str(local_path or ''), 'md5': md5})
        finally:
            connection.close()
        yield from messages.values()

    def _collect_searchable(
        self, group_id: int, start: datetime, end: datetime
    ) -> Iterable[NormalizedMessage]:
        """Read normalized message text from group_msg_fts.db."""
        start_ts = int(start.timestamp())
        end_ts = int(end.timestamp())
        collected_at = datetime.now(self.timezone)
        connection = self._open_fts_db()
        rows: list[tuple] = []
        try:
            cursor = connection.execute(
                'SELECT "40001","40050","40020","40021","40027",'
                '"41701","41702","41703","41704" '
                'FROM group_msg_fts WHERE "40027"=? AND "40021"=? AND "40050" BETWEEN ? AND ? '
                'ORDER BY "40050" DESC,rowid DESC', (group_id, str(group_id), start_ts, end_ts)
            )
            rows.extend(cursor)
        except sqlite3.DatabaseError as exc:
            raise CollectionIncompleteError(f"消息全文读取不完整: {exc}") from exc
        finally:
            connection.close()

        for row in reversed(rows):
            message = self._normalize_searchable_row(row, group_id, collected_at)
            if message is not None:
                yield message

    def _normalize_searchable_row(
        self, row: tuple, group_id: int, collected_at: datetime
    ) -> NormalizedMessage | None:
        msg_id, timestamp, sender_uid, _gid_text, _gid_int, body, filename, kind, _subtype = row
        text = (body or filename or "").strip()
        if not text:
            if str(kind) != '3':
                return None
            text = '[文件]'

        kind_map = {
            "2": "text",
            "3": "file",
            "8": "forward",
            "9": "reply",
            "11": "link",
        }
        sender_text = str(sender_uid or "")
        sender_qq = int(sender_text) if sender_text.isdigit() else None
        content_json = {"sender_uid": sender_text} if sender_text else {}
        if str(kind)=='3':content_json['attachments']=[{'key':'file:unknown:0','kind':'file','origin':'ntqq_fts','name':filename or text,'path':'','md5':''}]
        return self._resolve_sender(NormalizedMessage(
            msg_id=str(msg_id),
            group_id=group_id,
            sender_qq=sender_qq,
            timestamp=datetime.fromtimestamp(int(timestamp), tz=self.timezone),
            message_type=kind_map.get(str(kind), "unknown"),
            text=text,
            content_json=content_json,
            source_id="ntqq_fts",
            collected_at=collected_at,
        ))

    def _scan_metadata(
        self,
        msg_db: sqlite3.Connection,
        group_id: int,
        start_ts: int,
        end_ts: int,
    ) -> list[tuple[int, str, int, int, str, int | None]]:
        """Read exact group/time metadata plus optional modern message sequence.

        The 40021 column stores the numeric group_id directly.
        Rowids are message IDs and do not establish chronological order.
        """
        matching: list[tuple[int, str, int, int, str, int | None]] = []
        gid_str = str(group_id)
        try:
            cur = msg_db.cursor()
            cur.execute('PRAGMA table_info(group_msg_table)')
            columns={row[1] for row in cur}
            sender_column='40033' if '40033' in columns else '40027'
            sequence_column='"40003"' if '40003' in columns else 'NULL'
            metadata_columns=f'"40001","40020","40021","{sender_column}","40050",{sequence_column}'
            modern_peer = '40033' in columns and '40027' in columns
            indices = {row[1] for row in cur.execute('PRAGMA index_list(group_msg_table)')}
            indexed = (' INDEXED BY group_msg_table_idx40027_40003'
                       if modern_peer and 'group_msg_table_idx40027_40003' in indices else '')
            peer_filter = '"40027"=? AND ' if modern_peer else ''
            parameters = (group_id, gid_str, start_ts, end_ts) if modern_peer else (gid_str, start_ts, end_ts)
            cur.execute(
                f'SELECT rowid, {metadata_columns} FROM group_msg_table{indexed} '
                f'WHERE {peer_filter}"40021"=? AND "40050">=? AND "40050"<=? ORDER BY rowid DESC',
                parameters,
            )
            for row in cur:
                peer = row[3] or ""
                ts = row[5] or 0
                if peer == gid_str and start_ts <= ts <= end_ts:
                    sender = row[4] or 0
                    matching.append((row[1], peer, sender, ts,str(row[2] or ''),row[6]))
        except sqlite3.DatabaseError as exc:
            raise CollectionIncompleteError(f"消息元数据扫描不完整: {exc}") from exc
        return matching

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _fetch_blobs(
        self,
        rows: list[tuple[int, str, int, int, str, int | None]],
        group_id: int,
        collected_at: datetime,
    ) -> Iterable[NormalizedMessage]:
        """Fetch 40800 BLOBs in batches and yield NormalizedMessages."""
        msg_db = self._open_msg_db()
        try:
            mcur = msg_db.cursor()
            batch_size = 50
            for i in range(0, len(rows), batch_size):
                batch = rows[i : i + batch_size]
                ids = [r[0] for r in batch]
                placeholders = ",".join("?" * len(ids))
                mcur.execute(
                    f'SELECT "40001","40800" FROM group_msg_table '
                    f'WHERE "40001" IN ({placeholders}) AND "40021"=?',
                    [*ids,str(group_id)],
                )
                blob_map: dict[int, bytes | None] = {}
                for row in mcur.fetchall():
                    blob_map[row[0]] = row[1]

                for msg_id, peer, sender, ts, sender_uid, sequence in batch:
                    if msg_id not in blob_map:
                        raise CollectionIncompleteError(
                            f"消息正文缺失: group_id={group_id}, msg_id={msg_id}"
                        )
                    blob = blob_map[msg_id]
                    text, msg_type = extract_message_text(blob)
                    kind = self._map_kind(msg_type)
                    from .attachment_sources import attachment_refs
                    refs=attachment_refs(blob)
                    for ref in refs:ref['origin']='ntqq_message'
                    metadata={'sender_uid':sender_uid} if sender_uid else {}
                    if isinstance(sequence, int):metadata['message_sequence']=sequence
                    if refs:metadata['attachments']=refs
                    from .forward_sources import forward_records
                    forwards=forward_records(blob)
                    if forwards:metadata['forward_messages']=forwards
                    if not text:
                        if not refs and not forwards:continue
                        kind = 'file' if refs else 'forward'
                        text = ('[图片]' if all(ref['kind']=='image' for ref in refs) else '[文件]') if refs else '[转发]'
                    yield self._resolve_sender(NormalizedMessage(
                        msg_id=str(msg_id),
                        group_id=group_id,
                        sender_qq=sender if sender else None,
                        timestamp=datetime.fromtimestamp(ts, tz=self.timezone),
                        message_type=kind,
                        source_id='ntqq_message',
                        text=text,
                        content_json=metadata,
                        collected_at=collected_at,
                    ))
        except sqlite3.DatabaseError as exc:
            raise CollectionIncompleteError(f"消息正文读取不完整: {exc}") from exc
        finally:
            msg_db.close()

    def _map_kind(self, msg_type: str) -> str:
        mapping = {
            "text": "text",
            "image": "file",
            "file": "file",
            "reply": "reply",
            "forward": "forward",
            "voice": "file",
            "system": "system",
            "system_text": "system",
            "json": "link",
            "flash": "file",
            "emoji": "unknown",
            "markdown": "text",
        }
        return mapping.get(msg_type, "unknown")

    def _load_group_names(self) -> None:
        """Load group_id -> name from group_info.db."""
        if self._group_names is not None:
            return
        self._group_names = {}

        group_info_path = self.db_dir / "group_info.db"
        if not group_info_path.exists():
            raise FileNotFoundError(f"group_info.db not found at {group_info_path}")

        conn = sqlite3.connect(f"{group_info_path.resolve().as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('SELECT "60001","60007" FROM group_list')
        for row in cur.fetchall():
            gid = row["60001"]
            name = row["60007"]
            self._group_names[gid] = name
        conn.close()

    def _open_msg_db(self) -> sqlite3.Connection:
        msg_db_path = self.db_dir / "nt_msg.db"
        if not msg_db_path.exists():
            raise FileNotFoundError(f"nt_msg.db not found at {msg_db_path}")
        return sqlite3.connect(f"{msg_db_path.resolve().as_uri()}?mode=ro", uri=True)

    def _open_fts_db(self) -> sqlite3.Connection:
        path = self.db_dir / "group_msg_fts.db"
        if not path.exists():
            raise FileNotFoundError(f"group_msg_fts.db not found at {path}")
        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)

"""Count source coverage without exporting messages or changing the archive."""
from collections import Counter
from pathlib import Path
import argparse
import json
import sqlite3

from qq_digest.config import load_config
from qq_digest.message_collection import directory, source_record, original_messages


def audit(db, resolver, original=None):
    counts = Counter()
    for row in db.execute('SELECT * FROM messages'):
        item = source_record(row, resolver, original)
        counts['messages'] += 1
        counts['legacy_verified'] += item['verified']
        counts[item['section']] += 1
        counts['known_channel' if item['channel'] else 'unknown_channel'] += 1
        if item['message_type'] == 'system':
            counts['system'] += 1
        else:
            counts[item['name_source'] + '_name'] += 1
            if not item['sender_name']:
                counts[item['platform'] + '_missing_name'] += 1
        for kind in item['tags']:
            counts[kind + '_messages'] += 1
        counts['direct_links'] += len(item['links'])
        counts['attachment_refs'] += len(item['attachments'])
        counts['forward_nodes'] += len(item['forwarded'])
        counts['incomplete_media_source'] += item['incomplete']
    assert counts['shares'] + counts['other'] + counts['chatter'] == counts['messages']
    assert counts['messages'] == db.execute('SELECT COUNT(*) FROM messages').fetchone()[0]
    return dict(counts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path('config/config.yaml'))
    cfg = load_config(parser.parse_args().config.resolve())
    connection = sqlite3.connect(Path(cfg.archive_path).resolve().as_uri() + '?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')
        with original_messages(cfg.ntqq.db_dir) as original:
            print(json.dumps(audit(connection, directory(cfg.ntqq.db_dir), original), ensure_ascii=False, indent=2))
    finally:
        connection.close()

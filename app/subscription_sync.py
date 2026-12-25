import hashlib
import json
import time
from collections import Counter

from fastapi import HTTPException

from app.tvbox import CORE_FIELDS, config_parts, import_live_source, import_source, published_site, split_live_sources


PREVIEW_SECONDS = 900
MISSING = object()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def live_key(entry):
    for field in ('key', 'id', 'name', 'url'):
        value = entry.get(field)
        if (isinstance(value, str) and value.strip()) or type(value) is int:
            return encode([field, value])
    return None


def vod_fields(source):
    return {**published_site(source), **{field: source[field] for field in CORE_FIELDS}}


def upstream_items(config):
    sites, globals_, single = config_parts(config)
    if not single:
        raise ValueError('检查更新需要 TVBox 单仓配置')
    lives, _, _ = split_live_sources(config, globals_, single)
    spider = globals_.get('spider')
    items = {'vod': {}, 'live': {}}
    ignored = 0
    for kind, entries in (('vod', sites), ('live', lives)):
        keys = [entry_key(kind, entry) for entry in entries]
        counts = Counter(keys)
        for index, (entry, key) in enumerate(zip(entries, keys), 1):
            fields = None
            try:
                if key and counts[key] == 1:
                    fields = vod_fields(import_source(entry, index, True, spider)) if kind == 'vod' else import_live_source(entry, False)[0]
            except ValueError:
                pass
            if fields is None:
                ignored += 1
            if key:
                items[kind][key] = fields
    return items, ignored


def entry_key(kind, entry):
    if not isinstance(entry, dict):
        return None
    if kind == 'live':
        return live_key(entry)
    key = entry.get('key')
    return key.strip() if isinstance(key, str) else None


def get_link(connection, link_id):
    row = connection.execute('SELECT id, url FROM subscription_links WHERE id=?', (link_id,)).fetchone()
    if row is None:
        raise HTTPException(404, '接口地址不存在')
    return row


def start_tracking(connection, link_id, items, selected):
    get_link(connection, link_id)
    row = connection.execute('SELECT known FROM subscription_sync WHERE link_id=?', (link_id,)).fetchone()
    known = json.loads(row['known']) if row else items
    known = {kind: sorted(set(keys).union(selected[kind])) for kind, keys in known.items()}
    connection.execute('INSERT INTO subscription_sync(link_id, known) VALUES (?, ?) ON CONFLICT(link_id) DO UPDATE SET known=excluded.known',
                       (link_id, encode(known)))
    invalidate(connection, link_id)


def invalidate(connection, link_id):
    connection.execute('UPDATE subscription_sync SET preview=NULL, revision=NULL, expires=NULL WHERE link_id=?', (link_id,))


def untrack(connection, kind, local_id):
    column = 'source_id' if kind == 'vod' else 'live_id'
    connection.execute(f'DELETE FROM subscription_sources WHERE {column}=?', (local_id,))


def track(connection, link_id, kind, key, local_id, fields):
    untrack(connection, kind, local_id)
    connection.execute('''INSERT INTO subscription_sources(link_id, kind, upstream_key, source_id, live_id, baseline)
        VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(link_id, kind, upstream_key) DO UPDATE SET
        source_id=excluded.source_id, live_id=excluded.live_id, baseline=excluded.baseline''',
        (link_id, kind, key, local_id if kind == 'vod' else None, local_id if kind == 'live' else None, encode(fields)))


def field_diff(baseline, local, remote):
    changes = []
    for field in sorted(baseline.keys() | remote.keys()):
        before, current, after = (values.get(field, MISSING) for values in (baseline, local, remote))
        if same(before, after):
            continue
        changes.append({'field': field, 'conflict': not same(current, before) and not same(current, after),
                        **{label: value for label, value in (('before', before), ('local', current), ('upstream', after)) if value is not MISSING}})
    return changes


def same(left, right):
    if left is MISSING or right is MISSING:
        return left is right
    return encode(left) == encode(right)


def plan_changes(connection, link_id, items, known):
    tracked = {'vod': {}, 'live': {}}
    for row in connection.execute('''SELECT binding.*, COALESCE(sources.body, live_sources.body) AS local
        FROM subscription_sources AS binding LEFT JOIN sources ON sources.id=binding.source_id
        LEFT JOIN live_sources ON live_sources.id=binding.live_id WHERE binding.link_id=?''', (link_id,)):
        tracked[row['kind']][row['upstream_key']] = row
    occupied_vod = {row[0] for row in connection.execute('SELECT key FROM sources')}
    occupied_live = {live_key(json.loads(row[0])) for row in connection.execute('SELECT body FROM live_sources')}
    changes = []
    for kind, occupied in (('vod', occupied_vod), ('live', occupied_live)):
        for key in sorted(set(tracked[kind]) | (items[kind].keys() - set(known[kind]))):
            row = tracked[kind].get(key)
            remote = items[kind].get(key)
            if remote is None and (not row or key in items[kind]):
                continue
            local_record = json.loads(row['local']) if row else None
            local = (vod_fields(local_record) if kind == 'vod' else local_record) if row else {}
            baseline = json.loads(row['baseline']) if row else {}
            fields = field_diff(baseline, local, remote) if remote is not None else []
            if row and remote is not None and not fields:
                continue
            status = 'new' if not row else 'removed' if remote is None else 'modified'
            blocked_reason = ('保留本地草稿' if status == 'removed' else
                              '草稿已有同标识条目，不会覆盖' if status == 'new' and key in occupied else None)
            if kind == 'vod' and status == 'modified':
                try:
                    merge_draft(kind, local_record, fields, remote)
                except ValueError:
                    blocked_reason = '变更与当前草稿不兼容；请从接口源库重新导入该条目'
            label = (remote or local or baseline).get('name')
            changes.append({'id': len(changes) + 1, 'kind': kind, 'key': key, 'name': label if isinstance(label, str) and label else key,
                            'status': status, 'blocked': blocked_reason is not None, 'blocked_reason': blocked_reason,
                            'conflict': any(field['conflict'] for field in fields),
                            'fields': fields, 'local_id': (row['source_id'] or row['live_id']) if row else None,
                            'local_digest': digest(local_record) if row else None})
    return changes


def preview(connection, link_id, items, ignored):
    get_link(connection, link_id)
    row = connection.execute('SELECT known FROM subscription_sync WHERE link_id=?', (link_id,)).fetchone()
    if not row:
        return {'tracking': False, 'changes': [], 'ignored': ignored}
    changes = plan_changes(connection, link_id, items, json.loads(row['known']))
    revision = digest([items, changes])
    connection.execute('UPDATE subscription_sync SET preview=?, revision=?, expires=? WHERE link_id=?',
                       (encode(items), revision, time.time() + PREVIEW_SECONDS, link_id))
    return {'tracking': True, 'revision': revision, 'ignored': ignored, 'changes': [
        {key: value for key, value in change.items() if key not in {'local_id', 'local_digest'}} for change in changes]}


def apply(database, link_id, revision, selected):
    with database.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        get_link(connection, link_id)
        row = connection.execute('SELECT * FROM subscription_sync WHERE link_id=?', (link_id,)).fetchone()
        if not row or revision != row['revision'] or row['expires'] <= time.time():
            raise HTTPException(409, '更新预览已过期，请重新检查')
        items, known = json.loads(row['preview']), json.loads(row['known'])
        changes = plan_changes(connection, link_id, items, known)
        if revision != digest([items, changes]):
            raise HTTPException(409, '草稿或来源已变化，请重新检查更新')
        chosen = set(selected)
        valid = {change['id'] for change in changes if not change['blocked']}
        if not chosen <= valid:
            raise HTTPException(422, '选中的变更不可应用')
        for change in changes:
            if change['id'] not in chosen:
                continue
            kind, key, local_id = change['kind'], change['key'], change['local_id']
            remote = items[kind][key]
            if local_id is None:
                if kind == 'vod':
                    source = import_source(remote, 1, True)
                    local_id = connection.execute('INSERT INTO sources(key, body) VALUES (?, ?)', (key, encode(source))).lastrowid
                else:
                    local_id = connection.execute('INSERT INTO live_sources(body) VALUES (?)', (encode(remote),)).lastrowid
                known[kind].append(key)
            else:
                update_draft(connection, change, remote)
            track(connection, link_id, kind, key, local_id, remote)
        connection.execute('UPDATE subscription_sync SET known=? WHERE link_id=?', (encode(known), link_id))
        invalidate(connection, link_id)
        database.event(connection, '应用订阅更新', f'{len(chosen)} 项变更；仅更新草稿')
    return {'applied': len(chosen)}


def update_draft(connection, change, remote):
    vod = change['kind'] == 'vod'
    table = 'sources' if vod else 'live_sources'
    local_id = change['local_id']
    original = json.loads(connection.execute(f'SELECT body FROM {table} WHERE id=?', (local_id,)).fetchone()[0])
    merged = merge_draft(change['kind'], original, change['fields'], remote)
    if vod:
        connection.execute("UPDATE sources SET body=?, health='未检测', updated_at=CURRENT_TIMESTAMP WHERE id=?", (encode(merged), local_id))
    else:
        connection.execute('UPDATE live_sources SET body=? WHERE id=?', (encode(merged), local_id))


def merge_draft(kind, original, fields, remote):
    vod = kind == 'vod'
    merged = dict(published_site(original)) if vod else original.copy()
    for field in fields:
        name = field['field']
        if vod and name == 'name':
            continue
        if name in remote:
            merged[name] = int(remote[name]) if vod and name == 'searchable' else remote[name]
        else:
            merged.pop(name, None)
    if not vod:
        return merged
    merged.update({name: original[name] for name in CORE_FIELDS if name not in merged})
    source = import_source(merged, 1, True)
    for name in ('enabled', 'group', 'order', 'notes'):
        source[name] = original[name]
    return source

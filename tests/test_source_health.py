from datetime import datetime, timezone
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qq_digest.archive import Archive
from qq_digest.candidates import CandidateService
from qq_digest.config import AIConfig, Config, NTQQConfig, SecurityConfig, WeChatSource
from qq_digest.knowledge import KnowledgeWriter
from qq_digest.models import GroupConfig
from qq_digest.web.app import create_app
from qq_digest.web.auth import PasswordHasher

NOW = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
OLD = '2026-11-26T10:00:00+00:00'
RECENT = '2026-12-01T09:59:30+00:00'


@pytest.fixture
def fixture(tmp_path):
    archive = Archive.open(tmp_path / 'digest.sqlite')
    archive.upsert_groups([GroupConfig(group_id=123, name='synthetic group')])
    config = Config(security=SecurityConfig(web_password_hash='x' * 32),
                    ai=AIConfig(base_url='https://example.com/v1', model='synthetic', api_key_env='SYNTHETIC_KEY'),
                    data_dir=tmp_path, archive_path=tmp_path / 'digest.sqlite',
                    report_dir=tmp_path / 'reports', knowledge_dir=tmp_path / 'knowledge',
                    work_dir=tmp_path / 'work', log_dir=tmp_path / 'logs',
                    ntqq=NTQQConfig(enabled=True, db_dir=str(tmp_path / 'qq')))
    app = create_app(archive=archive, candidates=CandidateService(archive),
                     knowledge=KnowledgeWriter(tmp_path / 'knowledge'),
                     password_hash=PasswordHasher.hash('synthetic-password'),
                     session_secret='synthetic-secret', config=config)
    client = TestClient(app)
    client.cookies.set('qq_digest_session', app.state.cookie.issue())
    yield archive, config, client
    client.close()
    archive.close()


def health(fixture):
    from qq_digest.source_health import source_health
    archive, config, _ = fixture
    return source_health(archive, config, now=NOW)


def sync(fixture, gid=123, *, status='active', error='', at=RECENT, success=OLD):
    archive = fixture[0]
    with archive.transaction():
        archive.connection.execute('INSERT OR REPLACE INTO sync_state '
            '(group_id,status,error,updated_at,last_success_at) VALUES(?,?,?,?,?)',
            (gid, status, error, at, success))


def wechat(fixture, payload=None):
    archive, config, _ = fixture
    source = WeChatSource(source_key='private-source', group_id=-7,
                         native_group_id='private-native@chatroom', name='synthetic wechat',
                         archive_path=config.data_dir / 'wechat' / 'archive.sqlite')
    config.wechat_sources = [source]
    archive.upsert_groups([GroupConfig(group_id=-7, name='synthetic wechat')])
    source.archive_path.parent.mkdir(exist_ok=True)
    if payload is not None:
        (source.archive_path.parent / 'status.json').write_text(json.dumps(payload), encoding='utf-8')
    return source


def job(fixture, error='', *, status='failed', kind='message_sync', at=RECENT, outcomes=None):
    archive = fixture[0]
    jid = archive.start_job(kind)
    archive.finish_job(jid, status, error, group_outcomes=outcomes)
    with archive.transaction():
        archive.connection.execute('UPDATE jobs SET started_at=?,finished_at=? WHERE job_id=?',
                                   (at, at, jid))
    return jid


def test_endpoint_exists_requires_login_and_is_read_only_during_worker_lock(fixture):
    archive, _, client = fixture
    client.cookies.clear()
    assert client.get('/api/source-health').status_code == 401
    client.cookies.set('qq_digest_session', client.app.state.cookie.issue())
    writes = []
    def authorize(action, *args):
        import sqlite3
        if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                      sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_ALTER_TABLE}:
            writes.append(action)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    archive.connection.set_authorizer(authorize)
    with client.app.state.operations.claim('manual_summary'):
        response = client.get('/api/source-health')
    assert response.status_code == 200
    assert response.json()['issues'] == []
    assert writes == []
    assert response.headers['cache-control'] == 'no-store'


def test_first_collection_and_unconfigured_or_disabled_sources_do_not_alert(fixture):
    assert health(fixture)['issues'] == []
    wechat(fixture)
    assert health(fixture)['issues'] == []
    sync(fixture, status='adapter_incompatible', error='keys_unavailable')
    fixture[1].ntqq.enabled = False
    assert health(fixture)['issues'] == []
    fixture[1].ntqq.enabled = True
    with fixture[0].transaction():
        fixture[0].connection.execute('UPDATE groups SET enabled=0 WHERE group_id=123')
    assert health(fixture)['issues'] == []


@pytest.mark.parametrize('error,category', [
    ('keys_unavailable', 'keys_unavailable'),
    ('未能提取任何数据库密钥', 'keys_unavailable'),
    ('no such column: synthetic_column', 'format_incompatible'),
    ('file is not a database', 'format_incompatible'),
    ('schema_mismatch', 'format_incompatible'),
    ('permission denied', 'other'),
])
def test_sync_failure_classification_and_safe_public_fields(fixture, error, category):
    sync(fixture, status='adapter_incompatible', error=error + ' private-account D:/private-secret chat-text')
    result = health(fixture)
    assert result['issues'][0]['category'] == category
    assert result['issues'][0]['last_success_at'] == OLD
    assert result['issues'][0]['advice']
    assert result['issues'][0]['action_url'] in {'/groups', '/failures'}
    assert all(secret not in json.dumps(result) for secret in
               ('private-account', 'private-secret', 'chat-text', 'synthetic_column', 'synthetic group'))


def test_successful_empty_collection_and_ai_jobs_are_not_reading_failures(fixture):
    sync(fixture, success=RECENT)
    job(fixture, 'AI 502 no such column; 引用校验失败', kind='daily_digest')
    assert health(fixture)['issues'] == []


def test_latest_global_refresh_failure_survives_active_cache_and_wechat_success(fixture):
    sync(fixture, success=RECENT)
    job(fixture, '数据库刷新失败: 未能提取任何数据库密钥', at=OLD)
    job(fixture, status='success', at=RECENT, outcomes={-7: 'success'})
    assert health(fixture)['issues'][0]['category'] == 'keys_unavailable'
    # The cache timestamp is not proof that the failed source has recovered.
    assert health(fixture)['issues'][0]['last_success_at'] is None


def test_global_refresh_failure_persists_after_later_cached_qq_job_success(fixture):
    job(fixture, '数据库刷新失败: QQ 未运行', at=OLD)
    assert health(fixture)['issues'][0]['category'] == 'other'
    job(fixture, status='success', at=RECENT, outcomes={123: 'success'})
    assert health(fixture)['issues'][0]['category'] == 'other'


def test_new_ai_failure_does_not_hide_old_refresh_failure(fixture):
    job(fixture, '数据库刷新失败：no such table: qq', at=OLD)
    job(fixture, 'AI 502', kind='daily_digest')
    assert health(fixture)['issues'][0]['category'] == 'format_incompatible'


def test_wechat_heartbeat_stale_not_hidden_by_digest_reimport(fixture):
    wechat(fixture, {'state': 'running', 'updated_at': OLD, 'poll_seconds': 60})
    sync(fixture, -7, success=RECENT)
    issue = health(fixture)['issues'][0]
    assert issue['platform'] == 'wechat'
    assert issue['category'] == 'stale'
    assert issue['last_success_at'] == OLD


@pytest.mark.parametrize('payload,category', [
    ({'state': 'paused', 'error': 'keys_unavailable', 'updated_at': RECENT}, 'keys_unavailable'),
    ({'state': 'paused', 'error': 'schema_mismatch', 'updated_at': RECENT}, 'format_incompatible'),
    ({'state': 'paused', 'error': 'account_binding_changed', 'updated_at': RECENT}, 'paused'),
    ({'state': 'retrying', 'error': 'snapshot_incomplete', 'updated_at': RECENT}, 'other'),
    ({'state': 'running', 'updated_at': 'private-secret'}, 'other'),
])
def test_wechat_status_classification_and_no_private_fields(fixture, payload, category):
    wechat(fixture, payload | {'account': 'private-account', 'pid': 999})
    sync(fixture, -7, success=RECENT)
    result = health(fixture)
    assert result['issues'][0]['category'] == category
    assert result['issues'][0]['last_success_at'] is None
    text = json.dumps(result)
    assert all(value not in text for value in ('private-source', 'private-native', 'private-account',
                                               str(fixture[1].data_dir), 'private-secret'))


def test_fresh_zero_batch_wechat_heartbeat_clears_stale_and_allows_recurrence(fixture):
    source = wechat(fixture, {'state': 'running', 'updated_at': OLD})
    old_id = health(fixture)['issues'][0]['id']
    (source.archive_path.parent / 'status.json').write_text(json.dumps(
        {'state': 'running', 'updated_at': RECENT, 'last_batch': 0}), encoding='utf-8')
    assert health(fixture)['issues'] == []
    (source.archive_path.parent / 'status.json').write_text(json.dumps(
        {'state': 'running', 'updated_at': OLD}), encoding='utf-8')
    assert health(fixture)['issues'][0]['id'] == old_id


def test_wechat_reimport_covers_late_messages_even_after_recent_sync(fixture):
    from datetime import timedelta
    import sqlite3
    from zoneinfo import ZoneInfo
    from tests.test_wechat_collector import source_fixture
    from qq_digest.collector.wechat import bind_wechat_sources

    archive, config, client = fixture
    source = source_fixture(config.data_dir)
    config.wechat_sources = [source]
    bind_wechat_sources(archive, [source])
    now = datetime.now(timezone.utc)
    with sqlite3.connect(source.archive_path) as db:
        db.execute('UPDATE archive_messages SET create_time=?', (int((now-timedelta(days=12)).timestamp()),))
    status = config.data_dir / 'status.json'
    status.write_text(json.dumps({'state': 'running', 'updated_at': OLD}))
    archive.mark_sync(group_id=source.group_id, last_timestamp=now)
    group = next(row for row in client.get('/api/groups').json()['groups'] if row['group_id'] == source.group_id)
    window = group['wechat_source']
    today = now.astimezone(ZoneInfo(config.summary.timezone)).date()
    assert window['start'] == (today - timedelta(days=29)).isoformat()
    assert window['end'] == today.isoformat()
    assert window['state'] == 'stale'
    assert window['id'] == client.get('/api/source-health').json()['issues'][0]['source_id']
    payload = dict(group_ids=[source.group_id], start=window['start'], end=window['end'], refresh=False)
    for expected in (2, 0):
        response = client.post('/api/collect/batch', json=payload)
        assert response.status_code == 200
        assert response.json()['totals']['inserted'] == expected
        assert response.json()['results'][0]['wechat_source_state'] == 'stale'
        assert client.get('/api/source-health').json()['issues'][0]['category'] == 'stale'
    assert archive.count_messages(123) == 0
    status.write_text(json.dumps({'state': 'idle', 'updated_at': now.isoformat()}))
    assert client.get('/api/source-health').json()['issues'] == []


def test_corrupt_status_is_isolated_and_source_file_not_written(fixture):
    source = wechat(fixture)
    path = source.archive_path.parent / 'status.json'
    path.write_text('{private-secret', encoding='utf-8')
    before = path.read_bytes()
    assert health(fixture)['issues'][0]['category'] == 'other'
    assert path.read_bytes() == before


def test_multiple_groups_on_one_wechat_archive_share_one_alert(fixture):
    source = wechat(fixture, {'state': 'paused', 'updated_at': RECENT})
    fixture[1].wechat_sources.append(source.model_copy(update={'group_id': -8, 'source_key': 'other-private'}))
    fixture[0].upsert_groups([GroupConfig(group_id=-8, name='second synthetic')])
    assert len(health(fixture)['issues']) == 1



def test_global_warning_ui_deduplicates_refresh_and_recovers(fixture):
    import subprocess
    import shutil
    _, _, client = fixture
    page = client.get('/groups').text
    harness = r'''
const vm=require('node:vm'),assert=require('node:assert/strict'),fs=require('node:fs');
const html=fs.readFileSync(0,'utf8');
const match=html.match(/<script id="source-health-script">([\s\S]*?)<\/script>/);
assert.ok(match,'global health reminder must be present on logged-in pages');
const store=new Map();
function createPage({frame=false,focused=true,storage=true}={}){
  const elements=new Map(),events={},timers=[];
  function node(tag='div') { return {tagName:tag.toUpperCase(),hidden:false,children:[],open:false,textContent:'',
    addEventListener(name,fn){this[name]=fn;}, appendChild(x){this.children.push(x);return x;},
    replaceChildren(...items){this.children=items;},setAttribute(){},getClientRects(){return this.hidden?[]:[{}];},
    showModal(){this.open=true;this.shows=(this.shows||0)+1;},close(){this.open=false;},focus(){}}; }
  for(const m of html.matchAll(/<([\w-]+)[^>]*\bid="(source-health-[^"]+)"[^>]*>/g))elements.set(m[2],node(m[1]));
  const doc={hidden:false,visibilityState:'visible',hasFocus:()=>focused,
    getElementById:id=>elements.get(id),createElement:node,
    querySelectorAll:()=>[...elements.values()].filter(n=>n.open),
    addEventListener:(key,fn)=>events[key]=fn};
  const context={document:doc,console,Date,Promise,JSON,Set,Map,AbortController,
    localStorage:{getItem(key){if(!storage)throw Error('disabled');return store.get(key)||null;},
      setItem(key,val){if(!storage)throw Error('disabled');store.set(key,val);}},
    navigator:{locks:{request:async(key,opts,fn)=>fn({})}},
    setInterval:(fn,delay)=>{timers.push(delay);return 1;},clearInterval(){},
    setTimeout:()=>1,clearTimeout(){},
    addEventListener:(key,fn)=>events[key]=fn,
    getComputedStyle:()=>({visibility:'visible',display:'block'}),
    fetch:async()=>({status:context.status||200,ok:!context.status||context.status===200,
      json:async()=>({issues:context.issues||[],sources:context.sources||[]})})};
  context.window=context;context.top=frame?{document:{hasFocus:()=>true}}:context;
  context.parent=context.top;context.frameElement=frame?{}:null;
  vm.createContext(context);vm.runInContext(match[1],context);
  async function refresh(issues,status=200,sources=[]){context.issues=issues;context.status=status;context.sources=sources;
    await context.qqSourceHealth.refresh();for(let i=0;i<8;i++)await Promise.resolve();}
  return {context,elements,events,timers,refresh};
}
(async()=>{
 const issue={id:'qq:keys_unavailable',source_id:'qq',platform:'qq',label:'QQ',
   category:'keys_unavailable',title:'<img src=x onerror=alert(1)>',advice:'check source',
   last_success_at:null,action_url:'/groups'};
 const p=createPage();await p.refresh([]);await p.refresh([issue]);
 assert.equal(p.elements.get('source-health-banner').hidden,false);
 const dialog=p.elements.get('source-health-dialog');assert.equal(dialog.shows,1);
 assert.equal(p.elements.get('source-health-banner').children.some(n=>n.tagName==='IMG'),false);
 dialog.close();await p.refresh([issue]);assert.equal(dialog.shows,1);
 const reload=createPage();await reload.refresh([issue]);
 assert.equal(reload.elements.get('source-health-dialog').shows,undefined,'refresh must retain dedup');
 assert.equal(reload.elements.get('source-health-banner').hidden,false,'closing leaves banner');
 await reload.refresh([]);assert.equal(reload.elements.get('source-health-banner').hidden,true);
 await reload.refresh([issue]);assert.equal(reload.elements.get('source-health-dialog').shows,1,'recurrence alerts');
 await reload.refresh([],401);assert.equal(reload.elements.get('source-health-dialog').open,false);
 assert.equal(reload.elements.get('source-health-banner').hidden,true,'expired login suppresses reminders');
 store.clear();const hidden=createPage({focused:false});await hidden.refresh([issue]);
 assert.equal(hidden.elements.get('source-health-dialog').shows,undefined,'background tab stays quiet');
 assert.equal(hidden.elements.get('source-health-banner').hidden,false);
 const iframe=createPage({frame:true,focused:true});await iframe.refresh([issue]);
 assert.equal(iframe.elements.get('source-health-dialog').shows,1,'focused desktop iframe can alert');
 const iframe2=createPage({frame:true,focused:true});await iframe2.refresh([issue]);
 assert.equal(iframe2.elements.get('source-health-dialog').shows,undefined,'iframe shares dedup');
 assert.ok(p.timers.includes(60000),'poll interval is 60s');
 store.clear();const blocked=createPage({storage:false});await blocked.refresh([issue]);
 assert.equal(blocked.elements.get('source-health-banner').hidden,false,'storage denial cannot break banner');
 store.clear();const unknown=createPage();await unknown.refresh([issue]);
 unknown.elements.get('source-health-dialog').close();
 await unknown.refresh([],200,[{id:'qq',label:'QQ',state:'unknown'}]);
 assert.equal(unknown.elements.get('source-health-banner').hidden,false,'unknown must not erase known alert');
 assert.ok(JSON.parse([...store.values()][0]).includes(issue.id),'unknown must retain active category dedup');
 const unknownReload=createPage();await unknownReload.refresh([],200,[{id:'qq',label:'QQ',state:'unknown'}]);
 assert.equal(unknownReload.elements.get('source-health-banner').hidden,false,'unknown remains visible across reload');
 await unknownReload.refresh([issue]);
 assert.equal(unknownReload.elements.get('source-health-dialog').shows,undefined,'missing heartbeat is not recovery');
 console.log('UI reminder lifecycle passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    result = subprocess.run([shutil.which('node'), '-e', harness], input=page,
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert 'UI reminder lifecycle passed' in result.stdout
    assert 'source-health-dialog' not in client.get('/login').text

def test_cached_qq_job_success_cannot_clear_old_global_refresh_failure(fixture):
    job(fixture, '数据库刷新失败: 未能提取任何数据库密钥', at=OLD)
    sync(fixture, success=RECENT)
    job(fixture, status='success', at=RECENT, outcomes={123: 'success'})
    assert health(fixture)['issues'][0]['category'] == 'keys_unavailable'


def test_actual_refresh_success_signal_clears_old_global_refresh_failure(fixture):
    job(fixture, '数据库刷新失败: 未能提取任何数据库密钥', at=OLD)
    output = Path(fixture[1].ntqq.db_dir)
    output.mkdir()
    (output / 'source-refresh.json').write_text(json.dumps({
        'version': 1, 'started_at': RECENT, 'refreshed_at': RECENT}), encoding='utf-8')
    assert health(fixture)['issues'] == []


def test_refresh_success_before_failure_cannot_clear_new_failure(fixture):
    output = Path(fixture[1].ntqq.db_dir)
    output.mkdir()
    (output / 'source-refresh.json').write_text(json.dumps({
        'version': 1, 'started_at': OLD, 'refreshed_at': OLD}), encoding='utf-8')
    job(fixture, '数据库刷新失败: keys_unavailable', at=RECENT)
    assert health(fixture)['issues'][0]['category'] == 'keys_unavailable'
    assert health(fixture)['issues'][0]['last_success_at'] == OLD


def test_missing_wechat_heartbeat_is_unknown_not_verified_recovery(fixture):
    source = wechat(fixture, {'state': 'paused', 'updated_at': RECENT})
    assert health(fixture)['issues'][0]['category'] == 'paused'
    (source.archive_path.parent / 'status.json').unlink()
    sync(fixture, -7, success=RECENT)
    source_state = next(item for item in health(fixture)['sources'] if item['platform'] == 'wechat')
    assert source_state['state'] == 'unknown'

def test_actual_failure_receipt_survives_manual_failure_then_cache_import(fixture):
    output=Path(fixture[1].ntqq.db_dir);output.mkdir()
    (output/'source-refresh.json').write_text(json.dumps({'version':2,'state':'failed','started_at':RECENT,'checked_at':RECENT,'refreshed_at':OLD,'error_code':'keys_unavailable'}),encoding='utf-8')
    sync(fixture,status='manual_collect_failed',error='数据库刷新失败：keys_unavailable')
    assert health(fixture)['issues']
    sync(fixture,status='active',error='',success=RECENT)
    job(fixture,status='success',at=RECENT,outcomes={123:'success'})
    assert health(fixture)['issues'][0]['category']=='keys_unavailable'


def test_actual_success_not_overruled_by_late_finishing_old_daily(fixture):
    output=Path(fixture[1].ntqq.db_dir);output.mkdir()
    (output/'source-refresh.json').write_text(json.dumps({'version':2,'state':'ok','started_at':RECENT,'checked_at':RECENT,'refreshed_at':RECENT,'error_code':None}),encoding='utf-8')
    jid=job(fixture,'数据库刷新失败: keys_unavailable',status='partial_success',kind='daily_digest',at=OLD)
    with fixture[0].transaction():fixture[0].connection.execute('UPDATE jobs SET finished_at=? WHERE job_id=?',(NOW.isoformat(),jid))
    assert health(fixture)['issues']==[]

def test_new_failure_does_not_revive_previously_recovered_error(fixture):
    output=Path(fixture[1].ntqq.db_dir);output.mkdir()
    (output/'source-refresh.json').write_text(json.dumps({'version':2,'state':'failed','started_at':RECENT,'checked_at':RECENT,'refreshed_at':'2026-12-01T09:00:00+00:00','error_code':'other'}),encoding='utf-8')
    job(fixture,'数据库刷新失败: keys_unavailable',at=OLD)
    issues=health(fixture)['issues']
    assert [item['category'] for item in issues]==['other']
    assert issues[0]['last_success_at']=='2026-12-01T09:00:00+00:00'

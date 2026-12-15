"""Retired features stay unavailable when old archives contain enabled flags."""
import json

import pytest

from qq_digest.features import FeatureService
from tests.test_web import web_client


RETIRED = {'tasks', 'topics', 'archive_qa', 'report_qa', 'reminders'}


def test_legacy_flags_are_not_exposed_or_editable(web_client):
    archive = web_client[0].app.state.archive
    connection = archive.connection
    connection.execute("UPDATE feature_settings SET payload=? WHERE singleton=1",
                       (json.dumps(dict.fromkeys(RETIRED, True)),))
    connection.commit()
    features = FeatureService(archive)
    state = features.snapshot()
    assert not RETIRED & state['values'].keys()
    assert not RETIRED & {item['key'] for item in state['catalog']}
    for key in RETIRED:
        with pytest.raises(ValueError):
            features.update({key: True}, state['revision'])


@pytest.mark.parametrize('logged_in', [False, True])
@pytest.mark.parametrize('method,path', [
    ('get', '/tasks'), ('get', '/topics'), ('get', '/api/tasks'),
    ('get', '/api/tasks/suggestions'), ('post', '/api/tasks/from-message'),
    ('patch', '/api/tasks/1'), ('post', '/api/tasks/suggestions/old/decision'),
    ('get', '/api/topics'), ('post', '/api/topics/refresh'),
    ('get', '/api/topics/1'), ('patch', '/api/topics/1'),
    ('get', '/api/topic-discussions'),
    ('get', '/archive-qa'), ('post', '/api/archive-qa/preview'),
    ('post', '/api/archive-qa/ask'), ('get', '/api/archive-qa/sources/ticket/s1'),
    ('post', '/api/reports/daily/1/ask'), ('post', '/api/reports/range/1/ask'),
    ('get', '/reminders'), ('get', '/api/reminders'), ('get', '/api/reminder-rules'),
    ('post', '/api/reminder-rules/preview'), ('post', '/api/reminder-rules'),
    ('get', '/api/reminders/capabilities'),
])
def test_retired_routes_are_absent_even_with_legacy_flags(web_client, logged_in, method, path):
    client = web_client[0]
    connection = client.app.state.archive.connection
    connection.execute("UPDATE feature_settings SET payload=? WHERE singleton=1",
                       (json.dumps(dict.fromkeys(RETIRED, True)),))
    connection.commit()
    if logged_in:
        client.post('/login', data={'password': 'password123'})
    assert getattr(client, method)(path, follow_redirects=False).status_code == 404


def test_old_rule_survives_settings_save_without_restoring_features(web_client):
    client = web_client[0]
    db = client.app.state.archive.connection
    db.execute("INSERT INTO reminder_rules(values_json,failure_baseline) VALUES('{}','2026-12-01')")
    db.execute("UPDATE feature_settings SET payload=?", (json.dumps(dict.fromkeys(RETIRED, True)),))
    db.commit()
    client.post('/login', data={'password': 'password123'})
    state = client.get('/api/features').json()
    for key in RETIRED:
        assert client.put('/api/features', json={
            'values': {key: True}, 'expected_revision': state['revision'],
        }).status_code == 422
    updated = client.put('/api/features', json={
        'values': {'review': True}, 'expected_revision': state['revision'],
    }).json()
    assert not RETIRED.intersection(updated['values'])
    assert updated['values']['auto_daily'] and updated['values']['auto_collection']
    for path in ('/reports', '/settings', '/search', '/groups', '/desktop-workspace'):
        page = client.get(path)
        assert page.status_code == 200
        for retired in ('/reminders', '/archive-qa', 'report-qa-', '询问这份摘要', '提醒规则'):
            assert retired not in page.text
    assert db.execute('SELECT count(*) FROM reminder_rules WHERE deleted=0').fetchone()[0] == 1

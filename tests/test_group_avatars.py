from io import BytesIO

import httpx
import pytest
from PIL import Image

from qq_digest import group_avatars as avatars
from qq_digest.models import GroupConfig
from tests.test_summary_reading import reading_client, login


def sample():
    stream = BytesIO()
    Image.new('RGB', (100, 100), '#5848ca').save(stream, 'JPEG')
    return stream.getvalue()


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(avatars.runtime_paths, 'cache_root', lambda: tmp_path / 'cache')


def test_only_explicit_refresh_contacts_tencent(reading_client, cache, monkeypatch):
    client, archive, config = reading_client
    archive.upsert_groups([GroupConfig(group_id=-12, name='微信测试')])
    endpoint = '/api/groups/avatars/refresh'
    avatar = '/api/groups/11/avatar'
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(200, headers={'Content-Type':'image/jpeg'}, content=sample())

    original = httpx.Client
    monkeypatch.setattr(avatars.httpx, 'Client', lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    consent = {'send_group_ids_to_qq':True}
    assert client.get(avatar).status_code == 401
    assert client.post(endpoint, json=consent).status_code == 401
    login(client)
    assert client.post(endpoint, json={}).status_code == 422
    assert client.get(avatar).status_code == 204
    assert client.get('/api/groups/-12/avatar').status_code == 404
    assert client.get('/api/groups/999/avatar').status_code == 404
    assert not calls
    assert client.post(endpoint, json=consent).json() == {'updated':2, 'total':2}
    assert sorted(calls) == [f'https://p.qlogo.cn/gh/{gid}/{gid}/100' for gid in (11,22)]
    response = client.get(avatar)
    assert response.headers['content-type'] == 'image/png'
    assert Image.open(BytesIO(response.content)).size == (100,100)
    assert len(calls) == 2
    config.ntqq.qq_number = 222
    assert client.get(avatar).status_code == 204


@pytest.mark.parametrize('code,content', [(302,b''),(200,b'not an image'),(200,b'x'*(512*1024+1))], ids=['redirect','malformed','oversized'])
def test_invalid_or_redirected_images_keep_last_avatar(reading_client, cache, code, content):
    _, _, config = reading_client
    path = avatars._path(config, 11)
    path.parent.mkdir(parents=True)
    Image.new('RGB', (80,80), '#13968c').save(path)
    previous = path.read_bytes()
    calls = []

    def respond(request):
        calls.append(request.url)
        return httpx.Response(code, headers={'Content-Type':'image/png', 'Location':'https://invalid.example'},
                              content=content)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert not avatars._update(client, config, 11)
    assert len(calls)==1 and previous == avatars.cached_avatar(config,11)

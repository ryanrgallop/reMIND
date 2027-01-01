"""selfhost: links handed to a phone on a non-loopback host point at that host."""

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.testclient import TestClient

from utils.other.local_storage_phone_links import LocalStoragePhoneLinksMiddleware, install_phone_links

BASE = 'http://127.0.0.1:28000/_local/storage'
PHONE = 'omi.example.com:28000'


def _app() -> FastAPI:
    app = FastAPI()

    @app.get('/urls')
    def urls():
        return {'signed_url': f'{BASE}/audio-derived/u/c/a.mp3', 'logos': [f'{BASE}/plugins-logos/x.png'], 'n': 1}

    @app.get('/text')
    def text():
        return PlainTextResponse(f'{BASE}/a')

    @app.get('/stream')
    def stream():
        return StreamingResponse(iter([f'data: {BASE}/a\n\n']), media_type='text/event-stream')

    app.add_middleware(LocalStoragePhoneLinksMiddleware, internal_base=BASE, phone_hosts=frozenset({PHONE}))
    return app


def test_phone_host_gets_links_on_its_own_host():
    client = TestClient(_app(), base_url=f'http://{PHONE}')
    response = client.get('/urls')
    assert response.status_code == 200
    body = response.json()
    assert body['signed_url'] == f'http://{PHONE}/_local/storage/audio-derived/u/c/a.mp3'
    assert body['logos'] == [f'http://{PHONE}/_local/storage/plugins-logos/x.png']
    assert int(response.headers['content-length']) == len(response.content)


def test_loopback_host_keeps_internal_base():
    client = TestClient(_app(), base_url='http://127.0.0.1:28000')
    assert client.get('/urls').json()['signed_url'] == f'{BASE}/audio-derived/u/c/a.mp3'


def test_unlisted_host_is_not_reflected():
    client = TestClient(_app(), base_url='http://evil.example:28000')
    assert client.get('/urls').json()['signed_url'].startswith(BASE)


def test_non_json_and_streams_pass_through():
    client = TestClient(_app(), base_url=f'http://{PHONE}')
    assert client.get('/text').text == f'{BASE}/a'
    assert BASE in client.get('/stream').text


def test_install_is_opt_in(monkeypatch):
    monkeypatch.delenv('OMI_LOCAL_STORAGE_PHONE_HOSTS', raising=False)
    monkeypatch.setenv('OMI_LOCAL_STORAGE_BASE_URL', BASE)
    assert install_phone_links(FastAPI()) is False
    monkeypatch.setenv('OMI_LOCAL_STORAGE_PHONE_HOSTS', f' {PHONE.upper()} ,')
    app = FastAPI()
    assert install_phone_links(app) is True
    assert any(m.cls is LocalStoragePhoneLinksMiddleware for m in app.user_middleware)

"""selfhost: OMI_MAPS_BASE_URL sends Maps geocoding and static-map renders to a local service.

Unset, every URL and key is upstream's. Set, all four call sites (sync and async geocode, city geocode, static
map) use the local base, and the real GOOGLE_MAPS_API_KEY is never sent there.
"""

import asyncio

from utils import static_map
from utils.conversations import location

LOCAL = 'http://127.0.0.1:19100'
GOOGLE_REPLY = {
    'status': 'OK',
    'results': [
        {
            'place_id': 'osm:n1',
            'formatted_address': '411 Broadway, San Diego, CA 92101, USA',
            'types': ['street_address'],
            'address_components': [
                {'long_name': 'San Diego', 'types': ['locality', 'political']},
                {'long_name': 'California', 'types': ['administrative_area_level_1', 'political']},
                {'long_name': 'United States', 'types': ['country', 'political']},
            ],
        }
    ],
}


class _Reply:
    status_code = 200
    headers = {}

    def json(self):
        return GOOGLE_REPLY


class _Client:
    def __init__(self, calls):
        self.calls = calls

    async def get(self, url, params=None):
        self.calls.append((url, params))
        return _Reply()


def _no_cache(monkeypatch):
    monkeypatch.setattr(location.r, 'get', lambda *a, **k: None)
    monkeypatch.setattr(location.r, 'set', lambda *a, **k: None)


def test_sync_geocode_uses_local_base_without_the_real_key(monkeypatch):
    monkeypatch.setenv('OMI_MAPS_BASE_URL', LOCAL + '/')
    monkeypatch.setenv('GOOGLE_MAPS_API_KEY', 'real-google-key')
    _no_cache(monkeypatch)
    calls = []
    monkeypatch.setattr(location.httpx, 'get', lambda url, **k: calls.append(url) or _Reply())
    geo = location.get_google_maps_location(32.7157, -117.1611)
    assert calls and calls[0].startswith(LOCAL + '/maps/api/geocode/json?latlng=32.7157,-117.1611&key=local')
    assert 'real-google-key' not in calls[0]
    assert geo.address == '411 Broadway, San Diego, CA 92101, USA' and geo.google_place_id == 'osm:n1'


def test_async_geocode_and_city_use_local_base(monkeypatch):
    monkeypatch.setenv('OMI_MAPS_BASE_URL', LOCAL)
    monkeypatch.delenv('GOOGLE_MAPS_API_KEY', raising=False)
    _no_cache(monkeypatch)
    monkeypatch.setattr(location, 'run_blocking', lambda _ex, fn, *a, **k: asyncio.sleep(0, fn(*a, **k)))
    calls = []
    monkeypatch.setattr(location, 'get_maps_client', lambda: _Client(calls))
    geo = asyncio.run(location.async_get_google_maps_location(32.7157, -117.1611))
    city = asyncio.run(location.async_get_google_maps_city(32.7157, -117.1611))
    assert geo.address.startswith('411 Broadway')
    assert city == 'San Diego, California, United States'
    assert [u for u, _ in calls] == [LOCAL + '/maps/api/geocode/json'] * 2
    assert all(p['key'] == 'local' for _, p in calls)


def test_static_map_url_uses_local_base(monkeypatch):
    monkeypatch.setenv('OMI_MAPS_BASE_URL', LOCAL)
    monkeypatch.setenv('GOOGLE_MAPS_API_KEY', 'real-google-key')
    calls = []

    class Client:
        async def get(self, url):
            calls.append(url)
            raise RuntimeError('stop after the URL')

    monkeypatch.setattr(static_map, 'get_maps_client', lambda: Client())
    assert asyncio.run(static_map._render_from_provider([(32.7157, -117.1611)], 400, 200, 'light')) is None
    assert calls[0].startswith(LOCAL + '/maps/api/staticmap?center=32.715700,-117.161100&zoom=15')
    assert calls[0].endswith('&key=local') and 'real-google-key' not in calls[0]


def test_unset_keeps_upstream_google_urls_and_key(monkeypatch):
    monkeypatch.delenv('OMI_MAPS_BASE_URL', raising=False)
    monkeypatch.setenv('GOOGLE_MAPS_API_KEY', 'real-google-key')
    _no_cache(monkeypatch)
    calls = []
    monkeypatch.setattr(location.httpx, 'get', lambda url, **k: calls.append(url) or _Reply())
    location.get_google_maps_location(32.7157, -117.1611)
    assert calls[0].startswith('https://maps.googleapis.com/maps/api/geocode/json?') and calls[0].endswith('key=real-google-key')
    url = static_map.build_static_map_url([(32.7157, -117.1611)], 400, 200, 'k', 'light')
    assert url.startswith('https://maps.googleapis.com/maps/api/staticmap?')


def test_unset_and_keyless_still_skips_egress(monkeypatch):
    monkeypatch.delenv('OMI_MAPS_BASE_URL', raising=False)
    monkeypatch.delenv('GOOGLE_MAPS_API_KEY', raising=False)
    _no_cache(monkeypatch)
    monkeypatch.setattr(location.httpx, 'get', lambda *a, **k: (_ for _ in ()).throw(AssertionError('egress')))
    assert location.get_google_maps_location(32.7157, -117.1611) is None

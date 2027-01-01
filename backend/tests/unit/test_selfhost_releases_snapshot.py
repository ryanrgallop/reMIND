"""selfhost: releases read from a local snapshot, never from GitHub."""

import json
from unittest.mock import patch

import pytest

from routers.firmware import FIRMWARE_TAG_PATTERN
from utils.github_releases import get_omi_github_releases

BASE = "http://127.0.0.1:28000/_local/storage"


def _snapshot(tmp_path):
    releases = [
        {
            "tag_name": "Omi_CV1_v3.0.24",
            "published_at": "2026-11-01T00:00:00Z",
            "body": "<!-- KEY_VALUE_START\nrelease_firmware_version:v3.0.24\nKEY_VALUE_END -->",
            "assets": [
                {
                    "name": "omi_cv1_ota.zip",
                    "browser_download_url": "https://github.com/BasedHardware/omi/releases/download/x/omi_cv1_ota.zip",
                    "selfhost_local_path": "selfhost-releases/Omi_CV1_v3.0.24/omi_cv1_ota.zip",
                },
                {"name": "notes.txt", "browser_download_url": "https://github.com/x/notes.txt"},
            ],
        },
        {"tag_name": "v1.0.19-macos", "assets": []},
    ]
    path = tmp_path / "releases.json"
    path.write_text(json.dumps(releases))
    return path


@pytest.mark.asyncio
async def test_snapshot_filters_and_rewrites_links_without_network(tmp_path, monkeypatch):
    monkeypatch.setenv("SELFHOST_GITHUB_RELEASES_FILE", str(_snapshot(tmp_path)))
    monkeypatch.setenv("OMI_LOCAL_STORAGE_BASE_URL", BASE + "/")
    with (
        patch("utils.github_releases.get_web_fetch_client", side_effect=AssertionError("network")),
        patch("utils.github_releases.get_generic_cache", side_effect=AssertionError("cache")),
    ):
        releases = await get_omi_github_releases("github_releases_omi", tag_filter=FIRMWARE_TAG_PATTERN)
    assert [r["tag_name"] for r in releases] == ["Omi_CV1_v3.0.24"]
    urls = [a["browser_download_url"] for a in releases[0]["assets"]]
    assert urls == [f"{BASE}/selfhost-releases/Omi_CV1_v3.0.24/omi_cv1_ota.zip", None]


@pytest.mark.asyncio
async def test_snapshot_without_storage_base_drops_links(tmp_path, monkeypatch):
    monkeypatch.setenv("SELFHOST_GITHUB_RELEASES_FILE", str(_snapshot(tmp_path)))
    monkeypatch.delenv("OMI_LOCAL_STORAGE_BASE_URL", raising=False)
    releases = await get_omi_github_releases("k", tag_filter=FIRMWARE_TAG_PATTERN)
    assert all(a["browser_download_url"] is None for a in releases[0]["assets"])


@pytest.mark.asyncio
async def test_missing_snapshot_is_empty_not_github(tmp_path, monkeypatch):
    monkeypatch.setenv("SELFHOST_GITHUB_RELEASES_FILE", str(tmp_path / "absent.json"))
    with patch("utils.github_releases.get_web_fetch_client", side_effect=AssertionError("network")):
        assert await get_omi_github_releases("k") == []

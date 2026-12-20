"""Fixtures shared by the DockMon tests."""
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.dockmon.const import (
    CONF_API_KEY,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
)

from pytest_homeassistant_custom_component.common import MockConfigEntry

URL = "https://dockmon.test"

HOSTS = [
    {
        "id": "h1",
        "name": "mini-server",
        "docker_version": "27.1.1",
        "os_version": "Debian 12",
    }
]

CONTAINERS = [
    {
        "id": "c1",
        "host_id": "h1",
        "name": "/nextcloud",
        "state": "running",
        "status": "Up 3 days",
        "image": "nextcloud:29",
        "cpu_percent": 3.14159,
        "memory_percent": 12.34,
        "memory_usage": 100 * 1024 * 1024,
    },
    {
        "id": "c2",
        "host_id": "h1",
        "name": "/jellyfin",
        "state": "exited",
        "status": "Exited (0) 2 hours ago",
        "image": "jellyfin/jellyfin:latest",
        "cpu_percent": 0,
        "memory_percent": 0,
        "memory_usage": 0,
    },
]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load `custom_components/` in every test."""
    yield


@pytest.fixture(autouse=True)
def skip_update_lookups(request):
    """Leave out the update platform's background requests unless a test is marked
    `update_lookups`, so the other tests only mock the endpoints they are about."""
    if request.node.get_closest_marker("update_lookups"):
        yield
        return
    with patch("custom_components.dockmon.update.UpdateTracker.async_refresh", AsyncMock()):
        yield


NO_UPDATES = {"total_updates": 0, "containers_with_updates": []}


def update_status(version: str, digest: str, latest_version: str | None = None, latest_digest: str | None = None) -> dict:
    """An /update-status answer; a latest version means DockMon has an update."""
    update_available = latest_version is not None or latest_digest is not None
    return {
        "status": "checked",
        "update_available": update_available,
        "current_image": "image:tag",
        "current_digest": digest,
        "current_version": version,
        "latest_image": "image:tag",
        "latest_digest": latest_digest if update_available else digest,
        "latest_version": latest_version if update_available else version,
        "floating_tag_mode": "exact",
        "last_checked_at": "2026-12-20T03:00:00Z",
        "auto_update_enabled": False,
        "update_policy": None,
        "validation_info": None,
        "is_compose_container": False,
        "skip_compose_enabled": True,
        "changelog_url": None,
        "changelog_source": None,
        "registry_page_url": None,
        "registry_page_source": None,
    }


ALL_CAPABILITIES = {
    "capabilities": ["hosts.view", "containers.view", "containers.operate"]
}


@pytest.fixture
def mock_api(aioclient_mock):
    """Mock a healthy DockMon API."""
    aioclient_mock.get(f"{URL}/api/hosts", json=HOSTS)
    aioclient_mock.get(f"{URL}/api/containers", json=CONTAINERS)
    aioclient_mock.get(f"{URL}/api/v2/auth/me", json=ALL_CAPABILITIES)
    return aioclient_mock


@pytest.fixture
def config_entry(hass) -> MockConfigEntry:
    """A config entry registered against hass."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title="DockMon (mini-server)",
        data={CONF_URL: URL, CONF_API_KEY: "s3cret", CONF_VERIFY_SSL: True},
        unique_id=f"dockmon_{URL}",
    )
    entry.add_to_hass(hass)
    return entry

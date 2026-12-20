"""Tests for the DockMon restart button."""
from datetime import timedelta

import pytest
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .conftest import CONTAINERS, HOSTS, URL

NEXTCLOUD = "dockmon_h1_nextcloud_restart"
JELLYFIN = "dockmon_h1_jellyfin_restart"


def _entity_id(hass, unique_id: str) -> str:
    return er.async_get(hass).async_get_entity_id(BUTTON_DOMAIN, "dockmon", unique_id)


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _press(hass, unique_id):
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: _entity_id(hass, unique_id)}, blocking=True
    )
    await hass.async_block_till_done()


async def test_every_container_gets_a_restart_button(hass, mock_api, config_entry):
    await _setup(hass, config_entry)

    state = hass.states.get(_entity_id(hass, NEXTCLOUD))
    assert state.attributes["device_class"] == "restart"
    assert state.attributes["friendly_name"] == "mini-server nextcloud Restart"
    assert _entity_id(hass, JELLYFIN) is not None


@pytest.mark.parametrize(("unique_id", "container_id"), [(NEXTCLOUD, "c1"), (JELLYFIN, "c2")])
async def test_pressing_restarts_the_container(hass, mock_api, config_entry, unique_id, container_id):
    """A stopped container is restarted too: Docker starts it."""
    await _setup(hass, config_entry)
    mock_api.post(f"{URL}/api/hosts/h1/containers/{container_id}/restart", json={})

    await _press(hass, unique_id)

    posted = [call for call in mock_api.mock_calls if call[0] == "POST"]
    assert len(posted) == 1
    assert posted[0][1].path == f"/api/hosts/h1/containers/{container_id}/restart"

    # The delayed second refresh must not leave a lingering timer behind.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()


async def test_a_failed_restart_is_reported(hass, mock_api, config_entry):
    await _setup(hass, config_entry)
    mock_api.post(f"{URL}/api/hosts/h1/containers/c1/restart", status=500)

    with pytest.raises(HomeAssistantError, match="restart"):
        await _press(hass, NEXTCLOUD)


async def test_a_vanished_container_is_not_restarted(hass, aioclient_mock, config_entry):
    aioclient_mock.get(f"{URL}/api/hosts", json=HOSTS)
    aioclient_mock.get(f"{URL}/api/containers", json=CONTAINERS)
    await _setup(hass, config_entry)

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/hosts", json=HOSTS)
    aioclient_mock.get(f"{URL}/api/containers", json=CONTAINERS[1:])
    await hass.data["dockmon"][config_entry.entry_id].async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(_entity_id(hass, NEXTCLOUD)).state == "unavailable"
    await _press(hass, NEXTCLOUD)
    assert [call for call in aioclient_mock.mock_calls if call[0] == "POST"] == []

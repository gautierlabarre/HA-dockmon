"""Tests for DockMon events and device triggers."""
import aiohttp
import pytest
from homeassistant.components import automation
from homeassistant.components.device_automation import DeviceAutomationType
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_get_device_automations,
    async_mock_service,
)

from custom_components.dockmon.const import DOMAIN, EVENT_DOCKMON
from custom_components.dockmon.coordinator import DockmonCoordinator
from custom_components.dockmon.events import (
    EVENT_KINDS,
    event_kind,
    find_container,
    missing_events_view_issue_id,
)

from .conftest import ALL_CAPABILITIES, CONTAINERS, HOSTS, NO_EVENTS, URL

EVENTS_URL = f"{URL}/api/events"


def _event(event_id, title, timestamp, container_id="c1", host_id="h1", container_name="nextcloud"):
    return {
        "id": event_id,
        "category": "container",
        "event_type": "state_change",
        "severity": "info",
        "host_id": host_id,
        "host_name": "mini-server",
        "container_id": container_id,
        "container_name": container_name,
        "title": title,
        "message": "",
        "old_state": "running",
        "new_state": "running",
        "timestamp": timestamp,
    }


def _page(events, has_more=False):
    return {"events": events, "total_count": len(events), "limit": 500, "offset": 0, "has_more": has_more}


def _start_dates(aioclient_mock):
    return [url.query["start_date"] for _method, url, _data, _headers in aioclient_mock.mock_calls if url.path == "/api/events"]


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Container Started: web", "started"),
        ("Container Restarted: web", "restarted"),
        ("Container Stopped: web", "stopped"),
        ("Container Died: web", "died"),
        ("Container Health Changed: web", "health_changed"),
        ("Update Available: web", "update_available"),
        ("Update Available: web (auto-update paused)", "update_available"),
        ("Host Disconnected: mini-server", None),
        ("", None),
    ],
)
def test_event_kind_comes_from_the_title(title, kind):
    assert event_kind({"title": title}) == kind


def test_event_without_a_title_has_no_kind():
    assert event_kind({"title": None}) is None


def test_container_is_found_by_its_short_id():
    assert find_container(_event(1, "t", "x", container_id="c1"), CONTAINERS)["id"] == "c1"


def test_container_is_found_by_a_composite_id_without_host_id():
    event = _event(1, "t", "x", container_id="h1:c2", host_id=None)
    assert find_container(event, CONTAINERS)["id"] == "c2"


def test_recreated_container_is_found_by_name():
    event = _event(1, "t", "x", container_id="0ld1d", container_name="nextcloud")
    assert find_container(event, CONTAINERS)["id"] == "c1"


def test_container_on_another_host_is_not_matched():
    assert find_container(_event(1, "t", "x", host_id="h2"), CONTAINERS) is None


async def test_first_fetch_starts_at_setup_time(hass, aioclient_mock):
    aioclient_mock.get(EVENTS_URL, json=_page([]))
    coordinator = DockmonCoordinator(hass, url=URL, api_key="s3cret")

    assert await coordinator.async_fetch_new_events() == []
    (start_date,) = _start_dates(aioclient_mock)
    assert start_date.endswith("Z")


async def test_new_events_come_oldest_first_and_only_once(hass, aioclient_mock):
    newer = _event(2, "Container Stopped: nextcloud", "2026-12-20T10:00:05.000000Z")
    older = _event(1, "Container Started: nextcloud", "2026-12-20T10:00:01.000000Z")
    aioclient_mock.get(EVENTS_URL, json=_page([newer, older]))
    coordinator = DockmonCoordinator(hass, url=URL, api_key="s3cret")

    assert [e["id"] for e in await coordinator.async_fetch_new_events()] == [1, 2]
    # DockMon's start_date is inclusive, so the newest event comes back again.
    aioclient_mock.clear_requests()
    aioclient_mock.get(EVENTS_URL, json=_page([newer]))
    assert await coordinator.async_fetch_new_events() == []
    assert _start_dates(aioclient_mock)[-1] == "2026-12-20T10:00:05.000000Z"


async def test_events_with_the_same_timestamp_are_not_lost(hass, aioclient_mock):
    first = _event(1, "Container Stopped: nextcloud", "2026-12-20T10:00:05.000000Z")
    second = _event(2, "Container Started: nextcloud", "2026-12-20T10:00:05.000000Z")
    aioclient_mock.get(EVENTS_URL, json=_page([first]))
    coordinator = DockmonCoordinator(hass, url=URL, api_key="s3cret")
    assert [e["id"] for e in await coordinator.async_fetch_new_events()] == [1]

    aioclient_mock.clear_requests()
    aioclient_mock.get(EVENTS_URL, json=_page([second, first]))
    assert [e["id"] for e in await coordinator.async_fetch_new_events()] == [2]


async def test_every_page_is_read(hass, aioclient_mock):
    first_page = [_event(i, "Container Started: nextcloud", f"2026-12-20T10:00:{i:02d}.000000Z") for i in (1, 2)]
    second_page = [_event(3, "Container Died: nextcloud", "2026-12-20T10:00:03.000000Z")]
    aioclient_mock.get(EVENTS_URL, params={"offset": 0}, json=_page(first_page, has_more=True))
    aioclient_mock.get(EVENTS_URL, params={"offset": 500}, json=_page(second_page))
    coordinator = DockmonCoordinator(hass, url=URL, api_key="s3cret")

    assert [e["id"] for e in await coordinator.async_fetch_new_events()] == [1, 2, 3]


async def test_a_key_without_events_view_turns_events_off(hass, aioclient_mock, caplog):
    aioclient_mock.get(EVENTS_URL, status=403)
    coordinator = DockmonCoordinator(hass, url=URL, api_key="s3cret")

    assert await coordinator.async_fetch_new_events() == []
    assert "events.view" in caplog.text
    assert await coordinator.async_fetch_new_events() == []
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize("failure", [{"status": 500}, {"exc": aiohttp.ClientError()}, {"exc": TimeoutError()}])
async def test_a_failed_fetch_is_retried_from_the_same_point(hass, aioclient_mock, failure):
    aioclient_mock.get(EVENTS_URL, **failure)
    coordinator = DockmonCoordinator(hass, url=URL, api_key="s3cret")
    assert await coordinator.async_fetch_new_events() == []

    aioclient_mock.clear_requests()
    aioclient_mock.get(EVENTS_URL, json=_page([]))
    await coordinator.async_fetch_new_events()
    assert len(set(_start_dates(aioclient_mock))) == 1


@pytest.fixture
def api_with_a_restart(aioclient_mock):
    aioclient_mock.get(f"{URL}/api/hosts", json=HOSTS)
    aioclient_mock.get(f"{URL}/api/containers", json=CONTAINERS)
    aioclient_mock.get(f"{URL}/api/v2/auth/me", json=ALL_CAPABILITIES)
    restart = _event(7, "Container Restarted: nextcloud", "2026-12-20T10:00:05.000000Z")
    aioclient_mock.get(EVENTS_URL, json=_page([restart]))
    return aioclient_mock


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _device(hass, entry, identifier):
    return dr.async_get(hass).async_get_device_by_identifier((DOMAIN, identifier), entry.entry_id)


async def test_a_poll_fires_dockmon_events_for_the_container_device(hass, api_with_a_restart, config_entry):
    fired = async_capture_events(hass, EVENT_DOCKMON)
    await _setup(hass, config_entry)
    # Setup itself fires nothing: events start after the first poll.
    assert fired == []

    await hass.data[DOMAIN][config_entry.entry_id].async_refresh()
    await hass.async_block_till_done()

    (event,) = fired
    assert event.data["kind"] == "restarted"
    assert event.data["device_id"] == _device(hass, config_entry, "h1_nextcloud").id
    assert event.data["config_entry_id"] == config_entry.entry_id
    assert event.data["event_id"] == 7
    assert event.data["container_name"] == "nextcloud"
    assert event.data["title"] == "Container Restarted: nextcloud"


async def test_container_devices_offer_every_trigger(hass, mock_api, config_entry):
    await _setup(hass, config_entry)
    device = _device(hass, config_entry, "h1_nextcloud")

    triggers = await async_get_device_automations(hass, DeviceAutomationType.TRIGGER, device.id)
    dockmon_types = {t["type"] for t in triggers if t["domain"] == DOMAIN}
    assert dockmon_types == set(EVENT_KINDS)


async def test_host_devices_offer_no_triggers(hass, mock_api, config_entry):
    await _setup(hass, config_entry)
    device = _device(hass, config_entry, "h1")

    triggers = await async_get_device_automations(hass, DeviceAutomationType.TRIGGER, device.id)
    assert [t for t in triggers if t["domain"] == DOMAIN] == []


async def test_device_trigger_fires_only_for_its_kind_and_device(hass, mock_api, config_entry):
    await _setup(hass, config_entry)
    nextcloud = _device(hass, config_entry, "h1_nextcloud")
    jellyfin = _device(hass, config_entry, "h1_jellyfin")
    calls = async_mock_service(hass, "test", "automation")
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "trigger": {
                    "platform": "device",
                    "domain": DOMAIN,
                    "device_id": nextcloud.id,
                    "type": "restarted",
                },
                "action": {"service": "test.automation"},
            }
        },
    )

    hass.bus.async_fire(EVENT_DOCKMON, {"device_id": nextcloud.id, "kind": "stopped"})
    hass.bus.async_fire(EVENT_DOCKMON, {"device_id": jellyfin.id, "kind": "restarted"})
    await hass.async_block_till_done()
    assert calls == []

    hass.bus.async_fire(EVENT_DOCKMON, {"device_id": nextcloud.id, "kind": "restarted"})
    await hass.async_block_till_done()
    assert len(calls) == 1


def _mock_inventory(aioclient_mock, events_status=200):
    aioclient_mock.get(f"{URL}/api/hosts", json=HOSTS)
    aioclient_mock.get(f"{URL}/api/containers", json=CONTAINERS)
    aioclient_mock.get(f"{URL}/api/v2/auth/me", json=ALL_CAPABILITIES)
    if events_status == 200:
        aioclient_mock.get(EVENTS_URL, json=NO_EVENTS)
    else:
        aioclient_mock.get(EVENTS_URL, status=events_status)


async def _poll(hass, entry):
    await hass.data[DOMAIN][entry.entry_id].async_refresh()
    await hass.async_block_till_done()


async def test_missing_events_view_raises_a_repair_issue(hass, aioclient_mock, config_entry):
    _mock_inventory(aioclient_mock, events_status=403)
    await _setup(hass, config_entry)
    await _poll(hass, config_entry)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, missing_events_view_issue_id(config_entry))
    assert issue is not None
    assert issue.translation_placeholders["capability"] == "events.view"


async def test_reload_clears_the_issue_once_events_work(hass, aioclient_mock, config_entry):
    _mock_inventory(aioclient_mock, events_status=403)
    await _setup(hass, config_entry)
    await _poll(hass, config_entry)

    aioclient_mock.clear_requests()
    _mock_inventory(aioclient_mock)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    await _poll(hass, config_entry)

    assert ir.async_get(hass).async_get_issue(DOMAIN, missing_events_view_issue_id(config_entry)) is None

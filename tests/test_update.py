"""Tests for the DockMon update entities."""
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.update import DOMAIN as UPDATE_DOMAIN, SERVICE_INSTALL, UpdateEntityFeature
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.dockmon.const import (
    CONF_INSTALL_WARNED_UPDATES,
    DOMAIN,
    SERVICE_INSTALL_UPDATE,
    UPDATE_LOOKUPS_PER_POLL,
    UPDATE_STATUS_MAX_AGE,
)
from custom_components.dockmon.update import (
    TrackedStatus,
    UpdateTracker,
    log_hidden_install,
    lookups_due,
    versions,
)

from .conftest import ALL_CAPABILITIES, CONTAINERS, HOSTS, URL, update_status

pytestmark = pytest.mark.update_lookups

NEXTCLOUD = "dockmon_h1_nextcloud_update"
JELLYFIN = "dockmon_h1_jellyfin_update"
EXECUTE_C1 = f"{URL}/api/hosts/h1/containers/c1/execute-update"


def _container(container_id, name, host_id="h1"):
    return {"id": container_id, "host_id": host_id, "name": name}


def _tracked(container_id, flagged=False, fetched_at=0.0):
    return TrackedStatus(container_id=container_id, flagged=flagged, fetched_at=fetched_at, payload={})


# lookups_due -----------------------------------------------------------------


def test_unknown_containers_are_looked_up():
    containers = {"h1_web": _container("aaaaaaaaaaaa", "web")}
    assert lookups_due(containers, {}, set(), now=100.0) == ["h1_web"]


def test_a_container_without_update_is_not_looked_up_again():
    containers = {"h1_web": _container("aaaaaaaaaaaa", "web")}
    statuses = {"h1_web": _tracked("aaaaaaaaaaaa")}
    assert lookups_due(containers, statuses, set(), now=UPDATE_STATUS_MAX_AGE * 10) == []


def test_a_recreated_container_is_looked_up_again():
    containers = {"h1_web": _container("bbbbbbbbbbbb", "web")}
    statuses = {"h1_web": _tracked("aaaaaaaaaaaa")}
    assert lookups_due(containers, statuses, set(), now=100.0) == ["h1_web"]


def test_a_change_in_the_summary_is_looked_up_again():
    containers = {"h1_web": _container("aaaaaaaaaaaa", "web")}
    statuses = {"h1_web": _tracked("aaaaaaaaaaaa", flagged=False)}
    assert lookups_due(containers, statuses, {"h1:aaaaaaaaaaaa"}, now=100.0) == ["h1_web"]


def test_a_flagged_container_is_looked_up_again_after_a_while():
    containers = {"h1_web": _container("aaaaaaaaaaaa", "web")}
    statuses = {"h1_web": _tracked("aaaaaaaaaaaa", flagged=True, fetched_at=0.0)}
    flagged = {"h1:aaaaaaaaaaaa"}
    assert lookups_due(containers, statuses, flagged, now=UPDATE_STATUS_MAX_AGE - 1) == []
    assert lookups_due(containers, statuses, flagged, now=UPDATE_STATUS_MAX_AGE + 1) == ["h1_web"]


def test_changes_come_before_unknown_and_stale_containers():
    containers = {
        "h1_stale": _container("cccccccccccc", "stale"),
        "h1_new": _container("dddddddddddd", "new"),
        "h1_recreated": _container("eeeeeeeeeeee", "recreated"),
    }
    statuses = {
        "h1_stale": _tracked("cccccccccccc", flagged=True, fetched_at=0.0),
        "h1_recreated": _tracked("ffffffffffff"),
    }
    due = lookups_due(containers, statuses, {"h1:cccccccccccc"}, now=UPDATE_STATUS_MAX_AGE + 1)
    assert due == ["h1_recreated", "h1_new", "h1_stale"]


def test_the_summary_uses_the_short_id():
    containers = {"h1_web": _container("aaaaaaaaaaaa" + "0" * 52, "web")}
    statuses = {"h1_web": _tracked("aaaaaaaaaaaa" + "0" * 52, flagged=False)}
    assert lookups_due(containers, statuses, {"h1:aaaaaaaaaaaa"}, now=100.0) == ["h1_web"]


# versions --------------------------------------------------------------------


def test_versions_without_an_update_are_equal():
    assert versions(update_status("29.0.1", "aaaaaaaaaaaa")) == ("29.0.1", "29.0.1")


def test_versions_with_an_update():
    status = update_status("29.0.1", "aaaaaaaaaaaa", latest_version="29.0.2", latest_digest="bbbbbbbbbbbb")
    assert versions(status) == ("29.0.1", "29.0.2")


def test_a_rebuilt_tag_shows_the_digests():
    status = update_status("latest", "aaaaaaaaaaaa", latest_version="latest", latest_digest="bbbbbbbbbbbb")
    assert versions(status) == ("aaaaaaaaaaaa", "bbbbbbbbbbbb")


def test_an_image_without_versions_shows_the_digests():
    status = update_status(None, "aaaaaaaaaaaa", latest_digest="bbbbbbbbbbbb")
    status["latest_version"] = None
    assert versions(status) == ("aaaaaaaaaaaa", "bbbbbbbbbbbb")


# UpdateTracker ---------------------------------------------------------------


async def test_the_tracker_limits_lookups_per_refresh():
    containers = {f"h1_c{i}": _container(f"{i:012d}", f"c{i}") for i in range(UPDATE_LOOKUPS_PER_POLL + 5)}
    coordinator = SimpleNamespace(
        data={"containers_by_key": containers},
        async_fetch_updates_summary=AsyncMock(return_value=set()),
        async_fetch_update_status=AsyncMock(return_value=update_status("1.0", "aaaaaaaaaaaa")),
    )
    tracker = UpdateTracker(coordinator, install_warned=False)

    await tracker.async_refresh()
    assert coordinator.async_fetch_update_status.await_count == UPDATE_LOOKUPS_PER_POLL
    await tracker.async_refresh()
    assert coordinator.async_fetch_update_status.await_count == UPDATE_LOOKUPS_PER_POLL + 5
    await tracker.async_refresh()
    assert coordinator.async_fetch_update_status.await_count == UPDATE_LOOKUPS_PER_POLL + 5


async def test_the_tracker_drops_removed_containers():
    containers = {"h1_web": _container("aaaaaaaaaaaa", "web")}
    coordinator = SimpleNamespace(
        data={"containers_by_key": containers},
        async_fetch_updates_summary=AsyncMock(return_value=set()),
        async_fetch_update_status=AsyncMock(return_value=update_status("1.0", "aaaaaaaaaaaa")),
    )
    tracker = UpdateTracker(coordinator, install_warned=False)
    await tracker.async_refresh()
    assert tracker.status("h1_web") is not None

    containers.clear()
    await tracker.async_refresh()
    assert tracker.status("h1_web") is None


# Entities --------------------------------------------------------------------


@pytest.fixture
def api_with_an_update(aioclient_mock):
    """nextcloud (c1) has an update, jellyfin (c2) has none."""
    aioclient_mock.get(f"{URL}/api/hosts", json=HOSTS)
    aioclient_mock.get(f"{URL}/api/containers", json=CONTAINERS)
    aioclient_mock.get(f"{URL}/api/v2/auth/me", json=ALL_CAPABILITIES)
    aioclient_mock.get(f"{URL}/api/updates/summary", json={"total_updates": 1, "containers_with_updates": ["h1:c1"]})
    nextcloud = update_status("29.0.1", "aaaaaaaaaaaa", latest_version="29.0.2", latest_digest="bbbbbbbbbbbb")
    nextcloud["changelog_url"] = "https://github.com/nextcloud/server/releases"
    aioclient_mock.get(f"{URL}/api/hosts/h1/containers/c1/update-status", json=nextcloud)
    aioclient_mock.get(f"{URL}/api/hosts/h1/containers/c2/update-status", json=update_status("10.9.0", "cccccccccccc"))
    return aioclient_mock


def _entity_id(hass, unique_id):
    return er.async_get(hass).async_get_entity_id(UPDATE_DOMAIN, DOMAIN, unique_id)


async def _setup(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _posts(aioclient_mock):
    return [(url, dict(url.query)) for method, url, _data, _headers in aioclient_mock.mock_calls if method == "POST"]


async def test_entities_show_the_update_status(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)

    nextcloud = hass.states.get(_entity_id(hass, NEXTCLOUD))
    assert nextcloud.state == "on"
    assert nextcloud.attributes["installed_version"] == "29.0.1"
    assert nextcloud.attributes["latest_version"] == "29.0.2"
    assert nextcloud.attributes["release_url"] == "https://github.com/nextcloud/server/releases"
    assert nextcloud.attributes["title"] == "nextcloud:29"
    assert nextcloud.attributes["in_progress"] is False

    jellyfin = hass.states.get(_entity_id(hass, JELLYFIN))
    assert jellyfin.state == "off"
    assert jellyfin.attributes["installed_version"] == "10.9.0"


async def test_install_updates_without_force(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)
    api_with_an_update.post(EXECUTE_C1, json={"status": "success", "message": "ok"})

    await hass.services.async_call(
        UPDATE_DOMAIN, SERVICE_INSTALL, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD)}, blocking=True
    )

    ((url, query),) = _posts(api_with_an_update)
    assert url.path == "/api/hosts/h1/containers/c1/execute-update"
    assert query == {"force": "false"}


async def test_install_update_action_can_force(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)
    api_with_an_update.post(EXECUTE_C1, json={"status": "success", "message": "ok"})

    await hass.services.async_call(
        DOMAIN, SERVICE_INSTALL_UPDATE, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD), "force": True}, blocking=True
    )

    ((_url, query),) = _posts(api_with_an_update)
    assert query == {"force": "true"}


async def test_install_update_action_does_not_force_by_default(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)
    api_with_an_update.post(EXECUTE_C1, json={"status": "success", "message": "ok"})

    await hass.services.async_call(
        DOMAIN, SERVICE_INSTALL_UPDATE, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD)}, blocking=True
    )

    ((_url, query),) = _posts(api_with_an_update)
    assert query == {"force": "false"}


@pytest.mark.parametrize(
    ("verdict", "message"),
    [
        ({"status": "blocked", "validation": "block", "reason": "database", "matched_pattern": "nextcloud"},
         "blocks updating nextcloud: database"),
        ({"status": "requires_confirmation", "validation": "warn", "reason": "major version", "matched_pattern": None},
         "force: true"),
        ({"status": "failed", "message": "Container update failed (rolled back)", "detail": "..."},
         "Container update failed (rolled back)"),
    ],
)
async def test_a_refused_or_failed_update_is_an_error(hass, api_with_an_update, config_entry, verdict, message):
    await _setup(hass, config_entry)
    api_with_an_update.post(EXECUTE_C1, json=verdict)

    with pytest.raises(HomeAssistantError, match=re.escape(message)):
        await hass.services.async_call(
            UPDATE_DOMAIN, SERVICE_INSTALL, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD)}, blocking=True
        )
    assert hass.states.get(_entity_id(hass, NEXTCLOUD)).attributes["in_progress"] is False


async def test_a_key_without_containers_update_is_named(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)
    api_with_an_update.post(EXECUTE_C1, status=403)

    with pytest.raises(HomeAssistantError, match="containers.update"):
        await hass.services.async_call(
            UPDATE_DOMAIN, SERVICE_INSTALL, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD)}, blocking=True
        )


async def test_only_the_latest_version_can_be_installed(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="specific version"):
        await hass.services.async_call(
            UPDATE_DOMAIN,
            SERVICE_INSTALL,
            {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD), "version": "29.0.0"},
            blocking=True,
        )
    assert _posts(api_with_an_update) == []


@pytest.mark.parametrize(("policy", "reason"), [("warn", "major version"), ("block", "database")])
async def test_no_install_button_when_the_policy_needs_a_decision(
    hass, api_with_an_update, config_entry, policy, reason
):
    status = update_status("29.0.1", "aaaaaaaaaaaa", latest_version="30.0.0", latest_digest="bbbbbbbbbbbb")
    status["validation_info"] = {"result": policy, "reason": reason, "matched_pattern": None, "source": "validation_check"}
    api_with_an_update.clear_requests()
    api_with_an_update.get(f"{URL}/api/hosts", json=HOSTS)
    api_with_an_update.get(f"{URL}/api/containers", json=CONTAINERS)
    api_with_an_update.get(f"{URL}/api/updates/summary", json={"total_updates": 1, "containers_with_updates": ["h1:c1"]})
    api_with_an_update.get(f"{URL}/api/hosts/h1/containers/c1/update-status", json=status)
    api_with_an_update.get(f"{URL}/api/hosts/h1/containers/c2/update-status", json=update_status("10.9.0", "cccccccccccc"))
    await _setup(hass, config_entry)

    state = hass.states.get(_entity_id(hass, NEXTCLOUD))
    assert state.state == "on"
    assert state.attributes["update_policy"] == policy
    assert state.attributes["update_policy_reason"] == reason
    assert not state.attributes["supported_features"] & UpdateEntityFeature.INSTALL
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            UPDATE_DOMAIN, SERVICE_INSTALL, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD)}, blocking=True
        )
    assert _posts(api_with_an_update) == []


async def test_a_warning_can_still_be_confirmed_with_force(hass, api_with_an_update, config_entry):
    status = update_status("29.0.1", "aaaaaaaaaaaa", latest_version="30.0.0", latest_digest="bbbbbbbbbbbb")
    status["validation_info"] = {"result": "warn", "reason": "major version", "matched_pattern": None, "source": "validation_check"}
    api_with_an_update.clear_requests()
    api_with_an_update.get(f"{URL}/api/hosts", json=HOSTS)
    api_with_an_update.get(f"{URL}/api/containers", json=CONTAINERS)
    api_with_an_update.get(f"{URL}/api/updates/summary", json={"total_updates": 1, "containers_with_updates": ["h1:c1"]})
    api_with_an_update.get(f"{URL}/api/hosts/h1/containers/c1/update-status", json=status)
    api_with_an_update.get(f"{URL}/api/hosts/h1/containers/c2/update-status", json=update_status("10.9.0", "cccccccccccc"))
    api_with_an_update.post(EXECUTE_C1, json={"status": "success", "message": "ok"})
    await _setup(hass, config_entry)

    await hass.services.async_call(
        DOMAIN, SERVICE_INSTALL_UPDATE, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD), "force": True}, blocking=True
    )
    ((_url, query),) = _posts(api_with_an_update)
    assert query == {"force": "true"}


async def test_an_allowed_update_keeps_the_install_button(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)
    state = hass.states.get(_entity_id(hass, NEXTCLOUD))
    assert state.attributes["supported_features"] & UpdateEntityFeature.INSTALL
    assert state.attributes["update_policy"] is None


def _with_policy(status, result, reason):
    status["validation_info"] = {"result": result, "reason": reason, "matched_pattern": None, "source": "validation_check"}
    return status


def _available(result=None, reason=None):
    status = update_status("29.0.1", "aaaaaaaaaaaa", latest_version="30.0.0", latest_digest="bbbbbbbbbbbb")
    return _with_policy(status, result, reason) if result else status


def test_a_warning_is_logged_with_the_force_option(caplog):
    log_hidden_install("nextcloud", None, _available("warn", "major version"), install_warned=False)
    assert "nextcloud (major version)" in caplog.text
    assert "dockmon.install_update with force: true" in caplog.text


def test_a_block_is_logged_without_the_force_option(caplog):
    log_hidden_install("nextcloud", None, _available("block", "database"), install_warned=False)
    assert "blocks updating nextcloud (database)" in caplog.text
    assert "force" not in caplog.text


def test_the_same_verdict_is_logged_only_once(caplog):
    log_hidden_install(
        "nextcloud", _available("warn", "major version"), _available("warn", "major version"), install_warned=False
    )
    assert caplog.text == ""


def test_nothing_is_logged_for_an_allowed_update_or_none_at_all(caplog):
    log_hidden_install("nextcloud", None, _available(), install_warned=False)
    no_update = _with_policy(update_status("29.0.1", "aaaaaaaaaaaa"), "block", "database")
    log_hidden_install("nextcloud", None, no_update, install_warned=False)
    assert caplog.text == ""


def test_a_warning_is_not_logged_when_the_option_installs_it(caplog):
    log_hidden_install("nextcloud", None, _available("warn", "major version"), install_warned=True)
    assert caplog.text == ""


def test_a_block_is_logged_even_with_the_option(caplog):
    log_hidden_install("nextcloud", None, _available("block", "database"), install_warned=True)
    assert "blocks updating nextcloud" in caplog.text


def _mock_policy(aioclient_mock, result, reason):
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/hosts", json=HOSTS)
    aioclient_mock.get(f"{URL}/api/containers", json=CONTAINERS)
    aioclient_mock.get(f"{URL}/api/updates/summary", json={"total_updates": 1, "containers_with_updates": ["h1:c1"]})
    aioclient_mock.get(f"{URL}/api/hosts/h1/containers/c1/update-status", json=_available(result, reason))
    aioclient_mock.get(f"{URL}/api/hosts/h1/containers/c2/update-status", json=update_status("10.9.0", "cccccccccccc"))
    aioclient_mock.post(EXECUTE_C1, json={"status": "success", "message": "ok"})


def _install_warned(hass, entry):
    hass.config_entries.async_update_entry(entry, options={CONF_INSTALL_WARNED_UPDATES: True})


async def test_the_option_installs_warned_updates(hass, api_with_an_update, config_entry, caplog):
    _mock_policy(api_with_an_update, "warn", "major version")
    _install_warned(hass, config_entry)
    await _setup(hass, config_entry)

    state = hass.states.get(_entity_id(hass, NEXTCLOUD))
    assert state.attributes["supported_features"] & UpdateEntityFeature.INSTALL
    assert "Install button is hidden" not in caplog.text

    await hass.services.async_call(
        UPDATE_DOMAIN, SERVICE_INSTALL, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD)}, blocking=True
    )
    ((_url, query),) = _posts(api_with_an_update)
    assert query == {"force": "true"}


async def test_an_explicit_force_overrides_the_option(hass, api_with_an_update, config_entry):
    _mock_policy(api_with_an_update, "warn", "major version")
    _install_warned(hass, config_entry)
    await _setup(hass, config_entry)

    await hass.services.async_call(
        DOMAIN, SERVICE_INSTALL_UPDATE, {ATTR_ENTITY_ID: _entity_id(hass, NEXTCLOUD), "force": False}, blocking=True
    )
    ((_url, query),) = _posts(api_with_an_update)
    assert query == {"force": "false"}


async def test_the_option_does_not_unblock(hass, api_with_an_update, config_entry):
    _mock_policy(api_with_an_update, "block", "database")
    _install_warned(hass, config_entry)
    await _setup(hass, config_entry)

    state = hass.states.get(_entity_id(hass, NEXTCLOUD))
    assert not state.attributes["supported_features"] & UpdateEntityFeature.INSTALL


async def test_the_options_flow_saves_the_option(hass, api_with_an_update, config_entry):
    await _setup(hass, config_entry)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={CONF_INSTALL_WARNED_UPDATES: True}
    )
    await hass.async_block_till_done()

    assert config_entry.options == {CONF_INSTALL_WARNED_UPDATES: True}

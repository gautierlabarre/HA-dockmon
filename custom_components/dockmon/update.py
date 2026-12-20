"""Update platform for DockMon – container image updates."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ATTR_FORCE,
    CONF_INSTALL_WARNED_UPDATES,
    DEFAULT_INSTALL_WARNED_UPDATES,
    DOMAIN,
    SERVICE_INSTALL_UPDATE,
    UPDATE_LOOKUPS_PER_POLL,
    UPDATE_STATUS_MAX_AGE,
)
from .coordinator import FORBIDDEN, DockmonCoordinator, container_name
from .entity import DockmonContainerEntity

_LOGGER = logging.getLogger(__name__)

UPDATE_CAPABILITY = "containers.update"
# Results of DockMon's update policy check.
POLICY_WARN = "warn"
POLICY_BLOCK = "block"


def summary_key(container: dict) -> str:
    """How /api/updates/summary names a container: `host_id:short_id`."""
    return f"{container['host_id']}:{container['id'][:12]}"


@dataclass
class TrackedStatus:
    """One update-status answer and what the container looked like when it was asked."""

    container_id: str
    flagged: bool
    fetched_at: float
    payload: dict


def lookups_due(
    containers_by_key: dict[str, dict],
    statuses: dict[str, TrackedStatus],
    flagged: set[str],
    now: float,
) -> list[str]:
    """Containers whose update status must be (re)read, most urgent first.

    A container's installed version only changes when it is recreated (new
    Docker ID), so one that DockMon has no update for is never asked again.
    One with an update is, now and then: a newer release can appear meanwhile.
    """
    changed: list[str] = []
    unknown: list[str] = []
    stale: list[str] = []
    for key, container in containers_by_key.items():
        status = statuses.get(key)
        has_update = summary_key(container) in flagged
        if status is None:
            unknown.append(key)
        elif status.container_id != container["id"] or status.flagged != has_update:
            changed.append(key)
        elif has_update and now - status.fetched_at > UPDATE_STATUS_MAX_AGE:
            stale.append(key)
    return changed + unknown + stale


def versions(status: dict) -> tuple[str | None, str | None]:
    """Installed and latest version to show; digests when the version alone is the same."""
    installed = status["current_version"] or status["current_digest"]
    if not status["update_available"]:
        return installed, installed
    latest = status["latest_version"] or status["latest_digest"]
    if latest == installed:
        # The same tag rebuilt, e.g. `:latest`: only the digest tells them apart.
        return status["current_digest"], status["latest_digest"]
    return installed, latest


def install_allowed(check: dict | None, install_warned: bool) -> bool:
    """Whether Install can work: never when the policy blocks, after a warning only if confirmed."""
    if check is None:
        # DockMon could not check; it checks again when the update is installed.
        return True
    if check["result"] == POLICY_BLOCK:
        return False
    if check["result"] == POLICY_WARN:
        return install_warned
    return True


def _hidden_install_reason(payload: dict, install_warned: bool) -> tuple[str, str] | None:
    """Policy result and reason when an available update gets no Install button."""
    check = payload["validation_info"]
    if not payload["update_available"] or install_allowed(check, install_warned):
        return None
    return check["result"], check["reason"]


def log_hidden_install(name: str, previous: dict | None, payload: dict, install_warned: bool) -> None:
    """Explain once why an update has no Install button, when that first happens."""
    hidden = _hidden_install_reason(payload, install_warned)
    if hidden is None:
        return
    if previous is not None and _hidden_install_reason(previous, install_warned) == hidden:
        return
    result, reason = hidden
    if result == POLICY_BLOCK:
        _LOGGER.warning(
            "DockMon's update policy blocks updating %s (%s), so its Install button is "
            "hidden. Change the policy in DockMon to update it",
            name,
            reason,
        )
        return
    _LOGGER.warning(
        "DockMon's update policy asks for confirmation before updating %s (%s), so its "
        "Install button is hidden. Confirm the update in DockMon, call %s.%s with %s: true, "
        "or turn on the integration's option to install updates DockMon's policy warns about",
        name,
        reason,
        DOMAIN,
        SERVICE_INSTALL_UPDATE,
        ATTR_FORCE,
    )


class UpdateTracker:
    """DockMon's update status per container, refreshed after each poll."""

    def __init__(self, coordinator: DockmonCoordinator, install_warned: bool) -> None:
        self._coordinator = coordinator
        self._install_warned = install_warned
        self._statuses: dict[str, TrackedStatus] = {}
        self._listeners: list[Callable[[], None]] = []
        self._lock = asyncio.Lock()

    def status(self, key: str) -> dict | None:
        tracked = self._statuses.get(key)
        return tracked.payload if tracked else None

    def forget(self, key: str) -> None:
        """Read this container's status again on the next refresh."""
        self._statuses.pop(key, None)

    @callback
    def async_add_listener(self, update_callback: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(update_callback)
        return partial(self._listeners.remove, update_callback)

    async def async_refresh(self) -> None:
        """Read the summary, then the statuses that are due, a limited number per call."""
        async with self._lock:
            try:
                flagged = await self._coordinator.async_fetch_updates_summary()
            except (aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.debug("Fetching the DockMon update summary failed: %s", err)
                return

            containers_by_key = self._coordinator.data["containers_by_key"]
            for key in list(self._statuses):
                if key not in containers_by_key:
                    del self._statuses[key]

            due = lookups_due(containers_by_key, self._statuses, flagged, time.monotonic())
            for key in due[:UPDATE_LOOKUPS_PER_POLL]:
                container = containers_by_key[key]
                try:
                    payload = await self._coordinator.async_fetch_update_status(
                        container["host_id"], container["id"]
                    )
                except (aiohttp.ClientError, TimeoutError) as err:
                    _LOGGER.debug("Fetching the update status of %s failed: %s", key, err)
                    continue
                log_hidden_install(
                    container_name(container), self.status(key), payload, self._install_warned
                )
                self._statuses[key] = TrackedStatus(
                    container_id=container["id"],
                    flagged=summary_key(container) in flagged,
                    fetched_at=time.monotonic(),
                    payload=payload,
                )

        for listener in list(self._listeners):
            listener()


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DockmonCoordinator = hass.data[DOMAIN][entry.entry_id]
    install_warned = entry.options.get(CONF_INSTALL_WARNED_UPDATES, DEFAULT_INSTALL_WARNED_UPDATES)
    tracker = UpdateTracker(coordinator, install_warned)
    known_keys: set[str] = set()

    @callback
    def _add_new_entities() -> None:
        new = [
            DockmonContainerUpdate(coordinator, c, tracker, install_warned)
            for key, c in coordinator.data["containers_by_key"].items()
            if key not in known_keys
        ]
        if not new:
            return
        known_keys.update(e.key for e in new)
        for entity in new:
            # Let a container that was pruned and later comes back be re-added.
            entity.async_on_remove(partial(known_keys.discard, entity.key))
        async_add_entities(new)

    @callback
    def _refresh_tracker() -> None:
        # Listeners also run after a failed poll; DockMon is likely unreachable then.
        if coordinator.last_update_success:
            entry.async_create_background_task(hass, tracker.async_refresh(), "dockmon updates")

    _add_new_entities()
    _refresh_tracker()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))
    entry.async_on_unload(coordinator.async_add_listener(_refresh_tracker))

    entity_platform.async_get_current_platform().async_register_entity_service(
        SERVICE_INSTALL_UPDATE,
        {vol.Optional(ATTR_FORCE): cv.boolean},
        "async_install_update",
    )


def _raise_unless_updated(verdict: dict, name: str) -> None:
    """DockMon answers 200 for a refused or failed update; tell them apart."""
    status = verdict["status"]
    if status == "success":
        return
    if status == "blocked":
        raise HomeAssistantError(
            f"DockMon's update policy blocks updating {name}: {verdict['reason']}"
        )
    if status == "requires_confirmation":
        raise HomeAssistantError(
            f"DockMon's update policy asks for confirmation before updating {name}: "
            f"{verdict['reason']}. Confirm it in DockMon, or call "
            f"{DOMAIN}.{SERVICE_INSTALL_UPDATE} with {ATTR_FORCE}: true"
        )
    if status == "failed":
        raise HomeAssistantError(f"DockMon could not update {name}: {verdict['message']}")
    raise HomeAssistantError(f"DockMon answered the update of {name} with status '{status}'")


class DockmonContainerUpdate(DockmonContainerEntity, UpdateEntity):
    """The image update DockMon found for a container."""

    _attr_name = "Update"

    def __init__(
        self,
        coordinator: DockmonCoordinator,
        container: dict,
        tracker: UpdateTracker,
        install_warned: bool,
    ) -> None:
        super().__init__(coordinator, container)
        self._tracker = tracker
        self._install_warned = install_warned
        self._attr_unique_id = f"{DOMAIN}_{self.key}_update"
        self._attr_in_progress = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._tracker.async_add_listener(self.async_write_ha_state))

    @property
    def _status(self) -> dict | None:
        return self._tracker.status(self.key)

    @property
    def _policy_check(self) -> dict | None:
        """DockMon's verdict on updating this container; None when it could not check."""
        status = self._status
        return status["validation_info"] if status else None

    @property
    def supported_features(self) -> UpdateEntityFeature:
        # An Install button that could only fail is left out; a warning can still be
        # confirmed with dockmon.install_update.
        if install_allowed(self._policy_check, self._install_warned):
            return UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
        return UpdateEntityFeature.PROGRESS

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        check = self._policy_check
        if check is None:
            return {"update_policy": None, "update_policy_reason": None}
        return {"update_policy": check["result"], "update_policy_reason": check["reason"]}

    @property
    def installed_version(self) -> str | None:
        status = self._status
        return versions(status)[0] if status else None

    @property
    def latest_version(self) -> str | None:
        status = self._status
        return versions(status)[1] if status else None

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        # DockMon decides; versions and digests don't compare reliably here.
        status = self._status
        return bool(status and status["update_available"])

    @property
    def release_url(self) -> str | None:
        status = self._status
        if not status:
            return None
        return status["changelog_url"] or status["registry_page_url"]

    @property
    def title(self) -> str | None:
        return (self._container or {}).get("image")

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        """`update.install`: confirms a DockMon warning only when the option says so."""
        await self.async_install_update()

    async def async_install_update(self, force: bool | None = None) -> None:
        """`dockmon.install_update`: force answers a DockMon warning; a block still stops it.

        Without force, the integration's option decides.
        """
        if force is None:
            force = self._install_warned
        container_id = self._container_id
        if container_id is None:
            raise HomeAssistantError(
                f"Container '{self._container_name}' is no longer reported by DockMon"
            )
        self._attr_in_progress = True
        self.async_write_ha_state()
        try:
            verdict = await self.coordinator.async_execute_update(self._host_id, container_id, force)
        except aiohttp.ClientResponseError as err:
            if err.status == FORBIDDEN:
                raise HomeAssistantError(
                    f"The DockMon API key's group lacks {UPDATE_CAPABILITY}"
                ) from err
            raise HomeAssistantError(
                f"DockMon could not update {self._container_name}: {err.status} {err.message}"
            ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                f"DockMon could not be reached to update {self._container_name}: {err}"
            ) from err
        finally:
            self._attr_in_progress = False
            self.async_write_ha_state()

        _raise_unless_updated(verdict, self._container_name)
        self._tracker.forget(self.key)
        await self.coordinator.async_request_refresh()

"""DockMon integration for Home Assistant."""
from __future__ import annotations

import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir

from .config_flow import unique_id_for
from .const import (
    CONF_API_KEY,
    CONF_URL,
    CONF_VERIFY_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import (
    DockmonCoordinator,
    container_key,
    host_is_online,
    legacy_container_keys,
)
from .events import async_fire_new_events, missing_events_view_issue_id

_LOGGER = logging.getLogger(__name__)

# How long a host or container must stay absent from the API before its device is
# deleted. Covers container recreation (`docker compose up -d`, Watchtower, a slow
# image pull) and DockMon restarts, during which containers legitimately vanish.
STALE_GRACE = 15 * 60  # seconds


def _register_host_devices(hass: HomeAssistant, entry: ConfigEntry, coordinator: DockmonCoordinator) -> None:
    """Register each Docker host as a HA device so containers appear under them."""
    dev_reg = dr.async_get(hass)
    for host in coordinator.data["hosts"].values():
        dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, host["id"])},
            name=host["name"],
            manufacturer="Docker",
            model=host.get("os_version", ""),
            sw_version=host.get("docker_version", ""),
            configuration_url=coordinator.url,
        )


def _migrate_id_keyed_devices(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: DockmonCoordinator
) -> None:
    """Re-key devices that were identified by an unstable property of the container.

    1.0.x keyed on the Docker ID, which changes on every recreation; 1.1.x keyed on
    the name, which DockMon rewrites when it disambiguates a collision. Both churned
    identities and orphaned the previous device. Move still-existing containers onto
    their compose-label key *in place* — that preserves entity IDs, history and
    customisations. Orphans left behind are dropped by `_prune_stale_devices`.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    old_to_new = {
        legacy: container_key(c)
        for c in coordinator.data["containers"]
        for legacy in legacy_container_keys(c)
    }

    devices = dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
    # Identifiers are only unique *within* a config entry, so track the ones this
    # entry already owns instead of doing a registry-wide `async_get_device` lookup.
    known_ids = {i for device in devices for d, i in device.identifiers if d == DOMAIN}

    for device in devices:
        old_id = next(
            (i for d, i in device.identifiers if d == DOMAIN and i in old_to_new), None
        )
        if old_id is None:
            continue
        new_id = old_to_new[old_id]
        if new_id in known_ids:
            continue  # already migrated; this one is a duplicate, prune will take it

        for ent in er.async_entries_for_device(
            ent_reg, device.id, include_disabled_entities=True
        ):
            new_unique_id = ent.unique_id.replace(old_id, new_id, 1)
            if new_unique_id == ent.unique_id:
                continue
            if ent_reg.async_get_entity_id(ent.domain, DOMAIN, new_unique_id):
                ent_reg.async_remove(ent.entity_id)
            else:
                ent_reg.async_update_entity(ent.entity_id, new_unique_id=new_unique_id)

        dev_reg.async_update_device(device.id, new_identifiers={(DOMAIN, new_id)})
        known_ids.discard(old_id)
        known_ids.add(new_id)
        _LOGGER.info("Re-keyed DockMon device %s -> %s", old_id, new_id)


def _prune_stale_devices(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: DockmonCoordinator,
    missing_since: dict[str, float],
) -> None:
    """Remove devices for hosts/containers DockMon has stopped reporting.

    Removing a device deletes its entities from the registry, which frees their
    entity IDs and breaks every dashboard card and automation pointing at them —
    so absence is only ever acted on when the host reporting it is online, and
    only once it has held for STALE_GRACE. The grace period also covers a
    container DockMon skipped because it failed to parse it: its siblings are
    still returned, so a single bad poll would otherwise look like a deletion.
    """
    if not coordinator.last_update_success:
        return

    data = coordinator.data
    hosts = data["hosts"]
    # No hosts at all is indistinguishable from a DockMon that is still starting
    # up: it answers 200 with [] before anything has connected. Treating that as
    # "everything was deleted" would wipe the whole integration in one poll.
    if not hosts:
        missing_since.clear()
        return

    live = set(hosts) | set(data["containers_by_key"])
    now = time.monotonic()
    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        ids = {i for d, i in device.identifiers if d == DOMAIN}
        owner = next(
            (h for h in hosts if any(i.startswith(f"{h}_") for i in ids)), None
        )
        # An offline host has its containers omitted from /api/containers, so its
        # inventory says nothing about what still exists there. A device whose
        # host has disappeared from /api/hosts altogether is a different story:
        # the host was deleted in DockMon, and it can go.
        inventory_is_trustworthy = owner is None or host_is_online(hosts[owner])
        if (ids & live) or not inventory_is_trustworthy:
            missing_since.pop(device.id, None)
            continue

        first_seen_missing = missing_since.setdefault(device.id, now)
        missing_for = now - first_seen_missing
        if missing_for < STALE_GRACE:
            _LOGGER.debug(
                "DockMon device %s missing for %.0fs, keeping it until %.0fs",
                device.name,
                missing_for,
                STALE_GRACE,
            )
            continue

        _LOGGER.info(
            "Removing DockMon device %s (%s), absent for %.0f minutes",
            device.name,
            ids,
            missing_for / 60,
        )
        dev_reg.async_remove_device(device.id)
        missing_since.pop(device.id, None)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate an entry created by an older version of the integration."""
    if entry.version > 2:
        return False  # downgrade: let HA report the entry as unusable

    if entry.version == 1:
        # v1 always talked to DockMon with TLS verification off. Keep it that way
        # for existing entries — turning it on here would break every self-signed
        # setup on upgrade. New entries verify by default; this can be flipped by
        # removing and re-adding the integration.
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_VERIFY_SSL: False},
            unique_id=unique_id_for(entry.data[CONF_URL]),
            version=2,
        )
        _LOGGER.info("Migrated DockMon config entry %s to version 2", entry.title)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up DockMon from a config entry."""
    coordinator = DockmonCoordinator(
        hass,
        url=entry.data[CONF_URL],
        api_key=entry.data[CONF_API_KEY],
        verify_ssl=entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
        config_entry=entry,
    )
    await coordinator.async_config_entry_first_refresh()
    # Raised again on the next poll if the API key still lacks events.view.
    ir.async_delete_issue(hass, DOMAIN, missing_events_view_issue_id(entry))

    # Keyed by device registry ID: when each device was first seen missing.
    missing_since: dict[str, float] = {}

    _migrate_id_keyed_devices(hass, entry, coordinator)
    _register_host_devices(hass, entry, coordinator)
    # Starts the grace clock for anything already absent; deletes nothing yet.
    _prune_stale_devices(hass, entry, coordinator, missing_since)

    @callback
    def _on_update() -> None:
        _register_host_devices(hass, entry, coordinator)
        _prune_stale_devices(hass, entry, coordinator, missing_since)
        # Listeners also run after a failed poll; DockMon is likely unreachable then.
        if coordinator.last_update_success:
            entry.async_create_background_task(
                hass, async_fire_new_events(hass, entry, coordinator), "dockmon events"
            )

    entry.async_on_unload(coordinator.async_add_listener(_on_update))

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok

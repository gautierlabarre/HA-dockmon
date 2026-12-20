"""Turn new DockMon events into Home Assistant events."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from .const import DOMAIN, EVENT_DOCKMON
from .coordinator import EVENTS_CAPABILITY, DockmonCoordinator, container_key, container_name

MISSING_EVENTS_VIEW_ISSUE = "missing_events_view"

# DockMon names the kind of a container event only in its title, e.g.
# "Container Restarted: web": a restart and a start both log new_state "running".
TITLE_PREFIX_KINDS = {
    "Container Started:": "started",
    "Container Restarted:": "restarted",
    "Container Stopped:": "stopped",
    "Container Died:": "died",
    "Container Health Changed:": "health_changed",
    "Update Available:": "update_available",
}
EVENT_KINDS = tuple(TITLE_PREFIX_KINDS.values())

# Copied from the DockMon event as is.
PASSED_THROUGH_FIELDS = (
    "category",
    "event_type",
    "severity",
    "host_id",
    "host_name",
    "container_id",
    "container_name",
    "old_state",
    "new_state",
    "title",
    "message",
    "timestamp",
)


def missing_events_view_issue_id(entry: ConfigEntry) -> str:
    return f"{MISSING_EVENTS_VIEW_ISSUE}_{entry.entry_id}"


def event_kind(event: dict) -> str | None:
    """The kind of container event, or None for anything else."""
    title = event.get("title") or ""
    for prefix, kind in TITLE_PREFIX_KINDS.items():
        if title.startswith(prefix):
            return kind
    return None


def _event_host_and_short_id(event: dict) -> tuple[str | None, str | None]:
    """DockMon stores either the short container ID or a `host_id:short_id` key."""
    host_id = event.get("host_id")
    container_id = event.get("container_id")
    if not container_id:
        return host_id, None
    if ":" in container_id:
        composite_host, short_id = container_id.rsplit(":", 1)
        return host_id or composite_host, short_id
    return host_id, container_id


def find_container(event: dict, containers: list[dict]) -> dict | None:
    """The container an event is about, by ID first and by name after a recreation."""
    host_id, short_id = _event_host_and_short_id(event)
    on_host = [c for c in containers if c["host_id"] == host_id]
    if short_id:
        for container in on_host:
            if container["id"].startswith(short_id):
                return container
    name = event.get("container_name")
    if name:
        for container in on_host:
            if container_name(container) == name:
                return container
    return None


async def async_fire_new_events(hass: HomeAssistant, entry: ConfigEntry, coordinator: DockmonCoordinator) -> None:
    """Fetch the events DockMon logged since the last call and fire a `dockmon_event` for each."""
    new_events = await coordinator.async_fetch_new_events()
    if not coordinator.events_enabled:
        ir.async_create_issue(
            hass,
            DOMAIN,
            missing_events_view_issue_id(entry),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=MISSING_EVENTS_VIEW_ISSUE,
            translation_placeholders={"title": entry.title, "capability": EVENTS_CAPABILITY},
        )
        return
    if not new_events:
        return

    dev_reg = dr.async_get(hass)
    device_ids = {
        identifier: device.id
        for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
        for domain, identifier in device.identifiers
        if domain == DOMAIN
    }

    for event in new_events:
        container = find_container(event, coordinator.data["containers"])
        device_id = device_ids.get(container_key(container)) if container else None
        data = {
            "config_entry_id": entry.entry_id,
            "device_id": device_id,
            "kind": event_kind(event),
            "event_id": event["id"],
        }
        for field in PASSED_THROUGH_FIELDS:
            data[field] = event.get(field)
        hass.bus.async_fire(EVENT_DOCKMON, data)

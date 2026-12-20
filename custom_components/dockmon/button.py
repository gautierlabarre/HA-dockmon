"""Button platform for DockMon – restart containers."""
from __future__ import annotations

from functools import partial

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import DockmonCoordinator
from .entity import DockmonContainerEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: DockmonCoordinator = hass.data[DOMAIN][entry.entry_id]
    known_keys: set[str] = set()

    @callback
    def _add_new_entities() -> None:
        new = [
            DockmonContainerRestartButton(coordinator, c)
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

    _add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_entities))


class DockmonContainerRestartButton(DockmonContainerEntity, ButtonEntity):
    """Restarts a Docker container."""

    _attr_name = "Restart"
    _attr_device_class = ButtonDeviceClass.RESTART

    def __init__(self, coordinator: DockmonCoordinator, container: dict) -> None:
        super().__init__(coordinator, container)
        self._attr_unique_id = f"{DOMAIN}_{self.key}_restart"

    async def async_press(self) -> None:
        await self._async_do("restart")

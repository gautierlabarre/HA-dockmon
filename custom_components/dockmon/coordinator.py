"""DockMon DataUpdateCoordinator."""
from __future__ import annotations

import logging
import re
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    ACTION_TIMEOUT,
    API_AUTH_ME,
    API_CONTAINERS,
    API_CONTAINER_RESTART,
    API_CONTAINER_START,
    API_CONTAINER_STOP,
    API_EXECUTE_UPDATE,
    API_HOSTS,
    API_UPDATE_STATUS,
    API_UPDATES_SUMMARY,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    POLL_TIMEOUT,
    UPDATE_TIMEOUT,
)

# DockMon separates the two: 401 means the key is invalid or revoked, 403 means
# the key is valid but its group lacks a capability. Only the first is worth
# asking the user for a new key — a 403 answer would be the same key again.
UNAUTHORIZED = 401
FORBIDDEN = 403
NOT_FOUND = 404

# What the integration needs to poll and to drive the switches.
REQUIRED_CAPABILITIES = ("hosts.view", "containers.view", "containers.operate")

_LOGGER = logging.getLogger(__name__)


# DockMon disambiguates colliding container names by prefixing the Docker short
# ID, e.g. `a133bfdc6f16_snapotter`. The prefix it bakes in is whatever short ID
# was current when the collision was resolved, so it neither matches the running
# container nor stays put — it must never reach a name or a key.
_SHORT_ID_PREFIX_RE = re.compile(r"^[0-9a-f]{12}_")

HOST_STATUS_ONLINE = "online"


def host_is_online(host: dict | None) -> bool:
    """Whether DockMon can currently reach this host.

    An offline host still appears in /api/hosts, but its containers are omitted
    from /api/containers — so its inventory must never be read as "it has none".
    A host that reports no status at all comes from an older DockMon: assume it
    is reachable rather than marking every host offline.
    """
    if not host:
        return False
    status = host.get("status")
    return status is None or status == HOST_STATUS_ONLINE


COMPOSE_PROJECT_LABEL = "com.docker.compose.project"
COMPOSE_SERVICE_LABEL = "com.docker.compose.service"


def container_name(container: dict) -> str:
    """Display name of a container, stripped of DockMon's short-ID prefix."""
    raw = (container.get("name") or "").strip().lstrip("/")
    if not raw:
        return container["id"]
    return _SHORT_ID_PREFIX_RE.sub("", raw) or raw


def container_key(container: dict) -> str:
    """Stable identity for a container, independent of ID *and* of name.

    Compose labels come first: `project` + `service` are declared in the compose
    file, so they survive both recreation (which changes the Docker ID) and any
    renaming DockMon does on its side. Only containers started outside compose
    fall back to the name, which is merely the best remaining option.
    """
    labels = container.get("labels") or {}
    project = labels.get(COMPOSE_PROJECT_LABEL)
    service = labels.get(COMPOSE_SERVICE_LABEL)
    if project and service:
        return f"{container['host_id']}_{project}_{service}"
    return f"{container['host_id']}_{container_name(container)}"


def legacy_container_keys(container: dict) -> set[str]:
    """Identifiers this container carried under earlier versions of the integration.

    Used to re-key existing devices in place, which keeps their entity IDs,
    history and customisations — recreating them would not.
    """
    host_id = container["host_id"]
    raw_name = (container.get("name") or "").strip().lstrip("/")
    candidates = {
        f"{host_id}_{container['id']}",  # 1.0.x: keyed on the Docker ID
        f"{host_id}_{raw_name}",  # 1.1.x: keyed on the raw (possibly prefixed) name
        f"{host_id}_{container_name(container)}",  # 1.1.x with an unprefixed name
    }
    return {c for c in candidates if c and c != container_key(container)}


class DockmonCoordinator(DataUpdateCoordinator):
    """Fetch data from DockMon API."""

    def __init__(
        self,
        hass: HomeAssistant,
        url: str,
        api_key: str,
        verify_ssl: bool = DEFAULT_VERIFY_SSL,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.verify_ssl = verify_ssl
        self._headers = {"Authorization": f"Bearer {api_key}"}
        super().__init__(
            hass,
            _LOGGER,
            # Needed for ConfigEntryAuthFailed to start the reauth flow.
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )

    def _session(self) -> aiohttp.ClientSession:
        return async_get_clientsession(self.hass, verify_ssl=self.verify_ssl)

    async def _async_update_data(self) -> dict:
        """Fetch hosts and containers."""
        session = self._session()
        try:
            async with session.get(
                f"{self.url}{API_HOSTS}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=POLL_TIMEOUT)
            ) as resp:
                resp.raise_for_status()
                hosts = await resp.json()

            async with session.get(
                f"{self.url}{API_CONTAINERS}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=POLL_TIMEOUT)
            ) as resp:
                resp.raise_for_status()
                containers = await resp.json()

        except aiohttp.ClientResponseError as err:
            if err.status == UNAUTHORIZED:
                # Asks the user for a new API key instead of failing forever.
                raise ConfigEntryAuthFailed(
                    "DockMon rejected the API key (HTTP 401)"
                ) from err
            if err.status == FORBIDDEN:
                # The key is fine; re-prompting for it would only get it back.
                raise UpdateFailed(
                    "DockMon refused the request (HTTP 403). The API key is valid "
                    "but its group is missing one of: "
                    f"{', '.join(REQUIRED_CAPABILITIES)}."
                ) from err
            raise UpdateFailed(f"DockMon API error: {err.status} {err.message}") from err
        except aiohttp.ClientError as err:
            raise UpdateFailed(f"Cannot connect to DockMon at {self.url}: {err}") from err

        hosts_by_id = {h["id"]: h for h in hosts}
        containers_by_key: dict[str, dict] = {}
        for container in containers:
            key = container_key(container)
            if key in containers_by_key:
                _LOGGER.warning(
                    "Duplicate DockMon container key %s (ids %s and %s), ignoring the second one",
                    key,
                    containers_by_key[key]["id"],
                    container["id"],
                )
                continue
            containers_by_key[key] = container

        return {
            "hosts": hosts_by_id,
            "containers": containers,
            "containers_by_key": containers_by_key,
        }

    async def async_container_action(self, host_id: str, container_id: str, action: str) -> None:
        """Perform a container action: start, stop, restart."""
        if action == "start":
            path = API_CONTAINER_START
        elif action == "stop":
            path = API_CONTAINER_STOP
        elif action == "restart":
            path = API_CONTAINER_RESTART
        else:
            raise ValueError(f"Unknown action: {action}")

        url = self.url + path.format(host_id=host_id, container_id=container_id)
        session = self._session()
        try:
            async with session.post(url, headers=self._headers, timeout=aiohttp.ClientTimeout(total=ACTION_TIMEOUT)) as resp:
                resp.raise_for_status()
        except aiohttp.ClientResponseError as err:
            raise HomeAssistantError(
                f"DockMon action '{action}' failed: {err.status} {err.message}"
            ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                f"DockMon action '{action}' could not reach {self.url}: {err}"
            ) from err

    async def async_fetch_updates_summary(self) -> set[str]:
        """`host_id:short_id` keys of the containers DockMon has an update for."""
        async with self._session().get(
            f"{self.url}{API_UPDATES_SUMMARY}",
            headers=self._headers,
            timeout=aiohttp.ClientTimeout(total=POLL_TIMEOUT),
        ) as resp:
            resp.raise_for_status()
            payload = await resp.json()
        return set(payload["containers_with_updates"])

    async def async_fetch_update_status(self, host_id: str, container_id: str) -> dict:
        """DockMon's update status of one container: versions, digests, policy."""
        url = self.url + API_UPDATE_STATUS.format(host_id=host_id, container_id=container_id)
        async with self._session().get(
            url, headers=self._headers, timeout=aiohttp.ClientTimeout(total=POLL_TIMEOUT)
        ) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def async_execute_update(self, host_id: str, container_id: str, force: bool) -> dict:
        """Update a container to DockMon's latest image; returns DockMon's verdict.

        A policy refusal or a failed update is a 200 with a `status` other than
        "success", so the caller must read the body.
        """
        url = self.url + API_EXECUTE_UPDATE.format(host_id=host_id, container_id=container_id)
        params = {"force": "true" if force else "false"}
        async with self._session().post(
            url, headers=self._headers, params=params, timeout=aiohttp.ClientTimeout(total=UPDATE_TIMEOUT)
        ) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def async_missing_capabilities(self) -> tuple[str, ...]:
        """Required capabilities this API key does not have.

        Returns nothing when DockMon cannot tell us: the endpoint postdates some
        deployments, and rejecting a key we were simply unable to check would
        lock people out of a setup that works.
        """
        session = self._session()
        async with session.get(
            f"{self.url}{API_AUTH_ME}",
            headers=self._headers,
            timeout=aiohttp.ClientTimeout(total=POLL_TIMEOUT),
        ) as resp:
            if resp.status == NOT_FOUND:
                _LOGGER.debug("No %s on this DockMon; skipping the check", API_AUTH_ME)
                return ()
            resp.raise_for_status()
            payload = await resp.json()

        granted = payload.get("capabilities")
        if not isinstance(granted, list):
            _LOGGER.debug("DockMon listed no capabilities; skipping the check")
            return ()
        return tuple(c for c in REQUIRED_CAPABILITIES if c not in granted)

    async def async_validate_connection(self) -> list[dict]:
        """Validate credentials and return hosts list."""
        session = self._session()
        async with session.get(
            f"{self.url}{API_HOSTS}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=POLL_TIMEOUT)
        ) as resp:
            resp.raise_for_status()
            return await resp.json()

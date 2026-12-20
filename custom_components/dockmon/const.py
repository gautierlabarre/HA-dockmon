"""Constants for the DockMon integration."""

DOMAIN = "dockmon"
PLATFORMS = ["switch", "sensor", "binary_sensor", "update"]

CONF_URL = "url"
CONF_API_KEY = "api_key"
CONF_HOST_FILTER = "host_filter"
CONF_VERIFY_SSL = "verify_ssl"
# Option: install updates DockMon's policy warns about; Install counts as the confirmation.
CONF_INSTALL_WARNED_UPDATES = "install_warned_updates"
DEFAULT_INSTALL_WARNED_UPDATES = False

# DockMon walks its hosts one at a time and gives each agent host up to 30s to
# answer a container listing, so a couple of hosts — or one slow but healthy
# agent — can legitimately push /api/containers well past a few seconds.
POLL_TIMEOUT = 30  # seconds, per polled endpoint
ACTION_TIMEOUT = 30  # seconds, for start/stop/restart

# Two sequential polls at POLL_TIMEOUT each must fit inside one interval, or a
# slow update overlaps the next and HA warns about it.
DEFAULT_SCAN_INTERVAL = 2 * POLL_TIMEOUT  # seconds
# Entries created before config-entry version 2 were always unverified; only new
# entries get TLS verification on by default.
DEFAULT_VERIFY_SSL = True

API_AUTH_ME = "/api/v2/auth/me"
API_HOSTS = "/api/hosts"
API_CONTAINERS = "/api/containers"
API_CONTAINER_START = "/api/hosts/{host_id}/containers/{container_id}/start"
API_CONTAINER_STOP = "/api/hosts/{host_id}/containers/{container_id}/stop"
API_CONTAINER_RESTART = "/api/hosts/{host_id}/containers/{container_id}/restart"
API_UPDATES_SUMMARY = "/api/updates/summary"
API_UPDATE_STATUS = "/api/hosts/{host_id}/containers/{container_id}/update-status"
API_EXECUTE_UPDATE = "/api/hosts/{host_id}/containers/{container_id}/execute-update"

# DockMon answers an update only once the image is pulled and the container recreated.
UPDATE_TIMEOUT = 30 * 60  # seconds
# Update-status lookups per poll, so a large setup is not asked about every container at once.
UPDATE_LOOKUPS_PER_POLL = 20
# A container with an update can get a newer one while still flagged; look again this often.
UPDATE_STATUS_MAX_AGE = 6 * 60 * 60  # seconds

SERVICE_INSTALL_UPDATE = "install_update"
ATTR_FORCE = "force"

CONTAINER_STATE_RUNNING = "running"
CONTAINER_STATE_STOPPED = "exited"
CONTAINER_STATE_PAUSED = "paused"

# DockMon for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

A Home Assistant integration to monitor and control Docker containers via [DockMon](https://github.com/darthnorse/dockmon).

## Features

- **Switch** – Start/stop each container directly from HA
- **Binary sensor** – Running state of each container
- **Sensors** – CPU %, Memory %, Memory usage (MB), container state
- **Update** – Image updates DockMon found, installable from Home Assistant
- Automatic discovery of all hosts and containers
- Devices survive container recreation (identified by host + container name, not by the Docker ID)
- Devices of removed containers/hosts are cleaned up automatically
- Supports multiple DockMon instances

## Requirements

- A running [DockMon](https://github.com/darthnorse/dockmon) instance
- An API key (DockMon Settings → API Keys)

## Installation via HACS

**This is not yet done, I'll need to push my repository to HA, please follow the Manual installation in the meantime, and create an issue for this, to see if there is a real need**

1. In HACS, click **Integrations** → **+ Explore & download repositories**
2. Search for **DockMon** and click **Download**
3. Restart Home Assistant
4. Go to **Settings → Devices & Services → Add Integration**
5. Search for **DockMon** and follow the setup steps

## Manual Installation

1. Copy the `custom_components/dockmon` folder into your HA `config/custom_components/` directory
2. Restart Home Assistant
3. Add the integration via **Settings → Devices & Services**

## Configuration

| Field                       | Description                                                                              |
| --------------------------- | ---------------------------------------------------------------------------------------- |
| **DockMon URL**             | Base URL of your DockMon instance (e.g. `https://dockmon.example.com`)                    |
| **API Key**                 | API key with read + write permissions                                                     |
| **Verify SSL certificate**  | On by default. Turn it off only for a self-signed certificate — it protects the API key. |

If the API key is later revoked or rotated, Home Assistant raises a repair issue
and asks for a new one; the entities and their history are kept.

> Integrations set up before version 1.2.0 keep certificate verification **off**,
> which is how they have always worked. To turn it on, remove and re-add the
> integration.

## Entities

For each Docker container, the integration creates a **device** with the following entities:

| Entity        | Type          | Description                               |
| ------------- | ------------- | ----------------------------------------- |
| (device name) | Switch        | Start / stop the container                |
| Running       | Binary sensor | `on` when container is running            |
| CPU           | Sensor        | CPU usage (%)                             |
| Memory        | Sensor        | Memory usage (%)                          |
| Memory Usage  | Sensor        | Memory usage (MB)                         |
| State         | Sensor        | Raw Docker state (`running`, `exited`, …) |
| Update        | Update        | Installed and latest version of the image |

## Container updates

Each container gets an update entity, so the updates DockMon finds show up in
Home Assistant's Updates panel. The versions come from DockMon's update check;
where an image has no version, or the same tag was rebuilt, the image digests
are shown instead. Installing updates the container to the latest image, the
same way DockMon's own Update button does, and needs the `containers.update`
permission on the API key's group.

DockMon's update policies are respected. When a policy **warns** about an
update, or **blocks** it, the update is still shown but has no Install button,
and a warning in the log explains why. The `update_policy` and
`update_policy_reason` attributes show the policy's verdict.

An update the policy warns about can be confirmed from an automation or a
script with the `dockmon.install_update` action and `force: true`. An update
the policy blocks is never installed.

The option **Install updates that DockMon's policy warns about** lets Home
Assistant's own Install do the same. Updates the policy warns about then keep
their Install button, and when you install one, from the Updates panel or with
`update.install` in an automation, Home Assistant sends the confirmation
DockMon asks for. Nothing is installed unless you ask for it. `force` on
`dockmon.install_update` still overrides the option either way.

```yaml
alias: Update Nextcloud at night
triggers:
  - trigger: time
    at: "03:30:00"
conditions:
  - condition: state
    entity_id: update.mini_server_nextcloud_update
    state: "on"
actions:
  - action: dockmon.install_update
    target:
      entity_id: update.mini_server_nextcloud_update
    data:
      force: true
```

## Contributing

Issues and pull requests are welcome on [GitHub](https://github.com/gautierlabarre/HA-dockmon/issues).

## License

Released under the [MIT License](LICENSE).

This project is an independent Home Assistant integration and is not affiliated
with, endorsed by, or maintained by the [DockMon](https://github.com/darthnorse/dockmon)
project.

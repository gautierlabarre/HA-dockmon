# DockMon for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

A Home Assistant integration to monitor and control Docker containers via [DockMon](https://github.com/darthnorse/dockmon).

## Features

- **Switch** – Start/stop each container directly from HA
- **Binary sensor** – Running state of each container
- **Sensors** – CPU %, Memory %, Memory usage (MB), container state
- **Events and device triggers** – container started, restarted, stopped, died, health changed and update available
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
| **API Key**                 | API key with read + write permissions; add `events.view` for events and device triggers   |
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

## Events and device triggers

After each poll, the integration reads DockMon's event log and fires a
`dockmon_event` in Home Assistant for every new event. Events that happen between
two polls are not missed, so a quick restart is caught even though the
container is running again by the next poll.

Each container device offers these device triggers: **Container started**,
**restarted**, **stopped**, **died**, **health changed** and **update available**.
For anything else, use an event trigger on `dockmon_event`, for example to
react to any container on any host:

```yaml
triggers:
  - trigger: event
    event_type: dockmon_event
    event_data:
      kind: died
```

The event data contains `kind` (one of the trigger types above, or `null` for
other DockMon events), `device_id`, `config_entry_id`, `event_id`, `category`,
`event_type`, `severity`, `host_id`, `host_name`, `container_id`,
`container_name`, `old_state`, `new_state`, `title`, `message` and `timestamp`.

### Examples

Get a notification when a container dies, with its name and host:

```yaml
alias: Notify when a container dies
triggers:
  - trigger: event
    event_type: dockmon_event
    event_data:
      kind: died
actions:
  - action: notify.notify
    data:
      title: "{{ trigger.event.data.container_name }} died"
      message: >-
        {{ trigger.event.data.container_name }} on
        {{ trigger.event.data.host_name }}: {{ trigger.event.data.message }}
```

Get a notification when one container restarts, using its device trigger. The
automation editor fills in `device_id` when you pick the container device:

```yaml
alias: Nextcloud restarted
triggers:
  - trigger: device
    domain: dockmon
    device_id: 0123456789abcdef0123456789abcdef
    type: restarted
actions:
  - action: notify.notify
    data:
      message: Nextcloud was restarted
```

Only react when a container becomes unhealthy, not when it recovers:

```yaml
alias: Container unhealthy
triggers:
  - trigger: event
    event_type: dockmon_event
    event_data:
      kind: health_changed
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.new_state == 'unhealthy' }}"
actions:
  - action: persistent_notification.create
    data:
      title: "{{ trigger.event.data.container_name }} is unhealthy"
      message: "{{ trigger.event.data.title }}"
```

Get a notification when an update is available, but not at night:

```yaml
alias: Container update available
triggers:
  - trigger: event
    event_type: dockmon_event
    event_data:
      kind: update_available
conditions:
  - condition: time
    after: "08:00:00"
    before: "22:00:00"
actions:
  - action: persistent_notification.create
    data:
      notification_id: "dockmon_update_{{ trigger.event.data.container_name }}"
      title: Update available
      message: "{{ trigger.event.data.title }}"
```

Warn when a container keeps restarting, here three times within ten minutes:

```yaml
alias: Container keeps restarting
triggers:
  - trigger: event
    event_type: dockmon_event
    event_data:
      kind: restarted
variables:
  name: "{{ trigger.event.data.container_name }}"
actions:
  - action: counter.increment
    target:
      entity_id: counter.dockmon_restarts
  - if:
      - condition: numeric_state
        entity_id: counter.dockmon_restarts
        above: 2
    then:
      - action: notify.notify
        data:
          message: "{{ name }} keeps restarting"
  - delay: "00:10:00"
  - action: counter.decrement
    target:
      entity_id: counter.dockmon_restarts
mode: parallel
```

The last example needs a `counter.dockmon_restarts` helper, and counts restarts
of all containers together.

Events need the `events.view` permission on the API key's group. Without it,
the rest of the integration keeps working, events are turned off and Home
Assistant raises a repair issue; grant the permission and reload the
integration to turn them on.
Events start from when the integration is loaded: what DockMon logged before
that is not replayed.

## Contributing

Issues and pull requests are welcome on [GitHub](https://github.com/gautierlabarre/HA-dockmon/issues).

## License

Released under the [MIT License](LICENSE).

This project is an independent Home Assistant integration and is not affiliated
with, endorsed by, or maintained by the [DockMon](https://github.com/darthnorse/dockmon)
project.

# Crash Guard app for Home Assistant

[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
![Home Assistant app](https://img.shields.io/badge/Home%20Assistant-app-41BDF5?logo=homeassistant&logoColor=white)
![Supports aarch64](https://img.shields.io/badge/aarch64-yes-green.svg)
![Supports amd64](https://img.shields.io/badge/amd64-yes-green.svg)

A Home Assistant app for everything about crashes on a Home Assistant OS host: it counts crashes of every host program, catches crashes of Home Assistant itself, saves evidence and brings it back up, checks the page cache for corrupted files (the typical trace of defective RAM) and, on a Raspberry Pi, locks defective RAM pages away from Linux through the device tree, so the host keeps running until the board is replaced. Everything it finds is on its own page in Home Assistant; three problem sensors tell automations when something is wrong. Requires Home Assistant 2026.12 or later.

> [!WARNING]
> Crash Guard needs the Docker API, privileged helper containers, the Supervisor API (to start Home Assistant), the host journal and, for the RAM lock, write access to the boot configuration. Together that is full control over the host. Read [what the app may do](crash_guard/DOCS.md#what-the-app-may-do) before installing it.

## Screenshots

The page, made up for these pictures. It looks like Home Assistant's settings, takes over the theme in use, speaks the language of Home Assistant's interface (German or English) and shows the app's version at the bottom.

<img src="docs/screenshots/overview.png" alt="Overview: status of memory lock, page cache and crashes, each leading to its view, and the newest cases" width="700">

A Home Assistant crash the app handled: exit code, the file that was corrupted in the cache, its saved copy and the evidence:

<img src="docs/screenshots/crash.png" alt="Case of a Home Assistant crash: exit code, file that differed, saved copy and evidence logs" width="700">

A cache check that found a corrupted file:

<img src="docs/screenshots/check.png" alt="Case of a cache check: the file that differed and its saved copy" width="700">

The other views, each a tab in the header: the memory lock with the defective pages, the crashes, all cases, and the log with the cache checks:

<img src="docs/screenshots/lock.png" alt="Memory lock view: boot slots and defective pages" width="700">

<img src="docs/screenshots/crashes.png" alt="Crashes view: Home Assistant and programs on the host" width="700">

<img src="docs/screenshots/cases.png" alt="Cases view: every case with its event" width="700">

<img src="docs/screenshots/log.png" alt="Log view: event log and cache checks" width="700">

The overview in dark mode and on a phone, with the menu button and the tabs as a bar at the bottom:

<img src="docs/screenshots/overview-dark.png" alt="The overview in dark mode" width="700">

<img src="docs/screenshots/overview-mobile.png" alt="The overview on a phone, with the menu button and the tabs as a bar at the bottom" width="260">

## Overview

```mermaid
flowchart LR
    subgraph host["Home Assistant OS host"]
        docker["Docker events<br/>of the Home Assistant container"]
        layers["Home Assistant image<br/>files in the page cache"]
        journal["Host journal<br/>systemd-coredump"]
        boot["Boot partition<br/>config.txt, overlays"]
    end
    subgraph app["Crash Guard"]
        guard["Guard service"]
        helpers["Short-lived helper containers<br/>hash, locate pages, drop cache, RAM lock"]
        data[("Private data<br/>cases, logs, status")]
        page["Web page<br/>ingress, admins only"]
        guard --> helpers
        guard --> data
        data --> page
    end
    docker --> guard
    journal --> guard
    helpers --> layers
    helpers <--> boot
    guard -->|"start after a crash"| core["Home Assistant Core"]
    guard -->|"MQTT discovery<br/>or states"| sensors["Problem sensors<br/>memory lock, corrupted cache, crashes"]
    sensors --> automations["Your automations<br/>for example notifications"]
```

The guard service watches the Home Assistant container and the host journal, checks the page cache at fixed times and keeps the RAM lock in place; the short-lived helper containers do what needs more rights. Everything it finds stays in its private data, where the page reads it. How each part works, with diagrams of the crash handling and the cache check, is in [the documentation](crash_guard/DOCS.md).

## Installation

1. Add the repository to your Home Assistant instance:

   [![Add the repository to My Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fn-schilling%2Fha-app-crash-guard)

   Or add it manually: **Settings → Apps → Install app → ⋮ → Repositories**, then paste:

   ```text
   https://github.com/n-schilling/ha-app-crash-guard
   ```

2. Install **Crash Guard**, turn off its **Protection mode**, review the options and start it. Crash Guard needs the Docker API, which protection mode withholds; with it on, the app stops with a message saying so.

   The Supervisor builds the app's image on your device when you install or update it; there is no ready-made image to download. That way a backup of the app holds its image, and after a restore Crash Guard starts even without network, before anything else needs it.

See [the documentation](crash_guard/DOCS.md) for the options, the page, the sensors and troubleshooting. Changes are listed in the [changelog](crash_guard/CHANGELOG.md).

## Development

The guard service is Bash in [`crash_guard/rootfs/etc/s6-overlay/s6-rc.d/guard/run`](crash_guard/rootfs/etc/s6-overlay/s6-rc.d/guard/run) with its libraries in [`crash_guard/rootfs/usr/local/lib/crash-guard`](crash_guard/rootfs/usr/local/lib/crash-guard); the helpers are Python in [`crash_guard/rootfs/usr/local/bin`](crash_guard/rootfs/usr/local/bin), the page is Python in [`crash_guard/rootfs/usr/local/lib/crash_guard_web.py`](crash_guard/rootfs/usr/local/lib/crash_guard_web.py). The page's look comes from the stylesheet shared by these apps, [`ha.css`](crash_guard/rootfs/usr/local/share/ha-app/ha.css), its language from the script shared by them, [`ha-lang.js`](crash_guard/rootfs/usr/local/share/ha-app/ha-lang.js), and its place in Home Assistant's frame (narrow, a phone's notch, the menu button) from [`ha-frame.js`](crash_guard/rootfs/usr/local/share/ha-app/ha-frame.js); all three stay identical in every app.

```bash
scripts/check.sh
```

`scripts/check.sh` runs what CI runs (changelog, the links of the README and the documents, shellcheck, ruff, strict typing with mypy, the coverage of the Python tests outside the image with its threshold, the image built for this machine with the app, guard, page and tool tests inside it, that image started through its init under the AppArmor profile against a fake Docker and Supervisor (`tests/apparmor.sh`; without AppArmor on this machine it starts unconfined), the page of that image in a browser, and the test against a real Mosquitto broker; `--no-docker` skips what needs Docker). The page check and the screenshots are one script, `scripts/screenshots.py` (see its header for the setup): it starts the built image with made-up data in a throwaway container behind a stand-in for Home Assistant's ingress, checks the page with headless Chromium and, without `--check`, takes the pictures. The page check is not part of CI: run `scripts/check.sh` before a release that changes the page.

Releases: work on `dev`, raise `version` in `crash_guard/config.yaml` and add its section to the changelog. CI runs on `dev` (amd64 and aarch64 each on a runner of its own kind); once it is green, push that commit to `main`. CI does not run again there: the release workflow checks that CI passed for the commit, then tags the version and publishes the release with that section.

## Support

Questions, bugs and ideas: [open an issue](https://github.com/n-schilling/ha-app-crash-guard/issues/new/choose) in this repository. Security problems: see [SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE)

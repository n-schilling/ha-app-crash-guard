# Changelog

All notable changes to this app are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the app uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.6.2] - 2026-12-30

### Changed

- The example automations in the documentation clear their notifications once its reason is over, stay while the entity is unavailable, and are made up for at the start of Home Assistant; each sensor has a notification of its own
- Home Assistant's Debian base image trixie-2026.12.0 (was trixie-2026.11.1)

## [2.6.1] - 2026-12-21

### Fixed

- The entities reach Home Assistant when the MQTT broker starts after the app, for example at boot: the app announces them again every check interval until the broker takes them, with one warning per outage, and again after every new connection to the broker. Before, the announcement was tried only once at the start, so after an update the old entities stayed and after a fresh install there were none until the app was restarted. Guarding does not wait for the broker
- An entity that is gone (the memory lock problem without bad pages) is removed from Home Assistant also when the broker could not be read for a moment: such an announcement now fails and is tried again, instead of going out without the removal, which then never came. The MQTT helper is the one shared by all apps
- The copy tool that keeps evidence and copies of corrupted files refuses a folder in place of the file, or a copy that exists already, quietly as documented, instead of ending with a Python error message
- The option texts name the entity that exists (`binary_sensor.crash_guard_crashes`) in the example for the entity prefix, the page's Memory lock view as the place to find defective pages, and every kind of case the app keeps
- After **Check now** the page says that the check starts in the app's next round, within the crash check interval, instead of within a few seconds

## [2.6.0] - 2026-12-02

### Changed

- Requires Home Assistant 2026.12 or later
- Home Assistant's Debian base image trixie-2026.11.1 (was trixie-2026.11.0)

## [2.5.1] - 2026-11-17

### Changed

- A case opens with its name as the title, for example "Case 20261105-163002-check" ("Fall …" in German), instead of "Crash Guard · Cases"

## [2.5.0] - 2026-11-17

### Changed

- The page looks like Home Assistant's own pages and the integrations' pages: on a phone without Home Assistant's extra bar, with the menu button, the views at the bottom and clear of the notch. On a wide screen the views sit centred in the header, each with its icon, and the header shows no icon or name beside them; on a phone (Home Assistant's narrow, below 870 px) the menu button opens Home Assistant's sidebar and the views are a bar at the bottom, kept clear of the home bar. A case keeps its back arrow to the cases. The frame comes from the script shared by all apps, `ha-frame.js`, inline in the page's one script (still allowed by its hash alone)
- The page check plays Home Assistant's part of the frame and checks it: no kiosk mode on a wide screen; on a phone with a notch and a home bar kiosk mode, the header from the top and 56 px plus the notch, the bottom bar clear of the home bar, the menu button opening the sidebar

## [2.4.1] - 2026-11-17

### Changed

- The page's header follows the shared app standard: the shared stylesheet `ha.css` now carries the header's icon (`img.brand`), the tabs (`a.tab`) and the bottom bar on phone width, so the page drops its own copy of these rules; it looks the same as before
- Every view has its address, the overview too (`?tab=overview`); an address without a view still opens the overview
- The page check compares the header's name with `name` in `config.yaml`, checks that the icon is left of the name, that icon, name and buttons stay inside the header on phone width, that a wide screen has no bottom bar, and that refresh moves the stamp

## [2.4.0] - 2026-11-11

### Changed

- The page is split into views instead of one long page, as tabs in the header row next to the name, like Network Plus: Overview, Memory lock, Crashes, Cases and Log. The overview sums up (the status with the check button, the newest three cases); each status line leads to its view, and every detail is in one view only. The view is in the URL (`?tab=`), so reload and back keep it. On phone width the tabs are a bar with icons at the bottom
- A case is a subpage of the Cases view: its back arrow leads there
- The Crashes view also says when there was no crash within the window

## [2.3.0] - 2026-11-11

### Changed

- The page's header starts with the app's icon, the one of the app store, left of the name, like on the pages of all of these apps and integrations. The app serves the icon itself as `icon.png` next to the page, so it needs no new permission. The page has one view, so there are no tabs; a case keeps its back arrow in that place
- The page check also checks that the icon loads and sits in the row of the name

## [2.2.3] - 2026-11-11

### Changed

- The page speaks the language of Home Assistant's interface (German or English), no longer that of the browser: it reads the user's language from Home Assistant around its frame, keeps it in a cookie for the app's ingress path and reloads once when it changes. Without that cookie it still follows the browser
- CI builds and tests aarch64 natively on an arm64 runner instead of emulating it, and no longer runs a second time on `main`: the release workflow starts on the push to `main` and checks that CI passed for that commit before it tags

## [2.2.2] - 2026-11-11

### Added

- A CI job `Page`, also in `scripts/check.sh`: the built image runs with made-up data in a throwaway container behind a stand-in for Home Assistant's ingress, and headless Chromium checks the page as Home Assistant shows it: the header (name, time stamp, refresh, settings), the version line, no console errors or blocked content, light, dark and phone width, English and German, and that refresh, the check button, the evidence files and the back arrow work through the ingress
- `scripts/screenshots.py` takes the screenshots from that same running image instead of rendering the page on its own

## [2.2.1] - 2026-11-11

### Security

- The web page no longer runs as root next to the Docker socket: it runs as a user of its own, without the Supervisor token, reads the guard's data through its group and writes only its requests for a check, to `/data/crash_guard/web`
- The guard's data is readable for that group only, no longer for everyone in the app
- An AppArmor profile of its own instead of Docker's default one: it keeps the default's limits and allows only the capabilities, networks, programs and places to write the app uses, tested on a real installation

## [2.2.0] - 2026-11-10

### Added

- The page shows the app's name and version at the bottom
- Documentation for Home Assistant 2026.11, with diagrams of the crash handling and the cache check, and screenshots made from made-up data by `scripts/screenshots.py`
- `scripts/check.sh` runs the checks of the CI locally
- A Development section in the README: checks, screenshots and the release steps

### Changed

- The page looks like Home Assistant 2026.11, with the stylesheet shared by these apps
- Requires Home Assistant 2026.11 or later
- Built on `home-assistant/base-debian:trixie-2026.11.0`, pinned by digest; Dependabot proposes updates of the base image
- The device in Home Assistant links to the app under **Settings → Apps**
- The app asks the Supervisor for the role `homeassistant` instead of `manager`: it can still start Home Assistant and see running jobs, but no longer manage other apps, backups or the host. The new role takes effect when the app is updated
- The Supervisor token and the MQTT password are no longer on any command line, where other processes could read them; they are in files only root can read
- The page allows only its own script (content security policy by hash)
- A check copies at most 20 corrupted files, each up to 10 MB, and only while more than 1 GB is free; of `home-assistant.log.fault` only the last MB, and only a file with a single name
- The helper that locates corrupted pages opens no path through a symlink and never blocks on a special file, reads the drive through the very file it opened and runs at most 10 minutes; a file it cannot read no longer stops it from locating the others
- The host journal is read in full only when there is a new coredump, after a crash and every 15 minutes, instead of twice a minute

### Removed

- The option `notify_service`: Crash Guard no longer sends notifications itself. Notify from an automation on its problem sensors instead; the documentation has an example. A `notify_service` still in the options is ignored

### Fixed

- Building the reference after a Home Assistant update, and a check while the Home Assistant container could not be read, dropped the page cache although `drop_on_schedule` is off. The reference is now read from the cache and straight from the drive, without a drop, and a check that cannot read the container is skipped
- A check whose hash helper failed was reported as a RAM error, with a notification. It is now logged as a failed check, and the Corrupted cache sensor turns unknown
- A check time was missed when the app was busy or `check_interval` was longer than a minute; it now runs once its time has come, up to an hour late
- After the MQTT connection dropped and came back, the sensors stayed unavailable until the next hourly status; the app now says it is online after every new connection
- The evidence of a crash came from the container the watchdog had already started again; it now comes from the container that crashed, or the case says that it is gone
- A case that could not be moved into the cases folder was deleted
- The page counted at most 50 program crashes in the window
- A page whose physical address could not be read was logged as page 0x0

## [2.1.0] - 2026-11-05

### Added

- **Check now** on the page: starts a cache check right away, without dropping the cache, for example to clear a finding after its cause is gone. At most once in 10 minutes; the page shows when it is possible again and while the check runs. The page accepts this one POST, only with its own `X-Crash-Guard` header, and the guard service keeps its own 10-minute limit

## [2.0.2] - 2026-11-05

### Fixed

- A file that changed on the drive after the reference was built, such as a package Home Assistant installs for an integration, was reported as corrupted in RAM. A file that differs from the reference is now read once more straight from the drive: if the drive holds what the cache held, the file changed on the drive, its new hash goes into the reference and nothing is reported. Only a difference between the cache and the drive counts as a corruption; a file that cannot be read from the drive still does

## [2.0.1] - 2026-11-02

### Fixed

- The update to 2.0.0 left one "Erroneous JSON" warning per old entity in the Home Assistant log: their retained attributes were cleared while Home Assistant still followed them. The old states are now cleared after the device message has removed those entities

## [2.0.0] - 2026-11-02

### Added

- A page in the Home Assistant sidebar (ingress) with everything the app found: the state of the memory lock, the last cache check and the crashes, the known defective pages, the cases with the files that differed and the evidence of a crash, the event log and the cache checks. The page only reads; a log of a crash loads only when it is opened

### Changed

- **Breaking:** the five entities are replaced by three problem sensors, `binary_sensor.<prefix>_memory_lock_problem`, `binary_sensor.<prefix>_corrupted_cache` and `binary_sensor.<prefix>_crashes`; the figures behind them are on the page. The old entities are removed from the MQTT device and their retained states cleared; automations that used them need the new ones
- **Breaking:** nothing is written to `/share` any more; cases and logs stay in the app's private data, where the page shows them. A case keeps the files that differed and their hashes, not the full hash lists. The option `publish_evidence` is gone
- Crashes of Home Assistant the app did not handle, because the restart limit was reached, count as crashes too, and the crash window (`crash_window_hours`) applies to them as to program crashes

## [1.5.6] - 2026-10-27

### Changed

- Rebuilt on the current `home-assistant/base-debian:trixie` (2026.10.3): the Debian system packages and the packages the app installs are upgraded to their latest security updates; s6-overlay and bashio are unchanged

## [1.5.5] - 2026-10-19

### Fixed

- While the MQTT broker is away, for example during its restart, the app logs one warning with the reason and one line once the states reach Home Assistant again, instead of an `Error: …` line for every message; a round stops at its first state the broker does not take
- A state whose message the broker did not take counted as sent when its attributes went through, so it was not sent again
- Program crash states the broker did not take were only sent again with the next journal check; they are now sent again with the next check

## [1.5.4] - 2026-10-11

### Changed

- The base image is set in the Dockerfile only (multi-arch `base-debian:trixie`, unchanged contents); the deprecated `build.yaml` is gone, so the Supervisor no longer warns about it when building the app

## [1.5.3] - 2026-10-09

### Changed

- The log no longer starts with s6-overlay's warning that user bundles in `s6-rc.d` are deprecated; the service is now registered in `user-bundles.d`. The Debian base image ships s6-overlay 3.2.3.2 since the last build

## [1.5.2] - 2026-10-09

### Changed

- s6-overlay logs only warnings and errors, so the start and stop of the app no longer fill the log with `s6-rc: info` lines

## [1.5.1] - 2026-10-07

### Fixed

- The lock tool also knows the German marker line that versions before 1.1 wrote into `config.txt`: taking the lock out removes it, and new lines go under it

## 1.5.0 - 2026-10-07

### Added

- The RAM lock is taken out again when `bad_pages` is emptied with `ram_lock` on: the app's own overlays leave both boot slots and its lines leave `config.txt`, atomically; a notification says so. With `ram_lock` off the boot configuration is never touched
- Option `cases_to_keep` (20): case folders kept in `/share/crash_guard` and in the private data

### Changed

- Before, case folders in `/share/crash_guard` were never removed

### Fixed

- When the bad pages change, the new `dtoverlay` line goes under the existing marker in `config.txt` instead of a second `[all]` block with a second marker

## 1.4.0 - 2026-10-07

### Added

- Option `publish_evidence`, off by default: the logs of a crash (Home Assistant container log, `home-assistant.log.fault`, kernel and coredump messages) reach `/share/crash_guard` only when it is on; otherwise they stay in the app's private data, the last 20 cases

### Changed

- Before, crash logs always went to `/share/crash_guard`; turn on `publish_evidence` to keep that

### Security

- The hash helper reads file names NUL-separated and drops names with control characters, spaces or backslashes; a directory name with a newline could otherwise have smuggled a file of another container's layer into the hash list and the evidence
- The hash helper copies only regular files of the listed layers; each directory on the way is opened without following symlinks (cg-copy.py), so a directory swapped for a symlink cannot lead outside
- A `home-assistant.log.fault` that is a symlink, e.g. to `secrets.yaml`, is no longer copied into the evidence
- Helper containers run the image ID of the app's own container instead of an image found by container name

## 1.3.2 - 2026-10-07

### Added

- Documentation: what the app may do, right by right, and what limits the risk; a warning in the README

## 1.3.1 - 2026-10-07

### Fixed

- Moving to device discovery stopped on the empty lines between old discovery messages that end in a newline

## 1.3.0 - 2026-10-07

### Added

- Option `log_level`: `info`, `warning` or `error`

### Changed

- Device based MQTT discovery: one retained message announces the device with all its entities. The entities announced one by one by 1.2.0 are handed over with their entity IDs and history, and their old topics are removed

## 1.2.0 - 2026-10-07

### Added

- Counts crashes of every host program from the journal (*Program crashes since boot*, *Program crashes (window)*), taken over from the NVMe & Crash Monitor app with their unique IDs, so existing entities carry on; option `crash_window_hours`
- Option `discovery_prefix`
- amd64 support; the RAM lock stays Raspberry Pi only
- Icon, logo, German translation of the options
- Documentation: example automation, troubleshooting, known limitations, removing the app

### Changed

- With an MQTT broker, all entities come through MQTT discovery: one device, history and settings kept, unavailable when the app stops; the states set through the API by earlier versions are removed. Without a broker the app keeps setting plain states

## 1.1.9 - 2026-10-06

### Added

- Documentation: protection mode must be turned off

### Fixed

- With protection mode on, the app stops with a clear message (log and notification in Home Assistant) instead of "Own image not found"; the notification is removed on the next successful start

## 1.1.8 - 2026-10-06

### Changed

- ShellCheck findings fixed (quoting, declarations, unused loop variable); no change in behaviour

## 1.1.7 - 2026-10-06

### Added

- Tests and CI

### Changed

- Lock layout and the page frame numbers from badpages.log moved into /usr/local/lib/crash-guard/lock.sh, shared with the tests
- cg-lock.py takes the boot and device tree paths from CG_BOOT and CG_DT for the tests (no change in behaviour)
- config.yaml no longer repeats the default boot option

## 1.1.6 - 2026-10-06

### Removed

- The app itself no longer maps /share

### Security

- No helper binds /share/crash_guard any more, because Docker would follow a symlink put there onto the host; one helper binds the share root, checks crash_guard with cd -P and pwd -P, and is the only one that writes to /share
- Hashing and page location work entirely in the app's private /data; no privileged helper sees /share
- Helper containers are stopped after one hour at most; cg-pfn.py opens files non-blocking

## 1.1.5 - 2026-10-06

### Fixed

- Helper containers got a multi-line command split into one argument per line, so the log copies, the evidence import and compressing or removing case directories (1.1.3, 1.1.4) silently did nothing; arguments are now passed one by one

## 1.1.4 - 2026-10-06

### Security

- Logs and state files (events.log, drops.log, badpages.log, notification markers) live in the app's private /data; /share gets copies, refreshed hourly and after every check or crash by a helper container that can write nowhere else
- Crash evidence is collected in /data and copied into the case directory by such a helper; the main container opens no file under /share any more
- cg-pfn.py opens the mismatch file and its log without following symlinks and accepts regular files only

## 1.1.3 - 2026-10-06

### Security

- Case directories are compressed and removed by a helper container that sees only /share, and the main container writes crash evidence from inside the directory it entered once; a path swapped for a symlink in between can no longer redirect either

## 1.1.2 - 2026-10-06

### Security

- No more import of reference hashes from /share; a reference planted there later could otherwise be taken over
- The hash helper sees the private /data read-only; only building a reference may write, and only to /data's tmp folder
- Case directories under /share are created fresh and never reused when the path exists; the app checks they are still no symlink before it compresses or removes anything in them

## 1.1.1 - 2026-10-06

### Security

- The layer list and reference hashes the privileged helpers act on moved from /share to the app's private /data
- Page frame numbers from badpages.log are validated before any arithmetic
- The hash helper only reads Docker layer directories, the page helper only opens regular files inside the Docker layers, without following symlinks

## 1.1.0 - 2026-10-06

### Added

- Defective pages as option `bad_pages`; the lock overlay is built from it at runtime with dtc instead of being part of the image
- Entity IDs and names from the options `entity_prefix` and `name_prefix`; entities are now `…_memory_lock`, `…_cache_corrupted` and `…_crashes_handled`
- Notifications optional
- Documentation

### Changed

- Own image found through the app's slug, so the app also works when installed from a repository
- `config.txt` changes only by appending, or through an atomic rename
- English texts throughout

## 1.0.6 - 2026-10-06

### Added

- First version in this repository

[1.5.1]: https://github.com/n-schilling/ha-app-crash-guard/releases/tag/v1.5.1

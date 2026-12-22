"""A read-only web page behind Home Assistant's ingress, laid out like Home
Assistant's settings: the state of the RAM lock, the last cache check, the
crashes, the known defective pages, the cases with their evidence and the
event log of the guard service.

The guard service writes everything this page shows into the app's private
data: STATUS (the state behind the three problem sensors), the logs and one
folder per case. The page reads those files and takes nothing from the URL but
a case name and a file name, both checked against fixed patterns; files are
opened without following symlinks. The one thing it changes: a POST asks for a
cache check now. The page then leaves REQUEST for the guard service, which
checks without dropping the cache. At most one request per MANUAL_GAP seconds,
and only with the X-Crash-Guard header, which a form of another site cannot
send.

The evidence of a crash (the Home Assistant container log, the fault log, the
kernel and coredump messages) can hold secrets, as Home Assistant's own log
can. The page is reachable only through the ingress, that is by Home
Assistant administrators, and loads a log only when it is opened.

It is rendered on the server and needs nothing beyond Python's standard
library. Its only script takes Home Assistant's theme from the page around
the ingress frame, loads an evidence file when it is opened and sends the
request for a check; the content security policy allows that one script by
its hash and no other. The app's version, shown at the bottom of every page,
comes from the image (APP_VERSION, set from the version in
config.yaml when the image is built).
"""

from __future__ import annotations

import base64
from datetime import datetime
import hashlib
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import signal
import socketserver
import stat
import sys
import threading
import time
from typing import TypedDict
from urllib.parse import parse_qs, urlencode

LOGGER = logging.getLogger("crash_guard_web")

PORT = 8099  # the Supervisor's default ingress port
# The Supervisor's ingress proxy; nothing else may talk to the page
INGRESS_PEER = "172.30.32.2"
DATA = Path("/data/crash_guard")
STATUS = "status.json"
# A check requested on this page: REQUEST is left for the guard service, which
# removes it when it takes the request and keeps RUNNING while it checks;
# REQUESTED holds the time of the last request. The page runs as a user of its
# own and writes only to REQUESTS, its folder in the data; RUNNING is the guard's
REQUESTS = "web"
REQUEST = "check.request"
RUNNING = "check.running"
REQUESTED = "check.requested"
MANUAL_GAP = 600  # seconds between two requested checks
CASE_NAME = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z]+$")
# Files of a case the page shows; nothing else is ever opened from a URL
EVIDENCE = ("container.log", "home-assistant.log.fault", "kernel.txt", "coredumps.txt")
LISTS = ("cache.mismatch", "fresh.mismatch", "ref-inconsistent.txt")
SAVED = ("cache_files", "fresh_files")
FILE_MAX = 200 * 1024  # bytes of a file shown, its end
LIST_MAX = 500  # lines of a mismatch list shown
EVENTS_SHOWN = 100
CHECKS_SHOWN = 20
LAYER = re.compile(r"^/mnt/data/docker/overlay2/[0-9a-f]{64}(-init)?/diff")
# A saved copy is named after the file's path below overlay2, with _ for /
SAVED_LAYER = re.compile(r"^[0-9a-f]{64}(-init)?_diff_")

TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "Crash Guard",
        "menu": "Menu",
        "settings": "Settings",
        "refresh": "Refresh",
        "as_of": "As of {}",
        "back": "Back",
        "status": "Status",
        "loading": "The guard service has not reported yet.",
        "lock": "Memory lock",
        "lock_on": "In effect: {}",
        "lock_ready": "Prepared, takes effect after a host reboot: {}",
        "lock_off": "Not in place: {}",
        "lock_error": "Check failed: {}",
        "outside": "Defective page outside the lock: {}",
        "no_pages": "No defective pages configured, no memory lock.",
        "cache": "Page cache",
        "cache_ok": "No corrupted files at the last check",
        "cache_bad": "{} corrupted file(s) at the last check",
        "cache_none": "No check yet",
        "cache_failed": "The last check failed",
        "checked": "Last check",
        "next_checks": "Check times",
        "drop": "Drop the cache at the check",
        "crashes": "Crashes",
        "crashes_ok": "No crash within {}",
        "crashes_bad": "Home Assistant {}, programs {} within {}",
        "since_boot": "Program crashes since the host booted",
        "window": "Window",
        "ha_crashes": "Home Assistant",
        "program_crashes": "Programs on the host",
        "process": "Process",
        "signal": "Signal",
        "time": "Time",
        "message": "Message",
        "no_crashes": "No crash within the window.",
        "newest": "The newest {} of {}",
        "boot_slot": "Boot slot",
        "overlay_slot": "Overlay in the boot slot",
        "overlay_other": "Overlay in the other slot",
        "config_line": "Line in config.txt",
        "managed": "Managed by the app",
        "lock_checked": "Checked",
        "yes": "yes",
        "no": "no",
        "pages": "Defective pages",
        "pfn": "Page",
        "occasion": "Found at",
        "bits": "Bits",
        "file": "File",
        "no_bad": "No defective page found yet.",
        "configured": "In bad_pages",
        "cases": "Cases",
        "case_title": "Case {}",
        "kind": "Kind",
        "no_cases": "No case yet.",
        "kept": "The newest {} cases are kept.",
        "case_unknown": "This case does not exist (any more).",
        "exit": "Exit code",
        "error": "Error",
        "started": "Started",
        "finished": "Finished",
        "oom": "Out of memory",
        "mismatches": "Files that differed",
        "where": "Read",
        "expected": "Expected",
        "actual": "Read as",
        "in_cache": "from the cache",
        "fresh": "freshly",
        "inconsistent": "read inconsistently, excluded",
        "no_mismatch": "No file differed.",
        "saved": "Saved copies",
        "size": "Size",
        "evidence": "Evidence",
        "evidence_info": "Logs can hold secrets, as Home Assistant's own log can. They load when opened.",
        "no_evidence": "No logs in this case.",
        "load_failed": "Could not load the file.",
        "more_lines": "{} more lines not shown",
        "events": "Event log",
        "no_events": "No events yet.",
        "checks": "Cache checks",
        "cache_count": "In the cache",
        "fresh_count": "Freshly read",
        "unknown": "–",
        "days": "d",
        "hours": "h",
        "minutes": "min",
        "check_now": "Check now",
        "check_queued": "Check requested, starts in the next round of the app (crash check interval)",
        "check_running": "Check running",
        "check_again": "Possible again at {}",
        "check_failed": "The check could not be requested.",
        "overview": "Overview",
        "log": "Log",
        "newest_cases": "Newest cases",
        "all_cases": "All cases",
    },
    "de": {
        "title": "Crash Guard",
        "menu": "Menü",
        "settings": "Einstellungen",
        "refresh": "Aktualisieren",
        "as_of": "Stand {}",
        "back": "Zurück",
        "status": "Status",
        "loading": "Der Guard-Dienst hat sich noch nicht gemeldet.",
        "lock": "Speichersperre",
        "lock_on": "Greift: {}",
        "lock_ready": "Vorbereitet, greift nach einem Host-Neustart: {}",
        "lock_off": "Nicht eingerichtet: {}",
        "lock_error": "Prüfung fehlgeschlagen: {}",
        "outside": "Defekte Seite außerhalb der Sperre: {}",
        "no_pages": "Keine defekten Seiten eingetragen, keine Speichersperre.",
        "cache": "Page Cache",
        "cache_ok": "Keine verfälschten Dateien bei der letzten Prüfung",
        "cache_bad": "{} verfälschte Datei(en) bei der letzten Prüfung",
        "cache_none": "Noch keine Prüfung",
        "cache_failed": "Die letzte Prüfung ist fehlgeschlagen",
        "checked": "Letzte Prüfung",
        "next_checks": "Prüfzeiten",
        "drop": "Cache bei der Prüfung leeren",
        "crashes": "Abstürze",
        "crashes_ok": "Kein Absturz in {}",
        "crashes_bad": "Home Assistant {}, Programme {} in {}",
        "since_boot": "Programmabstürze seit dem Host-Start",
        "window": "Fenster",
        "ha_crashes": "Home Assistant",
        "program_crashes": "Programme auf dem Host",
        "process": "Prozess",
        "signal": "Signal",
        "time": "Zeit",
        "message": "Meldung",
        "no_crashes": "Kein Absturz im Fenster.",
        "newest": "Die neuesten {} von {}",
        "boot_slot": "Boot-Slot",
        "overlay_slot": "Overlay im Boot-Slot",
        "overlay_other": "Overlay im anderen Slot",
        "config_line": "Zeile in config.txt",
        "managed": "Von der App verwaltet",
        "lock_checked": "Geprüft",
        "yes": "ja",
        "no": "nein",
        "pages": "Defekte Seiten",
        "pfn": "Seite",
        "occasion": "Gefunden bei",
        "bits": "Bits",
        "file": "Datei",
        "no_bad": "Noch keine defekte Seite gefunden.",
        "configured": "In bad_pages",
        "cases": "Fälle",
        "case_title": "Fall {}",
        "kind": "Art",
        "no_cases": "Noch kein Fall.",
        "kept": "Die neuesten {} Fälle bleiben erhalten.",
        "case_unknown": "Diesen Fall gibt es (nicht mehr).",
        "exit": "Exit-Code",
        "error": "Fehler",
        "started": "Gestartet",
        "finished": "Beendet",
        "oom": "Speicher voll",
        "mismatches": "Abweichende Dateien",
        "where": "Gelesen",
        "expected": "Erwartet",
        "actual": "Gelesen als",
        "in_cache": "aus dem Cache",
        "fresh": "frisch",
        "inconsistent": "uneinheitlich gelesen, ausgeschlossen",
        "no_mismatch": "Keine Datei wich ab.",
        "saved": "Gesicherte Kopien",
        "size": "Größe",
        "evidence": "Belege",
        "evidence_info": "Logs können Geheimnisse enthalten, wie das Protokoll von Home Assistant. Sie werden erst beim Öffnen geladen.",
        "no_evidence": "Keine Logs in diesem Fall.",
        "load_failed": "Datei konnte nicht geladen werden.",
        "more_lines": "{} weitere Zeilen nicht angezeigt",
        "events": "Ereignisprotokoll",
        "no_events": "Noch keine Ereignisse.",
        "checks": "Cache-Prüfungen",
        "cache_count": "Im Cache",
        "fresh_count": "Frisch gelesen",
        "unknown": "–",
        "days": "d",
        "hours": "h",
        "minutes": "min",
        "check_now": "Jetzt prüfen",
        "check_queued": "Prüfung angefordert, startet in der nächsten Runde der App (Absturz-Prüfintervall)",
        "check_running": "Prüfung läuft",
        "check_again": "Wieder möglich um {}",
        "check_failed": "Die Prüfung konnte nicht angefordert werden.",
        "overview": "Übersicht",
        "log": "Protokoll",
        "newest_cases": "Neueste Fälle",
        "all_cases": "Alle Fälle",
    },
}

# The kinds of case, by the end of the case's name
KINDS: dict[str, dict[str, str]] = {
    "en": {
        "check": "Cache check",
        "drop": "Cache drop",
        "crash": "Home Assistant crash",
        "ref": "Reference built",
    },
    "de": {
        "check": "Cache-Prüfung",
        "drop": "Cache geleert",
        "crash": "Absturz von Home Assistant",
        "ref": "Referenz gebaut",
    },
}

# Material Design Icons (Apache 2.0), as Home Assistant draws them
ICONS = {
    "menu": "M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z",
    "overview": "M19,5V7H15V5H19M9,5V11H5V5H9M19,13V19H15V13H19M9,17V19H5V17H9M21,3H13V9H21V3M11,3H3V13H11V3M21,11H13V21H21V11M11,15H3V21H11V15Z",
    "lock": "M17,17H7V7H17M21,11V9H19V7C19,5.89 18.1,5 17,5H15V3H13V5H11V3H9V5H7C5.89,5 5,5.89 5,7V9H3V11H5V13H3V15H5V17A2,2 0 0,0 7,19H9V21H11V19H13V21H15V19H17A2,2 0 0,0 19,17V15H21V13H19V11M13,13H11V11H13M15,9H9V15H15V9Z",
    "crashes": "M8.27,3L3,8.27V15.73L8.27,21H15.73C17.5,19.24 21,15.73 21,15.73V8.27L15.73,3M9.1,5H14.9L19,9.1V14.9L14.9,19H9.1L5,14.9V9.1M11,15H13V17H11V15M11,7H13V13H11V7",
    "cases": "M20,18H4V8H20M20,6H12L10,4H4C2.89,4 2,4.89 2,6V18A2,2 0 0,0 4,20H20A2,2 0 0,0 22,18V8C22,6.89 21.1,6 20,6Z",
    "log": "M5,3C3.89,3 3,3.89 3,5V19C3,20.11 3.89,21 5,21H19C20.11,21 21,20.11 21,19V5C21,3.89 20.11,3 19,3H5M5,5H19V19H5V5M7,7V9H17V7H7M7,11V13H17V11H7M7,15V17H14V15H7Z",
    "settings": "M12,8A4,4 0 0,1 16,12A4,4 0 0,1 12,16A4,4 0 0,1 8,12A4,4 0 0,1 12,8M12,10A2,2 0 0,0 10,12A2,2 0 0,0 12,14A2,2 0 0,0 14,12A2,2 0 0,0 12,10M10,22C9.75,22 9.54,21.82 9.5,21.58L9.13,18.93C8.5,18.68 7.96,18.34 7.44,17.94L4.95,18.95C4.73,19.03 4.46,18.95 4.34,18.73L2.34,15.27C2.21,15.05 2.27,14.78 2.46,14.63L4.57,12.97L4.5,12L4.57,11L2.46,9.37C2.27,9.22 2.21,8.95 2.34,8.73L4.34,5.27C4.46,5.05 4.73,4.96 4.95,5.05L7.44,6.05C7.96,5.66 8.5,5.32 9.13,5.07L9.5,2.42C9.54,2.18 9.75,2 10,2H14C14.25,2 14.46,2.18 14.5,2.42L14.87,5.07C15.5,5.32 16.04,5.66 16.56,6.05L19.05,5.05C19.27,4.96 19.54,5.05 19.66,5.27L21.66,8.73C21.79,8.95 21.73,9.22 21.54,9.37L19.43,11L19.5,12L19.43,13L21.54,14.63C21.73,14.78 21.79,15.05 21.66,15.27L19.66,18.73C19.54,18.95 19.27,19.04 19.05,18.95L16.56,17.95C16.04,18.34 15.5,18.68 14.87,18.93L14.5,21.58C14.46,21.82 14.25,22 14,22H10M11.25,4L10.88,6.61C9.68,6.86 8.62,7.5 7.85,8.39L5.44,7.35L4.69,8.65L6.8,10.2C6.4,11.37 6.4,12.64 6.8,13.8L4.68,15.36L5.43,16.66L7.86,15.62C8.63,16.5 9.68,17.14 10.87,17.38L11.24,20H12.76L13.13,17.39C14.32,17.14 15.37,16.5 16.14,15.62L18.57,16.66L19.32,15.36L17.2,13.81C17.6,12.64 17.6,11.37 17.2,10.2L19.31,8.65L18.56,7.35L16.15,8.39C15.38,7.5 14.32,6.86 13.12,6.62L12.75,4H11.25Z",
    "ok": "M12 2C6.5 2 2 6.5 2 12S6.5 22 12 22 22 17.5 22 12 17.5 2 12 2M10 17L5 12L6.41 10.59L10 14.17L17.59 6.58L19 8L10 17Z",
    "alert": "M13,13H11V7H13M13,17H11V15H13M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2Z",
    "info": "M13,9H11V7H13M13,17H11V11H13M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2Z",
    "refresh": "M17.65,6.35C16.2,4.9 14.21,4 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20C15.73,20 18.84,17.45 19.73,14H17.65C16.83,16.33 14.61,18 12,18A6,6 0 0,1 6,12A6,6 0 0,1 12,6C13.66,6 15.14,6.69 16.22,7.78L13,11H20V4L17.65,6.35Z",
    "back": "M20,11V13H8L13.5,18.5L12.08,19.92L4.16,12L12.08,4.08L13.5,5.5L8,11H20Z",
    "chevron": "M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z",
}


def icon(name: str, cls: str = "") -> str:
    return (
        f'<svg class="{cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="{ICONS[name]}"/></svg>'
    )


# Home Assistant's look, shared by the ingress pages of all these apps: read
# once at the start and put into the page (one file, no route of its own).
# Its defaults are Home Assistant's; the script replaces them with the theme
# in use.
SHARED_STYLE_FILE = Path(__file__).resolve().parent.parent / "share/ha-app/ha.css"


def shared_style() -> str:
    try:
        return SHARED_STYLE_FILE.read_text(encoding="utf-8")
    except OSError:
        LOGGER.warning("Stylesheet %s missing", SHARED_STYLE_FILE)
        return ""


SHARED_STYLE = shared_style()

# Home Assistant's language for the page (cookie ha_lang), shared like the
# stylesheet; it runs first, in the page's one script
SHARED_SCRIPT_FILE = SHARED_STYLE_FILE.with_name("ha-lang.js")
# Home Assistant's frame (narrow, the phone's insets, its own bar off on a
# phone, the menu button), shared the same way; it runs right after ha-lang.js
FRAME_SCRIPT_FILE = SHARED_STYLE_FILE.with_name("ha-frame.js")


def shared_script() -> str:
    """The scripts all the apps share (ha-lang.js, then ha-frame.js), which run before this page's own."""
    shared = ""
    for file in (SHARED_SCRIPT_FILE, FRAME_SCRIPT_FILE):
        try:
            shared += file.read_text(encoding="utf-8")
        except OSError:
            LOGGER.warning("Script %s missing", file)
    return shared


# The app's store icon, copied into the image next to the stylesheet and
# served as icon.png. With its views as tabs the header shows no icon (as
# Home Assistant's own pages); a page of a single view would show it there
APP_ICON_FILE = SHARED_STYLE_FILE.with_name("icon.png")


def app_icon() -> bytes | None:
    try:
        return APP_ICON_FILE.read_bytes()
    except OSError:
        LOGGER.warning("Icon %s missing", APP_ICON_FILE)
        return None


APP_ICON = app_icon()

# What only this page needs, after the shared stylesheet
STYLE = """
a.state { margin: 0 -8px 4px; padding: 4px 8px; border-radius: 8px; }
a.state:hover { background: var(--ha-hover); }
a.state > svg.go { margin-left: auto; align-self: center; color: var(--secondary-text-color); }
.card h3 { margin: 0; padding: 8px 16px; font-size: var(--ha-font-size-m); font-weight: var(--ha-font-weight-medium);
  color: var(--secondary-text-color); }
.card .content > p { margin: 0; }
.state { align-items: flex-start; font-weight: var(--ha-font-weight-normal); }
.state b { font-weight: var(--ha-font-weight-medium); }
.state .text { color: var(--primary-text-color); }
.card-actions .sub { margin-right: auto; }
.list tr.link { cursor: pointer; }
.list td.go { width: 40px; color: var(--secondary-text-color); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; word-break: break-all; }
details { border-top: 1px solid var(--divider-color); }
details summary { display: flex; align-items: center; gap: 8px; padding: 12px 16px; cursor: pointer; list-style: none; }
details summary::-webkit-details-marker { display: none; }
details summary svg { width: 20px; height: 20px; color: var(--secondary-text-color); transition: transform .2s; }
details[open] summary svg { transform: rotate(90deg); }
details pre { margin: 0; padding: 8px 16px 16px; max-height: 480px; overflow: auto; white-space: pre-wrap;
  word-break: break-all; font: 12px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; }
"""

# Takes Home Assistant's theme from the page around the ingress frame (same
# origin) and follows it; loads an evidence file when it is opened
THEME_VARS = (
    "primary-background-color",
    "secondary-background-color",
    "card-background-color",
    "primary-text-color",
    "secondary-text-color",
    "disabled-text-color",
    "divider-color",
    "primary-color",
    "text-primary-color",
    "success-color",
    "warning-color",
    "error-color",
    "info-color",
    "sidebar-background-color",
    "sidebar-text-color",
    "sidebar-icon-color",
    "app-header-border-bottom",
    "ha-card-border-radius",
    "ha-card-border-width",
    "ha-card-border-color",
    "ha-card-box-shadow",
    "ha-font-family-body",
    "header-height",
)
SCRIPT = """(() => {
  try {
    const outer = window.parent.document.documentElement;
    if (outer !== document.documentElement) {
      const take = () => {
        const theme = getComputedStyle(outer), own = document.documentElement.style;
        for (const n of NAMES) { const v = theme.getPropertyValue("--" + n).trim(); if (v) own.setProperty("--" + n, v); }
        const ha = window.parent.document.querySelector("home-assistant");
        if (ha && ha.hass) own.colorScheme = ha.hass.themes.darkMode ? "dark" : "light";
      };
      take();
      new MutationObserver(take).observe(outer, { attributes: true, attributeFilter: ["style", "class"] });
    }
  } catch (e) {}
  document.addEventListener("click", (e) => {
    const row = e.target.closest("tr[data-href]");
    if (row) location.href = row.dataset.href;
    if (e.target.closest("#refresh")) { e.preventDefault(); location.reload(); }
    const button = e.target.closest("#check-now");
    if (button && !button.disabled) {
      button.disabled = true;
      // The header keeps forms of other sites out; they cannot send it
      fetch("", { method: "POST", headers: { "X-Crash-Guard": "check" }, cache: "no-store" })
        .then((answer) => { if (!answer.ok && answer.status !== 429) throw new Error(answer.status); })
        .then(() => location.reload())
        .catch(() => { alert(button.dataset.failed); location.reload(); });
    }
  });
  // An evidence file is loaded once, when it is opened; as text, never as markup
  document.addEventListener("toggle", async (e) => {
    const d = e.target;
    if (!(d instanceof HTMLDetailsElement) || !d.open || !d.dataset.src || d.dataset.loaded) return;
    d.dataset.loaded = "1";
    const pre = d.querySelector("pre");
    try {
      const answer = await fetch(d.dataset.src, { cache: "no-store" });
      if (!answer.ok) throw new Error(answer.status);
      pre.textContent = await answer.text();
    } catch (err) {
      pre.textContent = d.dataset.failed;
      delete d.dataset.loaded;
    }
  }, true);
})();""".replace("NAMES", json.dumps(THEME_VARS))
SCRIPT = shared_script() + SCRIPT

# The one script of the page, allowed by its hash: should some text ever slip
# through unescaped, a script in it would still not run
SCRIPT_HASH = "sha256-" + base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()

# Nothing but this page and its own requests; no frame of another site
SECURITY_HEADERS = {
    "Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; script-src '{SCRIPT_HASH}'; "
    "img-src 'self'; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


# --- Reading the private data -----------------------------------------------------------
def read_text(directory: Path, name: str, limit: int = FILE_MAX) -> tuple[str, int] | None:
    """The end of a regular file, at most limit bytes, and how many bytes were
    left out; None when it is missing, a symlink or no regular file. Opens
    every part of the path without following symlinks."""
    fds: list[int] = []
    try:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        fds.append(fd)
        parts = [*directory.parts[1:], name]
        for i, part in enumerate(parts):
            flags = os.O_RDONLY | os.O_NOFOLLOW | (0 if i == len(parts) - 1 else os.O_DIRECTORY)
            fd = os.open(part, flags, dir_fd=fd)
            fds.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        skipped = max(info.st_size - limit, 0)
        os.lseek(fd, skipped, os.SEEK_SET)
        data = os.read(fd, limit)
    except OSError:
        return None
    finally:
        for fd in fds:
            os.close(fd)
    return data.decode("utf-8", errors="replace"), skipped


def lines_of(directory: Path, name: str) -> list[str]:
    read = read_text(directory, name)
    if read is None:
        return []
    text, skipped = read
    lines = text.splitlines()
    # A cut first line is only a part of a line
    return lines[1:] if skipped and lines else lines


# STATUS as the guard service writes it. Its values are checked here, where they
# come in: one of another type counts as missing
class LockStatus(TypedDict):
    """The memory lock: cg-lock.py's answer with the guard's additions."""

    error: str | None
    active: bool | None
    ready: bool | None
    config: bool | None
    managed: bool | None
    slot: str | None
    slot_overlay: bool | None
    other_overlay: bool | None
    range: str | None
    outside: list[str]
    checked: str | None


class CheckStatus(TypedDict):
    corrupted: int | None
    when: str | None


class HaCrash(TypedDict):
    time: str
    message: str


class ProgramCrash(TypedDict):
    time: str
    process: str
    signal: str


class CrashStatus(TypedDict):
    window_hours: int | None
    boot: int | None
    programs_count: int | None
    programs: list[ProgramCrash]
    home_assistant: list[HaCrash]


class Status(TypedDict):
    lock: LockStatus | None
    check: CheckStatus
    crashes: CrashStatus
    cases_to_keep: int | None
    bad_pages: list[str]


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _bool(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _strs(value: object) -> list[str]:
    return [v for v in _list(value) if isinstance(v, str)]


def _dicts(value: object) -> list[dict[str, object]]:
    return [v for v in _list(value) if isinstance(v, dict)]


def parse_status(raw: dict[str, object]) -> Status:
    lock = _dict(raw.get("lock"))
    check = _dict(raw.get("check"))
    crashes = _dict(raw.get("crashes"))
    return {
        "lock": {
            "error": _str(lock.get("error")),
            "active": _bool(lock.get("active")),
            "ready": _bool(lock.get("ready")),
            "config": _bool(lock.get("config")),
            "managed": _bool(lock.get("managed")),
            "slot": _str(lock.get("slot")),
            "slot_overlay": _bool(lock.get("slot_overlay")),
            "other_overlay": _bool(lock.get("other_overlay")),
            "range": _str(lock.get("range")),
            "outside": _strs(lock.get("outside")),
            "checked": _str(lock.get("checked")),
        }
        if lock
        else None,
        "check": {"corrupted": _int(check.get("corrupted")), "when": _str(check.get("when"))},
        "crashes": {
            "window_hours": _int(crashes.get("window_hours")),
            "boot": _int(crashes.get("boot")),
            "programs_count": _int(crashes.get("programs_count")),
            "programs": [
                {
                    "time": _str(e.get("time")) or "",
                    "process": _str(e.get("process")) or "",
                    "signal": _str(e.get("signal")) or "",
                }
                for e in _dicts(crashes.get("programs"))
            ],
            "home_assistant": [
                {"time": _str(e.get("time")) or "", "message": _str(e.get("message")) or ""}
                for e in _dicts(crashes.get("home_assistant"))
            ],
        },
        "cases_to_keep": _int(raw.get("cases_to_keep")),
        "bad_pages": _strs(raw.get("bad_pages")),
    }


def load_status(data: Path) -> Status | None:
    read = read_text(data, STATUS)
    if read is None:
        return None
    try:
        status: object = json.loads(read[0])
    except ValueError:
        return None
    return parse_status(status) if isinstance(status, dict) else None


# --- A check requested on the page --------------------------------------------------------
REQUEST_LOCK = threading.Lock()


def present(data: Path, name: str) -> bool:
    try:
        os.lstat(data / name)
    except OSError:
        return False
    return True


def last_request(data: Path) -> float:
    read = read_text(data / REQUESTS, REQUESTED, 64)
    try:
        return float(read[0].strip()) if read else 0.0
    except ValueError:
        return 0.0


def check_state(data: Path, now: float) -> tuple[str, float]:
    """running, queued, wait (with the time a request is possible again) or ready."""
    if present(data, RUNNING):
        return "running", 0.0
    if present(data / REQUESTS, REQUEST):
        return "queued", 0.0
    again = last_request(data) + MANUAL_GAP
    if now < again:
        return "wait", again
    return "ready", 0.0


def request_check(data: Path, now: float) -> int:
    """Leaves a request for the guard service: 202, or 429 within MANUAL_GAP
    of the last request or while one waits or runs."""
    with REQUEST_LOCK:
        if check_state(data, now)[0] != "ready":
            return 429
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            os.close(os.open(data / REQUESTS / REQUEST, flags, 0o640))
        except FileExistsError:
            return 429
        stamp = data / REQUESTS / f"{REQUESTED}.new"
        try:
            stamp.unlink(missing_ok=True)
            fd = os.open(stamp, flags, 0o640)
            with os.fdopen(fd, "w") as out:
                out.write(f"{now:.0f}\n")
            os.replace(stamp, data / REQUESTS / REQUESTED)
        except OSError:
            LOGGER.warning("Time of the request could not be kept")
        LOGGER.info("Cache check requested on the page")
        return 202


def check_row(f: Format, data: Path, now: float) -> str:
    t = f.t
    state, again = check_state(data, now)
    note = {
        "running": t["check_running"],
        "queued": t["check_queued"],
        "wait": t["check_again"].format(time.strftime("%H:%M", time.localtime(again))),
    }.get(state, "")
    note = f'<span class="sub">{esc(note)}</span>' if note else ""
    disabled = "" if state == "ready" else " disabled"
    return (
        f'<div class="card-actions">{note}<button class="button" id="check-now" type="button"'
        f' data-failed="{esc(t["check_failed"])}"{disabled}>{esc(t["check_now"])}</button></div>'
    )


def parse_time(text: str) -> float | None:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


def case_time(name: str) -> float | None:
    try:
        return time.mktime(time.strptime(name[:15], "%Y%m%d-%H%M%S"))
    except ValueError:
        return None


def entries(directory: Path) -> list[os.DirEntry[str]]:
    try:
        return list(os.scandir(directory))
    except OSError:
        return []


def cases(data: Path) -> list[str]:
    """The case folders, newest first."""
    return sorted(
        (
            e.name
            for e in entries(data / "cases")
            if CASE_NAME.match(e.name) and e.is_dir(follow_symlinks=False)
        ),
        reverse=True,
    )


def event_of(events: list[str], case: str) -> str:
    """The message of the last event that names the case."""
    for line in reversed(events):
        if case in line:
            return line.split(" ", 1)[1] if " " in line else line
    return ""


def badpages(data: Path) -> list[dict[str, str]]:
    """badpages.log: time, occasion, pfn=…, phys=…, bits=…, variants, page, file."""
    rows = []
    for line in lines_of(data, "badpages.log"):
        parts = line.split()
        if len(parts) < 3:
            continue
        fields = {k: v for k, _, v in (p.partition("=") for p in parts[2:]) if _}
        rows.append(
            {
                "time": parts[0],
                "occasion": parts[1],
                "pfn": fields.get("pfn", ""),
                "bits": fields.get("bits", ""),
                "file": parts[-1] if parts[-1].startswith("/") else "",
            }
        )
    return rows


def checks(data: Path) -> list[dict[str, str]]:
    """drops.log: time cache=N fresh=N|-"""
    rows = []
    for line in lines_of(data, "drops.log"):
        parts = line.split()
        if not parts:
            continue
        fields = {k: v for k, _, v in (p.partition("=") for p in parts[1:]) if _}
        rows.append(
            {"time": parts[0], "cache": fields.get("cache", ""), "fresh": fields.get("fresh", "")}
        )
    return rows


# --- Formatting --------------------------------------------------------------------------------
def lang_of(cookie: str | None, accept: str | None = None) -> str:
    """German or English, as Home Assistant's interface shows it.

    The page script keeps Home Assistant's language in the cookie ha_lang
    (share/ha-app/ha-lang.js): German for "de", English for everything else.
    Only without that cookie, German if the browser puts German before English.
    """
    for part in (cookie or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "ha_lang":
            return "de" if value.strip().lower() == "de" else "en"
    for part in (accept or "").split(","):
        code = part.split(";")[0].strip().lower()
        if code.startswith("de"):
            return "de"
        if code.startswith("en"):
            return "en"
    return "en"


class Format:
    def __init__(self, lang: str) -> None:
        self.lang = lang
        self.t = TEXT[lang]
        self.kinds = KINDS[lang]

    def number(self, value: int) -> str:
        text = f"{value:,}"
        return text.replace(",", ".") if self.lang == "de" else text

    def hours(self, hours: int) -> str:
        t = self.t
        return (
            f"{hours // 24} {t['days']}"
            if hours > 48 and hours % 24 == 0
            else f"{hours} {t['hours']}"
        )

    def when(self, epoch: float | None) -> str:
        if epoch is None:
            return self.t["unknown"]
        return time.strftime(
            "%d.%m.%Y %H:%M:%S" if self.lang == "de" else "%Y-%m-%d %H:%M:%S", time.localtime(epoch)
        )

    def stamp(self, text: str) -> str:
        """An ISO time from the logs in local time; as it is when it is none."""
        epoch = parse_time(text)
        return self.when(epoch) if epoch is not None else text

    def size(self, n: int) -> str:
        return f"{self.number(n)} B" if n < 1024 else f"{self.number(round(n / 1024))} KB"


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def kv(rows: list[tuple[str, str]]) -> str:
    return (
        '<table class="kv">'
        + "".join(f"<tr><th>{esc(k)}</th><td>{v}</td></tr>" for k, v in rows)
        + "</table>"
    )


def card(title: str | None, content: str, padded: bool = True, actions: str = "") -> str:
    head = f"<h2>{esc(title)}</h2>" if title else ""
    inner = f'<div class="content">{content}</div>' if padded else content
    return f'<div class="card">{head}{inner}{actions}</div>'


def line(kind: str, title: str, text: str, sub: str = "", tab: str = "") -> str:
    """A row of the status card: ok, bad or muted; a link to its view."""
    name = {"ok": "ok", "bad": "alert"}.get(kind, "info")
    sub = f'<span class="sub">{sub}</span>' if sub else ""
    inner = f'{icon(name)}<div class="text"><b>{esc(title)}</b><span class="sub">{esc(text)}</span>{sub}</div>'
    cls = f"state {'muted' if kind == 'off' else kind}"
    if tab:
        return f'<a class="{cls}" href="?tab={tab}">{inner}{icon("chevron", "go")}</a>'
    return f'<div class="{cls}">{inner}</div>'


def short_path(path: str) -> str:
    """A file of a Home Assistant layer without the layer's host path."""
    return LAYER.sub("", path) or path


def yes(t: dict[str, str], value: object) -> str:
    return t["unknown"] if value is None else t["yes"] if value else t["no"]


# --- The overview ---------------------------------------------------------------------------
def lock_line(f: Format, status: Status) -> str:
    t, lock = f.t, status["lock"]
    if not lock:
        return line("off", t["lock"], t["no_pages"], tab="lock")
    rng = lock.get("range") or ""
    if lock.get("error"):
        return line("bad", t["lock"], t["lock_error"].format(lock["error"]), tab="lock")
    outside = lock.get("outside") or []
    sub = esc(t["outside"].format(", ".join(outside))) if outside else ""
    if lock.get("active"):
        return line("bad" if outside else "ok", t["lock"], t["lock_on"].format(rng), sub, "lock")
    text = t["lock_ready"] if lock.get("ready") else t["lock_off"]
    return line("bad", t["lock"], text.format(rng), sub, "lock")


def cache_line(f: Format, status: Status) -> str:
    t, check = f.t, status["check"]
    n = check.get("corrupted")
    when = f"{esc(t['checked'])} {esc(f.stamp(check.get('when') or ''))}"
    if n is None:
        if check.get("when"):
            return line("bad", t["cache"], t["cache_failed"], when, "log")
        return line("off", t["cache"], t["cache_none"], tab="log")
    if n == 0:
        return line("ok", t["cache"], t["cache_ok"], when, "log")
    return line("bad", t["cache"], t["cache_bad"].format(n), when, "log")


def crash_line(f: Format, status: Status) -> str:
    t, c = f.t, status["crashes"]
    window = f.hours(c["window_hours"] or 24)
    ha = len(c["home_assistant"])
    count = c["programs_count"]
    programs = len(c["programs"]) if count is None else count
    boot = t["unknown"] if c["boot"] is None else c["boot"]
    sub = esc(f"{t['since_boot']}: {boot}")
    if ha or programs:
        return line(
            "bad", t["crashes"], t["crashes_bad"].format(ha, programs, window), sub, "crashes"
        )
    return line("ok", t["crashes"], t["crashes_ok"].format(window), sub, "crashes")


def lock_card(f: Format, status: Status, data: Path) -> str:
    t, lock = f.t, status["lock"]
    body = ""
    if lock:
        # The locked range is in the status card already
        body += kv(
            [
                (t["boot_slot"], esc(lock.get("slot") or t["unknown"])),
                (t["overlay_slot"], esc(yes(t, lock.get("slot_overlay")))),
                (t["overlay_other"], esc(yes(t, lock.get("other_overlay")))),
                (t["config_line"], esc(yes(t, lock.get("config")))),
                (t["managed"], esc(yes(t, lock.get("managed")))),
                (t["lock_checked"], esc(f.stamp(lock.get("checked") or ""))),
            ]
        )
    configured = set(status["bad_pages"])
    rows = "".join(
        f'<tr><td class="nowrap">{esc(f.stamp(p["time"]))}<span class="sub">{esc(p["occasion"])}</span></td>'
        f'<td class="mono nowrap">{esc(p["pfn"])}<span class="sub">'
        f"{esc(t['configured']) if p['pfn'] in configured else ''}</span></td>"
        f'<td class="opt nowrap">{esc(p["bits"])}</td>'
        f'<td class="mono opt" title="{esc(p["file"])}">{esc(short_path(p["file"]))}</td></tr>'
        for p in reversed(badpages(data))
    )
    rows = rows or f'<tr><td colspan="4" class="muted">{esc(t["no_bad"])}</td></tr>'
    table = (
        f'<h3>{esc(t["pages"])}</h3><div class="scroll"><table class="list"><thead><tr>'
        f'<th>{esc(t["time"])}</th><th>{esc(t["pfn"])}</th><th class="opt">{esc(t["bits"])}</th>'
        f'<th class="opt">{esc(t["file"])}</th></tr></thead><tbody>{rows}</tbody></table></div>'
    )
    return card(
        t["lock"], (f'<div class="content">{body}</div>' if body else "") + table, padded=False
    )


def crashes_card(f: Format, status: Status) -> str:
    """The crashes within the window, or that there were none."""
    t, c = f.t, status["crashes"]
    window = f.hours(c["window_hours"] or 24)
    if not (c["home_assistant"] or c["programs"]):
        boot = t["unknown"] if c["boot"] is None else c["boot"]
        return card(
            f"{t['crashes']} · {window}",
            f'<p class="muted">{esc(t["no_crashes"])}</p>'
            f'<p class="sub">{esc(t["since_boot"])}: {esc(boot)}</p>',
        )
    ha = "".join(
        f'<tr><td class="nowrap">{esc(f.stamp(e["time"]))}</td><td>{esc(e["message"])}</td></tr>'
        for e in c["home_assistant"]
    )
    programs = "".join(
        f'<tr><td class="nowrap">{esc(f.stamp(e["time"]))}</td>'
        f"<td>{esc(e['process'])}</td><td>{esc(e['signal'])}</td></tr>"
        for e in c["programs"]
    )
    none = f'<p class="muted">{esc(t["no_crashes"])}</p>'
    body = (
        f"<h3>{esc(t['ha_crashes'])}</h3>"
        + (
            f'<div class="scroll"><table class="list"><tbody>{ha}</tbody></table></div>'
            if ha
            else f'<div class="content">{none}</div>'
        )
        + f"<h3>{esc(t['program_crashes'])}</h3>"
        + (
            f'<div class="scroll"><table class="list"><thead><tr><th>{esc(t["time"])}</th>'
            f"<th>{esc(t['process'])}</th><th>{esc(t['signal'])}</th></tr></thead><tbody>{programs}</tbody></table></div>"
            if programs
            else f'<div class="content">{none}</div>'
        )
    )
    shown, total = len(c["programs"]), c["programs_count"] or 0
    if total > shown:
        body += f'<div class="note">{esc(t["newest"].format(shown, total))}</div>'
    return card(f"{t['crashes']} · {window}", body, padded=False)


def cases_card(f: Format, status: Status, data: Path, events: list[str], newest: int = 0) -> str:
    """All cases; with newest, only that many, for the overview."""
    t = f.t
    rows = []
    names = cases(data)
    for name in names[:newest] if newest else names:
        kind = name.rsplit("-", 1)[1]
        href = "?" + urlencode({"case": name})
        rows.append(
            f'<tr class="link" data-href="{esc(href)}"><td class="nowrap">{esc(f.when(case_time(name)))}'
            f'<span class="sub">{esc(f.kinds.get(kind, kind))}</span></td>'
            f'<td class="opt">{esc(event_of(events, name))}</td>'
            f'<td class="go"><a href="{esc(href)}" aria-label="{esc(name)}">{icon("chevron")}</a></td></tr>'
        )
    body = "".join(rows) or f'<tr><td colspan="3" class="muted">{esc(t["no_cases"])}</td></tr>'
    table = f'<div class="scroll"><table class="list"><tbody>{body}</tbody></table></div>'
    if newest:
        more = f'<div class="card-actions"><a class="button" href="?tab=cases">{esc(t["all_cases"])}</a></div>'
        return card(t["newest_cases"], table + (more if len(names) > newest else ""), padded=False)
    keep = status["cases_to_keep"]
    note = f'<div class="note">{esc(t["kept"].format(keep))}</div>' if keep else ""
    return card(t["cases"], table + note, padded=False)


def log_card(f: Format, data: Path, events: list[str]) -> str:
    t = f.t
    rows = "".join(
        f'<tr><td class="nowrap">{esc(f.stamp(e.split(" ", 1)[0]))}</td>'
        f"<td>{esc(e.split(' ', 1)[1] if ' ' in e else '')}</td></tr>"
        for e in reversed(events[-EVENTS_SHOWN:])
    )
    rows = rows or f'<tr><td colspan="2" class="muted">{esc(t["no_events"])}</td></tr>'
    drops = "".join(
        f'<tr><td class="nowrap">{esc(f.stamp(c["time"]))}</td><td class="n">{esc(c["cache"])}</td>'
        f'<td class="n">{esc(c["fresh"])}</td></tr>'
        for c in reversed(checks(data)[-CHECKS_SHOWN:])
    )
    events_html = card(
        t["events"],
        f'<div class="scroll"><table class="list"><tbody>{rows}</tbody></table></div>',
        padded=False,
    )
    if not drops:
        return events_html
    return events_html + card(
        t["checks"],
        (
            f'<div class="scroll"><table class="list"><thead><tr><th>{esc(t["time"])}</th>'
            f'<th class="n">{esc(t["cache_count"])}</th><th class="n">{esc(t["fresh_count"])}</th></tr></thead>'
            f"<tbody>{drops}</tbody></table></div>"
        ),
        padded=False,
    )


# The views of the page, each a tab in the header: (id, label)
TABS = (
    ("overview", "overview"),
    ("lock", "lock"),
    ("crashes", "crashes"),
    ("cases", "cases"),
    ("log", "log"),
)
NEWEST_CASES = 3


def tab_of(query: dict[str, list[str]]) -> str:
    tab = (query.get("tab") or [""])[0]
    return tab if tab in dict(TABS) else "overview"


def view(f: Format, data: Path, now: float, tab: str) -> str:
    """The content of one tab: the overview sums up, the other views hold the details."""
    t = f.t
    status = load_status(data)
    events = lines_of(data, "events.log")
    if tab == "log":
        return log_card(f, data, events)
    if status is None:
        return card(t["status"], f'<p class="muted">{esc(t["loading"])}</p>')
    if tab == "lock":
        return lock_card(f, status, data)
    if tab == "crashes":
        return crashes_card(f, status)
    if tab == "cases":
        return cases_card(f, status, data, events)
    state = card(
        t["status"],
        lock_line(f, status) + cache_line(f, status) + crash_line(f, status),
        actions=check_row(f, data, now),
    )
    return f'<div class="cards"><div>{state}</div><div>{cases_card(f, status, data, events, NEWEST_CASES)}</div></div>'


def tabs(t: dict[str, str], active: str) -> str:
    links = "".join(
        f'<a class="{"tab active" if tab == active else "tab"}" href="?tab={tab}"'
        f"{' aria-current="page"' if tab == active else ''}>{icon(tab)}<span>{esc(t[label])}</span></a>"
        for tab, label in TABS
    )
    return f'<nav class="tabs">{links}</nav>'


# --- A case ------------------------------------------------------------------------------------
def mismatch_rows(f: Format, folder: Path) -> str:
    t, rows = f.t, []
    for name, where in (("cache.mismatch", t["in_cache"]), ("fresh.mismatch", t["fresh"])):
        lines = lines_of(folder, name)
        for entry in lines[:LIST_MAX]:
            path, _, rest = entry.partition(" ")
            expected, _, actual = rest.partition(" ")
            rows.append(
                f'<tr><td class="mono" title="{esc(path)}">{esc(short_path(path))}</td>'
                f'<td class="nowrap">{esc(where)}</td>'
                f'<td class="mono opt">{esc(expected[:16])}<span class="sub">{esc(actual[:16])}</span></td></tr>'
            )
        if len(lines) > LIST_MAX:
            rows.append(
                f'<tr><td colspan="3" class="muted">{esc(t["more_lines"].format(len(lines) - LIST_MAX))}</td></tr>'
            )
    for path in lines_of(folder, "ref-inconsistent.txt")[:LIST_MAX]:
        rows.append(
            f'<tr><td class="mono" title="{esc(path)}">{esc(short_path(path))}</td>'
            f'<td colspan="2">{esc(t["inconsistent"])}</td></tr>'
        )
    return "".join(rows)


def case_page(f: Format, data: Path, name: str) -> str:
    t = f.t
    folder = data / "cases" / name
    if name not in cases(data):
        return card(None, f'<p class="muted">{esc(t["case_unknown"])}</p>')
    kind = name.rsplit("-", 1)[1]
    events = lines_of(data, "events.log")
    facts = [
        (t["time"], esc(f.when(case_time(name)))),
        (t["kind"], esc(f.kinds.get(kind, kind))),
    ]
    message = event_of(events, name)
    if message:
        facts.append((t["message"], esc(message)))
    state = read_text(folder, "state.json")
    if state is not None:
        try:
            raw: object = json.loads(state[0])
        except ValueError:
            raw = None
        if isinstance(raw, dict):
            s: dict[str, object] = raw
            facts += [
                (t["exit"], esc(s.get("ExitCode", t["unknown"]))),
                (t["oom"], esc(yes(t, s.get("OOMKilled")))),
                (t["started"], esc(f.stamp(str(s.get("StartedAt", ""))[:19] + "+00:00"))),
                (t["finished"], esc(f.stamp(str(s.get("FinishedAt", ""))[:19] + "+00:00"))),
            ]
            if s.get("Error"):
                facts.append((t["error"], esc(s["Error"])))
    body = card(name, kv(facts))

    rows = mismatch_rows(f, folder)
    rows = rows or f'<tr><td colspan="3" class="muted">{esc(t["no_mismatch"])}</td></tr>'
    body += card(
        t["mismatches"],
        (
            f'<div class="scroll"><table class="list"><thead><tr><th>{esc(t["file"])}</th><th>{esc(t["where"])}</th>'
            f'<th class="opt">{esc(t["expected"])} / {esc(t["actual"])}</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>"
        ),
        padded=False,
    )

    saved = []
    for sub in SAVED:
        for e in sorted(entries(folder / sub), key=lambda e: e.name):
            if e.is_file(follow_symlinks=False):
                size = e.stat(follow_symlinks=False).st_size
                saved.append(
                    f'<tr><td class="mono">{esc(SAVED_LAYER.sub("", e.name))}</td>'
                    f'<td class="nowrap">{esc(t["in_cache"] if sub == "cache_files" else t["fresh"])}</td>'
                    f'<td class="n">{esc(f.size(size))}</td></tr>'
                )
    if saved:
        body += card(
            t["saved"],
            (
                f'<div class="scroll"><table class="list"><thead><tr><th>{esc(t["file"])}</th><th>{esc(t["where"])}</th>'
                f'<th class="n">{esc(t["size"])}</th></tr></thead><tbody>{"".join(saved)}</tbody></table></div>'
            ),
            padded=False,
        )

    logs = []
    for file in EVIDENCE:
        info = file_info(folder, file)
        if info is None:
            continue
        src = "?" + urlencode({"case": name, "file": file})
        logs.append(
            f'<details data-src="{esc(src)}" data-failed="{esc(t["load_failed"])}"><summary>{icon("chevron")}'
            f'<span class="mono">{esc(file)}</span><span class="muted">{esc(f.size(info))}</span></summary>'
            f"<pre></pre></details>"
        )
    evidence = (
        "".join(logs) or f'<div class="content"><p class="muted">{esc(t["no_evidence"])}</p></div>'
    )
    body += card(
        t["evidence"], f'<div class="note">{esc(t["evidence_info"])}</div>{evidence}', padded=False
    )
    return body


def file_info(folder: Path, name: str) -> int | None:
    """The size of a regular file in a case, None when there is none."""
    try:
        info = os.stat(folder / name, follow_symlinks=False)
    except OSError:
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


def evidence_text(data: Path, case: str, file: str, lang: str) -> str | None:
    """An evidence file as plain text, its last FILE_MAX bytes."""
    if not CASE_NAME.match(case) or file not in EVIDENCE or case not in cases(data):
        return None
    read = read_text(data / "cases" / case, file)
    if read is None:
        return None
    text, skipped = read
    if skipped:
        lines = text.split("\n", 1)
        text = lines[1] if len(lines) > 1 else text
        note = "… {} KB davor ausgelassen\n" if lang == "de" else "… {} KB before this left out\n"
        text = note.format(round(skipped / 1024)) + text
    return text


def version_line(version: str | None) -> str:
    """The app's name and version at the bottom of every page."""
    text = f"Crash Guard {version}" if version else "Crash Guard"
    return f'<footer class="version">{esc(text)}</footer>'


def render(
    data: Path,
    lang: str,
    slug: str | None,
    query: dict[str, list[str]],
    now: float | None = None,
    version: str | None = None,
) -> str:
    f = Format(lang)
    t = f.t
    case = (query.get("case") or [""])[0]
    if case and CASE_NAME.match(case):
        body = case_page(f, data, case)
        # A subpage: the back arrow to the cases and the case's name as its title,
        # no menu, no tabs
        start = (
            f'<a class="icon-button back" href="?tab=cases" title="{esc(t["back"])}"'
            f' aria-label="{esc(t["back"])}">{icon("back")}</a>'
            f"<h1>{esc(t['case_title'].format(case))}</h1>"
        )
    now = time.time() if now is None else now
    if not (case and CASE_NAME.match(case)):
        tab = tab_of(query)
        body = view(f, data, now, tab)
        # As Home Assistant's own pages: the menu button (narrow only), the views
        # (no icon and no visible name beside them; the h1 stays for screen readers)
        menu = (
            f'<a class="icon-button menu" href="" data-ha-menu role="button" title="{esc(t["menu"])}"'
            f' aria-label="{esc(t["menu"])}">{icon("menu")}</a>'
        )
        start = f'{menu}<h1 class="name">{esc(t["title"])}</h1>{tabs(t, tab)}'
    actions = f'<span class="stamp opt">{esc(t["as_of"].format(time.strftime("%H:%M:%S", time.localtime(now))))}</span>'
    actions += f'<a class="icon-button" href="" id="refresh" title="{esc(t["refresh"])}" role="button">{icon("refresh")}</a>'
    # The settings are Home Assistant's own page, outside the ingress frame
    actions += (
        f'<a class="icon-button" href="/config/app/{esc(slug)}/config" target="_top" title="{esc(t["settings"])}">'
        f"{icon('settings')}</a>"
        if slug
        else ""
    )
    return (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        f"<title>{esc(t['title'])}</title><style>{SHARED_STYLE}</style><style>{STYLE}</style>"
        f"<script>{SCRIPT}</script></head><body>"
        f'<header>{start}<div class="actions">{actions}</div></header><main>{body}</main>{version_line(version)}'
        "</body></html>"
    )


# --- The server ------------------------------------------------------------------------------
class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        # HTTPServer looks up its own name here, which can wait for DNS
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "crash-guard-web", self.server_address[1]


def handler(
    data: Path, slug: str | None, allowed: set[str], version: str | None = None
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "crash-guard-web"

        def _refused(self) -> bool:
            if allowed and self.client_address[0] not in allowed:
                self._send(403, "text/plain", b"only through Home Assistant")
            elif self.path.split("?", 1)[0] not in ("/", "/icon.png"):
                self._send(404, "text/plain", b"not found")
            else:
                return False
            return True

        def do_GET(self) -> None:
            if self._refused():
                return
            if self.path.split("?", 1)[0] == "/icon.png":
                if APP_ICON is None:
                    self._send(404, "text/plain", b"not found")
                else:
                    self._send(200, "image/png", APP_ICON, {"Cache-Control": "max-age=86400"})
                return
            query = parse_qs(self.path.partition("?")[2])
            lang = lang_of(self.headers.get("Cookie"), self.headers.get("Accept-Language"))
            file = (query.get("file") or [""])[0]
            if file:
                text = evidence_text(data, (query.get("case") or [""])[0], file, lang)
                if text is None:
                    self._send(404, "text/plain", b"not found")
                else:
                    self._send(200, "text/plain; charset=utf-8", text.encode())
                return
            self._send(
                200,
                "text/html; charset=utf-8",
                render(data, lang, slug, query, version=version).encode(),
            )

        def do_POST(self) -> None:
            if self._refused():
                return
            if self.path.split("?", 1)[0] != "/":
                self._send(405, "text/plain", b"not allowed", {"Allow": "GET"})
                return
            if self.headers.get("X-Crash-Guard") != "check":
                self._send(403, "text/plain", b"only from the page")
                return
            code = request_check(data, time.time())
            self._send(code, "text/plain", b"requested" if code == 202 else b"not now")

        def _not_allowed(self) -> None:
            if not self._refused():
                self._send(405, "text/plain", b"not allowed", {"Allow": "GET, POST"})

        do_PUT = do_DELETE = do_PATCH = _not_allowed

        def _send(
            self, code: int, kind: str, body: bytes, extra: dict[str, str] | None = None
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for key, value in {**SECURITY_HEADERS, **(extra or {})}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # no access log
            pass

    return Handler


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )
    # The app's slug, e.g. 4a183770_crash_guard; the Supervisor names the container's host after it
    slug = os.environ.get("HOSTNAME", "").replace("-", "_") or None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    version = os.environ.get("APP_VERSION") or None
    server = Server(("0.0.0.0", PORT), handler(DATA, slug, {INGRESS_PEER}, version))
    LOGGER.info("Web page on port %d (ingress)", PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()

"""Tests for the web page. Run inside the built image:
  docker run --rm -v "$PWD/tests:/tests:ro" --entrypoint python3 <image> \
    -m unittest discover -s /tests -p 'test_*.py'
The private data is a temporary folder laid out as the guard service writes it.
"""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request

TESTS = Path(__file__).resolve().parent
sys.path[:0] = ["/usr/local/lib", str(TESTS.parent / "crash_guard/rootfs/usr/local/lib")]

import crash_guard_web as w

NOW = 1_800_000_000.0
LAYER = "/mnt/data/docker/overlay2/" + "a" * 64 + "/diff"
CRASH = "20261001-120000-crash"
CHECK = "20261002-043000-check"
STATUS = {
    "lock": {
        "active": True,
        "ready": True,
        "slot": "slot-A",
        "slot_overlay": True,
        "other_overlay": True,
        "config": True,
        "changed": False,
        "managed": True,
        "range": "0x1cc400000-0x1cc5fffff (2 MB)",
        "outside": [],
        "checked": "2026-10-02T05:00:00+02:00",
    },
    "check": {"corrupted": 0, "when": "2026-10-02T04:30:52+02:00"},
    "crashes": {
        "window_hours": 24,
        "boot": 1,
        "home_assistant": [],
        "programs": [{"process": "python3", "signal": "11/SEGV", "time": "2026-10-02T03:00:00Z"}],
        "problem": True,
    },
    "cases_to_keep": 20,
    "drop_times": ["04:30"],
    "drop_on_schedule": False,
    "bad_pages": ["0x1cc447"],
}


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        # Resolved: the page opens no path through a symlink, also not /tmp -> /private/tmp
        self.root = Path(os.path.realpath(self.tmp.name))
        self.data = self.root / "crash_guard"
        crash = self.data / "cases" / CRASH
        (crash / "cache_files").mkdir(parents=True)
        (self.data / "cases" / CHECK).mkdir()
        (self.data / w.REQUESTS).mkdir()
        (self.data / "status.json").write_text(json.dumps(STATUS))
        (self.data / "events.log").write_text(
            f"2026-10-01T12:01:00+02:00 Crash handled: exit 139, corrupted in cache 1, afterwards 0, "
            f"Home Assistant running again (case {CRASH})\n"
            f"2026-10-02T04:30:52+02:00 Check (no drop): no corrupted files <script>x</script>\n"
        )
        (self.data / "drops.log").write_text(
            "2026-10-02T04:30:52+02:00 cache=0 fresh=- (no drop)\n"
        )
        (self.data / "badpages.log").write_text(
            f"2026-09-29T20:22:00+0000 manual pfn=0x1cc447 phys=0x1cc447000 bits=45 variants=8/8 page=2 {LAYER}/usr/x.json\n"
        )
        (crash / "cache.mismatch").write_text(f"{LAYER}/usr/src/a.py {'1' * 64} {'2' * 64}\n")
        (crash / "state.json").write_text(
            json.dumps(
                {
                    "ExitCode": 139,
                    "OOMKilled": False,
                    "Error": "",
                    "StartedAt": "2026-10-01T09:00:00.1Z",
                    "FinishedAt": "2026-10-01T10:00:00.1Z",
                }
            )
        )
        (crash / "container.log").write_text("token=<b>secret</b>\n")
        (crash / "cache_files" / ("a" * 64 + "_diff_usr_src_a.py")).write_text("x")
        # A symlink to a secret in place of a log
        self.secret = self.root / "secrets.yaml"
        self.secret.write_text("api_password: hunter2\n")
        (crash / "kernel.txt").symlink_to(self.secret)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def page(self, query: str = "", lang: str = "en") -> str:
        return w.render(
            self.data, lang, "4a183770_crash_guard", w.parse_qs(query), now=NOW, version="9.8.7"
        )


class Overview(Fixture):
    def test_check_button(self) -> None:
        self.assertRegex(
            self.page(), r'<button class="button" id="check-now"[^>]*>Check now</button>'
        )
        self.assertNotRegex(self.page(), r'id="check-now"[^>]* disabled')
        (self.data / w.REQUESTS / w.REQUESTED).write_text(f"{NOW - 60:.0f}\n")
        page = self.page(lang="de")
        self.assertIn("Wieder möglich um ", page)
        self.assertRegex(page, r'id="check-now"[^>]* disabled>Jetzt prüfen')
        (self.data / w.REQUESTS / w.REQUEST).touch()
        # The guard takes the request in its next round, within the crash
        # check interval (up to 300 s), not within seconds
        self.assertIn(
            "Check requested, starts in the next round of the app (crash check interval)",
            self.page(),
        )
        self.assertIn(
            "Prüfung angefordert, startet in der nächsten Runde der App (Absturz-Prüfintervall)",
            self.page(lang="de"),
        )
        self.assertNotIn("Sekunden", self.page(lang="de"))
        (self.data / w.RUNNING).touch()
        self.assertIn("Check running", self.page())

    def test_problem_lines(self) -> None:
        page = self.page()
        self.assertIn("In effect: 0x1cc400000-0x1cc5fffff (2 MB)", page)
        self.assertIn("No corrupted files at the last check", page)
        self.assertIn("Home Assistant 0, programs 1 within 24 h", page)

    def test_lock_problems(self) -> None:
        for lock, text in (
            ({"active": False, "ready": True}, "takes effect after a host reboot"),
            ({"active": False, "ready": False}, "Not in place"),
            ({"error": "no device tree"}, "Check failed: no device tree"),
            ({"active": True, "outside": ["0x5000"]}, "outside the lock: 0x5000"),
        ):
            (self.data / "status.json").write_text(
                json.dumps({**STATUS, "lock": {**STATUS["lock"], **lock}})
            )
            self.assertIn(text, self.page())
        (self.data / "status.json").write_text(json.dumps({**STATUS, "lock": None}))
        self.assertIn("No defective pages configured", self.page())

    def test_crash_list_only_with_crashes(self) -> None:
        self.assertIn("python3", self.page("tab=crashes"))
        self.assertNotIn("python3", self.page())
        (self.data / "status.json").write_text(
            json.dumps({**STATUS, "crashes": {**STATUS["crashes"], "programs": []}})
        )
        self.assertIn("No crash within 24 h", self.page())
        page = self.page("tab=crashes")
        self.assertIn("No crash within the window.", page)
        self.assertNotIn("Programs on the host", page)

    def test_version_at_the_bottom(self) -> None:
        for page in (self.page(), self.page(f"case={CRASH}"), self.page(lang="de")):
            self.assertTrue(
                page.endswith(
                    '</main><footer class="version">Crash Guard 9.8.7</footer></body></html>'
                )
            )
        page = w.render(self.data, "en", None, {}, now=NOW)
        self.assertIn('<footer class="version">Crash Guard</footer>', page)

    def test_failed_check(self) -> None:
        (self.data / "status.json").write_text(
            json.dumps(
                {**STATUS, "check": {"corrupted": None, "when": "2026-10-02T04:30:52+02:00"}}
            )
        )
        self.assertIn("The last check failed", self.page())
        (self.data / "status.json").write_text(
            json.dumps({**STATUS, "check": {"corrupted": None, "when": None}})
        )
        self.assertIn("No check yet", self.page())

    def test_more_program_crashes_than_listed(self) -> None:
        (self.data / "status.json").write_text(
            json.dumps({**STATUS, "crashes": {**STATUS["crashes"], "programs_count": 300}})
        )
        self.assertIn("Home Assistant 0, programs 300 within 24 h", self.page())
        self.assertIn("The newest 1 of 300", self.page("tab=crashes"))

    def test_shared_stylesheet(self) -> None:
        page = self.page()
        self.assertTrue(w.SHARED_STYLE.startswith("/* ha.css"))
        self.assertIn(f"<style>{w.SHARED_STYLE}</style>", page)
        self.assertIn('class="icon-button"', page)
        self.assertIn('<div class="card-actions">', page)

    def test_without_status(self) -> None:
        (self.data / "status.json").unlink()
        self.assertIn("has not reported yet", self.page())

    def test_cases_newest_first_with_their_event(self) -> None:
        page = self.page()
        self.assertLess(page.index(f"case={CHECK}"), page.index(f"case={CRASH}"))
        self.assertIn("Home Assistant running again", page)

    def test_logs_are_escaped(self) -> None:
        page = self.page("tab=log")
        self.assertNotIn("<script>x</script>", page)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", page)

    def test_bad_pages(self) -> None:
        page = self.page("tab=lock")
        self.assertIn("0x1cc447", page)
        self.assertIn("In bad_pages", page)
        self.assertIn("/usr/x.json", page)
        self.assertNotIn(LAYER + "/usr/x.json<", page)

    def test_german(self) -> None:
        page = self.page(lang="de")
        self.assertIn("Speichersperre", page)
        self.assertIn("Greift:", page)

    def test_corrupted_files(self) -> None:
        (self.data / "status.json").write_text(
            json.dumps({**STATUS, "check": {"corrupted": 3, "when": None}})
        )
        self.assertIn("3 corrupted file(s) at the last check", self.page())

    def test_unreadable_status(self) -> None:
        # Half written or not an object: as if the guard service had not reported yet
        for text in ('{"lock": ', "[1, 2]"):
            (self.data / "status.json").write_text(text)
            self.assertIn("has not reported yet", self.page())

    def test_garbled_request_time(self) -> None:
        # The time of the last request cannot be read: a check may be requested
        (self.data / w.REQUESTS / w.REQUESTED).write_text("yesterday\n")
        self.assertNotRegex(self.page(), r'id="check-now"[^>]* disabled')

    def test_malformed_log_lines_are_left_out(self) -> None:
        (self.data / "badpages.log").write_text(
            "garbage\n" + (self.data / "badpages.log").read_text()
        )
        (self.data / "drops.log").write_text("\n")
        lock, log = self.page("tab=lock"), self.page("tab=log")
        self.assertIn("0x1cc447", lock)
        self.assertNotIn("garbage", lock)
        # Without a check the log view shows the events only
        self.assertIn("Event log", log)
        self.assertNotIn("Cache checks", log)

    def test_no_case_symlinks(self) -> None:
        outside = self.root / "elsewhere"
        outside.mkdir()
        (self.data / "cases" / "20261003-000000-crash").symlink_to(outside)
        self.assertNotIn("20261003-000000-crash", self.page())


class Views(Fixture):
    TABS = ("overview", "lock", "crashes", "cases", "log")

    def test_tabs_in_the_header(self) -> None:
        for tab in self.TABS:
            page = self.page(f"tab={tab}")
            header = page[page.index("<header>") : page.index("</header>")]
            # The menu button first, the name only for screen readers (ha.css hides it with tabs), no icon
            self.assertRegex(
                header,
                r'^<header><a class="icon-button menu" href="" data-ha-menu role="button"'
                r' title="Menu" aria-label="Menu"><svg[^>]*><path[^>]*/></svg></a>'
                r'<h1 class="name">Crash Guard</h1><nav class="tabs">',
            )
            self.assertNotIn("<img", header)
            self.assertEqual(
                re.findall(r'<a class="tab(?: active)?" href="([^"]*)"', header),
                ["?tab=overview", "?tab=lock", "?tab=crashes", "?tab=cases", "?tab=log"],
            )
            self.assertEqual(
                re.findall(r'<a class="tab active" href="([^"]*)" aria-current="page">', header),
                [f"?tab={tab}"],
            )
        de = self.page("tab=log", "de")
        self.assertIn("<span>Übersicht</span>", de)
        self.assertIn("<span>Protokoll</span>", de)

    def test_menu_button_in_both_languages(self) -> None:
        self.assertIn(
            'data-ha-menu role="button" title="Menü" aria-label="Menü"', self.page("", "de")
        )
        self.assertIn('data-ha-menu role="button" title="Menu" aria-label="Menu"', self.page())

    def test_each_detail_once(self) -> None:
        # The overview sums up; the details are in their own view only
        overview, lock, crashes, cases, log = (self.page(f"tab={t}") for t in self.TABS)
        self.assertIn('id="check-now"', overview)
        self.assertIn('href="?tab=lock"><svg', overview)
        self.assertIn("0x1cc447", lock)
        self.assertNotIn("0x1cc447", overview + crashes + cases + log)
        self.assertIn("11/SEGV", crashes)
        self.assertNotIn("11/SEGV", overview + lock + cases + log)
        self.assertIn("Event log", log)
        self.assertIn("Cache checks", log)
        self.assertNotIn("Event log", overview + lock + crashes + cases)
        self.assertIn(f"case={CRASH}", cases)
        self.assertNotIn('id="check-now"', lock + crashes + cases + log)

    def test_newest_cases_on_the_overview(self) -> None:
        for n in range(3):
            (self.data / "cases" / f"2026100{3 + n}-000000-check").mkdir()
        overview = self.page()
        self.assertEqual(overview.count('<tr class="link"'), w.NEWEST_CASES)
        self.assertIn('href="?tab=cases">All cases</a>', overview)
        self.assertEqual(self.page("tab=cases").count('<tr class="link"'), 5)

    def test_unknown_tab_is_the_overview(self) -> None:
        self.assertIn('id="check-now"', self.page("tab=nothing"))

    def test_without_tab_the_overview(self) -> None:
        # ?tab=overview, a request without tab (or a bare ?) and an empty tab show the first view
        for query in ("", "tab="):
            page = self.page(query)
            self.assertIn('id="check-now"', page)
            self.assertIn('<a class="tab active" href="?tab=overview" aria-current="page">', page)

    def test_case_back_to_the_cases(self) -> None:
        # A subpage: the back arrow and its title, no menu button, no tabs
        page = self.page(f"case={CRASH}")
        self.assertIn(
            '<header><a class="icon-button back" href="?tab=cases" title="Back" aria-label="Back"><svg',
            page,
        )
        self.assertIn(f"</a><h1>Case {CRASH}</h1>", page)
        self.assertIn(f"</a><h1>Fall {CRASH}</h1>", self.page(f"case={CRASH}", lang="de"))
        self.assertNotIn('<nav class="tabs">', page)
        self.assertNotIn("data-ha-menu", page[page.index("<header>") : page.index("</header>")])


class Case(Fixture):
    def test_details(self) -> None:
        page = self.page(f"case={CRASH}")
        self.assertIn("/usr/src/a.py", page)
        self.assertIn("1111111111111111", page)
        self.assertIn("usr_src_a.py", page)
        self.assertIn(">139<", page)
        self.assertIn('data-src="?case=' + CRASH + '&amp;file=container.log"', page)

    def test_long_and_inconsistent_lists(self) -> None:
        folder = self.data / "cases" / CHECK
        (folder / "cache.mismatch").write_text(
            "".join(f"{LAYER}/usr/f{i}.py {'1' * 64} {'2' * 64}\n" for i in range(w.LIST_MAX + 2))
        )
        (folder / "ref-inconsistent.txt").write_text(f"{LAYER}/usr/flaky.py\n")
        page = self.page(f"case={CHECK}")
        self.assertIn(f"/usr/f{w.LIST_MAX - 1}.py", page)
        self.assertNotIn(f"/usr/f{w.LIST_MAX}.py", page)
        self.assertIn("2 more lines not shown", page)
        self.assertRegex(
            page,
            r'title="[^"]*/usr/flaky.py">/usr/flaky.py</td><td colspan="2">read inconsistently',
        )

    def test_container_state(self) -> None:
        state = self.data / "cases" / CRASH / "state.json"
        state.write_text(
            json.dumps({"ExitCode": 139, "Error": "The crashed container was already replaced"})
        )
        page = self.page(f"case={CRASH}")
        self.assertIn("<th>Error</th><td>The crashed container was already replaced</td>", page)
        state.write_text("{not json")
        page = self.page(f"case={CRASH}")
        self.assertNotIn("Exit code", page)
        self.assertIn("/usr/src/a.py", page)

    def test_case_with_an_impossible_time(self) -> None:
        # The name fits the pattern, the date does not exist
        (self.data / "cases" / "20261340-000000-crash").mkdir()
        self.assertIn("<th>Time</th><td>–</td>", self.page("case=20261340-000000-crash"))

    def test_evidence_that_is_no_file(self) -> None:
        (self.data / "cases" / CRASH / "coredumps.txt").mkdir()
        self.assertIsNone(w.evidence_text(self.data, CRASH, "coredumps.txt", "en"))

    def test_logs_not_in_the_page(self) -> None:
        page = self.page(f"case={CRASH}")
        self.assertNotIn("token=", page)
        self.assertNotIn("hunter2", page)
        self.assertNotIn("kernel.txt", page)  # a symlink is no evidence

    def test_unknown_or_malformed(self) -> None:
        self.assertIn("does not exist", self.page("case=20990101-000000-crash"))
        self.assertIn('id="check-now"', self.page("case=../../etc"))

    def test_evidence(self) -> None:
        self.assertEqual(
            w.evidence_text(self.data, CRASH, "container.log", "en"), "token=<b>secret</b>\n"
        )

    def test_evidence_refused(self) -> None:
        for case, file in (
            (CRASH, "kernel.txt"),
            (CRASH, "state.json"),
            (CRASH, "../../secrets.yaml"),
            ("../" + CRASH, "container.log"),
            (CRASH, "cache_files/" + "a" * 64),
        ):
            self.assertIsNone(w.evidence_text(self.data, case, file, "en"), (case, file))

    def test_evidence_end_only(self) -> None:
        (self.data / "cases" / CRASH / "coredumps.txt").write_text(
            "first\n" + "x" * w.FILE_MAX + "\nlast\n"
        )
        text = w.evidence_text(self.data, CRASH, "coredumps.txt", "en")
        self.assertTrue(text.startswith("… 0 KB before this left out\n"))
        self.assertTrue(text.endswith("last\n"))
        self.assertNotIn("first", text)

    def test_read_text_never_follows_a_symlinked_folder(self) -> None:
        link = self.data / "cases" / "20261004-000000-crash"
        link.symlink_to(self.data / "cases" / CRASH)
        self.assertIsNone(w.read_text(link, "container.log"))


class Server(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.server = w.Server(
            ("127.0.0.1", 0), w.handler(self.data, "slug", {"127.0.0.1"}, "1.2.3")
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def test_page(self) -> None:
        code, headers, body = self.get("/")
        self.assertEqual(code, 200)
        self.assertIn("frame-ancestors 'self'", headers["Content-Security-Policy"])
        self.assertIn("Crash Guard 1.2.3</footer>", body)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        # Without tab, or with a bare ?, the first view
        for path in ("/", "/?", "/?tab=overview"):
            self.assertIn('<a class="tab active" href="?tab=overview"', self.get(path)[2])

    def test_only_the_own_script_runs(self) -> None:
        csp = self.get("/")[1]["Content-Security-Policy"]
        self.assertNotIn("script-src 'unsafe-inline'", csp)
        script = w.SCRIPT.encode()
        digest = w.base64.b64encode(w.hashlib.sha256(script).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", csp)
        self.assertIn(f"<script>{w.SCRIPT}</script>", self.get("/")[2])

    def test_language_of_home_assistant(self) -> None:
        # The cookie of share/ha-app/ha-lang.js decides; the browser's languages only without it
        self.assertEqual(w.lang_of("a=b; ha_lang=de", "en-US"), "de")
        self.assertEqual(w.lang_of("ha_lang=en", "de-DE,de"), "en")
        self.assertEqual(w.lang_of("ha_lang=fr", "de-DE,de"), "en")
        self.assertEqual(w.lang_of(None, "de-DE,de;q=0.9,en;q=0.8"), "de")
        self.assertEqual(w.lang_of("other=1", "fr,en;q=0.5,de;q=0.4"), "en")
        self.assertIn(
            '<html lang="de">',
            self.get("/", headers={"Cookie": "ha_lang=de", "Accept-Language": "en"})[2],
        )
        self.assertIn(
            '<html lang="en">',
            self.get("/", headers={"Cookie": "ha_lang=en", "Accept-Language": "de"})[2],
        )

    def test_shared_language_script_first(self) -> None:
        shared = w.SHARED_SCRIPT_FILE.read_text(encoding="utf-8")
        self.assertIn("ha_lang", shared)
        self.assertTrue(w.SCRIPT.startswith(shared))

    def test_shared_frame_script_after_the_language(self) -> None:
        # ha-frame.js right after ha-lang.js, before the page's own code, in the one hashed script
        lang = w.SHARED_SCRIPT_FILE.read_text(encoding="utf-8")
        frame = w.FRAME_SCRIPT_FILE.read_text(encoding="utf-8")
        self.assertIn("home-assistant/subscribe-properties", frame)
        self.assertIn("handleSafeArea: true", frame)
        self.assertTrue(w.SCRIPT.startswith(lang + frame))
        page = self.get("/")[2]
        self.assertEqual(page.count("</script>"), 1)
        self.assertIn(f"<script>{w.SCRIPT}</script>", page)
        self.assertIn("viewport-fit=cover", page)

    def test_evidence_as_plain_text(self) -> None:
        code, headers, body = self.get(f"/?case={CRASH}&file=container.log")
        self.assertEqual((code, headers["Content-Type"]), (200, "text/plain; charset=utf-8"))
        self.assertEqual(body, "token=<b>secret</b>\n")
        self.assertEqual(self.get(f"/?case={CRASH}&file=kernel.txt")[0], 404)

    def get(self, path: str, method: str = "GET", headers: dict | None = None):
        request = urllib.request.Request(
            self.url + path,
            method=method,
            headers=headers or {},
            data=b"" if method != "GET" else None,
        )
        try:
            with urllib.request.urlopen(request) as answer:
                return answer.status, dict(answer.headers), answer.read().decode()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, dict(err.headers), err.read().decode()

    def test_no_other_changes(self) -> None:
        for method in ("PUT", "DELETE", "PATCH"):
            code, headers, _ = self.get("/", method)
            self.assertEqual((code, headers.get("Allow")), (405, "GET, POST"), method)

    def test_check_request_needs_the_header(self) -> None:
        self.assertEqual(self.get("/", "POST")[0], 403)
        self.assertEqual(self.get("/", "POST", {"X-Crash-Guard": "other"})[0], 403)
        self.assertFalse((self.data / w.REQUESTS / w.REQUEST).exists())

    def test_check_request_once_per_gap(self) -> None:
        check = {"X-Crash-Guard": "check"}
        self.assertEqual(self.get("/", "POST", check)[0], 202)
        self.assertTrue((self.data / w.REQUESTS / w.REQUEST).is_file())
        # still waiting for the guard service
        self.assertEqual(self.get("/", "POST", check)[0], 429)
        # taken by the guard service, but within the gap
        (self.data / w.REQUESTS / w.REQUEST).unlink()
        self.assertEqual(self.get("/", "POST", check)[0], 429)
        self.assertFalse((self.data / w.REQUESTS / w.REQUEST).exists())
        (self.data / w.REQUESTS / w.REQUESTED).write_text(
            f"{w.time.time() - w.MANUAL_GAP - 1:.0f}\n"
        )
        self.assertEqual(self.get("/", "POST", check)[0], 202)

    def test_check_request_without_its_time(self) -> None:
        # The time cannot be kept: the request still goes to the guard service
        (self.data / w.REQUESTS / f"{w.REQUESTED}.new").mkdir()
        with self.assertLogs(w.LOGGER, "WARNING") as logs:
            self.assertEqual(self.get("/", "POST", {"X-Crash-Guard": "check"})[0], 202)
        self.assertTrue((self.data / w.REQUESTS / w.REQUEST).is_file())
        self.assertIn("Time of the request could not be kept", logs.output[0])

    def test_check_request_never_follows_a_symlink(self) -> None:
        target = self.root / "elsewhere"
        (self.data / w.REQUESTS / w.REQUEST).symlink_to(target)
        self.assertEqual(self.get("/", "POST", {"X-Crash-Guard": "check"})[0], 429)
        self.assertFalse(target.exists())

    def test_app_icon(self) -> None:
        # The store icon, copied into the image; the page links it relative to the ingress path
        # (in the image the checkout is not there; the image's copy is then the one to serve)
        repo = TESTS.parent / "crash_guard/icon.png"
        icon = repo.read_bytes() if repo.exists() else w.APP_ICON
        self.assertTrue(
            icon and icon.startswith(b"\x89PNG"), "icon.png in the image or the checkout"
        )
        w.APP_ICON, saved = icon, w.APP_ICON
        try:
            with urllib.request.urlopen(self.url + "/icon.png") as answer:
                self.assertEqual(
                    (answer.status, answer.headers["Content-Type"], answer.read()),
                    (200, "image/png", icon),
                )
                self.assertEqual(answer.headers["Cache-Control"], "max-age=86400")
            self.assertEqual(self.get("/icon.png", "POST", {"X-Crash-Guard": "check"})[0], 405)
            w.APP_ICON = None
            self.assertEqual(self.get("/icon.png")[0], 404)
        finally:
            w.APP_ICON = saved
        page = self.get("/")
        self.assertIn("img-src 'self'", page[1]["Content-Security-Policy"])
        # With its views as tabs the header shows no icon, like Home Assistant's own pages
        self.assertNotIn("<img", page[2])
        self.assertIn('<h1 class="name">Crash Guard</h1>', page[2])

    def test_other_paths(self) -> None:
        self.assertEqual(self.get("/cases/" + CRASH)[0], 404)
        self.assertEqual(self.get("/../status.json")[0], 404)

    def test_only_the_ingress_proxy(self) -> None:
        self.server.RequestHandlerClass = w.handler(self.data, "slug", {"172.30.32.2"})
        self.assertEqual(self.get("/")[0], 403)
        self.assertEqual(self.get("/", "POST")[0], 403)


class Startup(unittest.TestCase):
    def test_without_the_shared_files(self) -> None:
        # The page still works, unstyled, and the log says what is missing
        missing = Path("/nonexistent/ha.css")
        with (
            unittest.mock.patch.multiple(
                w,
                SHARED_STYLE_FILE=missing,
                SHARED_SCRIPT_FILE=missing.with_name("ha-lang.js"),
                FRAME_SCRIPT_FILE=missing.with_name("ha-frame.js"),
            ),
            self.assertLogs(w.LOGGER, "WARNING") as logs,
        ):
            self.assertEqual((w.shared_style(), w.shared_script()), ("", ""))
        self.assertEqual(
            [line.split(" ")[1] for line in logs.output],
            [
                str(missing),
                str(missing.with_name("ha-lang.js")),
                str(missing.with_name("ha-frame.js")),
            ],
        )

    def test_main(self) -> None:
        # On the ingress port of every address, with the slug of the container's host name and the version
        started = {}

        class FakeServer:
            def __init__(self, address, handler_class) -> None:
                started.update(address=address, handler=handler_class)

            def serve_forever(self) -> None:
                started["serving"] = True

        env = {"HOSTNAME": "4a183770-crash-guard", "APP_VERSION": "2.6.1"}
        with (
            unittest.mock.patch.dict(os.environ, env),
            unittest.mock.patch.object(w, "Server", FakeServer),
            unittest.mock.patch.object(w, "handler", side_effect=lambda *a: a) as handler,
            unittest.mock.patch.object(w.signal, "signal") as on_signal,
            unittest.mock.patch.object(w.logging, "basicConfig"),
        ):
            w.main()
        self.assertEqual(
            started,
            {
                "address": ("0.0.0.0", 8099),
                "serving": True,
                "handler": (w.DATA, "4a183770_crash_guard", {"172.30.32.2"}, "2.6.1"),
            },
        )
        handler.assert_called_once()
        self.assertEqual(on_signal.call_args[0][0], w.signal.SIGTERM)
        with self.assertRaises(SystemExit):
            on_signal.call_args[0][1](w.signal.SIGTERM, None)


if __name__ == "__main__":
    unittest.main()

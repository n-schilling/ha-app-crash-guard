"""Tests for the helper tools the guard service runs: cg-copy.py, cg-direct-hash.py,
cg-lock.py and cg-pfn.py. Run outside the image for the coverage (Linux: they need
O_DIRECT and /proc) and inside it with the web page's tests:
  docker run --rm -v "$PWD/tests:/tests:ro" --entrypoint python3 <image> \
    -m unittest discover -s /tests -p 'test_*.py'
The shell tests in test_app.sh run the same tools as the guard service calls them.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import ModuleType
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
# The checkout's tools when there is one (coverage), else the image's
BIN = next(
    p
    for p in (TESTS.parent / "crash_guard/rootfs/usr/local/bin", Path("/usr/local/bin"))
    if (p / "cg-lock.py").is_file()
)


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), BIN / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


copy_tool = load("cg-copy")
direct = load("cg-direct-hash")
lock = load("cg-lock")
pfn = load("cg-pfn")


class Temp(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Resolved: the tools refuse any path through a symlink
        self.root = Path(os.path.realpath(tmp.name))


def run_main(module: ModuleType, *args: str, stdin: bytes = b"") -> tuple[object, str, str]:
    """Runs a tool's main() as its command line would: (result, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(sys, "argv", [module.__name__, *args]),
        mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin))),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        result = module.main()
    return result, out.getvalue(), err.getvalue()


class Copy(Temp):
    def setUp(self) -> None:
        super().setUp()
        self.src = self.root / "src"
        (self.src / "dir").mkdir(parents=True)
        self.file = self.src / "dir" / "plain.txt"
        self.file.write_text("plain\n")
        os.utime(self.file, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        self.out = self.root / "out"
        self.out.mkdir()

    def copy(self, *args: str) -> tuple[object, str]:
        result, out, err = run_main(copy_tool, *args)
        return result, out + err

    def test_a_regular_file_with_its_time(self) -> None:
        self.assertEqual(self.copy(str(self.file), str(self.out / "a")), (0, ""))
        self.assertEqual((self.out / "a").read_text(), "plain\n")
        self.assertEqual((self.out / "a").stat().st_mtime_ns, 1_700_000_000_000_000_000)
        self.assertEqual((self.out / "a").stat().st_mode & 0o007, 0, "never readable by others")

    def test_refusals_print_nothing(self) -> None:
        (self.src / "link.txt").symlink_to(self.file)
        (self.src / "linkdir").symlink_to(self.src / "dir")
        os.mkfifo(self.src / "fifo")
        os.link(self.file, self.src / "hard.txt")
        for args in (
            (str(self.src / "link.txt"),),  # a symlink as the file
            (str(self.src / "linkdir" / "plain.txt"),),  # a symlinked folder on the way
            (f"{self.src}/dir/../dir/plain.txt",),  # ..
            ("dir/plain.txt",),  # not absolute
            ("/",),  # no file at all
            (str(self.src / "missing"),),
            (str(self.src / "dir"),),  # a folder
            (str(self.src / "fifo"),),  # a FIFO, without blocking
            ("--single-link", str(self.file)),  # a file with a second name
            ("--max", "3", str(self.file)),
        ):  # larger than --max
            self.assertEqual(self.copy(*args, str(self.out / "x")), (1, ""), args)
            self.assertFalse((self.out / "x").exists(), args)
        # A wrong call: argparse says why, nothing is copied
        self.assertEqual(self.copy("--max", "x", str(self.file), str(self.out / "x"))[0], 1)
        self.assertFalse((self.out / "x").exists())

    def test_an_existing_target_is_kept(self) -> None:
        (self.out / "a").write_text("kept")
        self.assertEqual(self.copy(str(self.file), str(self.out / "a")), (1, ""))
        self.assertEqual((self.out / "a").read_text(), "kept")
        (self.out / "link").symlink_to(self.out / "a")
        self.assertEqual(self.copy(str(self.file), str(self.out / "link")), (1, ""))
        self.assertEqual((self.out / "a").read_text(), "kept")

    def test_max_and_tail(self) -> None:
        log = self.src / "long.log"
        log.write_text("".join(f"{i}\n" for i in range(1, 1001)))
        self.assertEqual(
            self.copy("--max", str(log.stat().st_size), str(log), str(self.out / "max")), (0, "")
        )
        self.assertEqual((self.out / "max").read_bytes(), log.read_bytes())
        self.assertEqual(self.copy("--tail", "13", str(log), str(self.out / "tail")), (0, ""))
        self.assertEqual((self.out / "tail").read_text(), "998\n999\n1000\n")
        self.assertEqual(self.copy("--tail", "100000", str(log), str(self.out / "whole")), (0, ""))
        self.assertEqual((self.out / "whole").read_bytes(), log.read_bytes())


class DirectHash(Temp):
    def hashes(self, *paths: str) -> list[str]:
        result, out, err = run_main(direct, stdin=b"".join(p.encode() + b"\0" for p in paths))
        self.assertEqual((result, err), (0, ""))
        return out.splitlines()

    def test_like_sha256sum(self) -> None:
        files = {
            "empty": b"",
            "small": b"x" * 5000,
            "chunk": b"c" * direct.CHUNK,
            "more": os.urandom(direct.CHUNK + 4097),
        }
        for name, content in files.items():
            (self.root / name).write_bytes(content)
        got = self.hashes(*(str(self.root / n) for n in files))
        self.assertEqual(
            got, [f"{hashlib.sha256(c).hexdigest()}  {self.root / n}" for n, c in files.items()]
        )

    def test_only_regular_files_on_plain_paths(self) -> None:
        (self.root / "dir").mkdir()
        (self.root / "dir" / "a").write_text("a")
        (self.root / "link").symlink_to(self.root / "dir" / "a")
        (self.root / "linkdir").symlink_to(self.root / "dir")
        os.mkfifo(self.root / "fifo")
        self.assertEqual(
            self.hashes(
                str(self.root / "link"),
                str(self.root / "linkdir" / "a"),
                str(self.root / "dir"),
                str(self.root / "fifo"),
                str(self.root / "missing"),
                "/dev/null",
                f"{self.root}/dir/../dir/a",
                "dir/a",
                "/",
                "",
                str(self.root / "dir" / "a"),
            ),
            [f"{hashlib.sha256(b'a').hexdigest()}  {self.root / 'dir' / 'a'}"],
        )


class Lock(Temp):
    """cg-lock.py against a fake device tree, boot partition and dtc."""

    def setUp(self) -> None:
        super().setUp()
        dt, self.boot, work, bin_dir = (self.root / n for n in ("dt", "boot", "work", "bin"))
        (dt / "reserved-memory").mkdir(parents=True)
        (dt / "compatible").write_bytes(b"raspberrypi,5-model-b\0brcm,bcm2712\0")
        (dt / "reserved-memory" / "#address-cells").write_bytes(b"\0\0\0\2")
        (dt / "reserved-memory" / "#size-cells").write_bytes(b"\0\0\0\1")
        for slot in ("slot-A", "slot-B"):
            (self.boot / slot / "overlays").mkdir(parents=True)
        (self.boot / "slot-A" / "overlays" / "badram-custom.dtbo").write_bytes(b"not ours")
        self.original = "disable_splash=1\nos_prefix=slot-A/\ndtoverlay=vc4-kms-v3d\n[all]\n"
        self.config = self.boot / "config.txt"
        self.config.write_text(self.original)
        # dtc compiles the source in the image (test_app.sh checks its output); here a stand-in
        # that keeps the source as the overlay, or fails like dtc on a bad source
        bin_dir.mkdir()
        dtc = bin_dir / "dtc"
        dtc.write_text(
            '#!/bin/sh\n[ -e "$CG_DTC_FAILS" ] && { echo "dtc: syntax error" >&2; exit 1; }\n'
            'while [ "$#" -gt 1 ]; do [ "$1" = -o ] && out=$2; shift; done\ncp "$1" "$out"\n'
        )
        dtc.chmod(0o755)
        self.dtc_fails = self.root / "dtc_fails"
        env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "CG_DTC_FAILS": str(self.dtc_fails),
        }
        for patch in (
            mock.patch.dict(os.environ, env),
            mock.patch.multiple(
                lock,
                BOOT=str(self.boot),
                CONFIG=str(self.config),
                DT=str(dt),
                DT_RESERVED=str(dt / "reserved-memory"),
                WORK=str(work),
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.dt = dt

    def lock(self, *args: str) -> dict:
        result, out, err = run_main(lock, *args)
        self.assertEqual((result, err), (None, ""))
        return json.loads(out)

    def overlays(self, slot: str = "slot-A") -> list[str]:
        return sorted(os.listdir(self.boot / slot / "overlays"))

    def test_render(self) -> None:
        st = self.lock("render", "badram-1cc447", "200000", "1cc400000")
        source = Path(st["path"]).read_text()
        self.assertEqual(st["sha256"], hashlib.sha256(source.encode()).hexdigest())
        self.assertIn('compatible = "brcm,bcm2712";', source)
        self.assertIn('target-path = "/reserved-memory";', source)
        self.assertIn("2048 KiB each", source)
        # Two address cells, one size cell; each block its node with no-map
        self.assertIn(
            "badram@1cc400000 {\n\t\t\t\treg = <0x1 0xcc400000 0x200000>;\n\t\t\t\tno-map;", source
        )

    def test_check_before_install_writes_nothing(self) -> None:
        st = self.lock("check", "badram-1cc447", "200000", "1cc400000")
        self.assertEqual(
            st,
            {
                "active": False,
                "config": False,
                "slot": "slot-A",
                "slot_overlay": False,
                "other_overlay": False,
                "changed": False,
                "ready": False,
            },
        )
        self.assertEqual(self.config.read_text(), self.original)

    def test_install_once_into_both_slots(self) -> None:
        st = self.lock("install", "badram-1cc447", "200000", "1cc400000")
        self.assertEqual(
            [
                st[k]
                for k in ("changed", "config", "slot_overlay", "other_overlay", "ready", "active")
            ],
            [True, True, True, True, True, False],
        )
        self.assertEqual(
            self.config.read_text(),
            self.original + f"[all]\n{lock.MARKER}\ndtoverlay=badram-1cc447\n",
        )
        self.assertEqual(self.overlays("slot-B"), ["badram-1cc447.dtbo"])
        installed = self.config.read_text()
        self.assertFalse(self.lock("install", "badram-1cc447", "200000", "1cc400000")["changed"])
        self.assertEqual(self.config.read_text(), installed)
        (self.dt / "reserved-memory" / "badram@1cc400000").mkdir()
        self.assertTrue(self.lock("check", "badram-1cc447", "200000", "1cc400000")["active"])

    def test_install_without_a_final_newline_or_the_other_slot(self) -> None:
        self.config.write_text("os_prefix=slot-B\n[all]")
        (self.boot / "slot-A" / "overlays" / "badram-custom.dtbo").unlink()
        (self.boot / "slot-A" / "overlays").rmdir()
        st = self.lock("install", "badram-1cc447", "200000", "1cc400000")
        self.assertEqual(
            [st[k] for k in ("slot", "slot_overlay", "other_overlay", "ready")],
            ["slot-B", True, False, True],
        )
        self.assertEqual(
            self.config.read_text(),
            f"os_prefix=slot-B\n[all]\n[all]\n{lock.MARKER}\ndtoverlay=badram-1cc447\n",
        )
        self.config.write_text("[all]\n")
        st = self.lock("check", "badram-1cc447", "200000", "1cc400000")
        self.assertEqual((st["slot"], st["slot_overlay"], st["other_overlay"]), ("", False, None))

    def test_new_pages_replace_the_old_lock(self) -> None:
        self.lock("install", "badram-1cc447", "200000", "1cc400000")
        st = self.lock("install", "badram-1cc447-2000", "200000", "2000000", "1cc400000")
        self.assertEqual(self.overlays(), ["badram-1cc447-2000.dtbo", "badram-custom.dtbo"])
        self.assertEqual(
            self.config.read_text(),
            self.original + f"[all]\n{lock.MARKER}\ndtoverlay=badram-1cc447-2000\n",
        )
        self.assertEqual((st["changed"], st["ready"]), (True, True))
        self.assertEqual(list(self.boot.glob("*crash-guard*")), [], "no temporary file left")
        # The blocks in address order
        source = Path(
            self.lock("render", "badram-1cc447-2000", "200000", "2000000", "1cc400000")["path"]
        ).read_text()
        self.assertLess(source.index("badram@2000000"), source.index("badram@1cc400000"))

    def test_a_lock_of_an_older_version_under_its_marker(self) -> None:
        old = "# Crash Guard: defekte RAM-Bereiche sperren (nicht entfernen)"
        # Written like the marker of today, with its own [all] before it
        self.config.write_text(
            self.original + f"[all]\n{old}\ndtoverlay=badram-1cc447\nhdmi_safe=1\n"
        )
        self.lock("install", "badram-1cc447-2000", "200000", "1cc400000", "2000000")
        self.assertEqual(
            self.config.read_text(),
            self.original + f"[all]\n{old}\ndtoverlay=badram-1cc447-2000\nhdmi_safe=1\n",
        )
        self.assertEqual(self.lock("remove"), {"changed": True, "active": False, "config": False})
        self.assertEqual(self.config.read_text(), self.original + "hdmi_safe=1\n")

    def test_remove_only_its_own(self) -> None:
        self.lock("install", "badram-1cc447", "200000", "1cc400000")
        (self.dt / "reserved-memory" / "badram@1cc400000").mkdir()
        self.assertEqual(self.lock("remove"), {"changed": True, "active": True, "config": False})
        self.assertEqual(self.config.read_text(), self.original)
        self.assertEqual(self.overlays(), ["badram-custom.dtbo"])
        self.assertEqual(self.overlays("slot-B"), [])
        self.assertEqual(self.lock("remove"), {"changed": False, "active": True, "config": False})
        (self.boot / "slot-B" / "overlays").rmdir()
        (self.boot / "slot-B").rmdir()
        (self.dt / "reserved-memory" / "badram@1cc400000").rmdir()
        self.assertEqual(self.lock("remove"), {"changed": False, "active": False, "config": False})

    def test_errors_as_json(self) -> None:
        self.assertTrue(
            self.lock("install", "vc4-kms-v3d", "200000", "1cc400000")["error"].startswith(
                "invalid lock"
            )
        )
        self.assertTrue(
            self.lock("install", "badram-1cc447", "200000")["error"].startswith("invalid lock")
        )
        self.dtc_fails.touch()
        self.assertIn("dtc", self.lock("install", "badram-1cc447", "200000", "1cc400000")["error"])
        self.dtc_fails.unlink()
        self.config.unlink()
        self.assertIn(
            "config.txt", self.lock("check", "badram-1cc447", "200000", "1cc400000")["error"]
        )
        self.assertIn("config.txt", self.lock("remove")["error"])
        self.assertEqual(
            self.overlays(), ["badram-custom.dtbo"], "nothing removed without config.txt"
        )
        (self.dt / "compatible").unlink()
        self.assertIn(
            "compatible", self.lock("render", "badram-1cc447", "200000", "1cc400000")["error"]
        )


class Pages(Temp):
    """cg-pfn.py with a fake Docker layer; the drive's copy of a file is faked
    where a test needs it to differ from the page cache."""

    def setUp(self) -> None:
        super().setUp()
        self.layers = self.root / "overlay2"
        self.layer = self.layers / ("a" * 64) / "diff"
        (self.layer / "usr").mkdir(parents=True)
        patch = mock.patch.object(pfn, "LAYERS", f"{self.layers}/")
        patch.start()
        self.addCleanup(patch.stop)
        sleep = mock.patch.object(pfn.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        self.log = self.root / "badpages.log"

    def file(self, name: str, content: bytes) -> str:
        path = self.layer / "usr" / name
        path.write_bytes(content)
        return str(path)

    def run_pfn(self, *lines: str) -> tuple[str, list[str]]:
        mismatch = self.root / "cache.mismatch"
        mismatch.write_text("".join(f"{line}\n" for line in lines))
        _, out, _ = run_main(pfn, str(mismatch), str(self.log), "check")
        return out.strip(), self.log.read_text().splitlines() if self.log.exists() else []

    def test_only_regular_layer_files(self) -> None:
        a = self.file("a.so", b"x")
        (self.layer / "usr" / "link.so").symlink_to(a)
        (self.layer / "via").symlink_to(self.layer / "usr")
        os.mkfifo(self.layer / "usr" / "fifo.so")
        outside = self.root / "outside.so"
        outside.write_text("x")
        fd = pfn.open_layer_file(a)
        self.assertIsNotNone(fd)
        os.close(fd)
        for path in (
            str(outside),
            f"{self.layer}/../../../outside.so",
            str(self.layer / "usr" / "link.so"),
            str(self.layer / "via" / "a.so"),
            str(self.layer / "usr"),
            str(self.layer / "usr" / "fifo.so"),
            str(self.layer / "usr" / "missing.so"),
        ):
            self.assertIsNone(pfn.open_layer_file(path), path)

    def test_reads_the_drive_through_the_open_file(self) -> None:
        content = os.urandom(3 * pfn.PAGE + 100)
        fd = os.open(self.file("a.so", content), os.O_RDONLY)
        try:
            self.assertEqual(pfn.direct_read(fd, len(content)), content)
        finally:
            os.close(fd)

    def test_physical_address_from_the_pagemap(self) -> None:
        # Bits 0-54 the frame, 55-62 flags (soft-dirty, exclusive, ...), 63 "in RAM"
        frame = (1 << 54) | 0x1CC447
        entries = struct.pack("QQ", (0x1FF << 55) | frame, 0x1CC447)  # in RAM, swapped out
        pagemap = io.BytesIO(entries)
        self.assertEqual(pfn.pfn_of(0, pagemap), frame)
        self.assertEqual(pfn.pfn_of(pfn.PAGE + 5, pagemap), 0)
        self.assertEqual(pfn.bitflips(b"\x00\xff", b"\x01\x0f"), 5)

    def test_nothing_differs(self) -> None:
        a = self.file("a.so", os.urandom(2 * pfn.PAGE))
        empty = self.file("empty.so", b"")
        self.assertEqual(
            self.run_pfn(f"{a} 1 2", "", f"{empty} 1 2", "/etc/hostname 1 2"),
            ("pages=0 skipped=0", []),
        )

    def test_a_differing_page_is_logged(self) -> None:
        cached = os.urandom(2 * pfn.PAGE + 10)
        drive = bytearray(cached)
        drive[pfn.PAGE + 7] ^= 0b101  # two bits flipped in the second page
        a = self.file("a.so", cached)
        with mock.patch.object(pfn, "direct_read", return_value=bytes(drive)):
            out, log = self.run_pfn(f"{a} 1 2")
        self.assertEqual(out, "pages=1 skipped=0")
        self.assertEqual(len(log), 1)
        # Without CAP_SYS_ADMIN the kernel hides the frame (pfn=unknown); the image runs the test as root
        self.assertRegex(
            log[0],
            r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} check "
            r"(pfn=0x[0-9a-f]+ phys=0x[0-9a-f]+000|pfn=unknown phys=unknown) "
            rf"bits=2 variants=1/5 page=1 {a}$",
        )

    def test_an_unreadable_file_is_skipped(self) -> None:
        a, b = self.file("a.so", b"a" * 10), self.file("b.so", b"b" * 10)
        with mock.patch.object(pfn, "direct_read", side_effect=[OSError("gone"), b"B" * 10]):
            out, log = self.run_pfn(f"{a} 1 2", f"{b} 1 2")
        self.assertEqual((out, len(log)), ("pages=1 skipped=1", 1))
        self.assertTrue(log[0].endswith(f"page=0 {b}"))

    def test_only_its_own_files(self) -> None:
        mismatch = self.root / "cache.mismatch"
        mismatch.write_text("")
        (self.root / "link.mismatch").symlink_to(mismatch)
        with self.assertRaises(OSError):
            run_main(pfn, str(self.root / "link.mismatch"), str(self.log), "check")
        (self.root / "link.log").symlink_to(self.root / "elsewhere")
        with self.assertRaises(OSError):
            run_main(pfn, str(mismatch), str(self.root / "link.log"), "check")
        self.assertFalse((self.root / "elsewhere").exists())
        os.mkfifo(self.root / "fifo")
        with self.assertRaises(SystemExit) as stop:
            run_main(pfn, str(self.root / "fifo"), str(self.log), "check")
        self.assertEqual(str(stop.exception), "mismatch file is not a regular file")


class Commands(unittest.TestCase):
    def test_each_tool_runs_as_a_command(self) -> None:
        # The guard service starts them with python3 and their path; a broken import shows only here
        for tool, args in (("cg-copy", ["--bad"]), ("cg-lock", ["remove"])):
            run = subprocess.run(
                [sys.executable, str(BIN / f"{tool}.py"), *args],
                capture_output=True,
                text=True,
                env={**os.environ, "CG_BOOT": "/nonexistent"},
                check=False,
                timeout=30,
            )
            self.assertNotIn("Traceback", run.stderr, tool)


if __name__ == "__main__":
    unittest.main()

# GENERATED COPY of ~/outreach-standard/outreach_testkit.py. Do not edit. canonical-sha256: 4559e235132a637ef2daa77b3030c5a71d179b540298943af277e885b69b3118
"""Shared test harness for the five outreach tools. Vendored by sync.py, like drafting_standard.py.

Canonical source: ~/outreach-standard/outreach_testkit.py

NoSideEffects sandboxes a test so it cannot touch real data or reach the network:
- Every module-level Path that points under the repo's real data/ directory (outbox, sent or
  emailed log, seen file, slack_msgs) is patched to the same relative path under a fresh
  TemporaryDirectory. A regression that enqueues writes there, never to the real outbox.
- SMTP, IMAP, requests, and subprocess.run raise if called.
- tearDown checks, from stat alone, that nothing under the real data/ changed. File contents
  are never read.

ParityTest checks that every vendored file in the repo carries the sha256 of its own body and,
when ~/outreach-standard exists, matches the canonical file byte for byte.

The repo is the directory this file sits in, so the vendored copy needs no configuration.
"""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent
REAL_DATA = REPO / "data"
CANONICAL_DIR = Path.home() / "outreach-standard"
VENDORED = ("drafting_standard.py", "outreach_testkit.py")
OUTBOUND = ("smtplib.SMTP_SSL", "smtplib.SMTP", "imaplib.IMAP4_SSL",
            "requests.post", "requests.get", "subprocess.run")


def mtimes(root: Path) -> dict:
    """(mtime_ns, size) of every entry under root, from stat alone."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            st = os.stat(path)
            out[path] = (st.st_mtime_ns, st.st_size)
    return out


class NoSideEffects(unittest.TestCase):
    def setUp(self):
        self._real = REAL_DATA
        self._real_before = mtimes(self._real)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sandbox = Path(tmp.name)
        real = self._real.resolve()
        for mod in list(sys.modules.values()):
            src = getattr(mod, "__file__", None)
            if not src or mod.__name__ == __name__ or Path(src).name.startswith("test_") \
                    or Path(src).resolve().parent != REPO:
                continue
            for name, value in list(vars(mod).items()):
                if not isinstance(value, Path):
                    continue
                try:
                    rel = value.resolve().relative_to(real)
                except ValueError:
                    continue
                patcher = mock.patch.object(mod, name, self.sandbox / rel)
                patcher.start()
                self.addCleanup(patcher.stop)
        boom = AssertionError("outbound call attempted in a test")
        for target in OUTBOUND:
            patcher = mock.patch(target, side_effect=boom)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.assertEqual(self._real_before, mtimes(self._real), "real data/ changed during a test")


class ParityTest(unittest.TestCase):
    def test_vendored_copies_are_unedited(self):
        for name in VENDORED:
            header, body = (REPO / name).read_text().split("\n", 1)
            self.assertIn(hashlib.sha256(body.encode()).hexdigest(), header, f"{name} was hand-edited")
            canonical = CANONICAL_DIR / name
            if canonical.exists():
                self.assertEqual(canonical.read_text(), body, f"{name} drifted, run ~/outreach-standard/sync.py")

"""Test suite for core.safe_write and core.text_codec."""

import builtins
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import safe_write, text_codec  # noqa: E402


class BusyFileReadTests(unittest.TestCase):
    def setUp(self):
        self.path = str(Path(tempfile.mkdtemp()) / "server.json")
        with open(self.path, "wb") as f:
            f.write(b"hello")
        patch = mock.patch.object(safe_write.time, "sleep")      # so nothing really waits
        self.sleep = patch.start()
        self.addCleanup(patch.stop)

    def failing(self, real, times):
        """Return a callable that raises PermissionError for the first `times` calls."""
        counter = [0]

        def wrapper(*args, **kwargs):
            if counter[0] < times:
                counter[0] += 1
                raise PermissionError(13, "Permission denied")
            return real(*args, **kwargs)

        return wrapper

    def test_a_read_waits_for_another_save(self):
        with mock.patch.object(
            builtins, "open", self.failing(open, 2)
        ):
            got = text_codec.read(self.path)
        self.assertEqual(got, ("hello", "utf-8"))
        self.assertEqual(self.sleep.call_count, 2)

    def test_a_backup_copy_waits_too(self):
        with mock.patch.object(
            safe_write.shutil, "copy2", self.failing(safe_write.shutil.copy2, 2)
        ):
            bak = safe_write.backup(self.path)
        self.assertEqual(Path(bak).read_bytes(), b"hello")

    def test_a_file_that_stays_busy_is_said_in_plain_words(self):
        with mock.patch.object(
            safe_write.shutil, "copy2", self.failing(safe_write.shutil.copy2, 99)
        ):
            with self.assertRaisesRegex(
                safe_write.FileBusy, "another program is holding the file"
            ):
                safe_write.backup(self.path)

    def test_other_errors_are_not_retried(self):
        action = mock.Mock(side_effect=OSError(28, "No space left on device"))
        with self.assertRaises(OSError):
            safe_write.patient(self.path, action)
        self.assertEqual(action.call_count, 1)

        action.reset_mock()
        action.side_effect = FileNotFoundError
        with self.assertRaises(FileNotFoundError):
            safe_write.patient(self.path, action)
        self.assertEqual(action.call_count, 1)


if __name__ == "__main__":
    unittest.main()

"""Hermetic cross-platform filename safety checks."""
import unittest

from core.safe_names import safe_filename


class TestPortableFilenames(unittest.TestCase):
    def test_windows_device_names_are_never_valid_export_names(self) -> None:
        for name in ("CON", "nul.json", "PRN", "aux.txt", "com1", "LPT9.json"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    safe_filename(name)

    def test_similar_ordinary_names_remain_valid(self) -> None:
        for name in ("config.json", "com10", "lpt0.json", "my-nul", "auxiliary"):
            with self.subTest(name=name):
                self.assertEqual(safe_filename(name), name)


if __name__ == "__main__":
    unittest.main()

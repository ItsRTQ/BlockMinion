import unittest
from unittest.mock import patch

from mod_orchestra import doctor, feedback


class DoctorBlockbench(unittest.TestCase):
    def test_optional_desktop_outside_path_and_missing(self):
        for executable in ("/apps/Blockbench/Blockbench.exe", None):
            with (
                self.subTest(executable=executable),
                patch.object(feedback, "find_blockbench", return_value=executable) as finder,
                patch.object(doctor.shutil, "which", return_value=None),
                patch.object(doctor, "_version"),
                patch.object(doctor, "_schema_status"),
                patch.object(doctor, "_staging_status"),
                patch.object(doctor, "_wrapper_status"),
            ):
                result = doctor.inspect()["blockbench"]
                finder.assert_called_once_with()
                self.assertEqual(result["executable"], executable)
                self.assertIn("Optional", result["note"])
                self.assertIn(".bbmodel", result["note"])

    def test_desktop_finder_falls_back_to_path(self):
        with (
            patch.object(feedback.Path, "exists", return_value=False),
            patch.object(doctor.shutil, "which", return_value="/tools/blockbench") as which,
        ):
            self.assertEqual(feedback.find_blockbench(), "/tools/blockbench")
            which.assert_called_once_with("blockbench")

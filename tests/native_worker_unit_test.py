"""Compile and run pure native policy checks without a Linux worker fixture."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


COMPILER = os.environ.get("CC", "cc")


@unittest.skipUnless(shutil.which(COMPILER), "host C compiler required")
class NativeWorkerUnitTests(unittest.TestCase):
    def test_pure_job_and_path_policy(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="couchroot-native-unit-") as tmp:
            binary = Path(tmp) / "policy-test"
            subprocess.run(
                [
                    COMPILER,
                    "-std=c99",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-I",
                    str(root / "agent/native-worker"),
                    str(root / "tests/native_worker_policy_test.c"),
                    "-o",
                    str(binary),
                ],
                check=True,
                timeout=10,
            )
            subprocess.run([binary], check=True, timeout=5)

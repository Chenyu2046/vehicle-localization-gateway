import tempfile
import unittest
from pathlib import Path

from tools.check_limits import limits


class TestDeploymentLimits(unittest.TestCase):
    def test_unified_cgroup(self):
        with tempfile.TemporaryDirectory() as folder:
            group = Path(folder)
            (group / "cpu.max").write_text("200000 100000\n")
            (group / "memory.max").write_text("4294967296\n")
            self.assertEqual(limits(group), {
                "cgroup_version": 2, "cpu_quota": 2, "memory_limit_bytes": 4294967296})
            (group / "cpu.max").write_text("max 100000\n")
            (group / "memory.max").write_text("max\n")
            self.assertIsNone(limits(group)["cpu_quota"])
            self.assertIsNone(limits(group)["memory_limit_bytes"])

    def test_legacy_cgroup(self):
        with tempfile.TemporaryDirectory() as folder:
            group = Path(folder)
            (group / "cpu,cpuacct").mkdir()
            (group / "memory").mkdir()
            (group / "cpu,cpuacct/cpu.cfs_quota_us").write_text("200000\n")
            (group / "cpu,cpuacct/cpu.cfs_period_us").write_text("100000\n")
            (group / "memory/memory.limit_in_bytes").write_text("4294967296\n")
            self.assertEqual(limits(group), {
                "cgroup_version": 1, "cpu_quota": 2, "memory_limit_bytes": 4294967296})

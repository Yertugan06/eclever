import unittest

from host_gate import CASES, docker_command


class GateConfigurationTests(unittest.TestCase):
    def test_every_container_uses_gvisor_and_limits(self):
        command = docker_command("synthetic-case", "python@sha256:example")
        for flag in (
            "--runtime=runsc", "--network=none", "--read-only",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=10m,mode=1777",
            "--memory=128m", "--memory-swap=128m", "--pids-limit=32",
            "--cpus=1", "--ulimit=cpu=2:2", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pull=never",
        ):
            self.assertIn(flag, command)
        self.assertFalse(any(arg.startswith("--mount") or arg.startswith("--volume") for arg in command))

    def test_normal_check_follows_hostile_suite(self):
        self.assertEqual(CASES[0][0], "normal_before")
        self.assertEqual(CASES[-1][0], "normal_after")
        self.assertGreaterEqual(len(CASES), 12)


if __name__ == "__main__":
    unittest.main()

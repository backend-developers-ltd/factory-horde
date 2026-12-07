"""How the runner uses Docker: one network per workload, and only its own containers."""

import io
import json
import sys
import uuid
from typing import cast

from ..app import Runner, RunnerBusy
from ..sandbox import ISOLATED_GATEWAY
from ..settings import Settings
from .harness import IMAGE, QUESTION, RunnerCase, wait_for


class SandboxTests(RunnerCase):
    def test_each_workload_gets_its_own_internal_network_with_only_the_proxy(self):
        self.start()
        self.take_turn(self.turn_path(), self.conversation())
        sandbox = self.runner.sandbox
        network = sandbox.name("turn", self.conversation_id, "net")
        calls = self.calls()
        create = ["network", "create", "--internal", "--opt", ISOLATED_GATEWAY, "--label", sandbox.label, network]
        connect = ["network", "connect", "--alias", "inference-proxy", network, sandbox.proxy]
        [run] = self.workload_runs("/usr/local/bin/factory-horde-interview")
        self.assertLess(calls.index(create), calls.index(connect))
        self.assertLess(calls.index(connect), calls.index(run))
        self.assertEqual(run[run.index("--network") + 1], network)
        self.assertGreater(calls.index(["network", "rm", network]), calls.index(run))

    def test_workloads_at_the_same_time_never_share_a_network(self):
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.plan("turn", files={"/output/reply.json": QUESTION}, sleep=1)
        self.start(max_builds=2)
        builds = [self.build(), self.build()]
        path = self.turn_path()
        self.assertEqual(self.call("POST", path, self.conversation())[0], 202)
        wait_for(lambda: len([call for call in self.calls() if call[0] == "run" and "--detach" not in call]) == 3)
        networks = [
            call[call.index("--network") + 1] for call in self.calls() if call[0] == "run" and "--detach" not in call
        ]
        self.assertEqual(len(set(networks)), 3)
        wait_for(lambda: self.call("GET", f"{path}/latest")[1]["status"] != "running")
        for build_id in builds:
            self.call("DELETE", f"/builds/{build_id}")

    def test_second_runner_on_the_same_data_touches_nothing(self):
        self.start()
        before = len(self.calls())
        second = Runner(Settings(image=IMAGE, data=self.root / "data"))
        with self.assertRaises(RunnerBusy):
            second.start()
        second.stop()
        self.assertEqual(len(self.calls()), before)

    def test_cleanup_only_looks_at_its_own_runner(self):
        self.start()
        own = f"label={self.runner.sandbox.label}"
        cleanups = [call for call in self.calls() if call[:2] in (["ps", "--all"], ["network", "ls"])]
        self.assertTrue(cleanups)
        self.assertTrue(all(call[-1] == own for call in cleanups))
        other = Settings(image=IMAGE, data=self.root / "other-data")
        self.assertNotEqual(other.owner, self.runner.settings.owner)
        self.assertTrue(
            self.runner.sandbox.name("build", str(uuid.uuid4())).startswith(f"fh-runner-{self.runner.settings.owner}-")
        )

    def test_build_with_a_key_runs_behind_a_proxy_of_its_own_holding_it(self):
        token = "customer-token-7f3a"
        self.start()
        build_id = self.build(api_key=f"  {token}\n")
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        sandbox = self.runner.sandbox
        container = sandbox.name("build", build_id)
        proxy, network = f"{container}-proxy", f"{container}-net"
        calls = self.calls()
        [start] = [call for call in calls if call[0] == "run" and "--detach" in call and proxy in call]
        connect = ["network", "connect", "--alias", "inference-proxy", network, proxy]
        [run] = self.workload_runs("/usr/local/bin/factory-horde-factory")
        self.assertLess(calls.index(start), calls.index(connect))
        self.assertLess(calls.index(connect), calls.index(run))
        self.assertNotIn(["network", "connect", "--alias", "inference-proxy", network, sandbox.proxy], calls)
        self.assertEqual((self.fake / f"token-{proxy}").read_text(), token)
        self.assertGreater(calls.index(["rm", "--force", proxy]), calls.index(run))
        self.assertTrue((self.fake / f"removed-{proxy}").exists())
        self.assertFalse(any(token in argument for call in calls for argument in call))
        self.assertNotIn(token, (self.root / "data" / "builds" / build_id / "status.json").read_text())
        self.assertNotIn(token, json.dumps(self.call("GET", f"/builds/{build_id}")[1]))
        output = cast(io.StringIO, sys.stdout).getvalue()
        self.assertNotIn(token, output)
        self.assertIn('"paid_by": "customer"', output)

    def test_build_without_a_key_uses_the_shared_proxy(self):
        self.start()
        build_id = self.build()
        self.wait_until_finished(build_id)
        sandbox = self.runner.sandbox
        network = sandbox.name("build", build_id, "net")
        self.assertIn(["network", "connect", "--alias", "inference-proxy", network, sandbox.proxy], self.calls())
        self.assertEqual(
            [call for call in self.calls() if call[0] == "run" and "--detach" in call and sandbox.proxy not in call], []
        )
        self.assertIn('"paid_by": "runner"', cast(io.StringIO, sys.stdout).getvalue())

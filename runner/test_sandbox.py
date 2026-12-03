"""How the runner uses Docker: one network per workload, and only its own containers."""

import threading
import uuid

from .app import Runner, RunnerBusy
from .harness import IMAGE, QUESTION, RunnerCase, wait_for
from .sandbox import ISOLATED_GATEWAY
from .settings import Settings


class SandboxTests(RunnerCase):
    def test_each_workload_gets_its_own_internal_network_with_only_the_proxy(self):
        self.start()
        self.call("POST", self.turn_path(), self.conversation())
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
        turn = threading.Thread(target=self.call, args=("POST", self.turn_path(), self.conversation()))
        turn.start()
        wait_for(lambda: len([call for call in self.calls() if call[0] == "run" and "--detach" not in call]) == 3)
        networks = [
            call[call.index("--network") + 1] for call in self.calls() if call[0] == "run" and "--detach" not in call
        ]
        self.assertEqual(len(set(networks)), 3)
        turn.join()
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

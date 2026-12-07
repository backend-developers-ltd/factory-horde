"""How the runner uses Docker: one network per workload, its proxies, and only its own containers."""

import hashlib
import io
import json
import sys
import uuid
from typing import cast
from unittest.mock import patch

from .. import sandbox as sandbox_module
from ..app import Runner, RunnerBusy
from ..sandbox import API_KEY_PROXY, ISOLATED_GATEWAY, NO_ICC, SUBSCRIPTION_PROXY
from ..settings import Settings
from .harness import IMAGE, QUESTION, RunnerCase, wait_for

FACTORY = "/usr/local/bin/factory-horde-factory"
KEY = "sk-ant-api03-dummy-customer-key"
TOKEN = "sk-ant-oat01-dummy-subscription-token"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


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
        wait_for(lambda: len([call for call in self.calls() if call[0] == "run" and "--interactive" not in call]) == 3)
        networks = [
            call[call.index("--network") + 1]
            for call in self.calls()
            if call[0] == "run" and "--interactive" not in call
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

    def test_shared_proxy_gets_the_runners_token_on_stdin_on_the_egress_network(self):
        self.start()
        self.take_turn(self.turn_path(), self.conversation())
        self.assertEqual(self.wait_until_finished(self.build())["status"], "completed")
        sandbox = self.runner.sandbox
        calls = self.calls()
        create = ["network", "create", "--label", sandbox.label, "--opt", NO_ICC, sandbox.egress]
        [start] = [call for call in calls if call[0] == "run" and sandbox.proxy in call]
        self.assertLess(calls.index(create), calls.index(start))
        self.assertEqual(start[start.index("--network") + 1], sandbox.egress)
        self.assertIn(f"{SUBSCRIPTION_PROXY.caddyfile}:/etc/caddy/Caddyfile:ro", start)
        self.assertEqual(self.proxy_record(sandbox.proxy), {"sha256": sha256("runner-token"), "exposed": False})
        self.assertFalse(any("runner-token" in argument for call in calls for argument in call))
        self.assertFalse((self.fake / "token-variable-seen").exists())

    def test_build_with_a_key_runs_behind_a_proxy_of_its_own_holding_it(self):
        self.start()
        sandbox = self.runner.sandbox
        # A subscription token runs the shared proxy's Caddyfile with its variable; any other key, the API key's.
        for key, kind in [(TOKEN, SUBSCRIPTION_PROXY), (KEY, API_KEY_PROXY)]:
            with self.subTest(kind.caddyfile.name):
                build_id = self.build(api_key=f"  {key}\n")
                self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
                container = sandbox.name("build", build_id)
                proxy, network = f"{container}-proxy", f"{container}-net"
                calls = self.calls()
                [start] = [call for call in calls if call[0] == "run" and proxy in call]
                connect = ["network", "connect", "--alias", "inference-proxy", network, proxy]
                [run] = [call for call in self.workload_runs(FACTORY) if container in call]
                self.assertEqual(start[start.index("--network") + 1], sandbox.egress)
                self.assertIn(f"{kind.caddyfile}:/etc/caddy/Caddyfile:ro", start)
                self.assertTrue(start[-1].startswith(f"read -r {kind.variable} && export {kind.variable} "))
                self.assertLess(calls.index(start), calls.index(connect))
                self.assertLess(calls.index(connect), calls.index(run))
                self.assertNotIn(["network", "connect", "--alias", "inference-proxy", network, sandbox.proxy], calls)
                self.assertEqual(self.proxy_record(proxy), {"sha256": sha256(key), "exposed": False})
                removal = calls.index(["rm", "--force", proxy])
                self.assertGreater(removal, calls.index(run))
                self.assertGreater(calls.index(["container", "inspect", "--format", "{{.Id}}", proxy]), removal)
                self.assertTrue((self.fake / f"removed-{proxy}").exists())
                self.assertFalse(any(key in argument for call in calls for argument in call))
                self.assertFalse((self.fake / "token-variable-seen").exists())
                self.assertNotIn(key, (self.root / "data" / "builds" / build_id / "status.json").read_text())
                self.assertNotIn(key, json.dumps(self.call("GET", f"/builds/{build_id}")[1]))
                self.assertNotIn(key, cast(io.StringIO, sys.stdout).getvalue())
                self.assertEqual(self.log_count(event="build_started", build=build_id, paid_by="customer"), 1)

    def test_build_without_a_key_uses_the_shared_proxy(self):
        self.start()
        build_id = self.build()
        self.wait_until_finished(build_id)
        sandbox = self.runner.sandbox
        network = sandbox.name("build", build_id, "net")
        self.assertIn(["network", "connect", "--alias", "inference-proxy", network, sandbox.proxy], self.calls())
        self.assertEqual(
            [
                call
                for call in self.calls()
                if call[0] == "run" and "--interactive" in call and sandbox.proxy not in call
            ],
            [],
        )
        self.assertIn('"paid_by": "runner"', cast(io.StringIO, sys.stdout).getvalue())

    def test_proxy_that_is_not_removed_at_once_is_removed_on_a_later_attempt(self):
        self.start()
        self.plan("proxy", rm_failures=2)
        with patch.object(sandbox_module, "PROXY_REMOVAL_SECONDS", 0.05):
            build_id = self.build(api_key=KEY)
            self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        proxy = self.runner.sandbox.name("build", build_id, "proxy")
        self.assertTrue((self.fake / f"removed-{proxy}").exists())
        self.assertEqual(self.log_count(event="proxy_not_removed", proxy=proxy), 2)

    def test_proxy_still_there_after_the_build_is_removed_in_the_background(self):
        self.start()
        self.plan("proxy", rm_failures=5)
        with patch.object(sandbox_module, "PROXY_REMOVAL_SECONDS", 0.2):
            build_id = self.build(api_key=KEY)
            self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
            proxy = self.runner.sandbox.name("build", build_id, "proxy")
            self.assertFalse((self.fake / f"removed-{proxy}").exists())
            self.assertGreaterEqual(self.log_count(event="proxy_not_removed", proxy=proxy), 3)
            # Five failed attempts, then the one that removes it and finds it gone.
            inspect = ["container", "inspect", "--format", "{{.Id}}", proxy]
            wait_for(lambda: self.calls().count(inspect) == 6)
        self.assertTrue((self.fake / f"removed-{proxy}").exists())
        self.assertEqual(self.log_count(event="proxy_not_removed", proxy=proxy), 5)

    def test_proxy_that_does_not_start_in_time_fails_the_build_and_frees_its_slot(self):
        self.start(build_seconds=1, max_builds=1)
        self.plan("proxy", stall=True)
        first, second = self.build(api_key=KEY), self.build()
        view = self.wait_until_finished(first)
        self.assertEqual((view["status"], view["error"]), ("failed", f"no result within {1 / 60:g} min"))
        self.assertTrue((self.fake / f"removed-{self.runner.sandbox.name('build', first, 'proxy')}").exists())
        self.assertEqual(self.wait_until_finished(second)["status"], "completed")
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)

    def test_cancel_while_the_proxy_starts_removes_it_at_once(self):
        self.start(max_builds=1)
        self.plan("proxy", stall=True)
        build_id = self.build(api_key=KEY)
        proxy = self.runner.sandbox.name("build", build_id, "proxy")
        wait_for(lambda: (self.fake / f"proxy-{proxy}.json").exists())
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[1]["status"], "cancelled")
        wait_for(lambda: (self.fake / f"removed-{proxy}").exists(), seconds=2)
        self.assertEqual(self.wait_until_finished(self.build())["status"], "completed")
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "cancelled")
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)

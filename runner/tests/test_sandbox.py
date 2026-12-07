"""How the runner uses Docker: one network per workload, its proxies, and only its own containers."""

import hashlib
import io
import json
import os
import sys
import threading
import time
import uuid
from collections.abc import Callable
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
        wait_for(lambda: len([call for call in self.calls() if call[0] == "run"]) == 3)
        networks = [call[call.index("--network") + 1] for call in self.calls() if call[0] == "run"]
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
        egress = ["network", "create", "--label", sandbox.label, "--opt", NO_ICC, sandbox.egress]
        [create] = [call for call in calls if call[0] == "create" and sandbox.proxy in call]
        self.assertLess(calls.index(egress), calls.index(create))
        self.assertLess(calls.index(create), calls.index(["start", "--attach", "--interactive", sandbox.proxy]))
        self.assertEqual(create[create.index("--network") + 1], sandbox.egress)
        self.assertIn(f"{SUBSCRIPTION_PROXY.caddyfile}:/etc/caddy/Caddyfile:ro", create)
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
                [create] = [call for call in calls if call[0] == "create" and proxy in call]
                start = ["start", "--attach", "--interactive", proxy]
                connect = ["network", "connect", "--alias", "inference-proxy", network, proxy]
                [run] = [call for call in self.workload_runs(FACTORY) if container in call]
                self.assertEqual(create[create.index("--network") + 1], sandbox.egress)
                self.assertIn(f"{kind.caddyfile}:/etc/caddy/Caddyfile:ro", create)
                self.assertTrue(create[-1].startswith(f"read -r {kind.variable} && export {kind.variable} "))
                self.assertLess(calls.index(create), calls.index(start))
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
        self.assertEqual([call for call in self.calls() if call[0] == "start" and sandbox.proxy not in call], [])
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
        # Its time is up, so the proxy is removed in the background.
        wait_for(lambda: (self.fake / f"removed-{self.runner.sandbox.name('build', first, 'proxy')}").exists())
        self.assertEqual(self.wait_until_finished(second)["status"], "completed")
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)

    def test_proxy_cancelled_while_docker_creates_it_gets_no_key_and_is_removed_once_created(self):
        self.start(max_builds=1)
        self.plan("proxy", create_seconds=1)
        build_id = self.build(api_key=KEY)
        proxy = self.runner.sandbox.name("build", build_id, "proxy")
        wait_for(lambda: any(call[0] == "create" and proxy in call for call in self.calls()))
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[1]["status"], "cancelled")
        # The slot is free once the creation has ended, so the proxy exists by then; removing it any earlier
        # would have left it behind.
        self.assertEqual(self.wait_until_finished(self.build())["status"], "completed")
        wait_for(lambda: (self.fake / f"removed-{proxy}").exists())
        self.assertFalse((self.fake / f"container-{proxy}").exists())
        self.assertNotIn(["start", "--attach", "--interactive", proxy], self.calls())
        self.assertFalse((self.fake / f"proxy-{proxy}.json").exists())
        self.assertEqual(self.log_count(event="proxy_not_removed", proxy=proxy), 0)
        self.assertEqual(len(self.workload_runs(FACTORY)), 1)

    def test_proxy_whose_creation_outlasts_the_build_never_gets_the_key(self):
        self.start(build_seconds=1, max_builds=1)
        self.plan("proxy", create_seconds=3)
        first, started, second = self.build(api_key=KEY), time.monotonic(), self.build()
        view = self.wait_until_finished(first)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual((view["status"], view["error"]), ("failed", f"no result within {1 / 60:g} min"))
        self.assertEqual(self.wait_until_finished(second)["status"], "completed")
        proxy = self.runner.sandbox.name("build", first, "proxy")
        wait_for(lambda: (self.fake / f"removed-{proxy}").exists())
        self.assertNotIn(["start", "--attach", "--interactive", proxy], self.calls())
        self.assertFalse((self.fake / f"proxy-{proxy}.json").exists())
        self.assertFalse((self.fake / f"container-{proxy}").exists())

    def unstartable_proxy_output(self) -> Callable[[threading.Thread], None]:
        """A Thread.start that fails for a proxy's output reader, once its docker start runs."""
        start = threading.Thread.start

        def failing_start(thread: threading.Thread) -> None:
            if thread.name.endswith("-proxy"):
                wait_for(lambda: (self.fake / f"pid-{thread.name}").exists())
                raise RuntimeError("can't start new thread")
            start(thread)

        return failing_start

    def assert_reaped(self, proxy: str) -> None:
        """The fake docker start of this proxy has ended and was reaped: no process has its pid any more."""
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.fake / f"pid-{proxy}").read_text()), 0)

    def test_proxy_whose_output_cannot_be_read_is_reaped_and_removed(self):
        self.start(max_builds=1)
        with patch.object(threading.Thread, "start", self.unstartable_proxy_output()):
            build_id = self.build(api_key=KEY)
            view = self.wait_until_finished(build_id)
        error = "the runner could not run the build: can't start new thread"
        self.assertEqual((view["status"], view["error"]), ("failed", error))
        proxy = self.runner.sandbox.name("build", build_id, "proxy")
        self.assert_reaped(proxy)
        self.assertIn(["rm", "--force", proxy], self.calls())
        self.assertFalse((self.fake / f"container-{proxy}").exists())
        self.assertFalse((self.fake / f"proxy-{proxy}.json").exists())
        self.assertEqual(self.workload_runs(FACTORY), [])

    def test_shared_proxy_whose_output_cannot_be_read_is_reaped_when_the_runner_cannot_start(self):
        runner = Runner(Settings(image=IMAGE, data=self.root / "data"))
        with patch.object(threading.Thread, "start", self.unstartable_proxy_output()), self.assertRaises(RuntimeError):
            runner.start()
        self.assert_reaped(runner.sandbox.proxy)
        # Runner.start stopped it, so the data folder is free again.
        self.start()

    def test_cancel_as_the_proxy_becomes_ready_starts_no_factory(self):
        self.start(max_builds=1)
        self.plan("proxy", ready_hold="ready")
        build_id = self.build(api_key=KEY)
        container = self.runner.sandbox.name("build", build_id)
        wait_for(lambda: (self.fake / f"proxy-{container}-proxy.json").exists())
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[1]["status"], "cancelled")
        (self.fake / "ready").touch()
        self.assertEqual(self.wait_until_finished(self.build())["status"], "completed")
        self.assertEqual([run for run in self.workload_runs(FACTORY) if container in run], [])
        self.assertEqual(self.call("GET", f"/builds/{build_id}")[1]["status"], "cancelled")
        wait_for(lambda: (self.fake / f"removed-{container}-proxy").exists())

    def cancel_during_network_setup(self, api_key: str | None) -> None:
        """Cancel a build while its network is set up, then check that its factory never started."""
        hold = f"connect-{uuid.uuid4()}"
        self.plan("network", hold=hold)
        build_id = self.build(api_key=api_key)
        container = self.runner.sandbox.name("build", build_id)
        proxy = self.runner.sandbox.proxy if api_key is None else f"{container}-proxy"
        connect = ["network", "connect", "--alias", "inference-proxy", f"{container}-net", proxy]
        wait_for(lambda: connect in self.calls())
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[1]["status"], "cancelled")
        (self.fake / hold).touch()
        self.plan("network")
        self.assertEqual(self.wait_until_finished(self.build())["status"], "completed")
        self.assertEqual([run for run in self.workload_runs(FACTORY) if container in run], [])
        self.assertIn(["network", "rm", f"{container}-net"], self.calls())

    def test_cancel_while_the_network_is_set_up_starts_no_factory(self):
        self.start(max_builds=1)
        for api_key in (None, KEY):
            with self.subTest(paid_by="runner" if api_key is None else "customer"):
                self.cancel_during_network_setup(api_key)

    def test_proxy_removal_never_holds_the_build_past_its_time_limit(self):
        self.start(build_seconds=0.4, max_builds=1)
        self.plan("build", files={"/output/index.html": "x"}, sleep=10)
        self.plan("proxy", rm_seconds=1.2)
        first, started, second = self.build(api_key=KEY), time.monotonic(), self.build()
        view = self.wait_until_finished(first)
        self.assertLess(time.monotonic() - started, 0.4 + 0.8)
        self.assertEqual((view["status"], view["error"]), ("failed", f"no result within {0.4 / 60:g} min"))
        wait_for(lambda: self.call("GET", f"/builds/{second}")[1]["status"] != "waiting", seconds=0.5)
        proxy = self.runner.sandbox.name("build", first, "proxy")
        inspect = ["container", "inspect", "--format", "{{.Id}}", proxy]
        wait_for(lambda: inspect in self.calls())
        self.assertTrue((self.fake / f"removed-{proxy}").exists())
        self.assertFalse((self.fake / f"container-{proxy}").exists())
        self.assertEqual(self.log_count(event="proxy_not_removed", proxy=proxy), 0)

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

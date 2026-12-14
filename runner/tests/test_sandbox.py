"""How the runner uses Docker: one network per workload, its proxies, and only its own containers."""

import hashlib
import json
import os
import shutil
import threading
import time
import uuid

from .. import sandbox as sandbox_module
from ..app import Runner, RunnerBusy
from ..sandbox import API_KEY_PROXY, ISOLATED_GATEWAY, NO_ICC, OPENROUTER_PROXY, RUNNER_PROXY, STOCK_FOLDER, STOCKS
from ..settings import Settings
from .harness import IMAGE, QUESTION, RunnerCase, wait_for

FACTORY = "/usr/local/bin/factory-horde-factory"
KEY = "sk-ant-api03-dummy-customer-key"
OPENROUTER_KEY = "sk-or-v1-dummy-openrouter-key"
STOCK_KEY = "dummy-pixabay-key"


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

    def test_shared_proxy_gets_the_runners_key_on_stdin_on_the_egress_network(self):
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
        self.assertIn(f"{RUNNER_PROXY.caddyfile}:/etc/caddy/Caddyfile:ro", create)
        self.assertFalse(any(STOCK_FOLDER in argument for argument in create))
        # Exactly one secret, the runner's key.
        self.assertTrue(create[-1].startswith(f"read -r {RUNNER_PROXY.variable} && export {RUNNER_PROXY.variable} &&"))
        self.assertIn(f"{{env.{RUNNER_PROXY.variable}}}", RUNNER_PROXY.caddyfile.read_text())
        self.assertIn("reverse_proxy https://openrouter.ai {", RUNNER_PROXY.caddyfile.read_text())
        self.assertEqual(self.proxy_record(sandbox.proxy), {"sha256": sha256("runner-key"), "exposed": False})
        self.assertFalse(any("runner-key" in argument for call in calls for argument in call))
        self.assertFalse((self.fake / "key-variable-seen").exists())

    def test_build_with_a_key_runs_behind_a_proxy_of_its_own_holding_it(self):
        self.start()
        sandbox = self.runner.sandbox
        # An OpenRouter key runs the OpenRouter proxy's Caddyfile with its variable, any other key the API key's.
        for key, kind in [(OPENROUTER_KEY, OPENROUTER_PROXY), (KEY, API_KEY_PROXY)]:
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
                self.assertFalse(any(STOCK_FOLDER in argument for argument in create))
                self.assertTrue(create[-1].startswith(f"read -r {kind.variable} && export {kind.variable} "))
                self.assertIn(f"{{env.{kind.variable}}}", kind.caddyfile.read_text())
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
                self.assertFalse((self.fake / "key-variable-seen").exists())
                self.assertNotIn(key, (self.root / "data" / "builds" / build_id / "status.json").read_text())
                self.assertNotIn(key, json.dumps(self.call("GET", f"/builds/{build_id}")[1]))
                self.assertNotIn(key, self.log.getvalue())
                self.assertEqual(self.log_count(event="build_started", build=build_id, paid_by="customer"), 1)

    def test_only_the_openrouter_proxy_forwards_images(self):
        text = OPENROUTER_PROXY.caddyfile.read_text()
        # Exactly this method and path; the 404 catch-all stays last, so anything else under /v1/images gets it.
        self.assertIn("\t@images {\n\t\tmethod POST\n\t\tpath /v1/images\n\t}\n", text)
        route = text[text.index("handle @images {") :]
        route = route[: route.index("\n\t}\n")]
        self.assertIn("rewrite * /api{uri}", route)
        self.assertIn("reverse_proxy https://openrouter.ai {", route)
        self.assertIn("header_up Host openrouter.ai", route)
        self.assertIn("header_up -x-api-key", route)
        self.assertIn(f'header_up Authorization "Bearer {{env.{OPENROUTER_PROXY.variable}}}"', route)
        self.assertLess(text.index("handle @images {"), text.index("\thandle {\n\t\trespond 404"))
        self.assertTrue(text.rstrip().endswith("handle {\n\t\trespond 404\n\t}\n}"))
        for kind in (RUNNER_PROXY, API_KEY_PROXY):
            with self.subTest(kind.caddyfile.name):
                self.assertNotIn("/v1/images", kind.caddyfile.read_text())

    def test_with_a_stock_key_every_build_gets_a_proxy_of_its_own_with_the_stock_routes(self):
        self.environment.setenv("STOCK_PIXABAY_API_KEY", f" {STOCK_KEY}\n")
        self.start()
        sandbox = self.runner.sandbox
        self.assertEqual(self.log.named("runner_started")[-1]["stocks"], ["pixabay"])
        # Without a key of the customer's, the proxy is of the shared one's kind, with the runner's key.
        for key, kind, secret in [
            (None, RUNNER_PROXY, "runner-key"),
            (OPENROUTER_KEY, OPENROUTER_PROXY, OPENROUTER_KEY),
        ]:
            with self.subTest(kind.caddyfile.name):
                build_id = self.build(api_key=key)
                self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
                container = sandbox.name("build", build_id)
                proxy, network = f"{container}-proxy", f"{container}-net"
                calls = self.calls()
                [create] = [call for call in calls if call[0] == "create" and proxy in call]
                self.assertIn(f"{kind.caddyfile}:/etc/caddy/Caddyfile:ro", create)
                self.assertIn(f"{STOCKS / 'pixabay.Caddyfile'}:{STOCK_FOLDER}/pixabay.Caddyfile:ro", create)
                reads = f"read -r {kind.variable} && read -r STOCK_PIXABAY_API_KEY && export {kind.variable} "
                self.assertTrue(create[-1].startswith(reads))
                record = {"sha256": sha256(secret), "exposed": False, "more": [sha256(STOCK_KEY)]}
                self.assertEqual(self.proxy_record(proxy), record)
                self.assertIn(["network", "connect", "--alias", "inference-proxy", network, proxy], calls)
                self.assertTrue((self.fake / f"removed-{proxy}").exists())
        # A turn stays behind the shared proxy, which has no stock.
        self.take_turn(self.turn_path(), self.conversation())
        turn_network = sandbox.name("turn", self.conversation_id, "net")
        calls = self.calls()
        self.assertIn(["network", "connect", "--alias", "inference-proxy", turn_network, sandbox.proxy], calls)
        [shared] = [call for call in calls if call[0] == "create" and sandbox.proxy in call]
        self.assertFalse(any(STOCK_FOLDER in argument for argument in shared))
        self.assertEqual(self.proxy_record(sandbox.proxy), {"sha256": sha256("runner-key"), "exposed": False})
        self.assertFalse(any(STOCK_KEY in argument for call in calls for argument in call))
        self.assertFalse((self.fake / "key-variable-seen").exists())
        self.assertNotIn(STOCK_KEY, self.log.getvalue())

    def test_without_a_stock_key_a_build_has_no_stock_and_no_proxy_of_its_own(self):
        self.environment.setenv("STOCK_PIXABAY_API_KEY", " ")
        self.start()
        self.assertEqual(self.log.named("runner_started")[-1]["stocks"], [])
        build_id = self.build()
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        calls = self.calls()
        self.assertFalse(any(STOCK_FOLDER in argument for call in calls for argument in call))
        self.assertEqual([call for call in calls if call[0] == "start" and self.runner.sandbox.proxy not in call], [])

    def test_a_build_gets_every_stock_the_runner_has(self):
        stocks = self.root / "stocks"
        stocks.mkdir()
        shutil.copy(STOCKS / "pixabay.Caddyfile", stocks)
        (stocks / "other-stock.Caddyfile").write_text("")
        self.environment.setattr(sandbox_module, "STOCKS", stocks)
        self.environment.setenv("STOCK_PIXABAY_API_KEY", STOCK_KEY)
        self.environment.setenv("STOCK_OTHER_STOCK_API_KEY", "dummy-other-key")
        self.start()
        self.assertEqual(self.log.named("runner_started")[-1]["stocks"], ["other-stock", "pixabay"])
        build_id = self.build()
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        proxy = self.runner.sandbox.name("build", build_id, "proxy")
        [create] = [call for call in self.calls() if call[0] == "create" and proxy in call]
        for provider in ("other-stock", "pixabay"):
            self.assertIn(f"{stocks / provider}.Caddyfile:{STOCK_FOLDER}/{provider}.Caddyfile:ro", create)
        reads = "read -r OPENROUTER_API_KEY && read -r STOCK_OTHER_STOCK_API_KEY && read -r STOCK_PIXABAY_API_KEY && "
        self.assertTrue(create[-1].startswith(reads))
        record = {
            "sha256": sha256("runner-key"),
            "exposed": False,
            "more": [sha256("dummy-other-key"), sha256(STOCK_KEY)],
        }
        self.assertEqual(self.proxy_record(proxy), record)
        self.assertFalse((self.fake / "key-variable-seen").exists())

    def test_every_proxy_imports_the_stock_files_mounted_into_it(self):
        line = f"\timport {STOCK_FOLDER}/*.Caddyfile\n"
        for kind in (RUNNER_PROXY, API_KEY_PROXY, OPENROUTER_PROXY):
            with self.subTest(kind.caddyfile.name):
                text = kind.caddyfile.read_text()
                self.assertLess(text.index(line), text.index("\thandle {\n\t\trespond 404"))
        self.assertIn("{env.STOCK_PIXABAY_API_KEY}", (STOCKS / "pixabay.Caddyfile").read_text())

    def test_build_without_a_key_uses_the_shared_proxy(self):
        self.start()
        build_id = self.build()
        self.wait_until_finished(build_id)
        sandbox = self.runner.sandbox
        network = sandbox.name("build", build_id, "net")
        self.assertIn(["network", "connect", "--alias", "inference-proxy", network, sandbox.proxy], self.calls())
        self.assertEqual([call for call in self.calls() if call[0] == "start" and sandbox.proxy not in call], [])
        self.assertEqual(self.log_count("build_started", build=build_id, paid_by="runner"), 1)

    def test_proxy_that_is_not_removed_at_once_is_removed_on_a_later_attempt(self):
        self.start(proxy_removal_seconds=0.05)
        self.plan("proxy", rm_failures=2)
        build_id = self.build(api_key=KEY)
        self.assertEqual(self.wait_until_finished(build_id)["status"], "completed")
        proxy = self.runner.sandbox.name("build", build_id, "proxy")
        self.assertTrue((self.fake / f"removed-{proxy}").exists())
        self.assertEqual(self.log_count(event="proxy_not_removed", proxy=proxy), 2)

    def test_proxy_still_there_after_the_build_is_removed_in_the_background(self):
        self.start(proxy_removal_seconds=0.2)
        self.plan("proxy", rm_failures=5)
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

    def unstartable_reader(self, part: str) -> type[threading.Thread]:
        """Output readers that, for the proxies whose name contains part, cannot start once the proxy's docker
        start runs, as when the system has no threads left; the other readers start."""
        fake = self.fake

        class UnstartableReader(threading.Thread):
            def start(self) -> None:
                if part in self.name:
                    wait_for(lambda: (fake / f"pid-{self.name}").exists())
                    raise RuntimeError("can't start new thread")
                super().start()

        return UnstartableReader

    def assert_reaped(self, proxy: str) -> None:
        """The fake docker start of this proxy has ended and was reaped: no process has its pid any more."""
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.fake / f"pid-{proxy}").read_text()), 0)

    def test_proxy_whose_output_cannot_be_read_is_reaped_and_removed(self):
        # The shared proxy's reader starts; the build's own proxy's cannot.
        self.start(max_builds=1, reader_type=self.unstartable_reader("-build-"))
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
        runner = Runner(Settings(image=IMAGE, data=self.root / "data"), reader_type=self.unstartable_reader("-proxy"))
        with self.assertRaises(RuntimeError):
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
        hold = self.hold_docker("network", "connect")
        build_id = self.build(api_key=api_key)
        container = self.runner.sandbox.name("build", build_id)
        proxy = self.runner.sandbox.proxy if api_key is None else f"{container}-proxy"
        connect = ["network", "connect", "--alias", "inference-proxy", f"{container}-net", proxy]
        wait_for(lambda: connect in self.calls())
        self.assertEqual(self.call("DELETE", f"/builds/{build_id}")[1]["status"], "cancelled")
        hold.release()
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

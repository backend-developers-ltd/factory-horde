import os
import subprocess
import sys

import prometheus_client

from ..metrics import RecursiveFlockMultiProcessCollector, metric_folders


def run_process_with_counter(multiproc_dir, value):
    """Run a process that increments a counter and exits, leaving its metrics file in multiproc_dir."""
    multiproc_dir.mkdir(exist_ok=True)
    subprocess.run(
        [sys.executable, "-c", f"import prometheus_client; prometheus_client.Counter('jobs', 'Jobs').inc({value})"],
        env={**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(multiproc_dir), "PROMETHEUS_USE_FLOCK": "1"},
        check=True,
    )


def test_metrics_of_dead_processes_survive_cleanup(tmp_path):
    run_process_with_counter(tmp_path, 2)
    run_process_with_counter(tmp_path / "other-container", 3)
    registry = prometheus_client.CollectorRegistry()
    collector = RecursiveFlockMultiProcessCollector(registry, path=str(tmp_path))

    for folder in metric_folders(tmp_path):
        collector.cleanup(folder)

    assert not list(tmp_path.glob("**/*.db")), "cleanup should merge the files of dead processes and delete them"
    assert registry.get_sample_value("jobs_total") == 5.0


PROCESS_WITH_ALL_METRIC_TYPES = """
import prometheus_client as p
p.Counter("jobs", "Jobs", ["queue"]).labels("a").inc(2)
histogram = p.Histogram("wait", "Wait", ["queue"], buckets=[1, 5])
histogram.labels("a").observe(0.5)
histogram.labels("a").observe(3)
p.Gauge("migrations", "Migrations").set(7)
p.Gauge("peak", "Peak", multiprocess_mode="max").set(4)
"""


def test_merged_metrics_do_not_grow_with_dead_processes(tmp_path):
    registry = prometheus_client.CollectorRegistry()
    collector = RecursiveFlockMultiProcessCollector(registry, path=str(tmp_path))
    merged_file = tmp_path / collector.MERGED_METRICS_FILENAME
    sizes = []

    for _ in range(4):
        subprocess.run(
            [sys.executable, "-c", PROCESS_WITH_ALL_METRIC_TYPES],
            env={**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path), "PROMETHEUS_USE_FLOCK": "1"},
            check=True,
        )
        collector.cleanup(tmp_path)
        sizes.append(merged_file.stat().st_size)

    assert max(sizes) - min(sizes) < 50, f"the merged file should keep one sample per series, got sizes {sizes}"
    assert registry.get_sample_value("jobs_total", {"queue": "a"}) == 8.0
    assert registry.get_sample_value("wait_bucket", {"queue": "a", "le": "1.0"}) == 4.0
    assert registry.get_sample_value("wait_bucket", {"queue": "a", "le": "5.0"}) == 8.0
    assert registry.get_sample_value("wait_bucket", {"queue": "a", "le": "+Inf"}) == 8.0
    assert registry.get_sample_value("wait_count", {"queue": "a"}) == 8.0
    assert registry.get_sample_value("wait_sum", {"queue": "a"}) == 14.0
    assert registry.get_sample_value("peak") == 4.0
    assert b"migrations{" not in prometheus_client.generate_latest(registry), "dead processes' gauges should go"

import fcntl
import os
import pickle
from collections.abc import ValuesView
from contextlib import ExitStack
from pathlib import Path

import prometheus_client
from django.http import HttpResponse
from django_prometheus.exports import ExportToDjangoView
from prometheus_client import REGISTRY, Metric
from prometheus_client.multiprocess import FlockMultiProcessCollector, reduce_metrics

from ..celery import CeleryQueueLenCollector


def metric_folders(multiproc_path: Path) -> list[Path]:
    """PROMETHEUS_MULTIPROC_DIR and its subdirectories, one per container other than this one."""
    return [multiproc_path] + [f for f in multiproc_path.iterdir() if f.is_dir()]


def compact_metrics(metrics: dict[str, Metric]) -> dict[str, Metric]:
    """Combine the samples that dead processes left for the same series, in the form reduce_metrics() takes."""
    compacted = {}
    for name, metric in metrics.items():
        if metric.type == "gauge":
            mode = metric._multiprocess_mode  # type: ignore[attr-defined]  # set when the files are read
            if mode == "all" or mode.startswith("live"):
                # one series per process, which says nothing once the process is dead
                continue
            if mode == "mostrecent":
                # combining drops the timestamps that later merges compare
                compacted[name] = metric
                continue
        FlockMultiProcessCollector._accumulate_metrics({name: metric}, accumulate=False)
        # _accumulate_metrics() returns labels as dicts but takes them as tuples
        metric.samples = [
            s._replace(labels=tuple(sorted(s.labels.items())))  # type: ignore[arg-type]
            for s in metric.samples
        ]
        compacted[name] = metric
    return compacted


class RecursiveFlockMultiProcessCollector(FlockMultiProcessCollector):
    """FlockMultiProcessCollector that also reads the metrics merged in subdirectories and keeps merged files small.

    cleanup() of a subdirectory merges the metrics of its dead processes into that subdirectory's merged file, which
    FlockMultiProcessCollector.collect() doesn't read, so they would disappear from the export.
    """

    @classmethod
    def cleanup(cls, folder: Path) -> None:
        """Merge the files of dead processes, then compact the merged file.

        The parent class only appends samples, so its merged file grows with every process that ever exited.
        """
        super().cleanup(folder)
        with (folder / cls.MERGED_METRICS_FILENAME).open("r+b") as merged_file:
            try:
                fcntl.flock(merged_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return  # being read or merged; the next cleanup compacts it
            merged_data = merged_file.read()
            try:
                metrics = pickle.loads(merged_data) if merged_data else {}  # noqa: S301 - written only by cleanup()
            except pickle.PickleError, EOFError:
                return
            size = sum(len(metric.samples) for metric in metrics.values())
            compacted = compact_metrics(metrics)
            if sum(len(metric.samples) for metric in compacted.values()) < size:
                merged_file.seek(0)
                pickle.dump(compacted, merged_file)
                merged_file.truncate()

    def collect(self, recursively: bool = True) -> ValuesView[Metric]:
        multiproc_path = Path(self._path)
        with ExitStack() as exit_stack:
            merged_files = []
            for folder in metric_folders(multiproc_path) if recursively else [multiproc_path]:
                merged_file_path = folder / self.MERGED_METRICS_FILENAME
                merged_file_path.touch(exist_ok=True)
                merged_file = exit_stack.enter_context(merged_file_path.open("rb"))
                # held until the files are closed, so cleanup() can't merge and delete .db files while they're read
                fcntl.flock(merged_file, fcntl.LOCK_SH)
                merged_files.append(merged_file)

            pattern = "**/*.db" if recursively else "*.db"
            current_metrics = self._read_metrics(str(file) for file in multiproc_path.glob(pattern))
            merged_metrics = []
            for merged_file in merged_files:
                merged_data = merged_file.read()
                try:
                    # written only by cleanup(); the parent class unpickles them the same way
                    merged_metrics.append(pickle.loads(merged_data) if merged_data else {})  # noqa: S301
                except pickle.PickleError, EOFError:
                    merged_metrics.append({})

        reduced_metrics = reduce_metrics(current_metrics, *merged_metrics)
        return self._accumulate_metrics(reduced_metrics, accumulate=True)


if multiproc_dir := os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
    registry = prometheus_client.CollectorRegistry()
    collector = RecursiveFlockMultiProcessCollector(registry)
else:
    registry = REGISTRY

registry.register(CeleryQueueLenCollector())


def metrics_view(request):
    """Exports metrics as a Django view"""

    if multiproc_dir:
        for folder in metric_folders(Path(multiproc_dir)):
            collector.cleanup(folder)

        return HttpResponse(
            prometheus_client.generate_latest(registry),
            content_type=prometheus_client.CONTENT_TYPE_LATEST,
        )

    return ExportToDjangoView(request)

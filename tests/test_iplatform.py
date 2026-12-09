from __future__ import annotations

from pathlib import Path

import pytest
import sciris as sc

from orchestration.iplatform import IPlatform
from orchestration.job import Job
from orchestration.job_summary import JobSummary
from orchestration.task import Task
from orchestration.task_batch import TaskBatch


@pytest.fixture
def minimal_job(tmp_path: Path) -> Job:
    input_dir = Path(tmp_path, "inputs")
    input_dir.mkdir(parents=True, exist_ok=False)
    Path(input_dir, "cfg.json").write_text("{}", encoding="utf-8")
    task = Task(task_id="task_00", commands=[["echo", "ok"]], input_dir=input_dir)
    return Job(job_id="job_abc_test", batches=[TaskBatch(batch_id="batch_00", tasks=[task])])

class _RecordingPlatform(IPlatform):
    """Minimal concrete IPlatform recording call order and returning a preset summary."""

    def __init__(self, summary: JobSummary) -> None:
        self.summary = summary
        self.calls: list[tuple[str, object]] = []

    def stage_job(self, job: Job) -> None:
        self.calls.append(("stage_job", job))

    def run(self, job: Job) -> JobSummary:
        self.calls.append(("run", job))
        return self.summary

    def collect_results(self, job: Job, destination: Path) -> None:
        self.calls.append(("collect_results", (job, destination)))

@sc.timer()
def test_execute_runs_full_lifecycle_on_success(tmp_path: Path, minimal_job: Job) -> None:
    """Ensure execute() calls stage_job, run, and collect_results in order when all tasks succeed."""
    expected_summary = JobSummary(job_id=minimal_job.job_id, total_batches=1, succeeded_batches=1, total_tasks=1,
                                  succeeded_tasks=1)
    platform = _RecordingPlatform(summary=expected_summary)
    dest = Path(tmp_path, "results")

    result = platform.execute(minimal_job, dest)
    assert result is expected_summary
    assert platform.calls == [("stage_job", minimal_job), ("run", minimal_job), ("collect_results", (minimal_job, dest))]

@sc.timer()
def test_execute_raises_and_skips_collect_on_failure(tmp_path: Path, minimal_job: Job) -> None:
    """Ensure execute() raises RuntimeError and refuses to call collect_results when any task fails."""
    failed_summary = JobSummary(job_id=minimal_job.job_id, total_batches=1, succeeded_batches=0, total_tasks=1,
                                succeeded_tasks=0, failed_batch_ids=["batch_00"], failed_task_ids=["task_00"])
    platform = _RecordingPlatform(summary=failed_summary)
    dest = Path(tmp_path, "results")

    with pytest.raises(RuntimeError, match="failed \\(1/1 tasks failed\\)"):
        platform.execute(minimal_job, dest)

    assert platform.calls == [
        ("stage_job", minimal_job),
        ("run", minimal_job)]

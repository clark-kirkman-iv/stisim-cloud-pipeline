from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from orchestration.job import Job
from orchestration.job_summary import JobSummary


class IPlatform(ABC):
    """Abstract orchestration interface implemented by local, cluster, and cloud backends."""

    @abstractmethod
    def stage_job(self, job: Job, dry_run: bool = False) -> None:
        """Stage shared assets, per-task inputs, and serialized batch/job specs for a Job."""

    @abstractmethod
    def run(self, job: Job) -> JobSummary:
        """Execute all staged TaskBatches for the Job and return a verified JobSummary."""

    @abstractmethod
    def collect_results(self, job: Job, destination: Path) -> None:
        """Verify all Tasks in the Job succeeded and copy winning outputs to destination."""

    def execute(self, job: Job, destination: Path | None = None) -> JobSummary:
        """Stage, run, and optionally collect verified results in one standard lifecycle call."""
        self.stage_job(job)
        summary = self.run(job)
        if not summary.all_succeeded:
            raise RuntimeError(f"Job '{job.job_id}' failed ({summary.n_failed_tasks}/{summary.total_tasks} tasks failed).")
        if destination is not None:
            self.collect_results(job, destination)
        return summary

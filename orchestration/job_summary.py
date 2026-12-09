from __future__ import annotations

from dataclasses import dataclass, field

from orchestration import validate_id


@dataclass
class JobSummary:
    """
    Execution summary across all TaskBatches and Tasks in a Job.

    Attributes:
        job_id: Unique identifier of the executed Job (1-63 chars: alphanumeric, '_', '-').
        total_batches: Total number of TaskBatches scheduled.
        succeeded_batches: Number of TaskBatches where every constituent Task succeeded.
        total_tasks: Total number of individual Tasks across all TaskBatches.
        succeeded_tasks: Number of individual Tasks that exited 0 and committed outputs.
        failed_batch_ids: Ordered list of batch_ids that did not succeed.
        failed_task_ids: Ordered list of task_ids that did not succeed.
        stage_dir: Optional str filepath or URI to the Job's staging root for inspection/debugging.
    """

    job_id: str
    total_batches: int
    succeeded_batches: int
    total_tasks: int
    succeeded_tasks: int
    failed_batch_ids: list[str] = field(default_factory=list)
    failed_task_ids: list[str] = field(default_factory=list)
    stage_dir: str | None = None

    def __post_init__(self) -> None:
        validate_id(self.job_id, "job_id")

        if self.stage_dir is not None and not isinstance(self.stage_dir, str):
            raise TypeError(f"stage_dir must be a str or None; got {type(self.stage_dir).__name__}.")

        if not isinstance(self.failed_batch_ids, list):
            raise TypeError(f"failed_batch_ids must be a list; got {type(self.failed_batch_ids).__name__}.")

        if not isinstance(self.failed_task_ids, list):
            raise TypeError(f"failed_task_ids must be a list; got {type(self.failed_task_ids).__name__}.")

        if self.total_batches <= 0 or self.succeeded_batches < 0:
            raise ValueError(f"total_batches must be > 0 and succeeded_batches >= 0: "
                             f"total_batches={self.total_batches}, succeeded_batches={self.succeeded_batches}.")

        if self.total_tasks <= 0 or self.succeeded_tasks < 0:
            raise ValueError(f"total_tasks must be > 0 and succeeded_tasks >= 0: "
                             f"total_tasks={self.total_tasks}, succeeded_tasks={self.succeeded_tasks}.")

        if self.succeeded_batches + self.n_failed_batches != self.total_batches:
            raise ValueError(f"Batch counts do not sum to total_batches ({self.total_batches}): "
                             f"succeeded={self.succeeded_batches}, failed={self.n_failed_batches}.")

        if self.succeeded_tasks + self.n_failed_tasks != self.total_tasks:
            raise ValueError(f"Task counts do not sum to total_tasks ({self.total_tasks}): "
                             f"succeeded={self.succeeded_tasks}, failed={self.n_failed_tasks}.")

        self.failed_batch_ids = list(self.failed_batch_ids)
        self.failed_task_ids = list(self.failed_task_ids)

    @property
    def n_failed_batches(self) -> int:
        """Number of TaskBatches that did not succeed, derived from failed_batch_ids."""
        return len(self.failed_batch_ids)

    @property
    def n_failed_tasks(self) -> int:
        """Number of individual Tasks that did not succeed, derived from failed_task_ids."""
        return len(self.failed_task_ids)

    @property
    def all_succeeded(self) -> bool:
        """True if and only if every TaskBatch and every Task in the Job succeeded."""
        return (self.n_failed_batches == 0 and self.n_failed_tasks == 0 and
                self.succeeded_batches == self.total_batches and self.succeeded_tasks == self.total_tasks)

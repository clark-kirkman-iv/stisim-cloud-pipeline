from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from orchestration import validate_id
from orchestration.task_batch import TaskBatch


@dataclass
class Job:
    """
    Top-level, domain-agnostic orchestration specification grouping TaskBatches.

    A Job encapsulates shared read-only assets, job-level metadata, and a
    list of TaskBatch scheduling units. It validates global uniqueness of batch_ids,
    cross-batch task_ids, and shared asset target names upon instantiation.

    Attributes:
        job_id: Unique identifier for this job.
        batches: Ordered list of 1+ TaskBatch scheduling units.
        shared_assets: Optional list of file or directory paths staged once at the
            job level and accumulated into each task's execution environment.
        metadata: Arbitrary job-level key-value pairs preserved for provenance.
    """

    job_id: str
    batches: list[TaskBatch]
    shared_assets: list[Path] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Validate top-level Job identifier and non-empty batch list
        validate_id(self.job_id, "job_id")

        if not isinstance(self.batches, list) or len(self.batches) == 0:
            raise ValueError(f"Job '{self.job_id}' must contain a non-empty list of TaskBatch objects.")

        # Validate element types before inspecting attributes, reporting all distinct mis-types
        bad_types = {type(batch).__name__ for batch in self.batches if not isinstance(batch, TaskBatch)}
        if len(bad_types) > 0:
            raise TypeError(f"Job '{self.job_id}' expected TaskBatch instances; got {sorted(bad_types)}.")

        # Enforce global uniqueness of batch_ids and cross-batch task_ids using Counter
        # (reports all duplicate IDs at once rather than stopping at the first collision)
        duplicate_batch_ids = [batch_id
                               for batch_id, count in Counter(b.batch_id for b in self.batches).items()
                               if count > 1]
        if len(duplicate_batch_ids) > 0:
            raise ValueError(f"Duplicate batch_id(s) in Job '{self.job_id}': {sorted(duplicate_batch_ids)}")

        # Enforce uniqueness of task_ids within the entire job
        duplicate_task_ids = [task_id
                              for task_id, count in Counter(t.task_id for b in self.batches for t in b.tasks).items()
                              if count > 1]
        if len(duplicate_task_ids) > 0:
            raise ValueError(f"Duplicate task_id(s) across batches in Job '{self.job_id}': {sorted(duplicate_task_ids)}")

        # Validate optional container types before iterating/copying
        if not isinstance(self.shared_assets, list):
            raise TypeError(f"Job '{self.job_id}' shared_assets must be a list; got {type(self.shared_assets).__name__}.")
        if not isinstance(self.metadata, dict):
            raise TypeError(f"Job '{self.job_id}' metadata must be a dict; got {type(self.metadata).__name__}.")

        # Verify all shared_assets exist on disk, reporting all missing paths at once
        self.shared_assets = [Path(asset) for asset in self.shared_assets]
        missing_assets = [str(path) for path in self.shared_assets if not path.exists()]
        if len(missing_assets) > 0:
            raise FileNotFoundError(f"Job '{self.job_id}' missing shared asset(s): {missing_assets}")
        duplicate_assets = [name
                            for name, count in Counter(p.name for p in self.shared_assets).items()
                            if count > 1]
        if len(duplicate_assets) > 0:
            raise FileExistsError(f"Duplicate shared asset target name(s) in Job '{self.job_id}': {sorted(duplicate_assets)}")

        # Store defensive shallow copies to prevent external caller list/dict aliasing
        self.batches = list(self.batches)
        self.metadata = dict(self.metadata)

    # @property
    # def all_tasks(self) -> list[Task]:
    #     """Return a flat list of all Tasks across all TaskBatches in order."""
    #     return [task for batch in self.batches for task in batch.tasks]

    @property
    def n_batches(self) -> int:
        """Total number of TaskBatches in this Job."""
        return len(self.batches)

    @property
    def n_tasks(self) -> int:
        """Total number of Tasks across all TaskBatches in this Job."""
        return sum(len(batch.tasks) for batch in self.batches)

    # @classmethod
    # def from_tasks(cls,
    #                job_id: str,
    #                tasks: list[Task],
    #                batch_size: int = 1,
    #                shared_assets: list[Path] | None = None,
    #                metadata: dict[str, Any] | None = None,
    #                batch_resources: dict[str, str] | None = None) -> Job:
    #     """
    #     Convenience factory partitioning a flat list of Tasks into fixed-size TaskBatches.
    #
    #     Use batch_size=1 for 1-task-per-dispatch (default) or batch_size > 1 to
    #     micro-batch short-duration tasks into larger worker scheduling units.
    #     """
    #     # Reject non-integers and booleans (since bool is a subclass of int in Python)
    #     if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
    #         raise ValueError(f"batch_size must be an integer >= 1; got {batch_size!r}.")
    #     if not tasks:
    #         raise ValueError(f"Cannot build Job '{job_id}' from an empty task list.")
    #
    #     # Partition tasks into contiguous chunks with zero-padded deterministic batch_ids
    #     batches: list[TaskBatch] = []
    #     for idx in range(0, len(tasks), batch_size):
    #         chunk = tasks[idx : idx + batch_size]
    #         batch_id = f"batch_{idx // batch_size:05d}"
    #         batches.append(
    #             TaskBatch(
    #                 batch_id=batch_id,
    #                 tasks=chunk,
    #                 resources=dict(batch_resources or {}),
    #             )
    #         )
    #
    #     return cls(
    #         job_id=job_id,
    #         batches=batches,
    #         shared_assets=list(shared_assets or []),
    #         metadata=dict(metadata or {}),
    #     )

    def to_dict(self) -> dict[str, Any]:
        """Recursively serialize Job, TaskBatches, and Tasks to a JSON-compatible dict."""
        return {
            "job_id": self.job_id,
            "batches": [batch.to_dict() for batch in self.batches],
            "shared_assets": [str(p) for p in self.shared_assets],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Job:
        """Recursively reconstruct a Job (and re-run all uniqueness/path checks) from a dict."""
        required = {"job_id", "batches"}
        missing = required - set(data.keys())
        if len(missing) > 0:
            raise ValueError(f"Missing required Job fields: {sorted(missing)}")

        raw_batches = data["batches"]
        if not isinstance(raw_batches, list):
            raise TypeError(f"Job '{data['job_id']}' field 'batches' must be a list; got {type(raw_batches).__name__}.")

        return cls(
            job_id=data["job_id"],
            batches=[TaskBatch.from_dict(item) for item in raw_batches],
            shared_assets=[Path(p) for p in data.get("shared_assets", [])],
            metadata=dict(data.get("metadata", {})),
        )

    def save(self, path: Path) -> None:
        """Write serialized Job specification to disk as formatted JSON without overwriting."""
        if path.exists():
            raise FileExistsError(f"Job file already exists: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Job:
        """Load and deserialize a Job from a JSON file (e.g., job.json)."""
        if not path.is_file():
            raise FileNotFoundError(f"Job file not found: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data)

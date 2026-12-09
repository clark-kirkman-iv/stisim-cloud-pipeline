from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orchestration import validate_id
from orchestration.task import Task


@dataclass
class TaskBatch:
    """
    Scheduling unit grouping 1+ independent Tasks dispatched together to a worker.

    Each Task inside `tasks` executes in its own isolated working directory and commits
    independently upon success. Grouping multiple Tasks into a TaskBatch amortizes
    queue polling and container startup overhead for short-duration tasks.

    Attributes:
        batch_id: Unique identifier for this batch within a Job.
        tasks: Ordered list of 1+ Task objects with unique task_ids within the batch.
        metadata: Batch-level key-value metadata preserved through execution.
        resources: Optional compute resource hints (e.g., {"cpu": "1", "memory": "2Gi"})
            consumed by cluster/cloud platforms.
    """

    batch_id: str
    tasks: list[Task]
    metadata: dict[str, Any] = field(default_factory=dict)
    resources: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Validate top-level TaskBatch identifier and non-empty task list
        validate_id(self.batch_id, "batch_id")

        if not isinstance(self.tasks, list) or len(self.tasks) == 0:
            raise ValueError(f"TaskBatch '{self.batch_id}' must contain a non-empty list of Task objects.")

        # Validate element types before inspecting attributes, reporting all distinct mis-types
        bad_types = {type(task).__name__ for task in self.tasks if not isinstance(task, Task)}
        if len(bad_types) > 0:
            raise TypeError(f"TaskBatch '{self.batch_id}' expected Task instances; got {sorted(bad_types)}.")

        # Enforce uniqueness of task_ids within the batch using Counter
        duplicate_task_ids = [task_id
                              for task_id, count in Counter(t.task_id for t in self.tasks).items()
                              if count > 1]
        if len(duplicate_task_ids) > 0:
            raise ValueError(f"Duplicate task_id(s) inside TaskBatch '{self.batch_id}': {sorted(duplicate_task_ids)}")

        # Validate optional container types before copying
        if not isinstance(self.metadata, dict):
            raise TypeError(f"TaskBatch '{self.batch_id}' metadata must be a dict; got {type(self.metadata).__name__}.")
        if not isinstance(self.resources, dict):
            raise TypeError(f"TaskBatch '{self.batch_id}' resources must be a dict; got {type(self.resources).__name__}.")

        # Store defensive shallow copies to prevent external caller list/dict aliasing
        self.tasks = list(self.tasks)
        self.metadata = dict(self.metadata)
        self.resources = dict(self.resources)

    @property
    def n_tasks(self) -> int:
        """Total number of Tasks in this TaskBatch"""
        return len(self.tasks)

    def to_dict(self) -> dict[str, Any]:
        """Recursively serialize TaskBatch and all contained Tasks to a JSON-compatible dict."""
        return {
            "batch_id": self.batch_id,
            "tasks": [task.to_dict() for task in self.tasks],
            "metadata": dict(self.metadata),
            "resources": dict(self.resources),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskBatch:
        """Recursively reconstruct a TaskBatch (and re-run all validation checks) from a dict."""
        required = {"batch_id", "tasks"}
        missing = required - set(data.keys())
        if len(missing) > 0:
            raise ValueError(f"Missing required TaskBatch fields: {sorted(missing)}")

        raw_tasks = data["tasks"]
        if not isinstance(raw_tasks, list):
            raise TypeError(f"TaskBatch '{data['batch_id']}' field 'tasks' must be a list; got {type(raw_tasks).__name__}.")

        return cls(batch_id=data["batch_id"],
                   tasks=[Task.from_dict(item) for item in raw_tasks],
                   metadata=dict(data.get("metadata", {})),
                   resources=dict(data.get("resources", {})))

    def save(self, path: Path) -> None:
        """Write serialized TaskBatch to disk as formatted JSON without overwriting."""
        if path.exists():
            raise FileExistsError(f"TaskBatch file already exists: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> TaskBatch:
        """Load and deserialize a TaskBatch (and its Tasks) from a JSON file."""
        if not path.is_file():
            raise FileNotFoundError(f"TaskBatch file not found: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data)

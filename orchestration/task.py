from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
from typing import Any

from orchestration import validate_id


@dataclass
class Task:
    """
    Atomic, domain-agnostic execution specification of 1+ sequential commands.

    All commands in `commands` execute sequentially in order. Like a database
    transaction, the Task succeeds and commits its outputs if and only if every
    command exits 0.

    Attributes:
        task_id: Unique identifier for this task.
        commands: Ordered list of argument vectors (argv lists) executed sequentially
            via subprocess without a shell.
        input_dir: Path to a non-empty directory containing resolved input files
            for this task.
        metadata: Arbitrary key-value pairs preserved for provenance and filtering.
    """

    task_id: str
    commands: list[list[str]]
    input_dir: Path
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Validate top-level Task identifier and non-empty command list
        validate_id(self.task_id, "task_id")

        if not isinstance(self.commands, list) or len(self.commands) == 0:
            raise ValueError(f"Task '{self.task_id}' must specify a non-empty list of commands.")

        # Validate each command is a non-empty list of non-empty strings without leading/trailing whitespace
        for idx, cmd in enumerate(self.commands):
            if (not isinstance(cmd, list)
                    or len(cmd) == 0
                    or not all(isinstance(arg, str) and len(arg) > 0 and arg.strip() == arg for arg in cmd)):
                raise ValueError(
                    f"Task '{self.task_id}' command at index {idx} must be a non-empty list of non-empty "
                    f"strings without leading or trailing whitespace (e.g. ['ls', '-l']); got {cmd!r}.")

        # Validate input_dir exists, is a directory, and is non-empty
        if self.input_dir is None or not isinstance(self.input_dir, (Path, str)):
            raise TypeError(f"Task '{self.task_id}' requires a valid Path or str input_dir.")

        resolved_input = Path(self.input_dir)
        if not resolved_input.is_dir():
            raise FileNotFoundError(f"Task '{self.task_id}' input_dir does not exist or is not a directory: {resolved_input}")
        if len(list(resolved_input.iterdir())) == 0:
            raise ValueError(f"Task '{self.task_id}' input_dir is empty: {resolved_input}")

        # Validate optional metadata container type
        if not isinstance(self.metadata, dict):
            raise TypeError(f"Task '{self.task_id}' metadata must be a dict; got {type(self.metadata).__name__}.")

        # Store defensive shallow copies to prevent external caller list/dict mutation risk
        self.commands = [list(cmd) for cmd in self.commands]
        self.input_dir = resolved_input
        self.metadata = dict(self.metadata) # store a copy to reduce mutation risk

    def stage_inputs(self, target_dir: Path) -> None:
        """Copy this task's resolved input directory into a non-existent target_dir."""
        if target_dir.exists():
            raise FileExistsError(f"Target directory '{target_dir}' already exists; refusing to stage inputs for task "
                                  f"'{self.task_id}' to prevent cross-task data pollution.")

        target_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self.input_dir, target_dir)

    def to_dict(self) -> dict[str, Any]:
        """Serialize Task to a JSON-compatible dictionary."""
        return {
            "task_id": self.task_id,
            "commands": [list(cmd) for cmd in self.commands],
            "input_dir": str(self.input_dir),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Task:
        """Reconstruct a Task instance (and re-run all validation checks) from a dict."""
        required = {"task_id", "commands", "input_dir"}
        missing = required - set(data.keys())
        if len(missing) > 0:
            raise ValueError(f"Missing required Task field(s): {sorted(missing)}")

        raw_input_dir = data["input_dir"]
        return cls(
            task_id=data["task_id"],
            commands=data["commands"],
            input_dir=Path(raw_input_dir) if isinstance(raw_input_dir, (Path, str)) else raw_input_dir,
            metadata=dict(data.get("metadata", {})),
        )

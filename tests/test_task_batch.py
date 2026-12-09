from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import sciris as sc

from orchestration.task import Task
from orchestration.task_batch import TaskBatch


@pytest.fixture
def sample_tasks(tmp_path: Path) -> list[Task]:
    """Create a pair of valid, independent Task objects with isolated input directories."""
    tasks: list[Task] = []
    for idx in range(2):
        task_input = Path(tmp_path, f"task_{idx:03d}_inputs")
        task_input.mkdir(parents=True, exist_ok=False)
        Path(task_input, "config.json").write_text(f'{{"seed": {idx}}}', encoding="utf-8")
        task = Task(task_id=f"task_{idx:03d}", commands=[["python", "run.py", "--seed", str(idx)]],
                    input_dir=task_input, metadata={"seed": idx})
        tasks.append(task)
    return tasks


#
# instantiation tests


@sc.timer()
def test_init_validation(sample_tasks: list[Task]) -> None:
    """Ensure batch_id, tasks, metadata, and resources are validated on instantiation."""
    # Valid instantiation with explicit metadata and compute resource hints
    batch_id = "batch_000"
    metadata = {"cohort": "group_a"}
    resources = {"cpu": "2", "memory": "4Gi"}
    batch = TaskBatch(batch_id=batch_id, tasks=sample_tasks, metadata=metadata, resources=resources)
    assert batch.batch_id == batch_id
    assert batch.tasks == sample_tasks
    assert batch.n_tasks == 2
    assert batch.metadata == metadata
    assert batch.resources == resources

    # Invalid batch_id values (empty, whitespace, disallowed characters, bad prefix, >63 chars, non-str)
    for bad_id in ["", " batch_000 ", "batch 000", " ", "-bad", "_bad", "bad/id", "a" * 64, None, 123]:
        with pytest.raises(ValueError, match="batch_id"):
            TaskBatch(batch_id=bad_id, tasks=sample_tasks)


    # Invalid tasks container values (empty list or non-list container)
    for bad_tasks in [[], tuple(sample_tasks), "task_000", None]:
        with pytest.raises(ValueError, match="tasks|Task"):
            TaskBatch(batch_id="batch_000", tasks=bad_tasks)

    # Invalid element types inside tasks list
    for bad_tasks in [[sample_tasks], ["not_a_task"], [99]]:
        with pytest.raises(TypeError, match="TaskBatch .* expected Task instances"):
            TaskBatch(batch_id="batch_000", tasks=bad_tasks)

    # Invalid optional metadata and resources container types
    with pytest.raises(TypeError, match="metadata"):
        TaskBatch(batch_id="batch_000", tasks=sample_tasks, metadata=[("wrong", "type")])
    with pytest.raises(TypeError, match="resources"):
        TaskBatch(batch_id="batch_000", tasks=sample_tasks, resources=["cpu=2"])


@sc.timer()
def test_init_duplicate_task_ids(sample_tasks: list[Task]) -> None:
    """Ensure duplicate task_ids within the same TaskBatch are rejected on instantiation."""
    # Construct a second Task sharing the exact same task_id as sample_tasks[0]
    duplicate_task = Task(task_id=sample_tasks[0].task_id, commands=[["echo", "hi"]], input_dir=sample_tasks[0].input_dir)
    sample_tasks.append(duplicate_task)

    # Instantiation should fail and report the colliding task_id
    with pytest.raises(ValueError, match=f"Duplicate task_id.*{sample_tasks[0].task_id}"):
        TaskBatch(batch_id="batch_dup", tasks=sample_tasks)


@sc.timer()
def test_init_defensive_copies(sample_tasks: list[Task]) -> None:
    """Ensure mutating caller-supplied tasks, metadata, or resources after init does not mutate the TaskBatch."""
    # Keep references to the caller's original mutable containers
    tasks = list(sample_tasks)
    original_tasks = deepcopy(tasks)
    metadata = {"priority": "high"}
    original_metadata = deepcopy(metadata)
    resources = {"cpu": "1"}
    original_resources = deepcopy(resources)

    batch = TaskBatch(batch_id="batch_copy", tasks=tasks, metadata=metadata, resources=resources)

    # Mutate all external caller containers after TaskBatch creation
    tasks.pop()
    metadata["priority"] = "tampered"
    resources["cpu"] = "64"

    # Verify internal TaskBatch state remains completely isolated
    assert batch.n_tasks == 2
    assert batch.tasks == original_tasks
    assert batch.metadata == original_metadata
    assert batch.resources == original_resources


#
# serialization & persistence tests


@sc.timer()
def test_to_dict_works(sample_tasks: list[Task]) -> None:
    """Ensure to_dict returns a JSON-compatible dictionary with independent copies."""
    batch_id = "batch_001"
    metadata = {"some_number": 10}
    resources = {"memory": "8Gi"}
    batch = TaskBatch(batch_id=batch_id, tasks=sample_tasks, metadata=metadata, resources=resources)

    # Verify serialized object stores the info and tasks are serialized, too
    data = batch.to_dict()
    assert data == {
        "batch_id": batch_id,
        "tasks": [t.to_dict() for t in sample_tasks],
        "metadata": metadata,
        "resources": resources,
    }

    # Mutating returned dict should not alter internal TaskBatch state
    data["tasks"] = []
    data["metadata"]["some_number"] = 999
    data["resources"]["memory"] = "128Gi"
    assert batch.n_tasks == 2
    assert batch.metadata == metadata
    assert batch.resources == resources


@sc.timer()
def test_roundtrip_serialization(sample_tasks: list[Task]) -> None:
    """Ensure TaskBatch.from_dict(batch.to_dict()) reconstructs an equivalent TaskBatch and defaults optional fields."""
    # Full round-trip with explicit metadata and resources
    original = TaskBatch( batch_id="some_batch_id", tasks=sample_tasks, metadata={"scenario": "baseline"},
                          resources={"cpu": "4", "memory": "16Gi"})
    reconstructed = TaskBatch.from_dict(original.to_dict())
    assert reconstructed == original


@sc.timer()
def test_from_dict_yields_empty_metadata_and_resources_when_omitted(sample_tasks: list[Task]) -> None:
    # Optional metadata and resources omitted from dict should default to {}
    minimal_dict = {"batch_id": "batch_min", "tasks": [sample_tasks[0].to_dict()]}
    minimal = TaskBatch.from_dict(minimal_dict)
    assert minimal.metadata == {}
    assert minimal.resources == {}

@sc.timer()
def test_from_dict_validation(sample_tasks: list[Task]) -> None:
    """Ensure from_dict validates required keys and field types before constructing TaskBatch."""
    valid_dict = {"batch_id": "batch_001", "tasks": [sample_tasks[0].to_dict()]}

    # Removing any required field should raise ValueError listing the missing key
    for key in valid_dict:
        incomplete = deepcopy(valid_dict)
        incomplete.pop(key)
        with pytest.raises(ValueError, match="Missing required TaskBatch fields"):
            TaskBatch.from_dict(incomplete)

    # Non-list 'tasks' field should raise TypeError before iterating elements
    bad_tasks_dict = {"batch_id": "batch_001", "tasks": "not_a_list"}
    with pytest.raises(TypeError, match="field 'tasks' must be a list"):
        TaskBatch.from_dict(bad_tasks_dict)


@sc.timer()
def test_save_and_load_persistence(tmp_path: Path, sample_tasks: list[Task]) -> None:
    """Ensure save() writes JSON cleanly without overwriting and load() restores the TaskBatch."""
    original = TaskBatch(batch_id="batch_id", tasks=sample_tasks, metadata={"tag": "v1"}, resources={"cpu": "2"})

    # Save to a nested path whose parent directories do not exist yet and ensure the batch json exists after .save()
    batch_file = Path(tmp_path, "nested", "batches", "batch_disk.json")
    assert not batch_file.parent.exists()
    assert not batch_file.parent.parent.exists()
    original.save(batch_file)
    assert batch_file.is_file()

    # Loading the saved JSON file should reconstruct an identical TaskBatch
    loaded = TaskBatch.load(batch_file)
    assert loaded == original

    # Saving again to the same path must raise FileExistsError rather than overwriting
    with pytest.raises(FileExistsError, match="already exists"):
        original.save(batch_file)

@sc.timer()
def test_loading_a_missing_test_batch_file_raises(tmp_path: Path, sample_tasks: list[Task]) -> None:
    # Loading a non-existent file must raise FileNotFoundError
    missing_file = Path(tmp_path, "nested", "batches", "does_not_exist.json")
    with pytest.raises(FileNotFoundError, match="not found"):
        TaskBatch.load(missing_file)

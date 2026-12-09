from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import sciris as sc

from orchestration.job import Job
from orchestration.task import Task
from orchestration.task_batch import TaskBatch


@pytest.fixture
def sample_batches(tmp_path: Path) -> list[TaskBatch]:
    """Create two valid, independent TaskBatches with unique batch_ids and task_ids."""
    batches: list[TaskBatch] = []
    for batch_idx in range(2):
        tasks: list[Task] = []
        for index in range(2):
            uid = f"b{batch_idx:02d}_t{index:02d}"
            task_input = Path(tmp_path, f"inputs_{uid}")
            task_input.mkdir(parents=True, exist_ok=False)
            Path(task_input, "config.json").write_text(f'{{"uid": "{uid}"}}', encoding="utf-8")
            tasks.append(Task(task_id=f"task_{uid}", commands=[["python", "run.py", "--id", uid]],
                              input_dir=task_input, metadata={"uid": uid}))
        batches.append(TaskBatch(batch_id=f"batch_{batch_idx:02d}", tasks=tasks, metadata={"batch_idx": batch_idx}))
    return batches


@pytest.fixture
def sample_shared_assets(tmp_path: Path) -> list[Path]:
    """Create shared file and directory assets on disk for Job tests."""
    asset_file = Path(tmp_path, "shared_data.csv")
    asset_file.write_text("col_a,col_b\n1,2\n", encoding="utf-8")

    asset_dir = Path(tmp_path, "shared_lib")
    asset_dir.mkdir(parents=True, exist_ok=False)
    Path(asset_dir, "helper.py").write_text("VALUE = 42\n", encoding="utf-8")

    return [asset_file, asset_dir]


#
# instantiation & validation tests


@sc.timer()
def test_init_validation(sample_batches: list[TaskBatch], sample_shared_assets: list[Path]) -> None:
    """Ensure job_id, batches, shared_assets, and metadata are validated on instantiation."""
    # Valid instantiation with shared_assets, metadata, and derived n_batches / n_tasks properties
    job_id = "job_2026_01"
    metadata = {"study": "baseline"}
    job = Job(job_id=job_id, batches=sample_batches, shared_assets=sample_shared_assets, metadata=metadata)
    assert job.job_id == job_id
    assert job.batches == sample_batches
    assert job.shared_assets == sample_shared_assets
    assert job.metadata == metadata
    assert job.n_batches == len(sample_batches)
    assert job.n_tasks == sum([batch.n_tasks for batch in sample_batches])

    # Invalid job_id values (empty, whitespace, disallowed characters, bad prefix, >63 chars, non-str)
    for bad_id in ["", " job_001 ", "job 001", " ", "-bad", "_bad", "bad/id", "a" * 64, None, 123]:
        with pytest.raises(ValueError, match="job_id"):
            Job(job_id=bad_id, batches=sample_batches)

    # Invalid batches container values (empty list or non-list container)
    for bad_batches in [[], tuple(sample_batches), "batch_00", None]:
        with pytest.raises(ValueError, match="batches|TaskBatch"):
            Job(job_id="job_001", batches=bad_batches)

    # Invalid element types inside batches list
    for bad_batches in [[sample_batches], ["not_a_batch"], [99]]:
        with pytest.raises(TypeError, match="Job .* expected TaskBatch instances"):
            Job(job_id="job_001", batches=bad_batches)

    # Invalid optional shared_assets and metadata container types
    with pytest.raises(TypeError, match="shared_assets"):
        Job(job_id="job_001", batches=sample_batches, shared_assets=tuple(sample_shared_assets))
    with pytest.raises(TypeError, match="metadata"):
        Job(job_id="job_001", batches=sample_batches, metadata=[("wrong", "type")])


@sc.timer()
def test_init_duplicate_ids(sample_batches: list[TaskBatch]) -> None:
    """Ensure unique batch_ids and unique task_ids among the combined set of batches."""
    # check duplicate batch_id detection by creating a TaskBatch that is invalid only by having a duplicate id
    input_dir = Path(sample_batches[0].tasks[0].input_dir.parent, "extra_inputs")
    input_dir.mkdir(parents=True, exist_ok=False)
    Path(input_dir, "in.txt").write_text("ok", encoding="utf-8")
    task = Task(task_id="task_unique", commands=[["echo", "ok"]], input_dir=input_dir)
    dup_batch = TaskBatch(batch_id=sample_batches[0].batch_id, tasks=[task])  # Task is different, TaskBatch id is not

    with pytest.raises(ValueError, match=f"Duplicate batch_id.*{sample_batches[0].batch_id}"):
        Job(job_id="job_dup_batch", batches=[sample_batches[0], dup_batch])

    # check for duplicate task_id across two batches with distinct batch_ids
    colliding_task_id = sample_batches[0].tasks[0].task_id
    colliding_task = Task(task_id=colliding_task_id, commands=[["echo", "dup"]], input_dir=input_dir)
    with_dup_task_id = TaskBatch(batch_id="batch_distinct", tasks=[colliding_task])

    with pytest.raises(ValueError, match=f"Duplicate task_id.*{colliding_task_id}"):
        Job(job_id="job_dup_task", batches=[sample_batches[0], with_dup_task_id])


@sc.timer()
def test_init_shared_assets_validation(tmp_path: Path, sample_batches: list[TaskBatch],
                                       sample_shared_assets: list[Path]) -> None:
    """Ensure shared_assets normalizes str paths, rejects missing paths, and rejects duplicate target names."""
    # String paths in shared_assets are normalized to Path objects
    str_assets = [str(p) for p in sample_shared_assets]
    job = Job(job_id="job_str_assets", batches=sample_batches, shared_assets=str_assets)
    assert all(isinstance(p, Path) for p in job.shared_assets)
    assert job.shared_assets == sample_shared_assets

    # Missing shared asset path must raise FileNotFoundError
    missing_asset = Path(tmp_path, "missing_shared.csv")
    with pytest.raises(FileNotFoundError, match="missing shared asset"):
        Job(job_id="job_missing_asset", batches=sample_batches, shared_assets=[missing_asset])

    # Two distinct source paths sharing the same filename must raise FileExistsError
    alt_dir = Path(tmp_path, "alt_source")
    alt_dir.mkdir(parents=True, exist_ok=False)
    colliding_asset = Path(alt_dir, sample_shared_assets[0].name)
    colliding_asset.write_text("duplicate name\n", encoding="utf-8")

    with pytest.raises(FileExistsError, match=f"Duplicate shared asset target name.*{colliding_asset.name}"):
        Job(job_id="job_dup_asset", batches=sample_batches, shared_assets=[sample_shared_assets[0], colliding_asset])


@sc.timer()
def test_init_defensive_copies(sample_batches: list[TaskBatch], sample_shared_assets: list[Path]) -> None:
    """Ensure mutating caller-supplied batches, shared_assets, or metadata after init does not mutate the Job."""
    # Keep references to external caller containers
    batches = list(sample_batches)
    original_batches = deepcopy(batches)
    assets = list(sample_shared_assets)
    original_assets = list(assets)
    metadata = {"owner": "team_a"}
    original_metadata = deepcopy(metadata)

    job = Job(job_id="job_copy", batches=batches, shared_assets=assets, metadata=metadata)

    # Mutate external caller containers after Job instantiation
    batches.pop()
    assets.pop()
    metadata["owner"] = "tampered"

    # Verify internal Job state remains completely isolated
    assert job.n_batches == 2
    assert job.batches == original_batches
    assert job.shared_assets == original_assets
    assert job.metadata == original_metadata


#
# serialization & persistence tests


@sc.timer()
def test_to_dict_works(sample_batches: list[TaskBatch], sample_shared_assets: list[Path]) -> None:
    """Ensure to_dict returns a JSON-compatible dictionary with independent copies."""
    job_id = "job_dict"
    metadata = {"version": 1}
    job = Job(job_id=job_id, batches=sample_batches, shared_assets=sample_shared_assets, metadata=metadata)

    # Verify serialized payload matches expected structure
    data = job.to_dict()
    assert data == {
        "job_id": job_id,
        "batches": [b.to_dict() for b in sample_batches],
        "shared_assets": [str(p) for p in sample_shared_assets],
        "metadata": metadata
    }

    # Mutating returned dict should not alter internal Job state
    data["batches"] = []
    data["shared_assets"] = []
    data["metadata"]["version"] = 999
    assert job.n_batches == 2
    assert job.shared_assets == sample_shared_assets
    assert job.metadata == metadata


@sc.timer()
def test_roundtrip_serialization(sample_batches: list[TaskBatch], sample_shared_assets: list[Path]) -> None:
    """Ensure Job.from_dict(job.to_dict()) reconstructs an equivalent Job and defaults optional fields."""
    # Full round-trip with explicit shared_assets and metadata
    original = Job(job_id="job_rt", batches=sample_batches, shared_assets=sample_shared_assets, metadata={"run": "prod"})
    reconstructed = Job.from_dict(original.to_dict())
    assert reconstructed == original

    # Optional shared_assets and metadata omitted from dict default to [] and {}
    minimal_dict = {"job_id": "job_min", "batches": [sample_batches[0].to_dict()]}
    minimal = Job.from_dict(minimal_dict)
    assert minimal.shared_assets == []
    assert minimal.metadata == {}


@sc.timer()
def test_from_dict_validation(sample_batches: list[TaskBatch]) -> None:
    """Ensure from_dict validates required keys and field types before constructing Job."""
    valid_dict = {"job_id": "job_001", "batches": [sample_batches[0].to_dict()]}

    # Removing any required field should raise ValueError listing the missing key
    for key in valid_dict:
        incomplete = deepcopy(valid_dict)
        incomplete.pop(key)
        with pytest.raises(ValueError, match="Missing required Job fields"):
            Job.from_dict(incomplete)

    # Non-list 'batches' field should raise TypeError before iterating elements
    bad_batches_dict = {"job_id": "job_001", "batches": "not_a_list"}
    with pytest.raises(TypeError, match="field 'batches' must be a list"):
        Job.from_dict(bad_batches_dict)


@sc.timer()
def test_save_and_load_persistence(tmp_path: Path, sample_batches: list[TaskBatch],
                                   sample_shared_assets: list[Path]) -> None:
    """Ensure save() writes JSON cleanly without overwriting and load() restores the Job."""
    original = Job(job_id="job_persist", batches=sample_batches, shared_assets=sample_shared_assets,
                   metadata={"tag": "v1"})

    # Save to a nested path whose parent directories do not exist yet
    job_file = Path(tmp_path, "nested", "jobs", "job.json")
    assert not job_file.parent.exists()
    assert not job_file.parent.parent.exists()
    original.save(job_file)
    assert job_file.is_file()

    # Loading the saved JSON file should reconstruct an identical Job
    loaded = Job.load(job_file)
    assert loaded == original

    # Saving again to the same path must raise FileExistsError rather than overwriting
    with pytest.raises(FileExistsError, match="already exists"):
        original.save(job_file)

    # Loading a non-existent file must raise FileNotFoundError
    missing_file = Path(tmp_path, "nested", "jobs", "does_not_exist.json")
    with pytest.raises(FileNotFoundError, match="not found"):
        Job.load(missing_file)

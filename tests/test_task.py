from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import sciris as sc

from orchestration.task import Task


@pytest.fixture
def sample_input_dir(tmp_path: Path) -> Path:
    """Create a minimal non-empty input directory for Task tests."""
    input_dir = Path(tmp_path, "task_inputs")
    input_dir.mkdir(parents=True, exist_ok=False)
    Path(input_dir, "params.json").write_text('{"seed": 42}', encoding="utf-8")
    return input_dir


#
# instantiation tests


@sc.timer()
def test_init_validation(sample_input_dir: Path) -> None:
    """Ensure task_id, commands, and metadata arguments are validated on instantiation."""
    # Valid instantiation (including str input_dir normalized to Path)
    task_id = "task_001"
    metadata = {"seed": 42}
    task = Task(task_id=task_id, commands=[["python", "run.py", "--seed", "42"]], input_dir=str(sample_input_dir),
                metadata=metadata)
    assert task.task_id == task_id
    assert task.input_dir == sample_input_dir
    assert isinstance(task.input_dir, Path)
    assert task.metadata == metadata

    # Invalid task_id values (empty, whitespace, disallowed characters, bad prefix, >63 chars, non-str)
    for bad_id in ["", " not_valid ", "not valid", " ", "-bad", "_bad", "bad/id", "a" * 64, None, 123]:
        with pytest.raises(ValueError, match="task_id"):
            Task(task_id=bad_id, commands=[["echo", "hi"]], input_dir=sample_input_dir)

    # Invalid commands values
    bad_commands_cases = [
        [],                     # empty outer list
        "echo hi",              # string instead of list[list[str]]
        [[]],                   # empty inner command
        ["echo hi"],            # inner element is str instead of list[str]
        [["echo", ""]],         # empty string argument
        [["echo", 123]],        # non-string argument
        [[" echo ", " 123 "]],  # spaces in command strings (must have no space padding)
    ]
    for bad_commands in bad_commands_cases:
        with pytest.raises(ValueError, match="commands|command"):
            Task(task_id="task_001", commands=bad_commands, input_dir=sample_input_dir)

    # Invalid metadata container type
    with pytest.raises(TypeError, match="metadata"):
        Task(task_id="task_001", commands=[["echo", "hi"]], input_dir=sample_input_dir, metadata=[("seed", 42)])


@sc.timer()
def test_init_invalid_input_dir(tmp_path: Path) -> None:
    """Ensure input_dir rejects None/bad types, missing paths, files, and empty directories."""
    # None or non-Path/str types
    for bad_type in [None, 123, ["a/b"]]:
        with pytest.raises(TypeError, match="input_dir"):
            Task(task_id="task_001", commands=[["echo", "hi"]], input_dir=bad_type)

    # Non-existent directory path
    missing_dir = Path(tmp_path, "does_not_exist")
    with pytest.raises(FileNotFoundError, match="input_dir"):
        Task(task_id="task_001", commands=[["echo", "hi"]], input_dir=missing_dir)

    # Regular file instead of directory
    file_path = Path(tmp_path, "not_a_dir.txt")
    file_path.write_text("hello", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="input_dir"):
        Task(task_id="task_001", commands=[["echo", "hi"]], input_dir=file_path)

    # Existing but empty directory
    empty_dir = Path(tmp_path, "empty_dir")
    empty_dir.mkdir(parents=True, exist_ok=False)
    with pytest.raises(ValueError, match="empty"):
        Task(task_id="task_001", commands=[["echo", "hi"]], input_dir=empty_dir)


@sc.timer()
def test_init_defensive_copies(sample_input_dir: Path) -> None:
    """Ensure mutating caller-supplied commands or metadata after init does not mutate the Task."""
    inner_cmd = ["python", "run.py"]
    caller_commands = [inner_cmd]
    caller_metadata = {"cohort": "baseline"}

    task = Task(task_id="task_001", commands=caller_commands, input_dir=sample_input_dir, metadata=caller_metadata)

    inner_cmd.append("--mutated")
    caller_commands.append(["echo", "extra"])
    caller_metadata["cohort"] = "tampered"

    assert task.commands == [["python", "run.py"]]
    assert task.metadata == {"cohort": "baseline"}


#
# staging tests


@sc.timer()
def test_raises_when_staging_dir_exists(tmp_path: Path, sample_input_dir: Path) -> None:
    """Ensure stage_inputs raises FileExistsError if target_dir already exists."""
    task = Task(task_id="task_001", commands=[["echo", "hi"]], input_dir=sample_input_dir)
    existing_target = Path(tmp_path, "already_exists")
    existing_target.mkdir(parents=True, exist_ok=False)

    with pytest.raises(FileExistsError, match="already exists"):
        task.stage_inputs(existing_target)


@sc.timer()
def test_stages_files_properly(tmp_path: Path) -> None:
    """Ensure stage_inputs creates missing parents and copies nested files/directories intact."""
    # create a nested directory structure
    source_dir = Path(tmp_path, "complex_inputs")
    nested_dir = Path(source_dir, "sub_a", "sub_b")
    nested_dir.mkdir(parents=True, exist_ok=False)

    # add a top-level file and a nested file
    top_file = Path(source_dir, "top.file")
    nested_file = Path(nested_dir, "nested.file")
    top_file_data = "seed = 7"
    top_file.write_text(top_file_data, encoding="utf-8")
    nested_file_data = b"\x00\x01\x02\x03"
    nested_file.write_bytes(nested_file_data)

    task = Task(task_id="task_nested", commands=[["echo", "ok"]], input_dir=source_dir)

    # Ensure directories are created as needed for the target during the staging process
    target_dir = Path(tmp_path, "some", "arbitrary", "target", "dir")
    assert not target_dir.exists()
    assert not target_dir.parent.exists()
    assert not target_dir.parent.parent.exists()
    assert not target_dir.parent.parent.parent.exists()
    task.stage_inputs(target_dir)
    assert target_dir.is_dir()

    # Now ensure data was staged exactly
    assert Path(target_dir, "top.file").read_text(encoding="utf-8") == top_file_data
    assert Path(target_dir, "sub_a", "sub_b", "nested.file").read_bytes() == nested_file_data


#
# serialization tests


@sc.timer()
def test_to_dict_works(sample_input_dir: Path) -> None:
    """Ensure to_dict returns a JSON-compatible dictionary with independent copies."""
    task_id = "task_001" ; commands = [["python", "sim.py", "--n", "10"]] ; metadata = {"replicate": 0}
    task = Task(task_id=task_id, commands=commands, input_dir=sample_input_dir, metadata=metadata)

    payload = task.to_dict()
    assert payload == {
        "task_id": task_id,
        "commands": commands,
        "input_dir": str(sample_input_dir),
        "metadata": metadata
    }

    # Mutating returned dict should not mutate internal Task state
    payload["commands"][0].append("--dirty")
    payload["metadata"]["replicate"] = 999
    assert task.commands == commands
    assert task.metadata == metadata


@sc.timer()
def test_roundtrip_serialization(sample_input_dir: Path) -> None:
    """Ensure Task.from_dict(task.to_dict()) reconstructs an equivalent Task and defaults metadata."""
    original = Task(task_id="task_rt", commands=[["python", "step1.py"], ["python", "step2.py"]],
                    input_dir=sample_input_dir, metadata={"scenario": "high_coverage", "seed": 11})
    reconstructed = Task.from_dict(original.to_dict())
    assert reconstructed == original


@sc.timer()
def test_from_dict_yields_empty_metadata_when_omitted(sample_input_dir: Path) -> None:
    # Optional metadata omitted from dict defaults to {}
    task_dict = {"task_id": "task_min", "commands": [["echo", "ok"]], "input_dir": str(sample_input_dir)}
    task = Task.from_dict(task_dict)
    assert task.metadata == {}


@sc.timer()
def test_from_dict_raises_when_missing_required_keys(sample_input_dir: Path) -> None:
    """Ensure from_dict raises ValueError listing missing required fields."""
    task_dict = {
        "task_id": "some_task_id",
        "commands": [["some", "command"]],
        "input_dir": "some_input_dir",
    }
    for key in task_dict.keys():
        missing_dict = deepcopy(task_dict)
        missing_dict.pop(key)
        with pytest.raises(ValueError, match="Missing required Task field"):
            Task.from_dict(missing_dict)

    with pytest.raises(ValueError, match="input_dir"):
        Task.from_dict({"task_id": "task_001", "commands": [["echo", "hi"]]})


@sc.timer()
def test_from_dict_raises_on_None_input_dir() -> None:
    """Ensure from_dict rejects None input_dir via __post_init__ type validation."""
    with pytest.raises(TypeError, match="input_dir"):
        Task.from_dict({"task_id": "task_001", "commands": [["echo", "hi"]], "input_dir": None})
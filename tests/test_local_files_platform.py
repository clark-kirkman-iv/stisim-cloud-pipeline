from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
import stat
import sys
from unittest.mock import patch

import pytest
import sciris as sc

from orchestration.job import Job
from orchestration.local_files_platform import LocalFilesPlatform
from orchestration.task import Task
from orchestration.task_batch import TaskBatch

WORKER_SCRIPT = Path(Path(__file__).parent, "scripts", "worker.py")
TRIVIAL_PASSING_COMMANDS = [[sys.executable, "-c", "pass"]]  # for tests that just need a command that runs successfully
TRIVIAL_FAILING_COMMANDS = [[sys.executable, "-c", "import sys; sys.exit(1)"]]  # for tests that need a command to fail with no other constraints
ARBITRARY_COMMANDS = [["some_command", "some_arg"]]
ANY_TASK_ID = "task_id"
ANY_BATCH_ID = "batch_id"
ANY_JOB_ID = "job_id"

def _make_task(tmp_path: Path, task_id: str, commands: list[list[str]],
               input_files: dict | None = None, metadata: dict | None = None) -> Task:
    """Create a Task with a temporary input directory populated from input_files."""
    input_files = {"default.txt": "ok"} if input_files is None else input_files
    input_dir = Path(tmp_path, "raw_inputs", task_id)
    _make_assets(dir_root=input_dir, assets=input_files)
    return Task(task_id=task_id, commands=commands, input_dir=input_dir, metadata=metadata or {})

def _can_create_symlinks() -> bool:
    """
    Return True if the current OS user can create symlinks (false on Windows without Developer Mode).
    Purpose is to make sure the tests can pass in any OS, including Windows without Developer Mode which does not
    allow symlinks. Real code is executed in Linux in a container. This is a "Windows without Developer Mode on
    LocalFilesPlatform" specific issue (almost exclusively for developers).
    """
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp, "target.txt")
        target.write_text("ok", encoding="utf-8")
        link = Path(tmp, "link.txt")
        try:
            link.symlink_to(target)
            return True
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                return False
            raise

_CAN_SYMLINK = _can_create_symlinks()

@pytest.fixture
def stage_root(tmp_path: Path) -> Path:
    """Provide an isolated temporary staging root directory."""
    return Path(tmp_path, "stage")


JOB_ASSET_STRUCTURE = {
    'job_assets': {
        'data': {
            'demographics.csv': 'age,pop\n25,1000\n'
        },
        'constants.py': "print('hello world')"
    }
}


def _make_assets(dir_root, assets, asset_paths: list = None, level: int = 0):
    asset_paths = [] if asset_paths is None else asset_paths
    dir_root.mkdir(parents=True, exist_ok=True)
    for item_name, item in assets.items():
        item_path = Path(dir_root, item_name)
        if isinstance(item, dict):
            # it is a directory specification, create and descend
            item_path.mkdir(parents=True, exist_ok=False)
            _make_assets(dir_root=item_path, assets=item, asset_paths=asset_paths, level=level + 1)
        elif isinstance(item, str):
            # item is file data, to be written to a file determined by item_name
            item_path.write_text(item, encoding="utf-8")
        else:
            raise TypeError(f'Cannot make an asset from an item of type: {type(item)}')
        if level == 1:
            asset_paths.append(item_path)
    return asset_paths

@pytest.fixture
def job_assets(tmp_path: Path) -> list[Path]:
    """Create shared file and directory (with nested file) assets on disk for Job-level staging tests."""
    asset_paths = _make_assets(dir_root=tmp_path, assets=JOB_ASSET_STRUCTURE)
    return asset_paths

def _assert_assets_match(dir_root: Path, assets: dict) -> None:
    """
    Recursively verify that every directory and file in assets exists under dir_root with matching text. Note that
    this function directly mirrors creation in _make_assets, using JOB_ASSET_STRUCTURE in the same way
    """
    for item_name, item in assets.items():
        item_path = Path(dir_root, item_name)
        if isinstance(item, dict):
            assert item_path.is_dir()
            _assert_assets_match(dir_root=item_path, assets=item)
        elif isinstance(item, str):
            assert item_path.is_file()
            assert item_path.read_text(encoding="utf-8") == item
        else:
            raise TypeError(f"Unsupported asset spec type: {type(item)}")

#
# initialization & type validation


@sc.timer()
def test_instantiation_validates_args(stage_root: Path) -> None:
    """Ensure LocalFilesPlatform validates stage_root, keep_attempts, and cleanup_on_success on init."""
    # Valid instantiation normalizes str stage_root to Path and stores boolean flags
    platform = LocalFilesPlatform(stage_root=str(stage_root), keep_attempts=False, cleanup_on_success=True)
    assert platform.stage_root == stage_root
    assert isinstance(platform.stage_root, Path)
    assert platform.keep_attempts is False
    assert platform.cleanup_on_success is True

    # Empty, whitespace-only, None, or non-Path/str stage_root values must raise ValueError
    for bad_root in ["", "   ", None, 123]:
        with pytest.raises(ValueError, match="stage_root"):
            LocalFilesPlatform(stage_root=bad_root)

    # Non-boolean keep_attempts or cleanup_on_success values must raise TypeError
    with pytest.raises(TypeError, match="keep_attempts"):
        LocalFilesPlatform(stage_root=stage_root, keep_attempts="yes")

    with pytest.raises(TypeError, match="cleanup_on_success"):
        LocalFilesPlatform(stage_root=stage_root, cleanup_on_success=1)


#
# job staging


@sc.timer()
def test_get_job_stage_dir_regression(tmp_path: Path) -> None:
    """Ensure get_job_stage_dir deterministically returns Path(stage_root, job_id)."""
    platform = LocalFilesPlatform(stage_root=tmp_path)
    assert platform.get_job_stage_dir(job_id=ANY_JOB_ID) == Path(tmp_path, ANY_JOB_ID)


@sc.timer()
def test_staging_validates_args(tmp_path: Path) -> None:
    """Ensure stage_job enforces isinstance(job, Job)."""
    platform = LocalFilesPlatform(stage_root=tmp_path)
    for bad_job in [None, "job_001", 123, {"job_id": "job_001"}]:
        with pytest.raises(TypeError, match="Expected a Job instance"):
            platform.stage_job(job=bad_job)
    valid_task = _make_task(tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    valid_job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[valid_task])])
    platform.stage_job(job=valid_job)  # passing is implicit acceptance

@sc.timer()
def test_staging_raises_if_staging_dir_already_exists(tmp_path: Path, stage_root: Path) -> None:
    """Ensure stage_job raises FileExistsError when the target job staging directory already exists."""
    task = _make_task(tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task])])
    platform = LocalFilesPlatform(stage_root=stage_root)

    platform.stage_job(job=job)
    with pytest.raises(FileExistsError, match="already exists"):
        platform.stage_job(job=job)  # we already staged the job, there will be an existing staging dir, so error

@sc.timer()
def test_staging_raises_on_duplicate_job_asset_names(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _stage_job_assets raises FileExistsError if duplicate asset filenames reach staging."""
    asset_a = Path(tmp_path, "dir_a", "duplicate_name.csv")
    asset_b = Path(tmp_path, "dir_b", "duplicate_name.csv")
    asset_a.parent.mkdir(parents=True)
    asset_b.parent.mkdir(parents=True)
    asset_a.write_text("a\n", encoding="utf-8")
    asset_b.write_text("b\n", encoding="utf-8")

    task = _make_task(tmp_path, task_id="task_id", commands=ARBITRARY_COMMANDS)
    job = Job(job_id="job_id", batches=[TaskBatch(batch_id="batch_id", tasks=[task])], shared_assets=[asset_a])
    # Append colliding asset post-init to exercise platform-level defense-in-depth. Should not "normally" happen.
    job.shared_assets.append(asset_b)

    platform = LocalFilesPlatform(stage_root=stage_root)
    with pytest.raises(FileExistsError, match="Duplicate shared asset destination"):
        platform.stage_job(job=job)


@sc.timer()
def test_staging_writes_proper_batch_and_task_dir_structure_and_data(tmp_path: Path, stage_root: Path,
                                                                     job_assets: list[Path]) -> None:
    """Ensure stage_job copies shared assets, per-task inputs, batch JSONs, and canonical job.json."""
    task = _make_task(tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS, input_files={"params.json": '{"seed": 7}'})
    batch = TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task])
    job = Job(job_id=ANY_JOB_ID, batches=[batch], shared_assets=job_assets, metadata={"study": "baseline"})

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job=job)

    job_dir = platform.get_job_stage_dir(job_id=job.job_id)
    _assert_assets_match(dir_root=Path(job_dir, "assets"), assets=JOB_ASSET_STRUCTURE["job_assets"])
    assert Path(job_dir, "tasks", ANY_TASK_ID, "assets", "params.json").read_text(encoding="utf-8") == '{"seed": 7}'
    assert Path(job_dir, "batches", f"{ANY_BATCH_ID}.json").is_file()

    loaded_job = Job.load(Path(job_dir, "job.json"))
    assert loaded_job.job_id == ANY_JOB_ID
    assert loaded_job.metadata == {"study": "baseline"}
    assert loaded_job.batches[0].tasks[0].input_dir == Path(job_dir, "tasks", ANY_TASK_ID, "assets").resolve()


#
# running


@sc.timer()
def test_run_validates_args(stage_root: Path) -> None:
    """Ensure run() enforces isinstance(job, Job)."""
    platform = LocalFilesPlatform(stage_root=stage_root)
    for bad_job in [None, "job_001", 123]:
        with pytest.raises(TypeError, match="Expected a Job instance"):
            platform.run(job=bad_job)


@sc.timer()
def test_prepare_job_inputs_properly_populates_workspace_input_files(tmp_path: Path,
                                                                     job_assets: list[Path]) -> None:
    """Ensure _prepare_job_inputs copies all shared files and directories from staging into job_input_dir."""
    # treat the job assets as staged
    staged_assets_dir = job_assets[0].parent
    # This is where job assets/inputs are copied to from staging in order to make them available for upcoming Tasks to link/copy.
    job_input_dir = Path(tmp_path, "job_input_dir")
    job_input_dir.mkdir()

    platform = LocalFilesPlatform(stage_root=Path(tmp_path, "stage"))
    try:
        platform._prepare_job_inputs(job_assets_dir=staged_assets_dir, job_input_dir=job_input_dir)
        _assert_assets_match(dir_root=job_input_dir, assets=JOB_ASSET_STRUCTURE["job_assets"])
    finally:
        platform._restore_user_write(job_input_dir)  # simply to allow tmp_path to clean up without error


@sc.timer()
def test_prepare_job_inputs_sets_workspace_permissions_as_read_execute(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _prepare_job_inputs strips write permissions on job_input_dir and all nested contents."""
    platform = LocalFilesPlatform(stage_root=stage_root)
    staged_assets_dir = platform.get_job_assets_dir(job_id=ANY_JOB_ID)
    _make_assets(dir_root=staged_assets_dir, assets={"sub": {"data.txt": "readonly"}})

    job_input_dir = Path(tmp_path, "job_input_dir")
    job_input_dir.mkdir()

    write_mask = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    try:
        platform._prepare_job_inputs(job_assets_dir=staged_assets_dir, job_input_dir=job_input_dir)
        for path in [job_input_dir, *job_input_dir.rglob("*")]:
            assert (path.stat().st_mode & write_mask) == 0
    finally:
        platform._restore_user_write(job_input_dir)

@sc.timer()
def test_run_verifies_job_is_staged(tmp_path: Path, stage_root: Path) -> None:
    """Ensure run() raises FileNotFoundError when called on an unstaged Job."""
    task = _make_task(tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    job = Job(job_id="job_unstaged", batches=[TaskBatch(batch_id="batch_00", tasks=[task])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    with pytest.raises(FileNotFoundError, match="has not been staged"):
        platform.run(job)


@sc.timer()
def test_run_properly_records_a_single_failed_task(tmp_path: Path, stage_root: Path) -> None:
    """Ensure a single task failure fails its enclosing batch while leaving sibling batches succeeded."""
    task_ok_1 = _make_task(tmp_path, task_id="task_ok_1", commands=TRIVIAL_PASSING_COMMANDS)
    failing_task_id = "task_fail"
    task_fail = _make_task(tmp_path, task_id=failing_task_id, commands=TRIVIAL_FAILING_COMMANDS)
    task_ok_2 = _make_task(tmp_path, task_id="task_ok_2", commands=TRIVIAL_PASSING_COMMANDS)
    failing_batch_id = "batch_fail"
    job = Job(job_id="job_one_fail", batches=[TaskBatch(batch_id=failing_batch_id, tasks=[task_ok_1, task_fail]),
                                              TaskBatch(batch_id="batch_ok", tasks=[task_ok_2])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job)
    summary = platform.run(job)

    assert summary.all_succeeded is False
    assert summary.total_batches == 2
    assert summary.succeeded_batches == 1
    assert summary.failed_batch_ids == [failing_batch_id]
    assert summary.total_tasks == 3
    assert summary.succeeded_tasks == 2
    assert summary.failed_task_ids == [failing_task_id]


@sc.timer()
def test_run_properly_records_two_failed_tasks_in_one_batch(tmp_path: Path, stage_root: Path) -> None:
    """Ensure two failed tasks inside the same batch are both recorded while counting 1 failed batch."""
    failing_task_ids = ["task_fail_1", "task_fail_2"]
    task_fail_1 = _make_task(tmp_path, task_id=failing_task_ids[0], commands=TRIVIAL_FAILING_COMMANDS)
    task_fail_2 = _make_task(tmp_path, task_id=failing_task_ids[1], commands=TRIVIAL_FAILING_COMMANDS)
    t_ok = _make_task(tmp_path, task_id=ANY_TASK_ID, commands=TRIVIAL_PASSING_COMMANDS)

    failing_batch_id = "batch_fail"
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=failing_batch_id, tasks=[task_fail_1, task_fail_2]),
                                          TaskBatch(batch_id="batch_ok", tasks=[t_ok])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job)
    summary = platform.run(job)

    assert summary.all_succeeded is False
    assert summary.succeeded_batches == 1
    assert summary.failed_batch_ids == [failing_batch_id]
    assert summary.succeeded_tasks == 1
    assert summary.failed_task_ids == failing_task_ids


@sc.timer()
def test_run_properly_records_two_failed_tasks_in_two_batches(tmp_path: Path, stage_root: Path) -> None:
    """Ensure failed tasks across two separate batches mark both batches and both tasks as failed."""
    failing_task_ids = ["task_fail_1", "task_fail_2"]
    task1 = _make_task(tmp_path, task_id=failing_task_ids[0], commands=TRIVIAL_FAILING_COMMANDS)
    task2 = _make_task(tmp_path, task_id=failing_task_ids[1], commands=TRIVIAL_FAILING_COMMANDS)
    failing_batch_ids = ["batch_fail_1", "batch_fail_2"]
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=failing_batch_ids[0], tasks=[task1]),
                                          TaskBatch(batch_id=failing_batch_ids[1], tasks=[task2])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job)
    summary = platform.run(job)

    assert summary.all_succeeded is False
    assert summary.succeeded_batches == 0
    assert summary.failed_batch_ids == failing_batch_ids
    assert summary.succeeded_tasks == 0
    assert summary.failed_task_ids == failing_task_ids


def _flatten_asset_files(assets: dict, prefix: str = "") -> dict[str, str]:
    """Return {relative_posix_path: content} for all files in a nested asset dictionary."""
    files: dict[str, str] = {}
    for item_name, item in assets.items():
        rel_path = f"{prefix}/{item_name}" if prefix else item_name
        if isinstance(item, dict):
            files.update(_flatten_asset_files(assets=item, prefix=rel_path))
        elif isinstance(item, str):
            files[rel_path] = item
        else:
            raise TypeError(f"Unsupported asset spec type: {type(item)}")
    return files


@sc.timer()
def test_run_executes_all_job_batches_and_tasks_properly(tmp_path: Path, stage_root: Path,
                                                         job_assets: list[Path]) -> None:
    """Verify full multi-batch execution reads shared + task inputs and promotes verified outputs."""

    # Create two batches of two tasks each, where every task has a unique seed in its own params.json.
    # NOTE on worker.py: Unlike a real model executable (which reads inputs and computes scientific outputs),
    # our test dummy worker.py --read-inputs simply reads every specified file from its runtime inputs/
    # directory and echoes {relative_path: file_contents} into outputs/result.json. This lets us prove that
    # both shared job assets and task-specific inputs were mounted into inputs/ with zero cross-task or
    # cross-batch pollution, and that outputs/ was promoted to the canonical output/ directory.
    expected_shared = _flatten_asset_files(assets=JOB_ASSET_STRUCTURE["job_assets"])
    batches = []
    seeds = {}
    job_id = "job_full_run"
    for batch_index in range(2):
        tasks = []
        for task_index in range(2):
            task_id = f"task_{batch_index}_{task_index}"
            seed = batch_index * 10 + task_index + 1
            task = _make_task(tmp_path,
                              task_id=task_id,
                              commands=[[sys.executable, str(WORKER_SCRIPT), "--read-inputs", *expected_shared.keys(), "params.json"]],
                              input_files={"params.json": json.dumps({"seed": seed})})
            tasks.append(task)
            seeds[task_id] = seed
        batches.append(TaskBatch(batch_id=f"batch_{batch_index}", tasks=tasks))

    job = Job(job_id=job_id, batches=batches, shared_assets=job_assets)
    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job=job)
    summary = platform.run(job=job)

    # Verify all tasks succeeded and result.json contains each task's exact shared + per-task input contents
    assert summary.all_succeeded is True
    for task_id, expected_seed in seeds.items():
        task_root = platform.get_task_stage_dir(job_id=job_id, task_id=task_id)
        assert Path(task_root, "_SUCCESS.json").is_file()
        data = json.loads(Path(task_root, "output", "result.json").read_text(encoding="utf-8"))
        # expected data is all input file/file data, from job assets OR task assets. Task assets in this test are uniquified (and verifiably so) by the params.json seed value.
        expected_data = {
            **expected_shared,
            "params.json": json.dumps({"seed": expected_seed})
        }
        assert data == expected_data

@sc.timer()
def test_run_returns_a_correct_and_valid_JobSummary(tmp_path: Path, stage_root: Path) -> None:
    """Ensure run() populates all JobSummary fields including stage_dir accurately."""
    task1 = _make_task(tmp_path, task_id="task_00", commands=TRIVIAL_PASSING_COMMANDS)
    task2 = _make_task(tmp_path, task_id="task_01", commands=TRIVIAL_PASSING_COMMANDS)
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task1, task2])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job)
    summary = platform.run(job)

    assert summary.job_id == ANY_JOB_ID
    assert summary.total_batches == 1
    assert summary.succeeded_batches == 1
    assert summary.total_tasks == 2
    assert summary.succeeded_tasks == 2
    assert summary.failed_batch_ids == []
    assert summary.failed_task_ids == []
    assert summary.stage_dir == str(platform.get_job_stage_dir(job_id=ANY_JOB_ID))
    assert summary.all_succeeded is True


@sc.timer()
def test_run_detects_and_does_not_rerun_already_successful_tasks(tmp_path: Path, stage_root: Path) -> None:
    """Ensure tasks with an existing _SUCCESS.json marker are skipped on subsequent run() calls."""
    counter_file = Path(tmp_path, "execution_count.txt")
    task = _make_task(tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[[sys.executable, str(WORKER_SCRIPT), "--counter-file", str(counter_file), "--write-output", "out.txt=done"]])
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job)

    summary = platform.run(job)
    assert summary.all_succeeded is True
    assert counter_file.read_text(encoding="utf-8") == "1"  # it has run once now, value written due to --counter-file behavior (+= 1 per attempt)

    # Second run() must skip task_idempotent without invoking the script or adding a second attempt
    summary = platform.run(job)
    assert summary.all_succeeded is True
    assert counter_file.read_text(encoding="utf-8") == "1"  # ensuring that the task command was not called again; still 1. The --counter-file argument above increments this value once per execution.
    attempts_dir = platform.get_task_attempts_dir(job_id=job.job_id, task_id=job.batches[0].tasks[0].task_id)
    assert len(list(attempts_dir.iterdir())) == 1  # ensuring that there is still only one attempt directory


@sc.timer()
def test_run_calls_finalize_task_only_if_all_successful(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _finalize_task promotes outputs and _SUCCESS.json for passing tasks and never for failed tasks."""
    # Configure one passing task and one failing task (both writing a file to outputs/ during execution)
    ok_task_id = "task_ok"
    task_ok = _make_task(tmp_path, task_id=ok_task_id,
                         commands=[[sys.executable, "-c", "from pathlib import Path; Path('outputs', 'ok.txt').write_text('yes')"]])
    failed_task_id = "task_fail"
    task_fail = _make_task(tmp_path, task_id=failed_task_id,
                           commands=[[sys.executable, "-c", "from pathlib import Path; import sys; Path('outputs', 'bad.txt').write_text('no'); sys.exit(1)"]])
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task_ok, task_fail])])

    # Execute the job and verify summary reports only task_fail as failed
    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job=job)
    summary = platform.run(job=job)
    assert summary.failed_task_ids == [failed_task_id]

    # Verify _finalize_task promoted canonical output/ and _SUCCESS.json for the passing task
    passing_task_stage_dir = platform.get_task_stage_dir(job_id=job.job_id, task_id=ok_task_id)
    assert Path(passing_task_stage_dir, "_SUCCESS.json").is_file()  # proof finalize_task() was called

    passing_task_attempts_dir = platform.get_task_attempts_dir(job_id=job.job_id, task_id=ok_task_id)
    assert passing_task_attempts_dir.is_dir()  # attempt dir stays by default, pass or fail

    passing_task_output_dir = platform.get_task_output_dir(job_id=job.job_id, task_id=ok_task_id)
    assert Path(passing_task_output_dir, "ok.txt").read_text(encoding="utf-8") == "yes"

    # Verify the failed task recorded its attempt directory for debugging but was never promoted to output/ or _SUCCESS.json
    failing_task_stage_dir = platform.get_task_stage_dir(job_id=job.job_id, task_id=failed_task_id)
    assert not Path(failing_task_stage_dir, "_SUCCESS.json").exists()  # proof _finalize_task() was not called

    failing_task_attempts_dir = platform.get_task_attempts_dir(job_id=job.job_id, task_id=failed_task_id)
    assert failing_task_attempts_dir.is_dir()  # attempt dir stays by default, pass or fail

    failing_task_output_dir = platform.get_task_output_dir(job_id=job.job_id, task_id=failed_task_id)
    assert not failing_task_output_dir.exists() # no 'promotion' of successful attempt results to canonical 'winning' attempt result location for the Task (official Task output)

#
# running a single command ...


@sc.timer()
def test_run_command_properly_executes_the_specified_command(tmp_path: Path) -> None:
    """Ensure _run_command executes the given argv list without a shell and writes expected output."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    output_dir = Path(work_dir, "outputs")
    work_dir.mkdir()
    attempt_dir.mkdir()
    output_dir.mkdir()

    filename = "created.txt"
    data = "hello"
    ok, log = LocalFilesPlatform._run_command(command_index=0,
                                              command=[sys.executable, str(WORKER_SCRIPT), "--write-output", f"{filename}={data}"],
                                              work_dir=work_dir,
                                              attempt_dir=attempt_dir)
    assert ok is True
    assert log["exit_code"] == 0
    assert log["error"] is None
    assert Path(work_dir, "outputs", filename).read_text(encoding="utf-8") == data

@sc.timer()
def test_run_command_writes_stdout_and_stderr_files_if_the_command_fails_to_launch(tmp_path: Path) -> None:
    """Ensure _run_command catches OSError for missing binaries and writes stdout/stderr log files."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    index = 0
    ok, log = LocalFilesPlatform._run_command(command_index=index, command=["nonexistent_executable_xyz"],
                                              work_dir=work_dir, attempt_dir=attempt_dir)
    assert ok is False
    assert log["exit_code"] is None
    assert "FileNotFoundError" in log["error"]
    assert Path(attempt_dir, f"command_{index}_stdout.log").read_text(encoding="utf-8") == ""
    assert "Failed to execute command" in Path(attempt_dir, f"command_{index}_stderr.log").read_text(encoding="utf-8")


@sc.timer()
def test_run_command_writes_stdout_and_stderr_files_if_the_command_is_unsuccessful(tmp_path: Path) -> None:
    """Ensure _run_command persists both stdout and stderr logs when a command exits non-zero."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    # create a failing script setup
    stdout_msg = "out_msg"
    stderr_msg = "err_msg"
    exit_code = 3
    cmd = [sys.executable, str(WORKER_SCRIPT), "--stdout", stdout_msg, "--stderr", stderr_msg, "--exit-code", str(exit_code)]
    index = 0
    ok, log = LocalFilesPlatform._run_command(command_index=index, command=cmd, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is False
    assert log["exit_code"] == exit_code
    assert Path(attempt_dir, f"command_{index}_stdout.log").read_text(encoding="utf-8").strip() == stdout_msg
    assert Path(attempt_dir, f"command_{index}_stderr.log").read_text(encoding="utf-8").strip() == stderr_msg

@sc.timer()
def test_run_command_writes_stdout_and_stderr_files_if_the_command_is_successful(tmp_path: Path) -> None:
    """Ensure _run_command persists both stdout and stderr logs when a command exits 0."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    stdout_msg = "ok_out"
    stderr_msg = "ok_warn"
    cmd = [sys.executable, str(WORKER_SCRIPT), "--stdout", stdout_msg, "--stderr", stderr_msg]
    index = 0
    ok, log = LocalFilesPlatform._run_command(command_index=index, command=cmd, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is True
    assert log["exit_code"] == 0
    assert Path(attempt_dir, f"command_{index}_stdout.log").read_text(encoding="utf-8").strip() == stdout_msg
    assert Path(attempt_dir, f"command_{index}_stderr.log").read_text(encoding="utf-8").strip() == stderr_msg


@sc.timer()
def test_run_command_writes_stdout_and_stderr_files_per_command_without_intercommand_contamination(
        tmp_path: Path) -> None:
    """Ensure sequential commands write isolated command_<index>_stdout.log and stderr.log files."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    # we are mimicing a Task with two contained commands (at index 0, 1). Here we ensure their stdout/err files are distinct.
    first_out = "first_out"
    first_err = "first_err"
    second_out = "second_out"
    second_err = "second_err"
    LocalFilesPlatform._run_command(command_index=0,
                                    command=[sys.executable, str(WORKER_SCRIPT), "--stdout", first_out, "--stderr", first_err],
                                    work_dir=work_dir,
                                    attempt_dir=attempt_dir)
    LocalFilesPlatform._run_command(command_index=1,
                                    command=[sys.executable, str(WORKER_SCRIPT), "--stdout", second_out, "--stderr", second_err],
                                    work_dir=work_dir,
                                    attempt_dir=attempt_dir)

    assert Path(attempt_dir, "command_0_stdout.log").read_text(encoding="utf-8").strip() == first_out
    assert Path(attempt_dir, "command_0_stderr.log").read_text(encoding="utf-8").strip() == first_err
    assert Path(attempt_dir, "command_1_stdout.log").read_text(encoding="utf-8").strip() == second_out
    assert Path(attempt_dir, "command_1_stderr.log").read_text(encoding="utf-8").strip() == second_err

@sc.timer()
def test_run_command_reports_log_and_success_code_under_all_success_and_failure_permutations_properly(
        tmp_path: Path) -> None:
    """Verify _run_command return tuple (success, log_dict) across exit 0, non-zero exit, and OSError."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    # 1. Success (exit code 0)
    index = 0
    ok_0, log_0 = LocalFilesPlatform._run_command(command_index=index,
                                                  command=[sys.executable, str(WORKER_SCRIPT)],
                                                  work_dir=work_dir,
                                                  attempt_dir=attempt_dir)
    assert ok_0 is True
    assert log_0["command_index"] == index
    assert log_0["exit_code"] == 0
    assert log_0["error"] is None  # No OSError, so this is None
    assert log_0["started_at"] <= log_0["finished_at"]

    # 2. Non-zero exit code
    fail_exit_code = 5
    index = 1
    ok_1, log_1 = LocalFilesPlatform._run_command(command_index=index,
                                                  command=[sys.executable, str(WORKER_SCRIPT), "--exit-code", str(fail_exit_code)],
                                                  work_dir=work_dir,
                                                  attempt_dir=attempt_dir)
    assert ok_1 is False
    assert log_1["command_index"] == index
    assert log_1["exit_code"] == fail_exit_code
    assert log_1["error"] is None  # No OSError, so this is None

    # 3. Launch failure (OSError)
    index = 2
    ok_2, log_2 = LocalFilesPlatform._run_command(command_index=index,
                                                  command=["missing_cmd_xyz"],
                                                  work_dir=work_dir,
                                                  attempt_dir=attempt_dir)
    assert ok_2 is False
    assert log_2["command_index"] == index
    assert log_2["exit_code"] is None  # no error code, command did not run
    assert "FileNotFoundError" in log_2["error"]  # error message is a string telling us the command does not exist


@sc.timer()
def test_run_command_honors_work_dir_arg(tmp_path: Path) -> None:
    """Ensure _run_command sets the subprocess current working directory to work_dir."""
    work_dir = Path(tmp_path, "custom_work_dir")
    attempt_dir = Path(tmp_path, "attempt")
    outputs_dir = Path(work_dir, "outputs")
    work_dir.mkdir()
    attempt_dir.mkdir()
    outputs_dir.mkdir()

    cmd = [sys.executable, str(WORKER_SCRIPT), "--record-cwd"]
    ok, _ = LocalFilesPlatform._run_command(command_index=0, command=cmd, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is True
    recorded_cwd = Path(outputs_dir, "cwd.txt").read_text(encoding="utf-8").strip()
    assert Path(recorded_cwd).resolve() == work_dir.resolve()


@sc.timer()
def test_run_command_honors_attempt_dir_arg(tmp_path: Path) -> None:
    """Ensure _run_command writes stdout and stderr logs directly inside attempt_dir."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "custom_attempt_dir")
    work_dir.mkdir()
    attempt_dir.mkdir()

    index = 4
    LocalFilesPlatform._run_command(command_index=index,
                                    command=[sys.executable, str(WORKER_SCRIPT), "--stdout", "in_attempt"],
                                    work_dir=work_dir,
                                    attempt_dir=attempt_dir)

    # proving nothing is in the workdir, just logs in the attempt_dir
    assert Path(attempt_dir, f"command_{index}_stdout.log").is_file()
    assert Path(attempt_dir, f"command_{index}_stderr.log").is_file()
    assert list(work_dir.iterdir()) == []


#
# running multiple commands ...


@sc.timer()
def test_run_all_commands_properly_executes_all_specified_commands(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _run_all_commands executes every command in order when all succeed."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    outputs_dir = Path(work_dir, "outputs")
    work_dir.mkdir()
    attempt_dir.mkdir()
    outputs_dir.mkdir()

    first_file = "step_1.txt"
    first_data = "1"
    second_file = "step_2.txt"
    second_data = "2"
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[[sys.executable, str(WORKER_SCRIPT), "--write-output", f"{first_file}={first_data}"],
                                [sys.executable, str(WORKER_SCRIPT), "--write-output", f"{second_file}={second_data}"]])

    platform = LocalFilesPlatform(stage_root=stage_root)
    ok, logs = platform._run_all_commands(task=task, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is True
    assert len(logs) == 2
    assert Path(outputs_dir, first_file).read_text(encoding="utf-8") == first_data
    assert Path(outputs_dir, second_file).read_text(encoding="utf-8") == second_data


@sc.timer()
def test_run_all_commands_accumulates_logs_properly(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _run_all_commands returns an ordered list of per-command log dictionaries."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[[sys.executable, str(WORKER_SCRIPT), "--stdout", "a"],
                                [sys.executable, str(WORKER_SCRIPT), "--stdout", "b"],
                                [sys.executable, str(WORKER_SCRIPT), "--stdout", "c"]])

    platform = LocalFilesPlatform(stage_root=stage_root)
    ok, logs = platform._run_all_commands(task=task, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is True
    assert all(entry["exit_code"] == 0 for entry in logs)  # each succeeded, another way to check "ok is True"
    assert [entry["command_index"] for entry in logs] == [0, 1, 2]  # Three commands, three log entries, three command indicies


@sc.timer()
def test_run_all_commands_exits_and_reports_properly_on_command_failure_without_running_subsequent_commands(
        tmp_path: Path, stage_root: Path) -> None:
    """Ensure _run_all_commands halts immediately upon the first failing command."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    fail_exit_code = 4
    unrun_file = "should_not_exist.txt"
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[[sys.executable, str(WORKER_SCRIPT), "--stdout", "step0"],
                                [sys.executable, str(WORKER_SCRIPT), "--exit-code", str(fail_exit_code)],
                                [sys.executable, str(WORKER_SCRIPT), "--write-scratch", unrun_file]])

    platform = LocalFilesPlatform(stage_root=stage_root)
    ok, logs = platform._run_all_commands(task=task, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is False  # hit a failed command
    assert [entry["command_index"] for entry in logs] == [0, 1]  # only ran two command (indicies), the first two
    assert logs[1]["exit_code"] == fail_exit_code  # second command failed
    assert not Path(work_dir, unrun_file).exists()  # never got to third command
    assert not Path(attempt_dir, "command_2_stdout.log").exists()  # never got to third command


@sc.timer()
def test_run_all_commands_properly_passes_work_dir_to_commands(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _run_all_commands forwards work_dir to every command execution."""
    work_dir = Path(tmp_path, "shared_work")
    attempt_dir = Path(tmp_path, "attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    scratch_0 = "cmd_0_cwd.txt"
    scratch_1 = "cmd_1_cwd.txt"
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[[sys.executable, str(WORKER_SCRIPT), "--write-scratch", scratch_0],
                                [sys.executable, str(WORKER_SCRIPT), "--write-scratch", scratch_1]])

    platform = LocalFilesPlatform(stage_root=stage_root)
    ok, _ = platform._run_all_commands(task=task, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is True
    # ensure both files were created in the workdir as specified/passed
    assert Path(work_dir, scratch_0).is_file()
    assert Path(work_dir, scratch_1).is_file()


@sc.timer()
def test_run_all_commands_properly_passes_attempt_dir_to_commands(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _run_all_commands forwards attempt_dir so all command logs land in attempt_dir."""
    work_dir = Path(tmp_path, "work")
    attempt_dir = Path(tmp_path, "target_attempt")
    work_dir.mkdir()
    attempt_dir.mkdir()

    first_out = "zero"
    second_out = "one"
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[[sys.executable, str(WORKER_SCRIPT), "--stdout", first_out],
                                [sys.executable, str(WORKER_SCRIPT), "--stdout", second_out]])

    platform = LocalFilesPlatform(stage_root=stage_root)
    ok, _ = platform._run_all_commands(task=task, work_dir=work_dir, attempt_dir=attempt_dir)

    assert ok is True
    assert Path(attempt_dir, "command_0_stdout.log").read_text(encoding="utf-8").strip() == first_out
    assert Path(attempt_dir, "command_1_stdout.log").read_text(encoding="utf-8")

#
# preparing to running a task

@sc.timer()
def test_prepare_task_inputs_raises_if_inputs_dir_already_has_job_item(
        tmp_path: Path, stage_root: Path) -> None:
    """
    Ensure _prepare_task_inputs raises FileExistsError if a real file or directory with the same name already exists in inputs_dir.
    """
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    platform = LocalFilesPlatform(stage_root=stage_root)
    colliding_filename = "colliding_asset.csv"

    # Existing real file in inputs_dir triggers task_input_link.exists()
    # create a Job asset (file) to try to copy into the workspace inputs dir
    job_inputs = Path(tmp_path, "job_inputs")
    _make_assets(dir_root=job_inputs, assets={colliding_filename: "data\n"})

    # create a Task asset (file) with the same name in the workspace inputs dir, so that it will pre-exist
    workspace_inputs_dir = Path(tmp_path, "inputs")
    _make_assets(dir_root=workspace_inputs_dir, assets={colliding_filename: "existing_file\n"})

    # verify _prepare step catches the duplicate name in job_inputs (that is already in workspace_inputs_dir)
    with pytest.raises(FileExistsError, match="Input collision at"):
        platform._prepare_task_inputs(job_input_dir=job_inputs, task=task, inputs_dir=workspace_inputs_dir)


@pytest.mark.skipif(not _CAN_SYMLINK, reason="OS user lacks symlink privilege (WinError 1314)")
@sc.timer()
def test_prepare_task_inputs_raises_if_inputs_dir_already_has_same_named_broken_symlink(
        tmp_path: Path, stage_root: Path) -> None:
    """Ensure _prepare_task_inputs raises FileExistsError if a broken symlink with the same name already exists in inputs_dir."""

    # Existing broken symlink in inputs_dir triggers (not task_input_link.exists() and task_input_link.is_symlink())
    # create a Job asset (file)
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    platform = LocalFilesPlatform(stage_root=stage_root)
    colliding_filename = "colliding_asset.csv"

    # make a real copy of the colliding file in the job input space
    job_asset_dir = Path(tmp_path, "job_inputs")
    _make_assets(dir_root=job_asset_dir, assets={colliding_filename: "data\n"})

    # create a Task input (symlink to file) with the same name BUT it is a broken symlink (points to a non-existent file/dir)
    workspace_inputs_dir = Path(tmp_path, "inputs")
    workspace_inputs_dir.mkdir()
    Path(workspace_inputs_dir, colliding_filename).symlink_to(Path(tmp_path, "does_not_exist.csv"))

    # verify _prepare step catches the duplicate name despite the broken symlink (is_symlink True, exists False)
    with pytest.raises(FileExistsError, match="Input collision at"):
        platform._prepare_task_inputs(job_input_dir=job_asset_dir, task=task, inputs_dir=workspace_inputs_dir)


@sc.timer()
def test_prepare_task_raises_if_a_task_asset_name_collides_with_a_job_asset_name(tmp_path: Path,
                                                                                 stage_root: Path) -> None:
    """Ensure _prepare_task_inputs raises FileExistsError when a task asset collides with a job asset."""
    colliding_filename = "colliding_config.json"
    job_input_dir = Path(tmp_path, "job_inputs")
    _make_assets(dir_root=job_input_dir, assets={colliding_filename: '{"from": "job"}'})

    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=ARBITRARY_COMMANDS,
                      input_files={colliding_filename: '{"from": "task"}'})
    workspace_inputs_dir = Path(tmp_path, "inputs")
    workspace_inputs_dir.mkdir()

    platform = LocalFilesPlatform(stage_root=stage_root)
    try:
        with pytest.raises(FileExistsError, match="collides with job input"):
            platform._prepare_task_inputs(job_input_dir=job_input_dir, task=task, inputs_dir=workspace_inputs_dir)
    finally:
        platform._restore_user_write(target=workspace_inputs_dir)


@sc.timer()
def test_prepare_task_properly_sets_read_only_permissions_on_copies(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _prepare_task_inputs locks inputs_dir and copied task files as read-execute only."""
    job_input_dir = Path(tmp_path, "job_inputs")
    job_input_dir.mkdir()

    task_filename = "params.json"
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=ARBITRARY_COMMANDS,
                      input_files={task_filename: '{"seed": 1}'})
    workspace_inputs_dir = Path(tmp_path, "inputs")
    workspace_inputs_dir.mkdir()

    platform = LocalFilesPlatform(stage_root=stage_root)
    write_mask = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    try:
        platform._prepare_task_inputs(job_input_dir=job_input_dir, task=task, inputs_dir=workspace_inputs_dir)
        assert (workspace_inputs_dir.stat().st_mode & write_mask) == 0  # ensure the dir has no write permissions of any kind
        assert (Path(workspace_inputs_dir, task_filename).stat().st_mode & write_mask) == 0  # ensure the task file copied to the workspace inputs ALSO has no write permissions
    finally:
        platform._restore_user_write(target=workspace_inputs_dir)


@sc.timer()
def test_prepare_task_properly_copies_task_assets_and_symlinks_job_assets(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _prepare_task_inputs symlinks job shared assets and copies task assets as real files."""
    job_input = "shared.csv"
    job_input_content = "a,b\n1,2\n"
    job_input_dir = Path(tmp_path, "job_inputs")
    _make_assets(dir_root=job_input_dir, assets={job_input: job_input_content})

    task_input = "local.json"
    task_input_content = '{"k": 1}'
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=ARBITRARY_COMMANDS,
                      input_files={task_input: task_input_content})
    workspace_input_dir = Path(tmp_path, "inputs")
    workspace_input_dir.mkdir()

    platform = LocalFilesPlatform(stage_root=stage_root)
    try:
        platform._prepare_task_inputs(job_input_dir=job_input_dir, task=task, inputs_dir=workspace_input_dir)
        job_input_entry = Path(workspace_input_dir, job_input)
        task_input_entry = Path(workspace_input_dir, task_input)

        assert job_input_entry.is_symlink() is _CAN_SYMLINK  # if unable to symlink, it is a copied item/file. If CAN symlink, it is ... a symlink!
        assert job_input_entry.read_text(encoding="utf-8") == job_input_content
        assert task_input_entry.is_symlink() is False  # task items always copy into workspace input
        assert task_input_entry.is_file() is True
        assert task_input_entry.read_text(encoding="utf-8") == task_input_content
    finally:
        platform._restore_user_write(target=workspace_input_dir)

#
# running a task (with commands)


@sc.timer()
def test_create_attempt_dir_generates_unique_sortable_names(tmp_path: Path) -> None:
    """Ensure _create_attempt_dir creates monotonically numbered, chronologically sortable attempt dirs."""
    # NOTE: new edge case
    task_root = Path(tmp_path, "tasks", ANY_TASK_ID)
    task_root.mkdir(parents=True)

    id_0, dir_0 = LocalFilesPlatform._create_attempt_dir(task_root)
    id_1, dir_1 = LocalFilesPlatform._create_attempt_dir(task_root)

    # there are no attempts associated with the task_root specified, so counting starts at 0
    assert id_0.startswith("attempt_0000_")
    assert id_1.startswith("attempt_0001_")
    assert id_0 < id_1  # ensuring sort order equivalent to attempt order
    assert dir_0.is_dir() and dir_1.is_dir()  # attempts are directories


@sc.timer()
def test_execute_single_task_properly_accumulates_logs_from_commands(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _execute_single_task records all executed command logs inside attempt status.json."""
    job_input_dir = Path(tmp_path, "job_inputs")
    job_input_dir.mkdir()

    platform = LocalFilesPlatform(stage_root=stage_root)
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[TRIVIAL_PASSING_COMMANDS[0], TRIVIAL_PASSING_COMMANDS[0]])
    task_root = platform.get_task_stage_dir(job_id=ANY_JOB_ID, task_id=task.task_id)

    ok = platform._execute_single_task(job_input_dir=job_input_dir, task_root=task_root, task=task)

    assert ok is True
    attempts = list(platform.get_task_attempts_dir(job_id=ANY_JOB_ID, task_id=task.task_id).iterdir())  # obtain the attempt dir Paths
    assert len(attempts) == 1
    attempt_dir = attempts[0]
    status = json.loads(Path(attempt_dir, "status.json").read_text(encoding="utf-8"))
    assert status["succeeded"] is True
    assert [entry["command_index"] for entry in status["logs"]] == [0, 1]


@sc.timer()
def test_execute_single_task_catches_errors_from_code_surrounding_command_launch_and_logs_them(
        tmp_path: Path, stage_root: Path) -> None:
    """Ensure unexpected exceptions inside _run_all_commands are caught, written to runner_error.log, and logged."""
    # 1. Set up workspace and corrupt task.commands post-init so _run_all_commands raises an unexpected TypeError
    # when iterating over task.commands (simulating an internal runner bug outside subprocess.run)
    job_input_dir = Path(tmp_path, "job_inputs")
    job_input_dir.mkdir()

    platform = LocalFilesPlatform(stage_root=stage_root)
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    task.commands = None  # source of the TypeError
    task_root = platform.get_task_stage_dir(job_id=ANY_JOB_ID, task_id=task.task_id)

    # 2. Execute the task and confirm _execute_single_task catches the exception cleanly and returns False
    ok = platform._execute_single_task(job_input_dir=job_input_dir, task_root=task_root, task=task)
    assert ok is False

    # 3. Verify the full traceback was persisted to runner_error.log inside the attempt directory
    attempts = list(platform.get_task_attempts_dir(job_id=ANY_JOB_ID, task_id=task.task_id).iterdir())
    assert len(attempts) == 1
    attempt_dir = attempts[0]  # grab most recent attempt directory (verified to be only one)
    runner_log_path = Path(attempt_dir, "runner_error.log")
    assert runner_log_path.is_file()
    assert "TypeError" in runner_log_path.read_text(encoding="utf-8")

    # 4. Verify attempt status.json marks the attempt as failed, records the error summary, and was never promoted
    status = json.loads(Path(attempt_dir, "status.json").read_text(encoding="utf-8"))
    assert status["succeeded"] is False
    assert "TypeError:" in status["logs"][0]["error"]
    assert not Path(task_root, "_SUCCESS.json").exists()  # no _SUCCESS.json, not marked as successful (promoted)
    assert not platform.get_task_output_dir(job_id=ANY_JOB_ID, task_id=task.task_id).exists()  # official output dir not created


@sc.timer()
def test_execute_single_task_creates_fresh_work_dir_per_attempt(tmp_path: Path, stage_root: Path) -> None:
    """Ensure each attempt executes in a fresh working directory with no leftover scratch files from prior attempts."""
    # NOTE: new edge case
    job_input_dir = Path(tmp_path, "job_inputs")
    job_input_dir.mkdir()

    platform = LocalFilesPlatform(stage_root=stage_root)
    task_root = platform.get_task_stage_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID)

    # Use a gate file so the exact same Task command fails on attempt 0 (before the gate file exists)
    # and succeeds on attempt 1 (once the gate file is created), allowing us to compare both attempts' cwds.
    gate = Path(tmp_path, "second_try.flag")
    scratch_filename = "scratch_leak.txt"
    task = _make_task(tmp_path=tmp_path,
                      task_id=ANY_TASK_ID,
                      commands=[[sys.executable, str(WORKER_SCRIPT), "--write-scratch", scratch_filename, "--record-cwd",
                                 "--gate-file", str(gate)]])

    assert platform._execute_single_task(job_input_dir=job_input_dir, task_root=task_root, task=task) is False

    # Create the gate file to simulate transient issue resolution before retrying the same task
    gate.write_text("go", encoding="utf-8")
    assert platform._execute_single_task(job_input_dir=job_input_dir, task_root=task_root, task=task) is True

    # now ensure there are two distinct attempt directories with no cross-file-access/writing by reading a file we told
    # the command to write that recorded its run-time working directory.
    attempt_dirs = sorted(platform.get_task_attempts_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID).iterdir())
    assert len(attempt_dirs) == 2
    cwd_0 = Path(attempt_dirs[0], "output", "cwd.txt").read_text(encoding="utf-8").strip()
    cwd_1 = Path(attempt_dirs[1], "output", "cwd.txt").read_text(encoding="utf-8").strip()
    assert cwd_0 != cwd_1
    # Now ensure that no files written to the run-time workspace in the successful attempt were copied back out to the
    # staging directory (where successful results are promoted to). Only files in the Task output/ directory are promoted.
    assert not Path(platform.get_task_output_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID), scratch_filename).exists()


#
# record attempt artifacts for a task


@sc.timer()
def test_record_attempt_artifacts_properly_copies_output(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _record_attempt_artifacts snapshots outputs_dir into attempt_dir/output."""
    outputs_dir = Path(tmp_path, "work_outputs")
    nested_assets = {"nested": {"prevalence.csv": "t,prev\n0,0.1\n"}}
    _make_assets(dir_root=outputs_dir, assets=nested_assets)

    attempt_id = "attempt_0000"
    attempt_dir = Path(tmp_path, attempt_id)
    attempt_dir.mkdir()
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform._record_attempt_artifacts(outputs_dir=outputs_dir,
                                       attempt_dir=attempt_dir,
                                       attempt_id=attempt_id,
                                       task=task,
                                       all_commands_ok=True,
                                       logs=[])

    _assert_assets_match(dir_root=Path(attempt_dir, "output"), assets=nested_assets)


@sc.timer()
def test_record_attempt_artifacts_properly_records_and_writes_attempt_status_file(
        tmp_path: Path, stage_root: Path) -> None:
    """Ensure _record_attempt_artifacts writes task_id, attempt_id, succeeded, metadata, and logs to status.json."""
    work_outputs_dir = Path(tmp_path, "outputs")
    work_outputs_dir.mkdir()
    attempt_id = "attempt_0000"
    attempt_dir = Path(tmp_path, attempt_id)
    attempt_dir.mkdir()

    task_metadata = {"seed": 42}
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS, metadata=task_metadata)
    sample_logs = [{"command_index": 0, "exit_code": 0}]

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform._record_attempt_artifacts(outputs_dir=work_outputs_dir,
                                       attempt_dir=attempt_dir,
                                       attempt_id=attempt_id,
                                       task=task,
                                       all_commands_ok=True,
                                       logs=sample_logs)
    # verify the status file contents is as expected
    status = json.loads(Path(attempt_dir, "status.json").read_text(encoding="utf-8"))
    assert status == {
        "task_id": ANY_TASK_ID,
        "attempt_id": attempt_id,
        "succeeded": True,
        "metadata": task_metadata,
        "logs": sample_logs
    }

#
# finalize task


@sc.timer()
def test_finalize_task_detects_and_raises_if_task_was_previously_successful(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _finalize_task raises FileExistsError rather than overwriting an already-committed _SUCCESS task."""
    platform = LocalFilesPlatform(stage_root=stage_root)
    task_root = platform.get_task_stage_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID)
    # create the canonical final output directory (in staging/output) AND create a valid _SUCCESS.json file here to
    # imply prior success.
    # _finalize_task() normally creates the directory and file itself (file existence marks success)
    platform.get_task_output_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID).mkdir(parents=True)
    Path(task_root, "_SUCCESS.json").write_text('{"status": "ok"}', encoding="utf-8")

    attempt_id = "attempt_0001"
    attempt_dir = Path(platform.get_task_attempts_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID), attempt_id)
    Path(attempt_dir, "output").mkdir(parents=True)

    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)

    with pytest.raises(FileExistsError, match="Valid, canonical output directory already exists"):
        platform._finalize_task(task_root=task_root, attempt_dir=attempt_dir, attempt_id=attempt_id, task=task)


@sc.timer()
def test_finalize_task_detects_preexisting_unsuccessful_final_output_dir_and_removes_it(
        tmp_path: Path, stage_root: Path) -> None:
    """Ensure _finalize_task purges an incomplete output/ directory lacking _SUCCESS.json before promoting."""
    platform = LocalFilesPlatform(stage_root=stage_root)
    task_root = platform.get_task_stage_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID)

    # creating the canonical task output dir and putting some data into it, but NO _SUCCESS.json file. Something went wrong during promotion.
    stale_out = platform.get_task_output_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID)
    _make_assets(dir_root=stale_out, assets={"some_file.txt": "irrelevant"})

    # new, follow-on attempt occurs and there is some data in its output space
    attempt_id = "attempt_0001"
    attempt_dir = Path(platform.get_task_attempts_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID), attempt_id)
    verified_assets = {"clean.txt": "verified"}
    _make_assets(dir_root=Path(attempt_dir, "output"), assets=verified_assets)

    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    platform._finalize_task(task_root=task_root, attempt_dir=attempt_dir, attempt_id=attempt_id, task=task)

    assert not Path(stale_out, "some_file.txt").exists()  # old, unverified/unsuccessful data is gone
    _assert_assets_match(dir_root=stale_out, assets=verified_assets)  # new data that should be there is there
    assert Path(task_root, "_SUCCESS.json").is_file()  # new attempt copy-over was marked successful


@sc.timer()
def test_finalize_task_properly_copies_output_and_marks_task_successful(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _finalize_task promotes attempt outputs and atomically writes _SUCCESS.json with metadata."""
    platform = LocalFilesPlatform(stage_root=stage_root)
    task_root = platform.get_task_stage_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID)
    attempt_id = "attempt_0000"
    attempt_dir = Path(platform.get_task_attempts_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID), attempt_id)
    promoted_assets = {"result.csv": "val\n10\n"}
    _make_assets(dir_root=Path(attempt_dir, "output"), assets=promoted_assets)

    task_metadata = {"seed": 9}
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS, metadata=task_metadata)
    platform._finalize_task(task_root=task_root, attempt_dir=attempt_dir, attempt_id=attempt_id, task=task)

    _assert_assets_match(dir_root=platform.get_task_output_dir(job_id=ANY_JOB_ID, task_id=ANY_TASK_ID),
                         assets=promoted_assets)
    success_data = json.loads(Path(task_root, "_SUCCESS.json").read_text(encoding="utf-8"))
    assert success_data["task_id"] == ANY_TASK_ID
    assert success_data["winning_attempt"] == attempt_id
    assert success_data["metadata"] == task_metadata
    assert "committed_at" in success_data
    assert list(task_root.glob("._SUCCESS.*.tmp")) == []

@sc.timer()
def test_finalize_honors_keep_attempts_properly(tmp_path: Path, stage_root: Path) -> None:
    """Ensure _finalize_task retains attempts/ when keep_attempts=True and deletes it when keep_attempts=False."""
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    attempt_id = "attempt_0000"

    # 1. keep_attempts=True preserves attempts/
    keep_job_id = "job_keep_true"
    platform_keep = LocalFilesPlatform(stage_root=stage_root, keep_attempts=True)
    root_keep = platform_keep.get_task_stage_dir(job_id=keep_job_id, task_id=ANY_TASK_ID)
    attempts_dir_keep = platform_keep.get_task_attempts_dir(job_id=keep_job_id, task_id=ANY_TASK_ID)
    attempt_keep_dir = Path(attempts_dir_keep, attempt_id)
    Path(attempt_keep_dir, "output").mkdir(parents=True)
    platform_keep._finalize_task(task_root=root_keep, attempt_dir=attempt_keep_dir, attempt_id=attempt_id, task=task)
    assert attempts_dir_keep.is_dir()

    # 2. keep_attempts=False removes attempts/
    drop_job_id = "job_keep_false"
    platform_drop = LocalFilesPlatform(stage_root=stage_root, keep_attempts=False)
    root_drop = platform_drop.get_task_stage_dir(job_id=drop_job_id, task_id=ANY_TASK_ID)
    attempts_dir_drop = platform_drop.get_task_attempts_dir(job_id=drop_job_id, task_id=ANY_TASK_ID)
    attempt_drop_dir = Path(attempts_dir_drop, attempt_id)
    Path(attempt_drop_dir, "output").mkdir(parents=True)
    platform_drop._finalize_task(task_root=root_drop, attempt_dir=attempt_drop_dir, attempt_id=attempt_id, task=task)
    assert not attempts_dir_drop.exists()


#
# collect results from a job


@sc.timer()
def test_collect_results_validates_args(tmp_path: Path, stage_root: Path) -> None:
    """Ensure collect_results enforces isinstance(job, Job) and isinstance(destination, Path)."""
    platform = LocalFilesPlatform(stage_root=stage_root)
    for bad_job in [None, "job_001", 123]:
        with pytest.raises(TypeError, match="Expected a Job instance"):
            platform.collect_results(job=bad_job, destination=Path(tmp_path, "out"))

    # trivial valid Job, and testing bad destination types
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task])])
    for bad_path in [None, "not_a_path", 123]:
        with pytest.raises(TypeError, match="Expected a Path instance"):
            platform.collect_results(job=job, destination=bad_path)

@sc.timer()
def test_collect_results_raises_if_tasks_root_does_not_exist_or_is_not_a_dir(tmp_path: Path, stage_root: Path) -> None:
    """Ensure collect_results raises FileNotFoundError if tasks/ is missing or is a regular file."""
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=ARBITRARY_COMMANDS)
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task])])
    platform = LocalFilesPlatform(stage_root=stage_root)

    # 1. tasks_root does not exist at all
    with pytest.raises(FileNotFoundError, match="No staged tasks directory found"):
        platform.collect_results(job=job, destination=Path(tmp_path, "out_missing"))

    # 2. tasks_root exists on disk as a regular file instead of a directory
    job_dir = platform.get_job_stage_dir(job_id=job.job_id)
    job_dir.mkdir(parents=True)
    Path(job_dir, "tasks").write_text("not_a_dir", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="No staged tasks directory found"):
        platform.collect_results(job=job, destination=Path(tmp_path, "out_file"))


@sc.timer()
def test_collect_results_does_not_overwrite_existing_result_files(tmp_path: Path, stage_root: Path) -> None:
    """Ensure collect_results raises FileExistsError when destination already exists and is non-empty."""
    task = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=TRIVIAL_PASSING_COMMANDS)
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    # this needs to exist to bypass the check in collect_results() (which comes before destination existence checking)
    Path(platform.get_job_stage_dir(job_id=job.job_id), "tasks").mkdir(parents=True)

    # make a pre-existing directory containing data; we shouldn't be overwriting this! Probably a user error.
    dest = Path(tmp_path, "existing_dest")
    _make_assets(dir_root=dest, assets={"important.txt": "do not overwrite"})

    with pytest.raises(FileExistsError, match="already exists and is not empty"):
        platform.collect_results(job=job, destination=dest)


@sc.timer()
def test_collect_results_raises_if_any_tasks_did_not_succeed(tmp_path: Path, stage_root: Path) -> None:
    """Ensure collect_results raises RuntimeError listing any tasks missing _SUCCESS.json."""
    failed_task_id = "task_fail"
    task_ok = _make_task(tmp_path=tmp_path, task_id="task_ok", commands=TRIVIAL_PASSING_COMMANDS)
    task_fail = _make_task(tmp_path=tmp_path, task_id=failed_task_id, commands=TRIVIAL_FAILING_COMMANDS)
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task_ok, task_fail])])

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job=job)
    platform.run(job=job)

    with pytest.raises(RuntimeError, match=f"Refusing to collect results.*{failed_task_id}"):
        platform.collect_results(job=job, destination=Path(tmp_path, "somewhere_does_not_matter"))


@sc.timer()
def test_collect_results_properly_honors_cleanup_on_success(tmp_path: Path, stage_root: Path) -> None:
    """Ensure collect_results keeps stage_dir when cleanup_on_success=False and removes it when True."""
    # 1. cleanup_on_success=False retains job staging directory
    task_keep = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=TRIVIAL_PASSING_COMMANDS)
    job_keep = Job(job_id="job_keep_stage", batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task_keep])])
    platform_keep = LocalFilesPlatform(stage_root=stage_root, cleanup_on_success=False)
    platform_keep.stage_job(job=job_keep)
    platform_keep.run(job=job_keep)
    platform_keep.collect_results(job=job_keep, destination=Path(tmp_path, "out_keep"))
    assert platform_keep.get_job_stage_dir(job_id=job_keep.job_id).is_dir()

    # 2. cleanup_on_success=True deletes job staging directory after copying outputs
    task_cleanup = _make_task(tmp_path=tmp_path, task_id=ANY_TASK_ID, commands=TRIVIAL_PASSING_COMMANDS)
    job_cleanup = Job(job_id="job_clean_stage", batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=[task_cleanup])])
    platform_cleanup = LocalFilesPlatform(stage_root=stage_root, cleanup_on_success=True)
    platform_cleanup.stage_job(job=job_cleanup)
    platform_cleanup.run(job=job_cleanup)
    platform_cleanup.collect_results(job=job_cleanup, destination=Path(tmp_path, "out_clean"))
    assert not platform_cleanup.get_job_stage_dir(job_id=job_cleanup.job_id).exists()


@sc.timer()
def test_collect_results_works_properly(tmp_path: Path, stage_root: Path) -> None:
    """Ensure collect_results copies winning outputs and _SUCCESS.json markers for every task to destination."""
    output_filename = "some_file.txt"
    # tasks will write this data to the specified file, creating data to collect
    expected_outputs = {"task_id_0": "zero", "task_id_1": "one"}
    tasks = [
        _make_task(tmp_path=tmp_path,
                   task_id=task_id,
                   commands=[[sys.executable, str(WORKER_SCRIPT), "--write-output", f"{output_filename}={text}"]])
        for task_id, text in expected_outputs.items()
    ]
    job = Job(job_id=ANY_JOB_ID, batches=[TaskBatch(batch_id=ANY_BATCH_ID, tasks=tasks)])

    platform = LocalFilesPlatform(stage_root=stage_root)
    platform.stage_job(job=job)
    platform.run(job=job)

    dest = Path(tmp_path, "collected")
    platform.collect_results(job=job, destination=dest)

    for task_id, expected_text in expected_outputs.items():
        # verify expected files exist with correct data
        assert Path(dest, task_id, output_filename).read_text(encoding="utf-8") == expected_text
        assert Path(dest, task_id, "_SUCCESS.json").is_file()  # ensure success marker copied, too


#
# asset permission modification

@pytest.mark.skipif(not _CAN_SYMLINK, reason="OS user lacks symlink privilege (WinError 1314)")
@sc.timer()
def test_set_read_execute_only_ignores_top_level_symlinks(tmp_path: Path) -> None:
    """Ensure _set_read_execute_only leaves a top-level symlink and its target permissions untouched."""
    real_file = Path(tmp_path, "real_shared.txt")
    real_file.write_text("shared", encoding="utf-8")
    original_mode = real_file.stat().st_mode

    top_link = Path(tmp_path, "link_to_shared.txt")
    top_link.symlink_to(real_file)

    LocalFilesPlatform._set_read_execute_only(target=top_link)
    assert real_file.stat().st_mode == original_mode


@sc.timer()
def test_set_read_execute_only_ignores_top_level_non_existent_target(tmp_path: Path) -> None:
    """Ensure _set_read_execute_only returns cleanly without error when target does not exist."""
    missing = Path(tmp_path, "does_not_exist")
    LocalFilesPlatform._set_read_execute_only(target=missing)
    assert not missing.exists()


@pytest.mark.skipif(not _CAN_SYMLINK, reason="OS user lacks symlink privilege (WinError 1314)")
@sc.timer()
def test_set_read_execute_only_sets_permissions_correctly(tmp_path: Path) -> None:
    """Ensure _set_read_execute_only strips write bits on target and real descendants while skipping symlinks."""
    external_target = Path(tmp_path, "external_shared.txt")
    external_target.write_text("external", encoding="utf-8")
    external_original_mode = external_target.stat().st_mode

    root_dir = Path(tmp_path, "locked_dir")
    _make_assets(dir_root=root_dir, assets={"nested": {"local.txt": "local"}})
    nested_link = Path(root_dir, "nested", "shared_link.txt")
    nested_link.symlink_to(external_target)

    write_mask = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    try:
        LocalFilesPlatform._set_read_execute_only(target=root_dir)
        for path in [root_dir, *root_dir.rglob("*")]:
            if not path.is_symlink():
                assert (path.stat().st_mode & write_mask) == 0
        # Nested symlink target must retain its original write permissions
        assert external_target.stat().st_mode == external_original_mode
    finally:
        LocalFilesPlatform._restore_user_write(target=root_dir)


@pytest.mark.skipif(not _CAN_SYMLINK, reason="OS user lacks symlink privilege (WinError 1314)")
@sc.timer()
def test_restore_user_write_ignores_top_level_symlinks(tmp_path: Path) -> None:
    """Ensure _restore_user_write leaves a top-level symlink and its target permissions untouched."""
    real_file = Path(tmp_path, "readonly_shared.txt")
    real_file.write_text("shared", encoding="utf-8")
    os.chmod(real_file, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    locked_mode = real_file.stat().st_mode

    top_link = Path(tmp_path, "link_to_readonly.txt")
    top_link.symlink_to(real_file)

    try:
        LocalFilesPlatform._restore_user_write(target=top_link)
        assert real_file.stat().st_mode == locked_mode
    finally:
        os.chmod(real_file, stat.S_IRUSR | stat.S_IWUSR)


@sc.timer()
def test_restore_user_write_ignores_non_existent_target(tmp_path: Path) -> None:
    """Ensure _restore_user_write returns cleanly without error when target does not exist."""
    missing = Path(tmp_path, "missing_restore_target")
    LocalFilesPlatform._restore_user_write(target=missing)
    assert not missing.exists()


@pytest.mark.skipif(not _CAN_SYMLINK, reason="OS user lacks symlink privilege (WinError 1314)")
@sc.timer()
def test_restore_user_write_sets_permissions_correctly(tmp_path: Path) -> None:
    """Ensure _restore_user_write restores owner write/execute on real items while skipping nested symlinks."""
    external_target = Path(tmp_path, "external_locked.txt")
    external_target.write_text("locked", encoding="utf-8")
    os.chmod(external_target, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    external_locked_mode = external_target.stat().st_mode

    root_dir = Path(tmp_path, "unlock_dir")
    _make_assets(dir_root=root_dir, assets={"nested": {"local.txt": "local"}})
    nested_link = Path(root_dir, "nested", "locked_link.txt")
    nested_link.symlink_to(external_target)

    try:
        LocalFilesPlatform._set_read_execute_only(target=root_dir)
        LocalFilesPlatform._restore_user_write(target=root_dir)

        for path in [root_dir, *root_dir.rglob("*")]:
            if not path.is_symlink():
                assert (path.stat().st_mode & stat.S_IWUSR) != 0
        # Nested symlink target must remain untouched
        assert external_target.stat().st_mode == external_locked_mode
    finally:
        os.chmod(external_target, stat.S_IRUSR | stat.S_IWUSR)
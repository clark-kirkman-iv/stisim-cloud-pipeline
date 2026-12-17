"""
Tests for cli/run.py orchestration script. Ensures input args, overrides loading, frame loading,
and multi-job / multi-task execution work properly with appropriate exceptions in error cases.
"""
import argparse
import json
from pathlib import Path

import pytest
import sciris as sc

from cli.run import build_job, load_frame, load_job_specs, main

REPO_ROOT = Path(__file__).resolve().parent.parent
ZIMBABWE_FRAME_PATH = Path(REPO_ROOT, "examples", "zimbabwe")
TEST_SCRIPTS_DIR = Path(Path(__file__).resolve().parent, "scripts")

@pytest.fixture
def valid_frame():
    return load_frame(frame_path=ZIMBABWE_FRAME_PATH)

@pytest.fixture
def platforms_dir(tmp_path):
    p_dir = Path(tmp_path, "platforms")
    p_dir.mkdir()
    stage_root = Path(tmp_path, "staging")
    Path(p_dir, "local.yaml").write_text(f"type: LocalFilesPlatform\nstage_root: {stage_root.as_posix()}\n", encoding="utf-8")
    return p_dir

#
# Overrides loading tests
#

@sc.timer()
def test_load_job_specs_default_when_none():
    specs = list(load_job_specs(overrides_path=None))
    assert specs == [{"job_name": "job", "task_overrides": [{}]}]

@sc.timer()
def test_load_job_specs_one_job_two_tasks_yaml():
    yaml_path = Path(TEST_SCRIPTS_DIR, "overrides_sweep.yaml")
    specs = list(load_job_specs(overrides_path=yaml_path))
    assert specs == [{"job_name": "sweep_a", "task_overrides": [{"rand_seed": 10}, {"rand_seed": 11}]}]

@sc.timer()
def test_load_job_specs_two_jobs_one_task_each_python_generator():
    py_path = Path(TEST_SCRIPTS_DIR, "overrides_two_seeds.py")
    specs = list(load_job_specs(overrides_path=py_path))
    assert len(specs) == 2
    assert specs[0] == {"job_name": "seed_100", "task_overrides": [{"rand_seed": 100}]}
    assert specs[1] == {"job_name": "seed_101", "task_overrides": [{"rand_seed": 101}]}

@sc.timer()
def test_load_job_specs_unsupported_extension_raises(tmp_path):
    bad_path = Path(tmp_path, "overrides.txt")
    bad_path.write_text("invalid", encoding="utf-8")
    with pytest.raises(ValueError):
        load_job_specs(overrides_path=bad_path)

#
# Frame loading tests
#
# TODO: if frame loading architecture moves, make sure these move to the appropriate test file
# TODO: when frame interface is more formalized, add additional tests to frame loading to check for proper interface
@sc.timer()
def test_load_frame_valid_example():
    frame = load_frame(frame_path=ZIMBABWE_FRAME_PATH)
    assert hasattr(frame, "BASE_SEED")
    assert frame.BASE_SEED == 420
    assert callable(getattr(frame, "resolve_inputs", None))

@sc.timer()
def test_load_frame_missing_path_raises(tmp_path):
    missing_path = Path(tmp_path, "does_not_exist")
    with pytest.raises(ModuleNotFoundError):
        load_frame(frame_path=missing_path)

@sc.timer()
def test_load_frame_arbitrary_external_directory():
    external_frame = Path(TEST_SCRIPTS_DIR, "external_study")
    frame = load_frame(frame_path=external_frame)
    assert frame.BASE_SEED == 1234
    assert callable(getattr(frame, "get_shared_assets", None))
    assert callable(getattr(frame, "get_task_commands", None))
    assert callable(getattr(frame, "resolve_inputs", None))

#
# Job building & end-to-end main() execution tests
#

@sc.timer()
def test_build_job_materializes_task_inputs(valid_frame, tmp_path):
    # checking that authoring/materializing task files is performed as expected.
    # case: two tasks in one job
    resolved_dir = Path(tmp_path, "resolved", "job_123")
    resolved_dir.mkdir(parents=True)
    override_sets = [{"rand_seed": 420, "dur": 1}, {"rand_seed": 421, "dur": 1}]
    job = build_job(frame=valid_frame, frame_name="zimbabwe",
                    override_sets=override_sets,
                    job_resolved_inputs_dir=resolved_dir, job_id="job_123", job_name="sweep")
    assert job.job_id == "job_123"
    assert job.n_tasks == 2

    # ensure the expected task input files were written, in the right place, AND has the right data
    path = Path(resolved_dir, "task_00000", "parameters.json")
    assert path.is_file()
    with open(path, 'r') as f:
        data = json.load(f)
    assert len(data) > 0
    override_set = override_sets[0]
    for key, value in override_set.items():
        assert key in data
        assert data[key] == value

    path = Path(resolved_dir, "task_00001", "parameters.json")
    assert path.is_file()
    with open(path, 'r') as f:
        data = json.load(f)
    assert len(data) > 0
    override_set = override_sets[1]
    for key, value in override_set.items():
        assert key in data
        assert data[key] == value

@sc.timer()
def test_mixed_job_building_authoring_regression(valid_frame, platforms_dir, tmp_path):
    output_root = Path(tmp_path, "output")
    resolved_root = Path(tmp_path, "resolved_inputs")
    overrides_path = Path(TEST_SCRIPTS_DIR, "overrides_zimbabwe_mixed_jobs.py")

    args = argparse.Namespace(frame_name="zimbabwe", frames_dir=Path(REPO_ROOT, "examples"),
                              overrides_path=overrides_path, output_dir=output_root, platform_name="local",
                              platforms_dir=platforms_dir, resolved_inputs_dir=resolved_root,
                              keep_resolved_inputs=True, dry_run=True, verbose=False)
    summaries = main(args=args)
    assert summaries == []

    # drawn from the overrides file, filling in with frame-defaults where values were not specified
    expected_jobs = {
        "zimbabwe_mixed1": [
            {"rand_seed": valid_frame.BASE_SEED, "dur": 1},
            {"rand_seed": 421, "dur": 1},
            {"rand_seed": valid_frame.BASE_SEED, "dur": valid_frame.DEFAULT_PARAMETERS["dur"]}
        ],
        "zimbabwe_mixed2": [
            {"rand_seed": 422, "dur": 10}
        ]
    }

    assert len(list(resolved_root.iterdir())) == len(expected_jobs)
    for job_name, expected_tasks in expected_jobs.items():
        # ensure exactly one matching job directory
        matching_dirs = list(resolved_root.glob(f"{job_name}__*"))
        assert len(matching_dirs) == 1
        # ensure the exact expected number of tasks in the job
        task_dirs = sorted(matching_dirs[0].glob("task_*"))
        assert len(task_dirs) == len(expected_tasks)

        # ensure the parameters.json file from THIS FRAME is written and has the data expected
        # on a per-task basis.
        for task_dir, expected_overrides in zip(task_dirs, expected_tasks, strict=True):
            params_file = Path(task_dir, "parameters.json")
            assert params_file.is_file()
            actual_params = json.loads(params_file.read_text(encoding="utf-8"))
            for key, value in expected_overrides.items():
                assert actual_params[key] == value
            assert Path(task_dir, "input").is_dir()

    # ensure dry-run did not stage files and that no outputs were generated/retrieved
    assert not Path(tmp_path, "staging").exists()
    assert not output_root.exists()

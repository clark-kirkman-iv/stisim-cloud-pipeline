from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import sciris as sc

from orchestration.job_summary import JobSummary


#
# instantiation & validation tests


@sc.timer()
def test_init_validation(tmp_path: Path) -> None:
    """Ensure job_id and failed ID list types are validated on instantiation."""
    # Valid instantiation with defaults and with explicit failed IDs + stage_dir
    job_id = "job_2026_01"
    summary_ok = JobSummary(job_id=job_id, total_batches=2, succeeded_batches=2, total_tasks=4, succeeded_tasks=4)
    assert summary_ok.job_id == job_id
    assert summary_ok.failed_batch_ids == []
    assert summary_ok.failed_task_ids == []
    assert summary_ok.stage_dir is None

    # ensure stage dir was stored
    stage_dir = str(Path(tmp_path, "job_stage"))
    summary_partial = JobSummary(job_id="job-02", total_batches=2, succeeded_batches=1, total_tasks=4, succeeded_tasks=3,
                                 failed_batch_ids=["batch_001"], failed_task_ids=["task_003"], stage_dir=stage_dir)
    assert summary_partial.stage_dir == stage_dir

    # Ensure stage_dir type is str (filepath or uri or None)
    for bad_stage_dir in [Path(tmp_path, "job_stage"), 123]:
        with pytest.raises(TypeError, match="stage_dir"):
            JobSummary(job_id="job_001", total_batches=1, succeeded_batches=1, total_tasks=1, succeeded_tasks=1,
                       stage_dir=bad_stage_dir)


    # Invalid job_id values (empty, whitespace, disallowed characters, bad prefix, >63 chars, non-str)
    for bad_id in ["", " job_001 ", "job 001", " ", "-bad", "_bad", "bad/id", "a" * 64, None, 123]:
        with pytest.raises(ValueError, match="job_id"):
            JobSummary(job_id=bad_id, total_batches=1, succeeded_batches=1, total_tasks=1, succeeded_tasks=1)

    # Invalid failed_batch_ids container type
    with pytest.raises(TypeError, match="failed_batch_ids"):
        JobSummary(job_id="job_001", total_batches=1, succeeded_batches=0, total_tasks=1, succeeded_tasks=0,
                   failed_batch_ids=("batch_000",), failed_task_ids=["task_000"])

    # Invalid failed_task_ids container type
    with pytest.raises(TypeError, match="failed_task_ids"):
        JobSummary(job_id="job_001", total_batches=1, succeeded_batches=0, total_tasks=1, succeeded_tasks=0,
                   failed_batch_ids=["batch_000"], failed_task_ids="task_000")


@sc.timer()
def test_init_count_invariants() -> None:
    """Ensure positive total counts, non-negative succeeded counts, and sum invariants are enforced."""
    # Zero or negative batch counts or negative succeeded counts must be rejected
    for bad_total_batches in [0, -1]:
        with pytest.raises(ValueError, match="total_batches"):
            JobSummary(job_id="job_001", total_batches=bad_total_batches, succeeded_batches=0, total_tasks=1,
                       succeeded_tasks=1)
    with pytest.raises(ValueError, match="succeeded_batches"):
        JobSummary(job_id="job_001", total_batches=1, succeeded_batches=-1, total_tasks=1, succeeded_tasks=1)

    # Zero or negative task counts or negative succeeded counts must be rejected
    for bad_total_tasks in [0, -1]:
        with pytest.raises(ValueError, match="total_tasks"):
            JobSummary(job_id="job_001", total_batches=1, succeeded_batches=1, total_tasks=bad_total_tasks,
                       succeeded_tasks=0)
    with pytest.raises(ValueError, match="succeeded_tasks"):
        JobSummary(job_id="job_001", total_batches=1, succeeded_batches=1, total_tasks=1, succeeded_tasks=-1)

    # Batch sum mismatch (succeeded_batches + len(failed_batch_ids) != total_batches)
    with pytest.raises(ValueError, match="Batch counts do not sum to total_batches"):
        JobSummary(job_id="job_001", total_batches=2, succeeded_batches=1, total_tasks=2, succeeded_tasks=2)

    # Task sum mismatch (succeeded_tasks + len(failed_task_ids) != total_tasks)
    with pytest.raises(ValueError, match="Task counts do not sum to total_tasks"):
        JobSummary(job_id="job_001", total_batches=1, succeeded_batches=1, total_tasks=3, succeeded_tasks=2)


@sc.timer()
def test_init_defensive_copies() -> None:
    """Ensure mutating caller-supplied failed ID lists after init does not mutate JobSummary."""
    # Keep references to external caller lists
    failed_batch_ids = ["batch_001"]
    original_failed_batch_ids = deepcopy(failed_batch_ids)
    failed_task_ids = ["task_002", "task_003"]
    original_failed_task_ids = deepcopy(failed_task_ids)
    summary = JobSummary(job_id="job_copy", total_batches=2, succeeded_batches=1, total_tasks=4, succeeded_tasks=2,
                         failed_batch_ids=failed_batch_ids, failed_task_ids=failed_task_ids)

    # Mutate external caller lists after instantiation
    failed_batch_ids.append("batch_999")
    failed_task_ids.clear()

    # Verify internal JobSummary lists remain isolated
    assert summary.failed_batch_ids == original_failed_batch_ids
    assert summary.failed_task_ids == original_failed_task_ids


#
# derived property tests


@sc.timer()
def test_derived_properties() -> None:
    """Ensure n_failed_batches, n_failed_tasks, and all_succeeded reflect execution state accurately."""
    # Full success case
    full_pass = JobSummary(job_id="job_pass", total_batches=3, succeeded_batches=3, total_tasks=6, succeeded_tasks=6)
    assert full_pass.n_failed_batches == 0
    assert full_pass.n_failed_tasks == 0
    assert full_pass.all_succeeded is True

    # Partial failure case
    failed_batch_ids = ["batch_002"]
    failed_task_ids = ["task_002", "task_003"]
    partial_fail = JobSummary(job_id="job_fail", total_batches=3, succeeded_batches=2, total_tasks=6, succeeded_tasks=4,
                              failed_batch_ids=failed_batch_ids, failed_task_ids=failed_task_ids)
    assert partial_fail.n_failed_batches == len(failed_batch_ids)
    assert partial_fail.n_failed_tasks == len(failed_task_ids)
    assert partial_fail.all_succeeded is False

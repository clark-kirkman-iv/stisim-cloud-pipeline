"""
End-to-end garden-path smoke test verifying cli.run -> LocalFilesPlatform -> run_stisim.py -> output collection.
"""
import argparse
from pathlib import Path

import pandas as pd
import sciris as sc

from cli.run import main

REPO_ROOT = Path(__file__).resolve().parent.parent


@sc.timer()
def test_end_to_end_zimbabwe_garden_path(tmp_path):
    """Verify full pipeline execution produces verified prevalence.csv and _SUCCESS.json in output_dir."""

    # for run_stisim.py, running THIS test via:
    # docker compose --profile test run --rm --build test-service
    # ... effectively tests run_stisim.py in its true execution environment as if it were launched from cli.run in the normal
    # manner. Future tests after milestone 3d is complete will be able to use a native docker running platform to do
    # this test more properly (kind/kubernetes cluster platform will exist).
    platforms_dir = Path(tmp_path, "platforms")
    platforms_dir.mkdir()
    stage_root = Path(tmp_path, "staging")
    Path(platforms_dir, "local.yaml").write_text(
        f"type: LocalFilesPlatform\nstage_root: {stage_root.as_posix()}\n", encoding="utf-8"
    )

    overrides_path = Path(tmp_path, "overrides.yaml")
    overrides_path.write_text(
        "- job_name: smoke\n  task_overrides:\n    - dur: 1\n", encoding="utf-8"
    )

    output_dir = Path(tmp_path, "output")
    resolved_dir = Path(tmp_path, "resolved_inputs")

    args = argparse.Namespace(
        frame_name="zimbabwe",
        frames_dir=Path(REPO_ROOT, "examples"),
        overrides_path=overrides_path,
        output_dir=output_dir,
        platform_name="local",
        platforms_dir=platforms_dir,
        resolved_inputs_dir=resolved_dir,
        keep_resolved_inputs=False,
        dry_run=False,
        verbose=False,
    )
    summaries = main(args=args)

    assert len(summaries) == 1
    assert summaries[0].succeeded_tasks == 1
    assert summaries[0].n_failed_tasks == 0

    task_output = Path(output_dir, summaries[0].job_id, "task_00000")
    assert Path(task_output, "_SUCCESS.json").is_file()
    df = pd.read_csv(Path(task_output, "prevalence.csv"))
    assert len(df) > 0

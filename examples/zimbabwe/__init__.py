from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Any

FRAME_DIR = Path(__file__).parent
INPUT_DIR = Path(FRAME_DIR, "input")
REPO_ROOT = FRAME_DIR.parent.parent
RUNNER_PATH = Path(REPO_ROOT, "run_stisim.py")

BASE_SEED = 420
DEFAULT_PARAMETERS = {
    "rand_seed": BASE_SEED,
    "start": 1990,
    "dur": 5,
    "n_agents": 5000,
    "age_scale": 1000
}

"""
Zimbabwe HIV model with calibrated parameters and UNAIDS comparison data.

This example demonstrates how to build a data-driven HIV simulation:
- Initial prevalence from CSV by risk group/sex/SW status
- Condom use data by partnership type over time
- ART and VMMC coverage from national program data
- Testing interventions with FSW-targeted, general population, and low-CD4 strategies
- UNAIDS estimates attached to sim.data for plot overlay
"""

# Calibrated parameters
default_hiv_pars = {
    "beta_m2f": 0.035,
    "eff_condom": 0.95,
    "rel_init_prev": 1.0
}
default_nw_pars = {
    "prop_f0": 0.79,
    "prop_m0": 0.83,
    "f1_conc": 0.16,
    "m1_conc": 0.11,
    "p_pair_form": 0.58
}

def get_shared_assets() -> list[Path]:
    """Return job-level shared assets (the STIsim runner script)."""
    return [RUNNER_PATH]

def get_task_commands(input_dir: str, output_dir: str, verbose: bool = False) -> list[list[str | list[str]]]:
    """Return the command list executed inside each task working directory."""
    command = ["python", [input_dir, "run_stisim.py"], "--input-dir", input_dir, "--output-dir", output_dir]
    if verbose:
        command.append("--verbose")
    return [command]

def resolve_inputs(overrides: dict[str, Any], output_dir: Path) -> None:
    """Resolve parameter defaults + overrides and stage Zimbabwe input CSVs into output_dir."""
    all_parameters = {**DEFAULT_PARAMETERS, **default_hiv_pars, **default_nw_pars, **overrides}
    output_dir.mkdir(parents=True, exist_ok=True)
    params_path = Path(output_dir, "parameters.json")
    params_path.write_text(json.dumps(all_parameters, indent=2), encoding="utf-8")
    shutil.copytree(INPUT_DIR, Path(output_dir, "input"), dirs_exist_ok=True)

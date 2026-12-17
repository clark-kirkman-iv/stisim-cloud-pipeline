from __future__ import annotations

import argparse
from collections.abc import Iterable
from datetime import datetime, timezone
import importlib
import importlib.util
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
from types import ModuleType
from typing import Any
import uuid

import yaml

from orchestration.iplatform import IPlatform
from orchestration.job import Job
from orchestration.job_summary import JobSummary
from orchestration.platform_factory import PlatformFactory
from orchestration.task import Task
from orchestration.task_batch import TaskBatch

DEFAULT_FRAMES_DIR = Path("examples")
DEFAULT_JOB_NAME = "job"
DEFAULT_OUTPUT_DIR = Path("output")
DEFAULT_PLATFORM = "local"
DEFAULT_PLATFORMS_DIR = Path("platforms")
DEFAULT_RESOLVED_INPUTS_DIR = Path("resolved_inputs")

def load_frame(frame_path: Path, verbose: bool = False) -> ModuleType:
    """Load a project frame package by directory path."""
    resolved_path = frame_path.resolve()
    parent_dir = str(resolved_path.parent)
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
    if verbose:
        print(f"Loading frame: {resolved_path} ...")
    try:
        frame_name = resolved_path.name
        mod = importlib.import_module(frame_name)
    except ModuleNotFoundError as e:
        e.msg = f"Valid frame not found at path: {frame_path}"
        raise e
    return mod

def load_job_specs(overrides_path: Path | None) -> Iterable[dict[str, Any]]:
    """Load job specs from a .json, .yaml/.yml, or .py file (with generate_jobs())."""
    if overrides_path is None:
        return [{"job_name": DEFAULT_JOB_NAME, "task_overrides": [{}]}]

    path = Path(overrides_path)
    suffix = path.suffix
    if suffix in {".json", ".yaml", ".yml"}:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    elif suffix == ".py":
        spec = importlib.util.spec_from_file_location("user_overrides", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.generate_jobs()
    else:
        raise ValueError(f"Unsupported overrides file extension: {suffix}")

# TODO: move into orchestration/__init__.py (possible combination with existing id checking)
def _sanitize_job_name(raw_name: str, max_len: int = 38) -> str:
    """Normalize a user-supplied job_name into a safe ID prefix matching orchestration.VALID_ID_RE."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name.strip()).strip("._-")
    if len(cleaned) == 0:
        cleaned = DEFAULT_JOB_NAME
    if not cleaned[0].isalnum():
        cleaned = f"j_{cleaned}"
    return cleaned[:max_len]

# TODO: move into orchestration/__init__.py
def _default_job_id(job_name: str) -> str:
    """Generate a valid, unique job_id prefixed with sanitized job_name."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    short_uid = uuid.uuid4().hex[:8]
    prefix = _sanitize_job_name(raw_name=job_name, max_len=38)
    return f"{prefix}__{ts}__{short_uid}"

# TODO: move into orchestration/__init__.py
def _normalize_command_token(token: str | list[str]) -> str:
    """Normalize a command token (str or sequence of path parts) into canonical POSIX form."""
    if isinstance(token, str):
        return token
    if isinstance(token, (list, tuple)) and all(isinstance(part, str) for part in token):
        return PurePosixPath(*token).as_posix()
    raise TypeError(f"Command tokens must be str or list/tuple of str; got {type(token).__name__}.")

# TODO: move into orchestration/__init__.py
def _normalize_command_tokens(command: str | list[str]) -> list[str]:
    """Normalize a command token (str or sequence of path parts) into canonical POSIX form."""
    normalized_tokens = []
    if isinstance(command, list):
        for token in command:
            normalized_tokens.append(_normalize_command_token(token=token))
    elif isinstance(command, str):
        normalized_tokens.append(_normalize_command_token(token=command))
    else:
        raise TypeError(f"Commands must be str or list of str; got {type(command).__name__}.")
    return normalized_tokens

def build_job(frame: ModuleType,
              frame_name: str,
              override_sets: Iterable[dict[str, Any]],
              job_resolved_inputs_dir: Path,
              job_id: str,
              job_name: str,
              verbose: bool = False) -> Job:
    """Materialize per-task frame inputs from parameter override dicts and build a Job."""
    shared_assets = list(frame.get_shared_assets())
    # TODO: these input/output dir values should probably be read from orchestration/ as a standard location, not here
    commands = frame.get_task_commands(verbose=verbose, input_dir="inputs", output_dir="outputs")
    # ensure the tokens are platform-independent (no / or \ -type pathing. That will be handled by the container worker)
    commands = [_normalize_command_tokens(command=command) for command in commands]

    batches = []

    for idx, overrides in enumerate(override_sets):
        task_id = f"task_{idx:05d}"
        task_input_dir = Path(job_resolved_inputs_dir, task_id)
        task_input_dir.mkdir(parents=True, exist_ok=False)

        frame.resolve_inputs(overrides=dict(overrides), output_dir=task_input_dir)

        metadata = {"run_index": idx, "overrides": dict(overrides)}
        # TODO: remove assumption of 1-1 TaskBatch-Task mapping and make it a platform or run-script argument
        task = Task(task_id=task_id, commands=commands, input_dir=task_input_dir, metadata=metadata)
        batches.append(TaskBatch(batch_id=f"batch_{idx:05d}", tasks=[task]))

    # TODO: remove assumption of 1-1 TaskBatch-Task mapping and make it a platform or run-script argument
    metadata = {"frame": frame_name, "job_name": job_name, "n_tasks": len(batches)}
    return Job(job_id=job_id, batches=batches, shared_assets=shared_assets, metadata=metadata)

def orchestrate_job(frame: ModuleType,
                    frame_name: str,
                    platform: IPlatform,
                    output_dir: Path,
                    job_name: str,
                    override_sets: Iterable[dict[str, Any]],
                    resolved_inputs_dir: Path = DEFAULT_RESOLVED_INPUTS_DIR,
                    keep_resolved_inputs: bool = True,
                    dry_run: bool = False,
                    verbose: bool = False) -> JobSummary | None:
    """Materialize per-task frame inputs for one Job, stage it, execute it, and collect results."""

    job_id = _default_job_id(job_name=job_name)
    job_resolved_inputs_dir = Path(resolved_inputs_dir, job_id)
    job_resolved_inputs_dir.mkdir(parents=True, exist_ok=False)

    try:
        job = build_job(frame=frame, frame_name=frame_name, override_sets=override_sets,
                        job_resolved_inputs_dir=job_resolved_inputs_dir, job_id=job_id,
                        job_name=job_name, verbose=verbose)
        platform.stage_job(job=job, dry_run=dry_run)
    finally:
        if not keep_resolved_inputs and job_resolved_inputs_dir.exists():
            shutil.rmtree(job_resolved_inputs_dir)

    if dry_run:
        return None
    summary = platform.run(job=job)

    # TODO: Should return once jobs are launched, Separate call to this or other script to attempt platform.collect_results call() (if jobs are done)
    if not summary.all_succeeded:
        raise RuntimeError(f"Job '{job.job_id}' failed ({summary.n_failed_tasks}/{summary.total_tasks} tasks failed).")

    output_dest = Path(output_dir, job_id)
    platform.collect_results(job=job, destination=output_dest)
    print(f"Results collected to: {output_dest}")

    return summary

def orchestrate_frame(frame: ModuleType,
                      frame_name: str,
                      platform: IPlatform,
                      output_dir: Path,
                      job_specs: Iterable[dict[str, Any]],
                      resolved_inputs_dir: Path,
                      keep_resolved_inputs: bool = True,
                      dry_run: bool = False,
                      verbose: bool = False) -> list[JobSummary]:
    """Instantiate platform, load frame once, and orchestrate each Job defined in job_specs."""
    summaries = []
    for job_entry in job_specs:
        job_name = job_entry["job_name"]
        override_sets = job_entry["task_overrides"]
        summary = orchestrate_job(frame=frame, frame_name=frame_name, platform=platform, job_name=job_name,
                                  output_dir=output_dir, override_sets=override_sets,
                                  resolved_inputs_dir=resolved_inputs_dir, keep_resolved_inputs=keep_resolved_inputs,
                                  dry_run=dry_run, verbose=verbose)
        if summary is not None:
            summaries.append(summary)
    return summaries

# TODO: further expand tests to ensure args here are honored (some tested, some not)
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Submit and orchestrate simulation jobs across execution platforms.")
    parser.add_argument("-f", "--frame", dest="frame_name", type=str, required=True,
                        help="Frame name under --frames-dir (Required).")
    parser.add_argument("--frames-dir", type=Path, default=DEFAULT_FRAMES_DIR,
                        help=f"Root directory containing frames (Default: {DEFAULT_FRAMES_DIR}).")
    parser.add_argument("-w", "--overrides", dest="overrides_path", type=Path, default=None,
                        help="Optional path to .json, .yaml/.yml, or .py file with generate_jobs().")
    parser.add_argument("-o", "--output", dest="output_dir", type=Path, default=DEFAULT_OUTPUT_DIR,
                        help=f"Destination directory for verified simulation results (Default: {DEFAULT_OUTPUT_DIR}).")
    parser.add_argument("-p", "--platform", dest="platform_name", type=str, default=DEFAULT_PLATFORM,
                        help=f"Target platform name matching <platforms-dir>/<platform>.yaml (Default: {DEFAULT_PLATFORM}).")
    parser.add_argument("--platforms-dir", type=Path, default=DEFAULT_PLATFORMS_DIR,
                        help=f"Directory containing platform YAML specifications (Default: {DEFAULT_PLATFORMS_DIR}).")
    parser.add_argument("--resolved-inputs-dir", type=Path, default=DEFAULT_RESOLVED_INPUTS_DIR,
                        help=f"Root directory for materialized per-task inputs (Default: {DEFAULT_RESOLVED_INPUTS_DIR}).")
    parser.add_argument("--keep-resolved-inputs", action=argparse.BooleanOptionalAction, default=True,
                        help="Preserve materialized per-task inputs after staging (Default: True).")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", help="Dry run (no file staging or simulations run) (Default: False).")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="Enable verbose progress logging.")
    return parser.parse_args(argv)

def main(args: argparse.Namespace) -> list[JobSummary] | None:
    frame_path = Path(args.frames_dir, args.frame_name)
    job_specs = load_job_specs(overrides_path=args.overrides_path)
    platform = PlatformFactory.create(platform_name=args.platform_name, platforms_dir=args.platforms_dir)
    frame = load_frame(frame_path=frame_path, verbose=args.verbose)
    summaries = orchestrate_frame(frame=frame, frame_name=args.frame_name, job_specs=job_specs, output_dir=args.output_dir,
                                  platform=platform,
                                  resolved_inputs_dir=args.resolved_inputs_dir, keep_resolved_inputs=args.keep_resolved_inputs,
                                  dry_run=args.dry_run, verbose=args.verbose)
    return summaries


if __name__ == "__main__":
    args = parse_args()
    main(args=args)

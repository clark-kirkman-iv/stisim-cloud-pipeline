from __future__ import annotations

import sys
import traceback
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
from typing import Any
import uuid

from orchestration.iplatform import IPlatform
from orchestration.job import Job
from orchestration.job_summary import JobSummary
from orchestration.task import Task
from orchestration.task_batch import TaskBatch


class LocalFilesPlatform(IPlatform):
    """
    Local filesystem execution backend enforcing strict isolation and fail-fast checks.

    Stages shared Job assets, per-Task assets, and serialized Job/TaskBatch specs under
    `Path(stage_root, job_id)`, executes each TaskBatch in isolated temporary working
    directories (`inputs/` read-only + `outputs/` writable), and promotes verified outputs
    only when all commands in a Task exit 0.
    """

    def __init__(self, stage_root: Path | str, keep_attempts: bool = True, cleanup_on_success: bool = False) -> None:
        if not isinstance(stage_root, (Path, str)) or len(str(stage_root).strip()) == 0:
            raise ValueError("stage_root must be a non-empty Path or str.")
        if not isinstance(keep_attempts, bool):
            raise TypeError(f"keep_attempts must be a bool; got {type(keep_attempts).__name__}.")
        if not isinstance(cleanup_on_success, bool):
            raise TypeError(f"cleanup_on_success must be a bool; got {type(cleanup_on_success).__name__}.")

        self.stage_root = Path(stage_root)
        self.keep_attempts = keep_attempts
        self.cleanup_on_success = cleanup_on_success

    def get_job_stage_dir(self, job_id: str) -> Path:
        """Return the staging directory path for a given job_id."""
        return Path(self.stage_root, job_id)

    def get_job_assets_dir(self, job_id: str) -> Path:
        """Return the staged shared-assets directory path for a given job_id."""
        return Path(self.get_job_stage_dir(job_id=job_id), "assets")

    def get_task_stage_dir(self, job_id: str, task_id: str) -> Path:
        """Return the staging directory path for a given task_id within job_id."""
        return Path(self.get_job_stage_dir(job_id=job_id), "tasks", task_id)

    def get_task_assets_dir(self, job_id: str, task_id: str) -> Path:
        """Return the staged per-task assets directory path for a given task_id within job_id."""
        return Path(self.get_task_stage_dir(job_id=job_id, task_id=task_id), "assets")

    def get_task_attempts_dir(self, job_id: str, task_id: str) -> Path:
        """Return the attempts directory path for a given task_id within job_id."""
        return Path(self.get_task_stage_dir(job_id=job_id, task_id=task_id), "attempts")

    def get_task_output_dir(self, job_id: str, task_id: str) -> Path:
        """Return the canonical promoted output directory path for a given task_id within job_id."""
        return Path(self.get_task_stage_dir(job_id=job_id, task_id=task_id), "output")

    def stage_job(self, job: Job, dry_run: bool = False) -> None:
        """Stage shared job assets, per-task assets, and serialized batch/job specs for a Job."""
        if not isinstance(job, Job):
            raise TypeError(f"Expected a Job instance; got {type(job).__name__}.")

        job_dir = self.get_job_stage_dir(job_id=job.job_id)
        if job_dir.exists():
            raise FileExistsError(f"Job staging directory already exists: {job_dir}")

        if dry_run:
            return None

        # 1. Copy Job-level shared assets once into Path(job_dir, "assets")
        staged_job_assets = self._stage_job_assets(job, job_dir)

        # 2. Copy per-Task assets and write serialized TaskBatch manifests into Path(job_dir, "batches")
        staged_batches = self._stage_batches_and_tasks(job, job_dir)

        # 3. Write canonical job.json pointing to self-contained staged paths
        staged_job = replace(job, batches=staged_batches, shared_assets=staged_job_assets)
        staged_job.save(Path(job_dir, "job.json"))

    def _stage_job_assets(self, job: Job, job_dir: Path) -> list[Path]:
        """Copy shared Job assets into Path(job_dir, 'assets') without overwriting."""
        # looking for assets that will collide once we copy all assets into one directory (stage them)
        asset_names = [Path(asset).name for asset in job.shared_assets]
        duplicate_assets = [name for name, count in Counter(asset_names).items() if count > 1]
        if len(duplicate_assets) > 0:
            raise FileExistsError(f"Duplicate shared asset destination name(s) in Job '{job.job_id}': {sorted(duplicate_assets)}")

        assets_dir = Path(job_dir, "assets")
        assets_dir.mkdir(parents=True, exist_ok=False)

        staged_job_assets = []
        for asset in job.shared_assets:
            dest = Path(assets_dir, asset.name)
            if asset.is_dir():
                shutil.copytree(asset, dest)
            else:
                shutil.copy2(asset, dest)
            staged_job_assets.append(dest.resolve())
        return staged_job_assets

    def _stage_batches_and_tasks(self, job: Job, job_dir: Path) -> list[TaskBatch]:
        """Stage per-Task asset directories and write TaskBatch JSON manifests."""
        batches_dir = Path(job_dir, "batches")
        batches_dir.mkdir(parents=True, exist_ok=False)

        staged_batches = []
        for batch in job.batches:
            staged_tasks = []
            for task in batch.tasks:
                task_root = Path(job_dir, "tasks", task.task_id)
                task_assets_dir = Path(task_root, "assets")
                task.stage_inputs(task_assets_dir)
                # make a new task object with data updated to reference this task asset directory
                staged_tasks.append(replace(task, input_dir=task_assets_dir.resolve()))

            # make a new batch object with data updated to reference the new staged task objects
            staged_batch = replace(batch, tasks=staged_tasks)
            staged_batch.save(Path(batches_dir, f"{batch.batch_id}.json"))
            staged_batches.append(staged_batch)
        return staged_batches

    def _build_task_env(self) -> dict[str, str]:
        # this ensures that the users *current* execution environment (e.g. their current python) is given priority for use.
        env = os.environ.copy()
        exe_dir = os.path.dirname(sys.executable)
        current_path = env.pop("Path", "") or env.pop("PATH", "")
        env["PATH"] = f"{exe_dir}{os.pathsep}{current_path}" if current_path else exe_dir
        return env

    def run(self, job: Job) -> JobSummary:
        """Execute all staged TaskBatches for the Job and return a verified JobSummary."""
        if not isinstance(job, Job):
            raise TypeError(f"Expected a Job instance; got {type(job).__name__}.")

        job_stage_dir = self.get_job_stage_dir(job.job_id)
        job_assets_dir = Path(job_stage_dir, "assets")
        if not job_assets_dir.is_dir():
            raise FileNotFoundError(f"Job '{job.job_id}' has not been staged at {job_stage_dir}.")

        env = self._build_task_env()

        succeeded_batches = 0
        failed_batch_ids: list[str] = []
        succeeded_tasks = 0
        failed_task_ids: list[str] = []

        with tempfile.TemporaryDirectory(prefix=f"job_inputs_{job.job_id}_") as job_input_dir:
            job_input_dir = Path(job_input_dir)
            self._prepare_job_inputs(job_assets_dir, job_input_dir)

            try:
                for batch in job.batches:
                    staged_batch = TaskBatch.load(Path(job_stage_dir, "batches", f"{batch.batch_id}.json"))
                    batch_ok = True

                    for task in staged_batch.tasks:
                        task_root = Path(job_stage_dir, "tasks", task.task_id)
                        # Skip tasks that already committed _SUCCESS.json (enables --retry resume)
                        if Path(task_root, "_SUCCESS.json").is_file():
                            succeeded_tasks += 1
                            continue

                        success = self._execute_single_task(job_input_dir, task_root, task, env=env)
                        if success:
                            succeeded_tasks += 1
                        else:
                            failed_task_ids.append(task.task_id)
                            batch_ok = False

                    if batch_ok:
                        succeeded_batches += 1
                    else:
                        failed_batch_ids.append(batch.batch_id)
            finally:
                # Restore owner write bits so TemporaryDirectory cleanup never fails
                self._restore_user_write(job_input_dir)

        return JobSummary(job_id=job.job_id,
                          total_batches=job.n_batches,
                          succeeded_batches=succeeded_batches,
                          total_tasks=job.n_tasks,
                          succeeded_tasks=succeeded_tasks,
                          failed_batch_ids=failed_batch_ids,
                          failed_task_ids=failed_task_ids,
                          stage_dir=str(job_stage_dir))

    def _prepare_job_inputs(self, job_assets_dir: Path, job_input_dir: Path) -> None:
        """Copy staged Job shared assets into a local workspace cache once and lock read-execute only."""
        for item in job_assets_dir.iterdir():
            dest = Path(job_input_dir, item.name)
            if item.is_dir():
                shutil.copytree(item, dest)
            else:
                shutil.copy2(item, dest)
        self._set_read_execute_only(job_input_dir)

    @staticmethod
    def _create_attempt_dir(task_root: Path) -> tuple[str, Path]:
        """Create and return a uniquely named, chronologically sortable attempt directory."""
        attempts_root = Path(task_root, "attempts")
        attempts_root.mkdir(parents=True, exist_ok=True)
        attempt_num = len(list(attempts_root.iterdir()))
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        attempt_id = f"attempt_{attempt_num:04d}_{timestamp}_{uuid.uuid4()}"
        attempt_dir = Path(attempts_root, attempt_id)
        attempt_dir.mkdir(parents=True, exist_ok=False)
        return attempt_id, attempt_dir

    def _execute_single_task(self, job_input_dir: Path, task_root: Path, task: Task, env: dict[str, str] | None = None) -> bool:
        """Execute one Task in an isolated scratch directory and commit outputs if all commands pass."""
        # As we may end up attempting a task more than once (retries), we create a unique attempt directory inside the
        # task_root to hold its results post-attempt/run. This ensures separate logging/status for each attempt for
        # debugging and preventing inter-attempt output pollution.
        attempt_id, attempt_dir = self._create_attempt_dir(task_root)

        with tempfile.TemporaryDirectory(prefix=f"task_{task.task_id}_") as work_dir_str:
            work_dir = Path(work_dir_str)
            inputs_dir = Path(work_dir, "inputs")
            outputs_dir = Path(work_dir, "outputs")
            inputs_dir.mkdir(parents=True, exist_ok=False)
            outputs_dir.mkdir(parents=True, exist_ok=False)
            logs = []

            try:
                # Phase 1: Populate read-only workspace inputs from job inputs and staged task assets
                self._prepare_task_inputs(job_input_dir, task, inputs_dir)

                # Phase 2: Execute task commands and always persist attempt logs/outputs
                try:
                    all_commands_ok, new_logs = self._run_all_commands(task, work_dir, attempt_dir, env=env)
                except Exception as exc:
                    all_commands_ok = False
                    tb_str = traceback.format_exc()
                    Path(attempt_dir, "runner_error.log").write_text(tb_str, encoding="utf-8")
                    log = {"error": f"Unexpected runner error: {type(exc).__name__}: {exc}", "traceback": tb_str}
                    new_logs = [log]
                logs.extend(new_logs)

                # Note that there is no except block to catch exceptions below. They will throw their exceptions to
                # the caller of this method after executing "finally".
                self._record_attempt_artifacts(outputs_dir, attempt_dir, attempt_id, task, all_commands_ok, logs)

                # Phase 3: Permanently save output from a completed task attempt output location and mark successful
                if all_commands_ok:
                    self._finalize_task(task_root, attempt_dir, attempt_id, task)
            finally:
                # Always restore owner write bits so TemporaryDirectory cleanup never fails
                self._restore_user_write(inputs_dir)
        return all_commands_ok

    def _prepare_task_inputs(self, job_input_dir: Path, task: Task, inputs_dir: Path) -> None:
        """Symlink job workspace inputs and copy staged Task assets into inputs_dir as read-execute only."""

        # First, symlink the inter-task shared job workspace inputs into the canonical task workspace input dir
        for item in job_input_dir.iterdir():
            task_input_link = Path(inputs_dir, item.name)
            if task_input_link.exists() or (not task_input_link.exists() and task_input_link.is_symlink()):
                # either a real file exists, is symlinked from, or a broken symlink is in inputs_dir
                raise FileExistsError(f"Input collision at '{task_input_link}' for task '{task.task_id}'.")
            try:
                task_input_link.symlink_to(item, target_is_directory=item.is_dir())
            except OSError as exc:
                # If the error is anything except a "Windows, non-developer mode issue (which does not allow symlinks)", re-raise
                if getattr(exc, "winerror", None) != 1314:
                    raise
                # Windows, non-developer mode (only, now): direct copy job asset directories and files, which is slower but equivalent to the symlink.
                if item.is_dir():
                    shutil.copytree(item, task_input_link)
                else:
                    shutil.copy2(item, task_input_link)

        # Next, copy all staged task-specific assets into the canonical task workspace input dir
        for item in task.input_dir.iterdir():
            dest = Path(inputs_dir, item.name)
            if dest.exists() or dest.is_symlink():
                raise FileExistsError(f"Task asset '{item.name}' collides with job input in task '{task.task_id}'.")
            if item.is_dir():
                shutil.copytree(item, dest)
            else:
                shutil.copy2(item, dest)

        # Set all items in the canonical task workspace input dir (including itself) to read-only
        self._set_read_execute_only(inputs_dir)

    def _run_all_commands(self, task: Task, work_dir: Path, attempt_dir: Path, env: dict[str, str] | None = None) -> tuple[bool, list[dict[str, Any]]]:
        """Run all commands in task.commands sequentially, stopping on first failure."""
        logs = []
        all_commands_ok = True

        for index, command in enumerate(task.commands):
            command_ok, command_logs = self._run_command(index, command, work_dir, attempt_dir, env=env)
            logs.append(command_logs)

            # Do not continue to next command if the current command failed in any way
            if not command_ok:
                all_commands_ok = False
                break

        # Return accumulated logs from the attempted commands
        return all_commands_ok, logs

    @staticmethod
    def _run_command(command_index: int, command: list[str], work_dir: Path, attempt_dir: Path, env: dict[str, str] | None = None) -> tuple[bool, dict[str, Any]]:
        """Execute a single argv command tuple, persist stdout/stderr logs, and return (succeeded, logs)."""
        started_at = datetime.now(timezone.utc).isoformat()
        extra_args = {} if env is None else {'env': env}

        # making sure the subprocess (e.g. on WINDOWS, sigh) uses the "current" command the "current" environment would use (e.g. current python, not some system python)
        resolved_command = list(command)
        if len(resolved_command) > 0 and env is not None:
            resolved_exe = shutil.which(resolved_command[0], path=env.get("PATH"))
            if resolved_exe is not None:
                resolved_command[0] = resolved_exe
        try:
            proc = subprocess.run(resolved_command, cwd=work_dir, capture_output=True, text=True, check=False, **extra_args)
            finished_at = datetime.now(timezone.utc).isoformat()
            stdout_text = proc.stdout
            stderr_text = proc.stderr
            exit_code = proc.returncode
            os_error_msg = None
        except OSError as exc:
            # Subprocess failed to launch; record OS error details and leave exit_code as None
            finished_at = datetime.now(timezone.utc).isoformat()
            stdout_text = ""
            stderr_text = f"Failed to execute command {command!r}: {type(exc).__name__}: {exc}\n"
            exit_code = None
            os_error_msg = f"{type(exc).__name__}: {exc}"

        # Write stdout/stderr logs regardless of whether the process exited non-zero or failed to launch
        Path(attempt_dir, f"command_{command_index}_stdout.log").write_text(stdout_text, encoding="utf-8")
        Path(attempt_dir, f"command_{command_index}_stderr.log").write_text(stderr_text, encoding="utf-8")

        # generate a command log/receipt for return
        log = {
            "command_index": command_index,
            "command": list(command),  # ensure json serializability
            "exit_code": exit_code,
            "started_at": started_at,
            "finished_at": finished_at,
            "error": os_error_msg,
        }
        success = exit_code == 0
        return success, log

    def _record_attempt_artifacts(self, outputs_dir: Path, attempt_dir: Path, attempt_id: str, task: Task,
                                  all_commands_ok: bool, logs: list[dict[str, Any]]) -> None:
        """Snapshot outputs_dir and write structured status.json for this execution attempt."""
        shutil.copytree(outputs_dir, Path(attempt_dir, "output"))

        status = {
            "task_id": task.task_id,
            "attempt_id": attempt_id,
            "succeeded": all_commands_ok,
            "metadata": dict(task.metadata),
            "logs": logs,
        }
        Path(attempt_dir, "status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")

    def _finalize_task(self, task_root: Path, attempt_dir: Path, attempt_id: str, task: Task) -> None:
        """Promote winning attempt outputs to canonical task output directory and write _SUCCESS.json."""
        final_output_dir = Path(task_root, "output")
        final_success_path = Path(task_root, "_SUCCESS.json")

        # If a previous attempt crashed mid-commit before _SUCCESS.json was finalized, remove the
        # incomplete output directory so this verified attempt can promote cleanly.
        if final_output_dir.exists():
            if final_success_path.is_file():
                # a prior attempt actually completed and finished. We should NOT overwrite the result.
                raise FileExistsError(f"Valid, canonical output directory already exists for '{task.task_id}': {final_output_dir}")
            # remove any existing, non-complete-marked output directory
            shutil.rmtree(final_output_dir)

        # creating and copying data into canonical final resting place
        shutil.copytree(Path(attempt_dir, "output"), final_output_dir)

        success_record = {
            "task_id": task.task_id,
            "winning_attempt": attempt_id,
            "metadata": dict(task.metadata),
            "committed_at": datetime.now(timezone.utc).isoformat(),
        }

        # Write to a hidden temporary file in the same directory and atomically rename via os.replace().
        # Direct write_text() can leave a truncated/half-written _SUCCESS.json if the process is killed
        # mid-write, whereas os.replace() guarantees _SUCCESS.json either does not exist or is complete.
        tmp_success_path = Path(task_root, f"._SUCCESS.{attempt_id}.tmp")
        tmp_success_path.write_text(json.dumps(success_record, indent=2), encoding="utf-8")
        os.replace(tmp_success_path, final_success_path)

        if not self.keep_attempts:
            shutil.rmtree(Path(task_root, "attempts"))

    def collect_results(self, job: Job, destination: Path) -> None:
        """Verify all Tasks in the Job succeeded and copy winning outputs to destination."""
        if not isinstance(job, Job):
            raise TypeError(f"Expected a Job instance; got {type(job).__name__}.")
        if not isinstance(destination, Path):
            raise TypeError(f"Expected a Path instance; got {type(destination).__name__}.")

        job_dir = self.get_job_stage_dir(job.job_id)
        tasks_root = Path(job_dir, "tasks")
        if not tasks_root.is_dir():
            raise FileNotFoundError(f"No staged tasks directory found at {tasks_root}.")

        if destination.exists() and len(list(destination.iterdir())) > 0:
            raise FileExistsError(f"Destination directory '{destination}' already exists and is not empty.")

        expected_task_ids = [task.task_id for batch in job.batches for task in batch.tasks]
        missing_success = [task_id for task_id in expected_task_ids
                           if not Path(tasks_root, task_id, "_SUCCESS.json").is_file()]
        if len(missing_success) > 0:
            raise RuntimeError(f"Refusing to collect results for '{job.job_id}'; incomplete or failed task(s): {missing_success}")

        destination.mkdir(parents=True, exist_ok=True)
        for task_id in expected_task_ids:
            task_root = Path(tasks_root, task_id)
            shutil.copytree(Path(task_root, "output"), Path(destination, task_id))
            shutil.copy2(Path(task_root, "_SUCCESS.json"), Path(destination, task_id, "_SUCCESS.json"))

        if self.cleanup_on_success:
            shutil.rmtree(job_dir)

    @staticmethod
    def _set_read_execute_only(target: Path) -> None:
        """
        Strip all write bits recursively while preserving read and execute permissions. Ignore symlinked items, as they
        are likely shared assets.
        """
        if not target.exists() or target.is_symlink():
            return

        write_mask = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
        # Descend into the target if it is a real directory reference, ensuring all contained real items are updated
        if target.is_dir():
            for root, dirs, files in os.walk(target, topdown=False):
                entries = [Path(root, name) for name in (*files, *dirs) if not Path(root, name).is_symlink()]
                for entry_path in entries:
                    os.chmod(entry_path, entry_path.stat().st_mode & ~write_mask)

        # Always ensure the target itself is updated last (bottom-up for directories, direct for files)
        os.chmod(target, target.stat().st_mode & ~write_mask)

    @staticmethod
    def _restore_user_write(target: Path) -> None:
        """
        Set owner write/traverse permissions on directories/files so cleanup can remove them. Ignore symlinked
        items, as they are likely shared assets and we do NOT want to modify their permissions.
        """
        if not target.exists() or target.is_symlink():
            return

        # Unlock the target first (top-down) so directories are traversable before descending
        restore_mask = stat.S_IWUSR | stat.S_IXUSR
        os.chmod(target, target.stat().st_mode | restore_mask)
        if target.is_dir():
            for root, dirs, files in os.walk(target, topdown=True):
                entries = [Path(root, name) for name in (*dirs, *files) if not Path(root, name).is_symlink()]
                for entry_path in entries:
                    os.chmod(entry_path, entry_path.stat().st_mode | restore_mask)

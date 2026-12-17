from __future__ import annotations

from pathlib import Path
from typing import Any

RUNNER_PATH = Path('hello_i_am_the_runner')
BASE_SEED = 1234

def get_shared_assets() -> list[Path]:
    return [RUNNER_PATH]

def get_task_commands(input_dir: str, output_dir: str, verbose: bool = False) -> list[list[str | list[str]]]:
    command = ["some", "command"]
    return [command]

def resolve_inputs(overrides: dict[str, Any], output_dir: Path) -> None:
    return
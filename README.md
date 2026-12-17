# Containerized STIsim Simulation Pipeline

[![CI Tests](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/actions/workflows/ci.yml)

A reproducible, multi-stage Docker execution harness wrapping the [STIsim](https://github.com/starsimhub/stisim) agent-based modeling framework (`hivsim` Zimbabwe example).

This repository implements **Phase 1, Phase 2, and Milestones 3A–3B of Phase 3** of a cloud simulation architecture: decoupling user-authored simulation frames (`examples/<frame>/`) and model-agnostic job submission (`cli/run.py` -> `PlatformFactory` -> `IPlatform`) from isolated, non-root execution runtimes (`LocalFilesPlatform` locally, scaling onto Kubernetes and AWS cloud infrastructure).

> **Current Architecture State (Milestone 3B):** `cli.run` currently executes jobs locally on the host via `LocalFilesPlatform` (`platforms/local.yaml`), while the `production` container image (`stisim-hiv:3.14-prod`) serves as the isolated STIsim runtime environment used today by `test-service` (and CI) and wired to pull-based container workers in upcoming Milestones 3C–3E (Docker Compose workers, Kubernetes, and AWS).

---

## Quickstart

Clone the repository and install the package into your local Python environment (or run the containerized test suite via Docker Compose):

```bash
git clone https://github.com/clark-kirkman-iv/stisim-cloud-pipeline.git
cd stisim-cloud-pipeline
pip install -e ".[dev]"
```

### 1. Run a Simulation Locally (`cli.run` -> `LocalFilesPlatform`)
Materializes per-task inputs from the `zimbabwe` frame, stages `run_stisim.py` as a job-level shared asset, executes the simulation(s) in isolated sandboxes, and collects verified outputs into `output/<job_id>/`:
```bash
# Single default run
python -m cli.run -f zimbabwe

# Multi-job / multi-task sweep via a Python generator or YAML/JSON overrides file
python -m cli.run -f zimbabwe -w tests/scripts/overrides_zimbabwe_mixed_jobs.py

# Dry run (materialize and validate task inputs without staging or running simulations)
python -m cli.run -f zimbabwe -w tests/scripts/overrides_zimbabwe_mixed_jobs.py --dry-run
```

### 2. Run Automated Unit & Regression Tests (Containerized)
Builds the `test` stage (inheriting directly from `production` and adding `pytest` + `pyyaml`) and executes the test suite:
```bash
cp .env.example .env
docker compose --profile test run --rm --build test-service
```

### 3. Interactive Engine Developer Environment (for stisim model development/debugging)
Mounts your live `run_stisim.py` and `FRAMES_DIR` alongside an editable local clone of `stisim` (defaulting to `../stisim`; override with `STISIM_REPO_PATH`) for debugging model internals:
```bash
# Configure .env and clone stisim v1.7.1 (Starsim v3) adjacent to this repo (first-time setup)
cp .env.example .env
mkdir -p output
git clone --branch v1.7.1 https://github.com/starsimhub/stisim.git ../stisim

# Launch interactive developer container
docker compose --profile dev run --rm --build dev-service bash
```

---

## Orchestration Architecture (`orchestration/` & `cli/`)

To decouple *what* is executed from *where* and *how* it runs, job authoring (`cli/run.py`) and platform execution (`orchestration/`) are strictly separated:

```text
[User Frame: examples/<frame>/]          # Authoring boundary: get_shared_assets(), get_task_commands(), resolve_inputs()
 |
 v (materialized by cli/run.py)
[Job]                                    # Top-level workflow unit: shared assets, metadata, and batches
 +-- 1..* [TaskBatch]                    # Execution group of tasks scheduled/tracked together
 |         +-- 1..* [Task]               # Atomic unit of work: argv command list, per-task input_dir, metadata
 |
 v (instantiated via PlatformFactory from platforms/<platform>.yaml & submitted to)
[IPlatform]                              # Backend-agnostic interface: stage_job() -> run() -> collect_results()
 |   ^

 |   | (implements)
 |  [LocalFilesPlatform]                 # Local dev/CI backend: isolated staging, read-only input mounts,
 |                                       # ephemeral workspaces, attempt logs, atomic _SUCCESS.json promotion
 v (run() returns)
[JobSummary]                             # Standardized execution report (batch/task pass/fail counts & IDs)
```

### Frame & Runner Boundary
* **Frames (`examples/<frame>/`):** Model-agnostic input authors exposing `get_shared_assets()`, `get_task_commands(input_dir, output_dir, verbose)`, and `resolve_inputs(overrides, output_dir)` to turn parameter override dicts into concrete per-task input files on disk. Frames preserve their general input-authoring intent and are never warped around STIsim's lack of a declarative external configuration language.
* **Model Runners (`run_stisim.py`):** Treated as a job-level `shared_asset` (e.g. `inputs/run_stisim.py`) rather than baked into the container image. All model runners adapt to their frame's input-authoring contract by reading staged inputs from `inputs/` and writing results to `outputs/`, keeping `cli/run.py` and `IPlatform` completely model-agnostic.

### Key Execution Guarantees (`LocalFilesPlatform`)
* **Two-Tier Input Isolation:** Job-level `shared_assets` are staged once per job (`<stage_root>/<job_id>/assets/`) and mounted read-only into each task's ephemeral runtime workspace (`inputs/`), alongside copies of task-specific input files (`tasks/<task_id>/assets/`).
* **Attempt Sandboxing & Audit Logs:** Each task execution runs inside a fresh temporary directory with `shell=False`, recording per-command `stdout`/`stderr` logs and `status.json` under `tasks/<task_id>/attempts/<attempt_id>/`.
* **Atomic Promotion & Idempotency:** Only when all commands in a task exit `0` are `outputs/` promoted to `tasks/<task_id>/output/` and `_SUCCESS.json` written atomically. Already-succeeded tasks are skipped on re-runs, and `collect_results()` refuses to collect incomplete jobs unless every task has `_SUCCESS.json`.

---

## CLI Usage (`cli/run.py`)

```text
python -m cli.run -f FRAME_NAME [--frames-dir FRAMES_DIR] [-w OVERRIDES_PATH] [-o OUTPUT_DIR] [-p PLATFORM] [--platforms-dir PLATFORMS_DIR] [--resolved-inputs-dir RESOLVED_DIR] [--keep-resolved-inputs | --no-keep-resolved-inputs] [--dry-run] [-v]
```

* `-f, --frame` **(Required):** Frame name under `--frames-dir` (e.g., `zimbabwe`).
* `--frames-dir` *(Optional):* Root directory containing frames (Default: `examples`).
* `-w, --overrides` *(Optional):* Path to a `.json`, `.yaml`/`.yml`, or `.py` file (exposing `generate_jobs()`) defining job and task parameter overrides.
* `-o, --output` *(Optional):* Destination directory for verified simulation results (Default: `output`).
* `-p, --platform` *(Optional):* Target platform name matching `<platforms-dir>/<platform>.yaml` (Default: `local`).
* `--platforms-dir` *(Optional):* Directory containing platform YAML specifications (Default: `platforms`).
* `--resolved-inputs-dir` *(Optional):* Root directory for materialized per-task inputs (Default: `resolved_inputs`).
* `--keep-resolved-inputs / --no-keep-resolved-inputs` *(Optional):* Preserve materialized per-task inputs after staging (Default: `True`).
* `--dry-run` *(Optional):* Materialize and validate job inputs without staging or executing tasks.
* `-v, --verbose` *(Optional):* Enable verbose progress logging.

---

## Container & Repository Structure

The multi-stage `Dockerfile` separates local engine development, minimal production runtime execution, and automated verification:

* **`developer` (`dev-service`):** Installs Git, C/C++ compilers (build-essential), and editable `stisim[dev]` dependencies for local framework debugging.
* **`production` (`prod-service`):** Pure, minimal STIsim runtime environment (`stisim` from PyPI) running as non-root `appuser` for cloud/Kubernetes compliance. Model runner scripts (`run_stisim.py`) arrive dynamically at runtime via job `shared_assets`.
* **`test` (`test-service`):** Inherits directly from `production` and adds `pytest` and `pyyaml`, ensuring CI runs against the exact runtime environment used in production.

```text
.
├── .github/workflows/ci.yml   # GitHub Actions CI running containerized tests on push to main
├── Dockerfile                 # Multi-stage build (developer, production, test)
├── docker-compose.yml         # Service profiles (dev, prod, test)
├── .env.example               # Template for FRAMES_DIR, OUTPUT_DIR, and STISIM_REPO_PATH Compose variables
├── cli/run.py                 # Model-agnostic CLI job authoring & orchestration entrypoint
├── platforms/                 # Platform YAML specifications (e.g., local.yaml)
├── orchestration/             # Platform-independent primitives (Job, TaskBatch, Task, IPlatform, PlatformFactory) & LocalFilesPlatform
├── run_stisim.py              # Specific STIsim runner instantiation staged as a job shared asset
├── examples/zimbabwe/         # Reference simulation frame (__init__.py + co-located input/)
├── tests/                     # Unit, orchestration, and regression tests (including tests/scripts/ fixtures)
└── pyproject.toml             # Project metadata and dependencies
```

---

## Model & Data Provenance

* **Simulation Framework:** [starsimhub/stisim](https://github.com/starsimhub/stisim) (built on the [Starsim](https://starsim.org) architecture).
* **Baseline Model & Input Data:** Adapted from the upstream STIsim Zimbabwe example ([`hivsim_examples/zimbabwe`](https://github.com/starsimhub/stisim/tree/main/hivsim_examples/zimbabwe)), including demographic (`zimbabwe_age_1990.csv`, `zimbabwe_asfr.csv`, `zimbabwe_deaths.csv`) and HIV/intervention datasets (`art_coverage.csv`, `condom_use.csv`, `init_prev_hiv.csv`, `vmmc_coverage.csv`, `zimbabwe_hiv_data.csv`).

---

## Roadmap & Open Exploration Issues

* **Phase 1 (Complete):** Multi-stage containerization (`dev`, `prod`, `test`), CLI orchestration harness (`run_stisim.py`), automated unit/regression testing, and GitHub Actions CI.
* **Phase 2 (Complete):** Decoupled simulation execution from scenario-specific configuration by introducing a `-f / --frame` module interface (each frame directory exposing `make_sim(seed)` alongside a co-located `input/` directory), turning `run_stisim.py` into a scenario-agnostic execution harness:
  * [Abstract model configuration and inputs into pluggable project packages](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/3)
* **Phase 3 (In Progress):** Containerized batch execution on Kubernetes and AWS cloud infrastructure with remote object storage persistence:
  * **Milestone 3A (Complete):** Core platform-independent, executable-independent orchestration abstractions (`Job`, `TaskBatch`, `Task`, `JobSummary`, `IPlatform`) and `LocalFilesPlatform` with automated unit and integration tests.
    * [Create platform-independent orchestration classes](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/10)
    * [Create LocalFilesPlatform](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/11)
  * **Milestone 3B (Complete):** Platform configuration schema (`platforms/<platform>.yaml`), `PlatformFactory`, model-agnostic CLI orchestration (`cli/run.py`), and frame-based input authoring (`examples/zimbabwe` + `run_stisim.py` shared runner asset):
    * [Create PlatformFactory and platform configuration file](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/12)
    * [Split run_stisim.py into local commissioning and runtime model exe](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/16)
  * **Milestone 3C (Planned):** Platform-independent pull-based `ITaskQueue` contract and standalone worker entrypoint (`M` workers dynamically pulling `N` tasks).
  * **Milestone 3D (Planned):** Local Kubernetes (`kind`/`minikube`) platform backend:
    * [Evaluate Kubernetes orchestration for parallel STIsim runs](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/5)
  * **Milestone 3E (Planned):** AWS cloud platform backend:
    * [Evaluate AWS cloud deployment and storage integration via Kubernetes](https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/6)
* **Phase 4 (Planned):** Evolve the execution harness to be fully model-agnostic across any domain.
* **Phase 5 (Planned):** Migrate task/attempt state tracking, execution history, and completion markers from file-based JSON markers (`_SUCCESS.json`, `status.json`) to a relational SQL database backend.
* **Phase 6 (Planned):** Downstream data retrieval, aggregation, and diagnostic visualization pipeline.

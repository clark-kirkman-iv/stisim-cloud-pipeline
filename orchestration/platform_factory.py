from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import yaml

from orchestration.iplatform import IPlatform
from orchestration.local_files_platform import LocalFilesPlatform
from orchestration import validate_id

# TODO: Replace this with something that dynamically detects and populates a registry in the future
#  https://github.com/clark-kirkman-iv/stisim-cloud-pipeline/issues/15
PLATFORM_REGISTRY: dict[str, type[IPlatform]] = {
    "LocalFilesPlatform": LocalFilesPlatform
}


class PlatformFactory:
    """Factory that loads a self-contained platform YAML specification and instantiates an IPlatform."""

    @classmethod
    def create(cls, platform_name: str, platforms_dir: Path | str = Path("platforms")) -> IPlatform:
        """
        Load `<platforms_dir>/<platform_name>.yaml` and return an instantiated IPlatform.

        Validates:
        1. `platform_name` and `platforms_dir` are valid, non-empty identifiers/paths.
        2. `platforms_dir` and `<platforms_dir>/<platform_name>.yaml` exist on disk.
        3. `<platforms_dir>/<platform_name>.yaml` contains valid YAML syntax and parses into a non-empty dictionary.
        4. A non-empty string `type` key is present and maps to a registered `IPlatform` class.
        5. Remaining YAML keys match the target class's `__init__` signature (no unknown keys
           and no missing required arguments).

        Parameter type and value validation is delegated to the target `IPlatform` constructor.

        Returns an IPlatform instance.
        """

        validate_id(value=platform_name, field_name="platform_name")
        if not isinstance(platforms_dir, (Path, str)) or len(str(platforms_dir).strip()) == 0:
            raise ValueError("platforms_dir must be a non-empty Path or str.")

        platforms_root = Path(platforms_dir)
        if not platforms_root.is_dir():
            raise FileNotFoundError(f"Platforms configuration directory does not exist: {platforms_root}")

        config_path = Path(platforms_root, f"{platform_name}.yaml")
        if not config_path.is_file():
            available = sorted(p.stem for p in platforms_root.glob("*.yaml"))
            raise FileNotFoundError(f"Unknown platform '{platform_name}'; expected configuration file at {config_path}. "
                                    f"Available platforms: {available}")

        raw_text = config_path.read_text(encoding="utf-8")
        try:
            config = yaml.safe_load(raw_text)
            if config is None:
                config = {}  # if we loaded an empty yaml file, we have an empty dict
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML syntax in platform configuration '{config_path}': {exc}") from exc

        if not isinstance(config, dict):  # e.g., a list of items ...
            raise ValueError(f"Platform configuration '{config_path}' must be a YAML mapping; got {type(config).__name__}.")

        platform_type = config.get("type")
        if not isinstance(platform_type, str) or len(platform_type.strip()) == 0:
            raise ValueError(f"Platform configuration '{config_path}' must specify a non-empty string 'type'.")

        platform_cls = PLATFORM_REGISTRY.get(platform_type, None)
        if platform_cls is None:
            raise ValueError(f"Unsupported platform type '{platform_type}' in '{config_path}'. "
                             f"Registered types: {sorted(PLATFORM_REGISTRY.keys())}")

        kwargs = {k: v for k, v in config.items() if k != "type"}
        cls._validate_constructor_kwargs(platform_cls=platform_cls, kwargs=kwargs, config_path=config_path)
        return platform_cls(**kwargs)

    @staticmethod
    def _validate_constructor_kwargs(platform_cls: type[IPlatform], kwargs: dict[str, Any], config_path: Path) -> None:
        """Verify YAML keys match the target IPlatform.__init__ signature before instantiation."""

        # identify parameters in the signature of the specified platform class
        signature = inspect.signature(platform_cls.__init__)
        params = {name: param for name, param in signature.parameters.items() if name != "self"}

        # identify which supplied arguments are not recognized by the platform
        unknown_keys = sorted(set(kwargs.keys()) - set(params.keys()))
        if len(unknown_keys) > 0:
            raise ValueError(f"Unknown configuration key(s) for {platform_cls.__name__} in '{config_path}': {unknown_keys}. "
                             f"Allowed keys: {sorted(params.keys())}")

        # identify if any required arguments are not specified
        missing_required = sorted(
            # for each parameter in the platform __init__ signature ...
            param_name for param_name, param in params.items()
            # if the parameter is not captured by __init__ **kwargs or *args and has not been disabled from keyword access by "/" signature notation ...
            if param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
            # ... and there is no default for the parameter ...
            and param.default is inspect.Parameter.empty
            # ... and the parameter was not specified by the incoming parameter key/values ...
            and param_name not in kwargs
        )
        # ... then it is a missing, required parameter for the platform
        if len(missing_required) > 0:
            raise ValueError(f"Missing required configuration key(s) for {platform_cls.__name__} in '{config_path}': {missing_required}.")

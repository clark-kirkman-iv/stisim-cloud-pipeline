from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sciris as sc

from orchestration.local_files_platform import LocalFilesPlatform
from orchestration.platform_factory import PlatformFactory


def _to_yaml(yaml_dict: dict[str, Any]) -> str:
    """Serialize a flat key-value mapping into simple YAML lines."""
    return "\n".join([f"{key}: {value}" for key, value in yaml_dict.items()]) + "\n"


# =====================================================================
# 1. Happy-Path & Shipped Repository Configuration Tests
# =====================================================================

@sc.timer()
def test_create_from_repo_default_local_yaml() -> None:
    """Ensure the repository's shipped platforms/local.yaml loads cleanly into LocalFilesPlatform."""
    platform = PlatformFactory.create(platform_name="local", platforms_dir=Path("platforms"))
    assert isinstance(platform, LocalFilesPlatform)
    assert platform.stage_root == Path(".stisim_stage")
    assert platform.keep_attempts is True
    assert platform.cleanup_on_success is False


@sc.timer()
def test_create_instantiates_configured_local_files_platform(tmp_path: Path) -> None:
    """Ensure PlatformFactory.create parses all LocalFilesPlatform fields from <platform_name>.yaml."""
    platforms_dir = Path(tmp_path, "platforms")
    platforms_dir.mkdir(parents=True, exist_ok=False)
    stage_target = Path(tmp_path, "custom_stage")
    yaml_dict = {
        "type": "LocalFilesPlatform",
        "stage_root": f"{stage_target.as_posix()}",
        "keep_attempts": "false",
        "cleanup_on_success": "true"
    }
    Path(platforms_dir, "local_custom.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")

    platform = PlatformFactory.create(platform_name="local_custom", platforms_dir=platforms_dir)
    assert isinstance(platform, LocalFilesPlatform)
    assert platform.stage_root == stage_target
    assert platform.keep_attempts is False
    assert platform.cleanup_on_success is True


@sc.timer()
def test_create_allows_omitting_optional_constructor_defaults(tmp_path: Path) -> None:
    """Ensure optional constructor arguments fall back to the target IPlatform defaults when omitted in YAML."""
    platforms_dir = Path(tmp_path, "platforms")
    platforms_dir.mkdir(parents=True, exist_ok=False)
    stage_target = Path(tmp_path, "minimal_stage")
    yaml_dict = {
        "type": "LocalFilesPlatform",
        "stage_root": f"{stage_target.as_posix()}"
    }
    Path(platforms_dir, "local_minimal.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")

    platform = PlatformFactory.create(platform_name="local_minimal", platforms_dir=platforms_dir)
    assert isinstance(platform, LocalFilesPlatform)
    assert platform.stage_root == stage_target
    assert platform.keep_attempts is True
    assert platform.cleanup_on_success is False


# =====================================================================
# 2. Platform Name, Directory & File Discovery Validation
# =====================================================================

@sc.timer()
@pytest.mark.parametrize("bad_name", [None,
                                      "",
                                      "   ",
                                      "../escape",
                                      "sub/dir",
                                      "bad name"])
def test_create_rejects_invalid_platform_name(tmp_path: Path, bad_name: Any) -> None:
    """Ensure platform_name is validated via validate_id before touching the filesystem."""
    with pytest.raises(ValueError, match="platform_name"):
        PlatformFactory.create(platform_name=bad_name, platforms_dir=tmp_path)


@sc.timer()
@pytest.mark.parametrize("bad_dir", [None,
                                     "",
                                     "   ",
                                     123])
def test_create_rejects_invalid_platforms_dir(bad_dir: Any) -> None:
    """Ensure platforms_dir must be a non-empty Path or str."""
    with pytest.raises(ValueError, match="platforms_dir"):
        PlatformFactory.create(platform_name="local", platforms_dir=bad_dir)


@sc.timer()
def test_create_raises_when_platforms_dir_missing(tmp_path: Path) -> None:
    """Ensure FileNotFoundError is raised if platforms_dir does not exist on disk."""
    missing_dir = Path(tmp_path, "does_not_exist")
    with pytest.raises(FileNotFoundError, match="Platforms configuration directory does not exist"):
        PlatformFactory.create(platform_name="local", platforms_dir=missing_dir)


@sc.timer()
def test_create_raises_when_platform_yaml_missing_and_lists_available(tmp_path: Path) -> None:
    """Ensure FileNotFoundError is raised for an unknown platform and lists available YAML stems."""
    yaml_dict = {
        "type": "LocalFilesPlatform",
        "stage_root": "s"
    }
    Path(tmp_path, "alpha.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")
    Path(tmp_path, "beta.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")

    with pytest.raises(FileNotFoundError, match=r"Unknown platform 'missing'.*\['alpha', 'beta'\]"):
        PlatformFactory.create(platform_name="missing", platforms_dir=tmp_path)


# =====================================================================
# 3. YAML Parsing, Mapping Shape & Platform Type Routing Validation
# =====================================================================

@sc.timer()
def test_create_rejects_malformed_yaml(tmp_path: Path) -> None:
    """Ensure invalid YAML syntax raises a descriptive ValueError."""
    yaml_dict = {
        "type": "LocalFilesPlatform",
        "  bad_indent": "[unclosed"
    }
    Path(tmp_path, "broken.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid YAML syntax"):
        PlatformFactory.create(platform_name="broken", platforms_dir=tmp_path)


@sc.timer()
def test_create_rejects_non_mapping_yaml(tmp_path: Path) -> None:
    """Ensure YAML files that do not parse into a dict raise ValueError."""
    yaml_list_text = "- item_one\n- item_two\n"
    Path(tmp_path, "list_root.yaml").write_text(yaml_list_text, encoding="utf-8")
    with pytest.raises(ValueError, match="must be a YAML mapping"):
        PlatformFactory.create(platform_name="list_root", platforms_dir=tmp_path)


@sc.timer()
@pytest.mark.parametrize("yaml_text", ["",
                                       _to_yaml({              "stage_root": ".stisim_stage"}),
                                       _to_yaml({"type": "''", "stage_root": ".stisim_stage"}),
                                       _to_yaml({"type": 123,  "stage_root": ".stisim_stage"})])
def test_create_rejects_missing_or_invalid_type_field(tmp_path: Path, yaml_text: str) -> None:
    """Ensure empty files, missing 'type', or non-string/blank 'type' raise ValueError."""
    Path(tmp_path, "bad_type.yaml").write_text(yaml_text, encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty string 'type'"):
        PlatformFactory.create(platform_name="bad_type", platforms_dir=tmp_path)


@sc.timer()
def test_create_rejects_unregistered_platform_type(tmp_path: Path) -> None:
    """Ensure an unregistered 'type' raises ValueError listing registered types."""
    yaml_dict = {
        "type": "NonExistentPlatform",
        "stage_root": ".stisim_stage"
    }
    Path(tmp_path, "unknown_cls.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported platform type 'NonExistentPlatform'"):
        PlatformFactory.create(platform_name="unknown_cls", platforms_dir=tmp_path)


# =====================================================================
# 4. Constructor Signature Validation
# =====================================================================

@sc.timer()
def test_create_rejects_unknown_configuration_keys(tmp_path: Path) -> None:
    """Ensure extra YAML keys not accepted by target __init__ raise ValueError before instantiation."""
    yaml_dict = {
        "type": "LocalFilesPlatform",
        "stage_root": ".stisim_stage",
        "made_up_param": 123
    }
    Path(tmp_path, "extra_key.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")
    with pytest.raises(ValueError, match=r"Unknown configuration key\(s\).*\['made_up_param'\]"):
        PlatformFactory.create(platform_name="extra_key", platforms_dir=tmp_path)


@sc.timer()
def test_create_rejects_missing_required_configuration_keys(tmp_path: Path) -> None:
    """Ensure omitting required __init__ arguments in YAML raises ValueError before instantiation."""
    # note: missing 'stage_root'
    yaml_dict = {
        "type": "LocalFilesPlatform",
        "keep_attempts": "true"
    }
    Path(tmp_path, "missing_req.yaml").write_text(_to_yaml(yaml_dict), encoding="utf-8")
    with pytest.raises(ValueError, match=r"Missing required configuration key\(s\).*\['stage_root'\]"):
        PlatformFactory.create(platform_name="missing_req", platforms_dir=tmp_path)

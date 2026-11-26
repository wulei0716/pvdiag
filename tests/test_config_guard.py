"""配置守卫：YAML 写错键名不能静默生效。

pydantic 默认忽略未知键，于是 `thresholds.fault_flor`（少个 o）这种手滑会让系统
一直用默认值 -5% 跑，而人以为自己设了 -6%；排查一次判定口径错要花一整天。
这里把"未知键必须报出来"钉成契约，并保证仓库里的 config.example.yaml 永远与模型同步。
"""
from pathlib import Path

import pytest
import yaml

from pvdiag.config import Settings, unknown_keys

ROOT = Path(__file__).resolve().parents[1]


def test_typo_key_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.delenv("PVDIAG_ALLOW_UNKNOWN_KEYS", raising=False)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "thresholds:\n  fault_floor: -0.06\n  fault_flor: -0.05\nbaseline:\n  noon_start: '11:00'\nextra_top: 1\n",
        encoding="utf-8")
    with pytest.raises(ValueError) as err:
        Settings.load(cfg)
    message = str(err.value)
    assert "thresholds.fault_flor" in message and "extra_top" in message
    assert "PVDIAG_ALLOW_UNKNOWN_KEYS" in message       # 明确给出放行办法


def test_unknown_keys_can_be_tolerated_explicitly(tmp_path, monkeypatch):
    monkeypatch.setenv("PVDIAG_ALLOW_UNKNOWN_KEYS", "1")
    cfg = tmp_path / "config.yaml"
    cfg.write_text("thresholds:\n  fault_floor: -0.06\n  fault_flor: -0.05\n", encoding="utf-8")
    with pytest.warns(UserWarning):
        s = Settings.load(cfg)
    assert s.thresholds.fault_floor == -0.06


def test_explicit_config_path_must_exist(tmp_path, monkeypatch):
    monkeypatch.delenv("PVDIAG_CONFIG", raising=False)
    with pytest.raises(FileNotFoundError):
        Settings.load(tmp_path / "nope.yaml")
    monkeypatch.setenv("PVDIAG_CONFIG", str(tmp_path / "nope.yaml"))
    with pytest.raises(FileNotFoundError):
        Settings.load()


def test_valid_config_loads_without_warning(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("thresholds:\n  fault_floor: -0.06\nbaseline:\n  noon_start: '11:00'\n", encoding="utf-8")
    import warnings as _w
    with _w.catch_warnings():
        _w.simplefilter("error")                      # 有任何 warning 就失败
        s = Settings.load(cfg)
    assert s.thresholds.fault_floor == -0.06


def test_shipped_example_config_matches_the_model():
    """config.example.yaml 是给现场抄的模板，里面每个键都必须在 Settings 里有定义。"""
    raw = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    assert unknown_keys(Settings, raw) == []


def test_every_settings_default_round_trips(tmp_path):
    """默认配置 dump → load 必须完全一致（防止默认值不是合法 YAML/丢字段）。"""
    s = Settings(data_dir=tmp_path / "data")
    out = tmp_path / "roundtrip.yaml"
    s.dump(out)
    again = Settings.load(out)
    assert again.model_dump() == s.model_dump()

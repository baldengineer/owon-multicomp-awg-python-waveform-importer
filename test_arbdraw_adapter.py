import json
from argparse import Namespace
from importlib.resources import files

import pytest

import awg_import
import arbdraw_bridge_adapter
from arbdraw_bridge_adapter import send_waveform


def config(**overrides):
    values = {"max_point_count": 8, "max_dac_code": 16383, "expected_identity_prefix": ""}
    values.update(overrides)
    return awg_import.Config.from_defaults(values)


def document(values=None):
    values = [0.0, 1.0, 0.0, -1.0] if values is None else values
    return {"schema": "arbdraw.waveform", "version": 1, "name": "test", "waveform": {
        "type": "custom", "highVoltage": 1.0, "lowVoltage": -1.0,
        "sampleRateMSa": 1.0, "frequencyHz": 1000.0, "sampleCount": len(values), "values": values}}


def test_in_memory_loader_and_file_loader_share_validation(tmp_path):
    cfg = config()
    assert awg_import.waveform_from_document(document(), cfg).values == (0.0, 1.0, 0.0, -1.0)
    path = tmp_path / "waveform.json"
    path.write_text(json.dumps(document()), encoding="utf-8")
    assert awg_import.load_arbdraw_json(path, cfg).values == awg_import.waveform_from_document(document(), cfg).values


def test_awg_frequency_comes_from_awg_settings():
    project = document()
    project["AWG"] = {"frequencyHz": 6000.0}
    waveform = awg_import.waveform_from_document(project, config())
    assert waveform.frequency_hz == 1000.0
    assert waveform.awg_frequency_hz == 6000.0


def test_awg_period_is_converted_to_frequency():
    project = document()
    project["AWG"] = {"periodSeconds": 1 / 6000.0}
    waveform = awg_import.waveform_from_document(project, config())
    assert waveform.awg_frequency_hz == pytest.approx(6000.0)


def test_old_format_warns_and_uses_waveform_frequency():
    with pytest.warns(UserWarning, match="older format"):
        waveform = awg_import.waveform_from_document(document(), config())
    assert waveform.awg_frequency_hz == waveform.frequency_hz == 1000.0


def test_public_modules_and_packaged_defaults_are_importable():
    from arbdraw_bridge_adapter import send_waveform as imported_sender

    assert callable(imported_sender)
    assert callable(awg_import.waveform_from_document)
    assert files("owon_xdg3000").joinpath("defaults.toml").is_file()
    assert awg_import.load_defaults("defaults.toml")["max_point_count"] == 100000


def test_missing_or_invalid_packaged_defaults_fail_closed(monkeypatch):
    def invalid_defaults(_resource):
        raise ValueError("invalid defaults")

    monkeypatch.setattr(awg_import, "load_defaults", invalid_defaults)
    with pytest.raises(RuntimeError, match="Packaged OWON defaults are unavailable"):
        arbdraw_bridge_adapter._defaults()


@pytest.mark.parametrize(("enable", "disable", "expected"), [
    (True, False, True),
    (False, True, False),
])
def test_output_control_without_file(monkeypatch, capsys, enable, disable, expected):
    calls = []
    monkeypatch.setattr(awg_import, "parse_args", lambda: Namespace(
        defaults_file="defaults.toml", visa_timeout_ms=1234, list_resources=False,
        idn=None, output=None, waveform_file=None,
        resource="USB0::INSTR", channel=2, disable_output=disable,
        enable_output=enable,
    ))
    monkeypatch.setattr(awg_import, "set_output_state", lambda *args: calls.append(args))

    assert awg_import.main() == 0
    assert calls == [("USB0::INSTR", 1234, 2, expected)]
    assert f"Channel 2 output: {'ON' if expected else 'OFF'}" in capsys.readouterr().out


@pytest.mark.parametrize("change", [
    {"schema": "bad"}, {"version": 2},
])
def test_invalid_schema_or_version(change):
    project = document()
    project.update(change)
    with pytest.raises(ValueError):
        awg_import.waveform_from_document(project, config())


def test_sample_count_and_sample_validation():
    project = document()
    project["waveform"]["sampleCount"] = 3
    with pytest.raises(ValueError):
        awg_import.waveform_from_document(project, config())
    for value in [True, "1", float("nan"), float("inf"), 2.0]:
        with pytest.raises(ValueError):
            awg_import.waveform_from_document(document([0.0, value, 0.0, -1.0]), config())


def test_dac_encoding_and_ieee_block():
    waveform = awg_import.waveform_from_document(document(), config())
    assert awg_import.encode_dab(waveform, config()) == bytes.fromhex("20003fff20000000")
    payload = b"1234"
    assert awg_import.make_ieee_block(payload) == b"#14" + payload


@pytest.mark.parametrize("options", [
    {"channel": 3}, {"persist": 1}, {"enable_output": 1}, {"timeout_ms": 0},
    {"user_slot": 0}, {"user_slot": 32, "persist": True}, {"frequency_hz": True},
    {"unknown": 1},
])
def test_bridge_rejects_invalid_options(options):
    with pytest.raises(ValueError):
        send_waveform({"resource": "USB0::INSTR", "waveform": document(), "options": options})

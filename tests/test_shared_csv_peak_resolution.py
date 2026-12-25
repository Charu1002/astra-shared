import pytest

from astra_shared.custom_antenna_csv_parser import parse_custom_antenna_csv_text
from astra_shared.custom_antenna_schema import normalize_custom_antenna
from astra_shared.param_parsing import parse_rf_params


def csv_payload(peak=28):
    return parse_custom_antenna_csv_text(
        f"psi_deg,phi_deg,gain_dbi\n0,0,{peak}\n0,180,{peak - 2}\n"
        f"10,0,{peak - 3}\n10,180,{peak - 4}\n",
        frequency_hz=12e9,
    )


def gain(payload, model="custom"):
    return parse_rf_params({"rf_schema_version": 1, "antenna_model": model,
                            "frequency_ghz": 12, "max_gain_dbi": 30,
                            "clutter_mode": "disabled", "clutter_percentile": 50,
                            "custom_antenna": payload})["max_gain_dbi"]


def test_csv_peak_survives_parser_and_normalization():
    payload = csv_payload()
    assert payload["peak_gain_dbi"] == 28
    assert payload["gain_dbi"] == [[0, -2], [-3, -4]]
    assert normalize_custom_antenna(payload)["peak_gain_dbi"] == 28
    assert gain(payload) == 28


@pytest.mark.parametrize("peak, expected", [(-10, -10), (60, 60), (-10.01, 30), (60.01, 30), (-20, 30), (0, 0)])
def test_shared_csv_peak_limits(peak, expected):
    assert gain(csv_payload(peak)) == expected


@pytest.mark.parametrize("peak", [True, "28", float("inf"), float("nan"), 10**400])
def test_invalid_peak_is_dropped(peak):
    payload = {**csv_payload(), "peak_gain_dbi": peak}
    assert "peak_gain_dbi" not in normalize_custom_antenna(payload)
    assert gain(payload) == 30


@pytest.mark.parametrize("changes", [{"source_format": "ffd"}, {"enabled": False}, {"gain_dbi": []}])
def test_unused_or_invalid_pattern_keeps_typed_gain(changes):
    assert gain({**csv_payload(), **changes}) == 30


@pytest.mark.parametrize("model", ["gaussian", "bessel", "itu_s672", "phased_array"])
def test_other_models_ignore_parked_csv_peak(model):
    assert gain(csv_payload(), model) == 30

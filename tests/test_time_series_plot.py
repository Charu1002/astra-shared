import pandas as pd

from time_series_plot import build_cn_time_series_data, build_metric_time_series_data, build_pfd_analysis_data


def test_build_received_power_time_series_data():
    df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(["2026-01-01T00:00:00Z", "2026-01-01T00:00:10Z"], utc=True),
            "sat_id": ["SAT-1", "SAT-1"],
            "received_power_dbm": ["-111.3", "-109.8"],
        }
    )

    series = build_metric_time_series_data(
        df,
        column="received_power_dbm",
        title="Received Power Time Series",
        y_label="dBm",
        unavailable_message="missing",
    )

    assert series["available"] is True
    assert series["points"][0]["value"] == -111.3
    assert series["points"][1]["time_frac"] == 1.0


def test_build_metric_time_series_data_uses_rank_one_rows():
    df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                [
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:10Z",
                    "2026-01-01T00:00:10Z",
                ],
                utc=True,
            ),
            "sat_id": ["SAT-1", "SAT-2", "SAT-1", "SAT-2"],
            "rank": [1, 2, 2, 1],
            "received_power_dbm": ["-111.3", "-108.0", "-110.0", "-109.8"],
        }
    )

    series = build_metric_time_series_data(
        df,
        column="received_power_dbm",
        title="Received Power Time Series",
        y_label="dBm",
        unavailable_message="missing",
    )

    assert [pt["sat"] for pt in series["points"]] == ["SAT-1", "SAT-2"]
    assert [pt["value"] for pt in series["points"]] == [-111.3, -109.8]


def test_build_cn_time_series_data_prefers_cn_db():
    df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(["2026-01-01T00:00:00Z", "2026-01-01T00:00:10Z"], utc=True),
            "sat_id": ["SAT-1", "SAT-1"],
            "cn0_db_hz": [62.5, 63.0],
            "cn_db": [-7.5, -7.0],
        }
    )

    series = build_cn_time_series_data(df)

    assert series["available"] is True
    assert series["title"] == "C/N Time Series"
    assert series["y_label"] == "dB"
    assert series["points"][0]["value"] == -7.5


def test_build_cn_time_series_data_falls_back_to_cn0():
    df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(["2026-01-01T00:00:00Z"], utc=True),
            "sat_id": ["SAT-1"],
            "cn0_db_hz": [62.5],
            "cn_db": [None],
        }
    )

    series = build_cn_time_series_data(df)

    assert series["available"] is True
    assert series["title"] == "C/N0 Time Series"
    assert series["y_label"] == "dB-Hz"
    assert series["points"][0]["value"] == 62.5
    assert "C/N was not available" in series["message"]


def test_pfd_mask_overlay_uses_piecewise_q_band_gso_mask():
    df = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(["2026-01-01T00:00:00Z"], utc=True),
            "sat_id": ["GEO-1"],
            "rank": [1],
            "elevation_deg": [15.0],
            "pfd_dbw_m2": [-102.0],
            "pfd_ref_dbw_m2": [-112.0],
            "pfd_limit_dbw_m2": [-113.6666666667],
            "pfd_margin_db": [-1.6666666667],
            "pfd_limit_band": ["Q-37500-40000-GSO"],
        }
    )

    result = build_pfd_analysis_data(df)
    line = {point["elevation"]: point["limit"] for point in result["limit_line"]}

    assert line[5] == -127.0
    assert line[15] == -113.66666666666667
    assert line[20] == -107.0
    assert line[25] == -105.0
    assert line[30] == -105.0

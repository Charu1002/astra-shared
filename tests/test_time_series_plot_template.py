from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_access_report_keeps_original_timeline_without_new_pfd_charts():
    template = (PROJECT_ROOT / "templates" / "access_report.html").read_text(encoding="utf-8")

    for chart_id in ("ganttChart", "countChart"):
        assert chart_id in template

    for text in ("pfdTimeSeriesChart", "pfdMaskChart", "data-pfd-analysis", "time-series-plot.js"):
        assert text not in template

    script = (PROJECT_ROOT / "static" / "js" / "access-report.js").read_text(encoding="utf-8")
    for text in ("pfdTimeSeriesChart", "pfdMaskChart", "pfdAnalysis"):
        assert text not in script

    styles = (PROJECT_ROOT / "static" / "css" / "access-report.css").read_text(encoding="utf-8")
    for text in (".pfd-line", ".pfd-point", ".pfd-mask-chart-container"):
        assert text not in styles


def test_time_series_plot_renders_rf_and_pfd_charts():
    template = (PROJECT_ROOT / "templates" / "time_series_plot.html").read_text(encoding="utf-8")

    for chart_id in ("receivedPowerChart", "cnChart", "pfdTimeSeriesChart", "pfdMaskChart"):
        assert chart_id in template

    for chart_id in ("ganttChart", "countChart"):
        assert chart_id not in template

    assert "time-series-data" in template
    assert "data-received-power-series" in template
    assert "data-cn-series" in template
    assert "time-series-plot.js" in template
    assert "time-series-plot.css" in template


def test_time_series_plot_js_draws_time_axis_ticks():
    script = (PROJECT_ROOT / "static" / "js" / "time-series-plot.js").read_text(encoding="utf-8")

    assert "function buildTimeTicks" in script
    assert "formatTimeTickLabel" in script
    assert "buildTimeTicks(series, 8)" in script

"""A0 §10.1 Radio #40 witness through the supported CLI Mode 1 entry point."""

import csv
import json
import os
import subprocess
import sys
from datetime import datetime
from hashlib import sha256
from pathlib import Path

import pytest

from tests.e2e.a0_radio_capture import artifact_dir, radio_capture, write_receipt  # noqa: F401 (pytest fixture)

APP = Path(__file__).resolve().parents[2]
FIXTURE = APP / "tests" / "fixtures" / "a0_t1_sources" / "radio40-point.json"


@pytest.mark.e2e
def test_radio40_mode1(tmp_path, radio_capture):
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    output = artifact_dir(tmp_path, "radio40", "mode1")
    project = output / "config.json"
    project.write_text(json.dumps(fixture["config"], indent=2) + "\n", encoding="utf-8")

    offset = radio_capture.mark()
    invocation = subprocess.run(
        [sys.executable, str(APP / "cli.py"), "run", str(project), "--output-dir", str(output)],
        cwd=APP,
        env={**os.environ, "USE_ENGINE_HTTP": "1"},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        check=False,
    )
    assert invocation.returncode == 0, invocation.stderr

    # CLI forwards Constellation's seven-value timeline to Radio. Check the
    # state and tick before comparing the artifact from this invocation.
    (job,) = radio_capture.jobs_since(offset, "/jobs/rf-log")
    (satellite,) = job["request"]["satellites"]
    assert satellite["id"] == fixture["sat_id"]
    utc = datetime.fromisoformat(fixture["sample_utc"])
    index = fixture["tick_index"] * 7
    timestamp, x, y, z, vx, vy, vz = satellite["positions"][index:index + 7]
    assert datetime.fromisoformat(timestamp) == utc
    assert [x, y, z] == pytest.approx(fixture["position_ecef_m"], rel=0, abs=0.001)
    assert [vx, vy, vz] == pytest.approx(fixture["velocity_ecef_m_s"], rel=0, abs=1e-6)

    csv_path = output / "point_analysis.csv"
    assert Path(invocation.stdout.strip().splitlines()[-1]).resolve() == csv_path.resolve()
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [row for row in csv.DictReader(stream) if datetime.fromisoformat(row["timestamp"]) == utc]
    (row,) = rows
    assert row["sat_id"] == fixture["sat_id"] and row["rank"] == "1"
    for field, expected in fixture["expected"].items():
        tolerance = 1.0 if field == "doppler_hz" else 0.01
        assert float(row[field]) == pytest.approx(expected, rel=0, abs=tolerance), field
    write_receipt(output, sample_utc=fixture["sample_utc"], expected_producer_commit=fixture["producer_commit"],
                  csv_row=row, csv_sha256=sha256(csv_path.read_bytes()).hexdigest(), radio_jobs=[job])

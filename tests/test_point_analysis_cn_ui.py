"""Tests for point-analysis C/N overlay rendering hooks."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import satellite_planner as sp


def test_summarize_point_cn_metrics_returns_none_for_blank_cn_db() -> None:
    metrics = sp.summarize_point_cn_metrics(
        ["timestamp", "cn0_db_hz", "cn_db", "g_over_t_db_per_k"],
        [["2026-01-01T00:00:00Z", 92.5, "", -24.6]],
    )

    assert metrics["cn0_db_hz"]["mean"] == 92.5
    assert metrics["cn_db"] is None
    assert metrics["g_over_t_db_per_k"]["mean"] == -24.6

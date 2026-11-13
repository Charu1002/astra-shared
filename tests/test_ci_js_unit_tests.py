from pathlib import Path


def test_ci_runs_reference_table_consistency_contract():
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "node tests/js/test_reference_table_consistency.js" in workflow

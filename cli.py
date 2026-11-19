"""NetSim Astra — CLI entry point.

Usage:
    python cli.py run <config.json> [--output-dir DIR] [--set KEY=VALUE] [--mode MODE]
    python cli.py serve [--port PORT]
"""

from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

import click

# Exit codes
EXIT_SUCCESS = 0
EXIT_CONFIG_ERROR = 1
EXIT_NETWORK_ERROR = 2
EXIT_COMPUTATION_ERROR = 3
EXIT_IO_ERROR = 4


def _progress(msg: str) -> None:
    """Print timestamped progress to stderr."""
    ts = datetime.now().strftime("%H:%M:%S")
    click.echo(f"[{ts}] {msg}", err=True)


@click.group()
def satplan() -> None:
    """NetSim Astra CLI."""
    pass


@satplan.command()
@click.argument("config_path", type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--output-dir", "-o", type=click.Path(), default=None, help="Output directory. Auto-generated if not specified."
)
@click.option("--set", "overrides", multiple=True, help="Override config values: --set rf.frequency_ghz=14")
@click.option("--mode", "mode_override", default=None, help="Override analysis mode: point, coverage, or footprint")
def run(
    config_path: str,
    output_dir: str | None,
    overrides: tuple[str, ...],
    mode_override: str | None,
) -> None:
    """Run a batch analysis from a config file.

    CONFIG_PATH is a JSON config file (e.g. projects/myproject/config.json).
    """
    from astra_shared.clutter_config import ClutterConfigError
    from astra_shared.param_parsing import RfParamParseError

    from cli_config import extract_rf_params, load_config, normalize_config, validate_config
    from cli_engine import run_batch
    from engine_client import RadioValidationError

    # Load config
    try:
        config = load_config(config_path, list(overrides))
    except (FileNotFoundError, ValueError, KeyError) as exc:
        click.echo(f"Config error: {exc}", err=True)
        sys.exit(EXIT_CONFIG_ERROR)

    # GAP-V4-05: surface any silent-mutation warnings from polygon hydration
    # (self-intersection repair, overlap-clipping) — previously the CLI had
    # no channel for these at all, so a run could quietly cover less area
    # than the source file(s) described. Popped so it never reaches
    # normalize_config()/validate_config()/run_batch() as a real config field.
    analysis_section = config.get("analysis")
    coverage_section = analysis_section.get("coverage") if isinstance(analysis_section, dict) else None
    hydration_warnings = (
        coverage_section.pop("polygon_hydration_warnings", None) if isinstance(coverage_section, dict) else None
    )
    if hydration_warnings:
        click.echo("Polygon hydration warnings:")
        for warning in hydration_warnings:
            click.echo(f"  - {warning}")

    # Normalize GUI auto-save format to CLI canonical format
    normalize_config(config)

    # Apply mode override
    if mode_override:
        if mode_override not in ("point", "coverage", "footprint"):
            click.echo(f"Invalid --mode: {mode_override} (must be point, coverage, or footprint)", err=True)
            sys.exit(EXIT_CONFIG_ERROR)
        config.setdefault("analysis", {})["mode"] = mode_override

    # Validate
    errors = validate_config(config)
    if errors:
        click.echo("Config validation failed:", err=True)
        for err in errors:
            click.echo(f"  - {err}", err=True)
        sys.exit(EXIT_CONFIG_ERROR)

    try:
        extract_rf_params(config)
    except ValueError as exc:
        click.echo(f"Config error: {exc}", err=True)
        sys.exit(EXIT_CONFIG_ERROR)

    # Resolve output directory
    if output_dir is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        analysis = config.get("analysis", {}).get("mode", "unknown")
        constellation = config.get("constellation", {}).get("mode", "unknown")
        output_dir = f"output/{ts}_{analysis}_{constellation}"

    out_path = Path(output_dir)

    click.echo(f"Config:  {config_path}", err=True)
    click.echo(f"Output:  {out_path}", err=True)
    click.echo("", err=True)

    t0 = time.perf_counter()

    try:
        result_csv = run_batch(config, out_path, progress_cb=_progress)
    except (ClutterConfigError, RfParamParseError, RadioValidationError) as exc:
        click.echo(f"\nConfig error: {exc}", err=True)
        sys.exit(EXIT_CONFIG_ERROR)
    except ConnectionError as exc:
        click.echo(f"\nNetwork error: {exc}", err=True)
        sys.exit(EXIT_NETWORK_ERROR)
    except (ValueError, RuntimeError) as exc:
        click.echo(f"\nComputation error: {exc}", err=True)
        sys.exit(EXIT_COMPUTATION_ERROR)
    except OSError as exc:
        click.echo(f"\nI/O error: {exc}", err=True)
        sys.exit(EXIT_IO_ERROR)

    elapsed = time.perf_counter() - t0
    click.echo("", err=True)
    click.echo(f"Done in {elapsed:.1f}s", err=True)
    click.echo(f"Output:  {result_csv}", err=True)

    # Print the output path to stdout (machine-parseable)
    click.echo(str(result_csv))


@satplan.command()
@click.option("--port", "-p", type=int, default=None, help="Port to run the web server on.")
def serve(port: int | None) -> None:
    """Start the web server (equivalent to running satellite_planner.py)."""
    from config_ui import PORT as DEFAULT_PORT

    actual_port = port or DEFAULT_PORT

    click.echo(f"Starting web server on port {actual_port}...", err=True)

    import satellite_planner

    satellite_planner.APP.run(
        host="0.0.0.0",
        port=actual_port,
        debug=False,
    )


if __name__ == "__main__":
    satplan()

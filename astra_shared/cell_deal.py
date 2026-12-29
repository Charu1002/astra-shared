"""B1 Cells dwell deal shared by Radio assignment and UI merge checks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def cell_beam_labels(beams: list[dict], beam_mode: str | None) -> list[str]:
    """Return the beam-label sequence used by Cells assignment records.

    Single-beam Cells records use the canonical label ``"1"``. Multiple-beam
    records preserve admitted beam order and use the one-based beam index when
    a beam has no ``label`` key.
    """
    if str(beam_mode).strip().lower() != "multiple":
        return ["1"]
    return [str(beam.get("label", index + 1)) for index, beam in enumerate(beams)]


def resolve_cells_schedule(rf: Mapping[str, Any], n_beams: int) -> tuple[str, str]:
    """Return the admitted hopping and pattern, with the direct-call defaults."""
    hopping = rf.get("beam_hopping") or ("pre_scheduled" if n_beams > 1 else "off")
    pattern = rf.get("illumination_pattern") or "interleaved"
    return hopping, pattern


def cells_deal(
    reachable: list[dict], n_beams: int, beam_hopping: str, illumination_pattern: str
) -> list[list[int | None]]:
    """Deal elevation-ranked cells into dwells, then order each dwell by steering.

    ``cell_index`` is the accepted Cells list's one-based index. The input is
    already ranked by descending elevation; ties retain that list order.
    """
    if isinstance(n_beams, bool) or not isinstance(n_beams, int) or n_beams < 1:
        raise ValueError("n_beams must be a positive integer")
    if beam_hopping not in {"off", "pre_scheduled"}:
        raise ValueError("beam_hopping must be off or pre_scheduled")
    if illumination_pattern not in {"consecutive", "interleaved"}:
        raise ValueError("illumination_pattern must be consecutive or interleaved")

    ranked = [(entry["cell_index"], entry["steer_deg"]) for entry in reachable]
    n_dwells = (
        (len(ranked) + n_beams - 1) // n_beams
        if beam_hopping == "pre_scheduled" and ranked
        else 1
    )
    members: list[list[tuple[int, float]]] = [[] for _ in range(n_dwells)]
    if beam_hopping == "off":
        members[0] = ranked[:n_beams]
    else:
        for rank, member in enumerate(ranked):
            dwell = (
                rank // n_beams
                if illumination_pattern == "consecutive"
                else rank % n_dwells
            )
            members[dwell].append(member)

    deal = []
    for dwell_members in members:
        ordered = sorted(dwell_members, key=lambda member: (member[1], member[0]))[
            :n_beams
        ]
        row = [index for index, _ in ordered]
        deal.append(row + [None] * (n_beams - len(row)))
    return deal

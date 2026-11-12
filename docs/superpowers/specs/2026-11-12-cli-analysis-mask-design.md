# CLI Analysis Mask Design

## Intent

Make the UI CLI apply the active Analysis minimum elevation to Point and
non-multibeam Coverage runs, exactly as the web routes do. Older project
files may contain either RF elevation-mask key; those keys are ignored for
these runs without mutating the caller's configuration.

## Scope and constraints

- UI #153 at `338c7ca` supplies `cli_config.analysis_min_elevation`; #135
  imports it and must not redefine it.
- Missing, null, or blank active Analysis values resolve to 10 degrees.
- Invalid active values are rejected before an engine call and are reported
  with their Analysis field name, including at project import.
- Multibeam and Footprint behavior remain unchanged.
- Earth-Fixed Point validation uses the effective RF block, so ignored legacy
  mask values cannot reject an otherwise valid run.

## Chosen approach

Build one copied effective RF block in `cli_config`, remove the two legacy
mask keys for applicable modes, and set the validated Analysis value. Use it
from validation, RF extraction, and the CLI log path. This avoids separate
web/CLI rules and prevents mutation of the loaded project configuration.


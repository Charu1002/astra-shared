# Phased Array Antenna Pattern Baselines

Visual regression baselines for phased array (URA - Uniform Rectangular Array) antenna patterns.

## Test Configuration

All images captured with:
- **Constellation Mode**: Fixed satellite
- **Satellite Position**: 13°N, 78°E (directly over grid center)
- **Grid Center**: 13°N, 78°E
- **Antenna Model**: Phased Array (URA)
- **Element Spacing**: 0.5λ (default)
- **Clutter**: Enabled

## Baseline Images

| File | Elements X | Elements Y | Expected Pattern |
|------|------------|------------|------------------|
| `phased_array_8x8_circular.png` | 8 | 8 | Circular/symmetric main lobe |
| `phased_array_16x4_horizontal_bands.png` | 16 | 4 | Horizontal bands (narrow E-W, wide N-S) |
| `phased_array_4x16_vertical_bands.png` | 4 | 16 | Vertical bands (wide E-W, narrow N-S) |
| `phased_array_32x2_horizontal_bands.png` | 32 | 2 | Pronounced horizontal bands with visible sidelobes |

## Pattern Physics

The Uniform Rectangular Array has a **separable** array factor:

```
AF_total = AF_x(u) × AF_y(v)

Where:
AF_n = sin(N·ψ/2) / (N·sin(ψ/2))  [sinc-like function]
```

This creates rectangular/banded patterns (not elliptical):

- **More elements** → narrower beam, visible sidelobes
- **Fewer elements** → wider beam, nearly omnidirectional
- **Equal elements (NxN)** → circular/square symmetric pattern
- **Asymmetric elements** → banded pattern perpendicular to axis with more elements

## Sidelobe Structure

The alternating green/yellow bands visible in asymmetric configurations (16x4, 32x2, etc.)
represent the main lobe and sidelobes of the array factor. This is correct physical behavior
for a uniformly-weighted rectangular array.

## Coverage Mode vs Footprint Mode

Both modes use the same antenna pattern physics (`antenna_frame_angles` → `AF_x × AF_y`),
but they visualize different things and produce different-looking shapes.

### Coverage Mode (Heatmap)

Coverage mode renders Rx power at every grid point as a color. For an 8×8 URA, this produces
a **diamond/square-shaped** heatmap — NOT circular contours:

- Along the **principal planes** of the array (phi ≈ 0°/90° in antenna frame), one array
  factor hits its first null sooner, causing steeper power rolloff.
- Along the **diagonal planes** (phi ≈ 45°), both array factors share the off-boresight
  angle and reach their first nulls at a larger angular distance, producing wider coverage.

Numerical example at 500 km altitude, 8×8, 0.5λ spacing:

| Distance from nadir | Cardinal pattern (dB) | Diagonal pattern (dB) | Spread |
|---------------------|-----------------------|-----------------------|--------|
| 50 km               | −2.4                  | −2.3                  | ~0 dB  |
| 100 km              | −11.8                 | −9.8                  | 2 dB   |
| 150 km              | −18.2                 | −26.2                 | 8 dB   |
| 200 km              | −13.3                 | −30.0                 | 17 dB  |

The 8–17 dB spread at the grid edges is clearly visible in the heatmap as a rotated-square
pattern with red/lossy zones along the diagonals.

### Footprint Mode (Boundary Polygon)

Footprint mode traces the boundary where Rx power equals the threshold. The shape depends
heavily on the threshold level:

**Tight threshold** (e.g. −85 dBm, close to nadir power):
The boundary traces the **main lobe edge**, which shows the diamond/square URA shape.
This is what the footprint physics tests validate.

**Low threshold** (e.g. −110 dBm, default):
The boundary extends far from nadir into the **"circle + 4 fans"** shape:

- **Circle** (~1400 km radius): At large off-boresight angles, the array factor hits its
  floor (−max_gain_dbi dB). All azimuths produce the same floor-level gain, so the boundary
  depends only on FSPL and the element pattern (cos^q, azimuthally symmetric).

- **4 fan extensions** (~2700 km along array principal planes): Along the antenna frame's
  cardinal directions (phi ≈ 0°, 90°, 180°, 270°), only ONE array factor is active while
  the other ≈ 1.0. This creates **sidelobe ridges** — a series of sidelobes that maintain
  power above the threshold far beyond the floor region. Along diagonal directions, both
  array factors multiply, suppressing power to the floor.

Power profile comparison (550 km LEO, EIRP 70 dBW, threshold −110 dBm):

| Azimuth direction | Power at 1000 km | Threshold crossing | Shape  |
|-------------------|------------------|--------------------|--------|
| Along-track (fan) | −99.8 dBm        | ~2700 km           | Fan    |
| Diagonal          | −107.5 dBm       | ~1420 km           | Circle |

The fan orientation follows the satellite's velocity vector (along-track/cross-track),
not geographic N/E/S/W.

### Binary Search Note

The footprint binary search assumes monotonically decreasing power with distance. At the
default −110 dBm threshold with EIRP 70 dBW, the sidelobe ridges keep power **continuously
above threshold** from nadir to boundary — no nulls dip below −110 dBm — so the binary
search converges correctly. At higher thresholds (e.g. −100 dBm), nulls between sidelobes
may create non-monotonic profiles where the binary search could converge to inconsistent
lobe boundaries.

## Date Captured

2026-01-31

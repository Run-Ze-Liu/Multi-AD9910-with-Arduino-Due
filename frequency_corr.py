"""Shared DDS calibration. References, errors and input frequencies are in Hz."""

import csv
import math
from fractions import Fraction
from pathlib import Path

import numpy as np


CORRECTION_PATH = Path(__file__).resolve().parent / "frequency_correction.txt"
LOW_FREQUENCY_HZ = 1000


def load_correction(path=CORRECTION_PATH):
    """Read reference row 0 and error rows keyed by 1-based DDS ID."""
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        rows = [row for row in csv.reader(handle) if any(cell.strip() for cell in row)]
    if not rows or rows[0][0].strip() != "0":
        raise ValueError("Calibration first row must start with reference ID 0.")
    refer = np.asarray([float(value) for value in rows[0][1:]])
    if (refer.size < 2 or not np.all(np.isfinite(refer))
            or np.any(refer < 0) or np.any(np.diff(refer) <= 0)):
        raise ValueError("Calibration needs at least two finite, nonnegative, increasing references.")
    errors = {}
    for row in rows[1:]:
        channel = int(row[0])
        if not 1 <= channel <= 20 or channel in errors:
            raise ValueError("Calibration DDS IDs must be unique and within 1..20.")
        error = np.asarray([float(value) for value in row[1:]])
        if error.shape != refer.shape or not np.all(np.isfinite(error)):
            raise ValueError("Calibration errors must be finite and match the reference count.")
        errors[channel] = error
    if not errors:
        raise ValueError("Calibration contains no DDS error rows.")
    return refer, errors


def corrected_frequency(f_input, channel, maximum, path=CORRECTION_PATH):
    """Return a safe serial frequency; never clamp or silently skip calibration."""
    if not 0 <= f_input <= maximum:
        raise ValueError(f"Input frequency must be 0..{maximum} Hz.")
    k, b = fit_channel(channel, path)
    return corrected_with_coefficients(f_input, k, b, maximum)


def fit_channel(channel, path=CORRECTION_PATH):
    """Read one snapshot and fit error_Hz = k * nominal_Hz + b by DDS ID."""
    refer, errors = load_correction(path)
    if channel not in errors:
        raise ValueError(f"Missing calibration for DDS {channel}.")
    try:
        with np.errstate(over="raise",invalid="raise",divide="raise"):
            k, b = np.polyfit(refer, errors[channel], 1)
    except (FloatingPointError,np.linalg.LinAlgError) as exc:
        raise ValueError("Calibration fit could not be calculated safely.") from exc
    if not np.isfinite(k) or not np.isfinite(b):
        raise ValueError("Calibration fit must be finite.")
    return float(k), float(b)


def corrected_with_coefficients(f_input, k, b, maximum):
    """Invert the linear error model; below 1 kHz, join zero to rounded F(1 kHz)."""
    f = float(f_input)
    if not all(math.isfinite(x) for x in (f, k, b)) or not 0 <= f <= maximum:
        raise ValueError("Frequency and calibration coefficients must be finite and in range.")
    if f == 0:
        return 0
    point = LOW_FREQUENCY_HZ if f < LOW_FREQUENCY_HZ else f
    denominator = 1.0 + k
    if not math.isfinite(denominator) or denominator <= 0:
        raise ValueError("Calibration gain 1+k must be positive and finite.")
    result = (point - b) / denominator
    if not math.isfinite(result):
        raise ValueError("Corrected frequency must be finite.")
    result = round(result)
    if f < LOW_FREQUENCY_HZ:
        # The endpoint is the actual rounded Hz value, not an unrounded fit.
        result = round(Fraction(f) * result / LOW_FREQUENCY_HZ)
    if not 0 <= result <= maximum:
        raise ValueError(f"Corrected frequency {result:g} Hz is outside 0..{maximum} Hz.")
    return int(result)


def corrected_sweep_endpoints(start_hz, end_hz, k, b, maximum):
    """Return two programmed endpoints; firmware interpolates only these values."""
    start = corrected_with_coefficients(start_hz,k,b,maximum)
    end = corrected_with_coefficients(end_hz,k,b,maximum)
    if start == end:
        raise ValueError("Corrected sweep endpoints are equal; increase the requested range.")
    return start, end

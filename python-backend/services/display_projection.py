"""Bounded visual projections; scientific objects are never rebinned here."""

import numpy as np

MAX_DISPLAY_FREQUENCIES = 512
MAX_DISPLAY_TIMES = 512
MAX_WORK_CELLS = 65_536


def _index_edges(size, maximum):
    count = min(size, maximum)
    return np.arange(count + 1, dtype=np.int64) * size // count


def _json_values(values):
    with np.errstate(over="ignore", invalid="ignore"):
        values = np.asarray(values, dtype=float)
    return [float(value) if np.isfinite(value) else None for value in values]


def _axis_projection(values, edges):
    centers = [
        float(np.mean(values[start:stop], dtype=np.longdouble))
        for start, stop in zip(edges[:-1], edges[1:])
    ]
    ranges = [
        [float(values[start]), float(values[stop - 1])]
        for start, stop in zip(edges[:-1], edges[1:])
    ]
    return centers, ranges


def _valid_axis(values):
    if np.iscomplexobj(values) or not np.issubdtype(values.dtype, np.number):
        return False
    for first in range(0, values.size, MAX_WORK_CELLS):
        block = values[max(0, first - 1) : first + MAX_WORK_CELLS]
        if not np.all(np.isfinite(block)) or np.any(np.diff(block) <= 0):
            return False
    return True


def _rectangle_mean(values):
    """A single very wide/tall display rectangle using bounded work buffers."""
    mean = np.longdouble(0)
    count = 0
    omitted = 0
    row_step = min(values.shape[0], MAX_WORK_CELLS)
    column_step = max(1, MAX_WORK_CELLS // row_step)
    for first_row in range(0, values.shape[0], row_step):
        for first_column in range(0, values.shape[1], column_step):
            tile = values[
                first_row : first_row + row_step,
                first_column : first_column + column_step,
            ]
            finite = np.isfinite(tile)
            tile_count = int(np.count_nonzero(finite))
            omitted += tile.size - tile_count
            if not tile_count:
                continue
            scaled = np.zeros(tile.shape, dtype=np.longdouble)
            np.divide(tile, tile_count, out=scaled, where=finite, dtype=np.longdouble)
            tile_mean = np.sum(scaled, dtype=np.longdouble)
            total = count + tile_count
            mean = mean * (np.longdouble(count) / total) + tile_mean * (
                np.longdouble(tile_count) / total
            )
            count = total
    return mean if count else np.nan, omitted


def _time_chunks(edges, maximum_width):
    first = 0
    while first < len(edges) - 1:
        stop = first + 1
        while stop < len(edges) - 1 and edges[stop + 1] - edges[first] <= maximum_width:
            stop += 1
        yield first, stop
        first = stop


def _time_gaps(times, edges, nominal_spacing):
    if (
        nominal_spacing is None
        or np.ndim(nominal_spacing) != 0
        or not np.isfinite(nominal_spacing)
        or nominal_spacing <= 0
    ):
        nominal_spacing = np.inf
        for first in range(0, max(0, times.size - 1), MAX_WORK_CELLS):
            nominal_spacing = min(
                nominal_spacing,
                np.min(np.diff(times[first : first + MAX_WORK_CELLS + 1])),
            )
    count = 0
    crossing = set()
    for first in range(0, max(0, times.size - 1), MAX_WORK_CELLS):
        positions = first + np.flatnonzero(
            np.diff(times[first : first + MAX_WORK_CELLS + 1])
            > float(nominal_spacing) * (1 + 1e-7)
        )
        count += positions.size
        left_groups = np.searchsorted(edges, positions, side="right") - 1
        right_groups = np.searchsorted(edges, positions + 1, side="right") - 1
        crossing.update(left_groups[left_groups == right_groups].tolist())
    return int(count), sorted(crossing)


def dynamical_projection(
    spectrum,
    *,
    max_frequency_bins=MAX_DISPLAY_FREQUENCIES,
    max_time_bins=MAX_DISPLAY_TIMES,
):
    """Cover every source cell with bounded, nonoverlapping display means.

    Rows are frequency and columns are time. Index groups partition each
    complete source axis, including an uneven final group. Finite arithmetic
    means are visual summaries only: they do not create a new Stingray
    spectrum, change its averaging factors, or provide scientific integrals.
    Axis ranges describe the first/last *bin centers*, never exposure bounds.

    Matrix work arrays cover at most 65,536 source cells, rather than duplicating
    the full scientific matrix. Dividing every finite cell by its rectangle's
    count before summing avoids overflow from adding otherwise representable
    finite powers. The original arrays, dtype and metadata remain untouched.
    """
    for value, limit in (
        (max_frequency_bins, MAX_DISPLAY_FREQUENCIES),
        (max_time_bins, MAX_DISPLAY_TIMES),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 1 <= value <= limit
        ):
            raise ValueError("Display limits must be positive integers at most 512")
    powers = np.asarray(spectrum.dyn_ps)
    frequencies = np.asarray(spectrum.freq)
    times = np.asarray(spectrum.time)
    if (
        powers.ndim != 2
        or powers.shape != (frequencies.size, times.size)
        or frequencies.ndim != 1
        or times.ndim != 1
        or not frequencies.size
        or not times.size
        or np.iscomplexobj(powers)
        or not np.issubdtype(powers.dtype, np.number)
        or not _valid_axis(frequencies)
        or not _valid_axis(times)
    ):
        raise ValueError(
            "Dynamical display requires an aligned real matrix and ordered finite axes"
        )
    frequency_edges = _index_edges(frequencies.size, max_frequency_bins)
    time_edges = _index_edges(times.size, max_time_bins)
    projected_frequencies, frequency_ranges = _axis_projection(
        frequencies, frequency_edges
    )
    projected_times, time_ranges = _axis_projection(times, time_edges)
    unchanged = (
        len(frequency_edges) == frequencies.size + 1
        and len(time_edges) == times.size + 1
    )
    omitted_nonfinite = 0
    displayed = []
    for start, stop in zip(frequency_edges[:-1], frequency_edges[1:]):
        if unchanged:
            row = powers[start]
            omitted_nonfinite += int(row.size - np.count_nonzero(np.isfinite(row)))
            displayed.append(_json_values(row))
            continue
        displayed_row = []
        for first, last in _time_chunks(
            time_edges, max(1, MAX_WORK_CELLS // (stop - start))
        ):
            block = powers[start:stop, time_edges[first] : time_edges[last]]
            if block.size > MAX_WORK_CELLS:
                value, omitted = _rectangle_mean(block)
                displayed_row.extend(_json_values([value]))
                omitted_nonfinite += omitted
                continue
            edges = time_edges[first : last + 1] - time_edges[first]
            finite = np.isfinite(block)
            column_counts = np.count_nonzero(finite, axis=0)
            counts = np.add.reduceat(column_counts, edges[:-1])
            omitted_nonfinite += int(block.size - np.sum(column_counts))
            divisors = np.repeat(counts, np.diff(edges))
            scaled = np.zeros(block.shape, dtype=np.longdouble)
            np.divide(
                block,
                divisors,
                out=scaled,
                where=finite & (divisors > 0),
                dtype=np.longdouble,
            )
            column_sums = np.sum(scaled, axis=0, dtype=np.longdouble)
            means = np.add.reduceat(column_sums, edges[:-1])
            means[counts == 0] = np.nan
            displayed_row.extend(_json_values(means))
        displayed.append(displayed_row)

    time_gap_count, crossing = _time_gaps(
        times, time_edges, getattr(spectrum, "dt", None)
    )
    return {
        "freq": projected_frequencies,
        "time": projected_times,
        "dyn_ps": displayed,
        # Existing consumers use shape for the complete scientific product.
        "shape": [int(size) for size in powers.shape],
        "display_projection": {
            "version": 1,
            "method": "identity" if unchanged else "finite_mean",
            "full_shape": [int(size) for size in powers.shape],
            "display_shape": [len(projected_frequencies), len(projected_times)],
            "max_shape": [max_frequency_bins, max_time_bins],
            "frequency_index_edges": frequency_edges.tolist(),
            "time_index_edges": time_edges.tolist(),
            "frequency_ranges": frequency_ranges,
            "time_ranges": time_ranges,
            "axis_range_meaning": "first and last source bin centers; not exposure bounds",
            "nonfinite_policy": "omit_from_display_mean",
            "omitted_nonfinite": omitted_nonfinite,
            "time_gap_count": time_gap_count,
            "time_groups_crossing_gaps": crossing,
            "full_resolution_preserved": True,
        },
    }

"""Property tests (hypothesis) for the Flickr upload-year table (#129): fitting, lookup and the SQL ladder.

``test_upload_year.py`` checks the committed table and two hand-made ones. These check every table: any samples
fit to a monotone table, the lookup never runs backwards, and the SQL the index runs gives the year the Python
lookup gives for every id, the ids on each year boundary included.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from argus_quarry.archives import upload_year as uy


def _t(year: int, month: int = 1, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp())


#: 1970 to 2100 in unix seconds: any time a table could hold.
TIMES = st.integers(0, _t(2100))
#: Flickr ids are 64-bit; small ranges keep ids colliding and neighbours adjacent.
IDS = st.one_of(st.integers(0, 60), st.integers(0, 2**40), st.integers(0, 2**62))
samples_st = st.lists(st.tuples(IDS, TIMES), max_size=40)


@st.composite
def tables(draw, max_points: int = 8) -> list[tuple[int, int]]:
    """A table as ``fit_breakpoints`` writes one: ids strictly rising, times never falling."""
    n = draw(st.integers(2, max_points))
    id_steps = draw(st.lists(st.one_of(st.integers(1, 4), st.integers(1, 10**6), st.integers(1, 2**50)), min_size=n, max_size=n))  # fmt: skip
    # Steps from none (a flat stretch) to several years, and ones that end exactly on a year boundary.
    t_steps = draw(st.lists(st.one_of(st.just(0), st.integers(0, 3), st.integers(0, 400 * 86400), st.integers(0, 4 * 366 * 86400)), min_size=n, max_size=n))  # fmt: skip
    pid, t = draw(st.integers(0, 2**40)), draw(st.one_of(st.integers(0, _t(2050)), st.sampled_from([_t(2010) - 1, _t(2010), _t(2012) - 2])))  # fmt: skip
    points = []
    for id_step, t_step in zip(id_steps, t_steps, strict=True):
        points.append((pid, t))
        pid, t = pid + id_step, min(t + t_step, _t(2100))
    return points


def _monotone(points) -> bool:
    return all(a[0] < b[0] and a[1] <= b[1] for a, b in zip(points, points[1:], strict=False))


@given(samples_st, st.integers(-2, 12))
@example([(1, 100), (2, 50)], 9)  # a later id with an earlier time
@example([(5, _t(2010)), (5, _t(2020)), (6, _t(2015))], 1)  # one id sampled twice
@example([(1000, _t(2004)), (2000, _t(2012)), (2001, _t(2012)), (3000, _t(2013)), (4000, _t(2014))], 2)  # backdated end
@example([(0, 0), (1, 0), (2, 0)], 0)
def test_fitted_breakpoints_rise_in_id_never_fall_in_time_and_keep_the_id_range(samples, bin_size):
    distinct = {pid for pid, _ in samples}
    if len(distinct) < 2:
        with pytest.raises(ValueError):
            uy.fit_breakpoints(samples, bin_size=bin_size)
        return
    points = uy.fit_breakpoints(samples, bin_size=bin_size)
    assert len(points) >= 2
    assert _monotone(points)
    assert points[0][0] == min(distinct) and points[-1][0] == max(distinct)
    # No time is invented: every breakpoint's time lies within the sampled times.
    times = [t for _, t in samples]
    assert all(min(times) <= t <= max(times) for _, t in points)
    # The order the samples arrive in changes nothing.
    assert uy.fit_breakpoints(samples[::-1], bin_size=bin_size) == points


@given(tables(), st.data())
@example([(0, 0), (1, 1)], None)
@example([(10, _t(2010)), (20, _t(2010)), (30, _t(2011))], None)  # a flat stretch
def test_posted_at_never_falls_as_the_id_rises_and_is_none_outside_the_range(points, data):
    lo, hi = points[0][0], points[-1][0]
    edge_ids = {pid + d for pid, _ in points for d in (-1, 0, 1)}
    if data is not None:
        edge_ids |= set(data.draw(st.lists(st.integers(lo - 2, hi + 2), max_size=20)))
    previous = None
    for pid in sorted(edge_ids):
        got = uy.posted_at(points, pid)
        if pid < lo or pid > hi:
            assert got is None and uy.upload_year(points, pid) is None
            continue
        assert got is not None
        assert points[0][1] <= got <= points[-1][1]
        if previous is not None:
            assert got >= previous
        previous = got
    # A breakpoint's own id reads back its own time.
    for pid, t in points:
        assert uy.posted_at(points, pid) == t
    assert uy.posted_at([], lo) is None


@given(tables())
@example([(9000, _t(2010, 6)), (9002, _t(2011, 6)), (9004, _t(2012, 6)), (9_900_017, _t(2019, 3, 7))])
@example([(0, _t(2010) - 1), (3, _t(2010) + 2)])  # id 1 lands exactly on the boundary
@example([(0, _t(2009)), (1, _t(2013))])  # several boundaries between neighbouring ids
def test_year_thresholds_name_each_year_once_in_rising_order(points):
    thresholds = uy.year_thresholds(points)
    years = [y for y, _ in thresholds]
    first_ids = [i for _, i in thresholds]
    first, last = (datetime.fromtimestamp(points[i][1], UTC).year for i in (0, -1))
    assert years == list(range(first, last + 1))
    assert first_ids == sorted(first_ids)
    assert all(points[0][0] <= i <= points[-1][0] for i in first_ids)


def _sql_years(duckdb, points, probe: list[int]) -> dict[int, int | None]:
    expr = uy.upload_year_sql("i", points)
    rows = duckdb.connect().sql(f"SELECT i, {expr} FROM unnest({probe}::BIGINT[]) t(i)").fetchall()
    return dict(rows)


@given(tables(), st.data())
@example([(9000, _t(2010, 6)), (9002, _t(2011, 6)), (9004, _t(2012, 6)), (9_900_017, _t(2019, 3, 7))], None)
@example([(0, _t(2010) - 1), (3, _t(2010) + 2)], None)
@example([(0, _t(2009)), (1, _t(2013))], None)
@example([(5, _t(2010)), (6, _t(2010))], None)  # one year: a ladder with one rung
@example([(0, _t(2010) - 1), (1677722, _t(2010))], None)  # the id before the boundary rounds into the new year
def test_the_sql_ladder_gives_the_python_year_for_every_id(points, data):
    duckdb = pytest.importorskip("duckdb")
    lo, hi = points[0][0], points[-1][0]
    assume(hi + 2 < 2**63)
    # Every id where the answer can change: the table's ends, each breakpoint and each year's first id.
    probe = {lo - 1, lo, hi, hi + 1}
    probe |= {pid + d for pid, _ in points for d in (-1, 0, 1)}
    probe |= {first_id + d for _, first_id in uy.year_thresholds(points) for d in (-2, -1, 0, 1, 2)}
    if data is not None:
        probe |= set(data.draw(st.lists(st.integers(lo - 2, hi + 2), max_size=30)))
    ids = sorted(i for i in probe if -(2**63) <= i < 2**63)
    assert _sql_years(duckdb, points, ids) == {i: uy.upload_year(points, i) for i in ids}


def test_the_sql_ladder_reads_a_missing_id_as_no_year():
    duckdb = pytest.importorskip("duckdb")
    expr = uy.upload_year_sql("i", [(0, _t(2010)), (10, _t(2012))])
    assert duckdb.connect().sql(f"SELECT {expr} FROM (SELECT NULL::BIGINT AS i)").fetchall() == [(None,)]

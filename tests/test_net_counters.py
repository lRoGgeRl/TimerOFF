"""Тесты чистых функций счётчиков: фильтр, сумма, дельта, 64-бит."""

from __future__ import annotations

import ctypes

import core.net_counters as nc
from core.net_counters import (
    IF_TYPE_SOFTWARE_LOOPBACK,
    MIB_IF_ROW2,
    InterfaceOctets,
    delta_octets,
    physical_rows,
    sum_octets,
)

GB = 1024 ** 3


def _row(luid, *, in_octets=0, out_octets=0, hardware=True, filter=False,
         if_type=6, alias="eth", description="Ethernet"):
    return InterfaceOctets(luid, alias, description, in_octets, out_octets,
                           hardware, filter, if_type)


def test_mib_if_row2_layout_matches_windows_sdk() -> None:
    assert ctypes.sizeof(MIB_IF_ROW2) == 1352
    assert MIB_IF_ROW2.InterfaceLuid.offset == 0
    assert MIB_IF_ROW2.Alias.offset == 28
    assert MIB_IF_ROW2.InOctets.offset == 1208
    assert MIB_IF_ROW2.OutOctets.offset == 1216


def test_physical_rows_filters_flags_and_loopback() -> None:
    rows = [
        _row(1),
        _row(2, hardware=False),
        _row(3, filter=True),
        _row(4, if_type=IF_TYPE_SOFTWARE_LOOPBACK),
    ]
    kept = physical_rows(rows)
    assert [row.luid for row in kept] == [1]


def test_snapshot_none_when_no_physical_rows(monkeypatch) -> None:
    monkeypatch.setattr(nc, "_read_if_rows", lambda: [])
    assert nc.snapshot_octets() is None

    monkeypatch.setattr(nc, "_read_if_rows", lambda: [_row(2, hardware=False)])
    assert nc.snapshot_octets() is None

    monkeypatch.setattr(nc, "_read_if_rows", lambda: None)
    assert nc.snapshot_octets() is None


def test_snapshot_returns_physical_rows(monkeypatch) -> None:
    monkeypatch.setattr(
        nc,
        "_read_if_rows",
        lambda: [_row(1, in_octets=10), _row(2, hardware=False)],
    )
    rows = nc.snapshot_octets()
    assert rows is not None
    assert [row.luid for row in rows] == [1]


def test_sum_octets_by_direction() -> None:
    rows = [_row(1, in_octets=100, out_octets=200), _row(2, in_octets=5, out_octets=7)]
    assert sum_octets(rows, "in") == 105
    assert sum_octets(rows, "out") == 207
    assert sum_octets(None, "in") == 0
    assert sum_octets([], "out") == 0


def test_64bit_values_not_truncated_and_delta_4_to_8_gb() -> None:
    rows = [_row(1, in_octets=5 * GB)]
    assert sum_octets(rows, "in") == 5 * GB

    prev = {1: 4 * GB}
    rows = [_row(1, in_octets=8 * GB)]
    delta, per_adapter = delta_octets(prev, rows, "in")
    assert delta == 4 * GB
    assert per_adapter == [("eth", 4 * GB)]


def test_delta_reset_and_new_luid_give_zero() -> None:
    prev = {1: 1000, 2: 500}
    rows = [_row(1, in_octets=900)]
    delta, _ = delta_octets(prev, rows, "in")
    assert delta == 0

    prev = {1: 1000}
    rows = [_row(2, in_octets=500)]
    delta, _ = delta_octets(prev, rows, "in")
    assert delta == 0

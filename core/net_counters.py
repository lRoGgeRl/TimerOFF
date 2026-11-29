"""64-битные счётчики трафика по физическим адаптерам через WinAPI ``GetIfTable2``.

Модуль не зависит от Qt: ``snapshot_octets()`` отдаёт плоский список строк,
а чистые функции ``physical_rows``/``sum_octets``/``delta_octets`` легко
тестируются без вызовов WinAPI.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import NamedTuple

IF_TYPE_SOFTWARE_LOOPBACK = 24
IF_MAX_STRING_SIZE = 256
IF_MAX_PHYS_ADDRESS_LENGTH = 32


class GUID(ctypes.Structure):
    """``GUID`` Windows SDK (16 байт) для полей InterfaceGuid/NetworkGuid."""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _InterfaceAndOperStatusFlags(ctypes.Structure):
    """Битфилд ``InterfaceAndOperStatusFlags`` из ``MIB_IF_ROW2`` (1 байт)."""

    _fields_ = [
        ("HardwareInterface", ctypes.c_ubyte, 1),
        ("FilterInterface", ctypes.c_ubyte, 1),
        ("ConnectorPresent", ctypes.c_ubyte, 1),
        ("NotAuthenticated", ctypes.c_ubyte, 1),
        ("NotMediaConnected", ctypes.c_ubyte, 1),
        ("Paused", ctypes.c_ubyte, 1),
        ("LowPower", ctypes.c_ubyte, 1),
        ("EndPointInterface", ctypes.c_ubyte, 1),
    ]


class MIB_IF_ROW2(ctypes.Structure):
    """Полная раскладка ``MIB_IF_ROW2`` (Windows SDK, 64-бит).

    ``sizeof`` на x64 равен 1352 байтам; ``InOctets`` начинается со смещения
    1208, ``OutOctets`` - 1216. ctypes сам добавляет выравнивание под
    ``ULONG64`` после ``ULONG ConnectionType``.
    """

    _fields_ = [
        ("InterfaceLuid", ctypes.c_uint64),
        ("InterfaceIndex", wintypes.DWORD),
        ("InterfaceGuid", GUID),
        ("Alias", wintypes.WCHAR * (IF_MAX_STRING_SIZE + 1)),
        ("Description", wintypes.WCHAR * (IF_MAX_STRING_SIZE + 1)),
        ("PhysicalAddressLength", wintypes.ULONG),
        ("PhysicalAddress", ctypes.c_ubyte * IF_MAX_PHYS_ADDRESS_LENGTH),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * IF_MAX_PHYS_ADDRESS_LENGTH),
        ("Mtu", wintypes.ULONG),
        ("Type", wintypes.ULONG),
        ("TunnelType", wintypes.ULONG),
        ("MediaType", wintypes.ULONG),
        ("PhysicalMediumType", wintypes.ULONG),
        ("AccessType", wintypes.ULONG),
        ("DirectionType", wintypes.ULONG),
        ("InterfaceAndOperStatusFlags", _InterfaceAndOperStatusFlags),
        ("OperStatus", wintypes.ULONG),
        ("AdminStatus", wintypes.ULONG),
        ("MediaConnectState", wintypes.ULONG),
        ("NetworkGuid", GUID),
        ("ConnectionType", wintypes.ULONG),
        ("TransmitLinkSpeed", ctypes.c_uint64),
        ("ReceiveLinkSpeed", ctypes.c_uint64),
        ("InOctets", ctypes.c_uint64),
        ("OutOctets", ctypes.c_uint64),
        ("InUcastPkts", ctypes.c_uint64),
        ("InNUcastPkts", ctypes.c_uint64),
        ("InDiscards", ctypes.c_uint64),
        ("InErrors", ctypes.c_uint64),
        ("InUnknownProtos", ctypes.c_uint64),
        ("InUcastOctets", ctypes.c_uint64),
        ("InMulticastOctets", ctypes.c_uint64),
        ("InBroadcastOctets", ctypes.c_uint64),
        ("OutUcastPkts", ctypes.c_uint64),
        ("OutNUcastPkts", ctypes.c_uint64),
        ("OutDiscards", ctypes.c_uint64),
        ("OutErrors", ctypes.c_uint64),
        ("OutUcastOctets", ctypes.c_uint64),
        ("OutMulticastOctets", ctypes.c_uint64),
        ("OutBroadcastOctets", ctypes.c_uint64),
        ("OutQLen", ctypes.c_uint64),
    ]


class MIB_IF_TABLE2(ctypes.Structure):
    """Заголовок таблицы ``GetIfTable2``; строки идут после ``NumEntries``."""

    _fields_ = [
        ("NumEntries", wintypes.ULONG),
        ("Table", MIB_IF_ROW2 * 1),
    ]


try:
    _iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    _iphlpapi.GetIfTable2.argtypes = [ctypes.POINTER(ctypes.POINTER(MIB_IF_TABLE2))]
    _iphlpapi.GetIfTable2.restype = wintypes.ULONG
    _iphlpapi.FreeMibTable.argtypes = [ctypes.c_void_p]
    _iphlpapi.FreeMibTable.restype = None
except (AttributeError, OSError):
    _iphlpapi = None  # type: ignore[assignment]


class InterfaceOctets(NamedTuple):
    """Снимок счётчиков одного сетевого интерфейса."""

    luid: int
    alias: str
    description: str
    in_octets: int
    out_octets: int
    hardware: bool
    filter: bool
    if_type: int = 0


def _read_if_rows() -> list[InterfaceOctets] | None:
    """Читает все строки ``GetIfTable2``; ``None`` при сбое WinAPI."""
    if _iphlpapi is None:
        return None

    table = ctypes.POINTER(MIB_IF_TABLE2)()
    result = _iphlpapi.GetIfTable2(ctypes.byref(table))
    if result != 0 or not table:
        return None
    try:
        count = int(table.contents.NumEntries)
        if count <= 0:
            return []
        base = ctypes.addressof(table.contents)
        rows_type = MIB_IF_ROW2 * count
        raw_rows = rows_type.from_address(base + MIB_IF_TABLE2.Table.offset)
        rows: list[InterfaceOctets] = []
        for row in raw_rows:
            rows.append(
                InterfaceOctets(
                    luid=int(row.InterfaceLuid),
                    alias=row.Alias,
                    description=row.Description,
                    in_octets=int(row.InOctets),
                    out_octets=int(row.OutOctets),
                    hardware=bool(row.InterfaceAndOperStatusFlags.HardwareInterface),
                    filter=bool(row.InterfaceAndOperStatusFlags.FilterInterface),
                    if_type=int(row.Type),
                )
            )
        return rows
    finally:
        _iphlpapi.FreeMibTable(table)


def physical_rows(rows: list[InterfaceOctets]) -> list[InterfaceOctets]:
    """Оставляет только физические адаптеры (флаги hardware/filter + не loopback)."""
    return [
        row
        for row in rows
        if row.hardware and not row.filter and row.if_type != IF_TYPE_SOFTWARE_LOOPBACK
    ]


def snapshot_octets() -> list[InterfaceOctets] | None:
    """Физические адаптеры с 64-битными счётчиками; ``None`` если их нет."""
    rows = _read_if_rows()
    if rows is None:
        return None
    physical = physical_rows(rows)
    return physical or None


def _octets(row: InterfaceOctets, direction: str) -> int:
    return row.out_octets if direction == "out" else row.in_octets


def sum_octets(rows: list[InterfaceOctets] | None, direction: str) -> int:
    """Сумма ``InOctets`` (``direction="in"``) или ``OutOctets`` (``"out"``)."""
    if not rows:
        return 0
    return sum(_octets(row, direction) for row in rows)


def delta_octets(
    prev: dict[int, int],
    rows: list[InterfaceOctets],
    direction: str,
) -> tuple[int, list[tuple[str, int]]]:
    """Прирост байт по LUID: новый LUID или сброс счётчика дают 0, не минус."""
    total = 0
    per_adapter: list[tuple[str, int]] = []
    for row in rows:
        current = _octets(row, direction)
        previous = prev.get(row.luid)
        if previous is None or current < previous:
            delta = 0
        else:
            delta = current - previous
        total += delta
        per_adapter.append((row.alias, delta))
    return total, per_adapter

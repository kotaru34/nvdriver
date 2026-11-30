# SPDX-License-Identifier: GPL-2.0
"""Fail-closed CRC comparisons shared by the UVM and modeset checkers."""
import re
from pathlib import Path

from modversion_records import ModversionError


def parse_symvers(path: Path) -> dict[str, str]:
    result = {}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) < 3 or not re.fullmatch(r'0x[0-9a-fA-F]{8}', fields[0]):
            raise ModversionError(f'invalid Module.symvers record at line {number}')
        crc, symbol = fields[0].lower(), fields[1]
        if symbol in result:
            raise ModversionError(f'duplicate Module.symvers symbol: {symbol}')
        result[symbol] = crc
    return result


def crc_mismatches(required, imported, exported, import_key, export_key):
    """An absent CRC is never a match, even if both sides lack it."""
    return [
        {'symbol': symbol, import_key: imported.get(symbol), export_key: exported.get(symbol)}
        for symbol in sorted(set(required))
        if symbol not in imported or symbol not in exported
        or imported[symbol] != exported[symbol]
    ]


def consumer_crc_mismatches(consumers, exported):
    """Check every consumer independently, never merge import CRC maps."""
    return [
        dict(mismatch, consumer=name)
        for name, required, imported in consumers
        for mismatch in crc_mismatches(required, imported, exported, 'stock_crc', 'bridge_crc')
    ]

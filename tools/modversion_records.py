#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Read module CRCs from uncompressed ELF, without invoking or loading kmod."""
import re
import struct
from pathlib import Path


class ModversionError(ValueError):
    pass


def _symbol(raw):
    if not re.fullmatch(rb'[A-Za-z0-9_.$]+', raw):
        raise ModversionError('invalid symbol name')
    return raw.decode('ascii')


def _add(result, raw, crc):
    name = _symbol(raw)
    if name in result or not 0 <= crc <= 0xffffffff:
        raise ModversionError('duplicate symbol or invalid CRC')
    result[name] = f'0x{crc:08x}'


def _padded_name(raw):
    name, sep, padding = raw.partition(b'\0')
    if not sep or any(padding):
        raise ModversionError('unterminated name or nonzero padding')
    return name


def _fixed(data, order, word):
    if not data or len(data) % 64:
        raise ModversionError('invalid fixed record length')
    result = {}
    for pos in range(0, len(data), 64):
        crc = int.from_bytes(data[pos:pos + word], order)
        _add(result, _padded_name(data[pos + word:pos + 64]), crc)
    return result


def _ubuntu(data, order):
    # Ubuntu modpost emits an 8-byte zero sentinel plus the C string NUL.
    if len(data) < 21 or data[-9:] != bytes(9):
        raise ModversionError('missing Ubuntu sentinel')
    end = len(data) - 9
    result, pos = {}, 0
    while pos < end:
        size = int.from_bytes(data[pos:pos + 4], order)
        if size < 12 or size % 4 or size > end - pos:
            raise ModversionError('invalid Ubuntu next offset')
        crc = int.from_bytes(data[pos + 4:pos + 8], order)
        name = _padded_name(data[pos + 8:pos + size])
        if size != 8 + ((len(name) + 4) & ~3):
            raise ModversionError('invalid Ubuntu padding length')
        _add(result, name, crc)
        pos += size
    if not result:
        raise ModversionError('empty Ubuntu table')
    return result


def decode_basic(data, order, word):
    candidates = []
    for decoder in (lambda: _fixed(data, order, word), lambda: _ubuntu(data, order)):
        try:
            candidates.append(decoder())
        except ModversionError:
            pass
    if len(candidates) != 1:
        raise ModversionError('invalid or ambiguous __versions layout')
    return candidates[0]


def _elf_sections(data):
    if len(data) < 16 or data[:4] != b'\x7fELF' or data[4] not in (1, 2) or data[5] not in (1, 2) or data[6] != 1:
        raise ModversionError('expected uncompressed ELF32/ELF64')
    word = 4 if data[4] == 1 else 8
    order = 'little' if data[5] == 1 else 'big'
    endian = '<' if order == 'little' else '>'
    eh = struct.Struct(endian + ('HHIIIIIHHHHHH' if word == 4 else 'HHIQQQIHHHHHH'))
    sh = struct.Struct(endian + ('IIIIIIIIII' if word == 4 else 'IIQQQQIIQQ'))
    if len(data) < 16 + eh.size:
        raise ModversionError('truncated ELF header')
    fields = eh.unpack_from(data, 16)
    etype, shoff, entsize, count, names_idx = fields[0], fields[5], fields[10], fields[11], fields[12]
    if etype != 1 or entsize != sh.size or not shoff or shoff + sh.size > len(data):
        raise ModversionError('invalid relocatable ELF section table')
    zero = sh.unpack_from(data, shoff)
    count = count or zero[5]
    names_idx = zero[6] if names_idx == 0xffff else names_idx
    if not 0 < names_idx < count or count > (len(data) - shoff) // entsize:
        raise ModversionError('invalid section count or name table')

    def section(index):
        return sh.unpack_from(data, shoff + index * entsize)

    def payload(s):
        offset, size = s[4:6]
        if s[1] == 8 or s[2] & 0x800 or offset > len(data) or size > len(data) - offset:
            raise ModversionError('invalid or compressed section')
        return data[offset:offset + size]

    names = payload(section(names_idx))
    wanted = {b'__versions', b'__version_ext_names', b'__version_ext_crcs'}
    result = {}
    for index in range(1, count):
        s = section(index)
        pos = s[0]
        end = names.find(b'\0', pos)
        if end == -1:
            raise ModversionError('invalid section name')
        name = names[pos:end]
        if name in wanted:
            if name in result:
                raise ModversionError('duplicate version section')
            result[name] = payload(s)
    return result, order, word


def parse_modversions(path: Path):
    sections, order, word = _elf_sections(path.read_bytes())
    basic = sections.get(b'__versions')
    result = decode_basic(basic, order, word) if basic else {}
    names = sections.get(b'__version_ext_names')
    crcs = sections.get(b'__version_ext_crcs')
    if names is not None or crcs is not None:
        if not names or not crcs or not names.endswith(b'\0') or len(crcs) % 4:
            raise ModversionError('invalid extended version sections')
        symbols = names[:-1].split(b'\0')
        # modpost's C string has one additional implicit NUL.
        if symbols[-1] == b'':
            symbols.pop()
        if len(symbols) != len(crcs) // 4:
            raise ModversionError('extended name/CRC count mismatch')
        extended = {}
        for i, name in enumerate(symbols):
            _add(extended, name, int.from_bytes(crcs[4*i:4*i+4], order))
        if any(extended.get(name) != crc for name, crc in result.items()):
            raise ModversionError('basic and extended CRC tables disagree')
        result = extended
    if not result:
        raise ModversionError('no version CRCs found')
    return result

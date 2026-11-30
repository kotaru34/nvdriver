#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
import struct
import tempfile
import unittest
from pathlib import Path

from modversion_records import ModversionError, decode_basic, parse_modversions


def fixed(name, crc, order='little', word=8):
    return crc.to_bytes(word, order) + name.ljust(64 - word, b'\0')


def ubuntu(name, crc, order='little'):
    body = (name + b'\0').ljust((len(name) + 4) & ~3, b'\0')
    return (len(body) + 8).to_bytes(4, order) + crc.to_bytes(4, order) + body


def elf(sections, order='little', word=8):
    endian = '<' if order == 'little' else '>'
    eh = struct.Struct(endian + ('HHIIIIIHHHHHH' if word == 4 else 'HHIQQQIHHHHHH'))
    sh = struct.Struct(endian + ('IIIIIIIIII' if word == 4 else 'IIQQQQIIQQ'))
    ident = b'\x7fELF' + bytes([1 if word == 4 else 2, 1 if order == 'little' else 2, 1]) + bytes(9)
    names = b'\0.shstrtab\0'
    data = bytearray(16 + eh.size)
    entries = [bytes(sh.size)]
    for name, body in sections:
        name_offset = len(names)
        names += name + b'\0'
        entries.append(sh.pack(name_offset, 1, 0, 0, len(data), len(body), 0, 0, 1, 0))
        data += body
    entries.append(sh.pack(1, 3, 0, 0, len(data), len(names), 0, 0, 1, 0))
    data += names
    offset = len(data)
    data += b''.join(entries)
    data[:16] = ident
    data[16:16 + eh.size] = eh.pack(1, 62 if word == 8 else 3, 1, 0, 0, offset, 0, 16 + eh.size, 0, 0, sh.size, len(entries), len(entries)-1)
    return data


class Tests(unittest.TestCase):
    def read(self, sections, order='little', word=8):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.ko'
            path.write_bytes(elf(sections, order, word))
            before = path.read_bytes()
            result = parse_modversions(path)
            self.assertEqual(path.read_bytes(), before)
            return result

    def test_fixed_elf(self):
        for order in ('little', 'big'):
            for word in (4, 8):
                with self.subTest(order=order, word=word):
                    body = fixed(b'module_layout', 0x1234abcd, order, word)
                    self.assertEqual(self.read([(b'__versions', body)], order, word), {'module_layout': '0x1234abcd'})

    def test_ubuntu_long_symbols(self):
        for order in ('little', 'big'):
            name = b'nvUvmInterface' + b'A'*100
            body = ubuntu(name, 0x11223344, order) + ubuntu(b'zero', 0, order) + bytes(9)
            self.assertEqual(self.read([(b'__versions', body)], order), {name.decode(): '0x11223344', 'zero': '0x00000000'})

    def test_invalid_basic(self):
        record = ubuntu(b'symbol', 1)
        for body in (b'', record, record + b'\0'*8, b'\x01' + record[1:] + bytes(9),
                     record + record + bytes(9), record[:-1] + b'x' + bytes(9),
                     fixed(b'bad name', 1), fixed(b'foo', 1) + fixed(b'foo', 2),
                     fixed(b'A'*56, 1), fixed(b'x', 1 << 32)):
            with self.subTest(body=body), self.assertRaises(ModversionError):
                decode_basic(body, 'little', 8)

    def test_extended_and_overlap(self):
        names = b'foo\0long_symbol\0\0'
        crcs = struct.pack('<II', 1, 2)
        sections = [(b'__version_ext_names', names), (b'__version_ext_crcs', crcs)]
        expected = {'foo': '0x00000001', 'long_symbol': '0x00000002'}
        self.assertEqual(self.read(sections), expected)
        self.assertEqual(self.read(sections + [(b'__versions', fixed(b'foo', 1))]), expected)
        with self.assertRaises(ModversionError):
            self.read(sections + [(b'__versions', fixed(b'foo', 2))])

    def test_invalid_sections(self):
        for sections in ([], [(b'__versions', b'')], [(b'__version_ext_names', b'foo\0')],
                         [(b'__version_ext_names', b'foo\0bar\0'), (b'__version_ext_crcs', bytes(4))],
                         [(b'__versions', fixed(b'foo', 1))]*2):
            with self.subTest(sections=sections), self.assertRaises(ModversionError):
                self.read(sections)

    def test_invalid_elf(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'broken.ko'
            for body in (b'not ELF', bytes(elf([(b'__versions', fixed(b'x', 1))]))[:-1]):
                path.write_bytes(body)
                with self.assertRaises(ModversionError):
                    parse_modversions(path)


if __name__ == '__main__':
    unittest.main(verbosity=2)

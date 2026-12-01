#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Selected Intr binder and adjacent profile controls, pinned original ELF."""
import argparse
import itertools
import json
from pathlib import Path
import struct

# Selected words at +0x10 of the second and third arguments. This is
# a binder profile, not yet proof that the actual runtime selects it.
SELECTED = (0x23, 0x02)
FIRST, LAST = 0x100, 0x3d0
# Semantic target identities recovered from C067 static assignments.
# Local targets use section-relative offsets, never runtime addresses.
TARGETS = (
    '_nv037770rm', '_nv037608rm', 0xc47be0, '_nv037625rm',
    '_nv037734rm', '_nv037603rm', '_nv037533rm', '_nv037713rm',
    '_nv037638rm', '_nv037550rm', '_nv037527rm', '_nv037512rm',
    0xc4aa80, 0xc4aaf0, 0xc47c20, 0xc4ab00,
    0xc4a970, 0xc4a960, 0xc47c30, 0xc4aa40,
    0xc4a950, 0xc4a940, 0xc4a920, 0xc4a900,
    0xc4a8f0, 0xc47c40, 0xc47c50, '_nv037675rm',
    0xc4a8d0, '_nv037765rm', '_nv037520rm', 0xc4ab50,
    0xc4ab60, 0xc4a8c0, 0xc4a8a0, 0xc4a880,
    0xc4a860, 0xc4a820, 0xc4a810, 0xc4a7f0,
    0xc4a7e0, '_nv037622rm', 0xc47c90, 0xc4ab70,
    0xc4aa70, 0xc4ab30, 0xc4a7c0, 0xc4a7a0,
    0xc47ca0, 0xc4a780, 0xc4a770, 0xc4a760,
    0xc4a750, 0xc47cb0, 0xc4aa20, 0xc4a730,
    0xc4a710, 0xc4a6f0, 0xc4a6d0, 0xc4a6b0,
    0xc47cc0, 0xc4aa10, 0xc4aa30, '_nv037775rm',
    '_nv037779rm', '_nv037659rm', '_nv037657rm', 0xc4ab20,
    '_nv037667rm', '_nv037651rm', '_nv037647rm', '_nv037665rm',
    0xc4a5f0, '_nv037760rm', '_nv037580rm', '_nv037558rm',
    '_nv037615rm', 0xc4aa90, 0xc47ce0, 0xc4aa60,
    0xc4ab40, 0xc47cf0, 0xc4aae0, '_nv037753rm',
    '_nv037574rm', '_nv037553rm', '_nv037628rm', '_nv037747rm',
    '_nv037569rm', 0xc47d30, 0xc4a9f0,
)


def check(e, original):
    assert len(TARGETS) == (LAST - FIRST) // 8 + 1 == 91
    obj, first, second = [e.allocate(size) for size in (0x1800, 0x100, 0x100)]
    def address(target):
        return original.BASES['.text'] + target if isinstance(target, int) else e.by_name[target]

    expected_slots = {FIRST + i * 8: address(target) for i, target in enumerate(TARGETS)}
    selected = 0
    for fill, left_fill, right_fill in itertools.product((0, 0xa5), (0, 0x3c), (0, 0xc3)):
        e.write(obj, bytes([fill]) * 0x1800)
        e.write(first, bytes([left_fill]) * 0x100)
        e.write(second, bytes([right_fill]) * 0x100)
        e.write(first + 0x10, struct.pack('<H', SELECTED[0]))
        e.write(second + 0x10, struct.pack('<H', SELECTED[1]))
        left, right = e.read(first, 0x100), e.read(second, 0x100)
        expected = bytearray(e.read(obj, 0x1800))
        for slot, pointer in expected_slots.items():
            struct.pack_into('<Q', expected, slot, pointer)
        e.call('_nv005896rm', obj, first, second)
        for slot, pointer in expected_slots.items():
            assert e.q(obj + slot) == pointer, (hex(slot), hex(e.q(obj + slot)), hex(pointer))
        assert e.read(obj, 0x1800) == expected
        assert e.read(first, 0x100) == left and e.read(second, 0x100) == right
        selected += 1
    # Deliberately nearby selector controls: do not infer a hardware
    # architecture name from these values. The observed distinguishing
    # slots must change; no claim to complete alternate profiles.
    controls = (
        (0x22, 0x02, 0x330, '_nv037646rm'),
        (0x24, 0x02, 0x310, 0xc4a670),
        (0x23, 0x01, 0x310, 0xc4a670),
        (0x23, 0x03, 0x310, 0xc4a670),
        (0x23, 0x22, 0x310, 0xc4a670),
    )
    for a, b, slot, target in controls:
        e.write(obj, b'\xa5' * 0x1800)
        e.write(first + 0x10, struct.pack('<H', a))
        e.write(second + 0x10, struct.pack('<H', b))
        e.call('_nv005896rm', obj, first, second)
        assert e.q(obj + slot) == address(target) != expected_slots[slot], (a, b, hex(slot))
        assert e.read(obj, FIRST) == b'\xa5' * FIRST
        assert e.read(obj + LAST + 8, 0x1800 - LAST - 8) == b'\xa5' * (0x1800 - LAST - 8)
    return selected, len(controls)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--object', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions must be enabled')
    import rmapi_binary_emulator as original
    original.ORIGINAL = args.object.resolve(strict=True)
    e = original.Emulator()
    selected, controls = check(e, original)
    print(json.dumps({'passed': True, 'original_sha256': original.DIGEST,
                      'selector_words': [hex(v) for v in SELECTED],
                      'selected_profile_cases': selected,
                      'selected_slots': len(TARGETS),
                      'neighbor_controls': controls,
                      'scope': 'Original binder instructions and exact selected slot snapshot; no proof of runtime selector provenance, service registration or GPU access'}, indent=2))


if __name__ == '__main__':
    main()

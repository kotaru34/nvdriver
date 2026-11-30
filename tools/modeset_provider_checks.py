# SPDX-License-Identifier: GPL-2.0
"""Verify actual modeset provider binary exports against their sidecars."""
from abi_crc_checks import crc_mismatches

REQUIRED_STOCK = {'nvidia_get_rm_ops'}
REQUIRED_FFI = {'nv_rs_modeset_' + name for name in (
    'get_rm_ops', 'alloc_stack', 'free_stack', 'enumerate_gpus',
    'open_gpu', 'close_gpu', 'op', 'set_callbacks')}


def verify(required, imports, main_def, main_exports, main_crcs, main_symvers,
           bridge_exports, bridge_crcs, bridge_symvers):
    """Keep the consumer CRC gate separate; also check linked provider identities."""
    required, imports = set(required), set(imports)
    bridge_mismatches = crc_mismatches(required, bridge_crcs, bridge_symvers,
                                      'binary_crc', 'symvers_crc')
    main_mismatches = crc_mismatches(imports, main_crcs, main_symvers,
                                    'binary_crc', 'symvers_crc')
    missing = sorted(imports - (set(main_def) & set(main_exports)))
    collisions = sorted(REQUIRED_STOCK & (set(main_exports) | set(main_symvers)))
    checks = {
        'exact_stock_rm_import_set': required == REQUIRED_STOCK,
        'exact_modeset_ffi_import_set': imports == REQUIRED_FFI,
        'bridge_binary_exports_exact': set(bridge_exports) == REQUIRED_STOCK,
        'bridge_binary_export_crcs_match_symvers': not bridge_mismatches,
        'main_binary_export_crcs_match_symvers': not main_mismatches,
        'main_binary_ffi_handlers_defined_and_exported': not missing,
        'no_direct_nvidia_get_rm_ops_binary_collision': not collisions,
    }
    return checks, {'bridge_binary_export_crc_mismatches': bridge_mismatches,
                    'main_binary_export_crc_mismatches': main_mismatches,
                    'missing_main_binary_exports': missing,
                    'main_binary_collisions': collisions}

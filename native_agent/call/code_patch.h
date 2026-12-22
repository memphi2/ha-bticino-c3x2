#ifndef C3X2_CODE_PATCH_H
#define C3X2_CODE_PATCH_H

#include <stddef.h>
#include <stdint.h>

enum c3x2_code_patch {
    C3X2_CODE_REPLACED,
    /* The bytes at the address are not the expected ones: nothing written. */
    C3X2_CODE_MISMATCH,
    /* Not one readable mapping, or its protection could not be changed. */
    C3X2_CODE_FAILED,
};

/* Replaces size bytes at address with replacement only if their
 * SHA-256 matches expected_sha256. The range must lie within one mapped page. The
 * page is writable for the copy alone and then gets its former protection
 * back; the instruction cache of the range is cleared. No other byte changes. */
enum c3x2_code_patch c3x2_code_replace(uintptr_t address, const char *expected_sha256,
                                       const unsigned char *replacement, size_t size);

#endif

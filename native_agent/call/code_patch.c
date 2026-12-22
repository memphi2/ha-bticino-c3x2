#define _GNU_SOURCE
#include "code_patch.h"

#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

/* The protection of the mapping that holds [address, address + size). */
static bool protection(uintptr_t address, size_t size, int *prot)
{
    FILE *maps = fopen("/proc/self/maps", "re");
    char line[512];
    bool found = false, start_of_line = true;
    if (!maps)
        return false;
    while (!found && fgets(line, sizeof line, maps)) {
        bool whole = strchr(line, '\n') != NULL;
        unsigned long start, end;
        char perms[5];
        /* The rest of an overlong line is no mapping of its own. */
        bool fresh = start_of_line;
        start_of_line = whole;
        if (!fresh || sscanf(line, "%lx-%lx %4s", &start, &end, perms) != 3)
            continue;
        if (address < start || address >= end)
            continue;
        if (size > end - address)
            break;
        *prot = (perms[0] == 'r' ? PROT_READ : 0) | (perms[1] == 'w' ? PROT_WRITE : 0) |
                (perms[2] == 'x' ? PROT_EXEC : 0);
        found = true;
    }
    fclose(maps);
    return found;
}

/* The written bytes reach instruction fetch. The library links no compiler
 * runtime, so on AArch64 this is the architecture's own sequence: clean the
 * data cache lines to the point of unification, then invalidate the
 * instruction cache lines, each step completed by a barrier. */
static void clear_instruction_cache(uintptr_t start, uintptr_t end)
{
#if defined(__aarch64__)
    uint64_t ctr;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    uintptr_t data_line = (uintptr_t)4 << ((ctr >> 16) & 0xf);
    uintptr_t code_line = (uintptr_t)4 << (ctr & 0xf);
    for (uintptr_t at = start & ~(data_line - 1); at < end; at += data_line)
        __asm__ volatile("dc cvau, %0" : : "r"(at) : "memory");
    __asm__ volatile("dsb ish" : : : "memory");
    for (uintptr_t at = start & ~(code_line - 1); at < end; at += code_line)
        __asm__ volatile("ic ivau, %0" : : "r"(at) : "memory");
    __asm__ volatile("dsb ish\n\tisb" : : : "memory");
#else
    __builtin___clear_cache((char *)start, (char *)end);
#endif
}

enum c3x2_code_patch c3x2_code_replace(uintptr_t address, const char *expected_sha256,
                                       const unsigned char *replacement, size_t size)
{
    long page_size = sysconf(_SC_PAGESIZE);
    int prot;
    if (!address || !expected_sha256 || !replacement || !size || page_size <= 0)
        return C3X2_CODE_FAILED;
    uintptr_t page = address & ~((uintptr_t)page_size - 1);
    if (address + size < address || address + size > page + (uintptr_t)page_size ||
        !protection(address, size, &prot) || !(prot & PROT_READ))
        return C3X2_CODE_FAILED;
    char *digest = g_compute_checksum_for_data(G_CHECKSUM_SHA256, (const guchar *)address, size);
    if (!digest)
        return C3X2_CODE_FAILED;
    bool matches = !strcmp(digest, expected_sha256);
    g_free(digest);
    if (!matches)
        return C3X2_CODE_MISMATCH;
    if (mprotect((void *)page, (size_t)page_size, PROT_READ | PROT_WRITE))
        return C3X2_CODE_FAILED;
    memcpy((void *)address, replacement, size);
    bool restored = !mprotect((void *)page, (size_t)page_size, prot);
    clear_instruction_cache(address, address + size);
    return restored ? C3X2_CODE_REPLACED : C3X2_CODE_FAILED;
}

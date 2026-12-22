/* c3x2_code_replace on pages of this test: the expected bytes are replaced
 * and the protection comes back; anything else leaves every byte alone. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "../call/code_patch.c"

static const unsigned char original[] = {0x11, 0x22, 0x33, 0x44};
static const unsigned char replacement[] = {0x1f, 0x20, 0x03, 0xd5};

static unsigned char *code_page(size_t page, size_t at)
{
    unsigned char *p = mmap(NULL, page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS,
                            -1, 0);
    assert(p != MAP_FAILED);
    memset(p, 0xaa, page);
    memcpy(p + at, original, sizeof original);
    assert(!mprotect(p, page, PROT_READ | PROT_EXEC));
    return p;
}

static int prot_of(const void *p)
{
    int prot = -1;
    assert(protection((uintptr_t)p, 1, &prot));
    return prot;
}

static bool untouched(const unsigned char *p, size_t page, size_t at)
{
    for (size_t i = 0; i != page; ++i)
        if (p[i] != (i >= at && i < at + sizeof original ? original[i - at] : 0xaa))
            return false;
    return true;
}

int main(void)
{
    size_t page = (size_t)sysconf(_SC_PAGESIZE), at = 0xffc % page;
    const char *digest = "1a835ed8734f86355ca5b835d824d486993aabf1913cd3a011b7446c0514b7c9";
    unsigned char *p = code_page(page, at);

    /* The anchor matches: these 4 bytes and no others change. */
    assert(c3x2_code_replace((uintptr_t)(p + at), digest, replacement, 4) ==
           C3X2_CODE_REPLACED);
    assert(!memcmp(p + at, replacement, 4));
    for (size_t i = 0; i != page; ++i)
        assert((i >= at && i < at + 4) || p[i] == 0xaa);
    assert(prot_of(p) == (PROT_READ | PROT_EXEC));

    /* Replaced already, or other bytes: a mismatch, nothing written. */
    assert(c3x2_code_replace((uintptr_t)(p + at), digest, replacement, 4) ==
           C3X2_CODE_MISMATCH);
    assert(!memcmp(p + at, replacement, 4) && prot_of(p) == (PROT_READ | PROT_EXEC));
    munmap(p, page);

    p = code_page(page, at);
    char other[65];
    memcpy(other, digest, sizeof other);
    other[63] = digest[63] == '0' ? '1' : '0';
    assert(c3x2_code_replace((uintptr_t)(p + at), NULL, replacement, 4) == C3X2_CODE_FAILED);
    assert(c3x2_code_replace((uintptr_t)(p + at), other, replacement, 4) ==
           C3X2_CODE_MISMATCH);
    assert(untouched(p, page, at) && prot_of(p) == (PROT_READ | PROT_EXEC));

    /* A range across a page end, an unreadable page, no address: refused. */
    assert(c3x2_code_replace((uintptr_t)(p + page - 2), digest, replacement, 4) ==
           C3X2_CODE_FAILED);
    assert(!mprotect(p, page, PROT_NONE));
    assert(c3x2_code_replace((uintptr_t)(p + at), digest, replacement, 4) ==
           C3X2_CODE_FAILED);
    assert(!mprotect(p, page, PROT_READ | PROT_EXEC));
    assert(untouched(p, page, at));
    assert(c3x2_code_replace(0, digest, replacement, 4) == C3X2_CODE_FAILED);
    munmap(p, page);

    /* An address no mapping holds. */
    p = code_page(page, at);
    munmap(p, page);
    assert(c3x2_code_replace((uintptr_t)(p + at), digest, replacement, 4) ==
           C3X2_CODE_FAILED);

    puts("code_patch: exact anchor, mismatch and refusal PASS");
    return 0;
}

#include "../call/recipient.h"

#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

static const char marker[] = "ha-entrance-calls";

static enum participant read_at(int dir)
{
    struct stat st;
    if (fstatat(dir, marker, &st, AT_SYMLINK_NOFOLLOW) < 0)
        return errno == ENOENT ? CALL_APP : CALL_FREE;
    return S_ISREG(st.st_mode) && st.st_size == 0 ? CALL_HA : CALL_FREE;
}

enum participant c3x2_read_recipient(const char *base_dir)
{
    int dir = open(base_dir, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dir < 0)
        return CALL_FREE;
    enum participant result = read_at(dir);
    close(dir);
    return result;
}

bool c3x2_write_recipient(const char *base_dir, enum participant recipient)
{
    if (recipient != CALL_APP && recipient != CALL_HA)
        return false;
    int dir = open(base_dir, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dir < 0)
        return false;
    enum participant previous = read_at(dir);
    bool ok = previous == recipient;
    if (!ok && previous != CALL_FREE) {
        if (recipient == CALL_HA) {
            int fd = openat(dir, marker, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
            ok = fd >= 0 && close(fd) == 0;
        } else {
            ok = unlinkat(dir, marker, 0) == 0;
        }
        ok = ok && fsync(dir) == 0;
    }
    close(dir);
    return ok;
}

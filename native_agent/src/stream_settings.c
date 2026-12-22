#include "agent.h"
#include "stream_limits.h"

#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* What Home Assistant asks of the entrance stream. The call module reads this
 * file at every video start (call/am_local_hook.c, sized_start) and keeps the
 * station's own value for each member left out. */
static const char name[] = "stream-settings", temporary[] = ".stream-settings.tmp";

size_t stream_settings_read(const char *base_dir, char *out, size_t cap)
{
    struct stat info;
    int dir = open(base_dir, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    int fd = dir < 0 ? -1 : openat(dir, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    ssize_t count = -1;
    if (fd >= 0 && !fstat(fd, &info) && S_ISREG(info.st_mode) && info.st_size > 0 &&
        (size_t)info.st_size < cap)
        count = read(fd, out, cap - 1);
    if (fd >= 0)
        close(fd);
    if (dir >= 0)
        close(dir);
    if (count < 1 || !json_valid(out, (size_t)count)) {
        snprintf(out, cap, "{}");
        return 2;
    }
    out[count] = 0;
    return (size_t)count;
}

bool stream_settings_parse(const char *body, size_t size, char *out, size_t cap)
{
    size_t used = (size_t)snprintf(out, cap, "{");
    if (!json_valid(body, size))
        return false;
    for (size_t i = 0; i < C3X2_STREAM_LIMITS; i++) {
        const struct c3x2_stream_limit *limit = &c3x2_stream_limits[i];
        const char *raw;
        size_t count;
        long value;
        if (!json_raw(body, size, limit->key, &raw, &count) ||
            (count == 4 && !memcmp(raw, "null", 4)))
            continue;
        if (!json_int(body, size, limit->key, &value) || value < limit->low ||
            value > limit->high || value % limit->step)
            return false;
        int wrote = snprintf(out + used, cap - used, "%s\"%s\":%ld", used > 1 ? "," : "",
                             limit->key, value);
        if (wrote < 0 || (size_t)wrote >= cap - used)
            return false;
        used += (size_t)wrote;
    }
    return used + 1 < cap && snprintf(out + used, cap - used, "}") == 1;
}

/* Store the settings; an empty object removes them. An unchanged file is
 * left alone, so a repeated request never writes. */
bool stream_settings_write(const char *base_dir, const char *text)
{
    char current[160];
    stream_settings_read(base_dir, current, sizeof current);
    if (!strcmp(current, text))
        return true;
    int dir = open(base_dir, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dir < 0)
        return false;
    bool ok;
    if (!strcmp(text, "{}")) {
        ok = !unlinkat(dir, name, 0);
    } else {
        size_t size = strlen(text);
        unlinkat(dir, temporary, 0);
        int fd = openat(dir, temporary, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
        ok = fd >= 0 && write(fd, text, size) == (ssize_t)size && !fsync(fd);
        if (fd >= 0)
            ok = !close(fd) && ok;
        ok = ok && !renameat(dir, temporary, dir, name);
        if (!ok)
            unlinkat(dir, temporary, 0);
    }
    ok = ok && !fsync(dir);
    close(dir);
    return ok;
}

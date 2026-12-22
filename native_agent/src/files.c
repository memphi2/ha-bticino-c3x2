/* Read-only checks of the station's media files: the ring photo. Each
 * runs in a job's child and writes to its
 * standard output; nothing here writes or starts anything. */
#include "agent.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define PHOTO "/var/tmp/aswm.jpg"
#define PHOTO_MAX 2097152

static bool place(const struct config *cfg, const char *file, char *path, size_t cap)
{
    return (size_t)snprintf(path, cap, "%s%s", cfg->state_root, file) < cap;
}

/* Device, inode, length and nanosecond mtime distinguish consecutive captures. */
static void stamp(const struct stat *st, char *out, size_t cap)
{
    snprintf(out, cap, "%llu:%llu:%lld:%lld.%09ld", (unsigned long long)st->st_dev,
             (unsigned long long)st->st_ino, (long long)st->st_size,
             (long long)st->st_mtim.tv_sec, (long)st->st_mtim.tv_nsec);
}

/* The stamp of a regular file that is not a link, or "absent". */
static bool file_stamp(const struct config *cfg, const char *file, char *out, size_t cap)
{
    char path[256];
    struct stat st;
    if (!place(cfg, file, path, sizeof path))
        return false;
    if (lstat(path, &st) < 0) {
        if (errno != ENOENT)
            return false;
        snprintf(out, cap, "absent");
    } else if (!S_ISREG(st.st_mode)) {
        snprintf(out, cap, "absent");
    } else {
        stamp(&st, out, cap);
    }
    return true;
}

static bool put(const char *data, size_t len)
{
    while (len) {
        ssize_t n = write(1, data, len);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return false;
        data += n;
        len -= (size_t)n;
    }
    return true;
}

static bool put_line(const char *text)
{
    return put(text, strlen(text)) && put("\n", 1);
}

int photo_stamp_job(const struct config *cfg, const char *const *args)
{
    char value[96];
    (void)args;
    return file_stamp(cfg, PHOTO, value, sizeof value) && put_line(value) ? 0 : 1;
}

/* The ring photo unless it still is the one named by args[0]. Fails after
 * the bytes when the photo changed while it was read. */
int photo_read_job(const struct config *cfg, const char *const *args)
{
    char path[256], held[96], again[96], buffer[16384];
    struct stat st, now;
    off_t left;
    int fd;
    if (!args || !args[0] || !place(cfg, PHOTO, path, sizeof path))
        return 1;
    /* A FIFO must not block the job before the descriptor can be checked. */
    fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0)
        return 1;
    int result = 1;
    if (fstat(fd, &st) < 0 || !S_ISREG(st.st_mode))
        goto done;
    stamp(&st, held, sizeof held);
    if (strcmp(held, args[0]) == 0 || st.st_size <= 0 || st.st_size > PHOTO_MAX)
        goto done;
    for (left = st.st_size; left > 0;) {
        ssize_t n = read(fd, buffer, left < (off_t)sizeof buffer ? (size_t)left : sizeof buffer);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0 || !put(buffer, (size_t)n))
            goto done;
        left -= n;
    }
    if (fstat(fd, &now) < 0)
        goto done;
    stamp(&now, again, sizeof again);
    if (strcmp(again, held) != 0 || lstat(path, &now) < 0 || !S_ISREG(now.st_mode))
        goto done;
    stamp(&now, again, sizeof again);
    result = strcmp(again, held) == 0 ? 0 : 1;
done:
    close(fd);
    return result;
}

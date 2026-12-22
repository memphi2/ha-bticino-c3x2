#ifndef _GNU_SOURCE
#define _GNU_SOURCE /* openat, kill and getrandom also under -std=c11 */
#endif
#include "private_files.h"
#include "agent.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <unistd.h>

bool c3x2_random_id(char out[33])
{
    unsigned char bytes[16];
    if (getrandom(bytes, sizeof bytes, 0) != (ssize_t)sizeof bytes)
        return false;
    for (size_t i = 0; i < sizeof bytes; ++i)
        snprintf(out + i * 2, 3, "%02x", bytes[i]);
    return true;
}

bool c3x2_json_text(const char *json, size_t len, const char *key, char *out, size_t cap)
{
    const char *const path[] = {key, NULL};
    return json_string(json, len, path, out, cap);
}

bool c3x2_json_u64(const char *json, size_t len, const char *key, uint64_t maximum,
                   uint64_t *out)
{
    const char *raw;
    size_t count;
    if (!json_raw(json, len, key, &raw, &count) || !count || count > 20 ||
        (count > 1 && raw[0] == '0'))
        return false;
    uint64_t value = 0;
    for (size_t i = 0; i < count; ++i) {
        if (raw[i] < '0' || raw[i] > '9')
            return false;
        unsigned digit = (unsigned)(raw[i] - '0');
        if (digit > maximum || value > (maximum - digit) / 10)
            return false;
        value = value * 10 + digit;
    }
    *out = value;
    return true;
}

bool c3x2_owner_matches(const char *json, size_t len, const char *owner_id, const char *epoch,
                        uint64_t generation)
{
    char id[33], seen[33];
    uint64_t number;
    return c3x2_json_text(json, len, "owner_id", id, sizeof id) && !strcmp(id, owner_id) &&
           c3x2_json_text(json, len, "epoch", seen, sizeof seen) && !strcmp(seen, epoch) &&
           c3x2_json_u64(json, len, "generation", UINT64_MAX, &number) && number > 0 &&
           number == generation;
}

bool c3x2_private_read(int directory, const char *name, char *out, size_t cap, size_t *len)
{
    struct stat info;
    int fd = openat(directory, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0)
        return false;
    bool ok = !fstat(fd, &info) && S_ISREG(info.st_mode) && info.st_uid == geteuid() &&
              (info.st_mode & 0777) == 0600 && info.st_size > 0 &&
              (uint64_t)info.st_size < cap;
    ssize_t count = ok ? read(fd, out, cap - 1) : -1;
    close(fd);
    if (count < 1 || count != info.st_size)
        return false;
    out[count] = '\0';
    if (len)
        *len = (size_t)count;
    return json_valid(out, (size_t)count);
}

bool c3x2_ready_read(int directory, struct c3x2_ready *ready)
{
    char marker[768], firmware[16], backend[24], instance[33];
    size_t len;
    long version, pid, av_pid;
    if (!c3x2_private_read(directory, "local-am-ready", marker, sizeof marker, &len) ||
        !json_int(marker, len, "version", &version) || version != 1 ||
        !json_int(marker, len, "pid", &pid) || pid <= 0 || kill((pid_t)pid, 0) ||
        !json_int(marker, len, "av_pid", &av_pid) || av_pid <= 0 || kill((pid_t)av_pid, 0) ||
        !c3x2_json_text(marker, len, "firmware", firmware, sizeof firmware) ||
        strcmp(firmware, "1.2.1") != 0 ||
        !c3x2_json_text(marker, len, "backend", backend, sizeof backend) ||
        strcmp(backend, "original_am") != 0 ||
        !c3x2_json_text(marker, len, "instance", instance, sizeof instance) ||
        !c3x2_hex_id(instance))
        return false;
    ready->pid = (pid_t)pid;
    ready->av_pid = (pid_t)av_pid;
    memcpy(ready->instance, instance, sizeof instance);
    ready->home_call = json_true(marker, len, "home_call");
    return true;
}

void c3x2_watch_open(struct c3x2_watch *watch, const char *directory, const char *name)
{
    memset(watch, 0, sizeof *watch);
    watch->fd = -1;
    if (!directory || !name || strlen(name) >= sizeof watch->name)
        return;
    snprintf(watch->name, sizeof watch->name, "%s", name);
    watch->fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    if (watch->fd < 0)
        return;
    if (inotify_add_watch(watch->fd, directory,
                          IN_ONLYDIR | IN_CREATE | IN_DELETE | IN_MODIFY | IN_CLOSE_WRITE |
                              IN_ATTRIB | IN_MOVED_FROM | IN_MOVED_TO | IN_DELETE_SELF |
                              IN_MOVE_SELF) < 0) {
        close(watch->fd);
        watch->fd = -1;
        return;
    }
    watch->active = true;
}

void c3x2_watch_close(struct c3x2_watch *watch)
{
    if (watch->active)
        close(watch->fd);
    watch->active = false;
    watch->fd = -1;
}

bool c3x2_watch_changed(struct c3x2_watch *watch)
{
    if (!watch->active)
        return true;
    bool changed = false;
    char buffer[4096] __attribute__((aligned(__alignof__(struct inotify_event))));
    for (;;) {
        ssize_t count = read(watch->fd, buffer, sizeof buffer);
        if (count < 0 && errno == EINTR)
            continue;
        if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
            return changed;
        if (count <= 0) {
            /* A watch that cannot be read reports every call from now on. */
            c3x2_watch_close(watch);
            return true;
        }
        for (char *at = buffer; at < buffer + count;) {
            const struct inotify_event *event = (const struct inotify_event *)(void *)at;
            if (event->mask & (IN_Q_OVERFLOW | IN_IGNORED | IN_DELETE_SELF | IN_MOVE_SELF)) {
                c3x2_watch_close(watch);
                return true;
            }
            if (event->len && !strcmp(event->name, watch->name))
                changed = true;
            at += sizeof *event + event->len;
        }
    }
}

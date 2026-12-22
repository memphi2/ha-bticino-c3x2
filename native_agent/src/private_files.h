#ifndef C3X2_PRIVATE_FILES_H
#define C3X2_PRIVATE_FILES_H

/* What the agent, its AM and AV adapters and the AM link share: the form of
 * their identifiers and the private files of the RAM directory. Each program
 * links this with src/json.c. */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

/* 32 lowercase hexadecimal digits: every owner, epoch, capture and instance id. */
static inline bool c3x2_hex_id(const char *text)
{
    if (!text)
        return false;
    for (unsigned i = 0; i != 32; ++i)
        if (!((text[i] >= '0' && text[i] <= '9') || (text[i] >= 'a' && text[i] <= 'f')))
            return false;
    return text[32] == '\0';
}

/* A new random id of that form. */
bool c3x2_random_id(char out[33]);

/* The text member key of a JSON object. */
bool c3x2_json_text(const char *json, size_t len, const char *key, char *out, size_t cap);

/* The unsigned decimal member key, at most maximum: no sign, fraction,
 * exponent or leading zero. */
bool c3x2_json_u64(const char *json, size_t len, const char *key, uint64_t maximum,
                   uint64_t *out);

/* Whether a JSON object names exactly this owner: owner_id, epoch, generation. */
bool c3x2_owner_matches(const char *json, size_t len, const char *owner_id, const char *epoch,
                        uint64_t generation);

/* A regular file of this user with mode 0600 and fewer than cap bytes,
 * holding valid JSON; out is NUL-terminated, len may be NULL. directory may
 * be AT_FDCWD with an absolute name. */
bool c3x2_private_read(int directory, const char *name, char *out, size_t cap, size_t *len);

/* The AM adapter's readiness, local-am-ready: version 1, firmware 1.2.1, the
 * call service, and both of its processes running. */
struct c3x2_ready {
    pid_t pid, av_pid;
    char instance[33];
    bool home_call;
};
bool c3x2_ready_read(int directory, struct c3x2_ready *ready);

/* The changes of one file in a directory, seen through inotify. */
struct c3x2_watch {
    bool active;
    int fd;
    char name[32];
};
/* Without inotify the watch stays inactive and reports every call as a change. */
void c3x2_watch_open(struct c3x2_watch *watch, const char *directory, const char *name);
/* Whether the file may have changed since the previous call. */
bool c3x2_watch_changed(struct c3x2_watch *watch);
void c3x2_watch_close(struct c3x2_watch *watch);

#endif

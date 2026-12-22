/* Answers the station's own reachability request locally. With this on, the host name
 * of that request leads to this agent on the loopback address. Both the name entry and the
 * marker live in RAM; a station restart removes them. */
#include "agent.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <unistd.h>

#define HOSTS "/var/tmp/hosts"
#define NAME "ipv4.icanhazip.com"
#define ENTRY "127.0.0.1\t" NAME "\n"
#define HOSTS_MAX 4096
#define TMPFS 0x01021994

static const char marker[] = "internet-check";

struct netcheck {
    const struct config *cfg;
    int listener;
};

static bool marked(const struct netcheck *n)
{
    char path[192];
    struct stat st;
    return (size_t)snprintf(path, sizeof path, "%s/%s", n->cfg->base_dir, marker) <
               sizeof path &&
           lstat(path, &st) == 0 && S_ISREG(st.st_mode) && st.st_size == 0;
}

static bool mark(const struct netcheck *n, bool enabled)
{
    char path[192];
    int fd;
    if ((size_t)snprintf(path, sizeof path, "%s/%s", n->cfg->base_dir, marker) >= sizeof path)
        return false;
    if (!enabled)
        return unlink(path) == 0 || errno == ENOENT;
    if (marked(n))
        return true;
    fd = open(path, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    return fd >= 0 && close(fd) == 0;
}

/* True for a line that names the checked host. */
static bool names_host(const char *line, size_t len)
{
    size_t at = 0;
    bool first = true;
    while (at < len) {
        size_t start;
        while (at < len && (line[at] == ' ' || line[at] == '\t'))
            at++;
        start = at;
        while (at < len && line[at] != ' ' && line[at] != '\t')
            at++;
        if (at == start || line[start] == '#')
            break;
        if (!first && at - start == sizeof NAME - 1 && !memcmp(line + start, NAME, at - start))
            return true;
        first = false;
    }
    return false;
}

/* Rewrites the RAM hosts file with or without the entry; nothing else changes. */
static bool hosts(const struct netcheck *n, bool enabled)
{
    char path[192], fresh[224], old[HOSTS_MAX], out[HOSTS_MAX + sizeof ENTRY];
    struct stat st;
    struct statfs fs;
    size_t at = 0, len = 0;
    ssize_t got;
    int fd;
    if ((size_t)snprintf(path, sizeof path, "%s" HOSTS, n->cfg->state_root) >= sizeof path ||
        (size_t)snprintf(fresh, sizeof fresh, "%s.c3x2", path) >= sizeof fresh)
        return false;
    fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0)
        return false;
    /* On the station the file is in RAM; anything else is left alone. */
    if (fstat(fd, &st) < 0 || !S_ISREG(st.st_mode) || st.st_size >= HOSTS_MAX ||
        (!n->cfg->state_root[0] && (fstatfs(fd, &fs) < 0 || fs.f_type != TMPFS)) ||
        (got = read(fd, old, sizeof old)) != st.st_size) {
        close(fd);
        return false;
    }
    close(fd);
    while (at < (size_t)got) {
        const char *end = memchr(old + at, '\n', (size_t)got - at);
        size_t line = end ? (size_t)(end - (old + at)) + 1 : (size_t)got - at;
        if (!names_host(old + at, end ? line - 1 : line)) {
            memcpy(out + len, old + at, line);
            len += line;
        }
        at += line;
    }
    if (enabled) {
        if (len && out[len - 1] != '\n')
            out[len++] = '\n';
        memcpy(out + len, ENTRY, sizeof ENTRY - 1);
        len += sizeof ENTRY - 1;
    }
    if (len == (size_t)got && !memcmp(out, old, len))
        return true;
    unlink(fresh);
    fd = open(fresh, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0)
        return false;
    if (write(fd, out, len) != (ssize_t)len || fchown(fd, st.st_uid, st.st_gid) < 0 ||
        fchmod(fd, st.st_mode & 0777) < 0 || close(fd) < 0 || rename(fresh, path) < 0) {
        unlink(fresh);
        return false;
    }
    return true;
}

static void stop_listening(struct netcheck *n)
{
    if (n->listener >= 0)
        close(n->listener);
    n->listener = -1;
}

static bool listen_local(struct netcheck *n)
{
    struct sockaddr_in addr = {.sin_family = AF_INET,
                               .sin_port = htons((uint16_t)n->cfg->netcheck_port),
                               .sin_addr = {htonl(INADDR_LOOPBACK)}};
    int one = 1, fd;
    if (n->listener >= 0)
        return true;
    fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0 || setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one) < 0 ||
        bind(fd, (struct sockaddr *)&addr, sizeof addr) < 0 || listen(fd, 4) < 0) {
        if (fd >= 0)
            close(fd);
        return false;
    }
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL, 0) | O_NONBLOCK);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    n->listener = fd;
    return true;
}

/* The answer exists before the name leads here, and the name goes first. */
static bool apply(struct netcheck *n, bool enabled)
{
    if (enabled) {
        if (!listen_local(n))
            return false;
        if (hosts(n, true))
            return true;
        stop_listening(n);
        return false;
    }
    if (!hosts(n, false))
        return false;
    stop_listening(n);
    return true;
}

struct netcheck *netcheck_new(const struct config *cfg)
{
    struct netcheck *n = calloc(1, sizeof *n);
    if (!n)
        return NULL;
    n->cfg = cfg;
    n->listener = -1;
    if (marked(n))
        apply(n, true);
    return n;
}

bool netcheck_enabled(const struct netcheck *n) { return n->listener >= 0; }

bool netcheck_set(struct netcheck *n, bool enabled)
{
    if (!apply(n, enabled))
        return false;
    if (mark(n, enabled))
        return true;
    if (enabled)
        apply(n, false);
    return false;
}

int netcheck_fd(const struct netcheck *n) { return n->listener; }

void netcheck_step(struct netcheck *n, bool readable)
{
    static const char reply[] =
        "HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
    char request[512];
    struct pollfd wait;
    int fd;
    if (!readable || n->listener < 0 || (fd = accept(n->listener, NULL, NULL)) < 0)
        return;
    /* A local request is there at once; nothing else may hold the agent up. */
    wait = (struct pollfd){.fd = fd, .events = POLLIN};
    if (poll(&wait, 1, 200) > 0)
        (void)!read(fd, request, sizeof request);
    (void)!write(fd, reply, sizeof reply - 1);
    close(fd);
}

/* The name must not outlive the answer. The marker stays for the next start. */
void netcheck_shutdown(struct netcheck *n)
{
    if (n->listener >= 0)
        apply(n, false);
}

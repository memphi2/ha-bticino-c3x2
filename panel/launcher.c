/* A one-shot local launch request. The session owns a private directory. */
#include "live.h"
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <poll.h>
#include <string.h>
#include <unistd.h>

bool wait_for_open(const char *dir, bool *alarm_page)
{
    *alarm_page = false;
    struct sockaddr_un addr = {.sun_family = AF_UNIX, .sun_path = "open.sock"};
    struct stat st;
    if (chdir(dir) || stat(".", &st) || st.st_uid != geteuid() || (st.st_mode & 0777) != 0700)
        return false;
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return false;
    umask(0077);
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr)) {
        close(fd);
        return false;
    }
    struct pollfd fds[] = {{fd, POLLIN, 0}, {0, POLLIN, 0}};
    bool ok = false;
    while (poll(fds, 2, 60000) > 0) {
        if (fds[1].revents) {
            char command;
            if (fds[1].revents != POLLIN || read(0, &command, 1) != 1)
                break;
            if (command == 'p')
                continue;
            ok = command == 'o';
            break;
        }
        if (fds[0].revents == POLLIN) {
            char msg[3];
            if (recv(fd, msg, sizeof msg, 0) == 2) {
                *alarm_page = !memcmp(msg, "al", 2);
                ok = *alarm_page || !memcmp(msg, "sh", 2);
            }
        }
        break;
    }
    close(fd);
    unlink(addr.sun_path);
    return ok;
}

/* Only the authenticated launcher may reach this private RAM directory.
 * Transfer the new SSH pipes directly, keeping media out of the relay. */

static int endpoint(const char *dir, const char *name, int type, bool server)
{
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    struct stat st;
    if (lstat(dir, &st) || !S_ISDIR(st.st_mode) || st.st_uid != geteuid() ||
        (st.st_mode & 0777) != 0700 ||
        snprintf(addr.sun_path, sizeof addr.sun_path, "%s/%s", dir, name) >= (int)sizeof addr.sun_path)
        return -1;
    int fd = socket(AF_UNIX, type | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    if (server) unlink(addr.sun_path);
    if ((server ? bind : connect)(fd, (struct sockaddr *)&addr, sizeof addr)) {
        close(fd);
        return -1;
    }
    return fd;
}

static int listener = -1, events = -1, channel = -1;
static bool seen, started;
static uint32_t last_event;

bool window_start(const char *dir)
{
    if (!dir) return true;
    listener = endpoint(dir, "window.sock", SOCK_SEQPACKET | SOCK_NONBLOCK, true);
    events = endpoint(dir, "call.sock", SOCK_DGRAM | SOCK_NONBLOCK, true);
    return listener >= 0 && events >= 0 && !listen(listener, 1);
}

static bool pipes(int fd, bool send_fds)
{
    int pair[] = {0, 1};
    char byte = 'P';
    struct iovec vec = {&byte, 1};
    union { struct cmsghdr align; char data[CMSG_SPACE(sizeof pair)]; } control = {0};
    struct msghdr msg = {.msg_iov = &vec, .msg_iovlen = 1,
                         .msg_control = control.data, .msg_controllen = sizeof control};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (send_fds) {
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof pair);
        memcpy(CMSG_DATA(c), pair, sizeof pair);
        return sendmsg(fd, &msg, MSG_NOSIGNAL) == 1;
    }
    if (recvmsg(fd, &msg, MSG_CMSG_CLOEXEC) != 1 || c->cmsg_level != SOL_SOCKET ||
        c->cmsg_type != SCM_RIGHTS || c->cmsg_len != CMSG_LEN(sizeof pair))
        return false;
    memcpy(pair, CMSG_DATA(c), sizeof pair);
    bool ok = dup2(pair[0], 0) == 0 && dup2(pair[1], 1) == 1;
    close(pair[0]);
    close(pair[1]);
    clearerr(stdout);
    return ok;
}

int window_attach(const char *dir)
{
    int fd = -1;
    for (int attempt = 0; attempt < 100; ++attempt) {
        fd = endpoint(dir, "window.sock", SOCK_SEQPACKET, false);
        if (fd >= 0) break;
        usleep(50000);
    }
    if (fd < 0 || !pipes(fd, true)) return 8;
    unsigned char code;
    return read(fd, &code, 1) == 1 ? code : 8;
}

bool window_end(unsigned char code)
{
    if (channel >= 0) {
        (void)send(channel, &code, 1, MSG_NOSIGNAL);
        close(channel);
        channel = -1;
        return true;
    }
    return false;
}

int window_check(int lease, uint32_t now)
{
    if (listener < 0) return 0;
    struct stat st;
    if (fstat(lease, &st) || !st.st_nlink) return 9;
    char byte;
    while (recv(events, &byte, 1, 0) == 1) {
        if (byte != 'K') return 16;
        seen = true;
        last_event = now;
    }
    if (!started) {
        started = true;
        if (!seen) last_event = now;
    }
    if (!live_offline()) return 0;
    if (now - last_event > 4000) return 16;
    if (!seen) return 0;
    int fd = accept(listener, NULL, NULL);
    if (fd < 0) return 0;
    struct pollfd p = {fd, POLLIN, 0};
    if (poll(&p, 1, 200) != 1 || !pipes(fd, false)) {
        close(fd);
        return 0;
    }
    channel = fd;
    live_reconnect();
    return 0;
}

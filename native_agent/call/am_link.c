/* Transport only: the authenticated agent's private descriptor to the live
 * call adapter. No RTC peer, broker connection, SCS or audio control. */
#define _GNU_SOURCE
#include "am_address.h"
#include "unit_address.h"
#include "../src/agent.h"
#include "../src/private_files.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>

struct owner {
    char id[33], epoch[33], role[12];
    uint64_t generation;
};

static bool same_owner(const char *packet, size_t size, const struct owner *owner)
{
    return c3x2_owner_matches(packet, size, owner->id, owner->epoch, owner->generation);
}

static bool peer_is(int fd, pid_t pid)
{
    struct sockaddr_un address;
    struct ucred peer;
    socklen_t length = sizeof address;
    int type;
    if (getpeername(fd, (struct sockaddr *)&address, &length) || address.sun_family != AF_UNIX)
        return false;
    length = sizeof type;
    if (getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &length) || type != SOCK_SEQPACKET)
        return false;
    length = sizeof peer;
    return !getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &length) &&
           peer.uid == geteuid() && peer.pid == pid;
}

static int readable(int fd, int timeout)
{
    struct pollfd item = {.fd = fd, .events = POLLIN};
    int result;
    do {
        result = poll(&item, 1, timeout);
    } while (result < 0 && errno == EINTR);
    return result > 0 && (item.revents & (POLLIN | POLLHUP | POLLERR));
}

static ssize_t receive(int fd, char packet[LOCAL_PACKET_MAX + 1], int timeout)
{
    if (!readable(fd, timeout))
        return -1;
    ssize_t size;
    do {
        size = recv(fd, packet, LOCAL_PACKET_MAX, MSG_DONTWAIT | MSG_TRUNC);
    } while (size < 0 && errno == EINTR);
    if (size <= 0 || size > LOCAL_PACKET_MAX || memchr(packet, 0, (size_t)size) ||
        !json_valid(packet, (size_t)size))
        return -1;
    packet[size] = '\0';
    return size;
}

static bool send_packet(int fd, const char *packet, size_t size)
{
    for (unsigned attempt = 0; attempt < 4; attempt++) {
        ssize_t sent = send(fd, packet, size, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (sent == (ssize_t)size)
            return true;
        if (sent < 0 && errno == EINTR)
            continue;
        if (sent >= 0 || (errno != EAGAIN && errno != EWOULDBLOCK))
            return false;
        struct pollfd item = {.fd = fd, .events = POLLOUT};
        if (poll(&item, 1, 1000) <= 0)
            return false;
    }
    return false;
}

static void failure(const struct owner *owner, const char *error)
{
    char packet[320];
    int size = snprintf(packet, sizeof packet,
        "{\"event\":\"failed\",\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%llu,\"error\":\"%s\"}",
        owner->id, owner->epoch, (unsigned long long)owner->generation, error);
    (void)send_packet(STDIN_FILENO, packet, (size_t)size);
}

static int connect_am(const char *base, const struct c3x2_ready *marker)
{
    struct sockaddr_un address;
    socklen_t size = c3x2_am_address(&address, base, "agent");
    if (!size)
        return -1;
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    if (connect(fd, (struct sockaddr *)&address, size)) {
        if (errno != EINPROGRESS)
            goto invalid;
        struct pollfd item = {.fd = fd, .events = POLLOUT};
        int error = 0;
        socklen_t length = sizeof error;
        if (poll(&item, 1, 3000) <= 0 || getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &length) || error)
            goto invalid;
    }
    if (!peer_is(fd, marker->pid))
        goto invalid;
    return fd;
invalid:
    close(fd);
    return -1;
}

static bool command_valid(const char *packet, size_t size, const struct owner *owner)
{
    char command[16];
    if (!same_owner(packet, size, owner) || !c3x2_json_text(packet, size, "command", command, sizeof command))
        return false;
    if (!strcmp(command, "offer"))
        return !strcmp(owner->role, "offerer");
    if (!strcmp(command, "answer"))
        return !strcmp(owner->role, "answerer");
    return !strcmp(command, "ice") || !strcmp(command, "accept") || !strcmp(command, "close");
}

static bool event_valid(const char *packet, size_t size, const struct owner *owner,
                         const struct c3x2_ready *marker, char event[16])
{
    char instance[33];
    if (!same_owner(packet, size, owner) || !c3x2_json_text(packet, size, "event", event, 16) ||
        !c3x2_json_text(packet, size, "instance", instance, sizeof instance) || strcmp(instance, marker->instance))
        return false;
    return !strcmp(event, "offer") || !strcmp(event, "answer") || !strcmp(event, "ice") ||
           !strcmp(event, "ready") || !strcmp(event, "accepted") ||
           !strcmp(event, "ended") || !strcmp(event, "failed");
}

int main(void)
{
    char packet[LOCAL_PACKET_MAX + 1], base[128], command[16], backend[24], mode[8], entrance[C3X2_UNIT_ADDRESS_MAX + 1];
    char capture[33], call_id[64];
    struct owner owner = {0};
    struct c3x2_ready marker = {0};
    uint64_t request;
    if (!peer_is(STDIN_FILENO, getppid()))
        return 2;
    ssize_t size = receive(STDIN_FILENO, packet, 10000);
    if (size < 0 || !c3x2_json_text(packet, (size_t)size, "command", command, sizeof command) || strcmp(command, "init") ||
        !c3x2_json_text(packet, (size_t)size, "backend", backend, sizeof backend) || strcmp(backend, "original_am") ||
        !c3x2_json_text(packet, (size_t)size, "owner_id", owner.id, sizeof owner.id) || !c3x2_hex_id(owner.id) ||
        !c3x2_json_text(packet, (size_t)size, "epoch", owner.epoch, sizeof owner.epoch) || !c3x2_hex_id(owner.epoch) ||
        !c3x2_json_u64(packet, (size_t)size, "generation", UINT64_MAX, &owner.generation) ||
        !owner.generation || owner.generation > 999999999 ||
        !c3x2_json_text(packet, (size_t)size, "role", owner.role, sizeof owner.role) ||
        !c3x2_json_text(packet, (size_t)size, "mode", mode, sizeof mode) ||
        (strcmp(mode, "view") && strcmp(mode, "call") && strcmp(mode, "home")) ||
        strcmp(owner.role, !strcmp(mode, "call") ? "answerer" : "offerer") ||
        !c3x2_json_text(packet, (size_t)size, "entrance", entrance, sizeof entrance) ||
        (!strcmp(mode, "home") ? strcmp(entrance, "0") != 0 : !c3x2_unit_address(entrance)) ||
        !c3x2_json_text(packet, (size_t)size, "base_dir", base, sizeof base) || !*base ||
        !c3x2_json_text(packet, (size_t)size, "native_capture_id", capture, sizeof capture) ||
        !c3x2_json_u64(packet, (size_t)size, "what77_request_id", UINT64_MAX, &request) || request > UINT32_MAX ||
        !c3x2_json_text(packet, (size_t)size, "call_id", call_id, sizeof call_id) ||
        (!strcmp(mode, "call") ? (!c3x2_hex_id(capture) || !request || !*call_id) : (*capture || request || *call_id)))
        return 2;
    int directory = open(base, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    struct stat info;
    if (directory < 0 || fstat(directory, &info) || info.st_uid != geteuid() || (info.st_mode & 0077) ||
        !c3x2_ready_read(directory, &marker)) {
        if (directory >= 0)
            close(directory);
        failure(&owner, "call_service_unavailable");
        return 1;
    }
    int am = connect_am(base, &marker);
    if (am < 0) {
        if (am >= 0)
            close(am);
        close(directory);
        failure(&owner, "call_service_unavailable");
        return 1;
    }
    /* AM announces only its instance before a local owner exists. Validate
     * that peer first; all messages after init must carry the owner scope. */
    char hello[LOCAL_PACKET_MAX + 1], hello_event[16], hello_backend[24], hello_instance[33];
    ssize_t hello_size = receive(am, hello, 10000);
    if (hello_size < 0 ||
        !c3x2_json_text(hello, (size_t)hello_size, "event", hello_event, sizeof hello_event) || strcmp(hello_event, "hello") ||
        !c3x2_json_text(hello, (size_t)hello_size, "backend", hello_backend, sizeof hello_backend) || strcmp(hello_backend, "original_am") ||
        !c3x2_json_text(hello, (size_t)hello_size, "instance", hello_instance, sizeof hello_instance) || strcmp(hello_instance, marker.instance) ||
        !send_packet(am, packet, (size_t)size)) {
        close(am);
        close(directory);
        failure(&owner, "call_service_handshake_failed");
        return 1;
    }
    size = receive(am, packet, 10000);
    char event[16], instance[33], negotiated[12];
    struct c3x2_ready current = {0};
    bool opened = size > 0 && same_owner(packet, (size_t)size, &owner) &&
                  c3x2_json_text(packet, (size_t)size, "event", event, sizeof event) && !strcmp(event, "opened") &&
                  c3x2_json_text(packet, (size_t)size, "backend", backend, sizeof backend) && !strcmp(backend, "original_am") &&
                  c3x2_json_text(packet, (size_t)size, "role", negotiated, sizeof negotiated) && !strcmp(negotiated, owner.role) &&
                  c3x2_json_text(packet, (size_t)size, "instance", instance, sizeof instance) && !strcmp(instance, marker.instance) &&
                  c3x2_ready_read(directory, &current) && current.pid == marker.pid &&
                  current.av_pid == marker.av_pid && !strcmp(current.instance, marker.instance);
    close(directory);
    if (!opened) {
        if (size > 0 && event_valid(packet, (size_t)size, &owner, &marker, event) && !strcmp(event, "failed"))
            (void)send_packet(STDIN_FILENO, packet, (size_t)size);
        else
            failure(&owner, "call_service_handshake_failed");
        close(am);
        return 1;
    }
    if (!send_packet(STDIN_FILENO, packet, (size_t)size)) {
        close(am);
        return 1;
    }
    for (;;) {
        struct pollfd fds[] = {{.fd = am, .events = POLLIN}, {.fd = STDIN_FILENO, .events = POLLIN}};
        int ready = poll(fds, 2, 1000);
        if (ready < 0 && errno == EINTR)
            continue;
        if (ready < 0)
            break;
        if (fds[0].revents & (POLLIN | POLLHUP | POLLERR)) {
            size = receive(am, packet, 0);
            if (size < 0 || !event_valid(packet, (size_t)size, &owner, &marker, event))
                break;
            if (!send_packet(STDIN_FILENO, packet, (size_t)size))
                break;
            if (!strcmp(event, "ended")) {
                close(am);
                return 0;
            }
        }
        if (fds[1].revents & (POLLIN | POLLHUP | POLLERR)) {
            size = receive(STDIN_FILENO, packet, 0);
            if (size < 0 || !command_valid(packet, (size_t)size, &owner) ||
                !send_packet(am, packet, (size_t)size))
                break;
        }
    }
    close(am); /* AM revokes only the local owner attached to this socket. */
    failure(&owner, "call_service_disconnected");
    return 1;
}

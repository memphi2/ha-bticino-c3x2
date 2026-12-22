#include "agent.h"
#include "private_files.h"
#include "../call/call_dispatch.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define NEGOTIATION_MS 30000
#define ACCEPT_MS 15000
#define SESSION_MS 600000
#define CHILD_STOP_MS 2000
#define CLOSE_MS 8000
#define UNIT_FRAME_MAX (C3X2_UNIT_ADDRESS_MAX + 24)
#define RESTART_FLAG "/var/tmp/flags/RESTART_SIGNAL_FLAG"

struct am_capture {
    char id[33];
    char instance[33];
    pid_t pid;
    uint32_t request_id;
    bool target_confirmed;
    char entrance[C3X2_UNIT_ADDRESS_MAX + 1]; /* the confirmed caller, else "" */
};

struct am_ring {
    struct am_capture capture;
    char previous[33];
    uint64_t sequence;
    uint64_t generation;
    bool waiting;
    bool blocked;
    int64_t deadline;
};

struct local_session {
    const struct config *cfg;
    struct bus *bus;
    struct c3x2_call_dispatch *calls;
    struct call_leg leg;
    char owner[33];
    char epoch[33];
    char module[129];
    char ha_address[INET_ADDRSTRLEN];
    char station_address[INET_ADDRSTRLEN];
    char call_id[64];
    char entrance[C3X2_UNIT_ADDRESS_MAX + 1]; /* the unit of this session, "0" for a Home Call */
    struct am_ring ring;
    uint64_t cursor;
    bool active;
    bool incoming;
    bool home;
    bool tvcc; /* a CCTV camera's view: opened by its own entry */
    bool opened;
    bool offered;
    bool answered;
    bool ready;
    bool accepting;
    bool accepted;
    bool failed;
    bool closing;
    bool close_sent;
    bool tombstone;
    char close_error[64];
    int fd;
    int restart_lock; /* held while the session is open */
    pid_t pid;
    int64_t deadline;
    int64_t expires;
    int64_t stop_deadline;
};

static void retire(struct local_session *s, const char *event, const char *error);
static void finalize(struct local_session *s, const char *event, const char *error);
static void close_step(struct local_session *s, int64_t now);

#define BACKEND "original_am"

/* The call service is the only backend; local_am enables it. */
static bool original_am(const struct local_session *s)
{
    return s && s->cfg->local_am;
}

static const char *role(const struct local_session *s)
{
    return s->incoming ? "answerer" : "offerer";
}

static int private_dir(const struct config *cfg)
{
    struct stat info;
    int fd = open(cfg->base_dir, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0)
        return -1;
    if (fstat(fd, &info) || info.st_uid != geteuid() || (info.st_mode & 0077)) {
        close(fd);
        return -1;
    }
    return fd;
}

static bool am_live(const struct local_session *s, struct c3x2_ready *ready)
{
    int dir = private_dir(s->cfg);
    if (dir < 0)
        return false;
    bool ok = c3x2_ready_read(dir, ready);
    close(dir);
    return ok;
}

/* The call service is selected, its link program is in place and its adapter is ready. */
static bool adapter_ready(const struct local_session *s, struct c3x2_ready *ready)
{
    char path[256];
    struct stat info;
    if (!original_am(s) ||
        (size_t)snprintf(path, sizeof path, "%s/c3x2-am-link", s->cfg->script_dir) >= sizeof path ||
        lstat(path, &info) || !S_ISREG(info.st_mode) || info.st_uid != geteuid() ||
        (info.st_mode & 0022) || access(path, X_OK))
        return false;
    return am_live(s, ready);
}

bool local_session_available(const struct local_session *s)
{
    struct c3x2_ready ready;
    return adapter_ready(s, &ready);
}

bool local_session_home_available(const struct local_session *s)
{
    struct c3x2_ready ready;
    return adapter_ready(s, &ready) && ready.home_call;
}

static bool read_capture(struct local_session *s, struct am_capture *capture)
{
    char text[1024], mode[12], kind[12], entrance[C3X2_UNIT_ADDRESS_MAX + 1];
    const char *target;
    size_t len, target_len;
    long pid;
    uint64_t request;
    struct c3x2_ready ready;
    if (!am_live(s, &ready))
        return false;
    int dir = private_dir(s->cfg);
    if (dir < 0)
        return false;
    bool ok = c3x2_private_read(dir, "local-am-capture", text, sizeof text, &len) &&
              c3x2_json_text(text, len, "native_capture_id", capture->id, sizeof capture->id) &&
              c3x2_hex_id(capture->id) &&
              c3x2_json_text(text, len, "instance", capture->instance, sizeof capture->instance) &&
              strcmp(capture->instance, ready.instance) == 0 &&
              json_int(text, len, "pid", &pid) && pid == ready.pid &&
              c3x2_json_text(text, len, "mode", mode, sizeof mode) && strcmp(mode, "call") == 0 &&
              c3x2_json_text(text, len, "kind", kind, sizeof kind) && strcmp(kind, "incoming") == 0 &&
              c3x2_json_text(text, len, "entrance", entrance, sizeof entrance) &&
              json_raw(text, len, "target_confirmed", &target, &target_len) &&
              ((target_len == 4 && !memcmp(target, "true", 4) && c3x2_unit_address(entrance)) ||
               (target_len == 5 && !memcmp(target, "false", 5) && !*entrance)) &&
              c3x2_json_u64(text, len, "what77_request_id", UINT64_MAX, &request) && request <= UINT32_MAX;
    close(dir);
    if (ok) {
        capture->pid = ready.pid;
        capture->request_id = (uint32_t)request;
        capture->target_confirmed = target_len == 4;
        memcpy(capture->entrance, entrance, sizeof entrance);
    }
    return ok;
}

void local_session_capture_reset(struct local_session *s)
{
    if (!original_am(s))
        return;
    s->ring = (struct am_ring){0};
    int dir = private_dir(s->cfg);
    char text[1024];
    size_t len;
    if (dir >= 0 && c3x2_private_read(dir, "local-am-capture", text, sizeof text, &len) &&
        c3x2_json_text(text, len, "native_capture_id", s->ring.previous, sizeof s->ring.previous) &&
        !c3x2_hex_id(s->ring.previous))
        s->ring.previous[0] = '\0';
    if (dir >= 0)
        close(dir);
}

static bool bind_ring_capture(struct local_session *s)
{
    struct am_capture observed = {0};
    if (!s->ring.sequence || s->ring.blocked)
        return false;
    if (s->ring.waiting && now_ms() >= s->ring.deadline) {
        s->ring.blocked = true;
        return false;
    }
    if (!read_capture(s, &observed))
        return false;
    if (*s->ring.capture.id && (strcmp(observed.id, s->ring.capture.id) ||
        strcmp(observed.instance, s->ring.capture.instance) ||
        observed.pid != s->ring.capture.pid ||
        (s->ring.capture.request_id && observed.request_id != s->ring.capture.request_id) ||
        (s->ring.capture.target_confirmed &&
         (!observed.target_confirmed || strcmp(observed.entrance, s->ring.capture.entrance))))) {
        s->ring.blocked = true;
        return false;
    }
    if (!*s->ring.capture.id && strcmp(observed.id, s->ring.previous) == 0)
        return false; /* A capture that predates the observed ring is not its proof. */
    s->ring.capture = observed;
    if (!observed.request_id || !observed.target_confirmed)
        return false; /* Freeze pending identity; await the capture and the native caller proof. */
    s->ring.waiting = false;
    return true;
}

void local_session_ring(struct local_session *s, uint64_t sequence, bool fresh)
{
    if (!original_am(s))
        return;
    if (!fresh) {
        if (s->ring.waiting)
            s->ring.blocked = true; /* Ambiguous repeated ring before capture binding. */
        return;
    }
    char previous[33];
    snprintf(previous, sizeof previous, "%s", *s->ring.capture.id ? s->ring.capture.id : s->ring.previous);
    s->ring = (struct am_ring){.sequence = sequence, .waiting = true,
                               .deadline = now_ms() + 10000};
    snprintf(s->ring.previous, sizeof s->ring.previous, "%s", previous);
    (void)bind_ring_capture(s);
}

bool local_session_caller_ready(struct local_session *s, uint64_t generation,
                                const char *entrance)
{
    if (!original_am(s))
        return true;
    if (!generation || (s->ring.generation && s->ring.generation != generation)) {
        s->ring.blocked = true;
        return false;
    }
    s->ring.generation = generation;
    if (!bind_ring_capture(s))
        return false;
    if (!entrance || strcmp(s->ring.capture.entrance, entrance)) {
        /* The call service confirmed another caller than the bus named. */
        s->ring.blocked = true;
        return false;
    }
    /* Keep correlating the new call, but publish readiness only once
     * its worker can actually take the slot. The bus polls this again. */
    return !s->active && s->pid <= 0;
}

/* The caller frame of this session's unit. */
static bool unit_frame(const struct local_session *s, const char *frame)
{
    char expected[UNIT_FRAME_MAX];
    snprintf(expected, sizeof expected, C3X2_ENTRANCE_CALLER_PREFIX "%s##", s->entrance);
    return !strcmp(frame, expected);
}

static bool identity(const struct local_session *s, const char *owner,
                      const char *body, size_t len)
{
    char epoch[33];
    uint64_t generation;
    return s && owner && c3x2_hex_id(owner) && strcmp(s->owner, owner) == 0 &&
           c3x2_json_text(body, len, "epoch", epoch, sizeof epoch) && strcmp(epoch, s->epoch) == 0 &&
           c3x2_json_u64(body, len, "generation", UINT64_MAX, &generation) && generation == s->leg.generation;
}

static bool current(const struct local_session *s)
{
    return s && s->active && s->calls->owner.active &&
           s->calls->owner.generation == s->leg.generation &&
           s->calls->owner.connections[CALL_HA] == s->leg.connection &&
           strcmp(bus_epoch(s->bus), s->epoch) == 0;
}

static bool lease_write(struct local_session *s)
{
    char name[64], text[256];
    int dir = private_dir(s->cfg);
    if (dir < 0)
        return false;
    snprintf(name, sizeof name, ".local-rtc-owner-%s", s->owner);
    int fd = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    int len = snprintf(text, sizeof text,
                        "{\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%llu}\n",
                        s->owner, s->epoch, (unsigned long long)s->leg.generation);
    bool ok = fd >= 0 && write(fd, text, (size_t)len) == len && !fsync(fd);
    if (fd >= 0)
        close(fd);
    if (ok)
        ok = !renameat(dir, name, dir, "local-rtc-owner") && !fsync(dir);
    if (!ok)
        unlinkat(dir, name, 0);
    close(dir);
    return ok;
}

static void lease_remove(struct local_session *s)
{
    char text[512], owner[33];
    size_t len;
    int dir = private_dir(s->cfg);
    if (dir < 0)
        return;
    if (c3x2_private_read(dir, "local-rtc-owner", text, sizeof text, &len) &&
        c3x2_json_text(text, len, "owner_id", owner, sizeof owner) && identity(s, owner, text, len)) {
        unlinkat(dir, "local-rtc-owner", 0);
        fsync(dir);
    }
    close(dir);
}

static bool emit_event(struct local_session *s, const char *event,
                        const char *key, const char *value, int mline)
{
    char data[LOCAL_PACKET_MAX + 1024];
    size_t n = (size_t)snprintf(data, sizeof data,
                               "{\"owner_id\":\"%s\",\"epoch\":\"%s\","
                               "\"generation\":%llu,\"event\":\"%s\"",
                               s->owner, s->epoch, (unsigned long long)s->leg.generation, event);
    if (key && value) {
        n += (size_t)snprintf(data + n, sizeof data - n, ",\"%s\":", key);
        n = json_quote(data, n, sizeof data - 64, value);
        if (!n)
            return false;
    }
    if (mline >= 0)
        n += (size_t)snprintf(data + n, sizeof data - n, ",\"mline\":%d", mline);
    if (n + 2 >= sizeof data)
        return false;
    data[n++] = '}';
    data[n] = '\0';
    bus_local_event(s->bus, data);
    return true;
}

static bool send_packet(struct local_session *s, const char *packet, size_t len)
{
    if (s->fd < 0 || !len || len > LOCAL_PACKET_MAX)
        return false;
    ssize_t sent;
    do {
        sent = send(s->fd, packet, len, MSG_DONTWAIT | MSG_NOSIGNAL);
    } while (sent < 0 && errno == EINTR);
    return sent == (ssize_t)len;
}

static bool send_simple(struct local_session *s, const char *command)
{
    char packet[256];
    int len = snprintf(packet, sizeof packet,
        "{\"command\":\"%s\",\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%llu}",
        command, s->owner, s->epoch, (unsigned long long)s->leg.generation);
    return send_packet(s, packet, (size_t)len);
}

static bool send_value(struct local_session *s, const char *command,
                        const char *name, const char *value, int mline)
{
    char packet[LOCAL_PACKET_MAX + 1];
    size_t n = (size_t)snprintf(packet, sizeof packet,
        "{\"command\":\"%s\",\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%llu,\"%s\":",
        command, s->owner, s->epoch, (unsigned long long)s->leg.generation, name);
    n = json_quote(packet, n, sizeof packet - 64, value);
    if (!n)
        return false;
    if (mline >= 0)
        n += (size_t)snprintf(packet + n, sizeof packet - n, ",\"mline\":%d", mline);
    packet[n++] = '}';
    return send_packet(s, packet, n);
}

static void stop_child(struct local_session *s)
{
    if (s->fd >= 0) {
        if (!s->close_sent)
            (void)send_simple(s, "close");
        close(s->fd);
        s->fd = -1;
    }
    if (s->pid > 0) {
        kill(-s->pid, SIGTERM);
        kill(s->pid, SIGTERM);
        s->stop_deadline = now_ms() + CHILD_STOP_MS;
    }
}

/* HA's display scripts restart the answering machine or display only under
 * this lock, and never while a restart is already pending. */
static int restart_lock(const struct config *cfg)
{
    int dir = private_dir(cfg);
    if (dir < 0)
        return -1;
    int fd = openat(dir, "restart.lock", O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
    close(dir);
    if (fd < 0)
        return -1;
    if (flock(fd, LOCK_EX | LOCK_NB) || access(RESTART_FLAG, F_OK) == 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static void restart_unlock(struct local_session *s)
{
    if (s->restart_lock >= 0)
        close(s->restart_lock);
    s->restart_lock = -1;
}

static void finalize(struct local_session *s, const char *event, const char *error)
{
    if (!s || !s->active)
        return;
    s->active = false;
    restart_unlock(s);
    s->closing = false;
    s->tombstone = false;
    s->failed = strcmp(event, "failed") == 0;
    lease_remove(s);
    stop_child(s);
    c3x2_call_leave(&s->calls->owner, s->leg);
    if (!s->incoming)
        c3x2_call_end(&s->calls->owner, s->leg.generation);
    (void)emit_event(s, event, error ? "error" : NULL, error, -1);
}

static void clear_tombstone(struct local_session *s)
{
    if (!s || !s->tombstone)
        return;
    lease_remove(s);
    s->tombstone = false;
}

static void begin_close(struct local_session *s, const char *event, const char *error)
{
    if (!current(s)) {
        finalize(s, event, error);
        return;
    }
    if (s->closing) {
        if (error && !s->failed) {
            s->failed = true;
            snprintf(s->close_error, sizeof s->close_error, "%s", error);
        }
        return;
    }
    s->closing = true;
    s->failed = strcmp(event, "failed") == 0;
    snprintf(s->close_error, sizeof s->close_error, "%s", error ? error : "");
    s->deadline = now_ms() + CLOSE_MS;
    s->close_sent = true;
    if (!send_simple(s, "close"))
        finalize(s, "failed", error ? error : "call_service_disconnected");
}

static void retire(struct local_session *s, const char *event, const char *error)
{
    if (current(s))
        begin_close(s, event, error);
    else
        finalize(s, event, error);
}

static void close_step(struct local_session *s, int64_t now)
{
    if (!s || !s->active || !s->closing)
        return;
    if (!current(s)) {
        finalize(s, "ended", NULL);
        return;
    }
    /* Only the call service settles the native end; never send raw END. */
    if (now >= s->deadline)
        finalize(s, "failed", *s->close_error ? s->close_error : "close_unconfirmed");
}

static bool start_child(struct local_session *s)
{
    int pair[2];
    char program[256];
    if ((size_t)snprintf(program, sizeof program, "%s/c3x2-am-link", s->cfg->script_dir) >=
            sizeof program ||
        socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0, pair))
        return false;
    pid_t parent = getpid();
    pid_t pid = fork();
    if (pid == 0) {
        close(pair[0]);
        setpgid(0, 0);
        signal(SIGTERM, SIG_DFL);
        signal(SIGINT, SIG_DFL);
        if (prctl(PR_SET_PDEATHSIG, SIGTERM) || getppid() != parent ||
            dup2(pair[1], STDIN_FILENO) < 0)
            _exit(126);
        if (pair[1] != STDIN_FILENO)
            close(pair[1]);
        int quiet = open("/dev/null", O_WRONLY);
        if (quiet < 0 || dup2(quiet, STDOUT_FILENO) < 0 || dup2(quiet, STDERR_FILENO) < 0)
            _exit(126);
        if (quiet > STDERR_FILENO)
            close(quiet);
        execl(program, program, (char *)NULL);
        _exit(127);
    }
    close(pair[1]);
    if (pid < 0) {
        close(pair[0]);
        return false;
    }
    setpgid(pid, pid);
    s->pid = pid;
    s->fd = pair[0];
    char packet[1024];
    size_t n = (size_t)snprintf(packet, sizeof packet,
                               "{\"command\":\"init\",\"backend\":\"" BACKEND "\",\"role\":\"%s\",\"owner_id\":\"%s\",\"epoch\":\"%s\","
                               "\"generation\":%llu,\"mode\":\"%s\",\"entrance\":\"%s\","
                               "\"ha_address\":\"%s\",\"station_address\":\"%s\","
                               "\"module_id\":\"%s\",\"call_id\":\"%s\",\"tvcc\":%s,"
                               "\"native_capture_id\":\"%s\",\"what77_request_id\":%u,\"base_dir\":",
                               role(s),
                               s->owner, s->epoch, (unsigned long long)s->leg.generation,
                               s->incoming ? "call" : s->home ? "home" : "view",
                               s->entrance, s->ha_address,
                               s->station_address, s->module, s->call_id,
                               s->tvcc ? "true" : "false",
                               s->incoming ? s->ring.capture.id : "",
                               s->incoming ? s->ring.capture.request_id : 0);
    n = json_quote(packet, n, sizeof packet - 2, s->cfg->base_dir);
    if (!n)
        return false;
    packet[n++] = '}';
    return send_packet(s, packet, n);
}

struct local_session *local_session_new(const struct config *cfg, struct bus *bus,
                                        struct c3x2_call_dispatch *calls)
{
    struct local_session *s = calloc(1, sizeof *s);
    if (s) {
        s->cfg = cfg;
        s->bus = bus;
        s->calls = calls;
        s->fd = -1;
        s->restart_lock = -1;
        /* Restart never resumes an old session. A surviving lease may still
         * protect a published acceptance after its RPC owner has gone. */
        int dir = private_dir(cfg);
        char text[512];
        size_t len;
        if (dir >= 0 && c3x2_private_read(dir, "local-rtc-owner", text, sizeof text, &len) &&
            c3x2_json_text(text, len, "owner_id", s->owner, sizeof s->owner) && c3x2_hex_id(s->owner) &&
            c3x2_json_text(text, len, "epoch", s->epoch, sizeof s->epoch) && c3x2_hex_id(s->epoch) &&
            c3x2_json_u64(text, len, "generation", UINT64_MAX, &s->leg.generation) && s->leg.generation) {
            s->tombstone = true;
            s->failed = true;
        }
        if (dir >= 0)
            close(dir);
        local_session_capture_reset(s);
    }
    return s;
}

int local_session_open(struct local_session *s, const char *call_id,
                        const char *ha_address, const char *station_address,
                        const char *body, size_t len,
                        char *out, size_t cap, const char **error)
{
    char mode[8] = "", entrance[C3X2_UNIT_ADDRESS_MAX + 1], module[129] = "", owner[33], selected[24];
    const char *module_value;
    size_t module_len;
    struct in_addr address;
    *error = "invalid_request";
    if (!s || !json_valid(body, len) ||
        !c3x2_json_text(body, len, "backend", selected, sizeof selected) || strcmp(selected, BACKEND) ||
        !c3x2_json_text(body, len, "entrance", entrance, sizeof entrance) ||
        (json_raw(body, len, "module_id", &module_value, &module_len) &&
         (!c3x2_json_text(body, len, "module_id", module, sizeof module) || !*module ||
          strspn(module, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-") != strlen(module))) ||
        (!call_id && (!c3x2_json_text(body, len, "mode", mode, sizeof mode) ||
                      (strcmp(mode, "view") && strcmp(mode, "home")))) ||
        !ha_address || inet_pton(AF_INET, ha_address, &address) != 1 ||
        !station_address || inet_pton(AF_INET, station_address, &address) != 1)
        return 400;
    bool home = !strcmp(mode, "home");
    /* Only a view the integration starts can be a CCTV camera's. */
    bool tvcc = !call_id && !home && json_true(body, len, "tvcc");
    if ((home ? strcmp(entrance, "0") != 0 : !c3x2_unit_address(entrance)) ||
        (home && !*module))
        return 400;
    if (!(home ? local_session_home_available(s) : local_session_available(s))) {
        *error = "local_rtc_unavailable";
        return 503;
    }
    if (!c3x2_hex_id(bus_epoch(s->bus))) {
        *error = "bus_unavailable";
        return 503;
    }
    if (s->active || s->pid > 0) {
        *error = "session_busy";
        return 409;
    }
    if (call_id) {
        /* Only the unit whose caller frame this ring carried can be answered. */
        if (!bus_unanswered_ring(s->bus, call_id) || !s->calls->caller_seen ||
            strcmp(entrance, s->calls->caller) ||
            s->calls->owner.remote != CALL_HA || s->calls->owner.claimant ||
            !local_session_caller_ready(s, s->calls->owner.generation, entrance)) {
            *error = "no_call";
            return 409;
        }
    } else if (s->calls->owner.active) {
        *error = "session_busy";
        return 409;
    }
    if (!c3x2_random_id(owner)) {
        *error = "worker_failed";
        return 503;
    }
    int lock = restart_lock(s->cfg);
    if (lock < 0) {
        *error = "station_busy";
        return 409;
    }
    uint64_t generation = call_id ? s->calls->owner.generation :
                          c3x2_call_begin_routed(&s->calls->owner, CALL_HA);
    struct call_leg leg;
    if (!generation || !c3x2_call_open(&s->calls->owner, generation, CALL_HA, &leg)) {
        close(lock);
        *error = "session_busy";
        return 409;
    }
    struct am_ring capture = s->ring;
    *s = (struct local_session){.cfg = s->cfg, .bus = s->bus, .calls = s->calls,
                                .leg = leg, .active = true, .incoming = call_id != NULL, .home = home,
                                .tvcc = tvcc,
                                .ring = capture,
                                .restart_lock = lock,
                                .fd = -1, .cursor = bus_last_seq(s->bus),
                                .deadline = now_ms() + NEGOTIATION_MS,
                                .expires = now_ms() + SESSION_MS};
    memcpy(s->owner, owner, sizeof owner);
    snprintf(s->epoch, sizeof s->epoch, "%s", bus_epoch(s->bus));
    snprintf(s->module, sizeof s->module, "%s", module);
    snprintf(s->ha_address, sizeof s->ha_address, "%s", ha_address);
    snprintf(s->station_address, sizeof s->station_address, "%s", station_address);
    snprintf(s->call_id, sizeof s->call_id, "%s", call_id ? call_id : "");
    snprintf(s->entrance, sizeof s->entrance, "%s", entrance);
    if (!lease_write(s) || !start_child(s)) {
        retire(s, "failed", "worker_failed");
        *error = "worker_failed";
        return 503;
    }
    int n = snprintf(out, cap,
                      "{\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%llu,\"cursor\":%llu,\"backend\":\"" BACKEND "\",\"role\":\"%s\",\"ha_address\":\"%s\"}",
                      s->owner, s->epoch, (unsigned long long)generation,
                      (unsigned long long)s->cursor, role(s), s->ha_address);
    if (n < 0 || (size_t)n >= cap) {
        retire(s, "failed", "worker_failed");
        *error = "worker_failed";
        return 503;
    }
    return 200;
}

static bool sdp_text(const char *value)
{
    if (strncmp(value, "v=0\r\n", 5) && strncmp(value, "v=0\n", 4))
        return false;
    for (const unsigned char *p = (const unsigned char *)value; *p; p++)
        if ((*p < 32 && *p != '\r' && *p != '\n' && *p != '\t') || *p > 126)
            return false;
    return true;
}

static bool candidate_text(const char *value, const char *expected)
{
    char foundation[33], transport[8], host[64], type[16];
    unsigned component, priority, port;
    int end = 0;
    struct in_addr address;
    for (const unsigned char *p = (const unsigned char *)value; *p; p++)
        if (*p < 32 || *p > 126)
            return false;
    if (sscanf(value, "candidate:%32s %u %7s %u %63s %u typ %15s%n",
               foundation, &component, transport, &priority, host, &port, type, &end) != 7 ||
        !end || component != 1 || strcasecmp(transport, "udp") || strcmp(type, "host") ||
        !port || port > 65535 || inet_pton(AF_INET, host, &address) != 1 ||
        (expected && strcmp(host, expected)))
        return false;
    return value[end] == '\0' || value[end] == ' ';
}

/* A reading can precede the owner lease on incoming calls. Only return
 * it once both the active owner and the capture match. */
static int picture_luma(struct local_session *s, char *out, size_t cap)
{
    char sample[160], lease[1024], capture[33], expected[33], owner[33];
    size_t n, m;
    long mean;
    int dir = private_dir(s->cfg);
    bool match = dir >= 0 &&
        c3x2_private_read(dir, "picture-luma.json", sample, sizeof sample, &n) &&
        c3x2_private_read(dir, "local-am-owner", lease, sizeof lease, &m) &&
        c3x2_json_text(lease, m, "owner_id", owner, sizeof owner) && identity(s, owner, lease, m) &&
        c3x2_json_text(lease, m, "native_capture_id", expected, sizeof expected) && c3x2_hex_id(expected) &&
        c3x2_json_text(sample, n, "native_capture_id", capture, sizeof capture) && !strcmp(capture, expected) &&
        json_int(sample, n, "luma", &mean) && mean >= 0 && mean <= 1000000;
    if (dir >= 0)
        close(dir);
    int size = match ? snprintf(out, cap, "{\"ok\":true,\"luma\":%ld}", mean) :
                       snprintf(out, cap, "{\"ok\":true,\"luma\":null}");
    return size > 0 && (size_t)size < cap ? 200 : 500;
}

int local_session_command(struct local_session *s, const char *owner,
                           const char *command, const char *body, size_t len,
                           char *out, size_t cap, const char **error)
{
    *error = "invalid_request";
    if (!json_valid(body, len))
        return 400;
    if (!identity(s, owner, body, len)) {
        *error = "no_session";
        return 409;
    }
    if (!s->active && strcmp(command, "close") == 0)
        return 200;
    if (!current(s)) {
        *error = "no_session";
        return 409;
    }
    if (strcmp(command, "close") == 0) {
        if (!s->closing)
            begin_close(s, "ended", NULL);
        return 200;
    }
    if (s->closing) {
        *error = "session_busy";
        return 409;
    }
    if (!strcmp(command, "picture") || !strcmp(command, "luma")) {
        if (!s->ready || s->home || s->tvcc) {
            *error = "media_busy";
            return 409;
        }
        if (!strcmp(command, "luma"))
            return picture_luma(s, out, cap);
        return picture_request(body, len, out, cap, error);
    }
    if (strcmp(command, "offer") == 0) {
        char sdp[LOCAL_SDP_MAX + 1];
        if (s->incoming) {
            *error = "wrong_role";
            return 409;
        }
        if (s->offered) {
            *error = "duplicate_offer";
            return 409;
        }
        if (!c3x2_json_text(body, len, "sdp", sdp, sizeof sdp) || !sdp_text(sdp))
            return 400;
        s->offered = true;
        if (send_value(s, "offer", "sdp", sdp, -1))
            return 200;
    } else if (strcmp(command, "answer") == 0) {
        char sdp[LOCAL_SDP_MAX + 1];
        if (!s->incoming || !s->offered || s->answered) {
            *error = "wrong_role";
            return 409;
        }
        if (!c3x2_json_text(body, len, "sdp", sdp, sizeof sdp) || !sdp_text(sdp))
            return 400;
        if (send_value(s, "answer", "sdp", sdp, -1)) {
            s->answered = true;
            return 200;
        }
    } else if (strcmp(command, "ice") == 0) {
        char candidate[LOCAL_ICE_MAX + 1];
        long mline;
        if (!s->offered || !c3x2_json_text(body, len, "candidate", candidate, sizeof candidate) ||
            !json_int(body, len, "mline", &mline) || mline > 1 ||
            !candidate_text(candidate, s->ha_address))
            return 400;
        if (send_value(s, "ice", "candidate", candidate, (int)mline))
            return 200;
    } else if (strcmp(command, "accept") == 0) {
        if (s->home) {
            *error = "wrong_role";
            return 409;
        }
        if (s->accepting || s->accepted)
            return 200;
        if (!s->answered) {
            *error = "no_session";
            return 409;
        }
        enum accept_result result = c3x2_call_claim(&s->calls->owner, s->leg);
        if (result != CALL_WAIT_MEDIA && result != CALL_DISPATCH) {
            *error = "session_busy";
            return 409;
        }
        s->accepting = true;
        s->deadline = now_ms() + ACCEPT_MS;
        if (send_simple(s, "accept"))
            return 200;
        retire(s, "failed", "call_service_disconnected");
        *error = "call_service_disconnected";
        return 503;
    } else {
        return 404;
    }
    retire(s, "failed", "worker_failed");
    *error = "worker_failed";
    return 503;
}

int local_session_snapshot(const struct local_session *s, const char *owner,
                            char *out, size_t cap, const char **error)
{
    *error = "no_session";
    if (!s || !c3x2_hex_id(owner) || strcmp(owner, s->owner))
        return 409;
    /* A stopped worker keeps its slot until the main loop has reaped it. */
    const char *state = !s->active && s->failed ? "failed" :
                        s->closing || (!s->active && s->pid > 0) ? "closing" :
                        !s->active ? "ended" :
                        s->accepted ? "accepted" : s->accepting ? "accepting" :
                        s->ready ? "ready" : s->offered ? "offered" : "reserved";
    int n = snprintf(out, cap,
                      "{\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%llu,"
                      "\"cursor\":%llu,\"state\":\"%s\",\"backend\":\"" BACKEND "\",\"role\":\"%s\"}",
                      s->owner, s->epoch, (unsigned long long)s->leg.generation,
                      (unsigned long long)bus_last_seq(s->bus), state, role(s));
    return n >= 0 && (size_t)n < cap ? 200 : 503;
}

static void worker_message(struct local_session *s, const char *packet, size_t len)
{
    char event[32];
    if (!current(s) || !json_valid(packet, len) ||
        !c3x2_json_text(packet, len, "event", event, sizeof event)) {
        retire(s, "failed", "worker_protocol");
        return;
    }
    char owner[33];
    if (!c3x2_json_text(packet, len, "owner_id", owner, sizeof owner) ||
        !identity(s, owner, packet, len))
        goto invalid;
    if (s->closing && strcmp(event, "ended") && strcmp(event, "failed"))
        return;
    if (strcmp(event, "opened") == 0) {
        char selected[24], negotiated[12];
        if (s->opened || !c3x2_json_text(packet, len, "backend", selected, sizeof selected) ||
            strcmp(selected, BACKEND) ||
            !c3x2_json_text(packet, len, "role", negotiated, sizeof negotiated) ||
            strcmp(negotiated, role(s)))
            goto invalid;
        s->opened = true;
        return;
    }
    /* Closed right after it was opened: "opened" was passed over above. */
    if (!s->opened && !s->closing && strcmp(event, "failed"))
        goto invalid;
    if (strcmp(event, "offer") == 0) {
        char sdp[LOCAL_SDP_MAX + 1];
        if (!s->incoming || s->offered ||
            !c3x2_json_text(packet, len, "sdp", sdp, sizeof sdp) || !sdp_text(sdp) ||
            !emit_event(s, "offer", "sdp", sdp, -1))
            goto invalid;
        s->offered = true;
    } else if (strcmp(event, "answer") == 0) {
        char sdp[LOCAL_SDP_MAX + 1];
        if (s->incoming || !s->offered || s->answered ||
            !c3x2_json_text(packet, len, "sdp", sdp, sizeof sdp) ||
            !sdp_text(sdp) || !emit_event(s, "answer", "sdp", sdp, -1))
            goto invalid;
        s->answered = true;
    } else if (strcmp(event, "ice") == 0) {
        char candidate[LOCAL_ICE_MAX + 1];
        long mline;
        if ((!s->offered && !s->incoming) ||
            !c3x2_json_text(packet, len, "candidate", candidate, sizeof candidate) ||
            !json_int(packet, len, "mline", &mline) || mline > 1)
            goto invalid;
        /* libnice also reports IPv6, TCP and other-interface candidates.
         * They do not identify this direct LAN route, but are not a failure
         * of the owned peer. Incoming HA candidates stay strict. */
        if (!candidate_text(candidate, s->station_address))
            return;
        if (!emit_event(s, "ice", "candidate", candidate, (int)mline))
            goto invalid;
    } else if (strcmp(event, "ready") == 0) {
        if (!s->answered)
            goto invalid;
        if (s->ready)
            return;
        s->ready = true;
        s->deadline = s->accepting ? now_ms() + ACCEPT_MS : s->expires;
        enum accept_result result = c3x2_call_media_ready(&s->calls->owner, s->leg);
        if (result == CALL_STALE)
            goto invalid;
        (void)emit_event(s, "ready", NULL, NULL, -1);
    } else if (strcmp(event, "accepted") == 0) {
        if (!s->accepting || !s->answered || s->accepted)
            goto invalid;
        s->accepted = true;
        s->deadline = s->expires;
        (void)emit_event(s, "accepted", NULL, NULL, -1);
    } else if (strcmp(event, "ended") == 0) {
        finalize(s, s->failed ? "failed" : "ended", *s->close_error ? s->close_error : NULL);
        if (s->incoming)
            bus_local_ended(s->bus, s->leg.generation);
    } else if (strcmp(event, "failed") == 0) {
        char error[64];
        if (!c3x2_json_text(packet, len, "error", error, sizeof error) || !*error ||
            strspn(error, "abcdefghijklmnopqrstuvwxyz0123456789_") != strlen(error))
            snprintf(error, sizeof error, "worker_failed");
        retire(s, "failed", error);
    } else {
        goto invalid;
    }
    return;
invalid:
    retire(s, "failed", "worker_protocol");
}

int local_session_fd(const struct local_session *s) { return s ? s->fd : -1; }

void local_session_step(struct local_session *s, int observed_fd, bool readable, int64_t now)
{
    if (!s)
        return;
    bool child_exited = false;
    if (s->pid > 0) {
        pid_t result = waitpid(s->pid, NULL, WNOHANG);
        if (result == s->pid || (result < 0 && errno == ECHILD)) {
            s->pid = 0;
            child_exited = true; /* Drain a queued terminal event before treating EOF as failure. */
        } else if ((!s->active || s->closing) && s->stop_deadline && now >= s->stop_deadline) {
            kill(-s->pid, SIGKILL);
            kill(s->pid, SIGKILL);
            s->stop_deadline = 0;
        }
    }
    if (s->tombstone && s->calls->owner.active &&
        (s->calls->owner.generation != s->leg.generation ||
         strcmp(bus_epoch(s->bus), s->epoch))) {
        /* A fresh physical call generation supersedes the passive owner.
         * The epoch alone (a broker reconnect) never releases microphone
         * suppression; the dispatcher must also have observed a new call. */
        clear_tombstone(s);
    }
    if (!s->active)
        return;
    if (!current(s) || !local_session_available(s)) {
        finalize(s, "failed", "owner_unavailable");
        return;
    }
    if (s->closing && now >= s->deadline) {
        close_step(s, now);
        return;
    }
    if (!s->closing && (now >= s->deadline || now >= s->expires)) {
        retire(s, "failed", "session_expired");
        return;
    }
    if ((child_exited || (readable && observed_fd == s->fd)) && s->fd >= 0) {
        for (unsigned count = 0; count < 16 && s->active; count++) {
            char packet[LOCAL_PACKET_MAX + 1];
            ssize_t len = recv(s->fd, packet, LOCAL_PACKET_MAX, MSG_DONTWAIT | MSG_TRUNC);
            if (len < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
                break;
            if (len < 0 && errno == EINTR)
                continue;
            if (len <= 0 || len > LOCAL_PACKET_MAX) {
                retire(s, "failed", len == 0 ? "worker_disconnected" : "worker_protocol");
                break;
            }
            packet[len] = '\0';
            worker_message(s, packet, (size_t)len);
        }
    }
    if (child_exited && s->active)
        finalize(s, "failed", *s->close_error ? s->close_error : "worker_exited");
    if (s->closing)
        close_step(s, now);
}

bool local_session_preserves_release(const struct local_session *s)
{
    /* While a session is current, a release frame neither clears the ring
     * nor reaches the dispatcher; the session's own end or idle settles it. */
    return current(s);
}

void local_session_observe(struct local_session *s, const char *frame)
{
    if (s && s->tombstone) {
        if (strcmp(frame, C3X2_CALL_IDLE) == 0)
            clear_tombstone(s);
        return; /* Only the idle frame clears a closed session's mark. */
    }
    if (!current(s))
        return;
    if (strcmp(frame, C3X2_CALL_IDLE) == 0 ||
        (strncmp(frame, "*8*1#", 5) == 0 && !c3x2_floor_call(frame) &&
         (s->incoming ? !c3x2_entrance_ring(frame) : c3x2_entrance_ring(frame))) ||
        (s->incoming && strncmp(frame, "*8*9#", 5) == 0 && !c3x2_floor_release(frame) &&
         !unit_frame(s, frame)))
        finalize(s, "ended", NULL);
    /* No bus frame enables talk here: only the confirmation bound to
     * this session does. */
}

/* The panel's talk key (*8*84, *8*85) answers a ringing Home Call. Ending the session
 * on it would end the call the user just answered. */
bool local_session_home_active(const struct local_session *s)
{
    return s && s->active && s->home;
}

void local_session_competing(struct local_session *s)
{
    if (original_am(s))
        s->ring.blocked = true;
    clear_tombstone(s);
    finalize(s, "ended", NULL);
}

void local_session_disconnect(struct local_session *s)
{
    finalize(s, "failed", "broker_disconnected");
    local_session_capture_reset(s);
}

void local_session_shutdown(struct local_session *s)
{
    if (!s)
        return;
    /* The main MQTT loop has already stopped; never enqueue a raw END. */
    finalize(s, "ended", NULL);
    while (s->pid > 0) {
        local_session_step(s, -1, false, now_ms());
        if (s->pid > 0)
            poll(NULL, 0, 20);
    }
}

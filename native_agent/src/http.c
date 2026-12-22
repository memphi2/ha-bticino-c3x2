#include "agent.h"
#include "transport.h"
#include <openssl/err.h>
#include <netinet/tcp.h>
#include "../call/unit_address.h"
#include "../call/recipient.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CLIENTS 16
#define HEAD_MAX 4096
#define BODY_MAX LOCAL_PACKET_MAX
#define IN_MAX (HEAD_MAX + BODY_MAX)
#define OUT_MAX (LOCAL_PACKET_MAX + 2048)
#define CHUNK 16384
#define REQUEST_TIMEOUT_MS 10000
#define STREAM_PING_MS 15000
#define JSON_CAPTURE (512 * 1024)
#define TEXT_CAPTURE (64 * 1024)

enum state { FREE, HANDSHAKE, IDLE, READING, WAITING, JOB, WRITING, STREAMING };
enum rpc_kind {
    RPC_NONE,
    RPC_DND_READ,
    RPC_DND_WRITE,
    RPC_ANSWERING_WRITE,
    RPC_ANSWERING_READ,
    RPC_IDLE,
    RPC_IDLE_SESSION,
    RPC_MODULES,
};
enum mode { M_JSON, M_TEXT, M_OK, M_STREAM };

struct client {
    int fd;
    SSL *tls;
    short want;
    int retry_write;
    enum state state;
    bool keep;
    int64_t deadline;
    size_t in_len;
    size_t out_len;
    char *big; /* owned body sent after the buffered head */
    size_t big_len, big_sent;
    pid_t pid;
    int job_out, job_in;
    enum mode mode;
    enum rpc_kind rpc; /* what a pending station service answer is for */
    long dnd_mode, dnd_hours;
    const char *session_body; /* in in[], kept while an idle check is pending */
    size_t session_len;
    bool head_sent;
    char *program;
    size_t program_len, program_sent;
    char *capture;
    size_t capture_len, capture_cap;
    char in[IN_MAX + 1];
    char out[OUT_MAX];
};

struct slot {
    int client;
    int kind; /* 0 socket, 1 job output, 2 job input */
};

struct http {
    const struct config *cfg;
    struct mqtt *mqtt;
    struct bus *bus;
    struct netcheck *netcheck;
    struct wifi *wifi;
    int listener;
    SSL_CTX *context;
    int64_t started;
    int64_t now;
    struct slot slots[CLIENTS * 3];
    struct client clients[CLIENTS];
};

static void set_nonblocking(int fd)
{
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL, 0) | O_NONBLOCK);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
}

struct http *http_new(const struct config *cfg, struct mqtt *m, const char **error)
{
    struct sockaddr_in addr = {0};
    int one = 1;
    struct http *h = calloc(1, sizeof *h);
    if (!h) {
        *error = "out of memory";
        return NULL;
    }
    h->cfg = cfg;
    h->mqtt = m;
    h->started = now_ms();
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)cfg->listen_port);
    if (inet_pton(AF_INET, cfg->listen_host, &addr.sin_addr) != 1) {
        *error = "listen_host must be an IPv4 address";
        free(h);
        return NULL;
    }
    h->listener = socket(AF_INET, SOCK_STREAM, 0);
    if (h->listener < 0 ||
        setsockopt(h->listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one) < 0 ||
        bind(h->listener, (struct sockaddr *)&addr, sizeof addr) < 0 ||
        listen(h->listener, 8) < 0) {
        *error = "cannot listen on the configured address";
        if (h->listener >= 0)
            close(h->listener);
        free(h);
        return NULL;
    }
    h->context = server_context(cfg);
    if (!h->context) {
        *error = "TLS initialization failed";
        close(h->listener);
        free(h);
        return NULL;
    }
    set_nonblocking(h->listener);
    return h;
}

void http_attach_bus(struct http *h, struct bus *b) { h->bus = b; }
void http_attach_netcheck(struct http *h, struct netcheck *n) { h->netcheck = n; }
void http_attach_wifi(struct http *h, struct wifi *w) { h->wifi = w; }

/* Ends a script with everything it started and frees what the job held. */
static void job_end(struct client *c)
{
    if (c->job_out >= 0)
        close(c->job_out);
    if (c->job_in >= 0)
        close(c->job_in);
    c->job_out = c->job_in = -1;
    if (c->pid > 0) {
        kill(-c->pid, SIGKILL);
        while (waitpid(c->pid, NULL, 0) < 0 && errno == EINTR) {
        }
        c->pid = 0;
    }
    free(c->program);
    c->program = NULL;
}

static void release(struct http *h, struct client *c)
{
    if (c->state == WAITING && h->bus)
        bus_cancel(h->bus, (int)(c - h->clients));
    job_end(c);
    free(c->capture);
    free(c->big);
    c->capture = c->big = NULL;
    SSL_free(c->tls);
    close(c->fd);
    c->state = FREE;
}

static bool append(struct client *c, const char *format, ...)
{
    va_list args;
    int n;
    va_start(args, format);
    n = vsnprintf(c->out + c->out_len, OUT_MAX - c->out_len, format, args);
    va_end(args);
    if (n < 0 || (size_t)n >= OUT_MAX - c->out_len)
        return false;
    c->out_len += (size_t)n;
    return true;
}

static const char *reason(int status)
{
    switch (status) {
    case 200: return "OK";
    case 400: return "Bad Request";
    case 401: return "Unauthorized";
    case 403: return "Forbidden";
    case 404: return "Not Found";
    case 409: return "Conflict";
    case 413: return "Payload Too Large";
    case 500: return "Internal Server Error";
    case 502: return "Bad Gateway";
    case 503: return "Service Unavailable";
    default: return "Gateway Timeout";
    }
}

/* Answers with a JSON body; body is sent from big when the caller hands one over. */
static void respond_big(struct http *h, struct client *c, int status, char *big, size_t len)
{
    c->out_len = 0;
    c->keep = c->keep && status == 200;
    append(c,
           "HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %zu\r\n"
           "Cache-Control: no-store\r\nConnection: %s\r\n\r\n",
           status, reason(status), len, c->keep ? "keep-alive" : "close");
    free(c->big);
    c->big = big;
    c->big_len = len;
    c->big_sent = 0;
    c->state = WRITING;
    c->deadline = h->now + REQUEST_TIMEOUT_MS * 3;
}

static void respond(struct http *h, struct client *c, int status, const char *body)
{
    respond_big(h, c, status, NULL, strlen(body));
    c->big_len = 0;
    append(c, "%s", body);
}

/* True if the state file holds exactly this line. */
static bool has_line(const struct http *h, const char *file, const char *line)
{
    char path[256], text[2048];
    size_t want = strlen(line);
    ssize_t got;
    int fd;
    if ((size_t)snprintf(path, sizeof path, "%s%s", h->cfg->state_root, file) >= sizeof path)
        return false;
    fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0)
        return false;
    got = read(fd, text, sizeof text - 1);
    close(fd);
    if (got <= 0)
        return false;
    text[got] = '\0';
    for (char *at = text; at; at = strchr(at, '\n'), at = at ? at + 1 : NULL) {
        size_t n = strcspn(at, "\n");
        if (n == want && memcmp(at, line, n) == 0)
            return true;
    }
    return false;
}

/* No playback stream is open on either sound card. */
static bool sound_closed(const struct http *h)
{
    return has_line(h, "/proc/asound/tas/pcm0p/sub0/status", "closed") &&
           has_line(h, "/proc/asound/scs/pcm0p/sub0/status", "closed");
}

static void respond_error(struct http *h, struct client *c, int status, const char *error)
{
    char body[96];
    snprintf(body, sizeof body, "{\"error\":\"%s\"}", error);
    respond(h, c, status, body);
}

/* Copies the value of a header (case-insensitive name); false if absent. */
static bool header(const char *head, const char *name, char *out, size_t cap)
{
    size_t len = strlen(name);
    for (const char *line = strstr(head, "\r\n"); line; line = strstr(line, "\r\n")) {
        const char *end;
        line += 2;
        if (strncasecmp(line, name, len) != 0 || line[len] != ':')
            continue;
        line += len + 1;
        while (*line == ' ' || *line == '\t')
            line++;
        end = strstr(line, "\r\n");
        if (!end || (size_t)(end - line) >= cap)
            return false;
        memcpy(out, line, (size_t)(end - line));
        out[end - line] = '\0';
        return true;
    }
    return false;
}

/* Compares every byte so the timing does not reveal the matching prefix. */
static bool same_secret(const char *secret, const char *given)
{
    size_t want = strlen(secret), got = strlen(given);
    unsigned char diff = 0;
    for (size_t i = 0; i < want; i++)
        diff |= (unsigned char)(secret[i] ^ (i < got ? given[i] : 0));
    return want > 0 && diff == 0 && got == want;
}

static bool authorized(const struct http *h, const char *head)
{
    char value[TOKEN_MAX + 16];
    return header(head, "Authorization", value, sizeof value) &&
           strncmp(value, "Bearer ", 7) == 0 && same_secret(h->cfg->token, value + 7);
}

static bool maintainer(const struct http *h, const char *head)
{
    char value[TOKEN_MAX + 16];
    return header(head, "X-Maintenance-Token", value, sizeof value) &&
           same_secret(h->cfg->maintenance_token, value);
}

static void read_line(const char *path, char *out, size_t cap)
{
    FILE *file = fopen(path, "r");
    out[0] = '\0';
    if (!file)
        return;
    if (fgets(out, (int)cap, file))
        out[strcspn(out, "\r\n")] = '\0';
    fclose(file);
}

static void firmware(const char *path, char *out, size_t cap)
{
    char line[256];
    FILE *file = fopen(path, "r");
    out[0] = '\0';
    if (!file)
        return;
    while (fgets(line, sizeof line, file)) {
        const char *open = strstr(line, "<ver_webserver>");
        const char *close = strstr(line, "</ver_webserver>");
        if (open && close && close > open) {
            size_t len;
            open += 15;
            len = (size_t)(close - open);
            if (len < cap && strspn(open, "0123456789.") == len) {
                memcpy(out, open, len);
                out[len] = '\0';
            }
            break;
        }
    }
    fclose(file);
}

static void state(struct http *h, struct client *c)
{
    char body[512], identity[32], version[32];
    size_t n;
    read_line(h->cfg->identity_file, identity, sizeof identity);
    firmware(h->cfg->model_file, version, sizeof version);
    n = (size_t)snprintf(body, sizeof body,
                         "{\"model\":\"C3X2\",\"agent_version\":\"%s\",\"broker\":%s,"
                         "\"uptime_s\":%lld,\"last_event\":%llu,\"identity\":",
                         C3X2_AGENT_VERSION, mqtt_connected(h->mqtt) ? "true" : "false",
                         (long long)((h->now - h->started) / 1000),
                         (unsigned long long)bus_last_seq(h->bus));
    n = json_quote(body, n, sizeof body - 64, identity);
    n += (size_t)snprintf(body + n, sizeof body - n, ",\"firmware\":");
    n = json_quote(body, n, sizeof body - 2, version);
    body[n++] = '}';
    body[n] = '\0';
    respond(h, c, 200, body);
}

/* ---- scripts ---------------------------------------------------------- */

static void job_start(struct http *h, struct client *c, native_job run, const char *const *names,
                      const char *tail, const char *const *args, enum mode mode,
                      int timeout_ms)
{
    int to_child[2] = {-1, -1}, from_child[2] = {-1, -1};
    size_t cap = mode == M_JSON ? JSON_CAPTURE : TEXT_CAPTURE;
    c->program_len = c->program_sent = 0;
    c->program = run ? NULL : program_load(h->cfg, names, tail, &c->program_len);
    c->capture = mode == M_STREAM ? NULL : malloc(cap);
    if ((!run && (!c->program || pipe(to_child) < 0)) || (mode != M_STREAM && !c->capture) ||
        pipe(from_child) < 0 || (c->pid = fork()) < 0) {
        if (to_child[0] >= 0) {
            close(to_child[0]);
            close(to_child[1]);
        }
        if (from_child[0] >= 0) {
            close(from_child[0]);
            close(from_child[1]);
        }
        c->pid = 0;
        free(c->program);
        free(c->capture);
        c->program = c->capture = NULL;
        respond_error(h, c, 500, "script_unavailable");
        return;
    }
    if (c->pid == 0) {
        static char *const environment[] = {"LC_ALL=C", "PATH=/usr/bin:/bin",
                                            "C3X2_AGENT_VERSION=" C3X2_AGENT_VERSION, NULL};
        char *argv[10];
        int n = 0, null = open("/dev/null", O_RDWR);
        setpgid(0, 0);
        if (null < 0 || dup2(run ? null : to_child[0], 0) < 0 ||
            dup2(from_child[1], 1) < 0 || dup2(null, 2) < 0)
            _exit(127);
        for (int fd = 3; fd < 1024; fd++)
            close(fd);
        if (run)
            _exit(run(h->cfg, args));
        argv[n++] = (char *)h->cfg->shell;
        argv[n++] = "-s";
        argv[n++] = "--";
        for (; args && *args && n < 9; args++)
            argv[n++] = (char *)*args;
        argv[n] = NULL;
        execve(argv[0], argv, environment);
        _exit(127);
    }
    setpgid(c->pid, c->pid);
    close(from_child[1]);
    c->job_in = to_child[1];
    if (!run) {
        close(to_child[0]);
        set_nonblocking(c->job_in);
    }
    c->job_out = from_child[0];
    set_nonblocking(c->job_out);
    c->capture_len = 0;
    c->capture_cap = cap;
    c->mode = mode;
    c->head_sent = false;
    c->out_len = 0;
    c->state = JOB;
    c->deadline = h->now + timeout_ms;
}

static void stream_head(struct client *c)
{
    c->keep = false;
    append(c, "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n"
              "Transfer-Encoding: chunked\r\nCache-Control: no-store\r\n"
              "Connection: close\r\n\r\n");
    c->head_sent = true;
}

static void job_finish(struct http *h, struct client *c)
{
    int status = 0;
    char *capture = c->capture;
    char error[64];
    /* The script closed its output; collect it without the kill in job_end. */
    {
        pid_t pid = c->pid;
        int child = 0;
        c->pid = 0;
        while (waitpid(pid, &child, 0) < 0 && errno == EINTR) {
        }
        kill(-pid, SIGKILL); /* anything it left behind */
        status = WIFEXITED(child) ? WEXITSTATUS(child) : -1;
    }
    job_end(c);
    c->capture = NULL;
    snprintf(error, sizeof error, "{\"error\":\"probe_failed\",\"exit\":%d}", status);
    if (c->mode == M_STREAM) {
        if (status != 0 && c->head_sent) {
            release(h, c); /* the missing last chunk tells the reader */
            return;
        }
        if (status != 0) {
            respond(h, c, 502, error);
            return;
        }
        if (!c->head_sent)
            stream_head(c);
        append(c, "0\r\n\r\n");
        c->state = WRITING;
        c->deadline = h->now + REQUEST_TIMEOUT_MS;
        return;
    }
    if (status != 0) {
        free(capture);
        respond(h, c, 502, error);
    } else if (c->mode == M_OK) {
        free(capture);
        respond(h, c, 200, "{\"ok\":true}");
    } else if (c->mode == M_JSON) {
        if (json_valid(capture, c->capture_len)) {
            respond_big(h, c, 200, capture, c->capture_len);
        } else {
            free(capture);
            respond_error(h, c, 502, "invalid_output");
        }
    } else {
        size_t cap = c->capture_len * 6 + 32, n;
        char *body = malloc(cap);
        capture[c->capture_len] = '\0';
        n = body ? (size_t)snprintf(body, cap, "{\"output\":") : 0;
        n = body && strlen(capture) == c->capture_len ? json_quote(body, n, cap - 2, capture)
                                                      : 0;
        free(capture);
        if (!n) {
            free(body);
            respond_error(h, c, 502, "invalid_output");
            return;
        }
        body[n++] = '}';
        respond_big(h, c, 200, body, n);
    }
}

static void job_readable(struct http *h, struct client *c)
{
    ssize_t got;
    if (c->mode == M_STREAM) {
        char chunk[CHUNK];
        if (OUT_MAX - c->out_len < CHUNK + 256)
            return;
        got = read(c->job_out, chunk, sizeof chunk);
        if (got > 0) {
            if (!c->head_sent)
                stream_head(c);
            append(c, "%zx\r\n", (size_t)got);
            memcpy(c->out + c->out_len, chunk, (size_t)got);
            c->out_len += (size_t)got;
            append(c, "\r\n");
        }
    } else {
        if (c->capture_len + 1 >= c->capture_cap) {
            respond_error(h, c, 502, "output_too_large");
            job_end(c);
            return;
        }
        got = read(c->job_out, c->capture + c->capture_len,
                   c->capture_cap - 1 - c->capture_len);
        if (got > 0)
            c->capture_len += (size_t)got;
    }
    if (got == 0 || (got < 0 && errno != EAGAIN && errno != EINTR))
        job_finish(h, c);
}

static void job_writable(struct client *c)
{
    ssize_t put = write(c->job_in, c->program + c->program_sent,
                        c->program_len - c->program_sent);
    if (put > 0)
        c->program_sent += (size_t)put;
    if (c->program_sent == c->program_len || (put < 0 && errno != EAGAIN && errno != EINTR)) {
        close(c->job_in);
        c->job_in = -1;
    }
}

/* ---- routes ----------------------------------------------------------- */

static bool only(const char *value, const char *allowed, size_t min, size_t max)
{
    size_t len = strlen(value);
    return len >= min && len <= max && strspn(value, allowed) == len;
}

/* The status contract is produced by the bundled probe scripts. The module
 * list is not part of it: Home Assistant reads it from /modules. */
static void status(struct http *h, struct client *c, const char *body, size_t body_len)
{
    static const char *const names[] = {"panel.bash", "status.bash", NULL};
    const char *args[2] = {"", NULL};
    char parts[48] = "";
    if (body_len && !json_valid(body, body_len)) {
        respond_error(h, c, 400, "invalid_request");
        return;
    }
    /* The optional parts, as the probe's argument. */
    if (json_true(body, body_len, "mailbox"))
        strcat(parts, "mailbox,");
    if (json_true(body, body_len, "display"))
        strcat(parts, "display,");
    if (json_true(body, body_len, "video"))
        strcat(parts, "video,");
    if (json_true(body, body_len, "flash_health"))
        strcat(parts, "flash_health,");
    args[0] = parts;
    job_start(h, c, NULL, names, NULL, args, M_JSON, 12000);
}

static void recordings(struct http *h, struct client *c, const char *rest)
{
    static const char *const names[] = {"recordings.bash", NULL};
    const char *args[5] = {NULL};
    char number[12], extension[4], token[65];
    if (!*rest) {
        args[0] = "list";
        job_start(h, c, NULL, names, NULL, args, M_TEXT, 15000);
    } else if (sscanf(rest, "/%10[0-9]-%3[a-z]-%64[0-9a-f]/vide%*1[o]", number, extension,
                      token) == 3 &&
               strlen(token) == 64 &&
               strlen(rest) > 6 && strcmp(rest + strlen(rest) - 6, "/video") == 0 &&
               (strcmp(extension, "avi") == 0 || strcmp(extension, "mkv") == 0) &&
               strlen(rest) == strlen(number) + strlen(extension) + 64 + 9) {
        args[0] = "read";
        args[1] = number;
        args[2] = extension;
        args[3] = token;
        job_start(h, c, NULL, names, NULL, args, M_STREAM, 120000);
    } else {
        respond_error(h, c, 404, "not_found");
    }
}

static bool frame_matches(const char *frame, const char *pattern)
{
    for (; *pattern; pattern++) {
        if (*pattern == 'N' || *pattern == 'A') {
            if (*frame < '0' || *frame > '9')
                return false;
            for (;;) {
                while (*frame >= '0' && *frame <= '9')
                    frame++;
                if (*pattern != 'A' || frame[0] != '#' || frame[1] < '0' || frame[1] > '9')
                    break;
                frame++;
            }
        } else if (*frame++ != *pattern) {
            return false;
        }
    }
    return !*frame;
}

/* What the integration sends in normal use: door, light, volume and intercom
 * frames.
 * Views and calls belong to the call service; anything else is maintenance. */
static bool frame_allowed(const char *frame)
{
    static const char *const patterns[] = {
        "*8*19*A##",     /* lock of an outdoor unit */
        "*8*21*A##",     /* stair light and other actuators */
        "*#8**#N*N##",   /* volume settings */
        "*#8**#101#0#N*1##", /* a video message was read */
        "*8*20*A##",     /* release after *8*19 */
        "*8*22*A##",     /* release after *8*21 */
        "*8*1#6#2#N*N##",  /* intercom call inside the apartment, and to all */
        "*8*1#7#2#N*N##",  /* intercom call to another apartment */
        "*8*1#14#2#N*4##", /* pager */
        "*8*3#6#2*N##",  /* end of an intercom call, by its kind */
        "*8*3#7#2*N##",
        "*8*3#14#2*N##",
        NULL,
    };
    for (int i = 0; patterns[i]; i++)
        if (frame_matches(frame, patterns[i]))
            return true;
    return false;
}

static void maintenance(struct http *h, struct client *c, const char *method,
                        const char *rest, const char *body, size_t body_len)
{
    bool post = strcmp(method, "POST") == 0;
    if (!maintainer(h, c->in)) {
        respond_error(h, c, 403, "maintenance_token_required");
    } else if (strcmp(rest, "/entrance-recipient") == 0) {
        if (post) {
            static const char *const key[] = {"recipient", NULL};
            char recipient[8];
            if (!json_string(body, body_len, key, recipient, sizeof recipient) ||
                (strcmp(recipient, "app") && strcmp(recipient, "ha"))) {
                respond_error(h, c, 400, "invalid_recipient");
                return;
            }
            if (!c3x2_write_recipient(h->cfg->base_dir,
                                      strcmp(recipient, "ha") == 0 ? CALL_HA : CALL_APP)) {
                respond_error(h, c, 500, "storage_failed");
                return;
            }
        }
        enum participant selected = c3x2_read_recipient(h->cfg->base_dir);
        if (selected == CALL_FREE)
            respond_error(h, c, 500, "storage_failed");
        else
            respond(h, c, 200, selected == CALL_HA ?
                    "{\"recipient\":\"ha\"}" : "{\"recipient\":\"app\"}");
    } else if (strcmp(rest, "/internet-check") == 0) {
        if (post) {
            const char *value;
            size_t value_len;
            bool on;
            if (!json_raw(body, body_len, "enabled", &value, &value_len) ||
                !((on = value_len == 4 && !memcmp(value, "true", 4)) ||
                  (value_len == 5 && !memcmp(value, "false", 5)))) {
                respond_error(h, c, 400, "invalid_request");
                return;
            }
            if (!netcheck_set(h->netcheck, on)) {
                respond_error(h, c, 500, "internet_check_failed");
                return;
            }
        }
        respond(h, c, 200, netcheck_enabled(h->netcheck) ? "{\"enabled\":true}" :
                                                          "{\"enabled\":false}");
    } else if (strcmp(rest, "/reboot") == 0) {
        const char *value;
        size_t value_len;
        char program[160];
        pid_t pid;
        if (!post || !json_raw(body, body_len, "confirm", &value, &value_len) ||
            value_len != 8 || memcmp(value, "\"reboot\"", 8) != 0) {
            respond_error(h, c, 400, "invalid_request");
            return;
        }
        if ((size_t)snprintf(program, sizeof program, "%s/sbin/reboot",
                             h->cfg->state_root) >= sizeof program ||
            access(program, X_OK) != 0 || (pid = fork()) < 0) {
            respond_error(h, c, 500, "reboot_failed");
            return;
        }
        if (pid == 0) {
            /* Its own session: it outlives the agent the reboot stops. The
             * pause lets the answer leave first. */
            if (fork() != 0)
                _exit(0);
            setsid();
            for (int fd = 0; fd < 256; fd++)
                close(fd);
            sleep(1);
            sync();
            execl(program, "reboot", (char *)NULL);
            _exit(127);
        }
        while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {
        }
        respond(h, c, 200, "{\"rebooting\":true}");
    } else if (strcmp(rest, "/wifi") == 0) {
        char status[64];
        if (post) {
            const char *value;
            size_t value_len;
            bool on;
            int result;
            if (!json_raw(body, body_len, "power_save", &value, &value_len) ||
                !((on = value_len == 4 && !memcmp(value, "true", 4)) ||
                  (value_len == 5 && !memcmp(value, "false", 5)))) {
                respond_error(h, c, 400, "invalid_power_save");
                return;
            }
            result = wifi_set_power_save(h->wifi, on);
            if (result != WIFI_APPLIED) {
                if (result == WIFI_NOT_SAVED)
                    respond_error(h, c, 500, "storage_failed");
                else
                    respond_error(h, c, 503, "wifi_worker_unavailable");
                return;
            }
        }
        /* The worker writes it; a failed write stays saved and the regular
         * check retries the off setting. */
        if (wifi_status(h->wifi, status, sizeof status))
            respond(h, c, 200, status);
        else
            respond_error(h, c, 500, "wifi_status_failed");
    } else {
        respond_error(h, c, 404, "not_found");
    }
}

static void stream_event(struct client *c, uint64_t seq, const char *kind, const char *data)
{
    bool ok = seq ? append(c, "id: %llu\nevent: %s\ndata: %s\n\n", (unsigned long long)seq,
                           kind, data)
                  : append(c, "event: %s\ndata: %s\n\n", kind, data);
    if (!ok)
        c->out_len = OUT_MAX; /* marks a reader that fell too far behind */
}

static void replay_one(void *ctx, uint64_t seq, const char *kind, const char *data)
{
    struct client *c = ctx;
    if (c->out_len < OUT_MAX)
        stream_event(c, seq, kind, data);
}

static void station_rpc(struct http *h, struct client *c, enum rpc_kind kind,
                        const char *method, const char *tail);

/* Asks the answering machine for its call state, as the bus does: *#8**35##. */
static void check_idle(struct http *h, struct client *c, enum rpc_kind kind)
{
    if (!sound_closed(h)) {
        respond_error(h, c, 409, "station_busy");
        return;
    }
    station_rpc(h, c, kind, "mqttlcm.rawFrame", ",\"rawFrame\":\"*#8**35##\"");
}

static void open_local_session(struct http *h, struct client *c, const char *call_id,
                               const char *body, size_t body_len, bool idle)
{
    char remote[INET_ADDRSTRLEN], local[INET_ADDRSTRLEN], result[384];
    struct sockaddr_in address;
    socklen_t size = sizeof address;
    const char *error = "invalid_request";
    if (getpeername(c->fd, (struct sockaddr *)&address, &size) ||
        address.sin_family != AF_INET ||
        !inet_ntop(AF_INET, &address.sin_addr, remote, sizeof remote)) {
        respond_error(h, c, 400, error);
        return;
    }
    size = sizeof address;
    if (getsockname(c->fd, (struct sockaddr *)&address, &size) ||
        address.sin_family != AF_INET ||
        !inet_ntop(AF_INET, &address.sin_addr, local, sizeof local)) {
        respond_error(h, c, 400, error);
        return;
    }
    if (!call_id && !idle) {
        /* A new view only on an idle station; opened when its state arrives. */
        c->session_body = body;
        c->session_len = body_len;
        check_idle(h, c, RPC_IDLE_SESSION);
        return;
    }
    int status = local_session_open(bus_local_session(h->bus), call_id, remote, local,
                                     body, body_len, result, sizeof result, &error);
    if (status == 200)
        respond(h, c, 200, result);
    else
        respond_error(h, c, status, error);
}

static void station_rpc(struct http *h, struct client *c, enum rpc_kind kind,
                        const char *method, const char *tail)
{
    if (!bus_rpc(h->bus, (int)(c - h->clients), method, tail, h->now)) {
        respond_error(h, c, 503, "bus_unavailable");
        return;
    }
    c->rpc = kind;
    c->state = WAITING;
    c->deadline = h->now + REQUEST_TIMEOUT_MS + 2000;
}

static void dispatch(struct http *h, struct client *c, const char *body, size_t body_len)
{
    static const char *const panel[] = {"panel.bash", NULL};
    char method[8], target[200], value[72], *query, *path;
    const char *args[2] = {NULL, NULL};
    int index = (int)(c - h->clients);
    bool get, post;
    if (sscanf(c->in, "%7s %199s", method, target) != 2 ||
        strncmp(target, "/api/v1/", 8) != 0) {
        respond_error(h, c, 404, "not_found");
        return;
    }
    path = target + 7;
    query = strchr(path, '?');
    if (query)
        *query = '\0';
    get = strcmp(method, "GET") == 0;
    post = strcmp(method, "POST") == 0;
    if (!get && !post) {
        respond_error(h, c, 400, "method_not_allowed");
        return;
    }
    if (get && strcmp(path, "/health") == 0) {
        char out[96];
        snprintf(out, sizeof out, "{\"agent\":\"c3x2\",\"version\":\"%s\",\"broker\":%s}",
                 C3X2_AGENT_VERSION, mqtt_connected(h->mqtt) ? "true" : "false");
        respond(h, c, 200, out);
        return;
    }
    if (!authorized(h, c->in)) {
        respond_error(h, c, 401, "unauthorized");
        return;
    }
    if (post && strcmp(path, "/local-sessions") == 0) {
        open_local_session(h, c, NULL, body, body_len, false);
        return;
    }
    if (strncmp(path, "/local-sessions/", 16) == 0) {
        char *owner = path + 16;
        char *command = strchr(owner, '/');
        const char *error = "not_found";
        int status;
        if (get && !command) {
            /* A reading for the agent's tests; HA follows the events. */
            char result[320];
            status = local_session_snapshot(bus_local_session(h->bus), owner,
                                             result, sizeof result, &error);
            if (status == 200)
                respond(h, c, status, result);
            else
                respond_error(h, c, status, error);
            return;
        }
        if (!post || !command || !command[1] || strchr(command + 1, '/')) {
            respond_error(h, c, 404, error);
            return;
        }
        *command++ = '\0';
        char result[128] = "{\"ok\":true}";
        status = local_session_command(bus_local_session(h->bus), owner, command,
                                        body, body_len, result, sizeof result, &error);
        if (status == 200)
            respond(h, c, 200, result);
        else
            respond_error(h, c, status, error);
        return;
    }
    if (post && strncmp(path, "/calls/", 7) == 0) {
        char *id = path + 7;
        char *suffix = strchr(id, '/');
        if (suffix && strcmp(suffix, "/local-session") == 0) {
            *suffix = '\0';
            open_local_session(h, c, id, body, body_len, false);
            return;
        }
        respond_error(h, c, 404, "not_found");
        return;
    }
    if (post && body_len && !json_valid(body, body_len)) {
        respond_error(h, c, 400, strcmp(path, "/bus/frames") ? "invalid_request" : "invalid_frame");
        return;
    }
    if (get && strcmp(path, "/state") == 0) {
        state(h, c);
    } else if (get && strcmp(path, "/capabilities") == 0) {
        /* Only what HA decides on; the routes themselves need no feature. */
        char out[384];
        snprintf(out, sizeof out,
                 "{\"api\":1,\"local_rtc_configured\":%s,\"local_rtc_backend\":%s,"
                 "\"features\":[\"internet_check_v1\",\"wifi_power_save_v1\"%s%s%s]}",
                 h->cfg->local_am ? "true" : "false",
                 h->cfg->local_am ? "\"original_am\"" : "null",
                 local_session_available(bus_local_session(h->bus)) ? ",\"original_am_rtc_v1\"" : "",
                 local_session_home_available(bus_local_session(h->bus)) ?
                     ",\"original_am_home_call_v1\"" : "",
                 h->cfg->local_am ? ",\"stream_settings_v1\",\"camera_picture_v1\",\"picture_luma_v1\"" : "");
        respond(h, c, 200, out);
    } else if (post && strcmp(path, "/stream-settings") == 0) {
        char out[160];
        if (!stream_settings_parse(body, body_len, out, sizeof out))
            respond_error(h, c, 400, "invalid_stream_settings");
        else if (!stream_settings_write(h->cfg->base_dir, out))
            respond_error(h, c, 500, "storage_failed");
        else {
            stream_settings_read(h->cfg->base_dir, out, sizeof out);
            respond(h, c, 200, out);
        }
    } else if (post && strcmp(path, "/status") == 0) {
        status(h, c, body, body_len);
    } else if (get && strcmp(path, "/events") == 0) {
        uint64_t after = bus_last_seq(h->bus);
        if (header(c->in, "Last-Event-ID", value, sizeof value))
            after = strtoull(value, NULL, 10);
        c->out_len = 0;
        append(c,
               "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
               "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
               "event: ready\ndata: {\"broker\":%s,\"epoch\":\"%s\",\"last\":%llu}\n\n",
               bus_epoch(h->bus)[0] ? "true" : "false", bus_epoch(h->bus),
               (unsigned long long)bus_last_seq(h->bus));
        c->state = STREAMING;
        c->deadline = h->now + STREAM_PING_MS;
        bus_replay(h->bus, after, replay_one, c);
    } else if (post && strcmp(path, "/bus/frames") == 0) {
        static const char *const key[] = {"frame", NULL};
        char frame[FRAME_MAX + 1];
        if (!json_string(body, body_len, key, frame, sizeof frame) || !bus_frame_valid(frame)) {
            respond_error(h, c, 400, "invalid_frame");
        } else if (!frame_allowed(frame) && !maintainer(h, c->in)) {
            respond_error(h, c, 403, "maintenance_token_required");
        } else if (!bus_send(h->bus, index, frame, h->now)) {
            respond_error(h, c, 503, "bus_unavailable");
        } else {
            c->state = WAITING;
            c->deadline = h->now + REQUEST_TIMEOUT_MS + 2000;
        }
    } else if (get && strcmp(path, "/video/idle") == 0) {
        check_idle(h, c, RPC_IDLE);
    } else if (post && strcmp(path, "/panel") == 0) {
        long level;
        if (!json_int(body, body_len, "level", &level) || level < 1 || level > 100) {
            respond_error(h, c, 400, "invalid_request");
            return;
        }
        snprintf(value, sizeof value, "%ld", level);
        args[0] = value;
        job_start(h, c, NULL, panel, "panel_write \"$1\"", args, M_OK, 5000);
    } else if (get && strcmp(path, "/modules") == 0) {
        /* The station's modules. */
        station_rpc(h, c, RPC_MODULES, "vde.getModules", "");
    } else if (get && strcmp(path, "/dnd") == 0) {
        station_rpc(h, c, RPC_DND_READ, "vde.getDnd", "");
    } else if (post && strcmp(path, "/dnd") == 0) {
        long mode, hours;
        if (!json_int(body, body_len, "mode", &mode) || (mode != 0 && mode != 1 && mode != 3) ||
            !json_int(body, body_len, "duration", &hours) || hours < 1 || hours > 12) {
            respond_error(h, c, 400, "invalid_request");
            return;
        }
        c->dnd_mode = mode;
        c->dnd_hours = hours;
        /* The panel's days and end come first: the change keeps them. */
        station_rpc(h, c, RPC_DND_WRITE, "vde.getDnd", "");
    } else if (get && strcmp(path, "/answering") == 0) {
        /* Reads the answering machine's state. */
        station_rpc(h, c, RPC_ANSWERING_READ, "vde.getAswmStatus", ",\"sender\":\"c3x2-agent\"");
    } else if (post && strcmp(path, "/answering") == 0) {
        long enabled;
        if (!json_int(body, body_len, "enabled", &enabled) || (enabled != 0 && enabled != 1)) {
            respond_error(h, c, 400, "invalid_request");
            return;
        }
        /* Switches the answering machine. */
        station_rpc(h, c, RPC_ANSWERING_WRITE, "gateway.setVoiceMail",
                    enabled ? ",\"params\":{\"enabled\":true},\"sender\":\"c3x2-agent\""
                            : ",\"params\":{\"enabled\":false},\"sender\":\"c3x2-agent\"");
    } else if (get && strncmp(path, "/recordings", 11) == 0) {
        recordings(h, c, path + 11);
    } else if (get && strcmp(path, "/ring-photo") == 0) {
        job_start(h, c, photo_stamp_job, NULL, NULL, NULL, M_TEXT, 5000);
    } else if (post && strcmp(path, "/ring-photo/read") == 0) {
        static const char *const key[] = {"after", NULL};
        if (!json_string(body, body_len, key, value, sizeof value) ||
            !only(value, "0123456789.:absent", 1, 64)) {
            respond_error(h, c, 400, "invalid_request");
            return;
        }
        args[0] = value;
        job_start(h, c, photo_read_job, NULL, NULL, args, M_STREAM, 15000);
    } else if (strncmp(path, "/maintenance", 12) == 0) {
        maintenance(h, c, method, path + 12, body, body_len);
    } else {
        respond_error(h, c, 404, "not_found");
    }
}

/* Retain the TLS connection only. Every new request must authenticate again. */
static void begin_request(struct http *h, struct client *c, bool idle)
{
    free(c->big);
    free(c->capture);
    memset(&c->state, 0, offsetof(struct client, in) - offsetof(struct client, state));
    c->job_in = c->job_out = -1;
    c->state = idle ? IDLE : READING;
    c->deadline = h->now + (idle ? 120000 : REQUEST_TIMEOUT_MS);
    c->want = 0;
    c->retry_write = 0;
}

static void blocked(struct http *h, struct client *c, int result)
{
    int error = SSL_get_error(c->tls, result);
    if (error == SSL_ERROR_WANT_READ)
        c->want = POLLIN;
    else if (error == SSL_ERROR_WANT_WRITE)
        c->want = POLLOUT;
    else
        release(h, c);
}

static void on_readable(struct http *h, struct client *c)
{
    char *end, connection[64];
    size_t head_len, body_len = 0;
    ERR_clear_error();
    if (c->state == HANDSHAKE) {
        int ok = SSL_accept(c->tls);
        if (ok != 1) {
            blocked(h, c, ok);
            return;
        }
        begin_request(h, c, false);
    }
    bool reading = c->state == READING || c->state == IDLE;
    char scratch[1];
    ERR_clear_error();
    int got = SSL_read(c->tls, reading ? c->in + c->in_len : scratch,
                       reading ? IN_MAX - c->in_len : 1);
    if (got <= 0) {
        blocked(h, c, got);
        return;
    }
    c->want = 0;
    if (!reading) {
        release(h, c);
        return;
    }
    if (c->state == IDLE) {
        c->state = READING;
        c->deadline = h->now + REQUEST_TIMEOUT_MS;
    }
    c->in_len += (size_t)got;
    c->in[c->in_len] = '\0';
    end = strstr(c->in, "\r\n\r\n");
    if (!end || (size_t)(end - c->in) > HEAD_MAX) {
        if (strlen(c->in) != c->in_len)
            respond_error(h, c, 400, "bad_request");
        else if (c->in_len >= HEAD_MAX)
            respond_error(h, c, 413, "too_large");
        return;
    }
    head_len = (size_t)(end - c->in) + 4;
    end[2] = '\0'; /* headers are looked up in the head only */
    bool seen_length = false;
    for (char *line = strstr(c->in, "\r\n"); line && line[2];) {
        line += 2;
        char *next = strstr(line, "\r\n");
        char *colon = strchr(line, ':');
        if (!next || !colon || colon >= next || colon == line ||
            strcspn(line, " \t") < (size_t)(colon - line) ||
            !strncasecmp(line, "Transfer-Encoding:", 18)) {
            respond_error(h, c, 400, "bad_request");
            return;
        }
        if (!strncasecmp(line, "Content-Length:", 15)) {
            char *n = colon + 1;
            n += strspn(n, " \t");
            if (seen_length || n == next || n + strspn(n, "0123456789") != next) {
                respond_error(h, c, 400, "bad_request");
                return;
            }
            seen_length = true;
            body_len = strtoul(n, NULL, 10);
            if (body_len > BODY_MAX) {
                respond_error(h, c, 413, "too_large");
                return;
            }
        }
        line = next;
    }
    end[2] = '\r';
    if (c->in_len < head_len + body_len)
        return;
    end[2] = '\0';
    if (c->in_len != head_len + body_len || strlen(c->in) != head_len - 2) {
        respond_error(h, c, 400, "bad_request");
        return;
    }
    char *version = strstr(c->in, " HTTP/1.1\r\n");
    c->keep = version && version + 9 == strstr(c->in, "\r\n") &&
              (!header(c->in, "Connection", connection, sizeof connection) ||
               !strcasecmp(connection, "keep-alive"));
    dispatch(h, c, c->in + head_len, body_len);
}

static void on_writable(struct http *h, struct client *c)
{
    bool head = c->out_len != 0;
    int size = head ? c->out_len : c->big_len - c->big_sent;
    if (!size)
        return;
    ERR_clear_error();
    int put = SSL_write(c->tls, head ? c->out : c->big + c->big_sent,
                        c->retry_write ? c->retry_write : size);
    if (put <= 0) {
        if (!c->retry_write)
            c->retry_write = size;
        blocked(h, c, put);
        return;
    }
    c->retry_write = 0;
    c->want = 0;
    if (head) {
        c->out_len -= (size_t)put;
        memmove(c->out, c->out + put, c->out_len);
    } else {
        c->big_sent += (size_t)put;
    }
    if (c->state != WRITING)
        return;
    c->deadline = h->now + REQUEST_TIMEOUT_MS;
    if (!c->out_len && c->big_sent >= c->big_len) {
        if (c->keep)
            begin_request(h, c, true);
        else {
            SSL_shutdown(c->tls);
            release(h, c);
        }
    }
}

static bool pending_output(const struct client *c)
{
    return (c->out_len && c->out_len < OUT_MAX) || (c->big && c->big_sent < c->big_len);
}

int http_fill_poll(struct http *h, void *pollfds, int cap)
{
    struct pollfd *fds = pollfds;
    int n = 0;
    fds[n].fd = h->listener;
    fds[n].events = POLLIN;
    fds[n++].revents = 0;
    for (int i = 0; i < CLIENTS && n + 3 <= cap; i++) {
        struct client *c = &h->clients[i];
        if (c->state == FREE)
            continue;
        fds[n].fd = c->fd;
        fds[n].events = c->retry_write || c->state == HANDSHAKE || c->want == POLLOUT
                            ? c->want : (short)(POLLIN | (pending_output(c) ? POLLOUT : 0));
        fds[n].revents = 0;
        h->slots[n++ - 1] = (struct slot){i, 0};
        if (c->state != JOB)
            continue;
        if (c->job_out >= 0 && (c->mode != M_STREAM || OUT_MAX - c->out_len >= CHUNK + 256)) {
            fds[n].fd = c->job_out;
            fds[n].events = POLLIN;
            fds[n].revents = 0;
            h->slots[n++ - 1] = (struct slot){i, 1};
        }
        if (c->job_in >= 0) {
            fds[n].fd = c->job_in;
            fds[n].events = POLLOUT;
            fds[n].revents = 0;
            h->slots[n++ - 1] = (struct slot){i, 2};
        }
    }
    return n;
}

void http_step(struct http *h, void *pollfds, int count, int64_t now)
{
    struct pollfd *fds = pollfds;
    h->now = now;
    for (int i = 1; i < count; i++) {
        struct slot slot = h->slots[i - 1];
        struct client *c = &h->clients[slot.client];
        if (c->state == FREE || !fds[i].revents)
            continue;
        if (slot.kind == 1) {
            if (c->state == JOB && c->job_out == fds[i].fd)
                job_readable(h, c);
        } else if (slot.kind == 2) {
            if (c->state == JOB && c->job_in == fds[i].fd)
                job_writable(c);
        } else if (c->fd == fds[i].fd) {
            if (fds[i].revents & (POLLERR | POLLNVAL)) {
                release(h, c);
                continue;
            }
            if (c->retry_write) {
                if (fds[i].revents & POLLHUP)
                    release(h, c);
                else
                    c->want = 0;
            } else if (fds[i].revents & (POLLIN | POLLHUP) || c->want == POLLOUT) {
                on_readable(h, c);
            }
        }
    }
    for (int i = 0; i < CLIENTS; i++) {
        struct client *c = &h->clients[i];
        if (c->state == FREE)
            continue;
        if (c->state == STREAMING) {
            if (c->out_len >= OUT_MAX) {
                release(h, c);
                continue;
            }
            if (now >= c->deadline) {
                append(c, ": ping\n\n");
                c->deadline = now + STREAM_PING_MS;
            }
        } else if (now >= c->deadline) {
            if (c->state == WAITING) {
                respond_error(h, c, 504, "timeout");
            } else if (c->state == JOB && !c->head_sent) {
                job_end(c);
                free(c->capture);
                c->capture = NULL;
                respond_error(h, c, 504, "script_timeout");
            } else {
                release(h, c);
                continue;
            }
        }
        /* Flush once after all socket and job events for this client. */
        if (pending_output(c) && !(c->retry_write && c->want) && c->want != POLLOUT)
            on_writable(h, c);
    }
    if (fds[0].revents & POLLIN) {
        int fd = accept(h->listener, NULL, NULL);
        if (fd >= 0) {
            struct client *slot = NULL;
            for (int i = 0; i < CLIENTS && !slot; i++)
                if (h->clients[i].state == FREE)
                    slot = &h->clients[i];
            if (!slot) {
                close(fd);
            } else {
                set_nonblocking(fd);
                slot->fd = fd;
                slot->tls = SSL_new(h->context);
                if (!slot->tls || !SSL_set_fd(slot->tls, fd)) {
                    SSL_free(slot->tls);
                    close(fd);
                    return;
                }
                int one = 1;
                setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
                begin_request(h, slot, false);
                slot->state = HANDSHAKE;
                slot->want = POLLIN;
                slot->deadline = now + REQUEST_TIMEOUT_MS;
            }
        }
    }
}

void http_bus_reply(void *ctx, int client, bool answered, bool confirmed, const char *reply)
{
    struct http *h = ctx;
    struct client *c = &h->clients[client];
    char body[FRAME_MAX + 64];
    if (c->state != WAITING)
        return;
    if (!answered) {
        respond_error(h, c, 504, "no_reply");
        return;
    }
    snprintf(body, sizeof body, "{\"confirmed\":%s,\"reply\":\"%s\"}",
             confirmed ? "true" : "false", bus_frame_valid(reply) ? reply : "");
    respond(h, c, 200, body);
}

void http_bus_event(void *ctx, uint64_t seq, const char *kind, const char *data)
{
    struct http *h = ctx;
    for (int i = 0; i < CLIENTS; i++)
        if (h->clients[i].state == STREAMING && h->clients[i].out_len < OUT_MAX)
            stream_event(&h->clients[i], seq, kind, data);
}

/* The do-not-disturb setting from the reply. */
static bool dnd_setting(const char *reply, size_t len, long *mode, long *hours,
                        unsigned long long *until, char days[8])
{
    static const char *const days_key[] = {"dnd_days", NULL};
    const char *result, *end;
    size_t result_len, end_len;
    if (!json_raw(reply, len, "result", &result, &result_len) ||
        !json_int(result, result_len, "dnd_mode", mode) || *mode > 3 ||
        !json_int(result, result_len, "dnd_duration", hours) || *hours > 99 ||
        !json_raw(result, result_len, "dnd_end_time_duration", &end, &end_len) ||
        end_len < 1 || end_len > 15 ||
        !json_string(result, result_len, days_key, days, 8) || strlen(days) != 7 ||
        strspn(days, "01") != 7)
        return false;
    *until = 0;
    for (size_t i = 0; i < end_len; i++) {
        if (end[i] < '0' || end[i] > '9')
            return false;
        *until = *until * 10 + (unsigned long long)(end[i] - '0');
    }
    return true;
}

void http_bus_rpc(void *ctx, int client, const char *reply, size_t len)
{
    struct http *h = ctx;
    struct client *c = &h->clients[client];
    char body[160], message[400], days[8];
    long mode, hours;
    unsigned long long until;
    enum rpc_kind kind = c->rpc;
    if (c->state != WAITING || kind == RPC_NONE)
        return;
    c->rpc = RPC_NONE;
    if (kind == RPC_IDLE || kind == RPC_IDLE_SESSION) {
        static const char *const ack[] = {"result", "replyFrame", NULL};
        char frame[16];
        long state = bus_call_state(h->bus);
        if (!reply || !json_string(reply, len, ack, frame, sizeof frame) ||
            strcmp(frame, "*#*1##") != 0 || state < 0)
            respond_error(h, c, 502, "state_unknown");
        else if (state != 0 || !sound_closed(h))
            respond_error(h, c, 409, "station_busy");
        else if (kind == RPC_IDLE)
            respond(h, c, 200, "{\"ok\":true}");
        else
            open_local_session(h, c, NULL, c->session_body, c->session_len, true);
        return;
    }
    if (!reply) {
        respond_error(h, c, 504, "no_reply");
        return;
    }
    if (kind == RPC_ANSWERING_WRITE) {
        if (json_true(reply, len, "result"))
            respond(h, c, 200, "{\"ok\":true}");
        else
            respond_error(h, c, 502, "rejected");
        return;
    }
    if (kind == RPC_MODULES) {
        const char *result;
        size_t result_len;
        char *out;
        if (!json_raw(reply, len, "result", &result, &result_len) || result[0] != '[' ||
            !json_valid(result, result_len) || !(out = malloc(result_len + 16))) {
            respond_error(h, c, 502, "invalid_reply");
            return;
        }
        int n = snprintf(out, result_len + 16, "{\"modules\":%.*s}", (int)result_len, result);
        respond_big(h, c, 200, out, (size_t)n);
        return;
    }
    if (kind == RPC_ANSWERING_READ) {
        const char *result;
        size_t result_len;
        int voicemail = -1, welcome = -1;
        if (json_raw(reply, len, "result", &result, &result_len)) {
            voicemail = json_flag(result, result_len, "voiceMail");
            welcome = json_flag(result, result_len, "welcomeMessage");
        }
        if (voicemail < 0 || welcome < 0) {
            respond_error(h, c, 502, "invalid_reply");
            return;
        }
        snprintf(body, sizeof body, "{\"enabled\":%s,\"greeting\":%s}",
                 voicemail ? "true" : "false", welcome ? "true" : "false");
        respond(h, c, 200, body);
        return;
    }
    if (!dnd_setting(reply, len, &mode, &hours, &until, days)) {
        respond_error(h, c, 502, "invalid_reply");
        return;
    }
    if (kind == RPC_DND_READ) {
        snprintf(body, sizeof body, "{\"mode\":%ld,\"duration\":%ld,\"until\":%llu}", mode,
                 hours, until);
        respond(h, c, 200, body);
        return;
    }
    if (c->dnd_mode == 1) {
        struct timespec now;
        clock_gettime(CLOCK_REALTIME, &now);
        until = (unsigned long long)now.tv_sec * 1000ULL +
                (unsigned long long)now.tv_nsec / 1000000ULL +
                (unsigned long long)c->dnd_hours * 3600000ULL;
    }
    /* Announces the change. */
    snprintf(message, sizeof message,
             "{\"jsonrpc\":\"2.0\",\"method\":\"vde.onDnd\",\"params\":{\"dnd_days\":\"%s\","
             "\"dnd_duration\":%ld,\"dnd_enabled\":true,\"dnd_end_time\":\"\","
             "\"dnd_end_time_duration\":%llu,\"dnd_mode\":%ld,\"dnd_start_time\":\"\"},"
             "\"sender\":\"c3x2-agent\"}",
             days, c->dnd_hours, until, c->dnd_mode);
    if (!bus_publish(h->bus, "MONITOR", message)) {
        respond_error(h, c, 503, "bus_unavailable");
        return;
    }
    snprintf(body, sizeof body, "{\"mode\":%ld,\"duration\":%ld,\"until\":%llu}",
             c->dnd_mode, c->dnd_hours, until);
    respond(h, c, 200, body);
}

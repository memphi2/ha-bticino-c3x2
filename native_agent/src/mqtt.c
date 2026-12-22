#include "agent.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define KEEPALIVE_S 30
#define OUT_MAX (PAYLOAD_MAX + 1024)
#define IN_MAX (PAYLOAD_MAX + 1024)

enum phase { IDLE, CONNECTING, WAIT_CONNACK, READY };

struct mqtt {
    int port;
    int fd;
    enum phase phase;
    mqtt_message_fn on_message;
    mqtt_suback_fn on_suback;
    void *ctx;
    int64_t retry_at;
    int64_t last_sent;
    int64_t last_seen;
    uint16_t next_id;
    unsigned char in[IN_MAX];
    size_t in_len;
    unsigned char out[OUT_MAX];
    size_t out_len;
};

struct mqtt *mqtt_new(int port, mqtt_message_fn on_message, mqtt_suback_fn on_suback,
                      void *ctx)
{
    struct mqtt *m = calloc(1, sizeof *m);
    if (!m)
        return NULL;
    m->port = port;
    m->fd = -1;
    m->on_message = on_message;
    m->on_suback = on_suback;
    m->ctx = ctx;
    m->next_id = 1;
    return m;
}

int mqtt_fd(const struct mqtt *m) { return m->fd; }
bool mqtt_connected(const struct mqtt *m) { return m->phase == READY; }
bool mqtt_wants_write(const struct mqtt *m)
{
    return m->phase == CONNECTING || (m->fd >= 0 && m->out_len > 0);
}

static void drop(struct mqtt *m, int64_t now)
{
    if (m->fd >= 0)
        close(m->fd);
    m->fd = -1;
    m->phase = IDLE;
    m->in_len = m->out_len = 0;
    m->retry_at = now + 2000;
}

static bool queue(struct mqtt *m, unsigned char type, const unsigned char *body, size_t len)
{
    unsigned char head[5];
    size_t n = 0, rest = len;
    head[n++] = type;
    do {
        unsigned char digit = rest % 128;
        rest /= 128;
        head[n++] = (unsigned char)(digit | (rest ? 0x80 : 0));
    } while (rest);
    if (m->fd < 0 || m->out_len + n + len > OUT_MAX)
        return false;
    memcpy(m->out + m->out_len, head, n);
    if (len)
        memcpy(m->out + m->out_len + n, body, len);
    m->out_len += n + len;
    return true;
}

static size_t put_string(unsigned char *at, const char *s, size_t len)
{
    at[0] = (unsigned char)(len >> 8);
    at[1] = (unsigned char)len;
    memcpy(at + 2, s, len);
    return len + 2;
}

static void start(struct mqtt *m, int64_t now)
{
    struct sockaddr_in addr = {0};
    int flags;
    m->fd = socket(AF_INET, SOCK_STREAM, 0);
    if (m->fd < 0) {
        m->retry_at = now + 2000;
        return;
    }
    flags = fcntl(m->fd, F_GETFL, 0);
    fcntl(m->fd, F_SETFL, flags | O_NONBLOCK);
    fcntl(m->fd, F_SETFD, FD_CLOEXEC);
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)m->port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(m->fd, (struct sockaddr *)&addr, sizeof addr) < 0 && errno != EINPROGRESS) {
        drop(m, now);
        return;
    }
    m->phase = CONNECTING;
    m->last_seen = now;
}

static void hello(struct mqtt *m, int64_t now)
{
    unsigned char body[64];
    char id[24];
    size_t n = 0;
    snprintf(id, sizeof id, "c3x2-agent-%ld", (long)getpid());
    n += put_string(body + n, "MQTT", 4);
    body[n++] = 4;    /* protocol level 3.1.1 */
    body[n++] = 0x02; /* clean session */
    body[n++] = 0;
    body[n++] = KEEPALIVE_S;
    n += put_string(body + n, id, strlen(id));
    queue(m, 0x10, body, n);
    m->phase = WAIT_CONNACK;
    m->last_sent = m->last_seen = now;
}

uint16_t mqtt_subscribe(struct mqtt *m, const char *topic)
{
    unsigned char body[300];
    size_t len = strlen(topic), n = 0;
    uint16_t id;
    if (m->phase != READY || len > 256)
        return 0;
    id = m->next_id++;
    if (!m->next_id)
        m->next_id = 1;
    body[n++] = (unsigned char)(id >> 8);
    body[n++] = (unsigned char)id;
    n += put_string(body + n, topic, len);
    body[n++] = 0;
    return queue(m, 0x82, body, n) ? id : 0;
}

void mqtt_unsubscribe(struct mqtt *m, const char *topic)
{
    unsigned char body[300];
    size_t len = strlen(topic), n = 0;
    uint16_t id;
    if (m->phase != READY || len > 256)
        return;
    id = m->next_id++;
    if (!m->next_id)
        m->next_id = 1;
    body[n++] = (unsigned char)(id >> 8);
    body[n++] = (unsigned char)id;
    n += put_string(body + n, topic, len);
    queue(m, 0xa2, body, n);
}

bool mqtt_publish(struct mqtt *m, const char *topic, const char *payload, size_t len)
{
    static unsigned char body[PAYLOAD_MAX + 300];
    size_t topic_len = strlen(topic), n;
    if (m->phase != READY || topic_len > 256 || len > PAYLOAD_MAX)
        return false;
    n = put_string(body, topic, topic_len);
    memcpy(body + n, payload, len);
    return queue(m, 0x30, body, n + len);
}

/* Returns false when the stream is malformed. */
static bool consume(struct mqtt *m)
{
    for (;;) {
        size_t at = 1, len = 0, shift = 0;
        unsigned char type;
        const unsigned char *body;
        if (m->in_len < 2)
            return true;
        for (;;) {
            unsigned char digit;
            if (at >= m->in_len)
                return true;
            digit = m->in[at++];
            len |= (size_t)(digit & 0x7f) << shift;
            if (!(digit & 0x80))
                break;
            shift += 7;
            if (shift > 21)
                return false;
        }
        if (len > IN_MAX - 8)
            return false;
        if (m->in_len < at + len)
            return true;
        type = m->in[0] >> 4;
        body = m->in + at;
        if (type == 2) { /* CONNACK */
            if (len != 2 || body[1] != 0 || m->phase != WAIT_CONNACK)
                return false;
            m->phase = READY;
        } else if (type == 3) { /* PUBLISH */
            size_t topic_len, skip;
            char topic[257];
            if (len < 2)
                return false;
            topic_len = ((size_t)body[0] << 8) | body[1];
            skip = 2 + topic_len + (((m->in[0] >> 1) & 3) ? 2 : 0);
            if (topic_len > 256 || skip > len)
                return false;
            memcpy(topic, body + 2, topic_len);
            topic[topic_len] = '\0';
            /* A retained publication is not a new station event. */
            if (!(m->in[0] & 1) && !memchr(topic, '\0', topic_len) && m->on_message)
                m->on_message(m->ctx, topic, (const char *)body + skip, len - skip);
        } else if (type == 9) { /* SUBACK */
            if (len < 3)
                return false;
            if (m->on_suback && body[2] != 0x80)
                m->on_suback(m->ctx, (uint16_t)((body[0] << 8) | body[1]));
        }
        memmove(m->in, m->in + at + len, m->in_len - at - len);
        m->in_len -= at + len;
    }
}

void mqtt_step(struct mqtt *m, bool readable, bool writable, int64_t now)
{
    if (m->phase == IDLE) {
        if (now >= m->retry_at)
            start(m, now);
        return;
    }
    if (m->phase == CONNECTING) {
        int err = 0;
        socklen_t size = sizeof err;
        if (writable) {
            if (getsockopt(m->fd, SOL_SOCKET, SO_ERROR, &err, &size) < 0 || err)
                drop(m, now);
            else
                hello(m, now);
        } else if (now - m->last_seen > 5000) {
            drop(m, now);
        }
        return;
    }
    if (readable) {
        ssize_t got = read(m->fd, m->in + m->in_len, IN_MAX - m->in_len);
        if (got == 0 || (got < 0 && errno != EAGAIN && errno != EINTR)) {
            drop(m, now);
            return;
        }
        if (got > 0) {
            m->in_len += (size_t)got;
            m->last_seen = now;
            if (!consume(m) || m->in_len == IN_MAX) {
                drop(m, now);
                return;
            }
        }
    }
    if (m->phase == READY && now - m->last_sent > KEEPALIVE_S * 500) {
        queue(m, 0xc0, NULL, 0);
        m->last_sent = now;
    }
    if (now - m->last_seen > KEEPALIVE_S * 2000) {
        drop(m, now);
        return;
    }
    if (m->out_len) {
        ssize_t put = write(m->fd, m->out, m->out_len);
        if (put < 0 && errno != EAGAIN && errno != EINTR) {
            drop(m, now);
            return;
        }
        if (put > 0) {
            memmove(m->out, m->out + put, m->out_len - (size_t)put);
            m->out_len -= (size_t)put;
            m->last_sent = now;
        }
    }
}

#include "agent.h"
#include "private_files.h"
#include "../call/call_dispatch.h"

#include <fcntl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define RING 32
#define EVENT_MAX (LOCAL_PACKET_MAX + 1024)
#define OWN 8
#define REPLY_TIMEOUT_MS 8000
#define CONFIRMED "*#*1##"
#define CALL_STATE "*#8**35*"

struct request {
    bool used;
    bool sent;
    int client;
    uint16_t sub_id;
    int64_t deadline;
    char topic[80];
    char id[40];
    char frame[FRAME_MAX + 1];
};

struct rpc {
    bool used;
    bool sent;
    int client;
    uint16_t sub_id;
    int64_t deadline;
    char method[48];
    char topic[96];
    char payload[512];
    uint64_t ringing; /* the ring's generation when the question was sent, or 0 */
    long call_state; /* scs_state from a *#8**35* frame seen while pending, or -1 */
};

struct event {
    uint64_t seq;
    char kind[12];
    char data[EVENT_MAX];
};

struct bus {
    struct mqtt *mqtt;
    bus_reply_fn on_reply;
    bus_event_fn on_event;
    bus_rpc_fn on_rpc;
    void *ctx;
    bool subscribed;
    int64_t next_panel;
    bool ring_answered;
    char epoch[33];
    uint64_t ring_seq;
    char ring_caller[C3X2_UNIT_ADDRESS_MAX + 1]; /* the ringing unit once its caller frame came */
    char ring_station[C3X2_STATION_MAX + 1]; /* the station address the current ring named */
    /* This station's address as the last entrance ring named it; it stays
     * when the ring ends and is "" until the first ring. */
    char station[C3X2_STATION_MAX + 1];
    uint64_t caller_ready_generation;
    uint64_t seq;
    struct request request; /* The station bridge has one pending raw-frame job. */
    struct rpc rpc; /* One pending request to another station service. */
    char own[OWN][40];
    unsigned own_next;
    struct event ring[RING];
    struct c3x2_call_dispatch calls;
    bool calls_enabled;
    struct local_session *local;
};

static void emit(struct bus *b, const char *kind, const char *data);

static void ring_clear(struct bus *b)
{
    b->ring_seq = 0;
    b->ring_caller[0] = '\0';
    b->ring_station[0] = '\0';
}

/* The station address a frame of this station is compared with: the current
 * ring's, else the last one a ring named. */
static const char *own_station(const struct bus *b)
{
    return b->ring_station[0] ? b->ring_station : b->station;
}

/* <prefix><address>## of this station. Before any ring named the address,
 * any address of the station's shape matches, as the bridge carries this
 * station's frames. */
static bool station_frame(const struct bus *b, const char *frame, const char *prefix)
{
    const char *station = own_station(b);
    if (*station)
        return c3x2_station_frame(frame, prefix, station);
    size_t head = strlen(prefix);
    if (strncmp(frame, prefix, head))
        return false;
    size_t digits = strspn(frame + head, "0123456789");
    return digits && digits <= C3X2_STATION_MAX && !strcmp(frame + head + digits, "##");
}

static const char *recipient_name(enum participant recipient)
{
    return recipient == CALL_HA ? "ha" : recipient == CALL_APP ? "app" : "none";
}

static bool call_begin(void *ctx, uint64_t generation, enum participant recipient)
{
    struct bus *b = ctx;
    b->caller_ready_generation = 0;
    char data[256];
    char call_id[64];
    snprintf(call_id, sizeof call_id, "%s-%llu", b->epoch,
             (unsigned long long)b->ring_seq);
    snprintf(data, sizeof data,
             "{\"generation\":%llu,\"recipient\":\"%s\",\"call_id\":\"%s\","
             "\"station\":\"%s\"}",
             (unsigned long long)generation, recipient_name(recipient), call_id,
             b->ring_station);
    emit(b, "call", data);
    return true;
}

static void call_end(void *ctx, uint64_t generation)
{
    struct bus *b = ctx;
    b->caller_ready_generation = 0;
    char data[96];
    snprintf(data, sizeof data, "{\"generation\":%llu,\"ended\":true}",
             (unsigned long long)generation);
    emit(b, "call", data);
}

static void call_caller(void *ctx, uint64_t generation, const char *entrance)
{
    struct bus *b = ctx;
    if (b->caller_ready_generation == generation ||
        !local_session_caller_ready(b->local, generation, entrance))
        return;
    b->caller_ready_generation = generation;
    char data[160];
    snprintf(data, sizeof data,
             "{\"generation\":%llu,\"entrance\":\"%s\",\"ready\":true}",
             (unsigned long long)generation, entrance);
    emit(b, "call", data);
}

struct bus *bus_new(struct mqtt *m, bus_reply_fn on_reply, bus_event_fn on_event,
                    bus_rpc_fn on_rpc, void *ctx)
{
    struct bus *b = calloc(1, sizeof *b);
    if (!b)
        return NULL;
    b->mqtt = m;
    b->on_reply = on_reply;
    b->on_event = on_event;
    b->on_rpc = on_rpc;
    b->ctx = ctx;
    return b;
}

bool bus_frame_valid(const char *frame)
{
    size_t len = strlen(frame);
    if (len < 4 || len > FRAME_MAX || frame[0] != '*' || frame[len - 1] != '#' ||
        frame[len - 2] != '#')
        return false;
    for (size_t i = 0; i < len; i++)
        if (!(frame[i] == '*' || frame[i] == '#' || (frame[i] >= '0' && frame[i] <= '9')))
            return false;
    return true;
}

static void finish(struct bus *b, struct request *r, bool answered, bool confirmed,
                   const char *reply)
{
    int client = r->client;
    mqtt_unsubscribe(b->mqtt, r->topic);
    r->used = false;
    if (client >= 0)
        b->on_reply(b->ctx, client, answered, confirmed, reply);
}

static void remember(struct bus *b, const char *id)
{
    snprintf(b->own[b->own_next++ % OWN], sizeof b->own[0], "%s", id);
}

static bool is_own(const struct bus *b, const char *id)
{
    for (int i = 0; i < OWN; i++)
        if (id[0] && strcmp(b->own[i], id) == 0)
            return true;
    return false;
}

bool bus_send(struct bus *b, int client, const char *frame, int64_t now)
{
    struct request *r = &b->request;
    if (r->used || !mqtt_connected(b->mqtt) || !bus_frame_valid(frame))
        return false;
    if (!c3x2_random_id(r->id))
        return false;
    snprintf(r->topic, sizeof r->topic, "mqttlcm.rawFrame.%s", r->id);
    r->sub_id = mqtt_subscribe(b->mqtt, r->topic);
    if (!r->sub_id)
        return false;
    r->used = true;
    r->sent = false;
    r->client = client;
    r->deadline = now + REPLY_TIMEOUT_MS;
    memcpy(r->frame, frame, strlen(frame) + 1);
    return true;
}

static void rpc_finish(struct bus *b, const char *reply, size_t len)
{
    struct rpc *r = &b->rpc;
    int client = r->client;
    mqtt_unsubscribe(b->mqtt, r->topic);
    r->used = false;
    if (client >= 0 && b->on_rpc)
        b->on_rpc(b->ctx, client, reply, len);
}

bool bus_rpc(struct bus *b, int client, const char *method, const char *tail, int64_t now)
{
    struct rpc *r = &b->rpc;
    char id[40];
    int n;
    if (r->used || !mqtt_connected(b->mqtt) || strlen(method) >= sizeof r->method ||
        !c3x2_random_id(id))
        return false;
    n = snprintf(r->payload, sizeof r->payload,
                 "{\"id\":\"%s\",\"jsonrpc\":\"2.0\",\"method\":\"%s\"%s}", id, method, tail);
    if (n < 0 || (size_t)n >= sizeof r->payload)
        return false;
    snprintf(r->method, sizeof r->method, "%s", method);
    snprintf(r->topic, sizeof r->topic, "%s.%s", method, id);
    r->sub_id = mqtt_subscribe(b->mqtt, r->topic);
    if (!r->sub_id)
        return false;
    r->used = true;
    r->sent = false;
    r->client = client;
    r->deadline = now + REPLY_TIMEOUT_MS;
    r->call_state = -1;
    return true;
}

long bus_call_state(const struct bus *b) { return b->rpc.call_state; }

bool bus_publish(struct bus *b, const char *topic, const char *payload)
{
    return mqtt_connected(b->mqtt) && mqtt_publish(b->mqtt, topic, payload, strlen(payload));
}

void bus_cancel(struct bus *b, int client)
{
    if (b->rpc.used && b->rpc.client == client) {
        b->rpc.client = -1;
        if (!b->rpc.sent)
            rpc_finish(b, NULL, 0);
    }
    struct request *r = &b->request;
    if (!r->used || r->client != client)
        return;
    r->client = -1;
    if (!r->sent)
        finish(b, r, false, false, "");
    /* Once published, reserve the slot until the reply or its deadline. */
}

/* The generation of a ring that has not ended yet, or 0; a view has none. */
static uint64_t ringing_generation(const struct bus *b)
{
    return b->calls_enabled && b->calls.ring_seen && c3x2_dispatch_active(&b->calls) ?
           c3x2_dispatch_generation(&b->calls) : 0;
}

void bus_on_suback(struct bus *b, uint16_t packet_id)
{
    struct rpc *q = &b->rpc;
    if (q->used && !q->sent && q->sub_id == packet_id) {
        if (mqtt_publish(b->mqtt, q->method, q->payload, strlen(q->payload))) {
            q->sent = true;
            q->ringing = ringing_generation(b);
        }
        else
            rpc_finish(b, NULL, 0);
        return;
    }
    struct request *r = &b->request;
    char payload[FRAME_MAX + 96];
    if (!r->used || r->sent || r->sub_id != packet_id)
        return;
    int len = snprintf(payload, sizeof payload, "{\"id\":\"%s\",\"rawFrame\":\"%s\"}", r->id,
                       r->frame);
    if (mqtt_publish(b->mqtt, "mqttlcm.rawFrame", payload, (size_t)len)) {
        remember(b, r->id);
        r->sent = true;
    } else {
        finish(b, r, false, false, "");
    }
}

/* Keep local call priority independent of the connection to HA. */
static void panel_event(char event)
{
    static const struct sockaddr_un addr = {
        .sun_family = AF_UNIX, .sun_path = "/run/bticino-c3x2-favourite/call.sock"
    };
    if (access(addr.sun_path, F_OK)) return;
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) return;
    (void)sendto(fd, &event, 1, 0, (const struct sockaddr *)&addr, sizeof addr);
    close(fd);
}

void bus_on_disconnect(struct bus *b)
{
    local_session_disconnect(b->local);
    if (b->calls_enabled)
        c3x2_dispatch_disconnect(&b->calls);
    if (b->subscribed)
        b->on_event(b->ctx, 0, "link", "{\"broker\":false}");
    if (b->subscribed) panel_event('X');
    b->subscribed = false;
    memset(b->own, 0, sizeof b->own);
    b->epoch[0] = 0;
    ring_clear(b);
    b->caller_ready_generation = 0;
    b->ring_answered = false;
    if (b->request.used) {
        int client = b->request.client;
        b->request.used = false;
        if (client >= 0)
            b->on_reply(b->ctx, client, false, false, "");
    }
    if (b->rpc.used) {
        int client = b->rpc.client;
        b->rpc.used = false;
        if (client >= 0 && b->on_rpc)
            b->on_rpc(b->ctx, client, NULL, 0);
    }
}

void bus_attach_call_dispatch(struct bus *b, const char *base_dir)
{
    if (!b || !base_dir || !*base_dir)
        return;
    c3x2_dispatch_init(&b->calls, base_dir, call_begin, call_caller, call_end, b);
    b->calls_enabled = true;
}

bool bus_attach_local_session(struct bus *b, const struct config *cfg)
{
    if (!b || !cfg || b->local)
        return false;
    b->local = local_session_new(cfg, b, &b->calls);
    return b->local != NULL;
}

struct local_session *bus_local_session(struct bus *b) { return b ? b->local : NULL; }

void bus_local_event(struct bus *b, const char *data) { emit(b, "local_rtc", data); }

void bus_local_ended(struct bus *b, uint64_t generation)
{
    /* Only the authenticated call adapter can prove native idle plus
     * retirement of its exact peer. Public idle may arrive later or be lost;
     * it must not keep this already ended generation attached to a new ring. */
    if (!b || !generation || !c3x2_call_end(&b->calls.owner, generation))
        return;
    b->calls.ring_seen = false;
    b->calls.caller_seen = false;
    ring_clear(b);
    b->ring_answered = false;
    local_session_capture_reset(b->local);
    call_end(b, generation);
}

void bus_tick(struct bus *b, int64_t now)
{
    if (!mqtt_connected(b->mqtt)) {
        if (b->subscribed)
            bus_on_disconnect(b);
        return;
    }
    if (!b->subscribed) {
        local_session_capture_reset(b->local);
        b->subscribed = c3x2_random_id(b->epoch) &&
                        mqtt_subscribe(b->mqtt, "mqttlcm") &&
                        mqtt_subscribe(b->mqtt, "mqttlcm.rawFrame") &&
                        mqtt_subscribe(b->mqtt, "webrtc.setRemoteSdp") &&
                        mqtt_subscribe(b->mqtt, "webrtc.setRemoteIce") &&
                        mqtt_subscribe(b->mqtt, "lock.setStatus") &&
                        mqtt_subscribe(b->mqtt, "light.setStatus") &&
                        mqtt_subscribe(b->mqtt, "MONITOR");
        if (b->subscribed)
            b->on_event(b->ctx, 0, "link", "{\"broker\":true}");
    }
    if (b->subscribed && now >= b->next_panel) {
        panel_event('K');
        b->next_panel = now + 1000;
    }
    if (b->calls_enabled && c3x2_dispatch_active(&b->calls) &&
        c3x2_dispatch_caller_seen(&b->calls) && b->ring_seq)
        call_caller(b, c3x2_dispatch_generation(&b->calls), c3x2_dispatch_caller(&b->calls));
    if (b->request.used && now >= b->request.deadline)
        finish(b, &b->request, false, false, "");
    if (b->rpc.used && now >= b->rpc.deadline)
        rpc_finish(b, NULL, 0);
}

static void emit(struct bus *b, const char *kind, const char *data)
{
    struct event *e = &b->ring[++b->seq % RING];
    e->seq = b->seq;
    snprintf(e->kind, sizeof e->kind, "%s", kind);
    snprintf(e->data, sizeof e->data, "%s", data);
    b->on_event(b->ctx, e->seq, e->kind, e->data);
}

/* Timestamp only action traffic, before network buffering to HA. Never
 * forward the service payload as received. The module id is resolved by HA. */
static bool action_frame(const char *frame)
{
    return !strncmp(frame, "*8*19*", 6) || !strncmp(frame, "*8*21*", 6);
}

static void service_action(struct bus *b, const char *topic, const char *payload, size_t len)
{
    static const char *const id[] = {"params", "id", NULL};
    static const char *const status[] = {"params", "status", NULL};
    char module[128], value[64], data[1024];
    if (!json_string(payload, len, id, module, sizeof module) || !*module ||
        !strcmp(module, "null") || !json_string(payload, len, status, value, sizeof value) ||
        !*value || (!strcmp(topic, "light.setStatus") && strcmp(value, "on")))
        return;
    size_t n = snprintf(data, sizeof data,
                        "{\"at_ms\":%lld,\"method\":\"%s\",\"module\":",
                        (long long)now_ms(), topic);
    n = json_quote(data, n, sizeof data - 2, module);
    if (n) {
        data[n++] = '}';
        data[n] = '\0';
        emit(b, "service", data);
    }
}

void bus_on_message(struct bus *b, const char *topic, const char *payload, size_t len)
{
    static const char *const sender[] = {"sender", NULL};
    static const char *const method[] = {"method", NULL};
    static const char *const reply[] = {"result", "replyFrame", NULL};
    static const char *const raw[] = {"params", "rawFrame", NULL};
    char text[64], frame[FRAME_MAX + 1], data[EVENT_MAX];

    if (b->rpc.used && b->rpc.sent && strcmp(topic, b->rpc.topic) == 0) {
        rpc_finish(b, payload, len);
        return;
    }
    struct request *r = &b->request;
    if (r->used && r->sent && strcmp(topic, r->topic) == 0) {
        if (json_string(payload, len, sender, text, sizeof text) &&
            strcmp(text, "mqttlcm") == 0 &&
            json_string(payload, len, method, text, sizeof text) &&
            strcmp(text, "mqttlcm.rawFrame") == 0 &&
            json_string(payload, len, reply, frame, sizeof frame))
            finish(b, r, true, strcmp(frame, CONFIRMED) == 0, frame);
        else
            finish(b, r, true, false, "");
        return;
    }
    if (!strcmp(topic, "lock.setStatus") || !strcmp(topic, "light.setStatus")) {
        service_action(b, topic, payload, len);
        return;
    }
    if (strcmp(topic, "mqttlcm") == 0) {
        size_t n;
        if (!json_string(payload, len, sender, text, sizeof text) ||
            strcmp(text, "mqttlcm") != 0 ||
            !json_string(payload, len, method, text, sizeof text) ||
            strcmp(text, "mqttlcm.onRawFrame") != 0 ||
            !json_string(payload, len, raw, frame, sizeof frame) || !bus_frame_valid(frame))
            return;
        /* A call state frame that arrives while our own question for it is
         * open is taken as its answer. An answer to our own
         * question is no change of state: it must not end a session, a ring
         * or a call, here or in Home Assistant. Only a ring that was there
         * before the question and that the answer finds over is reported as
         * ended: its own idle report may be the very frame taken here. */
        if (b->rpc.used && b->rpc.sent && strcmp(b->rpc.method, "mqttlcm.rawFrame") == 0 &&
            strncmp(frame, CALL_STATE, strlen(CALL_STATE)) == 0) {
            char *end;
            long state = strtol(frame + strlen(CALL_STATE), &end, 10);
            if (end != frame + strlen(CALL_STATE) && *end == '*' && state >= 0)
                b->rpc.call_state = state;
            if (strcmp(frame, C3X2_CALL_IDLE) != 0 || !b->rpc.ringing ||
                b->rpc.ringing != ringing_generation(b))
                return;
        }
        bool release = station_frame(b, frame, C3X2_CALL_RELEASE_PREFIX);
        bool preserve_release = release && local_session_preserves_release(b->local);
        local_session_observe(b->local, frame);
        char caller[C3X2_UNIT_ADDRESS_MAX + 1];
        bool named = c3x2_frame_unit(frame, C3X2_ENTRANCE_CALLER_PREFIX, caller);
        if (!strncmp(frame, "*8*1#", 5) ||
            (!strncmp(frame, "*8*9#", 5) && !c3x2_floor_release(frame)))
            panel_event('R');
        if (strncmp(frame, "*8*1#", 5) == 0 && !c3x2_floor_call(frame)) {
            /* Every outdoor unit rings with this one frame; its caller frame names the unit. */
            if (!c3x2_entrance_ring(frame)) {
                ring_clear(b);
                local_session_capture_reset(b->local);
            } else if (!b->ring_seq || !b->calls_enabled || !b->calls.ring_seen ||
                     !c3x2_dispatch_active(&b->calls)) {
                b->ring_seq = b->seq + 1;
                b->ring_caller[0] = '\0';
                (void)c3x2_ring_station(frame, b->ring_station);
                memcpy(b->station, b->ring_station, sizeof b->station);
                b->ring_answered = false;
                local_session_ring(b->local, b->ring_seq, true);
            } else
                local_session_ring(b->local, b->ring_seq, false);
        } else if (strcmp(frame, C3X2_CALL_IDLE) == 0 ||
                   (release && !preserve_release) ||
                   /* A caller that is no outdoor unit, or a second unit in the same ring. */
                   (strncmp(frame, "*8*9#", 5) == 0 && !c3x2_floor_release(frame) &&
                    (!named || (*b->ring_caller && strcmp(caller, b->ring_caller))))) {
            ring_clear(b);
            local_session_capture_reset(b->local);
        } else if (named) {
            if (b->ring_seq)
                memcpy(b->ring_caller, caller, sizeof caller);
        } else if (b->ring_seq && station_frame(b, frame, "*8*2#1#4*")) {
            b->ring_answered = true;
        }
        if (action_frame(frame))
            n = (size_t)snprintf(data, sizeof data, "{\"at_ms\":%lld,\"frame\":",
                                 (long long)now_ms());
        else
            n = (size_t)snprintf(data, sizeof data, "{\"frame\":");
        n = json_quote(data, n, sizeof data - 2, frame);
        if (n) {
            data[n++] = '}';
            data[n] = '\0';
            emit(b, "frame", data);
        }
        if (b->calls_enabled && !preserve_release)
            (void)c3x2_dispatch_frame(&b->calls, frame);
    } else if (strcmp(topic, "MONITOR") == 0) {
        if (json_compact(payload, len, data, sizeof data))
            emit(b, "monitor", data);
    } else if (strcmp(topic, "mqttlcm.rawFrame") == 0) {
        /* A request to the bridge: ours, the panel's or a foreign controller's. */
        static const char *const id_key[] = {"id", NULL};
        static const char *const frame_key[] = {"rawFrame", NULL};
        size_t n;
        if (!json_string(payload, len, frame_key, frame, sizeof frame) ||
            !bus_frame_valid(frame))
            return;
        if (!json_string(payload, len, id_key, text, sizeof text))
            text[0] = '\0';
        bool talk_key = strcmp(frame, "*8*84##") == 0 || strcmp(frame, C3X2_TALK_KEY_UP) == 0;
        if (!is_own(b, text) && (station_frame(b, frame, "*8*2#1#4*") ||
            station_frame(b, frame, "*8*2#5#4*") ||
            (talk_key && !local_session_home_active(b->local)))) {
            ring_clear(b);
            local_session_competing(b->local);
        }
        bool own = is_own(b, text);
        if (action_frame(frame)) {
            static const char *const version[] = {"jsonrpc", NULL};
            bool panel_form = !own && *text &&
                json_string(payload, len, version, text, sizeof text) && !strcmp(text, "2.0") &&
                json_string(payload, len, method, text, sizeof text) && !strcmp(text, topic);
            n = (size_t)snprintf(data, sizeof data,
                "{\"at_ms\":%lld,\"own\":%s,\"panel_form\":%s,\"frame\":",
                (long long)now_ms(), own ? "true" : "false", panel_form ? "true" : "false");
        } else {
            n = (size_t)snprintf(data, sizeof data, "{\"own\":%s,\"frame\":",
                                 own ? "true" : "false");
        }
        n = json_quote(data, n, sizeof data - 2, frame);
        if (n) {
            data[n++] = '}';
            data[n] = '\0';
            emit(b, "request", data);
        }
    } else if (strncmp(topic, "webrtc.setRemote", 16) == 0) {
        /* Signalling by any other controller takes the ring from HA. */
        static const char *const id_key[] = {"id", NULL};
        if (!json_string(payload, len, id_key, text, sizeof text))
            text[0] = '\0';
        if (!is_own(b, text)) {
            ring_clear(b);
            local_session_competing(b->local);
        }
    }
}

bool bus_current_ring(const struct bus *b, const char *id)
{
    char expected[64];
    if (!b->subscribed || !b->ring_seq)
        return false;
    snprintf(expected, sizeof expected, "%s-%llu", b->epoch, (unsigned long long)b->ring_seq);
    return strcmp(expected, id) == 0;
}

bool bus_unanswered_ring(const struct bus *b, const char *id)
{
    return bus_current_ring(b, id) && !b->ring_answered;
}

const char *bus_epoch(const struct bus *b) { return b->subscribed ? b->epoch : ""; }

uint64_t bus_last_seq(const struct bus *b) { return b->seq; }

void bus_replay(const struct bus *b, uint64_t after, bus_event_fn fn, void *ctx)
{
    uint64_t first = b->seq >= RING ? b->seq - RING + 1 : 1;
    if (after + 1 > first)
        first = after + 1;
    for (uint64_t s = first; s <= b->seq; s++) {
        const struct event *e = &b->ring[s % RING];
        if (e->seq == s)
            fn(ctx, e->seq, e->kind, e->data);
    }
}

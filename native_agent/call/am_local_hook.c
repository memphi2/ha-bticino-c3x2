/* Local signalling for the station's call service.
 *
 * Adds a locally authenticated transport for views and calls. It creates
 * no peer and changes no account or authentication setting. The optional
 * free channel is described in am_build.h.
 */
#define _GNU_SOURCE
#include "am_address.h"
#include "am_build.h"
#include "am_local_session.h"
#include "unit_address.h"
#include "../src/agent.h"
#include "../src/private_files.h"
#include "../src/stream_limits.h"

#include <dlfcn.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define AM_PACKET_MAX (C3X2_AM_SDP_MAX * 2u + 4096u)
#define PENDING_MAX 40u
#define GUI_READY_DELAY (5 * G_USEC_PER_SEC)
#define GUI_READY_RETRY (10 * G_USEC_PER_SEC)
/* The loop runs on socket activity and on a wake from the hooks below. While a
 * capture, session or queued work exists it also runs every TICK_US.
 * Idle, IDLE_TICK_US bounds the delay of the GUI ready restore
 * (GUI_READY_DELAY) to at most one more second. */
#define TICK_US (10 * G_TIME_SPAN_MILLISECOND)
#define IDLE_TICK_US G_USEC_PER_SEC
enum { WATCH_AGENT_LISTENER, WATCH_AV_LISTENER, WATCH_AGENT, WATCH_AV, WATCH_COUNT };

typedef int (*json_reply_fn)(void *, void **);
typedef void (*publish_fn)(void *, const char *, void *, int, json_reply_fn, int, void *);
typedef uint32_t (*stack_send_fn)(void *, const char *, void *);
typedef int (*monitor_send_fn)(void *, const char *, uint32_t);
typedef uint32_t (*new_id_fn)(uint32_t);
typedef void *(*mqtt_init_fn)(GMainContext *, const char *, int, void *, const char *, int);
typedef void (*source_callback_fn)(GSource *, GSourceFunc, gpointer, GDestroyNotify);

struct pending_reply {
    char id[80];
    void *request;
    json_reply_fn callback;
    void *userdata;
    gint64 deadline;
    char *json;
    bool sent;
};

struct am_runtime {
    struct c3x2_am_build build;
    struct c3x2_am_local_session session;
    GMainContext *context;
    GSource *source;
    const char *base;
    int directory, agent_listener, av_listener, agent, av;
    pid_t av_pid;
    char instance[33], capture[33];
    bool display_owed, display_claimed;
    enum c3x2_am_kind capture_kind;
    /* The capture's target once confirmed: the outdoor unit, "0" for a Home Call. */
    char capture_entrance[C3X2_UNIT_ADDRESS_MAX + 1];
    uint32_t what77, accept_request, end_request, view_request, home_channel_request;
    bool enabled, av_hello, capture_ack, capture_failed, capture_buffer;
    bool av_home, home_answer_seen, home_rung;
    gint64 home_ring_after, home_ring_latest;
    bool capture_retired, accept_dispatching, idle_observed, ready_written;
    bool owner_bound, stopping, revoked;
    bool target_confirmed;
    bool end_ack, remote_applied, view_dispatching, view_attempted, view_settled;
    char *incoming_message, *home_buffer, *home_incoming;
    guint64 capture_serial;
    gint64 gui_ready_after;
    GQueue *events;
    struct pending_reply pending[PENDING_MAX];
    /* fd watches on source; a slot is unused while its tag is NULL. */
    gpointer watches[WATCH_COUNT];
    int watched[WATCH_COUNT];
    GIOCondition watch_events[WATCH_COUNT];
    bool accept_stalled[2];
    guint64 dispatches;
    /* The agent's lease, read again only after the file changed. */
    struct c3x2_watch lease_watch;
    bool lease_loaded, lease_ok;
    char lease[1024];
    /* The free-channel option at this start: off, free, anchor_mismatch or failed. */
    const char *free_channel;
};

static struct am_runtime runtime = {
    .directory = -1, .agent_listener = -1, .av_listener = -1, .agent = -1, .av = -1
};

/* One receive buffer for both sockets, allocated on first use and kept. */
static char *receive_buffer;

static gboolean tick(gpointer userdata);
static void wake(void);
static void failure(const char *reason);
static void queue_event(const char *event, const char *text, int number);
static bool send_av(const char *command, const char *raw);
static uint32_t send_home_channel(void *top, const char *frame, void *message);
int send_msg_to_mon(void *top, const char *frame, uint32_t id);

static bool write_private(const char *name, const char *text)
{
    char temporary[128];
    snprintf(temporary, sizeof temporary, ".%s-%s", name, runtime.instance);
    int fd = openat(runtime.directory, temporary,
                    O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0)
        return false;
    size_t size = strlen(text);
    bool ok = write(fd, text, size) == (ssize_t)size && !fsync(fd);
    close(fd);
    if (ok)
        ok = !renameat(runtime.directory, temporary, runtime.directory, name) &&
             !fsync(runtime.directory);
    if (!ok)
        unlinkat(runtime.directory, temporary, 0);
    return ok;
}

static bool same_owner(const struct c3x2_am_owner *owner, const char *text)
{
    return c3x2_owner_matches(text, strlen(text), owner->owner_id, owner->epoch,
                              owner->generation);
}

static bool ha_recipient(void)
{
    struct stat info;
    return !fstatat(runtime.directory, "ha-entrance-calls", &info, AT_SYMLINK_NOFOLLOW) &&
           S_ISREG(info.st_mode) && info.st_uid == geteuid() && !info.st_size &&
           (info.st_mode & 0777) == 0600;
}

/* The agent's lease, local-rtc-owner, or NULL. A session checks it on every
 * tick; the file is read again only when it changed. */
static const char *current_lease(void)
{
    bool changed = c3x2_watch_changed(&runtime.lease_watch);
    if (changed || !runtime.lease_loaded) {
        runtime.lease_ok = c3x2_private_read(runtime.directory, "local-rtc-owner", runtime.lease,
                                             sizeof runtime.lease, NULL);
        runtime.lease_loaded = true;
    }
    return runtime.lease_ok ? runtime.lease : NULL;
}

static bool authorize(void *ctx, const struct c3x2_am_request *request)
{
    (void)ctx;
    const char *lease;
    return runtime.enabled && runtime.agent >= 0 && runtime.av_hello && !runtime.revoked &&
           (request->kind == C3X2_AM_HOME ? !strcmp(request->entrance, "0") :
                                           c3x2_unit_address(request->entrance)) &&
           (lease = current_lease()) && same_owner(&request->owner, lease) &&
           /* An incoming call is only ever the unit its own caller frame confirmed. */
           (request->kind != C3X2_AM_INCOMING ||
            (runtime.target_confirmed && !strcmp(request->entrance, runtime.capture_entrance) &&
             ha_recipient()));
}

static bool native_leg_current(void)
{
    if (!*runtime.capture || !runtime.target_confirmed ||
        !c3x2_am_build_owned(&runtime.build))
        return false;
    int kind = c3x2_am_build_kind(&runtime.build);
    if (runtime.capture_kind == C3X2_AM_HOME)
        return kind == 15;
    if (!c3x2_unit_address(runtime.capture_entrance) ||
        !c3x2_am_build_entrance(&runtime.build, runtime.capture_entrance))
        return false;
    return runtime.capture_kind == C3X2_AM_INCOMING ? kind == 1 : kind == 5 || kind == 105;
}

static void cancel_home_start(void)
{
    /* A late channel ACK must not ring after this call is closed. */
    if (runtime.capture_kind != C3X2_AM_HOME || !runtime.home_channel_request ||
        !c3x2_am_build_owned(&runtime.build))
        return;
    GList *pending = NULL;
    memcpy(&pending, runtime.build.state + AM_STATE_PENDING, sizeof pending);
    for (GList *item = pending; item; item = item->next) {
        uint32_t *record = item->data;
        if (record[0] == 13 && record[1] == runtime.home_channel_request) {
            g_free(record);
            pending = g_list_delete_link(pending, item);
            memcpy(runtime.build.state + AM_STATE_PENDING, &pending, sizeof pending);
            break;
        }
    }
}

/* The session owns the call state from its reservation until the
 * controller is seen idle: the RTC is ours, the target is confirmed and
 * nothing replaced the capture. */
static bool display_claimable(void)
{
    return *runtime.capture && runtime.target_confirmed && !runtime.revoked &&
           !runtime.idle_observed && c3x2_am_build_owned(&runtime.build);
}

/* Each session the hook owned owes one release frame when it ends. */
static void claim_display(bool again)
{
    if (!display_claimable() || (runtime.display_claimed && !again))
        return;
    runtime.display_owed = runtime.display_claimed = true;
}

/* Publishes the owed release once the controller is idle. Our own publication
 * passes the monitor send below, which settles the debt: one per session. */
static void release_display_busy(void)
{
    char frame[16];
    if (!runtime.display_owed || !runtime.build.top || !runtime.build.state ||
        c3x2_am_build_scs_state(&runtime.build) != 0)
        return;
    if (!c3x2_am_build_display_free(&runtime.build, frame)) {
        runtime.display_owed = false; /* No release is due. */
        return;
    }
    new_id_fn new_id;
    void *symbol = dlsym(RTLD_NEXT, "new_id");
    memcpy(&new_id, &symbol, sizeof new_id);
    uint32_t *source;
    memcpy(&source, (unsigned char *)runtime.build.top + AM_TOP_MONITOR, sizeof source);
    if (new_id && source)
        /* Sent on the monitor channel with its own source ID. */
        (void)send_msg_to_mon(runtime.build.top, frame, new_id(*source));
    /* One attempt per session, whatever the send returned. */
    runtime.display_owed = false;
}

static bool active_owner(void)
{
    return runtime.owner_bound && !runtime.stopping && !runtime.revoked &&
           runtime.session.phase != C3X2_AM_EMPTY && runtime.session.phase != C3X2_AM_CLOSING &&
           native_leg_current() && authorize(NULL, &runtime.session.request);
}

static bool allow_buffer(void)
{
    if (runtime.stopping || runtime.revoked || !native_leg_current())
        return false;
    if (runtime.session.phase == C3X2_AM_EMPTY)
        return runtime.capture_kind == C3X2_AM_INCOMING && runtime.av_hello && ha_recipient();
    return runtime.session.phase != C3X2_AM_CLOSING && authorize(NULL, &runtime.session.request);
}

static bool pending_incoming(void)
{
    return *runtime.capture && runtime.capture_kind == C3X2_AM_INCOMING &&
           !runtime.target_confirmed && !runtime.owner_bound && !runtime.stopping &&
           !runtime.revoked && runtime.av_hello && ha_recipient() &&
           runtime.session.phase == C3X2_AM_EMPTY;
}

static bool unclaimed_incoming(void)
{
    /* An incoming call that is neither confirmed nor bound: its Buffer is
     * only observed, never joined to a local session. */
    return *runtime.capture && runtime.capture_kind == C3X2_AM_INCOMING &&
           !runtime.target_confirmed && !runtime.owner_bound && !runtime.capture_retired &&
           runtime.session.phase == C3X2_AM_EMPTY &&
           !c3x2_am_build_owned(&runtime.build);
}

static bool packet_send(int fd, const char *text)
{
    if (fd < 0)
        return false;
    size_t size = strlen(text);
    if (!size || size > AM_PACKET_MAX)
        return false;
    ssize_t sent;
    do {
        sent = send(fd, text, size, MSG_DONTWAIT | MSG_NOSIGNAL);
    } while (sent < 0 && errno == EINTR);
    return sent == (ssize_t)size;
}

static char *json_escaped(const char *text)
{
    size_t cap = strlen(text) * 6 + 3;
    char *out = g_malloc(cap);
    size_t size = json_quote(out, 0, cap - 1, text);
    if (!size) {
        g_free(out);
        return NULL;
    }
    out[size] = 0;
    return out;
}

static char *envelope(const char *field, const char *name, const char *extra)
{
    const struct c3x2_am_owner *owner = &runtime.session.request.owner;
    return g_strdup_printf("{\"%s\":\"%s\",\"backend\":\"original_am\",\"instance\":\"%s\","
                           "\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%" PRIu64 ","
                           "\"native_capture_id\":\"%s\"%s}", field, name, runtime.instance,
                           owner->owner_id, owner->epoch, owner->generation, runtime.capture,
                           extra ? extra : "");
}

static bool send_av(const char *command, const char *raw)
{
    char *text = envelope("command", command, raw);
    bool ok = packet_send(runtime.av, text);
    g_free(text);
    return ok;
}

static bool write_capture(void)
{
    char text[384];
    snprintf(text, sizeof text,
             "{\"native_capture_id\":\"%s\",\"instance\":\"%s\",\"pid\":%ld,"
             "\"mode\":\"%s\",\"kind\":\"%s\",\"entrance\":\"%s\","
             "\"target_confirmed\":%s,"
             "\"what77_request_id\":%" PRIu32 "}",
             runtime.capture, runtime.instance, (long)getpid(),
             runtime.capture_kind == C3X2_AM_HOME ? "home" :
             runtime.capture_kind == C3X2_AM_VIEW ? "view" : "call",
             runtime.capture_kind == C3X2_AM_HOME ? "home" :
             runtime.capture_kind == C3X2_AM_VIEW ? "view" : "incoming",
             runtime.target_confirmed ? runtime.capture_entrance : "",
             runtime.target_confirmed ? "true" : "false", runtime.what77);
    return write_private("local-am-capture", text);
}

static bool new_capture(enum c3x2_am_kind kind, const char *entrance)
{
    /* A view names its unit, a Home Call is "0"; an incoming call has no
     * target until its caller frame confirms one. */
    if (*runtime.capture || !runtime.av_hello ||
        (kind == C3X2_AM_INCOMING ? *entrance != 0 :
         kind == C3X2_AM_HOME ? strcmp(entrance, "0") != 0 : !c3x2_unit_address(entrance)) ||
        !c3x2_random_id(runtime.capture))
        return false;
    runtime.capture_kind = kind;
    snprintf(runtime.capture_entrance, sizeof runtime.capture_entrance, "%s", entrance);
    runtime.display_owed = runtime.display_claimed = false;
    runtime.target_confirmed = kind != C3X2_AM_INCOMING;
    runtime.what77 = 0;
    runtime.capture_ack = runtime.capture_failed = runtime.capture_buffer = false;
    runtime.capture_retired = runtime.idle_observed = runtime.revoked = false;
    runtime.owner_bound = false;
    runtime.accept_request = 0;
    runtime.view_request = runtime.end_request = 0;
    runtime.home_channel_request = 0;
    runtime.view_attempted = runtime.view_settled = runtime.end_ack = runtime.remote_applied = false;
    g_clear_pointer(&runtime.incoming_message, g_free);
    g_clear_pointer(&runtime.home_buffer, g_free);
    g_clear_pointer(&runtime.home_incoming, g_free);
    runtime.home_answer_seen = runtime.home_rung = false;
    runtime.home_ring_after = runtime.home_ring_latest = 0;
    ++runtime.capture_serial;
    if (write_capture() && send_av("prepare", NULL))
        return true;
    runtime.capture[0] = 0;
    unlinkat(runtime.directory, "local-am-capture", 0);
    return false;
}

static void confirm_incoming(const char *entrance)
{
    /* Only the caller frame may confirm this pending tag. A tag alone never
     * installs RTC state or grants native call control. */
    if (!pending_incoming() || !runtime.what77 || runtime.capture_failed ||
        runtime.capture_retired || c3x2_am_build_kind(&runtime.build) != 1 ||
        c3x2_am_build_scs_state(&runtime.build) == 0 ||
        !c3x2_am_build_entrance(&runtime.build, entrance))
        return;
    if (!c3x2_unit_address(entrance)) {
        /* A caller that is no outdoor unit belongs to the normal controller.
         * Withdraw only observation; never claim it later or send native
         * End/peer close. */
        runtime.revoked = runtime.stopping = true;
        unlinkat(runtime.directory, "local-am-capture", 0);
        return;
    }
    if (!c3x2_am_build_take_ring(&runtime.build) ||
        !c3x2_am_build_prepare(&runtime.build, entrance, NULL))
        return;
    runtime.target_confirmed = true;
    snprintf(runtime.capture_entrance, sizeof runtime.capture_entrance, "%s", entrance);
    if (!write_capture()) {
        runtime.target_confirmed = false;
        runtime.capture_entrance[0] = 0;
        c3x2_am_build_forget(&runtime.build);
    }
    /* ACK and Buffer were already observed. bind_owner replays them into the
     * local core only: the same Buffer must never be delivered twice. */
}

static bool start_view(void *ctx, const struct c3x2_am_request *request,
                        const char *offer, size_t size)
{
    (void)ctx;
    (void)size;
    if (!c3x2_am_build_idle(&runtime.build) ||
        !new_capture(request->kind, request->entrance))
        return false;
    if (request->kind == C3X2_AM_HOME) {
        if (c3x2_am_build_start_home(&runtime.build, request->module_id, offer))
            return true;
        runtime.capture[0] = 0;
        unlinkat(runtime.directory, "local-am-capture", 0);
        return false;
    }
    bool prepared = c3x2_am_build_prepare(&runtime.build, request->entrance, offer);
    /* A normal view is only sent here; its ACK and Buffer join the session
     * later, in bind_owner. */
    runtime.view_dispatching = prepared;
    bool started = prepared && c3x2_am_build_start_view(&runtime.build, request->entrance,
                                                           request->tvcc);
    runtime.view_dispatching = false;
    /* An attempted send with an unknown result must retain its closing
     * barrier; only a start that sent nothing can roll back immediately. */
    started = runtime.view_attempted || (started && runtime.what77);
    if (!started) {
        c3x2_am_build_forget(&runtime.build);
        runtime.capture[0] = 0;
        unlinkat(runtime.directory, "local-am-capture", 0);
    }
    return started;
}

static bool remote_sdp(void *ctx, const struct c3x2_am_request *request,
                       const char *capture, enum c3x2_am_sdp_type type,
                       const char *sdp, size_t size)
{
    (void)ctx;
    (void)size;
    return request->kind == C3X2_AM_INCOMING && type == C3X2_AM_ANSWER &&
           !strcmp(capture, runtime.capture) && active_owner() &&
           c3x2_am_build_sdp(&runtime.build, sdp, true);
}

static bool remote_ice(void *ctx, const struct c3x2_am_request *request,
                       const char *capture, const char *ice, size_t size, unsigned mline)
{
    (void)ctx;
    (void)request;
    (void)size;
    return !strcmp(capture, runtime.capture) && active_owner() &&
           c3x2_am_build_ice(&runtime.build, ice, mline);
}

static bool accept_native(void *ctx, const struct c3x2_am_request *request,
                          const char *capture)
{
    (void)ctx;
    (void)request;
    if (strcmp(capture, runtime.capture) || !active_owner())
        return false;
    runtime.accept_dispatching = true;
    bool ok = c3x2_am_build_accept(&runtime.build);
    runtime.accept_dispatching = false;
    return ok && runtime.accept_request;
}

static bool end_native(void *ctx, const struct c3x2_am_request *request,
                       const char *capture, enum c3x2_am_end_mode mode)
{
    (void)ctx;
    (void)request;
    if (*capture && strcmp(capture, runtime.capture))
        return false;
    runtime.stopping = true;
    cancel_home_start();
    c3x2_am_build_begin_close(&runtime.build);
    if (mode == C3X2_AM_RELEASE_ONLY || runtime.revoked || !native_leg_current()) {
        /* A competing controller/physical call change owns native cleanup.
         * Never send a global End against whichever call is current now. */
        (void)send_av("close", NULL);
        return true;
    }
    if (!c3x2_am_build_owned(&runtime.build))
        return !*runtime.capture;
    bool ok = c3x2_am_build_end(&runtime.build, mode == C3X2_AM_DECLINE);
    if (mode == C3X2_AM_DECLINE) {
        /* Close only our peer; the close barrier waits for the idle event. */
        (void)send_av("close", NULL);
    }
    return ok;
}

static void emit(void *ctx, const struct c3x2_am_event *event)
{
    (void)ctx;
    static const char *const names[] = {"offer", "answer", "ice", "ready", "accepted", "ended", "failed"};
    char *extra = NULL;
    if (event->text) {
        char *value = json_escaped(event->text);
        const char *key = event->type == C3X2_AM_EVENT_ICE ? "candidate" :
                          event->type == C3X2_AM_EVENT_FAILED ? "error" : "sdp";
        if (event->type == C3X2_AM_EVENT_ICE)
            extra = g_strdup_printf(",\"%s\":%s,\"mline\":%u", key, value, event->mline);
        else
            extra = g_strdup_printf(",\"%s\":%s", key, value);
        g_free(value);
    }
    char *text = envelope("event", names[event->type], extra);
    (void)packet_send(runtime.agent, text);
    g_free(text);
    g_free(extra);
    if (event->type == C3X2_AM_EVENT_ENDED)
        runtime.stopping = true;
}

struct observation { char capture[33], *event, *text; int number; };

static void queue_event(const char *event, const char *text, int number)
{
    if (!runtime.events || g_queue_get_length(runtime.events) >= 128)
        return;
    struct observation *item = g_new0(struct observation, 1);
    snprintf(item->capture, sizeof item->capture, "%s", runtime.capture);
    item->event = g_strdup(event);
    item->text = text ? g_strdup(text) : NULL;
    item->number = number;
    g_queue_push_tail(runtime.events, item);
    wake();
}

static void failure(const char *reason)
{
    if (runtime.session.phase != C3X2_AM_EMPTY) {
        const struct c3x2_am_owner *owner = &runtime.session.request.owner;
        if (runtime.session.bound)
            (void)c3x2_am_local_failed(&runtime.session, owner, runtime.capture, reason);
        else
            (void)c3x2_am_local_revoke(&runtime.session, owner);
    }
}

static void bind_owner(void)
{
    if (runtime.owner_bound || !runtime.target_confirmed || !runtime.what77 || !*runtime.capture ||
        runtime.session.phase == C3X2_AM_EMPTY)
        return;
    char *lease = envelope("record", "owner", NULL);
    bool ok = write_private("local-am-owner", lease);
    g_free(lease);
    if (!ok) {
        failure("owner_lease_failed");
        return;
    }
    const struct c3x2_am_owner *owner = &runtime.session.request.owner;
    int result = c3x2_am_local_bind(&runtime.session, owner, runtime.capture, runtime.what77);
    if (!runtime.session.bound) {
        failure("native_bind_failed");
        return;
    }
    runtime.owner_bound = true;
    bool sent = send_av("bind", NULL);
    if (!sent || (result < 0 && runtime.session.phase != C3X2_AM_CLOSING))
        failure("native_bind_failed");
    if (runtime.stopping || runtime.session.phase == C3X2_AM_CLOSING) {
        /* An earlier close may have preceded the AV bind. Replay the close
         * only to this exact captured peer; do not dispatch another End. */
        (void)send_av("close", NULL);
        if (runtime.capture_retired)
            (void)c3x2_am_local_retired(&runtime.session, owner, runtime.capture);
        return;
    }
    if (runtime.capture_ack)
        (void)c3x2_am_local_native_ack(&runtime.session, owner, runtime.capture, runtime.what77, true);
    if (runtime.capture_failed)
        (void)c3x2_am_local_native_ack(&runtime.session, owner, runtime.capture, runtime.what77, false);
    if (runtime.capture_buffer)
        (void)c3x2_am_local_buffer(&runtime.session, owner, runtime.capture);
}

static bool original_notification(const char *text, size_t size, const char *method);

static void observe_buffer(const char *text, size_t size)
{
    const struct c3x2_am_owner *owner = &runtime.session.request.owner;
    if (runtime.capture_kind == C3X2_AM_HOME && !runtime.capture_ack) {
        /* Hold an early Buffer until the call is acknowledged, so it
         * keeps its order. */
        if (!runtime.home_buffer)
            runtime.home_buffer = g_strndup(text, size);
        return;
    }
    if (runtime.capture_kind == C3X2_AM_HOME && runtime.capture_buffer)
        return;
    runtime.capture_buffer = true;
    if (!original_notification(text, size, "onBufferTrigger")) {
        failure("native_buffer_rejected");
        return;
    }
    if (runtime.owner_bound)
        (void)c3x2_am_local_buffer(&runtime.session, owner, runtime.capture);
}

static void drain_events(void)
{
    struct observation *item;
    while ((item = g_queue_pop_head(runtime.events))) {
        if (!strcmp(item->capture, runtime.capture)) {
            const struct c3x2_am_owner *owner = &runtime.session.request.owner;
            if (!strcmp(item->event, "ack")) {
                runtime.capture_ack = item->number != 0;
                runtime.capture_failed = !item->number;
                if (runtime.owner_bound)
                    (void)c3x2_am_local_native_ack(&runtime.session, owner, runtime.capture,
                                                    runtime.what77, item->number != 0);
                if (runtime.home_buffer && runtime.capture_ack && allow_buffer()) {
                    observe_buffer(runtime.home_buffer, strlen(runtime.home_buffer));
                    g_clear_pointer(&runtime.home_buffer, g_free);
                }
            } else if (!strcmp(item->event, "handoff")) {
                bind_owner();
                (void)c3x2_am_local_handoff(&runtime.session, owner, runtime.capture,
                                           item->text, strlen(item->text));
            } else if (!strcmp(item->event, "accepted")) {
                (void)c3x2_am_local_accepted(&runtime.session, owner, runtime.capture);
            } else if (!strcmp(item->event, "failed")) {
                failure(item->text);
            }
        }
        g_free(item->event);
        g_free(item->text);
        g_free(item);
    }
}

static bool private_peer(int fd, pid_t *pid)
{
    struct ucred credentials;
    socklen_t size = sizeof credentials;
    bool ok = !getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &credentials, &size) &&
              size == sizeof credentials && credentials.uid == geteuid() && credentials.pid > 0;
    if (ok)
        *pid = credentials.pid;
    return ok;
}

static void accept_peer(int listener, int *current, bool av)
{
    int fd = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    /* A listener that stays readable but cannot accept (out of descriptors)
     * is not watched until the next timed retry, never spun on. */
    runtime.accept_stalled[av] = fd < 0 && listener >= 0 && errno != EAGAIN &&
                                 errno != EWOULDBLOCK && errno != EINTR && errno != ECONNABORTED;
    if (fd < 0)
        return;
    pid_t pid;
    if (*current >= 0 || !private_peer(fd, &pid)) {
        close(fd);
        return;
    }
    *current = fd;
    if (av)
        runtime.av_pid = pid;
    else {
        char hello[160];
        snprintf(hello, sizeof hello,
                 "{\"event\":\"hello\",\"backend\":\"original_am\",\"instance\":\"%s\"}", runtime.instance);
        if (!packet_send(fd, hello)) {
            close(fd);
            *current = -1;
        }
    }
}

static bool capture_message(const char *text, size_t size)
{
    char id[33];
    return c3x2_json_text(text, size, "native_capture_id", id, sizeof id) &&
           c3x2_hex_id(id) && !strcmp(id, runtime.capture);
}

static bool original_notification(const char *text, size_t size, const char *method)
{
    const char *raw;
    size_t count;
    char *message;
    if (json_raw(text, size, "message", &raw, &count)) {
        char actual[64], expected[64];
        snprintf(expected, sizeof expected, "webrtc.%s", method);
        if (!c3x2_json_text(raw, count, "method", actual, sizeof actual) || strcmp(actual, expected))
            return false;
        message = g_strndup(raw, count);
    } else
        message = g_strdup_printf("{\"jsonrpc\":\"2.0\",\"method\":\"webrtc.%s\",\"params\":{}}", method);
    bool ok = unclaimed_incoming() && !strcmp(method, "onBufferTrigger") ?
              c3x2_am_build_observe_buffer(&runtime.build, message) :
              c3x2_am_build_notify(&runtime.build, message);
    g_free(message);
    return ok;
}

static void av_reply(const char *text, size_t size)
{
    const char *raw;
    size_t count;
    char id[80];
    if (!json_raw(text, size, "message", &raw, &count) ||
        !c3x2_json_text(raw, count, "id", id, sizeof id))
        return;
    for (unsigned i = 0; i < PENDING_MAX; ++i) {
        struct pending_reply *pending = &runtime.pending[i];
        if (!*pending->id || strcmp(pending->id, id))
            continue;
        char *json = g_strndup(raw, count);
        void *message = NULL;
        if (!runtime.build.parse_json(json, &message) && message)
            pending->callback(pending->userdata, &message);
        g_free(json);
        g_free(pending->json);
        memset(pending, 0, sizeof *pending);
        return;
    }
}

/* A Home Call rings until it is answered on the station (*8*2#15#). The
 * local peer's stream is held here until the answer was sent; tick()
 * releases it. */
#define HOME_ANSWER_FRAME "*8*2#15#"
#define HOME_RING_SETTLE_US (600 * G_TIME_SPAN_MILLISECOND)
#define HOME_RING_LATEST_US (3 * G_TIME_SPAN_SECOND)
#define HOME_CONVERSATION 6

static void note_home_answer(const char *frame)
{
    if (frame && *runtime.capture && runtime.capture_kind == C3X2_AM_HOME &&
        !strncmp(frame, HOME_ANSWER_FRAME, sizeof HOME_ANSWER_FRAME - 1))
        runtime.home_answer_seen = true;
}

static bool home_answered(void)
{
    return runtime.home_answer_seen ||
           c3x2_am_build_scs_state(&runtime.build) == HOME_CONVERSATION;
}

static void deliver_incoming(const char *text, size_t size, const struct c3x2_am_owner *owner)
{
    if (runtime.capture_kind == C3X2_AM_HOME && !home_answered()) {
        if (!runtime.home_incoming)
            runtime.home_incoming = g_strndup(text, size);
        return;
    }
    if (original_notification(text, size, "onIncomingStream"))
        (void)c3x2_am_local_incoming(&runtime.session, owner, runtime.capture);
    else
        failure("native_incoming_rejected");
}

static void av_message(const char *text, size_t size)
{
    char event[32], firmware[16];
    if (!c3x2_json_text(text, size, "event", event, sizeof event))
        return;
    if (!runtime.av_hello) {
        long pid;
        if (strcmp(event, "hello") ||
            !c3x2_json_text(text, size, "firmware", firmware, sizeof firmware) || strcmp(firmware, "1.2.1") ||
            !json_int(text, size, "pid", &pid) || pid != runtime.av_pid)
            return;
        char hello[128];
        snprintf(hello, sizeof hello, "{\"command\":\"hello\",\"instance\":\"%s\"}", runtime.instance);
        runtime.av_hello = packet_send(runtime.av, hello);
        runtime.av_home = runtime.av_hello && json_true(text, size, "home_call");
        return;
    }
    if (!capture_message(text, size))
        return;
    const struct c3x2_am_owner *owner = &runtime.session.request.owner;
    if (!strcmp(event, "buffer")) {
        if (!allow_buffer() && !unclaimed_incoming())
            return;
        /* The core only observes this notification; it sends no offer. */
        observe_buffer(text, size);
    } else if (!strcmp(event, "retired")) {
        runtime.capture_retired = true;
        /* Retirement without our requested close may be a physical or
         * cloud replacement. It cannot authorize a global End. */
        if (!runtime.stopping && runtime.session.phase != C3X2_AM_CLOSING)
            runtime.revoked = true;
        c3x2_am_build_begin_close(&runtime.build);
        if (runtime.owner_bound)
            (void)c3x2_am_local_retired(&runtime.session, owner, runtime.capture);
        else if (runtime.session.phase != C3X2_AM_EMPTY)
            failure("native_media_retired");
        else
            runtime.stopping = true;
    } else if (!strcmp(event, "failed")) {
        char reason[96];
        runtime.revoked = true;
        c3x2_am_build_begin_close(&runtime.build);
        failure(c3x2_json_text(text, size, "error", reason, sizeof reason) &&
                *reason && strspn(reason, "abcdefghijklmnopqrstuvwxyz0123456789_") == strlen(reason) ?
                reason : "native_media_failed");
        if (runtime.session.phase == C3X2_AM_EMPTY)
            runtime.stopping = true;
    } else if (runtime.owner_bound && same_owner(owner, text)) {
        if (!strcmp(event, "reply")) {
            av_reply(text, size);
            return;
        }
        if (!active_owner())
            return;
        if (!strcmp(event, "offer") || !strcmp(event, "answer")) {
            char *sdp = g_malloc(C3X2_AM_SDP_MAX + 1);
            if (c3x2_json_text(text, size, "sdp", sdp, C3X2_AM_SDP_MAX + 1))
                (void)c3x2_am_local_sdp(&runtime.session, owner, runtime.capture,
                                       !strcmp(event, "offer") ? C3X2_AM_OFFER : C3X2_AM_ANSWER,
                                       sdp, strlen(sdp));
            g_free(sdp);
        } else if (!strcmp(event, "ice")) {
            char candidate[C3X2_AM_ICE_MAX + 1];
            long mline;
            if (c3x2_json_text(text, size, "candidate", candidate, sizeof candidate) &&
                json_int(text, size, "mline", &mline) && mline >= 0 && mline <= 7)
                (void)c3x2_am_local_candidate(&runtime.session, owner, runtime.capture,
                                              candidate, strlen(candidate), (unsigned)mline);
        } else if (!strcmp(event, "remote_applied")) {
            char type[8];
            if (c3x2_json_text(text, size, "type", type, sizeof type) &&
                (!strcmp(type, "offer") || !strcmp(type, "answer"))) {
                int result = c3x2_am_local_applied(&runtime.session, owner, runtime.capture,
                    !strcmp(type, "offer") ? C3X2_AM_OFFER : C3X2_AM_ANSWER);
                if (result != C3X2_AM_OK || !active_owner())
                    return;
                runtime.remote_applied = true;
                c3x2_am_build_applied(&runtime.build);
                if (runtime.incoming_message) {
                    deliver_incoming(runtime.incoming_message,
                                     strlen(runtime.incoming_message), owner);
                    g_clear_pointer(&runtime.incoming_message, g_free);
                }
            }
        } else if (!strcmp(event, "connected")) {
            (void)c3x2_am_local_connected(&runtime.session, owner, runtime.capture,
                                          json_true(text, size, "connected"));
        } else if (!strcmp(event, "incoming")) {
            if (runtime.remote_applied) {
                /* From here on the core may carry out a requested acceptance. */
                deliver_incoming(text, size, owner);
            } else if (!runtime.incoming_message)
                runtime.incoming_message = g_strndup(text, size);
        }
    }
}

static void reject_init(const struct c3x2_am_request *request, const char *reason)
{
    const char *lease;
    if (!c3x2_hex_id(request->owner.owner_id) || !c3x2_hex_id(request->owner.epoch) ||
        !request->owner.generation || !(lease = current_lease()) ||
        !same_owner(&request->owner, lease))
        return;
    /* A rejection must name the attempted authenticated owner, not whichever
     * older session is still draining. It grants no claim or native action. */
    char *text = g_strdup_printf("{\"event\":\"failed\",\"backend\":\"original_am\","
        "\"instance\":\"%s\",\"owner_id\":\"%s\",\"epoch\":\"%s\","
        "\"generation\":%" PRIu64 ",\"error\":\"%s\"}", runtime.instance,
        request->owner.owner_id, request->owner.epoch, request->owner.generation, reason);
    (void)packet_send(runtime.agent, text);
    g_free(text);
}

static void agent_message(const char *text, size_t size)
{
    char command[24];
    if (!c3x2_json_text(text, size, "command", command, sizeof command))
        return;
    if (!strcmp(command, "init")) {
        struct c3x2_am_request request = {0};
        char backend[24], mode[16], capture[33] = "";
        uint64_t generation;
        if (!c3x2_json_text(text, size, "owner_id", request.owner.owner_id, sizeof request.owner.owner_id) ||
            !c3x2_json_text(text, size, "epoch", request.owner.epoch, sizeof request.owner.epoch) ||
            !c3x2_json_u64(text, size, "generation", UINT64_MAX, &generation) || !generation)
            return;
        request.owner.generation = generation;
        if (runtime.session.phase != C3X2_AM_EMPTY || runtime.stopping || runtime.revoked) {
            reject_init(&request, "native_session_busy");
            return;
        }
        if (!c3x2_json_text(text, size, "backend", backend, sizeof backend) || strcmp(backend, "original_am") ||
            !c3x2_json_text(text, size, "entrance", request.entrance, sizeof request.entrance) ||
            !c3x2_json_text(text, size, "mode", mode, sizeof mode)) {
            reject_init(&request, "invalid_init");
            return;
        }
        const char *raw;
        size_t count;
        if (json_raw(text, size, "module_id", &raw, &count) &&
            !c3x2_json_text(text, size, "module_id", request.module_id, sizeof request.module_id)) {
            reject_init(&request, "invalid_module_id");
            return;
        }
        if (!strcmp(mode, "view") || !strcmp(mode, "home")) {
            request.kind = !strcmp(mode, "home") ? C3X2_AM_HOME : C3X2_AM_VIEW;
            request.tvcc = request.kind == C3X2_AM_VIEW && json_true(text, size, "tvcc");
            if (*runtime.capture || !c3x2_am_build_idle(&runtime.build) ||
                (request.kind == C3X2_AM_HOME &&
                 (!runtime.av_home || !c3x2_am_build_home_ready(&runtime.build)))) {
                reject_init(&request, "native_session_busy");
                return;
            }
        } else if (!strcmp(mode, "call") || !strcmp(mode, "incoming")) {
            request.kind = C3X2_AM_INCOMING;
            uint64_t native_request;
            if (!c3x2_json_text(text, size, "call_id", request.call_id, sizeof request.call_id) ||
                !c3x2_json_text(text, size, "native_capture_id", capture, sizeof capture) ||
                !c3x2_hex_id(capture) || strcmp(capture, runtime.capture) ||
                !c3x2_json_u64(text, size, "what77_request_id", UINT32_MAX, &native_request) || !native_request ||
                native_request != runtime.what77 || runtime.capture_retired ||
                runtime.capture_kind != C3X2_AM_INCOMING || !runtime.what77 ||
                !runtime.target_confirmed ||
                !c3x2_am_build_owned(&runtime.build) ||
                !c3x2_am_build_entrance(&runtime.build, request.entrance) ||
                c3x2_am_build_kind(&runtime.build) != 1) {
                reject_init(&request, "native_capture_mismatch");
                return;
            }
        } else {
            reject_init(&request, "invalid_mode");
            return;
        }
        if (c3x2_am_local_open(&runtime.session, &request) < 0) {
            reject_init(&request, "local_claim_rejected");
            return;
        }
        char *extra = g_strdup_printf(",\"role\":\"%s\"", request.kind == C3X2_AM_INCOMING ? "answerer" : "offerer");
        char *opened = envelope("event", "opened", extra);
        (void)packet_send(runtime.agent, opened);
        g_free(extra);
        g_free(opened);
        bind_owner();
        return;
    }
    const struct c3x2_am_owner *owner = &runtime.session.request.owner;
    if (runtime.session.phase == C3X2_AM_EMPTY || !same_owner(owner, text))
        return;
    int result = C3X2_AM_INVALID;
    if (!strcmp(command, "offer") || !strcmp(command, "answer")) {
        char *sdp = g_malloc(C3X2_AM_SDP_MAX + 1);
        if (c3x2_json_text(text, size, "sdp", sdp, C3X2_AM_SDP_MAX + 1))
            result = !strcmp(command, "offer") ?
                c3x2_am_local_offer(&runtime.session, owner, sdp, strlen(sdp)) :
                c3x2_am_local_answer(&runtime.session, owner, sdp, strlen(sdp));
        g_free(sdp);
    } else if (!strcmp(command, "ice")) {
        char ice[C3X2_AM_ICE_MAX + 1];
        long mline;
        if (c3x2_json_text(text, size, "candidate", ice, sizeof ice) &&
            json_int(text, size, "mline", &mline) && mline >= 0 && mline < 8)
            result = c3x2_am_local_ice(&runtime.session, owner, ice, strlen(ice), (unsigned)mline);
    } else if (!strcmp(command, "accept"))
        result = c3x2_am_local_accept(&runtime.session, owner);
    else if (!strcmp(command, "close"))
        result = c3x2_am_local_close(&runtime.session, owner);
    if (result < 0)
        failure("local_command_rejected");
}

static void disconnected(bool av)
{
    if (av) {
        close(runtime.av);
        runtime.av = -1;
        runtime.av_hello = runtime.ready_written = false;
        unlinkat(runtime.directory, "local-am-ready", 0);
        failure("media_service_disconnected");
        /* Its own retirement report can no longer come. */
        c3x2_am_local_media_lost(&runtime.session);
        if (runtime.session.phase == C3X2_AM_EMPTY && *runtime.capture) {
            runtime.revoked = runtime.stopping = true;
            c3x2_am_build_begin_close(&runtime.build);
        }
    } else {
        if (runtime.session.phase != C3X2_AM_EMPTY) {
            int result = c3x2_am_local_close(&runtime.session, &runtime.session.request.owner);
            if (result < 0)
                (void)c3x2_am_local_revoke(&runtime.session, &runtime.session.request.owner);
        }
        close(runtime.agent);
        runtime.agent = -1;
    }
}

static void receive(bool av)
{
    int fd = av ? runtime.av : runtime.agent;
    if (fd < 0)
        return;
    if (!receive_buffer)
        receive_buffer = g_malloc(AM_PACKET_MAX + 1);
    char *text = receive_buffer;
    for (unsigned i = 0; i < 32; ++i) {
        ssize_t size = recv(fd, text, AM_PACKET_MAX, MSG_DONTWAIT | MSG_TRUNC);
        if (size < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
            break;
        if (size <= 0 || (size_t)size > AM_PACKET_MAX) {
            disconnected(av);
            break;
        }
        text[size] = 0;
        if (!json_valid(text, (size_t)size)) {
            disconnected(av);
            break;
        }
        if (av)
            av_message(text, (size_t)size);
        else
            agent_message(text, (size_t)size);
    }
}

static void clear_capture(void)
{
    /* Retire our own requests only. */
    GList *pending = NULL;
    if (runtime.build.state)
        memcpy(&pending, runtime.build.state + 0x6e0, sizeof pending);
    for (unsigned i = 0; i < PENDING_MAX; ++i) {
        struct pending_reply *reply = &runtime.pending[i];
        if (reply->request && g_list_find(pending, reply->request)) {
            pending = g_list_remove(pending, reply->request);
            runtime.build.free_json(&reply->request);
        }
        g_free(reply->json);
        memset(reply, 0, sizeof *reply);
    }
    if (runtime.build.state)
        memcpy(runtime.build.state + 0x6e0, &pending, sizeof pending);
    /* No end path leaves the panel's busy dialog behind. */
    release_display_busy();
    c3x2_am_build_forget(&runtime.build);
    runtime.capture[0] = 0;
    runtime.capture_entrance[0] = 0;
    runtime.display_owed = runtime.display_claimed = false;
    runtime.what77 = runtime.accept_request = 0;
    runtime.owner_bound = runtime.stopping = runtime.revoked = false;
    runtime.target_confirmed = false;
    runtime.end_request = runtime.view_request = 0;
    runtime.home_channel_request = 0;
    runtime.end_ack = runtime.remote_applied = runtime.view_settled = false;
    runtime.view_attempted = runtime.view_dispatching = false;
    g_clear_pointer(&runtime.incoming_message, g_free);
    g_clear_pointer(&runtime.home_buffer, g_free);
    g_clear_pointer(&runtime.home_incoming, g_free);
    runtime.home_answer_seen = runtime.home_rung = false;
    runtime.home_ring_after = runtime.home_ring_latest = 0;
    unlinkat(runtime.directory, "local-am-owner", 0);
    unlinkat(runtime.directory, "local-am-capture", 0);
    if (runtime.agent >= 0) {
        close(runtime.agent);
        runtime.agent = -1;
    }
}

static bool homescreen_running(void)
{
    struct stat expected;
    if (stat("/usr/bin/homescreen", &expected))
        return false;
    DIR *processes = opendir("/proc");
    if (!processes)
        return false;
    bool found = false;
    struct dirent *entry;
    while ((entry = readdir(processes))) {
        if (strspn(entry->d_name, "0123456789") != strlen(entry->d_name))
            continue;
        char path[40];
        int length = snprintf(path, sizeof path, "%s/exe", entry->d_name);
        struct stat running;
        if (length > 0 && (size_t)length < sizeof path &&
            !fstatat(dirfd(processes), path, &running, 0) &&
            running.st_dev == expected.st_dev && running.st_ino == expected.st_ino) {
            found = true;
            break;
        }
    }
    closedir(processes);
    return found;
}

static void restore_gui_ready(gint64 now, bool (*gui_running)(void),
                              void (*send_ready)(void))
{
    if (*runtime.capture || runtime.session.phase != C3X2_AM_EMPTY ||
        !c3x2_am_build_needs_gui_ready(&runtime.build)) {
        runtime.gui_ready_after = 0;
        return;
    }
    if (!runtime.gui_ready_after) {
        runtime.gui_ready_after = now + GUI_READY_DELAY;
        return;
    }
    if (now < runtime.gui_ready_after)
        return;
    runtime.gui_ready_after = now + GUI_READY_RETRY;
    if (gui_running())
        send_ready();
}

static void publish_gui_ready(void)
{
    char id[33], topic[80], request[128];
    if (!c3x2_random_id(id))
        return;
    snprintf(topic, sizeof topic, "mqttlcm.rawFrame.%s", id);
    snprintf(request, sizeof request,
             "{\"method\":\"mqttlcm.rawFrame\",\"id\":\"%s\",\"rawFrame\":\"*8*88*10##\"}", id);
    /* Let AM process this local request through its normal handler. The
     * main loop must remain available for the reply. */
    gchar *argv[] = {"/usr/bin/mosquitto_rr", "-h", "127.0.0.1", "-p", "60000",
                     "-t", "mqttlcm.rawFrame", "-e", topic, "-m", request,
                     "-W", "4", NULL};
    GError *error = NULL;
    if (!g_spawn_async(NULL, argv, NULL,
                       G_SPAWN_STDOUT_TO_DEV_NULL | G_SPAWN_STDERR_TO_DEV_NULL,
                       NULL, NULL, NULL, &error))
        g_clear_error(&error);
}

/* Work that follows call state or a deadline rather than a socket. */
static bool pending_work(void)
{
    if (*runtime.capture || runtime.session.phase != C3X2_AM_EMPTY || runtime.stopping ||
        runtime.revoked || runtime.display_owed ||
        (runtime.events && !g_queue_is_empty(runtime.events)) ||
        (runtime.av_hello && !runtime.ready_written) ||
        runtime.accept_stalled[0] || runtime.accept_stalled[1])
        return true;
    for (unsigned i = 0; i < PENDING_MAX; ++i)
        if (*runtime.pending[i].id)
            return true;
    return false;
}

static gint64 next_tick(gint64 now)
{
    if (pending_work())
        return now + TICK_US;
    gint64 next = now + IDLE_TICK_US;
    if (runtime.gui_ready_after && runtime.gui_ready_after < next)
        next = runtime.gui_ready_after;
    return next;
}

static void watch_fd(unsigned slot, int fd, GIOCondition events)
{
    if (runtime.watches[slot] && runtime.watched[slot] != fd) {
        g_source_remove_unix_fd(runtime.source, runtime.watches[slot]);
        runtime.watches[slot] = NULL;
    }
    if (fd < 0)
        return;
    if (!runtime.watches[slot]) {
        runtime.watches[slot] = g_source_add_unix_fd(runtime.source, fd, events);
        runtime.watched[slot] = fd;
        runtime.watch_events[slot] = events;
    } else if (runtime.watch_events[slot] != events) {
        g_source_modify_unix_fd(runtime.source, runtime.watches[slot], events);
        runtime.watch_events[slot] = events;
    }
}

/* Every descriptor is opened and closed inside tick(), so the watches are
 * brought in line at its end, before the loop polls again. */
static void reschedule(gint64 now)
{
    if (!runtime.source)
        return;
    const GIOCondition in = G_IO_IN | G_IO_HUP | G_IO_ERR;
    watch_fd(WATCH_AGENT_LISTENER, runtime.agent_listener,
             runtime.accept_stalled[0] ? 0 : G_IO_IN);
    watch_fd(WATCH_AV_LISTENER, runtime.av_listener, runtime.accept_stalled[1] ? 0 : G_IO_IN);
    watch_fd(WATCH_AGENT, runtime.agent, in);
    watch_fd(WATCH_AV, runtime.av, in);
    g_source_set_ready_time(runtime.source, next_tick(now));
}

/* A hook changed state outside tick(): run it on the next loop iteration. */
static void wake(void)
{
    if (runtime.source)
        g_source_set_ready_time(runtime.source, 0);
}

static gboolean dispatch(GSource *source, GSourceFunc callback, gpointer userdata)
{
    (void)source;
    (void)callback;
    ++runtime.dispatches;
    return tick(userdata);
}

static GSourceFuncs loop_funcs = {.dispatch = dispatch};

static void attach_source(GMainContext *context)
{
    runtime.source = g_source_new(&loop_funcs, sizeof(GSource));
    memset(runtime.watches, 0, sizeof runtime.watches);
    runtime.accept_stalled[0] = runtime.accept_stalled[1] = false;
    reschedule(g_get_monotonic_time());
    g_source_set_ready_time(runtime.source, 0);
    g_source_attach(runtime.source, context);
}

static gboolean tick(gpointer userdata)
{
    (void)userdata;
    accept_peer(runtime.av_listener, &runtime.av, true);
    accept_peer(runtime.agent_listener, &runtime.agent, false);
    receive(true);
    receive(false);
    bind_owner();
    drain_events();
    /* Ring a Home Call only after its media start (*7*79#1) has been acknowledged
     * and has settled. */
    if (*runtime.capture && runtime.capture_kind == C3X2_AM_HOME && !runtime.home_rung &&
        !runtime.stopping && c3x2_am_build_scs_state(&runtime.build) == 1) {
        gint64 moment = g_get_monotonic_time();
        if (!runtime.home_ring_latest)
            runtime.home_ring_latest = moment + HOME_RING_LATEST_US;
        if (runtime.what77 && runtime.capture_ack && !runtime.home_ring_after)
            runtime.home_ring_after = moment + HOME_RING_SETTLE_US;
        if ((runtime.home_ring_after && moment >= runtime.home_ring_after) ||
            moment >= runtime.home_ring_latest) {
            runtime.home_rung = true;
            (void)c3x2_am_build_ring_home(&runtime.build);
        }
    }
    if (runtime.session.request.kind == C3X2_AM_HOME && !runtime.session.media_released &&
        runtime.session.phase != C3X2_AM_EMPTY && !runtime.stopping && active_owner() &&
        home_answered())
        (void)c3x2_am_local_release_media(&runtime.session);
    if (runtime.home_incoming && !runtime.stopping && active_owner() && home_answered()) {
        char *held = runtime.home_incoming;
        runtime.home_incoming = NULL;
        deliver_incoming(held, strlen(held), &runtime.session.request.owner);
        g_free(held);
    }
    bool replaced = *runtime.capture && runtime.target_confirmed && runtime.what77 &&
                    c3x2_am_build_scs_state(&runtime.build) != 0 && !native_leg_current();
    if (replaced)
        /* Another call holds the station; its own cleanup releases. */
        runtime.display_owed = false;
    if (replaced && !runtime.stopping) {
        runtime.revoked = true;
        c3x2_am_build_begin_close(&runtime.build);
        failure("native_ownership_lost");
        if (runtime.session.phase == C3X2_AM_EMPTY)
            runtime.stopping = true;
    }
    if (runtime.owner_bound && !runtime.stopping)
        for (unsigned i = 0; i < PENDING_MAX; ++i) {
            struct pending_reply *reply = &runtime.pending[i];
            if (reply->json && !reply->sent) {
                char *extra = g_strdup_printf(",\"message\":%s", reply->json);
                reply->sent = send_av("message", extra);
                g_free(extra);
                if (!reply->sent)
                    failure("media_service_unavailable");
            }
        }
    if (runtime.av_hello && !runtime.ready_written) {
        char text[320];
        snprintf(text, sizeof text,
                 "{\"version\":1,\"pid\":%ld,\"av_pid\":%ld,\"firmware\":\"1.2.1\","
                 "\"backend\":\"original_am\",\"home_call\":%s,\"instance\":\"%s\","
                 "\"free_channel\":\"%s\"}",
                 (long)getpid(), (long)runtime.av_pid, runtime.av_home ? "true" : "false",
                 runtime.instance, runtime.free_channel ? runtime.free_channel : "off");
        runtime.ready_written = write_private("local-am-ready", text);
    }
    if (runtime.session.phase != C3X2_AM_EMPTY && !runtime.stopping &&
        !authorize(NULL, &runtime.session.request))
        (void)c3x2_am_local_revoke(&runtime.session, &runtime.session.request.owner);
    if (!runtime.stopping)
        claim_display(false);
    if (*runtime.capture && (runtime.stopping || runtime.revoked))
        /* Stop, revoke, failure and timeout: released once the AM is idle,
         * also for a session that never reached its media start. */
        release_display_busy();
    if (*runtime.capture && runtime.capture_kind == C3X2_AM_VIEW && !runtime.what77 &&
        !runtime.view_dispatching && !c3x2_am_build_owned(&runtime.build) &&
        c3x2_am_build_scs_state(&runtime.build) == 0) {
        /* An unanswered view ended without an end of ours. No further end can follow,
         * so this idle state is the capture's end. */
        runtime.end_ack = runtime.view_settled = runtime.idle_observed = true;
        if (runtime.session.phase != C3X2_AM_EMPTY && runtime.session.phase != C3X2_AM_CLOSING)
            failure("native_view_unanswered");
        if (runtime.session.phase == C3X2_AM_CLOSING) {
            (void)c3x2_am_local_idle(&runtime.session, &runtime.session.request.owner);
            (void)c3x2_am_local_no_capture(&runtime.session, &runtime.session.request.owner);
        }
        runtime.capture_retired = true;
    }
    if (*runtime.capture && c3x2_am_build_scs_state(&runtime.build) == 0) {
        /* Only the idle state read here releases the capture. A view that has
         * not sent its start yet does not count as idle. */
        bool home_idle = runtime.capture_kind == C3X2_AM_HOME &&
                         c3x2_am_build_idle(&runtime.build);
        if (runtime.what77 || runtime.end_ack || home_idle) {
            release_display_busy();
            runtime.idle_observed = true;
            if (runtime.owner_bound)
                (void)c3x2_am_local_idle(&runtime.session, &runtime.session.request.owner);
            else if ((home_idle ||
                      (runtime.end_ack &&
                       (runtime.view_settled || runtime.capture_kind == C3X2_AM_HOME))) &&
                     !runtime.what77 && c3x2_am_build_view_settled(&runtime.build) &&
                     runtime.session.phase == C3X2_AM_CLOSING) {
                (void)c3x2_am_local_idle(&runtime.session, &runtime.session.request.owner);
                (void)c3x2_am_local_no_capture(&runtime.session, &runtime.session.request.owner);
                runtime.capture_retired = true;
            }
        }
    }
    if (*runtime.capture && runtime.idle_observed && runtime.capture_retired &&
        runtime.session.phase == C3X2_AM_EMPTY)
        clear_capture();
    if (!*runtime.capture && runtime.session.phase == C3X2_AM_EMPTY && runtime.stopping)
        clear_capture();
    gint64 now = g_get_monotonic_time();
    restore_gui_ready(now, homescreen_running, publish_gui_ready);
    for (unsigned i = 0; i < PENDING_MAX; ++i)
        if (*runtime.pending[i].id && runtime.pending[i].deadline < now) {
            runtime.pending[i].deadline = G_MAXINT64;
            failure("native_rpc_timeout");
        }
    reschedule(now);
    return G_SOURCE_CONTINUE;
}

static int listener(const char *role)
{
    struct sockaddr_un address;
    socklen_t size = c3x2_am_address(&address, runtime.base, role);
    if (!size)
        return -1;
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    if (bind(fd, (struct sockaddr *)&address, size) || listen(fd, 2)) {
        close(fd);
        return -1;
    }
    return fd;
}

/* The installer's "free-channel" file asks for the option; it is read once,
 * before the AM runs, and applied only when the expected bytes are found. */
static const char *free_channel(void)
{
    struct stat info;
    if (fstatat(runtime.directory, "free-channel", &info, AT_SYMLINK_NOFOLLOW))
        return "off";
    if (!S_ISREG(info.st_mode) || info.st_uid != geteuid() || (info.st_mode & 0077))
        return "failed";
    switch (c3x2_am_build_free_channel(&runtime.build)) {
    case C3X2_CODE_REPLACED:
        return "free";
    case C3X2_CODE_MISMATCH:
        return "anchor_mismatch";
    default:
        return "failed";
    }
}

__attribute__((constructor)) static void loaded(void)
{
    runtime.base = g_getenv("C3X2_LOCAL_AM_DIRECTORY");
    if (!runtime.base || !*runtime.base || !c3x2_am_build_load(&runtime.build))
        return;
    runtime.build.stack_send = send_home_channel;
    struct stat info;
    runtime.directory = open(runtime.base, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (runtime.directory < 0 || fstat(runtime.directory, &info) ||
        info.st_uid != geteuid() || (info.st_mode & 0077) || !c3x2_random_id(runtime.instance))
        return;
    c3x2_watch_open(&runtime.lease_watch, runtime.base, "local-rtc-owner");
    runtime.agent_listener = listener("agent");
    runtime.av_listener = listener("av");
    if (runtime.agent_listener < 0 || runtime.av_listener < 0)
        return;
    const struct c3x2_am_ops ops = {.authorize = authorize, .start_view = start_view,
        .remote_sdp = remote_sdp, .remote_ice = remote_ice, .accept_native = accept_native,
        .end_native = end_native, .emit = emit};
    if (!c3x2_am_local_init(&runtime.session, &ops, NULL))
        return;
    runtime.events = g_queue_new();
    runtime.enabled = true;
    runtime.free_channel = free_channel();
    /* Only the new installation's own readiness is reset. */
    unlinkat(runtime.directory, "local-am-ready", 0);
    unlinkat(runtime.directory, "local-am-capture", 0);
    unlinkat(runtime.directory, "local-am-owner", 0);
}

void *init_mqtt_with_name_and_time(GMainContext *context, const char *name, int mode,
                                  void *userdata, const char *client, int timeout)
{
    mqtt_init_fn original;
    void *address = dlsym(RTLD_NEXT, "init_mqtt_with_name_and_time");
    memcpy(&original, &address, sizeof original);
    if (!original)
        return NULL;
    void *result = original(context, name, mode, userdata, client, timeout);
    if (result && runtime.enabled && !runtime.source &&
        c3x2_am_build_attach(&runtime.build, context, userdata)) {
        runtime.context = context;
        attach_source(context);
    }
    return result;
}

#define START_FRAME "*7*77#"
#define START_FIELDS 12

/* The agent's private "stream-settings" file replaces the bitrate, frame rate
 * and picture size of the next video start frame, so a change needs no
 * restart. The limits are those the agent stored them with. */
static const char *sized_start(const char *frame, char *out, size_t cap)
{
    char text[160];
    uint64_t want[START_FIELDS] = {0};
    bool any = false;
    if (!frame || strncmp(frame, START_FRAME, sizeof START_FRAME - 1) ||
        !c3x2_private_read(runtime.directory, "stream-settings", text, sizeof text, NULL))
        return frame;
    for (size_t i = 0; i < C3X2_STREAM_LIMITS; i++) {
        const struct c3x2_stream_limit *limit = &c3x2_stream_limits[i];
        uint64_t value;
        const char *raw;
        size_t count;
        if (!json_raw(text, strlen(text), limit->key, &raw, &count))
            continue;
        if (!c3x2_json_u64(text, strlen(text), limit->key, (uint64_t)limit->high, &value) ||
            value < (uint64_t)limit->low || value % (uint64_t)limit->step)
            return frame;
        want[limit->field] = value;
        any = true;
    }
    if (!any)
        return frame;
    const char *in = frame + sizeof START_FRAME - 1;
    size_t used = (size_t)snprintf(out, cap, START_FRAME);
    int field = 0;
    for (; *in; field++) {
        const char *end = strchr(in, '#');
        size_t length = end ? (size_t)(end - in) : strlen(in);
        int count;
        if (used >= cap)
            return frame;
        if (field < START_FIELDS && want[field]) {
            if (!end || !length || strspn(in, "0123456789") != length)
                return frame;
            count = snprintf(out + used, cap - used, "%" PRIu64, want[field]);
        } else {
            count = snprintf(out + used, cap - used, "%.*s", (int)length, in);
        }
        if (count < 0 || (size_t)count >= cap - used)
            return frame;
        used += (size_t)count;
        if (!end)
            return field >= START_FIELDS ? out : frame;
        if (used + 1 >= cap)
            return frame;
        out[used++] = '#';
        out[used] = 0;
        in = end + 1;
    }
    /* The frame ends in "*##": its last separators close the copy. */
    return field >= START_FIELDS ? out : frame;
}

uint32_t send_msg_to_stack_op_cmd(void *top, const char *frame, void *original_message)
{
    stack_send_fn original;
    void *address = dlsym(RTLD_NEXT, "send_msg_to_stack_op_cmd");
    memcpy(&original, &address, sizeof original);
    if (!original)
        return 0;
    bool ours = runtime.enabled && top == runtime.build.top;
    bool home = *runtime.capture && runtime.capture_kind == C3X2_AM_HOME;
    char sized[512];
    if (ours)
        frame = sized_start(frame, sized, sizeof sized);
    if (ours)
        note_home_answer(frame);
    bool start = ours && frame && (home ?
                 native_leg_current() && !strcmp(frame, "*7*79#1*##") :
                 !strncmp(frame, "*7*77#", 6));
    if (start && *runtime.capture && runtime.what77) {
        /* Another start: this session is no longer ours. Freeze it before
         * publishing. */
        runtime.revoked = true;
        runtime.display_owed = false;
        c3x2_am_build_begin_close(&runtime.build);
        queue_event("failed", "native_capture_replaced", 0);
    }
    if (start && !*runtime.capture && ha_recipient() && runtime.av_hello &&
        c3x2_am_build_kind(&runtime.build) == 1)
        (void)new_capture(C3X2_AM_INCOMING, "");
    uint32_t id = original(top, frame, original_message);
    if (ours && runtime.view_dispatching && frame && !strncmp(frame, "*8*4#", 5)) {
        runtime.view_attempted = true;
        runtime.view_request = id;
        if (!id)
            queue_event("failed", "native_view_send_failed", 0);
    }
    if (start && *runtime.capture && !runtime.revoked &&
        (pending_incoming() || c3x2_am_build_owned(&runtime.build))) {
        if (!runtime.what77) {
            runtime.what77 = id;
            if (!id || !write_capture())
                queue_event("failed", "native_start_failed", 0);
        }
    }
    if (ours && runtime.accept_dispatching && frame &&
        (!strncmp(frame, "*8*2#", 5) || !strcmp(frame, "*7*221#1*##")))
        runtime.accept_request = id;
    if (ours && runtime.stopping && frame && !strncmp(frame, "*8*3#", 5))
        runtime.end_request = id;
    if (ours)
        wake();
    return id;
}

static uint32_t send_home_channel(void *top, const char *frame, void *message)
{
    runtime.home_channel_request = send_msg_to_stack_op_cmd(top, frame, message);
    return runtime.home_channel_request;
}

int send_msg_to_mon(void *top, const char *frame, uint32_t id)
{
    monitor_send_fn original;
    void *symbol = dlsym(RTLD_NEXT, "send_msg_to_mon");
    memcpy(&original, &symbol, sizeof original);
    if (!original)
        return 0;
    int result = original(top, frame, id);
    if (result && runtime.enabled && top == runtime.build.top) {
        note_home_answer(frame);
        wake();
    }
    if (!result || !runtime.enabled || top != runtime.build.top || !frame ||
        strncmp(frame, "*8*201#", 7) || (frame[7] != '0' && frame[7] != '1') ||
        strncmp(frame + 8, "*1", 2))
        return result;
    size_t digits = strspn(frame + 10, "0123456789");
    if (!digits || digits > 2 || strcmp(frame + 10 + digits, "##"))
        return result;
    if (frame[7] == '0')
        /* A release, the station's or ours, settles the debt. */
        runtime.display_owed = false;
    else
        /* A "#1" of our session never cancels the release; it renews a
         * settled one. */
        claim_display(true);
    return result;
}

/* The signalling of a local session stays local. Everything else the station
 * sends to its own service passes unchanged. */
void soup_websocket_connection_send_text(void *connection, const char *text)
{
    void (*original)(void *, const char *);
    void *symbol = dlsym(RTLD_NEXT, "soup_websocket_connection_send_text");
    memcpy(&original, &symbol, sizeof original);
    char action[8];
    if (runtime.enabled && text && c3x2_am_build_owned(&runtime.build) &&
        c3x2_json_text(text, strlen(text), "action", action, sizeof action) && !strcmp(action, "rtc"))
        return;
    if (original)
        original(connection, text);
}

void mqtt_publish_ext_to(void *client, const char *topic, void *message, int qos,
                         json_reply_fn callback, int timeout, void *userdata)
{
    publish_fn original;
    void *address = dlsym(RTLD_NEXT, "mqtt_publish_ext_to");
    memcpy(&original, &address, sizeof original);
    bool local = runtime.enabled && userdata == runtime.build.top &&
                 c3x2_am_build_owned(&runtime.build) && *runtime.capture &&
                 topic && (!strcmp(topic, "webrtc.setRemoteSdp") || !strcmp(topic, "webrtc.setRemoteIce"));
    if (!local) {
        if (original)
            original(client, topic, message, qos, callback, timeout, userdata);
        return;
    }
    char *json = NULL;
    if (runtime.build.print_json(message, &json, 0) || !json) {
        queue_event("failed", "native_json_failed", 0);
        return;
    }
    char id[80];
    struct pending_reply *slot = NULL;
    for (unsigned i = 0; i < PENDING_MAX; ++i)
        if (!*runtime.pending[i].id) { slot = &runtime.pending[i]; break; }
    if (!slot || !callback || !c3x2_json_text(json, strlen(json), "id", id, sizeof id)) {
        queue_event("failed", "native_request_failed", 0);
        g_free(json);
        return;
    }
    snprintf(slot->id, sizeof slot->id, "%s", id);
    slot->request = message;
    slot->callback = callback;
    slot->userdata = userdata;
    slot->deadline = g_get_monotonic_time() + 5000000;
    slot->json = g_strdup(json);
    wake();
    if (runtime.capture_kind != C3X2_AM_INCOMING && !strcmp(topic, "webrtc.setRemoteSdp")) {
        char *sdp = g_malloc(C3X2_AM_SDP_MAX + 1);
        const char *path[] = {"params", "sdp", NULL};
        if (json_string(json, strlen(json), path, sdp, C3X2_AM_SDP_MAX + 1) ||
            c3x2_json_text(json, strlen(json), "sdp", sdp, C3X2_AM_SDP_MAX + 1))
            queue_event("handoff", sdp, 0);
        else
            queue_event("failed", "native_offer_missing", 0);
        g_free(sdp);
    }
    g_free(json);
}

struct source_wrapper { GSourceFunc callback; gpointer data; GDestroyNotify destroy; };

static bool pending_command(uint32_t id)
{
    if (!id || !runtime.build.top)
        return false;
    GList *list;
    memcpy(&list, (unsigned char *)runtime.build.top + AM_TOP_REQUESTS, sizeof list);
    for (unsigned count = 0; list && count < 128; list = list->next, ++count) {
        uint32_t request;
        memcpy(&request, list->data, sizeof request);
        if (request == id)
            return true;
    }
    return false;
}

static bool pending_native(uint32_t id)
{
    if (!runtime.build.state)
        return false;
    GList *list;
    memcpy(&list, runtime.build.state + AM_STATE_PENDING, sizeof list);
    for (unsigned count = 0; list && count < 128; list = list->next, ++count) {
        uint32_t kind, request;
        memcpy(&kind, list->data, sizeof kind);
        memcpy(&request, (unsigned char *)list->data + 4, sizeof request);
        if (kind == (runtime.capture_kind == C3X2_AM_HOME ? 0x15u : 1u) && request == id)
            return true;
    }
    return false;
}

static gboolean native_source(gpointer userdata)
{
    struct source_wrapper *wrap = userdata;
    void **pair = wrap->data;
    void *message = pair ? pair[1] : NULL;
    uint32_t id = 0;
    int channel = 0;
    int direction = 0;
    char caller[16] = "";
    char *frame = NULL;
    if (pair && pair[0] == runtime.build.top && message) {
        int type;
        memcpy(&type, message, sizeof type);
        if (type == 1) {
            void *open;
            memcpy(&open, (unsigned char *)message + AM_MESSAGE_FRAME, sizeof open);
            memcpy(&id, (unsigned char *)message + AM_MESSAGE_ID, sizeof id);
            memcpy(&channel, (unsigned char *)message + AM_MESSAGE_CHANNEL, sizeof channel);
            memcpy(&direction, (unsigned char *)message + AM_MESSAGE_DIRECTION, sizeof direction);
            if (open)
                (void)runtime.build.print_open(open, &frame);
            if (open && frame && channel == 2 && direction == 2 &&
                !strncmp(frame, "*8*9#", 5) && runtime.build.scs_address) {
                char *entrance = runtime.build.scs_address(open);
                if (entrance && *entrance && strlen(entrance) < sizeof caller)
                    snprintf(caller, sizeof caller, "%s", entrance);
                g_free(entrance);
            }
        }
    }
    bool command = pending_command(id);
    bool pending = command && id == runtime.what77 && pending_native(id);
    bool ack = frame && !strcmp(frame, "*#*1##") && (channel == 2 || channel == 4);
    bool nack = frame && !strcmp(frame, "*#*0##") && (channel == 2 || channel == 4);
    bool accept = command && ack && id == runtime.accept_request;
    bool end = command && ack && id == runtime.end_request;
    bool view = command && (ack || nack) && id == runtime.view_request;
    bool home_denied = command && nack && id && id == runtime.home_channel_request;
    guint64 serial = runtime.capture_serial;
    gboolean result = wrap->callback(wrap->data);
    if (*caller && serial == runtime.capture_serial)
        confirm_incoming(caller);
    if (serial == runtime.capture_serial && *runtime.capture && !pending_command(id)) {
        if (pending && !pending_native(id) && (ack || nack))
            queue_event("ack", NULL, ack);
        if (home_denied)
            queue_event("failed", "native_home_channel_rejected", 0);
        if (accept && !runtime.stopping && !runtime.revoked && native_leg_current() &&
            c3x2_am_build_scs_state(&runtime.build) == 6)
            queue_event("accepted", NULL, 0);
        if (end)
            runtime.end_ack = true;
        if (view)
            runtime.view_settled = true;
    }
    g_free(frame);
    /* Look at the call state again after every bus frame. */
    wake();
    return result;
}

static void destroy_source(gpointer userdata)
{
    struct source_wrapper *wrap = userdata;
    if (wrap->destroy)
        wrap->destroy(wrap->data);
    g_free(wrap);
}

void g_source_set_callback(GSource *source, GSourceFunc callback,
                           gpointer data, GDestroyNotify destroy)
{
    source_callback_fn original;
    void *address = dlsym(RTLD_NEXT, "g_source_set_callback");
    memcpy(&original, &address, sizeof original);
    if (!original)
        return;
    uintptr_t target = 0;
    memcpy(&target, &callback, sizeof target);
    if (runtime.enabled && target == runtime.build.base + 0x2fd20) {
        struct source_wrapper *wrap = g_new0(struct source_wrapper, 1);
        *wrap = (struct source_wrapper){callback, data, destroy};
        original(source, native_source, wrap, destroy_source);
    } else
        original(source, callback, data, destroy);
}

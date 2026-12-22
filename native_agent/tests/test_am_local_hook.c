/* AM handler/lifecycle fixture. Only private socketpairs and a temporary
 * credential directory are used. Firmware calls are explicit fakes here. */
#define _GNU_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>

static void *fixture_symbol(void *, const char *);
#define dlsym fixture_symbol
#include "../call/am_local_hook.c"
#undef dlsym

static bool fw_owned, fw_address, fw_timer, fw_audio, consume_command;
static int fw_kind, fw_state, fw_phase;
static unsigned fw_buffers, fw_incoming, fw_applied, fw_accepts, fw_ends, fw_starts;
static unsigned fw_prepares, fw_observed_buffers;
static uint32_t next_request;
static unsigned busy_releases;
static bool display_busy_enabled, monitor_ok;
static bool gui_needs_ready, gui_running;
static unsigned gui_ready_sent;
static uint32_t monitor_source;
static int agent_peer = -1, av_peer = -1;
static char temporary[128];
static char fw_caller[16];
static unsigned char top[128], state[2560];
static const char offer[] = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=local\r\nt=0 0\r\n";
static const char answer[] = "v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\ns=local\r\nt=0 0\r\n";

static void *get_pointer(const void *p, size_t offset)
{
    void *result;
    memcpy(&result, (const unsigned char *)p + offset, sizeof result);
    return result;
}

static void put_pointer(void *p, size_t offset, void *value)
{
    memcpy((unsigned char *)p + offset, &value, sizeof value);
}

static void put_int(void *p, size_t offset, unsigned value)
{
    memcpy((unsigned char *)p + offset, &value, sizeof value);
}

static uint32_t fixture_stack(void *context, const char *frame, void *message)
{
    (void)message;
    assert(context == top && frame);
    uint32_t id = ++next_request;
    unsigned *record = g_malloc0(16);
    record[0] = id;
    put_pointer(top, AM_TOP_REQUESTS, g_list_append(get_pointer(top, AM_TOP_REQUESTS), record));
    return id;
}

static unsigned release_attempts;

static int fixture_monitor(void *context, const char *frame, uint32_t id)
{
    assert(context == top && id > monitor_source);
    if (!strcmp(frame, "*8*201#0*11##"))
        ++release_attempts;
    if (!monitor_ok)
        return 0;
    if (!strcmp(frame, "*8*201#0*11##"))
        ++busy_releases;
    return 1;
}

static uint32_t fixture_new_id(uint32_t source)
{
    assert(source == monitor_source);
    return source + 0x10000;
}

static unsigned cloud_sends;

static void fixture_cloud(void *connection, const char *text)
{
    (void)connection;
    (void)text;
    ++cloud_sends;
}

static void *fixture_symbol(void *handle, const char *name)
{
    if (!strcmp(name, "soup_websocket_connection_send_text")) {
        void (*function)(void *, const char *) = fixture_cloud;
        void *address;
        memcpy(&address, &function, sizeof address);
        return address;
    }
    if (!strcmp(name, "send_msg_to_stack_op_cmd")) {
        stack_send_fn function = fixture_stack;
        void *address;
        memcpy(&address, &function, sizeof address);
        return address;
    }
    if (!strcmp(name, "send_msg_to_mon")) {
        monitor_send_fn function = fixture_monitor;
        void *address;
        memcpy(&address, &function, sizeof address);
        return address;
    }
    if (!strcmp(name, "new_id")) {
        new_id_fn function = fixture_new_id;
        void *address;
        memcpy(&address, &function, sizeof address);
        return address;
    }
    return dlsym(handle, name);
}

bool c3x2_am_build_load(struct c3x2_am_build *f) { (void)f; return false; }
static int free_channel_calls;
static enum c3x2_code_patch free_channel_result = C3X2_CODE_REPLACED;
enum c3x2_code_patch c3x2_am_build_free_channel(const struct c3x2_am_build *f)
{ (void)f; ++free_channel_calls; return free_channel_result; }
bool c3x2_am_build_attach(struct c3x2_am_build *f, GMainContext *c, void *p)
{ (void)f; (void)c; (void)p; return false; }
bool c3x2_am_build_idle(const struct c3x2_am_build *f)
{ (void)f; return fw_state == 0 && !fw_owned; }
bool c3x2_am_build_needs_gui_ready(const struct c3x2_am_build *f)
{ (void)f; return gui_needs_ready && fw_state == 0 && !fw_owned; }
bool c3x2_am_build_home_ready(const struct c3x2_am_build *f)
{ return c3x2_am_build_idle(f); }
bool c3x2_am_build_start_home(struct c3x2_am_build *f, const char *module, const char *sdp)
{ (void)f; (void)module; (void)sdp; return false; }
bool c3x2_am_build_ring_home(struct c3x2_am_build *f) { (void)f; return true; }
bool c3x2_am_build_owned(const struct c3x2_am_build *f) { (void)f; return fw_owned; }
int c3x2_am_build_kind(const struct c3x2_am_build *f) { (void)f; return fw_kind; }
int c3x2_am_build_scs_state(const struct c3x2_am_build *f) { (void)f; return fw_state; }
static bool fw_lcd_remote = true;
bool c3x2_am_build_display_free(const struct c3x2_am_build *f, char frame[16])
{
    (void)f;
    if (fw_lcd_remote)
        memcpy(frame, "*8*201#0*11##", 14);
    return fw_lcd_remote;
}
/* The outdoor unit of the running pass: every test runs once per unit. */
static const char *unit = "20";

bool c3x2_am_build_entrance(const struct c3x2_am_build *f, const char *entrance)
{ (void)f; return *fw_caller ? !strcmp(entrance, fw_caller) : fw_address && !strcmp(entrance, unit); }
bool c3x2_am_build_view_settled(const struct c3x2_am_build *f)
{ (void)f; return fw_state == 0 && !fw_timer && !fw_address; }
void c3x2_am_build_begin_close(struct c3x2_am_build *f)
{ (void)f; if (fw_owned) fw_phase = 0; }
void c3x2_am_build_forget(struct c3x2_am_build *f)
{ (void)f; fw_owned = false; fw_phase = 0; }

bool c3x2_am_build_prepare(struct c3x2_am_build *f, const char *entrance, const char *sdp)
{
    (void)f;
    assert(!fw_owned && !strcmp(entrance, unit));
    ++fw_prepares;
    fw_owned = true;
    fw_phase = sdp ? 5 : 0;
    return true;
}

static bool fw_ring_offered;
static unsigned fw_takes;
bool c3x2_am_build_take_ring(struct c3x2_am_build *f)
{
    (void)f;
    ++fw_takes;
    return !fw_ring_offered;
}

static bool packet(int fd, char *out, size_t cap)
{
    ssize_t count = recv(fd, out, cap - 1, MSG_DONTWAIT);
    if (count < 0) {
        assert(errno == EAGAIN || errno == EWOULDBLOCK);
        return false;
    }
    assert(count > 0);
    out[count] = 0;
    assert(json_valid(out, (size_t)count));
    return true;
}

bool c3x2_am_build_start_view(struct c3x2_am_build *f, const char *entrance, bool tvcc)
{
    (void)f;
    assert(!strcmp(entrance, unit));
    char text[1024], command[24], start[48];
    snprintf(start, sizeof start, "*8*%d#11*%s##", tvcc ? 86 : 4, unit);
    /* prepare must already be on the ordered AV channel when the normal
     * native view command is allowed to create its capture. */
    assert(packet(av_peer, text, sizeof text));
    assert(c3x2_json_text(text, strlen(text), "command", command, sizeof command));
    assert(!strcmp(command, "prepare"));
    assert(capture_message(text, strlen(text)));
    ++fw_starts;
    fw_kind = 5;
    fw_address = fw_timer = true;
    assert(send_msg_to_stack_op_cmd(top, start, NULL));
    return true;
}

bool c3x2_am_build_sdp(struct c3x2_am_build *f, const char *sdp, bool is_answer)
{ (void)f; assert(is_answer && sdp); return true; }
bool c3x2_am_build_ice(struct c3x2_am_build *f, const char *ice, unsigned mline)
{ (void)f; assert(ice && mline < 8); return true; }

bool c3x2_am_build_notify(struct c3x2_am_build *f, const char *json)
{
    (void)f;
    assert(fw_owned);
    char method[64];
    assert(c3x2_json_text(json, strlen(json), "method", method, sizeof method));
    if (!strcmp(method, "webrtc.onBufferTrigger"))
        ++fw_buffers;
    else {
        assert(!strcmp(method, "webrtc.onIncomingStream") && fw_phase == 6);
        ++fw_incoming;
        fw_audio = true;
    }
    return true;
}

bool c3x2_am_build_observe_buffer(struct c3x2_am_build *f, const char *json)
{
    (void)f;
    char method[64];
    assert(!fw_owned);
    assert(c3x2_json_text(json, strlen(json), "method", method, sizeof method));
    assert(!strcmp(method, "webrtc.onBufferTrigger"));
    ++fw_buffers;
    ++fw_observed_buffers;
    return true;
}

void c3x2_am_build_applied(struct c3x2_am_build *f)
{ (void)f; ++fw_applied; fw_phase = 6; }

bool c3x2_am_build_accept(struct c3x2_am_build *f)
{
    (void)f;
    assert(fw_owned && fw_audio && fw_phase == 6);
    ++fw_accepts;
    fw_state = 6;
    if (display_busy_enabled)
        (void)send_msg_to_mon(top, "*8*201#1*11##", fixture_new_id(monitor_source));
    assert(send_msg_to_stack_op_cmd(top, "*8*2#1#4*11##", NULL));
    return true;
}

bool c3x2_am_build_end(struct c3x2_am_build *f, bool decline)
{
    (void)f;
    assert(fw_owned && fw_phase == 0);
    ++fw_ends;
    if (!decline) {
        assert(send_msg_to_stack_op_cmd(top, "*8*3#5#4*411##", NULL));
        fw_state = 0;
        fw_address = false;
    }
    return true;
}

static int print_open(void *open, char **frame)
{ *frame = g_strdup(open); return 0; }

static char *scs_address(void *open)
{
    const char *where = strrchr(open, '*');
    return where ? g_strndup(where + 1, strlen(where + 1) - 2) : NULL;
}

static struct c3x2_am_request request_for(enum c3x2_am_kind kind)
{
    struct c3x2_am_request request = {.kind = kind};
    memcpy(request.owner.owner_id, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", 33);
    memcpy(request.owner.epoch, "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", 33);
    request.owner.generation = 21;
    snprintf(request.entrance, sizeof request.entrance, "%s", unit);
    if (kind == C3X2_AM_INCOMING)
        snprintf(request.call_id, sizeof request.call_id, "%s-987", request.owner.epoch);
    return request;
}

static void init(void)
{
    memset(&runtime, 0, sizeof runtime);
    memset(top, 0, sizeof top);
    memset(state, 0, sizeof state);
    runtime.directory = runtime.agent = runtime.av = -1;
    runtime.agent_listener = runtime.av_listener = -1;
    snprintf(temporary, sizeof temporary, "/tmp/c3x2-am-hook-test-XXXXXX");
    assert(mkdtemp(temporary));
    runtime.base = temporary;
    runtime.directory = open(temporary, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    assert(runtime.directory >= 0);
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0, pair));
    runtime.agent = pair[0]; agent_peer = pair[1];
    assert(!socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0, pair));
    runtime.av = pair[0]; av_peer = pair[1];
    runtime.build.top = top;
    runtime.build.state = state;
    put_pointer(top, AM_TOP_MONITOR, &monitor_source);
    runtime.build.print_open = print_open;
    runtime.build.scs_address = scs_address;
    runtime.enabled = runtime.av_hello = runtime.ready_written = true;
    memcpy(runtime.instance, "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee", 33);
    runtime.events = g_queue_new();
    const struct c3x2_am_ops ops = {.authorize = authorize, .start_view = start_view,
        .remote_sdp = remote_sdp, .remote_ice = remote_ice, .accept_native = accept_native,
        .end_native = end_native, .emit = emit};
    assert(c3x2_am_local_init(&runtime.session, &ops, NULL));
    assert(write_private("local-rtc-owner", "{\"owner_id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\","
        "\"epoch\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\",\"generation\":21}"));
    int marker = openat(runtime.directory, "ha-entrance-calls", O_WRONLY | O_CREAT | O_EXCL, 0600);
    assert(marker >= 0); close(marker);
    fw_owned = fw_address = fw_timer = fw_audio = consume_command = false;
    fw_kind = fw_state = fw_phase = 0;
    fw_caller[0] = 0;
    fw_buffers = fw_incoming = fw_applied = fw_accepts = fw_ends = fw_starts = 0;
    fw_prepares = fw_observed_buffers = 0;
    monitor_source = 22;
    busy_releases = release_attempts = 0;
    fw_lcd_remote = true;
    display_busy_enabled = false;
    gui_needs_ready = gui_running = false;
    gui_ready_sent = 0;
    monitor_ok = true;
    next_request = 1000;
}

static void cleanup(void)
{
    if (runtime.session.phase != C3X2_AM_EMPTY) {
        runtime.session.native_idle = runtime.session.media_retired = true;
        runtime.session.phase = C3X2_AM_CLOSING;
        /* Cleanup of fake fixture storage only; not a production proof. */
        const struct c3x2_am_owner owner = runtime.session.request.owner;
        (void)c3x2_am_local_close(&runtime.session, &owner);
        runtime.session.phase = C3X2_AM_EMPTY;
    }
    assert(c3x2_am_local_deinit(&runtime.session));
    drain_events();
    g_queue_free(runtime.events);
    g_free(runtime.incoming_message);
    g_free(runtime.home_buffer);
    g_list_free_full(get_pointer(top, AM_TOP_REQUESTS), g_free);
    g_list_free_full(get_pointer(state, AM_STATE_PENDING), g_free);
    if (runtime.agent >= 0) close(runtime.agent);
    if (runtime.av >= 0) close(runtime.av);
    close(agent_peer); close(av_peer);
    const char *files[] = {"local-rtc-owner", "local-am-owner", "local-am-capture",
                          "local-am-ready", "ha-entrance-calls"};
    for (unsigned i = 0; i != sizeof files / sizeof *files; ++i)
        (void)unlinkat(runtime.directory, files[i], 0);
    close(runtime.directory);
    c3x2_watch_close(&runtime.lease_watch);
    assert(!rmdir(temporary));
}

static void av_event(const char *event, const char *extra)
{
    char *text = envelope("event", event, extra);
    av_message(text, strlen(text));
    g_free(text);
}

static void setup_view(bool bound)
{
    struct c3x2_am_request request = request_for(C3X2_AM_VIEW);
    assert(c3x2_am_local_open(&runtime.session, &request) == C3X2_AM_OK);
    assert(c3x2_am_local_offer(&runtime.session, &request.owner, offer, strlen(offer)) == C3X2_AM_OK);
    assert(fw_starts == 1 && runtime.view_request);
    if (!bound)
        return;
    fw_state = 6;
    fw_timer = false;
    runtime.what77 = UINT32_MAX;
    runtime.capture_ack = runtime.capture_buffer = true;
    assert(write_capture());
    bind_owner();
    assert(runtime.owner_bound && runtime.session.bound);
    assert(c3x2_am_local_handoff(&runtime.session, &request.owner, runtime.capture,
                                  offer, strlen(offer)) == C3X2_AM_OK);
    assert(c3x2_am_local_sdp(&runtime.session, &request.owner, runtime.capture,
                              C3X2_AM_ANSWER, answer, strlen(answer)) == C3X2_AM_OK);
    av_event("connected", ",\"connected\":true");
}

static void test_notification_close_guards(void)
{
    init();
    setup_view(true);
    av_event("incoming", NULL);
    assert(runtime.incoming_message && !fw_incoming);
    av_event("remote_applied", ",\"type\":\"answer\"");
    assert(!fw_applied && !runtime.remote_applied && !fw_incoming);
    av_event("remote_applied", ",\"type\":\"offer\"");
    assert(fw_applied == 1 && fw_incoming == 1 && runtime.session.ready_sent);
    assert(!fw_accepts && !runtime.incoming_message);
    av_event("remote_applied", ",\"type\":\"offer\"");
    assert(fw_applied == 1);
    assert(c3x2_am_local_accept(&runtime.session, &runtime.session.request.owner) == C3X2_AM_OK);
    assert(fw_accepts == 1 && runtime.accept_request);
    assert(c3x2_am_local_close(&runtime.session, &runtime.session.request.owner) == C3X2_AM_OK);
    assert(fw_ends == 1 && fw_phase == 0);
    av_event("incoming", NULL);
    av_event("remote_applied", ",\"type\":\"offer\"");
    av_event("buffer", NULL);
    assert(fw_incoming == 1 && fw_applied == 1 && !fw_buffers && fw_phase == 0);
    assert(fw_accepts == 1 && fw_ends == 1);
    cleanup();
}

static void test_foreign_replacement_is_release_only(void)
{
    for (unsigned retired = 0; retired != 2; ++retired) {
        init();
        setup_view(true);
        if (retired)
            av_event("retired", NULL);
        else {
            assert(send_msg_to_stack_op_cmd(top, "*7*77#0*##", NULL));
            drain_events();
        }
        assert(runtime.revoked && runtime.stopping && fw_phase == 0);
        assert(runtime.session.phase == C3X2_AM_CLOSING && !fw_ends && !fw_accepts);
        cleanup();
    }
}

/* A media process that ends during a view cannot report its own retirement:
 * once the station is idle, the session is free for the next view. */
static void test_lost_media_process_frees_the_session(void)
{
    init();
    setup_view(true);
    disconnected(true);
    fw_state = 0;
    assert(tick(NULL) && tick(NULL));
    fw_timer = false;
    (void)tick(NULL);
    assert(runtime.session.phase == C3X2_AM_EMPTY);
    struct c3x2_am_request request = request_for(C3X2_AM_VIEW);
    /* No longer held by the lost view. */
    assert(c3x2_am_local_open(&runtime.session, &request) != C3X2_AM_BUSY);
    cleanup();
}

static void test_pre_capture_barrier(void)
{
    init();
    setup_view(false);
    assert(c3x2_am_local_close(&runtime.session, &runtime.session.request.owner) == C3X2_AM_OK);
    assert(fw_ends == 1 && runtime.end_request && !runtime.what77);
    runtime.end_ack = true;
    (void)tick(NULL);
    assert(runtime.session.phase == C3X2_AM_CLOSING);
    runtime.view_settled = true;
    (void)tick(NULL);
    assert(runtime.session.phase == C3X2_AM_CLOSING); /* The start timer is still alive. */
    fw_timer = false;
    (void)tick(NULL);
    assert(runtime.session.phase == C3X2_AM_EMPTY && !*runtime.capture && !fw_owned);
    cleanup();
}

static void test_incoming_init_identity(void)
{
    init();
    fw_owned = fw_address = true;
    fw_kind = 1; fw_state = 1;
    memcpy(runtime.capture, "cccccccccccccccccccccccccccccccc", 33);
    runtime.capture_kind = C3X2_AM_INCOMING;
    runtime.target_confirmed = true;
    snprintf(runtime.capture_entrance, sizeof runtime.capture_entrance, "%s", unit);
    runtime.what77 = UINT32_MAX;
    const char *format = "{\"command\":\"init\",\"backend\":\"original_am\","
        "\"owner_id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",\"epoch\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\","
        "\"generation\":21,\"mode\":\"call\",\"entrance\":\"%s\","
        "\"call_id\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-987\","
        "\"native_capture_id\":\"cccccccccccccccccccccccccccccccc\",\"what77_request_id\":%u}";
    char input[1024], output[1024], event[24], instance[33];
    snprintf(input, sizeof input, format, unit, UINT32_MAX - 1);
    agent_message(input, strlen(input));
    assert(packet(agent_peer, output, sizeof output));
    assert(c3x2_json_text(output, strlen(output), "event", event, sizeof event) && !strcmp(event, "failed"));
    assert(runtime.session.phase == C3X2_AM_EMPTY && !fw_starts && !fw_ends);
    snprintf(input, sizeof input, format, unit, UINT32_MAX);
    agent_message(input, strlen(input));
    assert(packet(agent_peer, output, sizeof output));
    assert(c3x2_json_text(output, strlen(output), "event", event, sizeof event) && !strcmp(event, "opened"));
    assert(c3x2_json_text(output, strlen(output), "instance", instance, sizeof instance));
    assert(!strcmp(instance, runtime.instance) && runtime.owner_bound);
    assert(runtime.session.request.owner.generation == 21);
    assert(strstr(runtime.session.request.call_id, "-987"));
    cleanup();
}

static gboolean consume_native(gpointer data)
{
    (void)data;
    if (consume_command) {
        GList *list = get_pointer(top, AM_TOP_REQUESTS);
        for (GList *item = list; item; item = item->next)
            if (*(uint32_t *)item->data == runtime.accept_request) {
                g_free(item->data);
                put_pointer(top, AM_TOP_REQUESTS, g_list_delete_link(list, item));
                break;
            }
    }
    return G_SOURCE_REMOVE;
}

static void observe_accept_ack(void)
{
    unsigned char message[80] = {0};
    put_int(message, 0, 1);
    put_pointer(message, AM_MESSAGE_FRAME, "*#*1##");
    put_int(message, AM_MESSAGE_ID, runtime.accept_request);
    put_int(message, AM_MESSAGE_CHANNEL, 2);
    void *pair[2] = {top, message};
    struct source_wrapper wrap = {.callback = consume_native, .data = pair};
    (void)native_source(&wrap);
    drain_events();
}

static void test_accept_ack_uses_the_call_tracking(void)
{
    init();
    setup_view(true);
    av_event("remote_applied", ",\"type\":\"offer\"");
    av_event("incoming", NULL);
    assert(c3x2_am_local_accept(&runtime.session, &runtime.session.request.owner) == C3X2_AM_OK);
    assert(runtime.session.accept_sent && !runtime.session.accepted);
    observe_accept_ack();
    assert(!runtime.session.accepted); /* The dispatcher did not consume it. */
    consume_command = true;
    observe_accept_ack();
    assert(runtime.session.accepted);
    cleanup();
}

static void test_display_busy_released_only_for_current_rtc_at_idle(void)
{
    for (unsigned scenario = 0; scenario < 11; ++scenario) {
        init();
        setup_view(true);
        display_busy_enabled = scenario != 1;
        monitor_ok = scenario != 2;
        av_event("remote_applied", ",\"type\":\"offer\"");
        av_event("incoming", NULL);
        assert(c3x2_am_local_accept(&runtime.session, &runtime.session.request.owner) == C3X2_AM_OK);
        assert(tick(NULL) && !busy_releases); /* Still in the call. */
        monitor_ok = true;
        if (scenario == 3)
            assert(send_msg_to_mon(top, "*8*201#0*11##", fixture_new_id(monitor_source)));
        else if (scenario == 4)
            assert(send_msg_to_mon(top, "*8*201#1*11##", fixture_new_id(monitor_source)));
        else if (scenario == 5)
            assert(send_msg_to_stack_op_cmd(top, "*7*77#0*##", NULL));
        else if (scenario == 6)
            fw_owned = false;
        else if (scenario == 7)
            assert(send_msg_to_mon(top, "*8*201#1*12##", fixture_new_id(monitor_source)));
        else if (scenario == 8)
            assert(c3x2_am_local_close(&runtime.session, &runtime.session.request.owner) ==
                   C3X2_AM_OK && fw_ends == 1);
        else if (scenario == 9) {
            fw_state = 1;
            fw_address = false;
            assert(tick(NULL) && !busy_releases);
        } else if (scenario == 10)
            disconnected(false);
        fw_state = 0;
        assert(tick(NULL) && tick(NULL));
        /* Our release needs no "#1" before it (1, 2) and does not depend on
         * what followed (4, 6, 7). A "#0" already sent (3) leaves nothing to
         * do. 5 and 9: a replaced capture and a competing call keep the
         * display. */
        assert(busy_releases == (unsigned)(scenario != 5 && scenario != 9));
        assert(tick(NULL) && tick(NULL));
        assert(busy_releases == (unsigned)(scenario != 5 && scenario != 9));
        cleanup();
    }
}

#define BUSY "*8*201#1*11##"
#define FREE "*8*201#0*11##"

static void test_display_release_mirrors_the_cleanup(void)
{
    /* order 0: the acceptance's "#1", then the media ACK's;
     * order 1: the media ACK's first; order 2: no "#1" at all. */
    for (unsigned order = 0; order < 3; ++order)
        for (unsigned end = 0; end < 7; ++end) {
            init();
            setup_view(true);
            av_event("remote_applied", ",\"type\":\"offer\"");
            av_event("incoming", NULL);
            if (order == 1)
                assert(send_msg_to_mon(top, BUSY, fixture_new_id(monitor_source)));
            display_busy_enabled = order != 2;
            if (end != 5)
                assert(c3x2_am_local_accept(&runtime.session, &runtime.session.request.owner) ==
                       C3X2_AM_OK);
            if (order == 0)
                assert(send_msg_to_mon(top, BUSY, fixture_new_id(monitor_source)));
            assert(tick(NULL) && !busy_releases); /* Still in the session. */
            assert(runtime.display_owed && !runtime.accept_dispatching);
            if (end == 1)
                assert(c3x2_am_local_close(&runtime.session, &runtime.session.request.owner) ==
                       C3X2_AM_OK);
            else if (end == 2)
                av_event("failed", ",\"error\":\"native_media_failed\"");
            else if (end == 3)
                av_event("retired", NULL);
            else if (end == 4)
                disconnected(true);
            else if (end == 5)
                disconnected(false);
            else if (end == 6) {
                /* The AM's own cleanup released: nothing is left to send. */
                assert(send_msg_to_mon(top, FREE, fixture_new_id(monitor_source)));
                assert(!runtime.display_owed && busy_releases == 1);
            }
            if (fw_state) /* Not idle yet: the display stays busy. */
                assert(tick(NULL) && busy_releases == (end == 6));
            fw_state = 0;
            for (unsigned i = 0; i < 4; ++i)
                assert(tick(NULL));
            assert(busy_releases == 1 && !runtime.display_owed);
            /* A late publication after idle is no longer this session's. */
            assert(send_msg_to_mon(top, BUSY, fixture_new_id(monitor_source)));
            assert(tick(NULL) && busy_releases == 1 && !runtime.display_owed);
            cleanup();
        }
}

static void test_display_release_is_sent_once_even_if_the_send_fails(void)
{
    /* A send that reports failure is not repeated on every tick. */
    init();
    setup_view(true);
    display_busy_enabled = true;
    av_event("remote_applied", ",\"type\":\"offer\"");
    av_event("incoming", NULL);
    assert(c3x2_am_local_accept(&runtime.session, &runtime.session.request.owner) == C3X2_AM_OK);
    assert(tick(NULL) && !release_attempts);
    monitor_ok = false;
    fw_state = 0;
    for (unsigned i = 0; i < 20; ++i)
        assert(tick(NULL));
    assert(release_attempts == 1 && !runtime.display_owed);
    cleanup();
}

static void test_display_release_needs_lcd_remote_call(void)
{
    /* Remote calls off: nothing is published. */
    init();
    setup_view(true);
    fw_lcd_remote = false;
    assert(send_msg_to_mon(top, BUSY, fixture_new_id(monitor_source)));
    assert(c3x2_am_local_close(&runtime.session, &runtime.session.request.owner) == C3X2_AM_OK);
    fw_state = 0;
    assert(tick(NULL) && tick(NULL) && !busy_releases && !runtime.display_owed);
    cleanup();
}

static void test_display_release_before_media_start(void)
{
    init();
    setup_view(false);
    fw_owned = true;
    assert(*runtime.capture && !runtime.what77 && !runtime.owner_bound);
    assert(tick(NULL) && runtime.display_owed && !busy_releases);
    disconnected(true);
    assert(runtime.stopping || runtime.revoked);
    for (unsigned i = 0; i < 3; ++i)
        assert(tick(NULL));
    assert(busy_releases == 1 && !runtime.display_owed);
    cleanup();
}

static void test_display_of_a_foreign_session_is_never_released(void)
{
    /* No session of ours: an app session's status stays the AM's. */
    init();
    fw_owned = true;
    fw_state = 6;
    assert(send_msg_to_mon(top, BUSY, fixture_new_id(monitor_source)));
    assert(tick(NULL) && !runtime.display_owed);
    fw_state = 0;
    assert(tick(NULL) && tick(NULL) && !busy_releases);
    cleanup();

    /* A competing call takes the station: its own cleanup releases, and its
     * "#1" is not ours either. */
    init();
    setup_view(true);
    assert(tick(NULL) && runtime.display_owed);
    fw_state = 1;
    fw_address = false;
    assert(tick(NULL) && runtime.revoked && !runtime.display_owed);
    assert(send_msg_to_mon(top, BUSY, fixture_new_id(monitor_source)));
    assert(!runtime.display_owed);
    fw_state = 0;
    assert(tick(NULL) && tick(NULL) && !busy_releases);
    cleanup();
}

static bool fixture_homescreen(void)
{
    return gui_running;
}

static void fixture_gui_ready(void)
{
    ++gui_ready_sent;
}

static void test_restore_idle_gui_ready(void)
{
    init();
    gui_needs_ready = true;
    gint64 now = 100;
    restore_gui_ready(now, fixture_homescreen, fixture_gui_ready);
    now += GUI_READY_DELAY;
    restore_gui_ready(now, fixture_homescreen, fixture_gui_ready);
    assert(!gui_ready_sent); /* GUI is absent. */
    gui_running = true;
    now += GUI_READY_RETRY;
    fw_state = 1;
    restore_gui_ready(now, fixture_homescreen, fixture_gui_ready);
    assert(!gui_ready_sent); /* Never while a call is active. */
    fw_state = 0;
    restore_gui_ready(now, fixture_homescreen, fixture_gui_ready);
    now += GUI_READY_DELAY;
    restore_gui_ready(now, fixture_homescreen, fixture_gui_ready);
    restore_gui_ready(now + 1, fixture_homescreen, fixture_gui_ready);
    assert(gui_ready_sent == 1);
    gui_needs_ready = false;
    restore_gui_ready(now + GUI_READY_RETRY, fixture_homescreen, fixture_gui_ready);
    assert(gui_ready_sent == 1);
    cleanup();
}

static void test_unsigned_ranges_and_lost_lease(void)
{
    uint64_t value;
    const char large[] = "{\"id\":4294967295,\"generation\":18446744073709551615}";
    assert(c3x2_json_u64(large, strlen(large), "id", UINT32_MAX, &value) && value == UINT32_MAX);
    assert(c3x2_json_u64(large, strlen(large), "generation", UINT64_MAX, &value) && value == UINT64_MAX);
    const char *invalid[] = {"4294967296", "-1", "1.5", "1e2", "\"42\""};
    for (unsigned i = 0; i != sizeof invalid / sizeof *invalid; ++i) {
        char json[128];
        snprintf(json, sizeof json, "{\"id\":%s}", invalid[i]);
        assert(!c3x2_json_u64(json, strlen(json), "id", UINT32_MAX, &value));
    }
    init();
    setup_view(true);
    assert(!unlinkat(runtime.directory, "local-rtc-owner", 0));
    av_event("buffer", NULL);
    av_event("remote_applied", ",\"type\":\"offer\"");
    av_event("incoming", NULL);
    assert(!fw_buffers && !fw_applied && !fw_incoming && !fw_accepts);
    (void)tick(NULL);
    assert(runtime.session.phase == C3X2_AM_CLOSING && fw_phase == 0);
    cleanup();
}

/* The lease is read again only after its file changed: renamed over, written
 * in place or removed. Other files of the directory do not count. */
static void test_lease_is_read_again_only_after_a_change(void)
{
    init();
    c3x2_watch_open(&runtime.lease_watch, runtime.base, "local-rtc-owner");
    assert(runtime.lease_watch.active);
    const char *lease = current_lease();
    assert(lease && strstr(lease, "\"generation\":21"));
    assert(!c3x2_watch_changed(&runtime.lease_watch));
    assert(write_private("other", "{}"));
    assert(!c3x2_watch_changed(&runtime.lease_watch));
    assert(current_lease() == lease && runtime.lease_loaded);

    assert(write_private("local-rtc-owner", "{\"owner_id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\","
        "\"epoch\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\",\"generation\":22}"));
    assert((lease = current_lease()) && strstr(lease, "\"generation\":22"));

    /* Same size, same file, written in place. */
    int fd = openat(runtime.directory, "local-rtc-owner", O_WRONLY | O_TRUNC);
    const char same[] = "{\"owner_id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\","
        "\"epoch\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\",\"generation\":23}";
    assert(fd >= 0 && write(fd, same, strlen(same)) == (ssize_t)strlen(same));
    close(fd);
    assert((lease = current_lease()) && strstr(lease, "\"generation\":23"));

    assert(!unlinkat(runtime.directory, "local-rtc-owner", 0));
    assert(!current_lease());
    assert(!unlinkat(runtime.directory, "other", 0));

    /* Without a watch every call reads the file. */
    c3x2_watch_close(&runtime.lease_watch);
    assert(c3x2_watch_changed(&runtime.lease_watch));
    assert(write_private("local-rtc-owner", "{\"owner_id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\","
        "\"epoch\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\",\"generation\":24}"));
    assert((lease = current_lease()) && strstr(lease, "\"generation\":24"));
    cleanup();
}

static gboolean consume_capture_ack(gpointer data)
{
    void **pair = data;
    uint32_t id;
    memcpy(&id, (unsigned char *)pair[1] + AM_MESSAGE_ID, sizeof id);
    GList *list = get_pointer(top, AM_TOP_REQUESTS);
    for (GList *item = list; item; item = item->next)
        if (*(uint32_t *)item->data == id) {
            g_free(item->data);
            put_pointer(top, AM_TOP_REQUESTS, g_list_delete_link(list, item));
            break;
        }
    list = get_pointer(state, AM_STATE_PENDING);
    for (GList *item = list; item; item = item->next)
        if (((uint32_t *)item->data)[1] == id) {
            g_free(item->data);
            put_pointer(state, AM_STATE_PENDING, g_list_delete_link(list, item));
            break;
        }
    return G_SOURCE_REMOVE;
}

static gboolean record_caller(gpointer data)
{
    void **pair = data;
    char *address = scs_address(get_pointer(pair[1], AM_MESSAGE_FRAME));
    fw_address = address && !strcmp(address, unit);
    snprintf(fw_caller, sizeof fw_caller, "%s", address ? address : "");
    g_free(address);
    fw_state = 2;
    return G_SOURCE_REMOVE;
}

static void observe_frame(const char *frame, uint32_t id, int channel, int direction,
                           GSourceFunc callback)
{
    unsigned char message[80] = {0};
    put_int(message, 0, 1);
    put_pointer(message, AM_MESSAGE_FRAME, (void *)frame);
    put_int(message, AM_MESSAGE_ID, id);
    put_int(message, AM_MESSAGE_CHANNEL, (unsigned)channel);
    put_int(message, AM_MESSAGE_DIRECTION, (unsigned)direction);
    void *pair[2] = {top, message};
    struct source_wrapper wrap = {.callback = callback, .data = pair};
    (void)native_source(&wrap);
    drain_events();
}

/* The entrance the agent's init names; the confirmed caller unless a test says otherwise. */
static const char *init_entrance;

static void incoming_init(void)
{
    char input[1024];
    if (!init_entrance)
        init_entrance = unit;
    snprintf(input, sizeof input,
        "{\"command\":\"init\",\"backend\":\"original_am\","
        "\"owner_id\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",\"epoch\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\","
        "\"generation\":21,\"mode\":\"call\",\"entrance\":\"%s\","
        "\"call_id\":\"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb-987\","
        "\"native_capture_id\":\"%s\",\"what77_request_id\":%" PRIu32 "}",
        init_entrance, runtime.capture, runtime.what77);
    agent_message(input, strlen(input));
}

static void test_incoming_capture_precedes_caller(void)
{
    char caller_frame[48];
    snprintf(caller_frame, sizeof caller_frame, "*8*9#1#4*%s##", unit);
    for (unsigned buffer_first = 0; buffer_first != 2; ++buffer_first) {
        init();
        fw_kind = fw_state = 1; /* Fresh WHAT1, no stored caller WHERE yet. */
        assert(!fw_address && !fw_owned);
        uint32_t id = send_msg_to_stack_op_cmd(top, "*7*77#0*##", NULL);
        assert(id && runtime.what77 == id && *runtime.capture);
        assert(!runtime.target_confirmed && !fw_owned && !fw_prepares);
        char capture[33], marker[1024], entrance[16], event[24];
        memcpy(capture, runtime.capture, sizeof capture);
        assert(c3x2_private_read(runtime.directory, "local-am-capture", marker, sizeof marker, NULL));
        assert(c3x2_json_text(marker, strlen(marker), "entrance", entrance, sizeof entrance) && !*entrance);
        assert(!json_true(marker, strlen(marker), "target_confirmed"));
        assert(packet(av_peer, marker, sizeof marker));
        assert(strstr(marker, "\"command\":\"prepare\""));
        assert(!packet(av_peer, marker, sizeof marker));
        unsigned *pending = g_malloc0(16);
        pending[0] = 1; pending[1] = id;
        put_pointer(state, AM_STATE_PENDING, g_list_append(NULL, pending));
        if (buffer_first)
            av_event("buffer", NULL);
        observe_frame("*#*1##", id, 2, 1, consume_capture_ack);
        if (!buffer_first)
            av_event("buffer", NULL);
        (void)tick(NULL);
        assert(runtime.capture_ack && runtime.capture_buffer && !runtime.revoked);
        assert(fw_buffers == 1 && fw_observed_buffers == 1 && !fw_prepares);
        incoming_init();
        assert(packet(agent_peer, marker, sizeof marker));
        assert(c3x2_json_text(marker, strlen(marker), "event", event, sizeof event) && !strcmp(event, "failed"));
        assert(!runtime.owner_bound && !fw_owned && !fw_accepts && !fw_ends);
        /* Wrong source and nonbroadcast frames cannot promote it. */
        observe_frame(caller_frame, 0, 4, 2, record_caller);
        observe_frame(caller_frame, 0, 2, 1, record_caller);
        (void)tick(NULL);
        assert(!fw_owned && !fw_prepares && !runtime.target_confirmed);
        assert(!runtime.owner_bound && !fw_accepts && !fw_ends);
        observe_frame(caller_frame, 0, 2, 2, record_caller);
        assert(runtime.target_confirmed && fw_owned && fw_prepares == 1);
        assert(!strcmp(capture, runtime.capture) && runtime.what77 == id);
        assert(c3x2_private_read(runtime.directory, "local-am-capture", marker, sizeof marker, NULL));
        assert(c3x2_json_text(marker, strlen(marker), "entrance", entrance, sizeof entrance));
        assert(!strcmp(entrance, unit) && json_true(marker, strlen(marker), "target_confirmed"));
        assert(fw_buffers == 1 && fw_observed_buffers == 1); /* The buffer notice is never replayed. */
        /* Another unit than the confirmed caller never opens this call. */
        init_entrance = strcmp(unit, "21") ? "21" : "20";
        incoming_init();
        init_entrance = NULL;
        assert(packet(agent_peer, marker, sizeof marker));
        assert(c3x2_json_text(marker, strlen(marker), "event", event, sizeof event) && !strcmp(event, "failed"));
        assert(!runtime.owner_bound && !fw_accepts && !fw_ends);
        incoming_init();
        assert(packet(agent_peer, marker, sizeof marker));
        assert(c3x2_json_text(marker, strlen(marker), "event", event, sizeof event) && !strcmp(event, "opened"));
        assert(runtime.owner_bound && runtime.session.native_ack && runtime.session.buffer_seen);
        assert(!fw_accepts && !fw_ends && !fw_incoming && !fw_applied);
        cleanup();
    }
}

static void test_foreign_pending_caller_is_never_claimed(void)
{
    init();
    fw_kind = fw_state = 1;
    assert(send_msg_to_stack_op_cmd(top, "*7*77#0*##", NULL));
    assert(pending_incoming() && !fw_owned);
    /* A caller that is no outdoor unit (here an indoor station's address). */
    observe_frame("*8*9#1#4*11##", 0, 2, 2, record_caller);
    assert(runtime.revoked && runtime.stopping && !runtime.target_confirmed);
    char marker[1024];
    assert(!c3x2_private_read(runtime.directory, "local-am-capture", marker, sizeof marker, NULL));
    assert(!fw_owned && !fw_prepares && !fw_accepts && !fw_ends);
    /* A Buffer queued before the revocation is still passed on once. */
    av_event("buffer", NULL);
    assert(fw_observed_buffers == 1 && fw_buffers == 1);
    char caller_frame[48];
    snprintf(caller_frame, sizeof caller_frame, "*8*9#1#4*%s##", unit);
    observe_frame(caller_frame, 0, 2, 2, record_caller);
    incoming_init();
    (void)tick(NULL);
    assert(!runtime.target_confirmed && !runtime.owner_bound && !fw_owned);
    assert(!fw_prepares && !fw_accepts && !fw_ends);
    cleanup();
}

static void test_ring_with_a_connected_service(void)
{
    static const char rtc[] = "{\"action\":\"rtc\",\"data\":{\"type\":\"call\"}}";
    static const char other[] = "{\"action\":\"subscribe\",\"data\":{\"type\":\"rtc\"}}";
    char caller_frame[48];
    snprintf(caller_frame, sizeof caller_frame, "*8*9#1#4*%s##", unit);
    for (unsigned offered = 0; offered != 2; ++offered) {
        init();
        fw_kind = fw_state = 1;
        fw_ring_offered = offered;
        fw_takes = cloud_sends = 0;
        assert(send_msg_to_stack_op_cmd(top, "*7*77#0*##", NULL));
        /* Before the takeover nothing is held back. */
        soup_websocket_connection_send_text(NULL, rtc);
        assert(cloud_sends == 1 && !fw_takes);
        observe_frame(caller_frame, 0, 2, 2, record_caller);
        assert(fw_takes == 1 && runtime.target_confirmed == !offered && fw_owned == !offered);
        soup_websocket_connection_send_text(NULL, rtc);
        assert(cloud_sends == (offered ? 2u : 1u));
        soup_websocket_connection_send_text(NULL, other);
        assert(cloud_sends == (offered ? 3u : 2u));
        /* The next session of the station's own app passes again. */
        fw_owned = false;
        soup_websocket_connection_send_text(NULL, rtc);
        assert(cloud_sends == (offered ? 4u : 3u));
        fw_ring_offered = false;
        cleanup();
    }
}

static void test_home_buffer_waits_for_audio_ack(void)
{
    init();
    setup_view(true);
    runtime.capture_kind = C3X2_AM_HOME;
    runtime.session.request.kind = C3X2_AM_HOME;
    strcpy(runtime.session.request.entrance, "0");
    fw_kind = 15;
    runtime.capture_ack = runtime.capture_buffer = false;
    unsigned before = fw_buffers;
    av_event("buffer", NULL);
    assert(fw_buffers == before && runtime.home_buffer);
    queue_event("ack", NULL, 1);
    drain_events();
    assert(fw_buffers == before + 1 && !runtime.home_buffer);
    av_event("buffer", NULL);
    assert(fw_buffers == before + 1);
    cleanup();
}

static void test_stream_settings_replace_only_a_video_start(void)
{
    static const char start[] =
        "*7*77#1024#600#5000000#720#576#0#1000000#1000000#15#15#720#576#0#0#0#0#0#192#0#2#10#96*##";
    char out[512];
    init();
    /* Without the file, and for any other frame, nothing changes. */
    assert(sized_start(start, out, sizeof out) == start);
    assert(write_private("stream-settings",
                         "{\"width\":960,\"height\":576,\"fps\":25,\"bitrate\":3000000}"));
    assert(sized_start("*7*79#1*##", out, sizeof out) != out);
    assert(!strcmp(sized_start(start, out, sizeof out),
        "*7*77#1024#600#5000000#720#576#0#1000000#3000000#25#15#960#576#0#0#0#0#0#192#0#2#10#96*##"));
    /* A frame too short to carry the fields, or too long for the buffer. */
    assert(sized_start("*7*77#1024#600*##", out, sizeof out) != out);
    assert(sized_start(start, out, 40) == start);
    /* A member left out keeps the station's value. */
    assert(!unlinkat(runtime.directory, "stream-settings", 0));
    assert(write_private("stream-settings", "{\"fps\":30}"));
    assert(!strcmp(sized_start(start, out, sizeof out),
        "*7*77#1024#600#5000000#720#576#0#1000000#1000000#30#15#720#576#0#0#0#0#0#192#0#2#10#96*##"));
    /* One value out of range or odd leaves the whole frame alone. */
    static const char *const rejected[] = {
        "{\"width\":961,\"height\":576}", "{\"width\":94,\"height\":576}",
        "{\"width\":1922,\"height\":576}", "{\"height\":62}", "{\"height\":1082}",
        "{\"width\":960,\"fps\":0}", "{\"width\":960,\"fps\":31}",
        "{\"bitrate\":99999}", "{\"bitrate\":30720001}",
        "{\"width\":\"960\"}", "{}",
    };
    for (size_t i = 0; i < sizeof rejected / sizeof *rejected; i++) {
        assert(!unlinkat(runtime.directory, "stream-settings", 0));
        assert(write_private("stream-settings", rejected[i]));
        assert(sized_start(start, out, sizeof out) == start);
    }
    assert(!unlinkat(runtime.directory, "stream-settings", 0));
    cleanup();
}

static void test_unit_addresses(void)
{
    static const char *const valid[] = {"20", "21", "295", "20#2", "21#10#3"};
    static const char *const invalid[] = {"", "2", "0", "11", "30", "2a", "20#", "#20", "20##2",
                                          "20 ", "../20", "20/..", "2000000000000000"};
    for (size_t i = 0; i < sizeof valid / sizeof *valid; ++i)
        assert(c3x2_unit_address(valid[i]));
    for (size_t i = 0; i < sizeof invalid / sizeof *invalid; ++i)
        assert(!c3x2_unit_address(invalid[i]));
    assert(!c3x2_unit_address(NULL));
    /* No capture is created for a view of something that is no unit. */
    for (size_t i = 0; i < sizeof invalid / sizeof *invalid; ++i) {
        init();
        assert(!new_capture(C3X2_AM_VIEW, invalid[i]) && !*runtime.capture);
        cleanup();
    }
}

static unsigned timers_fired;

static gboolean timer_fired(gpointer data)
{
    (void)data;
    ++timers_fired;
    return G_SOURCE_REMOVE;
}

/* Runs the loop for ms of real time; returns how often the hook ran. */
static guint64 run_for(GMainContext *context, unsigned ms)
{
    guint64 before = runtime.dispatches;
    unsigned fired = timers_fired;
    GSource *timer = g_timeout_source_new(ms);
    g_source_set_callback(timer, timer_fired, NULL, NULL);
    g_source_attach(timer, context);
    while (timers_fired == fired)
        g_main_context_iteration(context, TRUE);
    g_source_unref(timer);
    return runtime.dispatches - before;
}

static void test_loop_sleeps_while_idle(void)
{
    init();
    GMainContext *context = g_main_context_new();
    attach_source(context);
    assert(g_main_context_iteration(context, FALSE) && runtime.dispatches == 1);
    gint64 left = g_source_get_ready_time(runtime.source) - g_get_monotonic_time();
    assert(left > IDLE_TICK_US / 2 && left <= IDLE_TICK_US);
    assert(run_for(context, 300) == 0); /* The 10 ms timer ran 30 times here. */
    /* A packet runs it at once, in the same receive buffer. */
    char *buffer = receive_buffer;
    assert(buffer);
    const char noop[] = "{\"command\":\"noop\"}";
    assert(send(agent_peer, noop, strlen(noop), 0) == (ssize_t)strlen(noop));
    assert(g_main_context_iteration(context, FALSE) && runtime.dispatches == 2);
    char out[64];
    assert(recv(runtime.agent, out, sizeof out, MSG_DONTWAIT) < 0 && errno == EAGAIN);
    assert(receive_buffer == buffer);
    /* A hook's event runs it at once. */
    queue_event("failed", "test", 0);
    assert(g_source_get_ready_time(runtime.source) == 0);
    assert(g_main_context_iteration(context, FALSE) && runtime.dispatches == 3);
    assert(g_queue_is_empty(runtime.events) && receive_buffer == buffer);
    /* Firmware-state work keeps the 10 ms tick; the GUI restore deadline
     * bounds the idle one. */
    gint64 now = g_get_monotonic_time();
    assert(next_tick(now) == now + IDLE_TICK_US);
    runtime.gui_ready_after = now + 100;
    assert(next_tick(now) == now + 100);
    runtime.gui_ready_after = now + 2 * IDLE_TICK_US;
    assert(next_tick(now) == now + IDLE_TICK_US);
    runtime.gui_ready_after = 0;
    memcpy(runtime.capture, "cccccccccccccccccccccccccccccccc", 33);
    assert(next_tick(now) == now + TICK_US);
    runtime.capture[0] = 0;
    runtime.ready_written = false;
    assert(next_tick(now) == now + TICK_US);
    runtime.ready_written = true;
    snprintf(runtime.pending[3].id, sizeof runtime.pending[3].id, "rpc");
    assert(next_tick(now) == now + TICK_US);
    runtime.pending[3].id[0] = 0;
    runtime.stopping = true;
    assert(next_tick(now) == now + TICK_US);
    runtime.stopping = false;
    /* A readable listener that cannot accept is retried on the tick, not spun. */
    int pipe_fds[2];
    assert(!pipe2(pipe_fds, O_NONBLOCK | O_CLOEXEC) && write(pipe_fds[1], "x", 1) == 1);
    runtime.agent_listener = pipe_fds[0];
    wake();
    guint64 retries = run_for(context, 200);
    assert(runtime.accept_stalled[0] && retries >= 5 && retries <= 40);
    runtime.agent_listener = -1;
    /* A closed peer is seen at once; its watch goes with it. */
    close(agent_peer);
    agent_peer = -1;
    assert(g_main_context_iteration(context, FALSE));
    assert(runtime.agent == -1 && !runtime.watches[WATCH_AGENT] && !runtime.watches[WATCH_AGENT_LISTENER]);
    assert(!runtime.accept_stalled[0] && run_for(context, 300) == 0);
    close(pipe_fds[0]);
    close(pipe_fds[1]);
    g_source_destroy(runtime.source);
    g_source_unref(runtime.source);
    runtime.source = NULL;
    g_main_context_unref(context);
    cleanup();
}

static void run_unit(const char *where)
{
    unit = where;
    test_notification_close_guards();
    test_foreign_replacement_is_release_only();
    test_pre_capture_barrier();
    test_lost_media_process_frees_the_session();
    test_incoming_init_identity();
    test_accept_ack_uses_the_call_tracking();
    test_display_busy_released_only_for_current_rtc_at_idle();
    test_display_release_mirrors_the_cleanup();
    test_display_release_is_sent_once_even_if_the_send_fails();
    test_display_release_needs_lcd_remote_call();
    test_display_release_before_media_start();
    test_display_of_a_foreign_session_is_never_released();
    test_restore_idle_gui_ready();
    test_unsigned_ranges_and_lost_lease();
    test_lease_is_read_again_only_after_a_change();
    test_incoming_capture_precedes_caller();
    test_foreign_pending_caller_is_never_claimed();
    test_ring_with_a_connected_service();
    test_home_buffer_waits_for_audio_ack();
}

/* Off without the installer's file; with it, what the code change found. */
static void test_free_channel_option(void)
{
    char temporary[] = "/tmp/c3x2-free-channel-XXXXXX";
    assert(mkdtemp(temporary));
    runtime.directory = open(temporary, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    assert(runtime.directory >= 0);
    free_channel_calls = 0;
    assert(!strcmp(free_channel(), "off") && free_channel_calls == 0);
    int fd = openat(runtime.directory, "free-channel", O_WRONLY | O_CREAT | O_EXCL, 0644);
    assert(fd >= 0 && !fchmod(fd, 0644));
    close(fd);
    /* A file others may write is no request: nothing is changed. */
    assert(!strcmp(free_channel(), "failed") && free_channel_calls == 0);
    assert(!fchmodat(runtime.directory, "free-channel", 0600, 0));
    free_channel_result = C3X2_CODE_REPLACED;
    assert(!strcmp(free_channel(), "free") && free_channel_calls == 1);
    free_channel_result = C3X2_CODE_MISMATCH;
    assert(!strcmp(free_channel(), "anchor_mismatch") && free_channel_calls == 2);
    free_channel_result = C3X2_CODE_FAILED;
    assert(!strcmp(free_channel(), "failed") && free_channel_calls == 3);
    assert(!unlinkat(runtime.directory, "free-channel", 0));
    assert(!symlinkat("/dev/null", runtime.directory, "free-channel"));
    assert(!strcmp(free_channel(), "failed") && free_channel_calls == 3);
    assert(!unlinkat(runtime.directory, "free-channel", 0));
    close(runtime.directory);
    runtime.directory = -1;
    assert(!rmdir(temporary));
}

int main(void)
{
    test_free_channel_option();
    test_stream_settings_replace_only_a_video_start();
    test_unit_addresses();
    test_loop_sleeps_while_idle();
    run_unit("20");
    run_unit("21");
    run_unit("20#2");
    puts("am_local_hook: ordered prepare, exact init/ACK, close and replacement guards "
         "for units 20, 21 and 20#2 PASS");
    return 0;
}

/* Synthetic AV peer and encoder contracts. */
#define _GNU_SOURCE
#include <assert.h>
#include <stdlib.h>
#include "../media/av_owner.c"

typedef struct { GObject parent; gboolean tcp, upnp; GObject *agent; } TestIce;
typedef struct { GObjectClass parent; } TestIceClass;
G_DEFINE_TYPE(TestIce, test_ice, G_TYPE_OBJECT)

static void ice_get(GObject *object, guint prop, GValue *value, GParamSpec *spec)
{
    (void)spec;
    TestIce *ice = (TestIce *)object;
    if (prop == 1) g_value_set_boolean(value, ice->tcp);
    if (prop == 2) g_value_set_boolean(value, ice->upnp);
    if (prop == 3) g_value_set_object(value, ice->agent);
}

static void ice_set(GObject *object, guint prop, const GValue *value, GParamSpec *spec)
{
    (void)spec;
    TestIce *ice = (TestIce *)object;
    if (prop == 1) ice->tcp = g_value_get_boolean(value);
    if (prop == 2) ice->upnp = g_value_get_boolean(value);
}

static void ice_finalize(GObject *object)
{
    g_clear_object(&((TestIce *)object)->agent);
    G_OBJECT_CLASS(test_ice_parent_class)->finalize(object);
}

static void test_ice_class_init(TestIceClass *klass)
{
    GObjectClass *object = G_OBJECT_CLASS(klass);
    object->get_property = ice_get;
    object->set_property = ice_set;
    object->finalize = ice_finalize;
    g_object_class_install_property(object, 1, g_param_spec_boolean("ice-tcp", "TCP", "TCP", TRUE, G_PARAM_READWRITE));
    g_object_class_install_property(object, 2, g_param_spec_boolean("upnp", "UPnP", "UPnP", TRUE, G_PARAM_READWRITE));
    g_object_class_install_property(object, 3, g_param_spec_object("agent", "Agent", "Agent", G_TYPE_OBJECT, G_PARAM_READABLE));
}

static void test_ice_init(TestIce *ice) { ice->tcp = ice->upnp = TRUE; }

typedef struct {
    GstElement parent;
    GObject *ice;
    char *stun, *turn;
    GstWebRTCSessionDescription *remote;
    GstWebRTCICEConnectionState connection;
    unsigned turn_calls;
    gboolean fail_stop;
} TestPeer;
typedef struct { GstElementClass parent; } TestPeerClass;
G_DEFINE_TYPE(TestPeer, test_peer, GST_TYPE_ELEMENT)

static void peer_get(GObject *object, guint prop, GValue *value, GParamSpec *spec)
{
    (void)spec;
    TestPeer *peer = (TestPeer *)object;
    if (prop == 1) g_value_set_string(value, peer->stun);
    if (prop == 2) g_value_set_string(value, peer->turn);
    if (prop == 3) g_value_set_object(value, peer->ice);
    if (prop == 4) g_value_set_boxed(value, peer->remote);
    if (prop == 5) g_value_set_enum(value, peer->connection);
}

static void peer_set(GObject *object, guint prop, const GValue *value, GParamSpec *spec)
{
    (void)spec;
    TestPeer *peer = (TestPeer *)object;
    if (prop == 1) { g_free(peer->stun); peer->stun = g_value_dup_string(value); }
    if (prop == 2) { g_free(peer->turn); peer->turn = g_value_dup_string(value); }
    if (prop == 4) {
        if (peer->remote) gst_webrtc_session_description_free(peer->remote);
        peer->remote = g_value_dup_boxed(value);
    }
    if (prop == 5) peer->connection = g_value_get_enum(value);
}

static void peer_finalize(GObject *object)
{
    TestPeer *peer = (TestPeer *)object;
    g_clear_object(&peer->ice);
    g_free(peer->stun);
    g_free(peer->turn);
    if (peer->remote) gst_webrtc_session_description_free(peer->remote);
    G_OBJECT_CLASS(test_peer_parent_class)->finalize(object);
}

static gboolean add_turn(TestPeer *peer, const char *server)
{
    (void)server;
    ++peer->turn_calls;
    return TRUE;
}

static GstStateChangeReturn peer_state(GstElement *element, GstStateChange transition)
{
    if (((TestPeer *)element)->fail_stop && transition == GST_STATE_CHANGE_READY_TO_NULL)
        return GST_STATE_CHANGE_FAILURE;
    return GST_ELEMENT_CLASS(test_peer_parent_class)->change_state(element, transition);
}

static void test_peer_class_init(TestPeerClass *klass)
{
    GObjectClass *object = G_OBJECT_CLASS(klass);
    object->get_property = peer_get;
    object->set_property = peer_set;
    object->finalize = peer_finalize;
    GST_ELEMENT_CLASS(klass)->change_state = peer_state;
    g_object_class_install_property(object, 1, g_param_spec_string("stun-server", "STUN", "STUN", NULL, G_PARAM_READWRITE));
    g_object_class_install_property(object, 2, g_param_spec_string("turn-server", "TURN", "TURN", NULL, G_PARAM_READWRITE));
    g_object_class_install_property(object, 3, g_param_spec_object("ice-agent", "ICE", "ICE", G_TYPE_OBJECT, G_PARAM_READABLE));
    g_object_class_install_property(object, 4, g_param_spec_boxed("remote-description", "Remote", "Remote", GST_TYPE_WEBRTC_SESSION_DESCRIPTION, G_PARAM_READWRITE));
    g_object_class_install_property(object, 5, g_param_spec_enum("ice-connection-state", "State", "State", GST_TYPE_WEBRTC_ICE_CONNECTION_STATE, GST_WEBRTC_ICE_CONNECTION_STATE_NEW, G_PARAM_READWRITE));
    g_signal_new("on-negotiation-needed", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL, G_TYPE_NONE, 0);
    g_signal_new("on-ice-candidate", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL, G_TYPE_NONE, 2, G_TYPE_UINT, G_TYPE_STRING);
    g_signal_new_class_handler("add-turn-server", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST,
                              G_CALLBACK(add_turn), NULL, NULL, NULL, G_TYPE_BOOLEAN, 1, G_TYPE_STRING);
    gst_element_class_set_static_metadata(GST_ELEMENT_CLASS(klass), "Peer test stand-in", "Generic", "Ownership only; no media or network", "C3X2 tests");
}

static void test_peer_init(TestPeer *peer)
{
    peer->ice = g_object_new(test_ice_get_type(), NULL);
    ((TestIce *)peer->ice)->agent = g_object_new(test_ice_get_type(), NULL);
}

static const char *const CAP1 = "11111111111111111111111111111111";
static const char *const CAP2 = "22222222222222222222222222222222";
static const char *const OWN1 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
static const char *const OWN2 = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
static const char *const EPOCH = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";
static const char *const INSTANCE = "cccccccccccccccccccccccccccccccc";
static const char *const SDP = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=peer fixture\r\nt=0 0\r\n";
static const char *const ICE = "candidate:fixture 1 UDP 2130706431 127.0.0.1 5555 typ host";
static unsigned dispatched, globally_published, delayed_calls;
static GstPromise *delayed;
static int am;

#ifndef TEST_JSON_ADAPTER
static int jsonbuf_to_jsonmsg(const char *text, void **out)
{ *out = json_valid(text, strlen(text)) ? g_strdup(text) : NULL; return *out ? 0 : 1; }
static int jsonmsg_to_jsonbuf(void *message, char **text, int pretty)
{ (void)pretty; *text = g_strdup(message); return 0; }
static void free_json_msg(void **message) { g_clear_pointer(message, g_free); }
#endif
static void (*check_field)(void *, const char *, const char *);
static void (*check_encoder)(void);

static void publish_global(void *mqtt, const char *topic, void *message, int qos, void *cb, void *data)
{ (void)mqtt; (void)topic; (void)message; (void)qos; (void)cb; (void)data; ++globally_published; }

static void native_publish_json(const char *topic, const char *text)
{
    void *message = NULL;
    assert(!native_parse(text, &message));
    mqtt_publish(NULL, topic, message, 0, NULL, NULL);
    native_free(&message);
}

static int first_subscriber(void *data, void **message, const char *topic)
{
    (void)data;
    ++dispatched;
    char *text = NULL;
    assert(!native_serialize(*message, &text, 0));
    assert(strstr(text, "webrtc.setRemote"));
    char field[49153];
    const char *key = !strcmp(topic, "webrtc.setRemoteSdp") ? "sdp" : "candidate";
    assert(c3x2_json_text(text, strlen(text), key, field, sizeof field));
    if (check_field) check_field(*message, key, field);
    g_free(text);
    if (!strcmp(topic, "webrtc.setRemoteSdp"))
        native_publish_json("webrtc.setRemoteSdp.reply", "{\"jsonrpc\":\"2.0\",\"id\":\"test\",\"result\":{}}");
    native_free(message);
    return 1;
}

static void file(const char *name, const char *text)
{
    char *path = g_build_filename(owner.base, name, NULL);
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0600);
    assert(fd >= 0 && !fchmod(fd, 0600));
    assert(write(fd, text, strlen(text)) == (ssize_t)strlen(text));
    close(fd);
    g_free(path);
}

static void capture_marker(const char *id, gboolean incoming, const char *entrance,
                            gboolean confirmed)
{
    char text[512];
    snprintf(text, sizeof text, "{\"native_capture_id\":\"%s\",\"instance\":\"%s\",\"pid\":%ld,\"entrance\":\"%s\",\"target_confirmed\":%s,\"mode\":\"%s\",\"kind\":\"%s\",\"what77_request_id\":0}",
             id, INSTANCE, (long)getpid(), entrance, confirmed ? "true" : "false",
             incoming ? "call" : "view", incoming ? "incoming" : "view");
    file("local-am-capture", text);
}

static void prepare_target(const char *id, gboolean incoming, const char *entrance,
                            gboolean confirmed)
{
    capture_marker(id, incoming, entrance, confirmed);
    char text[128];
    snprintf(text, sizeof text, "{\"command\":\"prepare\",\"native_capture_id\":\"%s\"}", id);
    command(text, strlen(text));
}

static void prepare(const char *id, gboolean incoming)
{
    prepare_target(id, incoming, "20", TRUE);
}

static struct identity identity(const char *id, const char *capture, long generation)
{
    struct identity result = {.generation = generation};
    snprintf(result.owner, sizeof result.owner, "%s", id);
    snprintf(result.epoch, sizeof result.epoch, "%s", EPOCH);
    snprintf(result.capture, sizeof result.capture, "%s", capture);
    return result;
}

static char *envelope(const char *name, const struct identity *id, const char *tail)
{
    return g_strdup_printf("{\"command\":\"%s\",\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%ld,\"native_capture_id\":\"%s\"%s}",
                            name, id->owner, id->epoch, id->generation, id->capture, tail ? tail : "");
}

static void bind_owner(const struct identity *id)
{
    char *text = envelope("bind", id, NULL);
    file("local-am-owner", text);
    command(text, strlen(text));
    g_free(text);
    assert(owner.active->bound && identity_equal(&owner.active->id, id));
}

static GstElement *new_peer(void)
{
    GstElement *peer = gst_element_factory_make("webrtcbin", "webrtcbin");
    assert(peer);
    c3x2_av_owner_register(peer, "webrtcbin");
    return peer;
}

static char *take(const char *name)
{
    tick(NULL);
    char *text = g_malloc(C3X2_AV_OWNER_PACKET_MAX + 1);
    ssize_t size = recv(am, text, C3X2_AV_OWNER_PACKET_MAX, MSG_DONTWAIT);
    assert(size > 0);
    text[size] = 0;
    char got[32];
    assert(c3x2_json_text(text, size, "event", got, sizeof got));
    if (strcmp(got, name)) fprintf(stderr, "expected %s, got %s\n", name, got);
    assert(!strcmp(got, name));
    return text;
}

static void no_event(void)
{
    tick(NULL);
    char text[16];
    assert(recv(am, text, sizeof text, MSG_DONTWAIT) < 0 && errno == EAGAIN);
}

static void begin(void)
{
    char template[] = "/tmp/c3x2-av-owner-XXXXXX";
    char *base = mkdtemp(template);
    assert(base);
    c3x2_av_owner_init(base);
    /* The lease is read again on a change of its file, never on a timer. */
    assert(owner.enabled && lease_cache.watch.active);
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0, pair));
    owner.fd = pair[0]; am = pair[1]; owner.am_pid = getpid();
    snprintf(owner.instance, sizeof owner.instance, "%s", INSTANCE);
    native_parse = jsonbuf_to_jsonmsg;
    native_serialize = jsonmsg_to_jsonbuf;
    native_free = free_json_msg;
    real_publish = publish_global;
    owner.subscriber = first_subscriber;
    dispatched = globally_published = delayed_calls = 0;
}

static void finish(void)
{
    disconnect_am();
    tick(NULL);
    close(am);
    capture_unref(owner.active);
    capture_unref(owner.latest);
    owner.active = owner.latest = NULL;
    char *capture = g_build_filename(owner.base, "local-am-capture", NULL);
    char *lease = g_build_filename(owner.base, "local-am-owner", NULL);
    unlink(capture); unlink(lease); rmdir(owner.base);
    g_free(capture); g_free(lease); g_free(owner.base);
    owner.base = NULL; owner.enabled = FALSE; owner.consumed[0] = 0;
    c3x2_watch_close(&lease_cache.watch);
    if (owner.source) { g_source_destroy(owner.source); g_source_unref(owner.source); owner.source = NULL; }
    if (owner.context) { g_main_context_unref(owner.context); owner.context = NULL; }
    g_rec_mutex_clear(&owner.lock);
}

static GMainContext *ext_context;
static const char *ext_client;
static int ext_mode;
static void *ext_data;
static int ext_mqtt;

static void *firmware_init_ext(GMainContext *context, const char *client, int mode, void *data)
{
    ext_context = context;
    ext_client = client;
    ext_mode = mode;
    ext_data = data;
    return &ext_mqtt;
}

static void test_extended_mqtt_init_owns_the_context(void)
{
    begin();
    GMainContext *context = g_main_context_new();
    int data = 42;
    real_init_ext = firmware_init_ext;
    assert(init_mqtt_ext(context, "av-first", 7, &data) == &ext_mqtt);
    assert(ext_context == context && !strcmp(ext_client, "av-first"));
    assert(ext_mode == 7 && ext_data == &data);
    assert(owner.mqtt == &ext_mqtt && owner.native_data == &data);
    assert(owner.context == context && owner.source);
    finish();
    g_main_context_unref(context);
}

static void emit_offer(GstElement *peer, void *data)
{
    (void)peer; (void)data;
    native_publish_json("MONITOR", "{\"jsonrpc\":\"2.0\",\"method\":\"webrtc.onSdp\",\"params\":[{\"type\":\"offer\",\"sdp\":\"v=0\\r\\n\"}]}");
}

static void emit_ice(GstElement *peer, guint mline, char *candidate, void *data)
{
    (void)peer; (void)data;
    char text[4096];
    snprintf(text, sizeof text, "{\"jsonrpc\":\"2.0\",\"method\":\"webrtc.onIce\",\"params\":[{\"candidate\":\"%s\",\"mLineIndex\":%u}]}", candidate, mline);
    native_publish_json("MONITOR", text);
}

static GstPadProbeReturn emit_buffer(GstPad *pad, GstPadProbeInfo *info, gpointer data)
{
    (void)pad; (void)info; (void)data;
    native_publish_json("MONITOR", "{\"jsonrpc\":\"2.0\",\"method\":\"webrtc.onBufferTrigger\",\"params\":{},\"sender\":\"media\"}");
    return GST_PAD_PROBE_REMOVE;
}

static GstFlowReturn consume(GstPad *pad, GstObject *parent, GstBuffer *buffer)
{
    (void)pad; (void)parent;
    gst_buffer_unref(buffer);
    return GST_FLOW_OK;
}

static void emit_incoming(GstElement *peer, GstPad *pad, gpointer data)
{
    (void)peer; (void)pad; (void)data;
    native_publish_json("MONITOR", "{\"jsonrpc\":\"2.0\",\"method\":\"webrtc.onIncomingStream\",\"params\":{},\"sender\":\"media\"}");
}

static void peer_pad_callbacks(GstElement *peer)
{
    g_signal_connect(peer, "pad-added", G_CALLBACK(emit_incoming), NULL);
    GstPad *sink = gst_pad_new("sink_fixture", GST_PAD_SINK);
    GstPad *source = gst_pad_new("source_fixture", GST_PAD_SRC);
    gst_pad_set_chain_function(sink, consume);
    assert(gst_element_add_pad(peer, sink));
    assert(gst_pad_link(source, sink) == GST_PAD_LINK_OK);
    gst_pad_add_probe(source, GST_PAD_PROBE_TYPE_BUFFER, emit_buffer, NULL, NULL);
    assert(gst_pad_set_active(source, TRUE) && gst_pad_set_active(sink, TRUE));
    assert(gst_pad_push_event(source, gst_event_new_stream_start("fixture")));
    GstSegment segment;
    gst_segment_init(&segment, GST_FORMAT_TIME);
    assert(gst_pad_push_event(source, gst_event_new_segment(&segment)));
    assert(gst_pad_push(source, gst_buffer_new()) == GST_FLOW_OK);
    gst_pad_set_active(source, FALSE); gst_pad_set_active(sink, FALSE);
    gst_pad_unlink(source, sink);
    gst_object_unref(source);
}

static void test_late_ring_adoption_and_local_network(void)
{
    begin();
    prepare(CAP1, TRUE);
    GstElement *peer = new_peer();
    assert(valid(owner.latest) && !owner.latest->bound);
    g_signal_connect(peer, "on-negotiation-needed", G_CALLBACK(emit_offer), NULL);
    g_signal_connect(peer, "on-ice-candidate", G_CALLBACK(emit_ice), NULL);
    g_signal_emit_by_name(peer, "on-negotiation-needed");
    g_signal_emit_by_name(peer, "on-ice-candidate", 0u, ICE);
    g_signal_emit_by_name(peer, "on-ice-candidate", 0u, "candidate:v6 1 UDP 1 2001:db8::1 5555 typ host");
    g_signal_emit_by_name(peer, "on-ice-candidate", 0u, "candidate:tcp 1 TCP 1 127.0.0.1 5555 typ host tcptype passive");
    assert(globally_published == 4 && owner.active->early.length == 2);
    no_event();
    peer_pad_callbacks(peer);
    assert(globally_published == 5); /* Pending Incoming stays on its own path. */
    char *text = take("buffer");
    assert(strstr(text, "webrtc.onBufferTrigger") && strstr(text, "\"message\":{") && !strstr(text, "owner_id")); g_free(text);
    struct identity id = identity(OWN1, CAP1, 1);
    bind_owner(&id);
    g_free(take("bound"));
    text = take("offer");
    assert(strstr(text, OWN1) && strstr(text, CAP1)); g_free(text);
    text = take("ice"); assert(strstr(text, "\"mline\":0")); g_free(text);

    TestPeer *test = (TestPeer *)peer;
    assert(!((TestIce *)test->ice)->tcp && !((TestIce *)((TestIce *)test->ice)->agent)->upnp);
    g_object_set(peer, "stun-server", "stun://example.invalid:3478", "turn-server", "turn://example.invalid:3478", NULL);
    assert(!test->stun && !test->turn);
    gboolean result = TRUE;
    g_signal_emit_by_name(peer, "add-turn-server", "turn://example.invalid:3478", &result);
    assert(!result && !test->turn_calls);
    assert(!canonical_sdp("v=0\r\na=candidate:remote 1 UDP 10 example.invalid 3478 typ host\r\n"));
    assert(!canonical_sdp("v=0\r\na=candidate:remote 1 UDP 10 127.0.0.1 3478 typ relay\r\n"));

    struct identity stale = id; ++stale.generation;
    text = envelope("close", &stale, NULL); command(text, strlen(text)); g_free(text);
    assert(!owner.active->retired);
    text = envelope("close", &id, NULL); command(text, strlen(text)); g_free(text);
    g_free(take("retired"));
    assert(gst_element_is_locked_state(peer));
    gst_object_unref(peer);
    finish();
}

static void apply_remote(GstElement *peer, const char *text, GstWebRTCSDPType type)
{
    GstSDPMessage *message = NULL;
    assert(gst_sdp_message_new(&message) == GST_SDP_OK);
    assert(gst_sdp_message_parse_buffer((const guint8 *)text, strlen(text), message) == GST_SDP_OK);
    GstWebRTCSessionDescription *description = gst_webrtc_session_description_new(type, message);
    g_object_set(peer, "remote-description", description, NULL);
    gst_webrtc_session_description_free(description);
}

static void remote_command(const struct identity *id, const char *method, const char *params)
{
    assert(params[0] == '{' && params[strlen(params) - 1] == '}');
    char *tail = g_strdup_printf(",\"message\":{\"jsonrpc\":\"2.0\",\"id\":\"test\",\"method\":\"%s\",%.*s}",
                                 method, (int)strlen(params) - 2, params + 1);
    char *text = envelope("message", id, tail);
    command(text, strlen(text));
    g_free(text); g_free(tail);
}

static void delayed_changed(GstPromise *promise, gpointer data)
{
    (void)data;
    ++delayed_calls;
    gst_promise_unref(promise);
}

static void create_delayed(GstElement *peer, gpointer data)
{
    (void)peer; (void)data;
    delayed = gst_promise_new_with_change_func(delayed_changed, NULL, NULL);
}

static void test_applied_evidence_and_retired_callbacks(void)
{
    begin();
    prepare(CAP1, FALSE);
    GstElement *first = new_peer();
    struct identity id = identity(OWN1, CAP1, 1);
    bind_owner(&id); g_free(take("bound"));
    char quoted[1024] = "{\"type\":\"offer\",\"sdp\":";
    size_t at = json_quote(quoted, strlen(quoted), sizeof quoted - 2, SDP);
    strcpy(quoted + at, "}");
    remote_command(&id, "webrtc.setRemoteSdp", quoted);
    assert(dispatched == 1 && owner.active->remote_pending && !owner.active->remote_applied);
    g_free(take("reply"));
    no_event();
    apply_remote(first, "v=0\r\ns=different\r\n", GST_WEBRTC_SDP_TYPE_OFFER);
    assert(!owner.active->remote_applied); no_event();
    apply_remote(first, SDP, GST_WEBRTC_SDP_TYPE_OFFER);
    assert(owner.active->remote_applied);
    g_free(take("remote_applied"));
    char ice[4096];
    snprintf(ice, sizeof ice, "{\"candidate\":\"%s\",\"mLineIndex\":0}", ICE);
    remote_command(&id, "webrtc.setRemoteIce", ice);
    assert(dispatched == 2 && !owner.active->retired);
    g_object_set(first, "ice-connection-state", GST_WEBRTC_ICE_CONNECTION_STATE_CHECKING, NULL);
    no_event();
    assert(!owner.active->retired); /* Progress must not close AM's core. */
    g_object_set(first, "ice-connection-state", GST_WEBRTC_ICE_CONNECTION_STATE_CONNECTED, NULL);
    char *connection = take("connected");
    assert(strstr(connection, "\"connected\":true")); g_free(connection);
    g_object_set(first, "ice-connection-state", GST_WEBRTC_ICE_CONNECTION_STATE_DISCONNECTED, NULL);
    connection = take("connected");
    assert(strstr(connection, "\"connected\":false")); g_free(connection);
    g_signal_connect(first, "on-negotiation-needed", G_CALLBACK(create_delayed), NULL);
    g_signal_emit_by_name(first, "on-negotiation-needed");
    assert(delayed);

    prepare(CAP2, FALSE);
    GstElement *second = new_peer();
    struct identity next = identity(OWN2, CAP2, 2);
    bind_owner(&next);
    g_free(take("failed")); g_free(take("bound"));
    char *retired = take("retired"); assert(strstr(retired, CAP1)); g_free(retired);
    assert(gst_element_is_locked_state(first) && !gst_element_is_locked_state(second));
    gst_promise_reply(delayed, NULL); delayed = NULL;
    assert(!delayed_calls && !owner.active->remote_applied && !globally_published);
    apply_remote(first, SDP, GST_WEBRTC_SDP_TYPE_ANSWER);
    no_event();
    char *text = envelope("close", &id, NULL); command(text, strlen(text)); g_free(text);
    assert(!owner.active->retired);

    /* A public/global command may not touch even this exact currently-owned
     * peer. The first subscriber is not entered before retirement. */
    void *message = NULL;
    assert(!native_parse("{\"jsonrpc\":\"2.0\",\"id\":\"foreign\",\"method\":\"webrtc.setRemoteIce\",\"params\":{}}", &message));
    assert(subscribed(NULL, &message, "webrtc.setRemoteIce") == 1 && !message);
    assert(dispatched == 2 && owner.active->retired);
    text = take("failed"); assert(strstr(text, "ownership_lost")); g_free(text);
    g_free(take("retired"));
    assert(gst_element_is_locked_state(second));
    gst_object_unref(first); gst_object_unref(second);
    finish();
}

static void test_remote_sdp_without_notify(void)
{
    begin();
    prepare(CAP1, FALSE);
    GstElement *peer = new_peer();
    struct identity id = identity(OWN1, CAP1, 1);
    bind_owner(&id); g_free(take("bound"));
    char quoted[1024] = "{\"type\":\"offer\",\"sdp\":";
    size_t at = json_quote(quoted, strlen(quoted), sizeof quoted - 2, SDP);
    strcpy(quoted + at, "}");
    remote_command(&id, "webrtc.setRemoteSdp", quoted);
    g_free(take("reply"));
    g_object_freeze_notify(G_OBJECT(peer));
    apply_remote(peer, SDP, GST_WEBRTC_SDP_TYPE_OFFER);
    assert(owner.active->remote_pending && !owner.active->remote_applied);
    g_usleep(110000);
    tick(NULL);
    assert(owner.active->remote_applied && !owner.active->remote_pending);
    g_free(take("remote_applied"));
    g_object_thaw_notify(G_OBJECT(peer));
    no_event(); /* A late notify cannot apply the same SDP twice. */
    gst_object_unref(peer);
    finish();
}

static void test_prepared_peer_takes_no_server_before_bind(void)
{
    for (unsigned incoming = 0; incoming < 2; ++incoming) {
        begin();
        prepare(CAP1, incoming);
        GstElement *peer = new_peer();
        TestPeer *test = (TestPeer *)peer;
        g_object_set(peer, "stun-server", "stun://example.invalid:3478",
                     "turn-server", "turn://example.invalid:3478", NULL);
        gboolean added = FALSE;
        g_signal_emit_by_name(peer, "add-turn-server", "turn://example.invalid:3478", &added);
        assert(!test->stun && !test->turn && !added && !test->turn_calls);
        struct identity id = identity(OWN1, CAP1, 1);
        bind_owner(&id);
        g_free(take("bound"));
        gst_object_unref(peer);
        finish();
    }
}

static void test_unowned_peer_and_lease_disconnect(void)
{
    begin();
    GstElement *unowned = new_peer();
    assert(!*owner.latest->id.capture);
    g_object_set(unowned, "stun-server", "stun://example.invalid:3478", NULL);
    assert(((TestPeer *)unowned)->stun);
    gboolean result = FALSE;
    g_signal_emit_by_name(unowned, "add-turn-server", "turn://example.invalid:3478", &result);
    assert(result && ((TestPeer *)unowned)->turn_calls == 1);
    void *message = NULL;
    assert(!native_parse("{\"jsonrpc\":\"2.0\",\"id\":\"test\",\"method\":\"webrtc.setRemoteIce\",\"candidate\":\"candidate:fixture 1 UDP 1 127.0.0.1 5555 typ host\",\"mLineIndex\":0}", &message));
    assert(subscribed(NULL, &message, "webrtc.setRemoteIce") == 1 && dispatched == 1);
    prepare(CAP1, TRUE);
    struct identity id = identity(OWN1, CAP1, 1);
    bind_owner(&id); g_free(take("bound"));
    assert(!owner.active->ever_peer); /* Cannot late-adopt an arbitrary peer. */
    GstElement *owned = new_peer();
    assert(valid(owner.active));
    struct identity changed = identity(OWN2, CAP1, 2);
    char *text = envelope("bind", &changed, NULL);
    file("local-am-owner", text); g_free(text);
    assert(!valid(owner.active)); /* Recheck lease in callback, before tick. */
    text = take("failed"); assert(strstr(text, "owner_lease_changed")); g_free(text);
    g_free(take("retired"));
    assert(gst_element_is_locked_state(owned) && !gst_element_is_locked_state(unowned));
    gst_object_unref(unowned); gst_object_unref(owned);
    finish();

    begin(); prepare(CAP2, FALSE);
    GstElement *peer = new_peer();
    id = identity(OWN2, CAP2, 2); bind_owner(&id); g_free(take("bound"));
    close(am); am = -1; tick(NULL);
    assert(owner.fd == -1 && owner.active->retired && gst_element_is_locked_state(peer));
    assert(owner.active->quiesced);
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0, pair));
    owner.fd = pair[0]; am = pair[1]; owner.am_pid = getpid();
    char hello[128];
    snprintf(hello, sizeof hello, "{\"command\":\"hello\",\"instance\":\"%s\"}", INSTANCE);
    command(hello, strlen(hello));
    text = take("retired"); assert(strstr(text, CAP2) && strstr(text, OWN2)); g_free(text);
    assert(!valid(owner.active)); /* Reconnect reports the stop, never reopens. */
    gst_object_unref(peer); finish();
}

static void test_private_commands_run_on_the_context(void)
{
    begin(); prepare(CAP1, FALSE);
    GstElement *peer = new_peer();
    GMainContext *context = g_main_context_new();
    attach_context(context);
    struct identity id = identity(OWN1, CAP1, 1);
    char *text = envelope("bind", &id, NULL);
    file("local-am-owner", text);
    assert(send(am, text, strlen(text), 0) == (ssize_t)strlen(text));
    g_free(text);
    g_source_set_ready_time(owner.source, 0);
    g_main_context_iteration(NULL, FALSE);
    assert(!owner.active->bound);
    assert(g_main_context_iteration(context, FALSE));
    assert(owner.active->bound);
    g_free(take("bound"));
    gst_object_unref(peer);
    finish(); g_main_context_unref(context);
}

static void test_close_before_factory_waits_for_real_peer_retirement(void)
{
    begin(); prepare(CAP1, FALSE);
    struct identity id = identity(OWN1, CAP1, 1);
    bind_owner(&id); g_free(take("bound"));
    char *text = envelope("close", &id, NULL);
    command(text, strlen(text)); g_free(text);
    assert(owner.active->retired && !owner.active->quiesced);
    no_event();
    GstElement *peer = new_peer();
    assert(owner.latest == owner.active && owner.active->retired);
    assert(!gst_element_is_locked_state(peer));
    assert(!owner.active->quiesced); /* No retirement event before stop. */
    g_free(take("retired"));
    assert(owner.active->quiesced && gst_element_is_locked_state(peer));
    gst_object_unref(peer);
    finish();
}

static void test_failed_state_stop_cannot_release_am_barrier(void)
{
    begin(); prepare(CAP1, FALSE);
    GstElement *peer = new_peer();
    struct identity id = identity(OWN1, CAP1, 1);
    bind_owner(&id); g_free(take("bound"));
    assert(gst_element_set_state(peer, GST_STATE_READY) == GST_STATE_CHANGE_SUCCESS);
    ((TestPeer *)peer)->fail_stop = TRUE;
    char *text = envelope("close", &id, NULL);
    command(text, strlen(text)); g_free(text);
    no_event();
    assert(owner.active->retired && !owner.active->quiesced && owner.stops.length == 1);
    GstState state;
    gst_element_get_state(peer, &state, NULL, 0);
    assert(state == GST_STATE_READY);
    ((TestPeer *)peer)->fail_stop = FALSE;
    g_free(take("retired"));
    gst_element_get_state(peer, &state, NULL, 0);
    assert(state == GST_STATE_NULL && owner.active->quiesced);
    gst_object_unref(peer);
    finish();
}

static void test_incoming_target_is_confirmed_only_after_the_factory(void)
{
    begin(); prepare_target(CAP1, TRUE, "", FALSE);
    GstElement *peer = new_peer();
    struct capture *capture = owner.active;
    assert(capture && capture == owner.latest && !capture->target_confirmed && !capture->bound);
    assert(((TestIce *)((TestPeer *)peer)->ice)->tcp);
    assert(((TestIce *)((TestIce *)((TestPeer *)peer)->ice)->agent)->upnp);
    g_signal_connect(peer, "on-negotiation-needed", G_CALLBACK(emit_offer), NULL);
    g_signal_emit_by_name(peer, "on-negotiation-needed");
    assert(globally_published == 1 && capture->early.length == 1);
    peer_pad_callbacks(peer);
    assert(globally_published == 2); /* Incoming is left alone; Buffer is private once. */
    g_free(take("buffer"));

    struct identity id = identity(OWN1, CAP1, 1);
    char *text = envelope("bind", &id, NULL);
    file("local-am-owner", text);
    command(text, strlen(text)); g_free(text);
    no_event();
    assert(!capture->bound && !capture->target_confirmed);
    remote_command(&id, "webrtc.setRemoteIce", "{\"candidate\":\"candidate:fixture 1 UDP 1 127.0.0.1 5555 typ host\",\"mLineIndex\":0}");
    assert(!dispatched && !capture->bound);

    prepare_target(CAP1, TRUE, "20", TRUE);
    bind_owner(&id);
    assert(owner.active == capture && owner.latest == capture && capture->ever_peer);
    assert(capture->bound && capture->target_confirmed);
    assert(!((TestIce *)((TestPeer *)peer)->ice)->tcp);
    g_free(take("bound"));
    text = take("offer"); assert(strstr(text, CAP1) && strstr(text, OWN1)); g_free(text);
    no_event(); /* Promotion never replays Buffer or pending Incoming. */
    gst_object_unref(peer);
    finish();
}

static void test_unknown_target_remains_untouched_after_global_control_or_foreign_caller(void)
{
    for (unsigned foreign = 0; foreign < 2; ++foreign) {
        begin(); prepare_target(CAP1, TRUE, "", FALSE);
        GstElement *peer = new_peer();
        assert(gst_element_set_state(peer, GST_STATE_READY) == GST_STATE_CHANGE_SUCCESS);
        g_signal_connect(peer, "on-negotiation-needed", G_CALLBACK(emit_offer), NULL);
        if (foreign) {
            /* Every outdoor unit is a target; a station address is not. */
            capture_marker(CAP1, TRUE, "11", TRUE);
        } else {
            void *message = NULL;
            assert(!native_parse("{\"jsonrpc\":\"2.0\",\"id\":\"other\",\"method\":\"webrtc.setRemoteIce\",\"candidate\":\"candidate:fixture 1 UDP 1 127.0.0.1 5555 typ host\",\"mLineIndex\":0}", &message));
            assert(subscribed(NULL, &message, "webrtc.setRemoteIce") == 1 && !message);
            assert(dispatched == 1);
        }
        g_free(take("failed"));
        assert(owner.active->retired && !owner.active->bound && !owner.active->quiesced);
        assert(!gst_element_is_locked_state(peer));
        GstState state;
        gst_element_get_state(peer, &state, NULL, 0);
        assert(state == GST_STATE_READY);
        g_signal_emit_by_name(peer, "on-negotiation-needed");
        assert(globally_published == 1 && !owner.active->early.length);
        capture_marker(CAP1, TRUE, "20", TRUE);
        struct identity id = identity(OWN1, CAP1, 1);
        char *text = envelope("bind", &id, NULL);
        file("local-am-owner", text); command(text, strlen(text)); g_free(text);
        assert(!owner.active->bound); /* Cannot reclaim an abandoned observer. */
        no_event();
        gst_element_set_state(peer, GST_STATE_NULL); /* Ordinary owner's cleanup. */
        gst_object_unref(peer);
        finish();
    }
}

static unsigned timers_fired;

static gboolean timer_fired(gpointer data)
{
    (void)data;
    ++timers_fired;
    return G_SOURCE_REMOVE;
}

/* Runs the loop for ms of real time; returns how often the adapter ran. */
static guint64 run_for(GMainContext *context, unsigned ms)
{
    guint64 before = owner.dispatches;
    unsigned fired = timers_fired;
    GSource *timer = g_timeout_source_new(ms);
    g_source_set_callback(timer, timer_fired, NULL, NULL);
    g_source_attach(timer, context);
    while (timers_fired == fired)
        g_main_context_iteration(context, TRUE);
    g_source_unref(timer);
    return owner.dispatches - before;
}

static gpointer other_output(gpointer data)
{
    g_rec_mutex_lock(&owner.lock);
    assert(output(data));
    g_rec_mutex_unlock(&owner.lock);
    return NULL;
}

static void test_loop_sleeps_while_idle(void)
{
    begin();
    GMainContext *context = g_main_context_new();
    attach_context(context);
    guint64 start = owner.dispatches;
    assert(g_main_context_iteration(context, FALSE) && owner.dispatches == start + 1);
    /* Connected and no capture: no timer at all. */
    assert(g_source_get_ready_time(owner.source) == -1);
    assert(run_for(context, 300) == 0); /* The 25 ms timer ran 12 times here. */
    /* A packet runs it at once, in the same receive buffer. */
    char *buffer = receive_buffer;
    assert(buffer);
    const char noop[] = "{\"command\":\"noop\"}";
    assert(send(am, noop, strlen(noop), 0) == (ssize_t)strlen(noop));
    assert(g_main_context_iteration(context, FALSE) && owner.dispatches == start + 2);
    assert(receive_buffer == buffer && owner.fd >= 0);
    assert(g_source_get_ready_time(owner.source) == -1);
    /* An event queued on another thread is sent on the next iteration. */
    GThread *thread = g_thread_new("other", other_output, "{\"event\":\"test\"}");
    g_thread_join(thread);
    assert(g_source_get_ready_time(owner.source) == 0);
    assert(g_main_context_iteration(context, FALSE) && owner.dispatches == start + 3);
    char text[64];
    assert(recv(am, text, sizeof text, MSG_DONTWAIT) == 16 && !memcmp(text, "{\"event\":\"test\"}", 16));
    /* An open capture follows its marker file on the tick. */
    prepare(CAP1, FALSE);
    tick(NULL);
    gint64 left = g_source_get_ready_time(owner.source) - g_get_monotonic_time();
    assert(owner.active && left > 0 && left <= TICK_US);
    char *marker = g_build_filename(owner.base, "local-am-capture", NULL);
    unlink(marker);
    g_free(marker);
    guint64 before = owner.dispatches;
    while (!owner.active->retired)
        g_main_context_iteration(context, TRUE);
    assert(owner.dispatches - before <= 2);
    char *failed = take("failed");
    assert(strstr(failed, "capture_withdrawn"));
    g_free(failed);
    assert(g_source_get_ready_time(owner.source) == -1 && run_for(context, 100) == 0);
    finish();
    g_main_context_unref(context);
}

static void test_reconnect_backs_off_until_hello(void)
{
    begin();
    GMainContext *context = g_main_context_new();
    attach_context(context);
    disconnect_am();
    close(am);
    owner.reconnect_delay = 0;
    gint64 expected = TICK_US;
    for (unsigned attempt = 0; attempt < 9; ++attempt) {
        owner.reconnect_at = 0; /* As if the last delay had passed. */
        gint64 before = g_get_monotonic_time();
        tick(NULL);
        assert(owner.fd < 0);
        assert(owner.reconnect_at >= before + expected &&
               owner.reconnect_at <= g_get_monotonic_time() + expected);
        assert(g_source_get_ready_time(owner.source) == owner.reconnect_at);
        expected = MIN(expected * 2, RECONNECT_MAX_US);
    }
    assert(owner.reconnect_delay == RECONNECT_MAX_US);
    gint64 due = owner.reconnect_at;
    tick(NULL); /* Not before its time. */
    assert(owner.fd < 0 && owner.reconnect_at == due);
    /* AM listens: the next attempt connects and waits for its hello. */
    struct sockaddr_un address;
    socklen_t size = c3x2_am_address(&address, owner.base, "av");
    int listener = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    assert(size && listener >= 0 && !bind(listener, (struct sockaddr *)&address, size) &&
           !listen(listener, 2));
    owner.reconnect_at = 0;
    tick(NULL);
    assert(owner.fd >= 0 && !*owner.instance && owner.reconnect_delay == RECONNECT_MAX_US);
    assert(g_source_get_ready_time(owner.source) == owner.hello_deadline);
    am = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    assert(am >= 0);
    char text[256], hello[128];
    ssize_t got = recv(am, text, sizeof text - 1, MSG_DONTWAIT);
    assert(got > 0);
    text[got] = 0;
    assert(strstr(text, "\"event\":\"hello\""));
    snprintf(hello, sizeof hello, "{\"command\":\"hello\",\"instance\":\"%s\"}", INSTANCE);
    assert(send(am, hello, strlen(hello), 0) == (ssize_t)strlen(hello));
    tick(NULL);
    assert(!strcmp(owner.instance, INSTANCE) && !owner.reconnect_delay && !owner.reconnect_at);
    assert(g_source_get_ready_time(owner.source) == -1);
    /* Losing AM after a hello retries at once. */
    close(am);
    tick(NULL);
    assert(owner.fd < 0 && g_source_get_ready_time(owner.source) == 0);
    tick(NULL);
    assert(owner.fd >= 0 && owner.reconnect_delay == 2 * TICK_US);
    am = accept4(listener, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    assert(am >= 0);
    close(listener);
    finish();
    g_main_context_unref(context);
}

static GstPadProbeReturn photo_fixture(GstPad *pad, GstPadProbeInfo *info, gpointer data)
{
    (void)pad; (void)info;
    unsigned *count = data;
    ++*count;
    if (*count <= 20) return GST_PAD_PROBE_DROP;
    return *count == 21 ? GST_PAD_PROBE_OK : GST_PAD_PROBE_REMOVE;
}

static unsigned written;
static GstFlowReturn count_photo(GstPad *pad, GstObject *parent, GstBuffer *buffer)
{
    written++;
    return consume(pad, parent, buffer);
}

static void test_photo_delay(void)
{
    begin();
    GstElement *valve = g_object_new(test_peer_get_type(), "name", PHOTO_SOURCE, NULL);
    GstPad *source = gst_pad_new("src", GST_PAD_SRC);
    GstPad *sink = gst_pad_new("sink", GST_PAD_SINK);
    assert(gst_element_add_pad(valve, source));
    gst_pad_set_chain_function(sink, count_photo);
    assert(gst_pad_link(source, sink) == GST_PAD_LINK_OK);
    assert(gst_pad_set_active(source, TRUE) && gst_pad_set_active(sink, TRUE));
    assert(gst_pad_push_event(source, gst_event_new_stream_start("photo")));
    GstSegment segment;
    gst_segment_init(&segment, GST_FORMAT_TIME);
    assert(gst_pad_push_event(source, gst_event_new_segment(&segment)));
    char *path = g_build_filename(owner.base, "photo-delay.json", NULL);
    assert(!photo_skip(source, PHOTO_CALLER));
    for (unsigned seconds = 0; seconds <= 5; seconds++) {
        FILE *file = fopen(path, "w");
        assert(file && !fchmod(fileno(file), 0600));
        fprintf(file, "{\"seconds\":%u}", seconds);
        assert(!fclose(file));
        assert(!photo_skip(source, PHOTO_CALLER + 4));
        unsigned skip = photo_skip(source, PHOTO_CALLER);
        if (!seconds || seconds == 5) {
            assert(!skip);
            continue;
        }
        assert(skip == seconds * 25 - 20);
        unsigned count = 0;
        written = 0;
        assert(delayed_photo(source, photo_fixture, &count, NULL, skip));
        for (unsigned i = 0; i < seconds * 25; i++)
            assert(gst_pad_push(source, gst_buffer_new()) == GST_FLOW_OK);
        assert(count == 20 && !written);
        assert(gst_pad_push(source, gst_buffer_new()) == GST_FLOW_OK);
        assert(count == 21 && written == 1);
        assert(gst_pad_push(source, gst_buffer_new()) == GST_FLOW_OK);
        assert(count == 22);
    }
    unlink(path);
    g_free(path);
    gst_pad_set_active(source, FALSE);
    gst_pad_set_active(sink, FALSE);
    gst_pad_unlink(source, sink);
    gst_object_unref(sink);
    gst_object_unref(valve);
    finish();
}


typedef struct { GstElement parent; int qp; guint gop; } TestEncoder;
typedef struct { GstElementClass parent; } TestEncoderClass;
G_DEFINE_TYPE(TestEncoder, test_encoder, GST_TYPE_ELEMENT)

static void encoder_get(GObject *object, guint prop, GValue *value, GParamSpec *spec)
{
    (void)spec;
    TestEncoder *enc = (TestEncoder *)object;
    if (prop == 1) g_value_set_int(value, enc->qp);
    if (prop == 2) g_value_set_uint(value, enc->gop);
}

static void encoder_set(GObject *object, guint prop, const GValue *value, GParamSpec *spec)
{
    (void)spec;
    TestEncoder *enc = (TestEncoder *)object;
    if (prop == 1) enc->qp = g_value_get_int(value);
    if (prop == 2) enc->gop = g_value_get_uint(value);
}

static void test_encoder_init(TestEncoder *enc) { enc->qp = 48; enc->gop = 30; }
static void test_encoder_class_init(TestEncoderClass *klass)
{
    GObjectClass *object = G_OBJECT_CLASS(klass);
    object->get_property = encoder_get;
    object->set_property = encoder_set;
    g_object_class_install_property(object, 1, g_param_spec_int("qp-max", "QP", "QP", 0, 51, 48, G_PARAM_READWRITE));
    g_object_class_install_property(object, 2, g_param_spec_uint("gop", "GOP", "GOP", 1, 100, 30, G_PARAM_READWRITE));
    gst_element_class_set_static_metadata(GST_ELEMENT_CLASS(klass), "Encoder stand-in", "Generic", "Properties only", "C3X2 tests");
}

static void test_encoders(void)
{
    begin();
    file("encoder.json", "{\"gop\":8,\"qp\":38,\"quality\":93}");
    assert(gst_element_register(NULL, "mpph264enc", GST_RANK_NONE, test_encoder_get_type()));
    for (int i = 0; i < 3; i++) {
        if (i == 1) prepare(CAP1, FALSE);
        const char *name = i == 1 ? "h264-enc" : "h264-enc-1";
        GstElement *el = gst_element_factory_make("mpph264enc", name);
        assert(el);
        c3x2_av_owner_register(el, name);
        g_object_set(el, "gop", 15u, NULL);
        TestEncoder *enc = (TestEncoder *)el;
        assert(enc->qp == (i == 2 ? 38 : 48));
        assert(enc->gop == (i == 2 ? 8 : 15));
        gst_object_unref(el);
    }
    if (check_encoder) check_encoder();
    char *path = g_build_filename(owner.base, "encoder.json", NULL);
    unlink(path); g_free(path);
    finish();
}

static void test_luma(void)
{
    begin(); prepare(CAP1, TRUE);
    GstElement *meter = g_object_new(test_peer_get_type(), "name", "getluma", NULL);
    c3x2_av_owner_register(meter, "getluma");
    GstBus *bus = gst_bus_new();
    gst_element_set_bus(meter, bus);
    prepare(CAP2, TRUE);
    for (int i = 0; i < 2; i++) {
        GstStructure *st = gst_structure_new("GstVideoGetLuma", "luma-average",
                                             G_TYPE_DOUBLE, i ? 1.5 : 0.36791, NULL);
        GstMessage *msg = gst_message_new_element(GST_OBJECT(meter), st);
        assert(gst_element_post_message(meter, msg));
        assert(gst_bus_pop(bus) == msg);
        gst_message_unref(msg);
        char text[160], id[33];
        size_t n;
        long value;
        assert(private_json("picture-luma.json", text, sizeof text, &n));
        assert(c3x2_json_text(text, n, "native_capture_id", id, sizeof id) && !strcmp(id, CAP1));
        assert(json_int(text, n, "luma", &value) && value == 367910);
    }
    gst_element_set_bus(meter, NULL);
    gst_object_unref(bus);
    gst_object_unref(meter);
    char *path = g_build_filename(owner.base, "picture-luma.json", NULL);
    unlink(path); g_free(path);
    finish();
}

static int run_contract(int argc, char **argv)
{
    gst_init(&argc, &argv);
    assert(gst_element_register(NULL, "webrtcbin", GST_RANK_NONE, test_peer_get_type()));
    test_encoders();
    test_luma();
    test_photo_delay();
    test_extended_mqtt_init_owns_the_context();
    test_late_ring_adoption_and_local_network();
    test_applied_evidence_and_retired_callbacks();
    test_remote_sdp_without_notify();
    test_prepared_peer_takes_no_server_before_bind();
    test_unowned_peer_and_lease_disconnect();
    test_private_commands_run_on_the_context();
    test_close_before_factory_waits_for_real_peer_retirement();
    test_failed_state_stop_cannot_release_am_barrier();
    test_incoming_target_is_confirmed_only_after_the_factory();
    test_unknown_target_remains_untouched_after_global_control_or_foreign_caller();
    test_loop_sleeps_while_idle();
    test_reconnect_backs_off_until_hello();
    puts("AV ownership, applied SDP, stale callback and local ICE contracts passed");
    return 0;
}

#ifndef TEST_JSON_ADAPTER
int main(int argc, char **argv)
{
    return run_contract(argc, argv);
}
#endif

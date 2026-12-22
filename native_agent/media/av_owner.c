/* Scopes media callbacks to the peer of the session they belong to.
 * The adapter builds no media pipeline of its own and keeps no
 * authentication state. */
#define _GNU_SOURCE
#include "av_owner.h"
#include "../call/am_address.h"
#include "../call/unit_address.h"
#include "../src/private_files.h"

#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <gobject/gvaluecollector.h>
#include <gst/sdp/sdp.h>
#define GST_USE_UNSTABLE_API
#include <gst/webrtc/webrtc.h>
#include <signal.h>
#include <stdbool.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define EVENT_COUNT 64u
#define EVENT_BYTES (256u * 1024u)
/* The loop runs on socket activity and on a wake from the hooks below. A
 * timer runs only for a deadline (hello, reconnect) or while a capture is
 * open or a peer stop is pending: the files and peer state those follow
 * change without any event of ours. Reconnects back off from TICK_US to
 * RECONNECT_MAX_US and start again from TICK_US after a hello. */
#define TICK_US (25 * G_TIME_SPAN_MILLISECOND)
#define RECONNECT_MAX_US (2 * G_TIME_SPAN_SECOND)

/* src/json.c is shared without the agent's MQTT client header, whose
 * publish function differs from the one this process links. */
extern bool json_valid(const char *, size_t);
extern bool json_string(const char *, size_t, const char *const *, char *, size_t);
extern bool json_raw(const char *, size_t, const char *, const char **, size_t *);
extern bool json_int(const char *, size_t, const char *, long *);
extern size_t json_quote(char *, size_t, size_t, const char *);

typedef int (*native_subscriber_fn)(void *, void **, const char *);
typedef void *(*native_init_fn)(GMainContext *, const char *, void *);
typedef void *(*native_init_ext_fn)(GMainContext *, const char *, int, void *);
typedef void (*native_register_fn)(void *, native_subscriber_fn);
typedef void (*native_publish_fn)(void *, const char *, void *, int, void *, void *);
typedef int (*native_parse_fn)(const char *, void **);
typedef int (*native_serialize_fn)(void *, char **, int);
typedef void (*native_free_fn)(void **);
typedef gulong (*connect_fn)(gpointer, const gchar *, GCallback, gpointer,
                            GClosureNotify, GConnectFlags);
typedef GstPromise *(*promise_fn)(GstPromiseChangeFunc, gpointer, GDestroyNotify);
typedef gulong (*probe_fn)(GstPad *, GstPadProbeType, GstPadProbeCallback,
                           gpointer, GDestroyNotify);

struct identity { char owner[33], epoch[33], capture[33]; long generation; };

struct capture {
    gint refs;
    GWeakRef peer;
    gboolean peer_alive, ever_peer, bound, retired, quiesced, retirement_reported, stop_peer;
    gboolean remote_applied, remote_pending;
    gboolean target_confirmed;
    struct identity id;
    char kind[16];
    char remote_type[8];
    char *remote_sdp;
    GQueue early;
    gsize early_bytes;
};

struct scope { struct capture *capture; struct scope *previous; gboolean private_rpc; };
static _Thread_local struct scope *callback_scope;

static struct {
    GRecMutex lock;
    gboolean enabled;
    char *base;
    int fd;
    pid_t am_pid;
    gint64 hello_deadline;
    char instance[33], consumed[33];
    GMainContext *context;
    GSource *source;
    gpointer watch;
    int watched;
    gint64 reconnect_at, reconnect_delay;
    guint64 dispatches;
    struct capture *active, *latest;
    GQueue output;
    GQueue stops;
    gsize output_bytes;
    void *mqtt, *native_data;
    native_subscriber_fn subscriber;
} owner = {.fd = -1};

/* One receive buffer, allocated on first use and kept; used only in tick(). */
static char *receive_buffer;

static GQuark peer_quark;
static gsize resolved;
static native_init_fn real_init;
static native_init_ext_fn real_init_ext;
static native_register_fn real_register;
static native_publish_fn real_publish;
static native_parse_fn native_parse;
static native_serialize_fn native_serialize;
static native_free_fn native_free;
static connect_fn real_connect;
static promise_fn real_promise;
static probe_fn real_probe;
static gboolean (*real_post)(GstElement *, GstMessage *);

static gboolean tick(gpointer unused);
static void wake(void);
static void remote_changed(GObject *object, GParamSpec *spec, gpointer data);
static void connection_changed(GObject *object, GParamSpec *spec, gpointer data);
static gboolean candidate_valid(const char *candidate);
static gboolean local_ice_only(GstElement *peer);

static void resolve(void)
{
    if (g_once_init_enter(&resolved)) {
        real_init = (native_init_fn)dlsym(RTLD_NEXT, "init_mqtt");
        real_init_ext = (native_init_ext_fn)dlsym(RTLD_NEXT, "init_mqtt_ext");
        real_register = (native_register_fn)dlsym(RTLD_NEXT, "mqtt_register_subscribe_callback");
        real_publish = (native_publish_fn)dlsym(RTLD_NEXT, "mqtt_publish");
        native_parse = (native_parse_fn)dlsym(RTLD_NEXT, "jsonbuf_to_jsonmsg");
        native_serialize = (native_serialize_fn)dlsym(RTLD_NEXT, "jsonmsg_to_jsonbuf");
        native_free = (native_free_fn)dlsym(RTLD_NEXT, "free_json_msg");
        real_connect = (connect_fn)dlsym(RTLD_NEXT, "g_signal_connect_data");
        real_promise = (promise_fn)dlsym(RTLD_NEXT, "gst_promise_new_with_change_func");
        real_post = (gboolean (*)(GstElement *, GstMessage *))dlsym(RTLD_NEXT, "gst_element_post_message");
        real_probe = (probe_fn)dlsym(RTLD_NEXT, "gst_pad_add_probe");
        g_once_init_leave(&resolved, 1);
    }
}

static gboolean identity_read(const char *text, size_t size, struct identity *out)
{
    return c3x2_json_text(text, size, "owner_id", out->owner, sizeof out->owner) && c3x2_hex_id(out->owner) &&
           c3x2_json_text(text, size, "epoch", out->epoch, sizeof out->epoch) && c3x2_hex_id(out->epoch) &&
           c3x2_json_text(text, size, "native_capture_id", out->capture, sizeof out->capture) && c3x2_hex_id(out->capture) &&
           json_int(text, size, "generation", &out->generation) && out->generation > 0;
}

static gboolean identity_equal(const struct identity *a, const struct identity *b)
{
    return a->generation == b->generation && !strcmp(a->owner, b->owner) &&
           !strcmp(a->epoch, b->epoch) && !strcmp(a->capture, b->capture);
}

static gboolean private_json(const char *name, char *text, size_t cap, size_t *size)
{
    char path[320];
    return owner.base && snprintf(path, sizeof path, "%s/%s", owner.base, name) < (int)sizeof path &&
           c3x2_private_read(AT_FDCWD, path, text, cap, size);
}

/* The bound owner's lease, local-am-owner, read again only after the file
 * changed. Callbacks on several threads check it. */
static struct {
    GMutex lock;
    struct c3x2_watch watch;
    gboolean loaded, ok;
    struct identity id;
} lease_cache;

static gboolean lease_matches(const struct identity *want)
{
    char text[1024];
    size_t size;
    g_mutex_lock(&lease_cache.lock);
    if (c3x2_watch_changed(&lease_cache.watch) || !lease_cache.loaded) {
        lease_cache.ok = private_json("local-am-owner", text, sizeof text, &size) &&
                         identity_read(text, size, &lease_cache.id);
        lease_cache.loaded = TRUE;
    }
    gboolean result = lease_cache.ok && identity_equal(want, &lease_cache.id);
    g_mutex_unlock(&lease_cache.lock);
    return result;
}

static struct capture *capture_ref(struct capture *capture)
{
    if (capture)
        g_atomic_int_inc(&capture->refs);
    return capture;
}

static void capture_unref(gpointer data)
{
    struct capture *capture = data;
    if (!capture || !g_atomic_int_dec_and_test(&capture->refs))
        return;
    g_weak_ref_clear(&capture->peer);
    g_queue_clear_full(&capture->early, g_free);
    g_free(capture->remote_sdp);
    g_free(capture);
}

static struct capture *capture_new(void)
{
    struct capture *capture = g_new0(struct capture, 1);
    capture->refs = 1;
    g_weak_ref_init(&capture->peer, NULL);
    return capture;
}

/* lock held; all strings in output are ours, never a native struct layout. */
static gboolean output(const char *text)
{
    gsize size = strlen(text);
    if (size > C3X2_AV_OWNER_PACKET_MAX || owner.output.length >= EVENT_COUNT ||
        owner.output_bytes + size > EVENT_BYTES)
        return FALSE;
    g_queue_push_tail(&owner.output, g_strdup(text));
    owner.output_bytes += size;
    wake();
    return TRUE;
}

static gboolean event(struct capture *capture, const char *body, gboolean early)
{
    if (!capture || !*capture->id.capture || owner.fd < 0 || !*owner.instance)
        return FALSE;
    if (early && !capture->bound) {
        gsize size = strlen(body);
        if (capture->early.length >= EVENT_COUNT || capture->early_bytes + size > EVENT_BYTES)
            return FALSE;
        g_queue_push_tail(&capture->early, g_strdup(body));
        capture->early_bytes += size;
        return TRUE;
    }
    char *text;
    if (capture->bound)
        text = g_strdup_printf("{\"native_capture_id\":\"%s\",\"owner_id\":\"%s\",\"epoch\":\"%s\",\"generation\":%ld,%s}",
                               capture->id.capture, capture->id.owner, capture->id.epoch,
                               capture->id.generation, body);
    else
        text = g_strdup_printf("{\"native_capture_id\":\"%s\",%s}", capture->id.capture, body);
    gboolean ok = output(text);
    g_free(text);
    return ok;
}

static void quiesced(struct capture *capture)
{
    if (!capture || !capture->ever_peer || !*capture->id.capture)
        return;
    capture->quiesced = TRUE;
    if (!capture->retirement_reported)
        capture->retirement_reported = event(capture, "\"event\":\"retired\"", FALSE);
}

static void retire(struct capture *capture, const char *error)
{
    if (!capture || capture->retired)
        return;
    if (*capture->id.capture) {
        char body[160];
        if (error)
            snprintf(body, sizeof body, "\"event\":\"failed\",\"error\":\"%s\"", error);
        if (error)
            (void)event(capture, body, FALSE);
        /* An early incoming tag has no target or local controller authority.
         * Withdrawing that observation must leave the peer running. */
        capture->stop_peer = capture->bound && capture->peer_alive;
        if (capture->stop_peer) {
            g_queue_push_tail(&owner.stops, capture_ref(capture));
            wake();
        }
    }
    capture->retired = TRUE;
    g_queue_clear_full(&capture->early, g_free);
    capture->early_bytes = 0;
    if (!capture->peer_alive)
        quiesced(capture);
}

static gboolean valid(struct capture *capture)
{
    return capture && capture->peer_alive && !capture->retired && owner.latest == capture &&
           (!*capture->id.capture || (owner.fd >= 0 && *owner.instance &&
            (!capture->bound || lease_matches(&capture->id))));
}

static gboolean invoke_original(struct capture *capture)
{
    if (!capture)
        return FALSE;
    if (capture->bound)
        return valid(capture);
    /* An unbound capture changes nothing. An old one must never act on a
     * newer peer of ours. */
    return !owner.latest || !owner.latest->bound || owner.latest == capture;
}

static void scope_enter(struct scope *scope, struct capture *capture, gboolean private_rpc)
{
    *scope = (struct scope){capture, callback_scope, private_rpc};
    callback_scope = scope;
}

static void scope_leave(struct scope *scope) { callback_scope = scope->previous; }

/* Only public GObject/GStreamer configuration is used. On the locally
 * prepared peer these properties and actions stay disabled; other peers
 * keep their configuration. */
static struct capture *observed_peer(gpointer instance)
{
    struct capture *capture = owner.enabled && peer_quark && G_IS_OBJECT(instance) ?
                              g_object_get_qdata(G_OBJECT(instance), peer_quark) : NULL;
    return capture && *capture->id.capture ? capture : NULL;
}

static gboolean local_ice_only(GstElement *peer)
{
    GObject *ice = NULL, *nice = NULL;
    GObjectClass *klass = G_OBJECT_GET_CLASS(peer);
    if (!g_object_class_find_property(klass, "stun-server") ||
        !g_object_class_find_property(klass, "turn-server") ||
        !g_object_class_find_property(klass, "ice-agent"))
        return FALSE;
    GValue null_string = G_VALUE_INIT;
    g_value_init(&null_string, G_TYPE_STRING);
    g_value_set_string(&null_string, NULL);
    g_object_set_property(G_OBJECT(peer), "stun-server", &null_string);
    g_object_set_property(G_OBJECT(peer), "turn-server", &null_string);
    g_value_unset(&null_string);
    g_object_get(peer, "ice-agent", &ice, NULL);
    if (!ice)
        return FALSE;
    gboolean safe = g_object_class_find_property(G_OBJECT_GET_CLASS(ice), "ice-tcp") &&
                    g_object_class_find_property(G_OBJECT_GET_CLASS(ice), "agent");
    if (safe) {
        g_object_set(ice, "ice-tcp", FALSE, NULL);
        g_object_get(ice, "agent", &nice, NULL);
        safe = nice && g_object_class_find_property(G_OBJECT_GET_CLASS(nice), "upnp");
    }
    if (safe)
        g_object_set(nice, "upnp", FALSE, NULL);
    if (nice)
        g_object_unref(nice);
    g_object_unref(ice);
    return safe;
}

static gboolean uses_local_ice(const struct capture *capture)
{
    /* AM prepares a view only after the local owner has authorized it, and a
     * ring only while Home Assistant receives the calls. The factory can run
     * before the bind packet. */
    return capture->bound ||
           (!capture->retired &&
            (!strcmp(capture->kind, "incoming") ||
             (capture->target_confirmed &&
              (!strcmp(capture->kind, "view") || !strcmp(capture->kind, "home")))));
}

void g_object_set(gpointer instance, const gchar *first_property, ...)
{
    va_list arguments;
    va_start(arguments, first_property);
    struct capture *capture = observed_peer(instance);
    if (!capture) {
        g_object_set_valist(instance, first_property, arguments);
        va_end(arguments);
        return;
    }
    g_object_freeze_notify(instance);
    for (const char *name = first_property; name; name = va_arg(arguments, const char *)) {
        GParamSpec *spec = g_object_class_find_property(G_OBJECT_GET_CLASS(instance), name);
        if (!spec)
            break;
        GValue value = G_VALUE_INIT;
        char *error = NULL;
        G_VALUE_COLLECT_INIT(&value, G_PARAM_SPEC_VALUE_TYPE(spec), arguments, 0, &error);
        if (error) {
            g_free(error);
            break;
        }
        gboolean server = !strcmp(name, "stun-server") || !strcmp(name, "turn-server");
        if (!server || !uses_local_ice(capture))
            g_object_set_property(instance, name, &value);
        g_value_unset(&value);
    }
    g_object_thaw_notify(instance);
    va_end(arguments);
}

void g_signal_emit_by_name(gpointer instance, const gchar *signal, ...)
{
    va_list arguments;
    va_start(arguments, signal);
    struct capture *capture = observed_peer(instance);
    if (capture && uses_local_ice(capture) && !strcmp(signal, "add-turn-server")) {
        (void)va_arg(arguments, const char *);
        gboolean *result = va_arg(arguments, gboolean *);
        if (result)
            *result = FALSE;
    } else {
        guint id;
        GQuark detail;
        if (g_signal_parse_name(signal, G_OBJECT_TYPE(instance), &id, &detail, TRUE))
            g_signal_emit_valist(instance, id, detail, arguments);
    }
    va_end(arguments);
}

static void peer_gone(gpointer data, GObject *unused)
{
    (void)unused;
    struct capture *capture = data;
    g_rec_mutex_lock(&owner.lock);
    capture->peer_alive = FALSE;
    capture->stop_peer = FALSE;
    retire(capture, NULL);
    quiesced(capture);
    g_rec_mutex_unlock(&owner.lock);
    capture_unref(capture);
}

static gboolean preparation(char capture[33], char kind[16], gboolean *confirmed)
{
    char text[1024], instance[33], entrance[C3X2_UNIT_ADDRESS_MAX + 1], mode[8];
    const char *target;
    size_t size, target_size;
    long pid;
    if (owner.fd < 0 || !*owner.instance ||
        !private_json("local-am-capture", text, sizeof text, &size) ||
        !c3x2_json_text(text, size, "native_capture_id", capture, 33) || !c3x2_hex_id(capture) ||
        !c3x2_json_text(text, size, "instance", instance, sizeof instance) || strcmp(instance, owner.instance) ||
        !json_int(text, size, "pid", &pid) || pid != owner.am_pid ||
        !c3x2_json_text(text, size, "entrance", entrance, sizeof entrance) ||
        !c3x2_json_text(text, size, "mode", mode, sizeof mode) ||
        !c3x2_json_text(text, size, "kind", kind, 16) ||
        !json_raw(text, size, "target_confirmed", &target, &target_size))
        return FALSE;
    if (target_size == 4 && !memcmp(target, "true", 4))
        *confirmed = TRUE;
    else if (target_size == 5 && !memcmp(target, "false", 5))
        *confirmed = FALSE;
    else
        return FALSE;
    gboolean incoming = !strcmp(mode, "call") && !strcmp(kind, "incoming");
    gboolean view = !strcmp(mode, "view") && !strcmp(kind, "view");
    gboolean home = !strcmp(mode, "home") && !strcmp(kind, "home");
    return (*confirmed && c3x2_unit_address(entrance) && (incoming || view)) ||
           (*confirmed && !strcmp(entrance, "0") && home) ||
           (!*confirmed && !*entrance && incoming);
}

/* Associate a meter with its creation, never with a later camera session. */
static void tag_meter(GstElement *element)
{
    char id[33], kind[16];
    gboolean confirmed;
    if (g_object_get_data(G_OBJECT(element), "c3x2-meter"))
        return;
    g_rec_mutex_lock(&owner.lock);
    if (preparation(id, kind, &confirmed) && strcmp(kind, "home"))
        g_object_set_data_full(G_OBJECT(element), "c3x2-meter", g_strdup(id), g_free);
    g_rec_mutex_unlock(&owner.lock);
}

static void record_meter(GstElement *element, const GstStructure *message)
{
    const char *id = g_object_get_data(G_OBJECT(element), "c3x2-meter");
    double mean;
    if (!id || !message || !gst_structure_has_name(message, "GstVideoGetLuma") ||
        !gst_structure_get_double(message, "luma-average", &mean) ||
        !(mean >= 0 && mean <= 1))
        return;
    char text[128], path[320], tmp[320];
    int n = snprintf(text, sizeof text, "{\"native_capture_id\":\"%s\",\"luma\":%u}",
                     id, (unsigned)(mean * 1000000.0 + 0.5));
    snprintf(path, sizeof path, "%s/picture-luma.json", owner.base);
    snprintf(tmp, sizeof tmp, "%s/.picture-luma-XXXXXX", owner.base);
    int fd = g_mkstemp_full(tmp, O_WRONLY | O_CLOEXEC, 0600);
    if (fd < 0)
        return;
    gboolean ok = write(fd, text, n) == n;
    if (close(fd) || !ok || rename(tmp, path))
        unlink(tmp);
}

static struct capture *prepared_capture(void)
{
    char capture[33], kind[16];
    gboolean confirmed;
    if (!preparation(capture, kind, &confirmed))
        return NULL;
    if (owner.active && !strcmp(owner.active->id.capture, capture))
        return owner.active->ever_peer ? NULL : owner.active;
    if (!strcmp(owner.consumed, capture))
        return NULL;
    if (owner.active && !owner.active->retired)
        retire(owner.active, "capture_replaced");
    capture_unref(owner.active);
    owner.active = capture_new();
    snprintf(owner.active->id.capture, sizeof owner.active->id.capture, "%s", capture);
    snprintf(owner.active->kind, sizeof owner.active->kind, "%s", kind);
    owner.active->target_confirmed = confirmed;
    return owner.active;
}

static void closure_capture_free(gpointer data, GClosure *unused)
{
    (void)unused;
    capture_unref(data);
}

/* Only change properties advertised by the actual encoder. */
static void encoder_integer(GObject *object, const char *name, int value)
{
    GParamSpec *spec = g_object_class_find_property(G_OBJECT_GET_CLASS(object), name);
    if (!spec || (spec->flags & G_PARAM_READWRITE) != G_PARAM_READWRITE ||
        (spec->flags & G_PARAM_CONSTRUCT_ONLY))
        return;
    if (G_IS_PARAM_SPEC_INT(spec)) {
        GParamSpecInt *range = G_PARAM_SPEC_INT(spec);
        gint current;
        g_object_get(object, name, &current, NULL);
        if (value >= range->minimum && value <= range->maximum && value != current)
            g_object_set(object, name, value, NULL);
    } else if (G_IS_PARAM_SPEC_UINT(spec)) {
        GParamSpecUInt *range = G_PARAM_SPEC_UINT(spec);
        guint current, wanted = (guint)value;
        g_object_get(object, name, &current, NULL);
        if (wanted >= range->minimum && wanted <= range->maximum && wanted != current)
            g_object_set(object, name, wanted, NULL);
    }
}

/* Sets the wanted GOP when the encoder's GOP is first changed, then stops listening. */
static void encoder_gop(GObject *object, GParamSpec *spec, gpointer data)
{
    if (spec) g_signal_handlers_disconnect_by_func(object, encoder_gop, data);
    int wanted = GPOINTER_TO_INT(data);
    if (wanted >= 1 && wanted <= 30)
        encoder_integer(object, "gop", wanted);
}

static void encoder_options(GstElement *element, const gchar *name)
{
    gboolean jpeg = !g_strcmp0(name, "encoder_jpeg");
    if ((!jpeg && g_strcmp0(name, "h264-enc-1")) ||
        g_object_get_data(G_OBJECT(element), "c3x2-encoder"))
        return;
    GstElementFactory *factory = gst_element_get_factory(element);
    if (!factory || g_strcmp0(gst_plugin_feature_get_name(GST_PLUGIN_FEATURE(factory)),
                               jpeg ? "jpegenc" : "mpph264enc"))
        return;
    char text[96];
    size_t size;
    long quality, qp, gop;
    if (!private_json("encoder.json", text, sizeof text, &size))
        return;
    if (jpeg) {
        if (json_int(text, size, "quality", &quality) && quality >= 50 && quality <= 95)
            encoder_integer(G_OBJECT(element), "quality", (int)quality);
        return;
    }
    char capture[33], kind[16];
    gboolean confirmed;
    g_rec_mutex_lock(&owner.lock);
    gboolean local = preparation(capture, kind, &confirmed) && strcmp(kind, "home");
    g_rec_mutex_unlock(&owner.lock);
    if (!local)
        return;
    g_object_set_data(G_OBJECT(element), "c3x2-encoder", GINT_TO_POINTER(1));
    if (json_int(text, size, "qp", &qp) && qp >= 24 && qp <= 48)
        encoder_integer(G_OBJECT(element), "qp-max", (int)qp);
    if (json_int(text, size, "gop", &gop) && gop >= 1 && gop <= 30) {
        g_signal_connect(element, "notify::gop", G_CALLBACK(encoder_gop), GINT_TO_POINTER((int)gop));
    }
}

void c3x2_av_owner_register(GstElement *element, const gchar *name)
{
    if (owner.enabled && element)
        encoder_options(element, name);
    if (owner.enabled && element && !g_strcmp0(name, "getluma"))
        tag_meter(element);
    if (!owner.enabled || !element || g_strcmp0(name, "webrtcbin"))
        return;
    resolve();
    g_rec_mutex_lock(&owner.lock);
    if (!peer_quark)
        peer_quark = g_quark_from_static_string("c3x2-av-peer-owner");
    if (g_object_get_qdata(G_OBJECT(element), peer_quark)) {
        g_rec_mutex_unlock(&owner.lock);
        return;
    }
    /* A matching display name on an unrelated element is not a peer. */
    GstElementFactory *factory = gst_element_get_factory(element);
    if (!factory || g_strcmp0(gst_plugin_feature_get_name(GST_PLUGIN_FEATURE(factory)), "webrtcbin")) {
        g_rec_mutex_unlock(&owner.lock);
        return;
    }
    struct capture *capture = prepared_capture();
    capture = capture ? capture_ref(capture) : capture_new();
    capture->peer_alive = capture->ever_peer = TRUE;
    g_weak_ref_set(&capture->peer, G_OBJECT(element));
    if (*capture->id.capture)
        snprintf(owner.consumed, sizeof owner.consumed, "%s", capture->id.capture);
    capture_unref(owner.latest);
    owner.latest = capture_ref(capture);
    g_object_set_qdata_full(G_OBJECT(element), peer_quark, capture_ref(capture), capture_unref);
    g_object_weak_ref(G_OBJECT(element), peer_gone, capture_ref(capture));
    if (capture->bound && !local_ice_only(element))
        retire(capture, "local_ice_unavailable");
    if (capture->bound && capture->retired && !capture->stop_peer) {
        /* The call may have already been started when AM closes a prepared
         * capture. Its late factory instance remains fenced, never unowned. */
        capture->stop_peer = TRUE;
        g_queue_push_tail(&owner.stops, capture_ref(capture));
    }
    /* A new latest peer or capture is checked by the next tick. */
    wake();
    if (real_connect) {
        real_connect(element, "notify::remote-description", G_CALLBACK(remote_changed),
                     capture_ref(capture), closure_capture_free, 0);
        real_connect(element, "notify::ice-connection-state", G_CALLBACK(connection_changed),
                     capture_ref(capture), closure_capture_free, 0);
    }
    g_rec_mutex_unlock(&owner.lock);
    capture_unref(capture);
}

void c3x2_av_owner_init(const char *base)
{
    struct stat info;
    if (!base || base[0] != '/' || strlen(base) > 240 || lstat(base, &info) ||
        !S_ISDIR(info.st_mode) || info.st_uid != geteuid() || (info.st_mode & 0077) || owner.enabled)
        return;
    resolve();
    g_rec_mutex_init(&owner.lock);
    owner.base = g_strdup(base);
    c3x2_watch_open(&lease_cache.watch, base, "local-am-owner");
    lease_cache.loaded = FALSE;
    owner.enabled = TRUE;
}

static char *canonical_sdp(const char *text)
{
    size_t size = strlen(text);
    if (size > C3X2_AV_OWNER_SDP_MAX || (strncmp(text, "v=0\r\n", 5) && strncmp(text, "v=0\n", 4)))
        return NULL;
    for (const unsigned char *p = (const unsigned char *)text; *p; ++p)
        if ((*p < 32 && *p != '\r' && *p != '\n' && *p != '\t') || *p > 126)
            return NULL;
    GstSDPMessage *message = NULL;
    if (gst_sdp_message_new(&message) != GST_SDP_OK)
        return NULL;
    char *result = NULL;
    if (gst_sdp_message_parse_buffer((const guint8 *)text, (guint)size, message) == GST_SDP_OK) {
        gboolean safe = TRUE;
        /* Embedded ICE must obey the same local-only rule as trickled ICE.
         * No mDNS, DNS, TCP, TURN or STUN-derived address enters libnice. */
        for (guint section = 0; section <= gst_sdp_message_medias_len(message); ++section) {
            const GstSDPMedia *media = section ? gst_sdp_message_get_media(message, section - 1) : NULL;
            guint count = media ? gst_sdp_media_attributes_len(media) : gst_sdp_message_attributes_len(message);
            for (guint i = 0; i < count; ++i) {
                const GstSDPAttribute *attribute = media ? gst_sdp_media_get_attribute(media, i) :
                                                          gst_sdp_message_get_attribute(message, i);
                if (!strcmp(attribute->key, "candidate")) {
                    char *candidate = g_strconcat("candidate:", attribute->value, NULL);
                    safe = safe && strlen(candidate) <= 2048 && candidate_valid(candidate);
                    g_free(candidate);
                }
            }
        }
        if (safe)
            result = gst_sdp_message_as_text(message);
    }
    gst_sdp_message_free(message);
    return result;
}

static gboolean text_event(struct capture *capture, const char *name, const char *key,
                            const char *value, int mline, gboolean early)
{
    char *body = g_malloc(C3X2_AV_OWNER_PACKET_MAX);
    size_t at = (size_t)snprintf(body, C3X2_AV_OWNER_PACKET_MAX,
                                "\"event\":\"%s\",\"%s\":", name, key);
    at = json_quote(body, at, C3X2_AV_OWNER_PACKET_MAX - 64, value);
    gboolean ok = at != 0;
    if (ok) {
        if (mline >= 0)
            at += (size_t)snprintf(body + at, C3X2_AV_OWNER_PACKET_MAX - at, ",\"mline\":%d", mline);
        body[at] = 0;
        ok = event(capture, body, early);
    }
    g_free(body);
    if (!ok)
        retire(capture, "event_overflow");
    return ok;
}

static void check_remote_applied(struct capture *capture, GObject *object)
{
    if (valid(capture) && capture->bound && capture->remote_pending) {
        GstWebRTCSessionDescription *description = NULL;
        g_object_get(object, "remote-description", &description, NULL);
        if (description) {
            const char *type = description->type == GST_WEBRTC_SDP_TYPE_OFFER ? "offer" :
                               description->type == GST_WEBRTC_SDP_TYPE_ANSWER ? "answer" : "";
            char *text = gst_sdp_message_as_text(description->sdp);
            if (!strcmp(type, capture->remote_type) && !g_strcmp0(text, capture->remote_sdp)) {
                capture->remote_pending = FALSE;
                capture->remote_applied = TRUE;
                (void)text_event(capture, "remote_applied", "type", type, -1, FALSE);
            }
            g_free(text);
            gst_webrtc_session_description_free(description);
        }
    }
}

static void remote_changed(GObject *object, GParamSpec *spec, gpointer data)
{
    (void)spec;
    struct capture *capture = data;
    g_rec_mutex_lock(&owner.lock);
    check_remote_applied(capture, object);
    g_rec_mutex_unlock(&owner.lock);
}

static void connection_changed(GObject *object, GParamSpec *spec, gpointer data)
{
    (void)spec;
    struct capture *capture = data;
    g_rec_mutex_lock(&owner.lock);
    if (valid(capture) && capture->bound) {
        GstWebRTCICEConnectionState state = GST_WEBRTC_ICE_CONNECTION_STATE_NEW;
        g_object_get(object, "ice-connection-state", &state, NULL);
        gboolean connected = state == GST_WEBRTC_ICE_CONNECTION_STATE_CONNECTED ||
                             state == GST_WEBRTC_ICE_CONNECTION_STATE_COMPLETED;
        /* Report a loss only for a lost connection, not for NEW or CHECKING. */
        gboolean lost = state == GST_WEBRTC_ICE_CONNECTION_STATE_DISCONNECTED ||
                        state == GST_WEBRTC_ICE_CONNECTION_STATE_FAILED ||
                        state == GST_WEBRTC_ICE_CONNECTION_STATE_CLOSED;
        if (!connected && !lost) {
            g_rec_mutex_unlock(&owner.lock);
            return;
        }
        char body[128];
        snprintf(body, sizeof body, "\"event\":\"connected\",\"connected\":%s,\"state\":%d",
                 connected ? "true" : "false", state);
        if (!event(capture, body, FALSE))
            retire(capture, "event_overflow");
    }
    g_rec_mutex_unlock(&owner.lock);
}

static gboolean parameters(const char *text, size_t size, const char **value, size_t *count)
{
    if (!json_raw(text, size, "params", value, count))
        return FALSE;
    if (*count >= 2 && **value == '[' && (*value)[*count - 1] == ']') {
        ++*value;
        *count -= 2;
        while (*count && (**value == ' ' || **value == '\n' || **value == '\t')) {
            ++*value;
            --*count;
        }
    }
    return *count > 1 && **value == '{' && json_valid(*value, *count);
}

/* Only invoked while executing the callback of this exact peer.
 * Merely observing a later global MONITOR message never grants ownership. */
static gboolean original_event(struct capture *capture, const char *topic, void *message,
                                gboolean private_rpc)
{
    if (!valid(capture) || !*capture->id.capture)
        return FALSE;
    char *text = NULL;
    if (!native_serialize || native_serialize(message, &text, 0) || !text)
        return FALSE;
    size_t size = strnlen(text, C3X2_AV_OWNER_PACKET_MAX + 1);
    gboolean handled = FALSE;
    if (size > C3X2_AV_OWNER_PACKET_MAX || !json_valid(text, size)) {
        retire(capture, "media_event_invalid");
        handled = capture->bound;
        goto done;
    }
    if (private_rpc && (!strncmp(topic, "webrtc.setRemoteSdp.", 20) ||
                        !strncmp(topic, "webrtc.setRemoteIce.", 20))) {
        char *body = g_strdup_printf("\"event\":\"reply\",\"message\":%s", text);
        gboolean sent = event(capture, body, FALSE);
        if (!sent)
            retire(capture, "event_overflow");
        g_free(body);
        handled = capture->bound || sent;
        goto done;
    }
    if (strcmp(topic, "MONITOR"))
        goto done;
    char method[96];
    if (!c3x2_json_text(text, size, "method", method, sizeof method))
        goto done;
    if (!strcmp(method, "webrtc.onBufferTrigger") || !strcmp(method, "webrtc.onIncomingStream")) {
        /* Buffer goes to our AM adapter, once. Incoming does so only for a
         * bound capture. */
        if (!capture->bound && !strcmp(method, "webrtc.onIncomingStream"))
            goto done;
        char *body = g_strdup_printf("\"event\":\"%s\",\"message\":%s",
                                     !strcmp(method, "webrtc.onBufferTrigger") ? "buffer" : "incoming", text);
        gboolean sent = event(capture, body, FALSE);
        if (!sent)
            retire(capture, "event_overflow");
        g_free(body);
        handled = capture->bound || sent;
    } else if (!strcmp(method, "webrtc.onSdp") || !strcmp(method, "webrtc.onIce")) {
        const char *params;
        size_t length;
        handled = capture->bound;
        if (!parameters(text, size, &params, &length)) {
            retire(capture, "media_event_invalid");
            goto done;
        }
        if (!strcmp(method, "webrtc.onSdp")) {
            char type[8], *sdp = g_malloc(C3X2_AV_OWNER_SDP_MAX + 1);
            if (!c3x2_json_text(params, length, "type", type, sizeof type) ||
                (strcmp(type, "offer") && strcmp(type, "answer")) ||
                !c3x2_json_text(params, length, "sdp", sdp, C3X2_AV_OWNER_SDP_MAX + 1))
                retire(capture, "station_sdp_invalid");
            else
                (void)text_event(capture, type, "sdp", sdp, -1, TRUE);
            g_free(sdp);
        } else {
            char candidate[2049];
            long mline;
            if (!c3x2_json_text(params, length, "candidate", candidate, sizeof candidate) ||
                !json_int(params, length, "mLineIndex", &mline) || mline < 0 || mline > 1)
                retire(capture, "station_ice_invalid");
            else if (candidate_valid(candidate))
                (void)text_event(capture, "ice", "candidate", candidate, (int)mline, TRUE);
            /* libnice may discover IPv6 or an unsupported transport even
             * when IPv4 is usable. Such local candidates are simply absent
             * from this LAN-only session, not a media failure. */
        }
        if (!capture->bound)
            handled = FALSE; /* Observation does not suppress SDP or ICE. */
    }
done:
    g_free(text);
    return handled;
}

static gboolean candidate_valid(const char *candidate)
{
    char foundation[33], transport[8], host[64], type[16];
    unsigned component, priority, port;
    int end = 0;
    struct in_addr address;
    for (const unsigned char *p = (const unsigned char *)candidate; *p; ++p)
        if (*p < 32 || *p > 126)
            return FALSE;
    return sscanf(candidate, "candidate:%32s %u %7s %u %63s %u typ %15s%n", foundation,
                   &component, transport, &priority, host, &port, type, &end) == 7 && end &&
           component == 1 && !g_ascii_strcasecmp(transport, "udp") && !strcmp(type, "host") &&
           port && port <= 65535 && inet_pton(AF_INET, host, &address) == 1 &&
           (!candidate[end] || candidate[end] == ' ');
}

static gboolean inject_original(struct capture *capture, const char *message, size_t size)
{
    char method[96];
    if (!valid(capture) || !capture->bound || !owner.subscriber || !native_parse ||
        !native_free || !c3x2_json_text(message, size, "method", method, sizeof method))
        return FALSE;
    /* Check the command's members, then pass it through unchanged. */
    if (!strcmp(method, "webrtc.setRemoteSdp")) {
        char type[8], *sdp = g_malloc(C3X2_AV_OWNER_SDP_MAX + 1);
        gboolean ok = !capture->remote_pending && !capture->remote_applied &&
                      c3x2_json_text(message, size, "type", type, sizeof type) &&
                      (!strcmp(type, "offer") || !strcmp(type, "answer")) &&
                      c3x2_json_text(message, size, "sdp", sdp, C3X2_AV_OWNER_SDP_MAX + 1);
        char *canonical = ok ? canonical_sdp(sdp) : NULL;
        g_free(sdp);
        if (!canonical)
            return FALSE;
        g_free(capture->remote_sdp);
        capture->remote_sdp = canonical;
        snprintf(capture->remote_type, sizeof capture->remote_type, "%s", type);
        capture->remote_pending = TRUE;
    } else if (!strcmp(method, "webrtc.setRemoteIce")) {
        char candidate[2049];
        long mline;
        if (!capture->remote_applied ||
            !c3x2_json_text(message, size, "candidate", candidate, sizeof candidate) ||
            !candidate_valid(candidate) ||
            !json_int(message, size, "mLineIndex", &mline) || mline < 0 || mline > 1)
            return FALSE;
    } else
        return FALSE;
    char *copy = g_strndup(message, size);
    void *native = NULL;
    int result = native_parse(copy, &native);
    g_free(copy);
    if (result || !native) {
        if (native)
            native_free(&native);
        return FALSE;
    }
    struct scope scope;
    scope_enter(&scope, capture, TRUE);
    /* Nonzero: the JSON is no longer ours to free. */
    result = owner.subscriber(owner.native_data, &native, method);
    scope_leave(&scope);
    if (!result && native)
        native_free(&native);
    return result != 0;
}

static void disconnect_am(void)
{
    if (owner.fd >= 0)
        close(owner.fd);
    owner.fd = -1;
    owner.am_pid = 0;
    owner.hello_deadline = 0;
    owner.instance[0] = 0;
    retire(owner.active, "call_service_disconnected");
    g_queue_clear_full(&owner.output, g_free);
    owner.output_bytes = 0;
}

static void command(const char *text, size_t size)
{
    char name[24];
    if (!json_valid(text, size) || !c3x2_json_text(text, size, "command", name, sizeof name)) {
        disconnect_am();
        return;
    }
    if (!*owner.instance) {
        char instance[33];
        if (strcmp(name, "hello") ||
            !c3x2_json_text(text, size, "instance", instance, sizeof instance) || !c3x2_hex_id(instance))
            disconnect_am();
        else {
            snprintf(owner.instance, sizeof owner.instance, "%s", instance);
            owner.reconnect_at = owner.reconnect_delay = 0;
            /* A terminal observation can be lost with the private socket.
             * Repeat only a proven retirement, never an old operation. */
            if (owner.active && owner.active->quiesced) {
                owner.active->retirement_reported = FALSE;
                quiesced(owner.active);
            }
        }
        return;
    }
    if (!strcmp(name, "prepare")) {
        char id[33];
        struct capture *capture = prepared_capture();
        if (!capture || !c3x2_json_text(text, size, "native_capture_id", id, sizeof id) ||
            strcmp(id, capture->id.capture)) {
            /* The factory may already have consumed this exact preparation
             * before its queued IPC command arrives. That is idempotent. */
            if (!owner.active || !c3x2_json_text(text, size, "native_capture_id", id, sizeof id) ||
                strcmp(id, owner.active->id.capture) || owner.active->retired)
                disconnect_am();
        }
        return;
    }
    struct identity id;
    struct capture *capture = owner.active;
    if (!capture || capture->retired || !identity_read(text, size, &id) ||
        strcmp(id.capture, capture->id.capture) || !lease_matches(&id)) {
        /* A stale command cannot terminate or retarget the current capture. */
        return;
    }
    if (!strcmp(name, "bind")) {
        char prepared[33], kind[16];
        gboolean confirmed;
        /* A peer can appear before its caller is known. A tag is observation only until
         * AM confirms the calling unit for this SAME preparation. A lease alone cannot
         * promote a pending or unrelated peer into a locally authorized session. */
        if (!preparation(prepared, kind, &confirmed) || !confirmed ||
            strcmp(prepared, capture->id.capture) || strcmp(kind, capture->kind))
            return;
        if (capture->bound && !identity_equal(&id, &capture->id))
            return;
        GstElement *peer = g_weak_ref_get(&capture->peer);
        if (peer && !local_ice_only(peer)) {
            gst_object_unref(peer);
            retire(capture, "local_ice_unavailable");
            return;
        }
        if (peer)
            gst_object_unref(peer);
        capture->target_confirmed = TRUE;
        capture->id = id;
        capture->bound = TRUE;
        if (!event(capture, "\"event\":\"bound\"", FALSE)) {
            retire(capture, "event_overflow");
            return;
        }
        char *early;
        while ((early = g_queue_pop_head(&capture->early))) {
            capture->early_bytes -= strlen(early);
            gboolean ok = event(capture, early, FALSE);
            g_free(early);
            if (!ok) {
                retire(capture, "event_overflow");
                break;
            }
        }
        return;
    }
    if (!capture->bound || !identity_equal(&id, &capture->id))
        return;
    if (!strcmp(name, "close")) {
        retire(capture, NULL);
    } else if (!strcmp(name, "message")) {
        const char *message;
        size_t length;
        if (!json_raw(text, size, "message", &message, &length) ||
            !inject_original(capture, message, length))
            retire(capture, "signalling_rejected");
    } else
        retire(capture, "invalid_command");
}

static void connect_am(void)
{
    if (!owner.subscriber || !native_parse || !native_serialize || !native_free)
        return;
    struct sockaddr_un address;
    socklen_t size = c3x2_am_address(&address, owner.base, "av");
    if (!size)
        return;
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return;
    struct ucred credentials;
    socklen_t length = sizeof credentials;
    if (connect(fd, (struct sockaddr *)&address, size) ||
        getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &credentials, &length) ||
        credentials.uid != geteuid()) {
        close(fd);
        return;
    }
    owner.fd = fd;
    owner.am_pid = credentials.pid;
    owner.hello_deadline = g_get_monotonic_time() + 2000000;
    char hello[160];
    snprintf(hello, sizeof hello,
             "{\"event\":\"hello\",\"backend\":\"original_am\",\"firmware\":\"1.2.1\","
             "\"home_call\":true,\"pid\":%ld}",
             (long)getpid());
    (void)output(hello);
}

/* lock held. */
static gint64 next_tick(gint64 now)
{
    if (owner.fd >= 0 && !g_queue_is_empty(&owner.output))
        return 0;
    gint64 next = owner.fd < 0 ? owner.reconnect_at :
                  !*owner.instance ? owner.hello_deadline : -1;
    struct capture *active = owner.active;
    if (!g_queue_is_empty(&owner.stops) || (active && !active->retired) ||
        (active && active->quiesced && !active->retirement_reported &&
         owner.fd >= 0 && *owner.instance))
        next = next < 0 ? now + TICK_US : MIN(next, now + TICK_US);
    return next;
}

/* lock held. The socket is opened and closed only in tick() and command(),
 * so the watch is brought in line at the end of tick(). */
static void reschedule(void)
{
    if (!owner.source)
        return;
    if (owner.watch && owner.watched != owner.fd) {
        g_source_remove_unix_fd(owner.source, owner.watch);
        owner.watch = NULL;
    }
    if (owner.fd >= 0 && !owner.watch) {
        owner.watch = g_source_add_unix_fd(owner.source, owner.fd, G_IO_IN | G_IO_HUP | G_IO_ERR);
        owner.watched = owner.fd;
    }
    g_source_set_ready_time(owner.source, next_tick(g_get_monotonic_time()));
}

/* lock held. State changed outside tick(), possibly on another thread. */
static void wake(void)
{
    if (owner.source)
        g_source_set_ready_time(owner.source, 0);
}

static gboolean tick(gpointer unused)
{
    (void)unused;
    g_rec_mutex_lock(&owner.lock);
    if (owner.fd < 0 && g_get_monotonic_time() >= owner.reconnect_at) {
        gint64 delay = owner.reconnect_delay ? owner.reconnect_delay : TICK_US;
        connect_am();
        /* Counted until AM's hello, which resets it (see command()). */
        owner.reconnect_at = g_get_monotonic_time() + delay;
        owner.reconnect_delay = MIN(delay * 2, RECONNECT_MAX_US);
    }
    if (owner.fd >= 0 && !*owner.instance && g_get_monotonic_time() >= owner.hello_deadline)
        disconnect_am();
    if (owner.fd >= 0 && !receive_buffer)
        receive_buffer = g_malloc(C3X2_AV_OWNER_PACKET_MAX + 1);
    for (unsigned count = 0; count < 32 && owner.fd >= 0; ++count) {
        char *packet = receive_buffer;
        ssize_t size = recv(owner.fd, packet, C3X2_AV_OWNER_PACKET_MAX, MSG_DONTWAIT | MSG_TRUNC);
        if (size < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
            break;
        if (size <= 0 || size > C3X2_AV_OWNER_PACKET_MAX) {
            disconnect_am();
            break;
        }
        packet[size] = 0;
        command(packet, (size_t)size);
    }
    /* Poll the peer's remote-description property on its own main context
     * rather than relying on a notify signal; an exact SDP match is required
     * before AM may forward the owner's ICE candidates. */
    static gint64 last_remote_check;
    if (owner.active && owner.active->remote_pending &&
        g_get_monotonic_time() - last_remote_check >= 100000) {
        last_remote_check = g_get_monotonic_time();
        GstElement *peer = g_weak_ref_get(&owner.active->peer);
        if (peer) {
            check_remote_applied(owner.active, G_OBJECT(peer));
            gst_object_unref(peer);
        }
    }
    if (owner.active && !owner.active->retired && owner.active->bound &&
        !lease_matches(&owner.active->id))
        retire(owner.active, "owner_lease_changed");
    if (owner.active && !owner.active->retired && !owner.active->bound) {
        char prepared[33], kind[16];
        gboolean confirmed;
        if (!preparation(prepared, kind, &confirmed) ||
            strcmp(prepared, owner.active->id.capture) || strcmp(kind, owner.active->kind))
            retire(owner.active, "capture_withdrawn");
    }
    if (owner.active && owner.active->ever_peer && owner.latest != owner.active)
        retire(owner.active, "peer_replaced");
    /* Gst state changes can wait for a streaming thread. Never hold the
     * owner lock while stopping the exact retired peer. Its callbacks are
     * already fenced before this point and immediately return. */
    for (guint remaining = owner.stops.length; remaining; --remaining) {
        struct capture *capture = g_queue_pop_head(&owner.stops);
        GstElement *peer = capture->stop_peer ? g_weak_ref_get(&capture->peer) : NULL;
        capture->stop_peer = FALSE;
        g_rec_mutex_unlock(&owner.lock);
        gboolean stopped = peer == NULL;
        if (peer) {
            gst_element_set_locked_state(peer, TRUE);
            GstStateChangeReturn result = gst_element_set_state(peer, GST_STATE_NULL);
            GstState state = GST_STATE_VOID_PENDING;
            GstState pending = GST_STATE_VOID_PENDING;
            if (result != GST_STATE_CHANGE_FAILURE &&
                gst_element_get_state(peer, &state, &pending, 0) != GST_STATE_CHANGE_FAILURE)
                stopped = state == GST_STATE_NULL && pending == GST_STATE_VOID_PENDING;
            gst_object_unref(peer);
        }
        g_rec_mutex_lock(&owner.lock);
        if (stopped)
            quiesced(capture);
        else {
            capture->stop_peer = TRUE;
            g_queue_push_tail(&owner.stops, capture_ref(capture));
        }
        capture_unref(capture);
    }
    /* retired is queued only after the actual peer stop above. It is the AM
     * release barrier, not merely an intention to stop a media object. */
    while (owner.fd >= 0 && !g_queue_is_empty(&owner.output)) {
        char *packet = g_queue_peek_head(&owner.output);
        size_t size = strlen(packet);
        ssize_t sent = send(owner.fd, packet, size, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (sent != (ssize_t)size) {
            /* A full private socket fails closed, never blocks AV. */
            disconnect_am();
            break;
        }
        owner.output_bytes -= size;
        g_free(g_queue_pop_head(&owner.output));
    }
    if (owner.active && owner.active->quiesced && !owner.active->retirement_reported)
        quiesced(owner.active);
    reschedule();
    g_rec_mutex_unlock(&owner.lock);
    return G_SOURCE_CONTINUE;
}

static gboolean dispatch(GSource *source, GSourceFunc callback, gpointer userdata)
{
    (void)source;
    (void)callback;
    ++owner.dispatches;
    return tick(userdata);
}

static GSourceFuncs loop_funcs = {.dispatch = dispatch};

static void attach_context(GMainContext *context)
{
    if (!owner.enabled || owner.source)
        return;
    owner.context = g_main_context_ref(context ? context : g_main_context_default());
    owner.source = g_source_new(&loop_funcs, sizeof(GSource));
    owner.watch = NULL;
    reschedule();
    g_source_set_ready_time(owner.source, 0);
    g_source_attach(owner.source, owner.context);
}

static int subscribed(void *data, void **message, const char *topic)
{
    g_rec_mutex_lock(&owner.lock);
    native_subscriber_fn callback = owner.subscriber;
    struct capture *capture = owner.latest;
    char *text = NULL, method[96];
    gboolean remote = FALSE;
    if (capture && *capture->id.capture && message && *message && native_serialize &&
        !native_serialize(*message, &text, 0) && text) {
        size_t size = strnlen(text, C3X2_AV_OWNER_PACKET_MAX + 1);
        remote = size <= C3X2_AV_OWNER_PACKET_MAX &&
                  c3x2_json_text(text, size, "method", method, sizeof method) &&
                  (!strcmp(method, "webrtc.setRemoteSdp") || !strcmp(method, "webrtc.setRemoteIce"));
    }
    g_free(text);
    if (remote && capture->bound) {
        retire(capture, "ownership_lost");
        if (native_free)
            native_free(message);
        g_rec_mutex_unlock(&owner.lock);
        return 1;
    }
    if (remote && capture && *capture->id.capture) {
        /* Not a command of ours: let it run and give this capture up. */
        retire(capture, "capture_in_use");
        struct scope scope;
        scope_enter(&scope, capture, FALSE);
        int result = callback ? callback(data, message, topic) : 0;
        scope_leave(&scope);
        g_rec_mutex_unlock(&owner.lock);
        return result;
    }
    /* Not our peer: pass the command on. */
    g_rec_mutex_unlock(&owner.lock);
    return callback ? callback(data, message, topic) : 0;
}

static void track_mqtt(GMainContext *context, void *data, void *mqtt)
{
    if (owner.enabled && mqtt) {
        g_rec_mutex_lock(&owner.lock);
        owner.mqtt = mqtt;
        owner.native_data = data;
        attach_context(context);
        g_rec_mutex_unlock(&owner.lock);
    }
}

void *init_mqtt(GMainContext *context, const char *client_id, void *data)
{
    resolve();
    void *mqtt = real_init ? real_init(context, client_id, data) : NULL;
    track_mqtt(context, data, mqtt);
    return mqtt;
}

void *init_mqtt_ext(GMainContext *context, const char *client_id, int mode, void *data)
{
    resolve();
    void *mqtt = real_init_ext ? real_init_ext(context, client_id, mode, data) : NULL;
    track_mqtt(context, data, mqtt);
    return mqtt;
}

void mqtt_register_subscribe_callback(void *mqtt, native_subscriber_fn callback)
{
    resolve();
    if (!real_register)
        return;
    if (owner.enabled && mqtt == owner.mqtt) {
        g_rec_mutex_lock(&owner.lock);
        owner.subscriber = callback;
        wake();
        g_rec_mutex_unlock(&owner.lock);
        real_register(mqtt, subscribed);
    } else
        real_register(mqtt, callback);
}

void mqtt_publish(void *mqtt, const char *topic, void *message, int qos,
                  void *callback, void *data)
{
    resolve();
    gboolean handled = FALSE;
    if (owner.enabled && callback_scope && callback_scope->capture) {
        g_rec_mutex_lock(&owner.lock);
        struct capture *capture = callback_scope->capture;
        if (*capture->id.capture) {
            /* Even a callback invalidated during its work must not publish
             * an old owned event onto the global successor's namespace. */
            handled = capture->bound && !valid(capture);
            if (!handled)
                handled = original_event(capture, topic, message, callback_scope->private_rpc);
        }
        g_rec_mutex_unlock(&owner.lock);
    }
    if (!handled && real_publish)
        real_publish(mqtt, topic, message, qos, callback, data);
}

struct signal_closure {
    struct capture *capture;
    GCallback callback;
    gpointer data;
    GClosureNotify destroy;
};

static void signal_free(gpointer data, GClosure *closure)
{
    struct signal_closure *wrapped = data;
    if (wrapped->destroy)
        wrapped->destroy(wrapped->data, closure);
    capture_unref(wrapped->capture);
    g_free(wrapped);
}

static void signal_plain(gpointer instance, gpointer data)
{
    struct signal_closure *wrapped = data;
    g_rec_mutex_lock(&owner.lock);
    if (invoke_original(wrapped->capture)) {
        struct scope scope;
        scope_enter(&scope, wrapped->capture, FALSE);
        ((void (*)(gpointer, gpointer))wrapped->callback)(instance, wrapped->data);
        scope_leave(&scope);
    }
    g_rec_mutex_unlock(&owner.lock);
}

static void signal_arg(gpointer instance, gpointer value, gpointer data)
{
    struct signal_closure *wrapped = data;
    g_rec_mutex_lock(&owner.lock);
    if (invoke_original(wrapped->capture)) {
        struct scope scope;
        scope_enter(&scope, wrapped->capture, FALSE);
        ((void (*)(gpointer, gpointer, gpointer))wrapped->callback)(instance, value, wrapped->data);
        scope_leave(&scope);
    }
    g_rec_mutex_unlock(&owner.lock);
}

static void signal_ice(gpointer instance, guint mline, gchar *candidate, gpointer data)
{
    struct signal_closure *wrapped = data;
    g_rec_mutex_lock(&owner.lock);
    if (invoke_original(wrapped->capture)) {
        struct scope scope;
        scope_enter(&scope, wrapped->capture, FALSE);
        ((void (*)(gpointer, guint, gchar *, gpointer))wrapped->callback)(
            instance, mline, candidate, wrapped->data);
        scope_leave(&scope);
    }
    g_rec_mutex_unlock(&owner.lock);
}

gulong g_signal_connect_data(gpointer instance, const gchar *signal, GCallback callback,
                              gpointer data, GClosureNotify destroy, GConnectFlags flags)
{
    resolve();
    if (!real_connect)
        return 0;
    struct capture *capture = owner.enabled && peer_quark && G_IS_OBJECT(instance) ?
                              g_object_get_qdata(G_OBJECT(instance), peer_quark) : NULL;
    GCallback wrapper = NULL;
    if (capture && *capture->id.capture && !(flags & G_CONNECT_SWAPPED)) {
        if (!strcmp(signal, "on-negotiation-needed"))
            wrapper = G_CALLBACK(signal_plain);
        else if (!strcmp(signal, "on-ice-candidate"))
            wrapper = G_CALLBACK(signal_ice);
        else if (!strcmp(signal, "pad-added") || !strncmp(signal, "notify::", 8))
            wrapper = G_CALLBACK(signal_arg);
    }
    if (!wrapper)
        return real_connect(instance, signal, callback, data, destroy, flags);
    struct signal_closure *wrapped = g_new0(struct signal_closure, 1);
    *wrapped = (struct signal_closure){capture_ref(capture), callback, data, destroy};
    return real_connect(instance, signal, wrapper, wrapped, signal_free, flags);
}

struct promise_closure {
    struct capture *capture;
    GstPromiseChangeFunc callback;
    gpointer data;
    GDestroyNotify destroy;
};

static void promise_free(gpointer data)
{
    struct promise_closure *wrapped = data;
    if (wrapped->destroy)
        wrapped->destroy(wrapped->data);
    capture_unref(wrapped->capture);
    g_free(wrapped);
}

static void promise_changed(GstPromise *promise, gpointer data)
{
    struct promise_closure *wrapped = data;
    g_rec_mutex_lock(&owner.lock);
    struct capture *capture = capture_ref(wrapped->capture);
    if (invoke_original(capture)) {
        struct scope scope;
        scope_enter(&scope, capture, FALSE);
        wrapped->callback(promise, wrapped->data);
        scope_leave(&scope);
    } else {
        /* Release the promise of a retired capture as well. */
        gst_promise_unref(promise);
    }
    capture_unref(capture);
    g_rec_mutex_unlock(&owner.lock);
}

GstPromise *gst_promise_new_with_change_func(GstPromiseChangeFunc callback, gpointer data,
                                            GDestroyNotify destroy)
{
    resolve();
    if (!real_promise)
        return NULL;
    if (!owner.enabled || !callback_scope || !callback_scope->capture ||
        !*callback_scope->capture->id.capture || !callback)
        return real_promise(callback, data, destroy);
    struct promise_closure *wrapped = g_new0(struct promise_closure, 1);
    *wrapped = (struct promise_closure){capture_ref(callback_scope->capture), callback, data, destroy};
    return real_promise(promise_changed, wrapped, promise_free);
}

struct probe_closure {
    struct capture *capture;
    GstPadProbeCallback callback;
    gpointer data;
    GDestroyNotify destroy;
};

static void probe_free(gpointer data)
{
    struct probe_closure *wrapped = data;
    if (wrapped->destroy)
        wrapped->destroy(wrapped->data);
    capture_unref(wrapped->capture);
    g_free(wrapped);
}

static GstPadProbeReturn probe_changed(GstPad *pad, GstPadProbeInfo *info, gpointer data)
{
    struct probe_closure *wrapped = data;
    GstPadProbeReturn result = GST_PAD_PROBE_REMOVE;
    g_rec_mutex_lock(&owner.lock);
    if (invoke_original(wrapped->capture)) {
        struct scope scope;
        scope_enter(&scope, wrapped->capture, FALSE);
        result = wrapped->callback(pad, info, wrapped->data);
        scope_leave(&scope);
    }
    g_rec_mutex_unlock(&owner.lock);
    return result;
}

/* Holds the automatic photo back by photo_skip() buffers; nothing else is
 * delayed. */
struct photo_probe {
    GstPadProbeCallback callback;
    gpointer data;
    GDestroyNotify destroy;
    unsigned skip;
};

static GstPadProbeReturn photo_buffer(GstPad *pad, GstPadProbeInfo *info, gpointer data)
{
    struct photo_probe *photo = data;
    if (photo->skip) {
        photo->skip--;
        return GST_PAD_PROBE_DROP;
    }
    return photo->callback(pad, info, photo->data);
}

static void photo_free(gpointer data)
{
    struct photo_probe *photo = data;
    if (photo->destroy)
        photo->destroy(photo->data);
    g_free(photo);
}

#define PHOTO_CALLER 0x299f0
#define PHOTO_SOURCE "valve_screen_s"

static unsigned photo_skip(GstPad *pad, uintptr_t caller)
{
    if (caller != PHOTO_CALLER || gst_pad_get_direction(pad) != GST_PAD_SRC)
        return 0;
    GstObject *parent = gst_object_get_parent(GST_OBJECT(pad));
    if (!parent)
        return 0;
    gchar *name = gst_object_get_name(parent);
    gboolean match = !g_strcmp0(name, PHOTO_SOURCE);
    gst_object_unref(parent);
    g_free(name);
    char text[64];
    size_t size;
    long seconds;
    if (!match || !private_json("photo-delay.json", text, sizeof text, &size) ||
        !json_int(text, size, "seconds", &seconds) || seconds < 1 || seconds > 4)
        return 0;
    return (unsigned)seconds * 25 - 20;
}

static gulong delayed_photo(GstPad *pad, GstPadProbeCallback callback, gpointer data,
                            GDestroyNotify destroy, unsigned skip)
{
    struct photo_probe *photo = g_new(struct photo_probe, 1);
    *photo = (struct photo_probe){callback, data, destroy, skip};
    return real_probe(pad, GST_PAD_PROBE_TYPE_BUFFER, photo_buffer, photo, photo_free);
}

gulong gst_pad_add_probe(GstPad *pad, GstPadProbeType mask, GstPadProbeCallback callback,
                         gpointer data, GDestroyNotify destroy)
{
    resolve();
    if (!real_probe)
        return 0;
    if (owner.enabled && mask == GST_PAD_PROBE_TYPE_BUFFER && callback) {
        void *caller = __builtin_extract_return_addr(__builtin_return_address(0));
        Dl_info module;
        if (dladdr(caller, &module)) {
            unsigned skip = photo_skip(pad, (uintptr_t)caller - (uintptr_t)module.dli_fbase);
            if (skip)
                return delayed_photo(pad, callback, data, destroy, skip);
        }
    }
    struct capture *capture = NULL;
    if (owner.enabled && peer_quark && (mask & GST_PAD_PROBE_TYPE_BUFFER) &&
        gst_pad_get_direction(pad) == GST_PAD_SRC) {
        GstPad *peer = gst_pad_get_peer(pad);
        GstObject *parent = peer ? gst_object_get_parent(GST_OBJECT(peer)) : NULL;
        if (parent)
            capture = capture_ref(g_object_get_qdata(G_OBJECT(parent), peer_quark));
        if (parent)
            gst_object_unref(parent);
        if (peer)
            gst_object_unref(peer);
    }
    if (!capture || !*capture->id.capture) {
        capture_unref(capture);
        return real_probe(pad, mask, callback, data, destroy);
    }
    struct probe_closure *wrapped = g_new0(struct probe_closure, 1);
    *wrapped = (struct probe_closure){capture, callback, data, destroy};
    return real_probe(pad, mask, probe_changed, wrapped, probe_free);
}

gboolean gst_element_post_message(GstElement *element, GstMessage *message)
{
    resolve();
    if (owner.enabled && element && message && GST_MESSAGE_TYPE(message) == GST_MESSAGE_ELEMENT &&
        GST_MESSAGE_SRC(message) == GST_OBJECT(element))
        record_meter(element, gst_message_get_structure(message));
    if (!real_post) {
        if (message) gst_message_unref(message);
        return FALSE;
    }
    return real_post(element, message);
}

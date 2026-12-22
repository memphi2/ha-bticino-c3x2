#ifndef C3X2_AGENT_H
#define C3X2_AGENT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TOKEN_MAX 128
#define FRAME_MAX 256
#define PAYLOAD_MAX 65536
#define LOCAL_PACKET_MAX 98304
#define LOCAL_SDP_MAX 49152
#define LOCAL_ICE_MAX 2048

struct config {
    char tls_psk[65];
    char token[TOKEN_MAX + 1];
    char listen_host[64];
    int listen_port;
    int broker_port;
    char model_file[128];
    char identity_file[128];
    char script_dir[128];
    char shell[128];
    char maintenance_token[TOKEN_MAX + 1];
    char base_dir[128];
    char config_path[160];
    bool local_am; /* call adapter over an independently authorized local entry */
    char state_root[96]; /* prefix of the station's state files; empty on the station */
    int netcheck_port; /* loopback port of the reachability answer */
};

/* config.c */
bool config_load(const char *path, struct config *out, const char **error);

/* script.c: bundled firmware-shell scripts; request text never becomes program text. */
/* Concatenates the named scripts and the tail; the caller frees the result. */
char *program_load(const struct config *cfg, const char *const *names, const char *tail,
                   size_t *len);

/* files.c: read-only media file checks, run in a job's child; 0 on success. */
typedef int (*native_job)(const struct config *cfg, const char *const *args);
int photo_stamp_job(const struct config *cfg, const char *const *args);
int photo_read_job(const struct config *cfg, const char *const *args);

/* json.c: read-only access to one JSON text, no allocation */
bool json_valid(const char *text, size_t len);
/* Copies the decoded string found by following object keys; false if absent. */
bool json_string(const char *text, size_t len, const char *const *path, char *out,
                 size_t cap);
/* Writes text without insignificant whitespace; returns length or 0 if too long. */
size_t json_compact(const char *text, size_t len, char *out, size_t cap);
/* Appends a JSON string literal for value; returns new length or 0 on overflow. */
size_t json_quote(char *out, size_t at, size_t cap, const char *value);
/* The raw text of a top-level member's value. */
bool json_raw(const char *text, size_t len, const char *key, const char **value,
              size_t *value_len);
/* A non-negative integer member of at most nine digits. */
bool json_int(const char *text, size_t len, const char *key, long *out);
/* True when the top-level object has key with the literal true. */
bool json_true(const char *text, size_t len, const char *key);
/* 1 or 0 for a literal true or false member; -1 otherwise. */
int json_flag(const char *text, size_t len, const char *key);

/* Entrance stream size, frame rate and bitrate asked by Home Assistant. */
size_t stream_settings_read(const char *base_dir, char *out, size_t cap);
bool stream_settings_parse(const char *body, size_t size, char *out, size_t cap);
bool stream_settings_write(const char *base_dir, const char *text);

/* mqtt.c: one MQTT 3.1.1 client on the station's loopback broker */
struct mqtt;
typedef void (*mqtt_message_fn)(void *ctx, const char *topic, const char *payload,
                                size_t len);
typedef void (*mqtt_suback_fn)(void *ctx, uint16_t packet_id);
struct mqtt *mqtt_new(int port, mqtt_message_fn on_message, mqtt_suback_fn on_suback,
                      void *ctx);
int mqtt_fd(const struct mqtt *m);
bool mqtt_connected(const struct mqtt *m);
bool mqtt_wants_write(const struct mqtt *m);
/* Drives connect, keep-alive and I/O; call after poll and at least once a second. */
void mqtt_step(struct mqtt *m, bool readable, bool writable, int64_t now_ms);
uint16_t mqtt_subscribe(struct mqtt *m, const char *topic);
void mqtt_unsubscribe(struct mqtt *m, const char *topic);
bool mqtt_publish(struct mqtt *m, const char *topic, const char *payload, size_t len);

/* bus.c: frames, replies and the recent-event ring */
struct bus;
struct local_session;
struct c3x2_call_dispatch;
typedef void (*bus_reply_fn)(void *ctx, int client, bool answered, bool confirmed,
                             const char *reply);
typedef void (*bus_event_fn)(void *ctx, uint64_t seq, const char *kind,
                             const char *data);
/* A station service's answer to bus_rpc; reply is NULL when none came. */
typedef void (*bus_rpc_fn)(void *ctx, int client, const char *reply, size_t len);
struct bus *bus_new(struct mqtt *m, bus_reply_fn on_reply, bus_event_fn on_event,
                    bus_rpc_fn on_rpc, void *ctx);
bool bus_frame_valid(const char *frame);
/* Sends one frame for an HTTP client slot; false if busy or disconnected. */
bool bus_send(struct bus *b, int client, const char *frame, int64_t now_ms);
void bus_cancel(struct bus *b, int client);
/* One JSON-RPC request to a station service:
 * {"id","jsonrpc","method"<tail>} on topic method, answered on method.id.
 * tail adds members after "method"; false if busy or disconnected. */
bool bus_rpc(struct bus *b, int client, const char *method, const char *tail, int64_t now_ms);
/* The answering machine's call state (0 idle) reported while the last
 * bus_rpc was pending, or -1; valid in its answer callback. */
long bus_call_state(const struct bus *b);
/* Publishes one message without an answer. */
bool bus_publish(struct bus *b, const char *topic, const char *payload);
void bus_tick(struct bus *b, int64_t now_ms);
void bus_on_message(struct bus *b, const char *topic, const char *payload, size_t len);
void bus_on_suback(struct bus *b, uint16_t packet_id);
void bus_on_disconnect(struct bus *b);
bool bus_current_ring(const struct bus *b, const char *id);
bool bus_unanswered_ring(const struct bus *b, const char *id);
const char *bus_epoch(const struct bus *b);
uint64_t bus_last_seq(const struct bus *b);
/* Local call owner. It is enabled only with local_am; without it the
 * agent leaves every call to the station. */
void bus_attach_call_dispatch(struct bus *b, const char *base_dir);
bool bus_attach_local_session(struct bus *b, const struct config *cfg);
struct local_session *bus_local_session(struct bus *b);
void bus_local_event(struct bus *b, const char *data);
void bus_local_ended(struct bus *b, uint64_t generation);
/* Replays ring events after seq through on_event with the given ctx. */
void bus_replay(const struct bus *b, uint64_t after, bus_event_fn fn, void *ctx);

/* local_session.c: one authenticated native owner and one private child. */
struct local_session *local_session_new(const struct config *cfg, struct bus *bus,
                                        struct c3x2_call_dispatch *calls);
bool local_session_available(const struct local_session *session);
bool local_session_home_available(const struct local_session *session);
/* Capture correlation is established at the observed ring, never at accept. */
void local_session_capture_reset(struct local_session *session);
void local_session_ring(struct local_session *session, uint64_t sequence, bool fresh);
bool local_session_caller_ready(struct local_session *session, uint64_t generation,
                                const char *entrance);
int local_session_open(struct local_session *session, const char *call_id,
                        const char *ha_address, const char *station_address,
                        const char *body, size_t len,
                        char *out, size_t cap, const char **error);
int picture_request(const char *body, size_t len,
                    char *out, size_t cap, const char **error);
int local_session_command(struct local_session *session, const char *owner,
                           const char *command, const char *body, size_t len,
                           char *out, size_t cap, const char **error);
int local_session_snapshot(const struct local_session *session, const char *owner,
                            char *out, size_t cap, const char **error);
int local_session_fd(const struct local_session *session);
void local_session_step(struct local_session *session, int observed_fd,
                         bool readable, int64_t now_ms);
void local_session_observe(struct local_session *session, const char *frame);
void local_session_competing(struct local_session *session);
bool local_session_home_active(const struct local_session *session);
bool local_session_preserves_release(const struct local_session *session);
void local_session_disconnect(struct local_session *session);
void local_session_shutdown(struct local_session *session);

/* wifi_worker.c: the Wi-Fi power save setting; true is the default setting */
struct wifi;
enum { WIFI_NOT_SAVED, WIFI_NO_WORKER, WIFI_APPLIED };
struct wifi *wifi_new(const struct config *cfg);
/* Saves the setting and queues its write to the kernel. */
int wifi_set_power_save(struct wifi *w, bool enabled);
/* {"power_save_setting":...}: the saved setting. False when out is too small. */
bool wifi_status(const struct wifi *w, char *out, size_t len);
void wifi_tick(struct wifi *w, int64_t now_ms);

/* netcheck.c: the station's reachability request, answered on loopback */
struct netcheck;
struct netcheck *netcheck_new(const struct config *cfg);
bool netcheck_enabled(const struct netcheck *n);
/* Turns the answer and its name entry on or off; false leaves the previous state. */
bool netcheck_set(struct netcheck *n, bool enabled);
int netcheck_fd(const struct netcheck *n);
void netcheck_step(struct netcheck *n, bool readable);
void netcheck_shutdown(struct netcheck *n);

/* http.c */
struct http;
struct http *http_new(const struct config *cfg, struct mqtt *m, const char **error);
void http_attach_bus(struct http *h, struct bus *b);
void http_attach_netcheck(struct http *h, struct netcheck *n);
void http_attach_wifi(struct http *h, struct wifi *w);
int http_fill_poll(struct http *h, void *pollfds, int cap);
void http_step(struct http *h, void *pollfds, int count, int64_t now_ms);
void http_bus_reply(void *ctx, int client, bool answered, bool confirmed,
                    const char *reply);
void http_bus_event(void *ctx, uint64_t seq, const char *kind, const char *data);
void http_bus_rpc(void *ctx, int client, const char *reply, size_t len);

int64_t now_ms(void);

#endif

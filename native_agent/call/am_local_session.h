#ifndef C3X2_AM_LOCAL_SESSION_H
#define C3X2_AM_LOCAL_SESSION_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* A local control-session inside AM. No peer, PCM, firmware address or
 * manufacturer authentication state belongs to this module. The adapter runs
 * every entry point on the call service's main context, authenticates the agent,
 * and supplies observed native/capture identities. Callbacks must queue their
 * completions; re-entering the core from a callback is rejected. */
#define C3X2_AM_SDP_MAX 65536u
#define C3X2_AM_ICE_MAX 2048u
#define C3X2_AM_ICE_COUNT 32u

enum c3x2_am_kind { C3X2_AM_VIEW, C3X2_AM_INCOMING, C3X2_AM_HOME };
enum c3x2_am_sdp_type { C3X2_AM_OFFER, C3X2_AM_ANSWER };
enum c3x2_am_phase {
    C3X2_AM_EMPTY, C3X2_AM_RESERVED, C3X2_AM_WAIT_MEDIA,
    C3X2_AM_NEGOTIATING, C3X2_AM_READY, C3X2_AM_ACCEPTING,
    C3X2_AM_ACCEPTED, C3X2_AM_CLOSING
};
enum c3x2_am_result {
    C3X2_AM_OK = 0, C3X2_AM_DUPLICATE = 1,
    C3X2_AM_INVALID = -1, C3X2_AM_UNAUTHORIZED = -2, C3X2_AM_STALE = -3,
    C3X2_AM_BUSY = -4, C3X2_AM_WRONG_STATE = -5, C3X2_AM_IO = -6,
    C3X2_AM_REENTRANT = -7
};
enum c3x2_am_event_type {
    C3X2_AM_EVENT_OFFER, C3X2_AM_EVENT_ANSWER, C3X2_AM_EVENT_ICE,
    C3X2_AM_EVENT_READY, C3X2_AM_EVENT_ACCEPTED,
    C3X2_AM_EVENT_ENDED, C3X2_AM_EVENT_FAILED
};
enum c3x2_am_end_mode {
    C3X2_AM_END_VIEW, C3X2_AM_END_CALL, C3X2_AM_DECLINE,
    C3X2_AM_RELEASE_ONLY
};

struct c3x2_am_owner {
    char owner_id[33];
    char epoch[33];
    uint64_t generation;
};

struct c3x2_am_request {
    struct c3x2_am_owner owner;
    enum c3x2_am_kind kind;
    char entrance[16];
    char module_id[128]; /* optional; the local numeric entrance is authoritative */
    char call_id[64]; /* incoming: epoch-ring sequence (not owner generation); view: empty */
    bool tvcc; /* view only: a CCTV camera, opened by its own entry */
};

struct c3x2_am_event {
    enum c3x2_am_event_type type;
    struct c3x2_am_request request;
    char native_capture_id[33];
    uint32_t what77_request_id;
    const char *text; /* SDP, candidate or reason; valid during emit only */
    size_t size;
    unsigned mline;
};

struct c3x2_am_ops {
    /* Check the actual independent local authorization/lease and target.
     * This must not set/pretend a manufacturer paired/token/WS state. */
    bool (*authorize)(void *, const struct c3x2_am_request *);
    /* Normal AM view entry; open() alone never invokes it. false means no
     * native operation was queued; asynchronous failures are observations. */
    bool (*start_view)(void *, const struct c3x2_am_request *, const char *, size_t);
    /* Incoming-call ANSWER only. For VIEW the core sends no offer;
     * the adapter reports handoff(), never a second send. */
    bool (*remote_sdp)(void *, const struct c3x2_am_request *, const char *,
                       enum c3x2_am_sdp_type, const char *, size_t);
    bool (*remote_ice)(void *, const struct c3x2_am_request *, const char *,
                       const char *, size_t, unsigned);
    /* These callbacks invoke the owned call operations, not a talk
     * toggle or an unbound agent bus command. Return means queued only. */
    bool (*accept_native)(void *, const struct c3x2_am_request *, const char *);
    bool (*end_native)(void *, const struct c3x2_am_request *, const char *,
                       enum c3x2_am_end_mode);
    void (*emit)(void *, const struct c3x2_am_event *);
};

struct c3x2_am_ice {
    char *text;
    size_t size;
    unsigned mline;
};

struct c3x2_am_local_session {
    struct c3x2_am_ops ops;
    void *ctx;
    struct c3x2_am_request request;
    enum c3x2_am_phase phase;
    char native_capture_id[33];
    uint32_t what77_request_id;
    bool in_callback, native_started, bound, native_ack, buffer_seen;
    bool remote_sent, remote_applied, local_sent, connected, incoming_audio;
    bool ready_sent, accept_requested, accept_sent, accepted;
    bool end_sent, native_idle, media_retired, failure_sent;
    /* Home Call: ICE is held until the station is answered locally. */
    bool media_released;
    char *remote_sdp, *local_sdp;
    size_t remote_size, local_size;
    struct c3x2_am_ice remote_ice[C3X2_AM_ICE_COUNT];
    struct c3x2_am_ice local_ice[C3X2_AM_ICE_COUNT];
    unsigned remote_ice_count, remote_ice_sent, local_ice_count, local_ice_sent;
};

bool c3x2_am_local_init(struct c3x2_am_local_session *, const struct c3x2_am_ops *, void *);
/* Deinitialization is allowed only after the actual native/capture end. The
 * adapter keeps its session for the life of the process; the tests use it. */
bool c3x2_am_local_deinit(struct c3x2_am_local_session *);
int c3x2_am_local_open(struct c3x2_am_local_session *, const struct c3x2_am_request *);
int c3x2_am_local_offer(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, size_t);
int c3x2_am_local_answer(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, size_t);
int c3x2_am_local_ice(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, size_t, unsigned);
int c3x2_am_local_accept(struct c3x2_am_local_session *, const struct c3x2_am_owner *);
int c3x2_am_local_close(struct c3x2_am_local_session *, const struct c3x2_am_owner *);
/* Trusted adapter observation: ownership/authentication was lost. This never
 * grants a new owner; end_native must still compare the captured native leg. */
int c3x2_am_local_revoke(struct c3x2_am_local_session *, const struct c3x2_am_owner *);

/* Bind only an exact, newly identified capture, never whichever AV peer
 * happens to be current. The adapter replays an earlier ACK or Buffer only if
 * it recorded it for this very request and capture. */
int c3x2_am_local_bind(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, uint32_t);
int c3x2_am_local_native_ack(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, uint32_t, bool);
int c3x2_am_local_buffer(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *);
/* Observe the dispatch of this exact stored VIEW offer. It may
 * precede the adapter's deferred Buffer/ACK observations; readiness still
 * requires both. This function never publishes SDP itself. */
int c3x2_am_local_handoff(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, const char *, size_t);
int c3x2_am_local_sdp(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, enum c3x2_am_sdp_type, const char *, size_t);
int c3x2_am_local_candidate(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, const char *, size_t, unsigned);
/* Applied is an actual matching remote-description on the bound
 * webrtcbin, not the generic MQTT RPC ACK. ICE waits for this evidence. */
int c3x2_am_local_applied(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, enum c3x2_am_sdp_type);
int c3x2_am_local_connected(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, bool);
/* The station has answered a Home Call: let its held ICE through. */
int c3x2_am_local_release_media(struct c3x2_am_local_session *);
int c3x2_am_local_incoming(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *);
/* Separate proof of the owned normal AM accept/unmute operation. */
int c3x2_am_local_accepted(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *);
int c3x2_am_local_idle(struct c3x2_am_local_session *, const struct c3x2_am_owner *);
/* Explicit cancellation barrier: the started native request is settled and
 * produced no capture. Absence of a callback or a timeout is not this proof. */
int c3x2_am_local_no_capture(struct c3x2_am_local_session *, const struct c3x2_am_owner *);
int c3x2_am_local_retired(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *);
/* The media process is gone: nothing of its side can still be running. */
void c3x2_am_local_media_lost(struct c3x2_am_local_session *);
int c3x2_am_local_failed(struct c3x2_am_local_session *, const struct c3x2_am_owner *, const char *, const char *);

#endif

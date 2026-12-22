#include "am_local_session.h"
#include "unit_address.h"
#include "../src/private_files.h"

#include <stdlib.h>
#include <string.h>

static bool fixed_text(const char *text, size_t capacity, bool empty)
{
    if (!text || (!empty && !*text))
        return false;
    for (size_t i = 0; i < capacity; ++i) {
        if (!text[i])
            return true;
        if ((unsigned char)text[i] < 32 || (unsigned char)text[i] > 126)
            return false;
    }
    return false;
}

static bool valid_owner(const struct c3x2_am_owner *owner)
{
    return owner && owner->generation && c3x2_hex_id(owner->owner_id) && c3x2_hex_id(owner->epoch);
}

static bool same_owner(const struct c3x2_am_owner *left, const struct c3x2_am_owner *right)
{
    return valid_owner(right) && left->generation == right->generation &&
           !strcmp(left->owner_id, right->owner_id) && !strcmp(left->epoch, right->epoch);
}

static bool valid_request(const struct c3x2_am_request *request)
{
    if (!request || !valid_owner(&request->owner) ||
        (request->kind != C3X2_AM_VIEW && request->kind != C3X2_AM_INCOMING &&
         request->kind != C3X2_AM_HOME) ||
        !fixed_text(request->entrance, sizeof request->entrance, false) ||
        (request->kind == C3X2_AM_HOME ? strcmp(request->entrance, "0") != 0 :
                                         !c3x2_unit_address(request->entrance)) ||
        !fixed_text(request->module_id, sizeof request->module_id, true) ||
        !fixed_text(request->call_id, sizeof request->call_id, request->kind != C3X2_AM_INCOMING))
        return false;
    if (request->tvcc && request->kind != C3X2_AM_VIEW)
        return false;
    if (request->kind != C3X2_AM_INCOMING)
        return !request->call_id[0];
    /* The ring ID suffix is the bus SSE sequence, not owner.generation.
     * The authenticated adapter checks it against the current observed ring. */
    if (strncmp(request->call_id, request->owner.epoch, 32) || request->call_id[32] != '-')
        return false;
    const char *sequence = request->call_id + 33;
    if (*sequence < '1' || *sequence > '9')
        return false;
    uint64_t value = 0;
    for (; *sequence; ++sequence) {
        if (*sequence < '0' || *sequence > '9')
            return false;
        unsigned digit = (unsigned)(*sequence - '0');
        if (value > (UINT64_MAX - digit) / 10)
            return false;
        value = value * 10 + digit;
    }
    return true;
}

static bool authorized(struct c3x2_am_local_session *session, const struct c3x2_am_request *request)
{
    session->in_callback = true;
    bool result = session->ops.authorize(session->ctx, request);
    session->in_callback = false;
    return result;
}

static int owner_check(struct c3x2_am_local_session *session,
                       const struct c3x2_am_owner *owner, bool authenticate)
{
    if (!session || !session->ops.authorize || !valid_owner(owner))
        return C3X2_AM_INVALID;
    if (session->in_callback)
        return C3X2_AM_REENTRANT;
    if (session->phase == C3X2_AM_EMPTY || !same_owner(&session->request.owner, owner))
        return C3X2_AM_STALE;
    if (authenticate && !authorized(session, &session->request))
        return C3X2_AM_UNAUTHORIZED;
    return C3X2_AM_OK;
}

static int capture_check(struct c3x2_am_local_session *session,
                         const struct c3x2_am_owner *owner, const char *capture)
{
    int result = owner_check(session, owner, false);
    if (result != C3X2_AM_OK)
        return result;
    if (!c3x2_hex_id(capture))
        return C3X2_AM_INVALID;
    return session->bound && !strcmp(session->native_capture_id, capture) ?
           C3X2_AM_OK : C3X2_AM_STALE;
}

static bool valid_sdp(const char *text, size_t size)
{
    return text && size >= 5 && size <= C3X2_AM_SDP_MAX && !memchr(text, '\0', size) &&
           !memcmp(text, "v=0", 3) && (text[3] == '\r' || text[3] == '\n');
}

static bool valid_ice(const char *text, size_t size, unsigned mline)
{
    return text && size > 10 && size <= C3X2_AM_ICE_MAX && mline < 256 &&
           !memcmp(text, "candidate:", 10) && !memchr(text, '\0', size) &&
           !memchr(text, '\r', size) && !memchr(text, '\n', size);
}

static char *copy_text(const char *text, size_t size)
{
    char *copy = malloc(size + 1);
    if (copy) {
        memcpy(copy, text, size);
        copy[size] = '\0';
    }
    return copy;
}

static void emit_event(struct c3x2_am_local_session *session,
                       enum c3x2_am_event_type type, const char *text, size_t size,
                       unsigned mline)
{
    struct c3x2_am_event event = {.type = type, .request = session->request,
        .what77_request_id = session->what77_request_id, .text = text,
        .size = size, .mline = mline};
    memcpy(event.native_capture_id, session->native_capture_id, sizeof event.native_capture_id);
    session->in_callback = true;
    session->ops.emit(session->ctx, &event);
    session->in_callback = false;
}

static void clear_session(struct c3x2_am_local_session *session)
{
    free(session->remote_sdp);
    free(session->local_sdp);
    for (unsigned i = 0; i < session->remote_ice_count; ++i)
        free(session->remote_ice[i].text);
    for (unsigned i = 0; i < session->local_ice_count; ++i)
        free(session->local_ice[i].text);
    struct c3x2_am_ops ops = session->ops;
    void *ctx = session->ctx;
    memset(session, 0, sizeof *session);
    session->ops = ops;
    session->ctx = ctx;
}

static void finish_if_retired(struct c3x2_am_local_session *session)
{
    if (session->phase == C3X2_AM_CLOSING && session->native_idle && session->media_retired) {
        emit_event(session, C3X2_AM_EVENT_ENDED, NULL, 0, 0);
        clear_session(session);
    }
}

static void failure_event(struct c3x2_am_local_session *session, const char *reason)
{
    if (!session->failure_sent) {
        session->failure_sent = true;
        emit_event(session, C3X2_AM_EVENT_FAILED, reason, strlen(reason), 0);
    }
}

static void begin_close(struct c3x2_am_local_session *session)
{
    session->phase = C3X2_AM_CLOSING;
    if (!session->native_started && !session->bound) {
        session->native_idle = session->media_retired = true;
    } else if (!session->end_sent) {
        session->end_sent = true;
        enum c3x2_am_end_mode mode = C3X2_AM_RELEASE_ONLY;
        if (!session->native_idle) {
            if (session->request.kind != C3X2_AM_INCOMING)
                mode = C3X2_AM_END_VIEW;
            else
                mode = session->accept_sent ? C3X2_AM_END_CALL : C3X2_AM_DECLINE;
        }
        session->in_callback = true;
        bool queued = session->ops.end_native(session->ctx, &session->request,
                                              session->native_capture_id, mode);
        session->in_callback = false;
        if (!queued)
            failure_event(session, "native_end_rejected");
    }
    finish_if_retired(session);
}

static int fail(struct c3x2_am_local_session *session, const char *reason)
{
    failure_event(session, reason);
    begin_close(session);
    return C3X2_AM_IO;
}

/* A Home Call rings until it is answered on the station (*8*2#15#). Its ring
 * tone needs the loudspeaker, which media would take over, so ICE is held in
 * both directions until the hook reports the answer. */
static bool media_held(const struct c3x2_am_local_session *session)
{
    return session->request.kind == C3X2_AM_HOME && !session->media_released;
}

static int pump(struct c3x2_am_local_session *session)
{
    if (session->phase == C3X2_AM_EMPTY || session->phase == C3X2_AM_CLOSING)
        return C3X2_AM_OK;
    if (!authorized(session, &session->request))
        return fail(session, "owner_revoked");
    if (!session->bound || !session->native_ack || !session->buffer_seen)
        return C3X2_AM_OK;
    if (session->phase == C3X2_AM_WAIT_MEDIA)
        session->phase = C3X2_AM_NEGOTIATING;
    /* The core sends no offer for a view. It observes handoff();
     * it must never become a second publisher. */
    if (session->request.kind == C3X2_AM_INCOMING && session->remote_sdp &&
        session->local_sent && !session->remote_sent) {
        session->remote_sent = true;
        session->in_callback = true;
        bool queued = session->ops.remote_sdp(session->ctx, &session->request,
            session->native_capture_id, C3X2_AM_ANSWER, session->remote_sdp, session->remote_size);
        session->in_callback = false;
        if (!queued)
            return fail(session, "remote_answer_rejected");
    }
    if (session->remote_applied && !media_held(session)) {
        while (session->remote_ice_sent < session->remote_ice_count) {
            const struct c3x2_am_ice *ice = &session->remote_ice[session->remote_ice_sent++];
            session->in_callback = true;
            bool queued = session->ops.remote_ice(session->ctx, &session->request,
                session->native_capture_id, ice->text, ice->size, ice->mline);
            session->in_callback = false;
            if (!queued)
                return fail(session, "remote_ice_rejected");
        }
    }
    if (session->local_sdp && !session->local_sent &&
        (session->request.kind == C3X2_AM_INCOMING || session->remote_sent)) {
        session->local_sent = true;
        emit_event(session, session->request.kind == C3X2_AM_INCOMING ?
            C3X2_AM_EVENT_OFFER : C3X2_AM_EVENT_ANSWER,
            session->local_sdp, session->local_size, 0);
    }
    if (session->local_sent && !media_held(session)) {
        while (session->local_ice_sent < session->local_ice_count) {
            const struct c3x2_am_ice *ice = &session->local_ice[session->local_ice_sent++];
            emit_event(session, C3X2_AM_EVENT_ICE, ice->text, ice->size, ice->mline);
        }
    }
    if (!session->ready_sent && session->remote_applied && session->local_sent && session->connected) {
        session->ready_sent = true;
        session->phase = C3X2_AM_READY;
        emit_event(session, C3X2_AM_EVENT_READY, NULL, 0, 0);
    }
    if (session->accept_requested && session->ready_sent && session->incoming_audio &&
        !session->accept_sent) {
        session->accept_sent = true;
        session->phase = C3X2_AM_ACCEPTING;
        session->in_callback = true;
        bool queued = session->ops.accept_native(session->ctx, &session->request,
                                                 session->native_capture_id);
        session->in_callback = false;
        if (!queued)
            return fail(session, "native_accept_rejected");
    }
    return C3X2_AM_OK;
}

bool c3x2_am_local_init(struct c3x2_am_local_session *session,
                        const struct c3x2_am_ops *ops, void *ctx)
{
    if (!session || !ops || !ops->authorize || !ops->start_view || !ops->remote_sdp ||
        !ops->remote_ice || !ops->accept_native || !ops->end_native || !ops->emit)
        return false;
    memset(session, 0, sizeof *session);
    session->ops = *ops;
    session->ctx = ctx;
    return true;
}

bool c3x2_am_local_deinit(struct c3x2_am_local_session *session)
{
    if (!session || session->in_callback || session->phase != C3X2_AM_EMPTY)
        return false;
    clear_session(session);
    memset(&session->ops, 0, sizeof session->ops);
    return true;
}

int c3x2_am_local_open(struct c3x2_am_local_session *session,
                      const struct c3x2_am_request *request)
{
    if (!session || !session->ops.authorize || !valid_request(request))
        return C3X2_AM_INVALID;
    if (session->in_callback)
        return C3X2_AM_REENTRANT;
    if (session->phase != C3X2_AM_EMPTY) {
        if (!same_owner(&session->request.owner, &request->owner))
            return C3X2_AM_BUSY;
        if (session->request.kind != request->kind || session->request.tvcc != request->tvcc ||
            strcmp(session->request.entrance, request->entrance) ||
            strcmp(session->request.module_id, request->module_id) || strcmp(session->request.call_id, request->call_id))
            return C3X2_AM_INVALID;
        return authorized(session, request) ? C3X2_AM_DUPLICATE : C3X2_AM_UNAUTHORIZED;
    }
    if (!authorized(session, request))
        return C3X2_AM_UNAUTHORIZED;
    session->request = *request;
    session->phase = request->kind == C3X2_AM_INCOMING ? C3X2_AM_WAIT_MEDIA : C3X2_AM_RESERVED;
    return C3X2_AM_OK;
}

static int receive_sdp(struct c3x2_am_local_session *session,
                        const struct c3x2_am_owner *owner, const char *text,
                        size_t size, enum c3x2_am_kind kind)
{
    int result = owner_check(session, owner, true);
    if (result != C3X2_AM_OK)
        return result;
    if (session->phase == C3X2_AM_CLOSING ||
        (session->request.kind == C3X2_AM_INCOMING) != (kind == C3X2_AM_INCOMING) ||
        (kind == C3X2_AM_INCOMING && !session->local_sent))
        return C3X2_AM_WRONG_STATE;
    if (!valid_sdp(text, size))
        return C3X2_AM_INVALID;
    if (session->remote_sdp)
        return size == session->remote_size && !memcmp(text, session->remote_sdp, size) ?
               C3X2_AM_DUPLICATE : C3X2_AM_INVALID;
    session->remote_sdp = copy_text(text, size);
    if (!session->remote_sdp)
        return fail(session, "allocation_failed");
    session->remote_size = size;
    if (kind == C3X2_AM_VIEW) {
        session->phase = C3X2_AM_WAIT_MEDIA;
        session->in_callback = true;
        bool queued = session->ops.start_view(session->ctx, &session->request, text, size);
        session->in_callback = false;
        if (!queued)
            return fail(session, "native_view_rejected");
        session->native_started = true;
    }
    return pump(session);
}

int c3x2_am_local_offer(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                       const char *text, size_t size)
{
    return receive_sdp(s, o, text, size, C3X2_AM_VIEW);
}

int c3x2_am_local_answer(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                        const char *text, size_t size)
{
    return receive_sdp(s, o, text, size, C3X2_AM_INCOMING);
}

static int store_ice(struct c3x2_am_local_session *s, bool local, const char *text,
                     size_t size, unsigned mline)
{
    if (!valid_ice(text, size, mline))
        return C3X2_AM_INVALID;
    struct c3x2_am_ice *list = local ? s->local_ice : s->remote_ice;
    unsigned *count = local ? &s->local_ice_count : &s->remote_ice_count;
    for (unsigned i = 0; i < *count; ++i)
        if (list[i].mline == mline && list[i].size == size && !memcmp(list[i].text, text, size))
            return C3X2_AM_DUPLICATE;
    if (*count == C3X2_AM_ICE_COUNT)
        return fail(s, "ice_limit");
    char *copy = copy_text(text, size);
    if (!copy)
        return fail(s, "allocation_failed");
    list[(*count)++] = (struct c3x2_am_ice){.text = copy, .size = size, .mline = mline};
    return pump(s);
}

int c3x2_am_local_ice(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                     const char *text, size_t size, unsigned mline)
{
    int result = owner_check(s, o, true);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_WRONG_STATE;
    return store_ice(s, false, text, size, mline);
}

int c3x2_am_local_accept(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o)
{
    int result = owner_check(s, o, true);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_WRONG_STATE;
    if (s->accept_requested)
        return C3X2_AM_DUPLICATE;
    s->accept_requested = true;
    return pump(s);
}

int c3x2_am_local_close(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o)
{
    int result = owner_check(s, o, true);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_DUPLICATE;
    begin_close(s);
    return C3X2_AM_OK;
}

int c3x2_am_local_revoke(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o)
{
    int result = owner_check(s, o, false);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_DUPLICATE;
    return fail(s, "owner_revoked");
}

int c3x2_am_local_bind(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                      const char *capture, uint32_t request_id)
{
    int result = owner_check(s, o, false);
    if (result != C3X2_AM_OK)
        return result;
    if (!c3x2_hex_id(capture) || !request_id)
        return C3X2_AM_INVALID;
    if (s->request.kind != C3X2_AM_INCOMING && !s->native_started)
        return C3X2_AM_WRONG_STATE;
    if (s->bound)
        return !strcmp(s->native_capture_id, capture) && s->what77_request_id == request_id ?
               C3X2_AM_DUPLICATE : C3X2_AM_STALE;
    memcpy(s->native_capture_id, capture, sizeof s->native_capture_id);
    s->what77_request_id = request_id;
    s->bound = true;
    s->media_retired = false;
    /* A late capture after close is tracked, never adopted by a successor.
     * The adapter's already queued end owns its eventual retirement. */
    return pump(s);
}

int c3x2_am_local_native_ack(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                            const char *capture, uint32_t request_id, bool success)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    if (request_id != s->what77_request_id)
        return C3X2_AM_STALE;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_WRONG_STATE;
    if (!success)
        return fail(s, "native_media_rejected");
    if (s->native_ack)
        return C3X2_AM_DUPLICATE;
    s->native_ack = true;
    return pump(s);
}

int c3x2_am_local_buffer(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                        const char *capture)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_WRONG_STATE;
    if (s->buffer_seen)
        return C3X2_AM_DUPLICATE;
    s->buffer_seen = true;
    return pump(s);
}

int c3x2_am_local_handoff(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                         const char *capture, const char *text, size_t size)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    if (s->request.kind == C3X2_AM_INCOMING || s->phase == C3X2_AM_CLOSING || !s->remote_sdp)
        return C3X2_AM_WRONG_STATE;
    if (!text || size != s->remote_size || memcmp(text, s->remote_sdp, size))
        return C3X2_AM_INVALID;
    if (s->remote_sent)
        return C3X2_AM_DUPLICATE;
    s->remote_sent = true;
    return pump(s);
}

/* Hold the candidates of a Home Call answer, and any end-of-candidates marker, in the
 * local ICE list until the station is answered. */
static char *home_answer_without_candidates(struct c3x2_am_local_session *s, const char *text,
                                            size_t size, size_t *out_size)
{
    char *out = malloc(size + 1);
    if (!out)
        return NULL;
    size_t used = 0;
    int mline = -1;
    const char *p = text, *end = text + size;
    while (p < end) {
        const char *newline = memchr(p, '\n', (size_t)(end - p));
        const char *next = newline ? newline + 1 : end;
        size_t body = (size_t)(next - p);
        while (body && (p[body - 1] == '\n' || p[body - 1] == '\r'))
            --body;
        if (body >= 2 && !memcmp(p, "m=", 2))
            ++mline;
        if (body == 19 && !memcmp(p, "a=end-of-candidates", 19)) {
            p = next;
            continue;
        }
        if (mline >= 0 && body > 12 && !memcmp(p, "a=candidate:", 12)) {
            const char *candidate = p + 2;
            size_t length = body - 2;
            bool known = false;
            for (unsigned i = 0; i < s->local_ice_count; ++i)
                known |= s->local_ice[i].mline == (unsigned)mline &&
                         s->local_ice[i].size == length &&
                         !memcmp(s->local_ice[i].text, candidate, length);
            if (!known && valid_ice(candidate, length, (unsigned)mline) &&
                s->local_ice_count < C3X2_AM_ICE_COUNT) {
                char *copy = copy_text(candidate, length);
                if (!copy) {
                    free(out);
                    return NULL;
                }
                s->local_ice[s->local_ice_count++] =
                    (struct c3x2_am_ice){.text = copy, .size = length, .mline = (unsigned)mline};
            }
            p = next;
            continue;
        }
        memcpy(out + used, p, (size_t)(next - p));
        used += (size_t)(next - p);
        p = next;
    }
    out[used] = 0;
    *out_size = used;
    return out;
}

int c3x2_am_local_sdp(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                      const char *capture, enum c3x2_am_sdp_type type,
                      const char *text, size_t size)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    enum c3x2_am_sdp_type expected = s->request.kind == C3X2_AM_INCOMING ? C3X2_AM_OFFER : C3X2_AM_ANSWER;
    if (s->phase == C3X2_AM_CLOSING || type != expected)
        return C3X2_AM_WRONG_STATE;
    if (!valid_sdp(text, size))
        return C3X2_AM_INVALID;
    char *stripped = NULL;
    if (s->request.kind == C3X2_AM_HOME) {
        stripped = home_answer_without_candidates(s, text, size, &size);
        if (!stripped)
            return fail(s, "allocation_failed");
        text = stripped;
    }
    if (s->local_sdp) {
        int same = size == s->local_size && !memcmp(text, s->local_sdp, size);
        free(stripped);
        return same ? C3X2_AM_DUPLICATE : C3X2_AM_INVALID;
    }
    s->local_sdp = stripped ? stripped : copy_text(text, size);
    if (!s->local_sdp)
        return fail(s, "allocation_failed");
    s->local_size = size;
    return pump(s);
}

int c3x2_am_local_candidate(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                            const char *capture, const char *text, size_t size, unsigned mline)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    return s->phase == C3X2_AM_CLOSING ? C3X2_AM_WRONG_STATE : store_ice(s, true, text, size, mline);
}

int c3x2_am_local_applied(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                         const char *capture, enum c3x2_am_sdp_type type)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    enum c3x2_am_sdp_type expected = s->request.kind == C3X2_AM_INCOMING ? C3X2_AM_ANSWER : C3X2_AM_OFFER;
    if (s->phase == C3X2_AM_CLOSING || type != expected || !s->remote_sent)
        return C3X2_AM_WRONG_STATE;
    if (s->remote_applied)
        return C3X2_AM_DUPLICATE;
    s->remote_applied = true;
    return pump(s);
}

int c3x2_am_local_connected(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                           const char *capture, bool connected)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_WRONG_STATE;
    if (!connected)
        return fail(s, "media_disconnected");
    if (s->connected)
        return C3X2_AM_DUPLICATE;
    s->connected = true;
    return pump(s);
}

int c3x2_am_local_incoming(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                          const char *capture)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING)
        return C3X2_AM_WRONG_STATE;
    if (s->incoming_audio)
        return C3X2_AM_DUPLICATE;
    s->incoming_audio = true;
    return pump(s);
}

int c3x2_am_local_accepted(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                          const char *capture)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase == C3X2_AM_CLOSING || !s->accept_sent)
        return C3X2_AM_WRONG_STATE;
    if (!authorized(s, &s->request))
        return fail(s, "owner_revoked");
    if (s->accepted)
        return C3X2_AM_DUPLICATE;
    s->accepted = true;
    s->phase = C3X2_AM_ACCEPTED;
    emit_event(s, C3X2_AM_EVENT_ACCEPTED, NULL, 0, 0);
    return C3X2_AM_OK;
}

int c3x2_am_local_idle(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o)
{
    int result = owner_check(s, o, false);
    if (result != C3X2_AM_OK)
        return result;
    if (s->native_idle)
        return C3X2_AM_DUPLICATE;
    s->native_idle = true;
    begin_close(s);
    return C3X2_AM_OK;
}

int c3x2_am_local_no_capture(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o)
{
    int result = owner_check(s, o, false);
    if (result != C3X2_AM_OK)
        return result;
    if (s->phase != C3X2_AM_CLOSING || s->bound)
        return C3X2_AM_WRONG_STATE;
    s->media_retired = true;
    finish_if_retired(s);
    return C3X2_AM_OK;
}

int c3x2_am_local_retired(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                         const char *capture)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    if (s->media_retired)
        return C3X2_AM_DUPLICATE;
    s->media_retired = true;
    if (s->phase != C3X2_AM_CLOSING)
        return fail(s, "media_retired");
    finish_if_retired(s);
    return C3X2_AM_OK;
}

void c3x2_am_local_media_lost(struct c3x2_am_local_session *s)
{
    if (s->phase == C3X2_AM_EMPTY)
        return;
    s->media_retired = true;
    finish_if_retired(s);
}

int c3x2_am_local_failed(struct c3x2_am_local_session *s, const struct c3x2_am_owner *o,
                        const char *capture, const char *reason)
{
    int result = capture_check(s, o, capture);
    if (result != C3X2_AM_OK)
        return result;
    return fixed_text(reason, 128, false) ? fail(s, reason) : C3X2_AM_INVALID;
}

int c3x2_am_local_release_media(struct c3x2_am_local_session *s)
{
    if (!s || s->phase == C3X2_AM_EMPTY || s->phase == C3X2_AM_CLOSING ||
        s->request.kind != C3X2_AM_HOME || s->media_released)
        return C3X2_AM_WRONG_STATE;
    if (s->in_callback)
        return C3X2_AM_REENTRANT;
    s->media_released = true;
    return pump(s);
}

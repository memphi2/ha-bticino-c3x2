/* Host and AArch64 tests for the AM local session core.
 * Every native/media operation is an explicit fake; no bus, MQTT, socket,
 * firmware executable, physical call, door or microphone is accessed. */
#include "../call/am_local_session.h"

#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

static const char capture[] = "cccccccccccccccccccccccccccccccc";
static const char other_capture[] = "dddddddddddddddddddddddddddddddd";
static const char offer[] = "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=local\r\nt=0 0\r\n";
static const char answer[] = "v=0\r\no=- 2 2 IN IP4 127.0.0.1\r\ns=local\r\nt=0 0\r\n";
static const char candidate[] = "candidate:1 1 UDP 1 127.0.0.1 4000 typ host";
static const uint32_t request_id = 171;

struct recorded_event {
    enum c3x2_am_event_type type;
    struct c3x2_am_owner owner;
    char capture[33], text[256];
    unsigned mline;
};

struct fixture {
    struct c3x2_am_local_session session;
    struct c3x2_am_request request;
    bool authorized, start_ok, sdp_ok, ice_ok, accept_ok, end_ok, reenter;
    unsigned starts, sdps, ices, accepts, ends, reentries;
    enum c3x2_am_end_mode end_mode;
    struct recorded_event events[128];
    unsigned count;
};

static struct c3x2_am_request request_for(enum c3x2_am_kind kind)
{
    struct c3x2_am_request request = {.kind = kind};
    memcpy(request.owner.owner_id, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", 33);
    memcpy(request.owner.epoch, "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", 33);
    request.owner.generation = 21;
    memcpy(request.entrance, "20", 3);
    /* No cloud module UUID is necessary for this local SCS entrance. */
    if (kind == C3X2_AM_INCOMING)
        (void)snprintf(request.call_id, sizeof request.call_id, "%s-987",
                       request.owner.epoch);
    return request;
}

static void check_request(struct fixture *f, const struct c3x2_am_request *request)
{
    assert(!strcmp(request->owner.owner_id, f->request.owner.owner_id));
    assert(!strcmp(request->owner.epoch, f->request.owner.epoch));
    assert(request->owner.generation == f->request.owner.generation);
    assert(request->kind == f->request.kind);
    assert(!strcmp(request->entrance, f->request.entrance));
    if (f->reenter) {
        assert(c3x2_am_local_close(&f->session, &request->owner) == C3X2_AM_REENTRANT);
        ++f->reentries;
    }
}

static bool authorize(void *ctx, const struct c3x2_am_request *request)
{
    struct fixture *f = ctx;
    check_request(f, request);
    return f->authorized;
}

static bool start_view(void *ctx, const struct c3x2_am_request *request,
                       const char *sdp, size_t size)
{
    struct fixture *f = ctx;
    check_request(f, request);
    assert(request->kind == C3X2_AM_VIEW);
    assert(size == strlen(offer) && !memcmp(sdp, offer, size));
    ++f->starts;
    return f->start_ok;
}

static bool remote_sdp(void *ctx, const struct c3x2_am_request *request,
                       const char *id, enum c3x2_am_sdp_type type,
                       const char *sdp, size_t size)
{
    struct fixture *f = ctx;
    check_request(f, request);
    assert(request->kind == C3X2_AM_INCOMING);
    assert(type == C3X2_AM_ANSWER);
    assert(!strcmp(id, capture));
    assert(size == strlen(answer) && !memcmp(sdp, answer, size));
    ++f->sdps;
    return f->sdp_ok;
}

static bool remote_ice(void *ctx, const struct c3x2_am_request *request,
                       const char *id, const char *ice, size_t size, unsigned mline)
{
    struct fixture *f = ctx;
    check_request(f, request);
    assert(!strcmp(id, capture));
    assert(size > 10 && !memcmp(ice, "candidate:", 10));
    assert(mline < 256);
    ++f->ices;
    return f->ice_ok;
}

static bool accept_native(void *ctx, const struct c3x2_am_request *request, const char *id)
{
    struct fixture *f = ctx;
    check_request(f, request);
    assert(!strcmp(id, capture));
    ++f->accepts;
    return f->accept_ok;
}

static bool end_native(void *ctx, const struct c3x2_am_request *request,
                       const char *id, enum c3x2_am_end_mode mode)
{
    struct fixture *f = ctx;
    check_request(f, request);
    assert(!*id || !strcmp(id, capture));
    ++f->ends;
    f->end_mode = mode;
    return f->end_ok;
}

static void emit(void *ctx, const struct c3x2_am_event *event)
{
    struct fixture *f = ctx;
    check_request(f, &event->request);
    assert(f->count < sizeof f->events / sizeof *f->events);
    struct recorded_event *copy = &f->events[f->count++];
    copy->type = event->type;
    copy->owner = event->request.owner;
    memcpy(copy->capture, event->native_capture_id, sizeof copy->capture);
    copy->mline = event->mline;
    assert(event->size < sizeof copy->text);
    if (event->size)
        memcpy(copy->text, event->text, event->size);
    copy->text[event->size] = 0;
}

static void init(struct fixture *f, enum c3x2_am_kind kind)
{
    memset(f, 0, sizeof *f);
    f->request = request_for(kind);
    f->authorized = f->start_ok = f->sdp_ok = f->ice_ok = f->accept_ok = f->end_ok = true;
    const struct c3x2_am_ops ops = {
        .authorize = authorize, .start_view = start_view,
        .remote_sdp = remote_sdp, .remote_ice = remote_ice,
        .accept_native = accept_native, .end_native = end_native, .emit = emit,
    };
    assert(c3x2_am_local_init(&f->session, &ops, f));
}

static unsigned events(const struct fixture *f, enum c3x2_am_event_type type)
{
    unsigned count = 0;
    for (unsigned i = 0; i != f->count; ++i)
        count += f->events[i].type == type;
    return count;
}

static void open_session(struct fixture *f)
{
    assert(c3x2_am_local_open(&f->session, &f->request) == C3X2_AM_OK);
    assert(f->starts == 0 && f->sdps == 0 && f->accepts == 0);
}

static void start_and_bind(struct fixture *f)
{
    open_session(f);
    if (f->request.kind == C3X2_AM_VIEW)
        assert(c3x2_am_local_offer(&f->session, &f->request.owner,
                                    offer, strlen(offer)) == C3X2_AM_OK);
    assert(c3x2_am_local_bind(&f->session, &f->request.owner,
                               capture, request_id) == C3X2_AM_OK);
}

static void ack_buffer(struct fixture *f)
{
    assert(c3x2_am_local_native_ack(&f->session, &f->request.owner,
                                     capture, request_id, true) == C3X2_AM_OK);
    assert(c3x2_am_local_buffer(&f->session, &f->request.owner, capture) == C3X2_AM_OK);
}

static void finish_bound(struct fixture *f, bool idle_first)
{
    const struct c3x2_am_owner owner = f->request.owner;
    if (f->session.phase != C3X2_AM_CLOSING)
        assert(c3x2_am_local_close(&f->session, &owner) == C3X2_AM_OK);
    assert(!c3x2_am_local_deinit(&f->session));
    if (idle_first) {
        assert(c3x2_am_local_idle(&f->session, &owner) == C3X2_AM_OK);
        assert(f->session.phase == C3X2_AM_CLOSING);
        assert(c3x2_am_local_retired(&f->session, &owner, capture) == C3X2_AM_OK);
    } else {
        assert(c3x2_am_local_retired(&f->session, &owner, capture) == C3X2_AM_OK);
        assert(f->session.phase == C3X2_AM_CLOSING);
        assert(c3x2_am_local_idle(&f->session, &owner) == C3X2_AM_OK);
    }
    assert(f->session.phase == C3X2_AM_EMPTY);
    assert(events(f, C3X2_AM_EVENT_ENDED) == 1);
    assert(c3x2_am_local_deinit(&f->session));
}

static void ready_view(struct fixture *f)
{
    start_and_bind(f);
    ack_buffer(f);
    assert(c3x2_am_local_handoff(&f->session, &f->request.owner, capture,
                                  offer, strlen(offer)) == C3X2_AM_OK);
    assert(c3x2_am_local_sdp(&f->session, &f->request.owner, capture,
                              C3X2_AM_ANSWER, answer, strlen(answer)) == C3X2_AM_OK);
    assert(c3x2_am_local_applied(&f->session, &f->request.owner,
                                  capture, C3X2_AM_OFFER) == C3X2_AM_OK);
    assert(c3x2_am_local_connected(&f->session, &f->request.owner, capture, true) == C3X2_AM_OK);
    assert(f->session.phase == C3X2_AM_READY);
    assert(f->sdps == 0); /* The call service is the only publisher of this Offer. */
}

static void test_validation_and_reservation(void)
{
    struct fixture f;
    init(&f, C3X2_AM_VIEW);
    assert(!c3x2_am_local_init(NULL, &f.session.ops, NULL));
    assert(!c3x2_am_local_init(&f.session, NULL, NULL));
    struct c3x2_am_request bad = f.request;
    bad.owner.owner_id[0] = 'A';
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    bad = f.request;
    bad.owner.generation = 0;
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    bad = f.request;
    memcpy(bad.entrance, "2x", 3);
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    bad = f.request;
    memset(bad.module_id, 'x', sizeof bad.module_id);
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    bad = f.request;
    memcpy(bad.call_id, "wrong", 6);
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    f.authorized = false;
    assert(c3x2_am_local_open(&f.session, &f.request) == C3X2_AM_UNAUTHORIZED);
    assert(f.session.phase == C3X2_AM_EMPTY && !f.starts);
    f.authorized = true;
    open_session(&f);
    assert(c3x2_am_local_open(&f.session, &f.request) == C3X2_AM_DUPLICATE);
    bad = f.request;
    ++bad.owner.generation;
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_BUSY);
    assert(c3x2_am_local_close(&f.session, &bad.owner) == C3X2_AM_STALE);
    bad = f.request;
    memcpy(bad.module_id, "different", 10);
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    assert(c3x2_am_local_bind(&f.session, &f.request.owner, capture, request_id) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_close(&f.session, &f.request.owner) == C3X2_AM_OK);
    assert(!f.ends && !f.starts && f.session.phase == C3X2_AM_EMPTY);
    assert(events(&f, C3X2_AM_EVENT_ENDED) == 1);
    assert(c3x2_am_local_deinit(&f.session));

    init(&f, C3X2_AM_INCOMING);
    bad = f.request;
    bad.call_id[32] = '_';
    assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    const char *bad_sequences[] = {"0", "01", "-1", "+1", "18446744073709551616", "1x"};
    for (unsigned i = 0; i != sizeof bad_sequences / sizeof *bad_sequences; ++i) {
        bad = f.request;
        (void)snprintf(bad.call_id, sizeof bad.call_id, "%s-%s", bad.owner.epoch, bad_sequences[i]);
        assert(c3x2_am_local_open(&f.session, &bad) == C3X2_AM_INVALID);
    }
    open_session(&f);
    assert(c3x2_am_local_close(&f.session, &f.request.owner) == C3X2_AM_OK);
    assert(!f.ends && c3x2_am_local_deinit(&f.session));
}

static void test_view_join(bool buffer_first)
{
    struct fixture f;
    init(&f, C3X2_AM_VIEW);
    start_and_bind(&f);
    const struct c3x2_am_owner *o = &f.request.owner;
    assert(c3x2_am_local_offer(&f.session, o, offer, strlen(offer)) == C3X2_AM_DUPLICATE);
    assert(f.starts == 1);
    assert(c3x2_am_local_answer(&f.session, o, answer, strlen(answer)) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_bind(&f.session, o, capture, request_id) == C3X2_AM_DUPLICATE);
    assert(c3x2_am_local_bind(&f.session, o, other_capture, request_id) == C3X2_AM_STALE);
    assert(c3x2_am_local_buffer(&f.session, o, other_capture) == C3X2_AM_STALE);
    assert(c3x2_am_local_native_ack(&f.session, o, capture, request_id + 1, true) == C3X2_AM_STALE);
    assert(!f.session.native_ack);
    assert(c3x2_am_local_ice(&f.session, o, candidate, strlen(candidate), 0) == C3X2_AM_OK);
    assert(c3x2_am_local_candidate(&f.session, o, capture, candidate, strlen(candidate), 0) == C3X2_AM_OK);
    assert(c3x2_am_local_sdp(&f.session, o, capture, C3X2_AM_OFFER, offer, strlen(offer)) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_sdp(&f.session, o, capture, C3X2_AM_ANSWER, answer, strlen(answer)) == C3X2_AM_OK);
    assert(c3x2_am_local_applied(&f.session, o, capture, C3X2_AM_OFFER) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_handoff(&f.session, o, capture, answer, strlen(answer)) == C3X2_AM_INVALID);
    assert(c3x2_am_local_handoff(&f.session, o, capture, offer, strlen(offer)) == C3X2_AM_OK);
    assert(c3x2_am_local_handoff(&f.session, o, capture, offer, strlen(offer)) == C3X2_AM_DUPLICATE);
    assert(c3x2_am_local_connected(&f.session, o, capture, true) == C3X2_AM_OK);
    assert(c3x2_am_local_applied(&f.session, o, capture, C3X2_AM_OFFER) == C3X2_AM_OK);
    assert(!f.count && !f.ices && !f.sdps);
    if (buffer_first) {
        assert(c3x2_am_local_buffer(&f.session, o, capture) == C3X2_AM_OK);
        assert(!f.count && !f.ices);
        assert(c3x2_am_local_native_ack(&f.session, o, capture, request_id, true) == C3X2_AM_OK);
    } else {
        assert(c3x2_am_local_native_ack(&f.session, o, capture, request_id, true) == C3X2_AM_OK);
        assert(!f.count && !f.ices);
        assert(c3x2_am_local_buffer(&f.session, o, capture) == C3X2_AM_OK);
    }
    assert(f.count == 3 && f.ices == 1 && !f.sdps);
    assert(f.events[0].type == C3X2_AM_EVENT_ANSWER && !strcmp(f.events[0].text, answer));
    assert(f.events[1].type == C3X2_AM_EVENT_ICE);
    assert(f.events[2].type == C3X2_AM_EVENT_READY);
    assert(c3x2_am_local_native_ack(&f.session, o, capture, request_id, true) == C3X2_AM_DUPLICATE);
    assert(c3x2_am_local_buffer(&f.session, o, capture) == C3X2_AM_DUPLICATE);
    assert(c3x2_am_local_ice(&f.session, o, candidate, strlen(candidate), 0) == C3X2_AM_DUPLICATE);
    assert(c3x2_am_local_candidate(&f.session, o, capture, candidate, strlen(candidate), 0) == C3X2_AM_DUPLICATE);
    assert(f.ices == 1 && f.count == 3);
    finish_bound(&f, buffer_first);
    assert(f.end_mode == C3X2_AM_END_VIEW && f.ends == 1);
}

static void test_incoming_role_and_acceptance(void)
{
    struct fixture f;
    init(&f, C3X2_AM_INCOMING);
    start_and_bind(&f);
    const struct c3x2_am_owner *o = &f.request.owner;
    assert(c3x2_am_local_offer(&f.session, o, offer, strlen(offer)) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_answer(&f.session, o, answer, strlen(answer)) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_accepted(&f.session, o, capture) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_accept(&f.session, o) == C3X2_AM_OK);
    assert(c3x2_am_local_accept(&f.session, o) == C3X2_AM_DUPLICATE);
    assert(c3x2_am_local_sdp(&f.session, o, capture, C3X2_AM_OFFER, offer, strlen(offer)) == C3X2_AM_OK);
    assert(c3x2_am_local_candidate(&f.session, o, capture, candidate, strlen(candidate), 0) == C3X2_AM_OK);
    assert(c3x2_am_local_ice(&f.session, o, candidate, strlen(candidate), 0) == C3X2_AM_OK);
    ack_buffer(&f);
    assert(f.count == 2 && f.events[0].type == C3X2_AM_EVENT_OFFER);
    assert(f.events[1].type == C3X2_AM_EVENT_ICE && !f.ices && !f.accepts);
    assert(c3x2_am_local_answer(&f.session, o, answer, strlen(answer)) == C3X2_AM_OK);
    assert(f.sdps == 1 && !f.ices);
    assert(c3x2_am_local_answer(&f.session, o, answer, strlen(answer)) == C3X2_AM_DUPLICATE);
    assert(c3x2_am_local_applied(&f.session, o, capture, C3X2_AM_OFFER) == C3X2_AM_WRONG_STATE);
    assert(c3x2_am_local_connected(&f.session, o, capture, true) == C3X2_AM_OK);
    assert(!f.accepts && !events(&f, C3X2_AM_EVENT_READY));
    assert(c3x2_am_local_applied(&f.session, o, capture, C3X2_AM_ANSWER) == C3X2_AM_OK);
    assert(f.ices == 1 && events(&f, C3X2_AM_EVENT_READY) == 1 && !f.accepts);
    assert(c3x2_am_local_incoming(&f.session, o, capture) == C3X2_AM_OK);
    assert(f.accepts == 1 && f.session.phase == C3X2_AM_ACCEPTING);
    assert(!events(&f, C3X2_AM_EVENT_ACCEPTED)); /* Queued is not accepted. */
    assert(c3x2_am_local_accepted(&f.session, o, other_capture) == C3X2_AM_STALE);
    assert(c3x2_am_local_accepted(&f.session, o, capture) == C3X2_AM_OK);
    assert(c3x2_am_local_accepted(&f.session, o, capture) == C3X2_AM_DUPLICATE);
    assert(events(&f, C3X2_AM_EVENT_ACCEPTED) == 1);
    assert(c3x2_am_local_incoming(&f.session, o, capture) == C3X2_AM_DUPLICATE);
    assert(f.accepts == 1 && !f.starts);
    finish_bound(&f, false);
    assert(f.end_mode == C3X2_AM_END_CALL);
}

static void test_close_pending_capture(void)
{
    for (unsigned late = 0; late != 2; ++late) {
        struct fixture f;
        init(&f, C3X2_AM_VIEW);
        open_session(&f);
        const struct c3x2_am_owner *o = &f.request.owner;
        assert(c3x2_am_local_offer(&f.session, o, offer, strlen(offer)) == C3X2_AM_OK);
        assert(c3x2_am_local_close(&f.session, o) == C3X2_AM_OK);
        assert(c3x2_am_local_close(&f.session, o) == C3X2_AM_DUPLICATE);
        assert(f.ends == 1 && f.end_mode == C3X2_AM_END_VIEW);
        assert(c3x2_am_local_idle(&f.session, o) == C3X2_AM_OK);
        assert(f.session.phase == C3X2_AM_CLOSING && !events(&f, C3X2_AM_EVENT_ENDED));
        struct c3x2_am_request successor = f.request;
        ++successor.owner.generation;
        assert(c3x2_am_local_open(&f.session, &successor) == C3X2_AM_BUSY);
        if (late) {
            assert(c3x2_am_local_bind(&f.session, o, capture, request_id) == C3X2_AM_OK);
            assert(c3x2_am_local_no_capture(&f.session, o) == C3X2_AM_WRONG_STATE);
            assert(c3x2_am_local_native_ack(&f.session, o, capture, request_id, true) == C3X2_AM_WRONG_STATE);
            assert(c3x2_am_local_retired(&f.session, o, other_capture) == C3X2_AM_STALE);
            assert(c3x2_am_local_retired(&f.session, o, capture) == C3X2_AM_OK);
        } else {
            assert(c3x2_am_local_no_capture(&f.session, o) == C3X2_AM_OK);
        }
        assert(f.ends == 1 && f.session.phase == C3X2_AM_EMPTY);
        assert(events(&f, C3X2_AM_EVENT_ENDED) == 1);
        assert(c3x2_am_local_bind(&f.session, o, capture, request_id) == C3X2_AM_STALE);
        assert(c3x2_am_local_deinit(&f.session));
    }
}

static void test_termination_and_revocation(void)
{
    struct fixture f;
    init(&f, C3X2_AM_INCOMING);
    start_and_bind(&f);
    finish_bound(&f, true);
    assert(f.end_mode == C3X2_AM_DECLINE);

    init(&f, C3X2_AM_VIEW);
    ready_view(&f);
    struct c3x2_am_owner stale = f.request.owner;
    stale.epoch[0] = '0';
    assert(c3x2_am_local_idle(&f.session, &stale) == C3X2_AM_STALE);
    assert(c3x2_am_local_revoke(&f.session, &stale) == C3X2_AM_STALE);
    f.authorized = false;
    assert(c3x2_am_local_accept(&f.session, &f.request.owner) == C3X2_AM_UNAUTHORIZED);
    assert(!f.accepts);
    assert(c3x2_am_local_revoke(&f.session, &f.request.owner) == C3X2_AM_IO);
    assert(f.ends == 1 && events(&f, C3X2_AM_EVENT_FAILED) == 1);
    finish_bound(&f, false);

    init(&f, C3X2_AM_VIEW);
    start_and_bind(&f);
    f.authorized = false;
    assert(c3x2_am_local_buffer(&f.session, &f.request.owner, capture) == C3X2_AM_IO);
    assert(f.session.phase == C3X2_AM_CLOSING && f.ends == 1);
    assert(!strcmp(f.events[0].text, "owner_revoked"));
    finish_bound(&f, true);

    init(&f, C3X2_AM_VIEW);
    ready_view(&f);
    assert(c3x2_am_local_idle(&f.session, &f.request.owner) == C3X2_AM_OK);
    assert(f.end_mode == C3X2_AM_RELEASE_ONLY && f.ends == 1);
    assert(c3x2_am_local_retired(&f.session, &f.request.owner, capture) == C3X2_AM_OK);
    assert(c3x2_am_local_deinit(&f.session));

    init(&f, C3X2_AM_VIEW);
    ready_view(&f);
    assert(c3x2_am_local_retired(&f.session, &f.request.owner, capture) == C3X2_AM_IO);
    assert(f.ends == 1 && !events(&f, C3X2_AM_EVENT_ENDED));
    assert(c3x2_am_local_idle(&f.session, &f.request.owner) == C3X2_AM_OK);
    assert(events(&f, C3X2_AM_EVENT_ENDED) == 1 && c3x2_am_local_deinit(&f.session));
}

static void test_failures_and_bounds(void)
{
    struct fixture f;
    init(&f, C3X2_AM_VIEW);
    f.start_ok = false;
    open_session(&f);
    assert(c3x2_am_local_offer(&f.session, &f.request.owner, offer, strlen(offer)) == C3X2_AM_IO);
    assert(f.starts == 1 && !f.ends && f.session.phase == C3X2_AM_EMPTY);
    assert(events(&f, C3X2_AM_EVENT_FAILED) == 1 && events(&f, C3X2_AM_EVENT_ENDED) == 1);
    assert(c3x2_am_local_deinit(&f.session));

    init(&f, C3X2_AM_VIEW);
    start_and_bind(&f);
    assert(c3x2_am_local_native_ack(&f.session, &f.request.owner,
                                     capture, request_id, false) == C3X2_AM_IO);
    assert(!f.sdps && !events(&f, C3X2_AM_EVENT_READY));
    finish_bound(&f, true);

    init(&f, C3X2_AM_VIEW);
    ready_view(&f);
    f.ice_ok = false;
    f.end_ok = false;
    assert(c3x2_am_local_ice(&f.session, &f.request.owner,
                              candidate, strlen(candidate), 0) == C3X2_AM_IO);
    assert(f.ends == 1 && events(&f, C3X2_AM_EVENT_FAILED) == 1);
    assert(!events(&f, C3X2_AM_EVENT_ENDED));
    finish_bound(&f, false);

    init(&f, C3X2_AM_VIEW);
    start_and_bind(&f);
    assert(c3x2_am_local_offer(&f.session, &f.request.owner, "v=0\0x", 5) == C3X2_AM_INVALID);
    assert(c3x2_am_local_ice(&f.session, &f.request.owner, "candidate:x\n", 12, 0) == C3X2_AM_INVALID);
    assert(c3x2_am_local_ice(&f.session, &f.request.owner, candidate, strlen(candidate), 256) == C3X2_AM_INVALID);
    for (unsigned i = 0; i != C3X2_AM_ICE_COUNT; ++i) {
        char text[128];
        int size = snprintf(text, sizeof text, "candidate:%u 1 UDP 1 127.0.0.1 4000 typ host", i);
        assert(size > 0);
        assert(c3x2_am_local_ice(&f.session, &f.request.owner, text, (size_t)size, 0) == C3X2_AM_OK);
    }
    const char overflow[] = "candidate:overflow 1 UDP 1 127.0.0.1 4000 typ host";
    assert(c3x2_am_local_ice(&f.session, &f.request.owner,
                              overflow, strlen(overflow), 0) == C3X2_AM_IO);
    assert(!f.ices && !strcmp(f.events[0].text, "ice_limit"));
    finish_bound(&f, true);
}

static void test_reentrancy_and_late_auth_loss(void)
{
    struct fixture f;
    init(&f, C3X2_AM_VIEW);
    f.reenter = true;
    ready_view(&f);
    assert(f.reentries > 8 && f.ends == 0);
    assert(c3x2_am_local_incoming(&f.session, &f.request.owner, capture) == C3X2_AM_OK);
    assert(c3x2_am_local_accept(&f.session, &f.request.owner) == C3X2_AM_OK);
    assert(f.accepts == 1);
    f.authorized = false;
    assert(c3x2_am_local_accepted(&f.session, &f.request.owner, capture) == C3X2_AM_IO);
    assert(!events(&f, C3X2_AM_EVENT_ACCEPTED) && f.ends == 1);
    finish_bound(&f, false);
}

int main(void)
{
    test_validation_and_reservation();
    test_view_join(false);
    test_view_join(true);
    test_incoming_role_and_acceptance();
    test_close_pending_capture();
    test_termination_and_revocation();
    test_failures_and_bounds();
    test_reentrancy_and_late_auth_loss();
    puts("am_local_session: ownership, join, both SDP roles and retirement PASS");
    return 0;
}

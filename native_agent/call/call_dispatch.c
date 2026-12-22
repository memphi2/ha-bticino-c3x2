#include "call_dispatch.h"
#include "recipient.h"

#include <stdio.h>
#include <string.h>

static bool is_end_frame(const struct c3x2_call_dispatch *dispatch, const char *frame)
{
    /* An end frame or a talk key alone does not prove that this generation has ended;
     * keep its pending media handoff until idle or an explicit release. */
    return strcmp(frame, C3X2_CALL_IDLE) == 0 ||
           c3x2_station_frame(frame, C3X2_CALL_RELEASE_PREFIX, dispatch->station);
}

void c3x2_dispatch_init(struct c3x2_call_dispatch *dispatch, const char *base_dir,
                        c3x2_dispatch_begin_fn on_begin,
                        c3x2_dispatch_caller_fn on_caller,
                        c3x2_dispatch_end_fn on_end, void *ctx)
{
    *dispatch = (struct c3x2_call_dispatch){.on_begin = on_begin,
                                             .on_caller = on_caller,
                                             .on_end = on_end,
                                             .ctx = ctx};
    if (base_dir)
        snprintf(dispatch->base_dir, sizeof dispatch->base_dir, "%s", base_dir);
}

static enum c3x2_dispatch_result end_call(struct c3x2_call_dispatch *dispatch)
{
    if (!dispatch->owner.active)
        return C3X2_DISPATCH_IGNORED;
    uint64_t generation = dispatch->owner.generation;
    dispatch->ring_seen = false;
    dispatch->caller_seen = false;
    dispatch->caller[0] = '\0';
    c3x2_call_end(&dispatch->owner, generation);
    if (dispatch->on_end)
        dispatch->on_end(dispatch->ctx, generation);
    return C3X2_DISPATCH_ENDED;
}

enum c3x2_dispatch_result c3x2_dispatch_frame(struct c3x2_call_dispatch *dispatch,
                                               const char *frame)
{
    if (!dispatch || !frame)
        return C3X2_DISPATCH_IGNORED;
    if (is_end_frame(dispatch, frame))
        return end_call(dispatch);
    char station[C3X2_STATION_MAX + 1];
    if (c3x2_ring_station(frame, station)) {
        if (dispatch->owner.active) {
            /* A repeated MQTT notification belongs to the existing
             * generation. Never launch a second controller or transport. */
            return C3X2_DISPATCH_DUPLICATE;
        }
        uint64_t generation = c3x2_begin_entrance(&dispatch->owner, dispatch->base_dir);
        if (!generation)
            return C3X2_DISPATCH_IGNORED;
        dispatch->ring_seen = true;
        dispatch->caller_seen = false;
        dispatch->caller[0] = '\0';
        memcpy(dispatch->station, station, sizeof station);
        if (dispatch->on_begin &&
            !dispatch->on_begin(dispatch->ctx, generation, dispatch->owner.remote)) {
            c3x2_call_end(&dispatch->owner, generation);
            dispatch->ring_seen = false;
            return C3X2_DISPATCH_IGNORED;
        }
        return C3X2_DISPATCH_STARTED;
    }
    char caller[C3X2_UNIT_ADDRESS_MAX + 1];
    if (c3x2_frame_unit(frame, C3X2_ENTRANCE_CALLER_PREFIX, caller) && dispatch->owner.active &&
        dispatch->ring_seen) {
        if (dispatch->caller_seen)
            /* One generation has one caller. A second unit's frame never
             * retargets media that was negotiated for the first. */
            return strcmp(caller, dispatch->caller) ? C3X2_DISPATCH_IGNORED :
                                                      C3X2_DISPATCH_DUPLICATE;
        dispatch->caller_seen = true;
        memcpy(dispatch->caller, caller, sizeof caller);
        if (dispatch->on_caller)
            dispatch->on_caller(dispatch->ctx, dispatch->owner.generation, dispatch->caller);
        return C3X2_DISPATCH_CALLER;
    }
    return C3X2_DISPATCH_IGNORED;
}

void c3x2_dispatch_disconnect(struct c3x2_call_dispatch *dispatch)
{
    if (!dispatch)
        return;
    if (dispatch->owner.active)
        (void)end_call(dispatch);
    dispatch->ring_seen = false;
    dispatch->caller_seen = false;
    dispatch->caller[0] = '\0';
}

bool c3x2_dispatch_active(const struct c3x2_call_dispatch *dispatch)
{
    return dispatch && dispatch->owner.active;
}

uint64_t c3x2_dispatch_generation(const struct c3x2_call_dispatch *dispatch)
{
    return dispatch ? dispatch->owner.generation : 0;
}

bool c3x2_dispatch_caller_seen(const struct c3x2_call_dispatch *dispatch)
{
    return dispatch && dispatch->caller_seen;
}

const char *c3x2_dispatch_caller(const struct c3x2_call_dispatch *dispatch)
{
    return dispatch && dispatch->caller_seen ? dispatch->caller : "";
}

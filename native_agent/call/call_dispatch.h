#ifndef C3X2_CALL_DISPATCH_H
#define C3X2_CALL_DISPATCH_H

#include "call_owner.h"
#include "unit_address.h"

#include <stdbool.h>
#include <stdint.h>

/* The bus frames that start and end an entrance call. The ring
 * (c3x2_entrance_ring) names no unit; its fourth field is not compared. The
 * caller frame that follows names the unit, *8*9#1#4*<where>##; only a valid
 * unit address is a caller. */
#define C3X2_ENTRANCE_CALLER_PREFIX "*8*9#1#4*"
#define C3X2_CALL_IDLE "*#8**35*0*0*0##"
#define C3X2_CALL_RELEASE_PREFIX "*8*201#1*"
#define C3X2_TALK_KEY_UP "*8*85##"

enum c3x2_dispatch_result {
    C3X2_DISPATCH_IGNORED,
    C3X2_DISPATCH_STARTED,
    C3X2_DISPATCH_DUPLICATE,
    C3X2_DISPATCH_CALLER,
    C3X2_DISPATCH_ENDED,
};

typedef bool (*c3x2_dispatch_begin_fn)(void *ctx, uint64_t generation,
                                       enum participant recipient);
typedef void (*c3x2_dispatch_caller_fn)(void *ctx, uint64_t generation,
                                        const char *entrance);
typedef void (*c3x2_dispatch_end_fn)(void *ctx, uint64_t generation);

struct c3x2_call_dispatch {
    struct call_owner owner;
    char base_dir[128];
    bool ring_seen;
    bool caller_seen;
    char caller[C3X2_UNIT_ADDRESS_MAX + 1]; /* the ringing unit, set with caller_seen */
    char station[C3X2_STATION_MAX + 1];      /* the address the ring named */
    c3x2_dispatch_begin_fn on_begin;
    c3x2_dispatch_caller_fn on_caller;
    c3x2_dispatch_end_fn on_end;
    void *ctx;
};

/* The dispatch object owns only call state. It never writes the marker and
 * never sends a bus frame; the caller decides how to launch the selected
 * local/app recipient. */
void c3x2_dispatch_init(struct c3x2_call_dispatch *dispatch, const char *base_dir,
                        c3x2_dispatch_begin_fn on_begin,
                        c3x2_dispatch_caller_fn on_caller,
                        c3x2_dispatch_end_fn on_end, void *ctx);

enum c3x2_dispatch_result c3x2_dispatch_frame(struct c3x2_call_dispatch *dispatch,
                                               const char *frame);

/* A broker reconnect invalidates all queued observations and callbacks. */
void c3x2_dispatch_disconnect(struct c3x2_call_dispatch *dispatch);

bool c3x2_dispatch_active(const struct c3x2_call_dispatch *dispatch);
uint64_t c3x2_dispatch_generation(const struct c3x2_call_dispatch *dispatch);
bool c3x2_dispatch_caller_seen(const struct c3x2_call_dispatch *dispatch);
/* The unit whose caller frame this generation has seen, else "". */
const char *c3x2_dispatch_caller(const struct c3x2_call_dispatch *dispatch);

#endif

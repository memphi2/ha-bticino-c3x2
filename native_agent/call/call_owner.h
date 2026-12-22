#ifndef C3X2_CALL_OWNER_H
#define C3X2_CALL_OWNER_H

#include <stdbool.h>
#include <stdint.h>

enum participant { CALL_FREE, CALL_APP, CALL_HA, CALL_PANEL };
enum accept_result {
    CALL_DISPATCH, CALL_BUSY, CALL_DUPLICATE, CALL_STALE, CALL_WAIT_MEDIA, CALL_READY
};

struct call_leg {
    uint64_t generation;
    uint64_t connection;
    enum participant who;
};

struct call_owner {
    uint64_t generation;
    uint64_t last_connection;
    uint64_t connections[CALL_PANEL + 1];
    bool ready[CALL_PANEL + 1];
    bool active;
    bool pending;
    uint8_t remote; /* CALL_FREE, CALL_HA or CALL_APP, fixed until call end. */
    uint64_t claimant;
};

/* One instance per station control loop. Only the station's ring and end
 * observations begin/end a generation. Authenticate before opening a leg.
 * Queued callbacks carry the leg by value; discard every leg on restart. */
/* Select the only remote participant allowed to open a leg. Panel stays local.
 * A conflicting selection during an active ring returns zero. */
uint64_t c3x2_call_begin_routed(struct call_owner *call, enum participant remote);
bool c3x2_call_open(struct call_owner *call, uint64_t generation, enum participant who,
               struct call_leg *leg);
enum accept_result c3x2_call_media_ready(struct call_owner *call, struct call_leg leg);
enum accept_result c3x2_call_claim(struct call_owner *call, struct call_leg leg);
bool c3x2_call_leave(struct call_owner *call, struct call_leg leg);
bool c3x2_call_end(struct call_owner *call, uint64_t generation);
#endif

#include "call_dispatch.h"
#include "recipient.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Frames for station 11. */
#define C3X2_ENTRANCE_RING "*8*1#1#4#21*11##"
#define C3X2_CALL_END "*8*3#1#4*411##"
#define C3X2_CALL_END_SHORT "*8*3#1#4*11##"
#define C3X2_CALL_END_LEGACY "*8*3#5#4*411##"
#define C3X2_CALL_RELEASE "*8*201#1*11##"

struct observations {
    int starts;
    int callers;
    int ends;
    uint64_t generation;
    enum participant recipient;
};

static bool started(void *ctx, uint64_t generation, enum participant recipient)
{
    struct observations *seen = ctx;
    seen->starts++;
    seen->generation = generation;
    seen->recipient = recipient;
    return true;
}

static void ended(void *ctx, uint64_t generation)
{
    struct observations *seen = ctx;
    assert(generation == seen->generation);
    seen->ends++;
}

/* The outdoor unit of the running pass. */
static const char *unit = "20";

static void caller(void *ctx, uint64_t generation, const char *entrance)
{
    struct observations *seen = ctx;
    assert(generation == seen->generation);
    assert(strcmp(entrance, unit) == 0);
    seen->callers++;
}

static void exercise(const char *base, enum participant recipient)
{
    char caller_frame[48], other_frame[48];
    snprintf(caller_frame, sizeof caller_frame, C3X2_ENTRANCE_CALLER_PREFIX "%s##", unit);
    snprintf(other_frame, sizeof other_frame, C3X2_ENTRANCE_CALLER_PREFIX "%s##",
             strcmp(unit, "21") ? "21" : "20");
    struct observations seen = {0};
    struct c3x2_call_dispatch dispatch;
    uint64_t first_generation;
    assert(c3x2_write_recipient(base, recipient));
    c3x2_dispatch_init(&dispatch, base, started, caller, ended, &seen);

    assert(c3x2_dispatch_frame(&dispatch, C3X2_ENTRANCE_RING) ==
           C3X2_DISPATCH_STARTED);
    assert(seen.starts == 1 && seen.recipient == recipient);
    first_generation = seen.generation;
    assert(c3x2_dispatch_active(&dispatch));
    assert(c3x2_dispatch_frame(&dispatch, C3X2_ENTRANCE_RING) ==
           C3X2_DISPATCH_DUPLICATE);
    assert(seen.starts == 1);
    /* What names no outdoor unit is no caller: empty, letters, an indoor
     * station, too long, a path, an audio-only or a view caller. */
    const char *no_caller[] = {
        "*8*9#1#4*##", "*8*9#1#4*2a##", "*8*9#1#4*11##", "*8*9#1#4*2000000000000000##",
        "*8*9#1#4*../20##", "*8*9#1#4*20#", "*8*9#1#4*20#2", "*8*9#1#4*20###",
        "*8*9#5#4*20##",
    };
    for (size_t i = 0; i < sizeof no_caller / sizeof no_caller[0]; i++) {
        assert(c3x2_dispatch_frame(&dispatch, no_caller[i]) == C3X2_DISPATCH_IGNORED);
        assert(!c3x2_dispatch_caller_seen(&dispatch) && !*c3x2_dispatch_caller(&dispatch));
    }
    assert(c3x2_dispatch_frame(&dispatch, caller_frame) ==
           C3X2_DISPATCH_CALLER);
    assert(c3x2_dispatch_caller_seen(&dispatch) && seen.callers == 1);
    assert(!strcmp(c3x2_dispatch_caller(&dispatch), unit));
    assert(c3x2_dispatch_frame(&dispatch, caller_frame) ==
           C3X2_DISPATCH_DUPLICATE);
    assert(seen.callers == 1);
    /* A second unit's caller and an answer frame do not create, retarget or end a call. */
    assert(c3x2_dispatch_frame(&dispatch, other_frame) ==
           C3X2_DISPATCH_IGNORED);
    assert(!strcmp(c3x2_dispatch_caller(&dispatch), unit) && seen.callers == 1);

    /* Answering may precede media readiness. The end frames below and the
     * talk-key pair must not retire that pending handoff. */
    struct call_leg leg;
    assert(c3x2_call_open(&dispatch.owner, first_generation, recipient, &leg));
    assert(c3x2_call_claim(&dispatch.owner, leg) == CALL_WAIT_MEDIA);
    const char *answer_frames[] = {
        C3X2_CALL_END,
        C3X2_CALL_END_SHORT,
        C3X2_CALL_END_LEGACY,
        "*8*84##",
        C3X2_TALK_KEY_UP,
        "*8*2#1#4*11##",
    };
    for (size_t i = 0; i < sizeof answer_frames / sizeof answer_frames[0]; i++) {
        assert(c3x2_dispatch_frame(&dispatch, answer_frames[i]) ==
               C3X2_DISPATCH_IGNORED);
        assert(c3x2_dispatch_active(&dispatch));
        assert(c3x2_dispatch_generation(&dispatch) == first_generation);
        assert(c3x2_dispatch_caller_seen(&dispatch));
        assert(seen.starts == 1 && seen.ends == 0);
    }
    assert(c3x2_call_media_ready(&dispatch.owner, leg) == CALL_DISPATCH);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_CALL_IDLE) ==
           C3X2_DISPATCH_ENDED);
    assert(seen.ends == 1 && !c3x2_dispatch_active(&dispatch));
    assert(!*c3x2_dispatch_caller(&dispatch));
    assert(c3x2_call_media_ready(&dispatch.owner, leg) == CALL_STALE);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_CALL_IDLE) ==
           C3X2_DISPATCH_IGNORED);
    assert(seen.ends == 1);

    /* The next ring gets a new generation and the current marker is read
     * only at that ring, not while the previous call is active. The ring's
     * fourth field and station address are the station's, never the unit. */
    assert(c3x2_dispatch_frame(&dispatch, "*8*1#1#4#22*12##") ==
           C3X2_DISPATCH_STARTED);
    assert(c3x2_dispatch_generation(&dispatch) != first_generation);
    /* During a conversation the same key pair requests hangup, but the
     * dispatcher waits for the station's resulting idle notification. */
    assert(c3x2_dispatch_frame(&dispatch, "*8*84##") ==
           C3X2_DISPATCH_IGNORED);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_TALK_KEY_UP) ==
           C3X2_DISPATCH_IGNORED);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_CALL_END_SHORT) ==
           C3X2_DISPATCH_IGNORED);
    assert(c3x2_dispatch_active(&dispatch) && seen.ends == 1);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_CALL_IDLE) ==
           C3X2_DISPATCH_ENDED);
    assert(seen.ends == 2);

    assert(c3x2_dispatch_frame(&dispatch, C3X2_ENTRANCE_RING) ==
           C3X2_DISPATCH_STARTED);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_CALL_RELEASE) ==
           C3X2_DISPATCH_ENDED);
    assert(seen.ends == 3);
}

int main(void)
{
    char base[] = "/tmp/c3x2-dispatch-XXXXXX";
    assert(mkdtemp(base));
    const char *units[] = {"20", "21", "20#2"};
    for (size_t i = 0; i < sizeof units / sizeof units[0]; i++) {
        unit = units[i];
        exercise(base, CALL_APP);
        exercise(base, CALL_HA);
    }
    const char *no_ring[] = {"*8*1#1#4#*11##", "*8*1#1#4#21*##", "*8*1#1#4#2a*11##",
                             "*8*1#1#2#21*11##", "*8*1#5#4#20*11##", "*8*1#1#4#21*11#",
                             "*8*1#1#4#21#2*11##"};
    for (size_t i = 0; i < sizeof no_ring / sizeof no_ring[0]; i++)
        assert(!c3x2_entrance_ring(no_ring[i]));
    assert(c3x2_entrance_ring(C3X2_ENTRANCE_RING) && c3x2_entrance_ring("*8*1#1#4#4021*12##"));

    struct c3x2_call_dispatch dispatch;
    struct observations seen = {0};
    c3x2_dispatch_init(&dispatch, base, started, caller, ended, &seen);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_ENTRANCE_RING) ==
           C3X2_DISPATCH_STARTED);
    c3x2_dispatch_disconnect(&dispatch);
    assert(seen.starts == 1 && seen.ends == 1);
    assert(!c3x2_dispatch_active(&dispatch));

    /* The release ends the call only towards the address its ring named. */
    char station[C3X2_STATION_MAX + 1];
    assert(c3x2_ring_station("*8*1#1#4#21*12##", station) && !strcmp(station, "12"));
    assert(!c3x2_ring_station("*8*1#1#4#21*12345##", station));
    assert(c3x2_dispatch_frame(&dispatch, "*8*1#1#4#21*12##") == C3X2_DISPATCH_STARTED);
    assert(c3x2_dispatch_frame(&dispatch, C3X2_CALL_RELEASE) == C3X2_DISPATCH_IGNORED);
    assert(c3x2_dispatch_frame(&dispatch, "*8*201#1*121##") == C3X2_DISPATCH_IGNORED);
    assert(c3x2_dispatch_active(&dispatch));
    assert(c3x2_dispatch_frame(&dispatch, "*8*201#1*12##") == C3X2_DISPATCH_ENDED);
    assert(seen.starts == 2 && seen.ends == 2);
    assert(c3x2_station_frame("*8*2#1#4*12##", "*8*2#1#4*", "12"));
    assert(!c3x2_station_frame("*8*2#1#4*1##", "*8*2#1#4*", "12"));
    assert(!c3x2_station_frame("*8*2#1#4*12##", "*8*2#1#4*", ""));
    assert(c3x2_write_recipient(base, CALL_APP));
    assert(rmdir(base) == 0);
    return 0;
}

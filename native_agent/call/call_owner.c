#include "call_owner.h"
#include "recipient.h"

static uint64_t begin(struct call_owner *call, enum participant remote)
{
    if (call->active)
        return call->remote == remote ? call->generation : 0;
    if (call->generation == UINT64_MAX)
        return 0;
    *call = (struct call_owner){.generation = call->generation + 1,
                                .active = true, .remote = remote};
    return call->generation;
}

uint64_t c3x2_call_begin_routed(struct call_owner *call, enum participant remote)
{
    if (remote != CALL_APP && remote != CALL_HA)
        return 0;
    return begin(call, remote);
}

static bool current(const struct call_owner *call, uint64_t generation)
{
    return call->active && call->generation == generation;
}

static bool valid_participant(enum participant who)
{
    return who == CALL_APP || who == CALL_HA || who == CALL_PANEL;
}

static bool connected(const struct call_owner *call, struct call_leg leg)
{
    return current(call, leg.generation) && valid_participant(leg.who) &&
           leg.connection && call->connections[leg.who] == leg.connection;
}

bool c3x2_call_open(struct call_owner *call, uint64_t generation, enum participant who,
               struct call_leg *leg)
{
    if (!leg || !current(call, generation) || !valid_participant(who) ||
        (call->remote && who != CALL_PANEL && who != call->remote) ||
        call->connections[who] || call->last_connection == UINT64_MAX)
        return false;
    call->connections[who] = ++call->last_connection;
    call->ready[who] = who == CALL_PANEL;
    *leg = (struct call_leg){generation, call->last_connection, who};
    return true;
}

enum accept_result c3x2_call_media_ready(struct call_owner *call, struct call_leg leg)
{
    if (!connected(call, leg))
        return CALL_STALE;
    call->ready[leg.who] = true;
    if (call->claimant == leg.connection && call->pending) {
        call->pending = false;
        return CALL_DISPATCH;
    }
    return CALL_READY;
}

enum accept_result c3x2_call_claim(struct call_owner *call, struct call_leg leg)
{
    if (!connected(call, leg))
        return CALL_STALE;
    if (call->claimant == leg.connection)
        return CALL_DUPLICATE;
    if (call->claimant)
        return CALL_BUSY;
    call->claimant = leg.connection;
    call->pending = !call->ready[leg.who];
    return call->pending ? CALL_WAIT_MEDIA : CALL_DISPATCH;
}

bool c3x2_call_leave(struct call_owner *call, struct call_leg leg)
{
    if (!connected(call, leg))
        return false;
    call->connections[leg.who] = 0;
    call->ready[leg.who] = false;
    if (call->claimant == leg.connection && call->pending) {
        call->claimant = 0;
        call->pending = false;
    }
    /* After dispatch the outcome may be unknown. Only c3x2_call_end releases it. */
    return true;
}

bool c3x2_call_end(struct call_owner *call, uint64_t generation)
{
    if (!current(call, generation))
        return false;
    *call = (struct call_owner){.generation = generation};
    return true;
}

/* Only the controller's incoming entrance-call branch may call this entry.
 * Duplicate start notifications belong to the current call even if the user
 * has already changed the preference for the next one. */
uint64_t c3x2_begin_entrance(struct call_owner *call, const char *base_dir)
{
    if (call->active)
        return (call->remote == CALL_HA || call->remote == CALL_APP) ? call->generation : 0;
    return c3x2_call_begin_routed(call, c3x2_read_recipient(base_dir));
}

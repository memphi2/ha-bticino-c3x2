#ifndef C3X2_STREAM_LIMITS_H
#define C3X2_STREAM_LIMITS_H

/* What HA may ask of the entrance stream: the agent checks a request against
 * it (src/stream_settings.c), the AM adapter every stored value at a video
 * start (call/am_local_hook.c). field is the value's place in that start
 * frame. door_session.py offers the same ranges; tests/test_stream_limits.py
 * compares the two. */
static const struct c3x2_stream_limit {
    const char *key;
    long low, high;
    int step, field;
} c3x2_stream_limits[] = {
    {"width", 96, 1920, 2, 10},
    {"height", 64, 1080, 2, 11},
    {"fps", 1, 30, 1, 8},
    {"bitrate", 100000, 30720000, 1, 7},
};
#define C3X2_STREAM_LIMITS (sizeof c3x2_stream_limits / sizeof *c3x2_stream_limits)

#endif

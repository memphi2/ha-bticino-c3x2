#ifndef C3X2_UNIT_ADDRESS_H
#define C3X2_UNIT_ADDRESS_H

#include <stdbool.h>
#include <stddef.h>
#include <string.h>

/* The SCS address of an outdoor unit as the caller frame names it:
 * *8*9#<kind>#<mode>*<where>##. It is the device type 2 followed by the
 * unit's number, with an optional qualifier after '#' for a unit behind an
 * apartment interface (20, 21, 20#2). Anything else names no entrance. */
#define C3X2_UNIT_ADDRESS_MAX 15

static inline bool c3x2_unit_address(const char *where)
{
    size_t length = where ? strlen(where) : 0;
    size_t digits = 0;
    if (length < 2 || length > C3X2_UNIT_ADDRESS_MAX || where[0] != '2' ||
        where[1] < '0' || where[1] > '9')
        return false;
    for (const char *p = where; *p; p++) {
        if (*p >= '0' && *p <= '9')
            digits++;
        else if (*p != '#' || !digits)
            return false;
        else
            digits = 0;
    }
    return digits > 0;
}

/* The unit a frame of the shape <prefix><where>## names; false for any other
 * frame and for an address that names no unit. */
static inline bool c3x2_frame_unit(const char *frame, const char *prefix,
                                   char out[C3X2_UNIT_ADDRESS_MAX + 1])
{
    size_t head = strlen(prefix), length = frame ? strlen(frame) : 0;
    if (length < head + 4 || length - head - 2 > C3X2_UNIT_ADDRESS_MAX ||
        strncmp(frame, prefix, head) || strcmp(frame + length - 2, "##"))
        return false;
    memcpy(out, frame + head, length - head - 2);
    out[length - head - 2] = '\0';
    return c3x2_unit_address(out);
}

/* This station's SCS address as a frame names it: one to four digits,
 * for example 11. */
#define C3X2_STATION_MAX 4

/* An outdoor unit rings this station: *8*1#1#4#<n>*<station>##. <n> does not
 * name the unit, so it is not compared; the caller frame that follows names it. The
 * last field is the address of the station that rings, which this returns
 * in station when it is given. */
static inline bool c3x2_ring_station(const char *frame, char station[C3X2_STATION_MAX + 1])
{
    static const char head[] = "*8*1#1#4#";
    if (!frame || strncmp(frame, head, sizeof head - 1))
        return false;
    const char *p = frame + sizeof head - 1;
    size_t field = strspn(p, "0123456789");
    if (!field || field > 5 || p[field] != '*')
        return false;
    p += field + 1;
    field = strspn(p, "0123456789");
    if (!field || field > C3X2_STATION_MAX || strcmp(p + field, "##"))
        return false;
    if (station) {
        memcpy(station, p, field);
        station[field] = '\0';
    }
    return true;
}

static inline bool c3x2_entrance_ring(const char *frame)
{
    return c3x2_ring_station(frame, NULL);
}

static inline bool c3x2_floor_frame(const char *frame, const char *head)
{
    size_t length = strlen(head);
    if (!frame || strncmp(frame, head, length))
        return false;
    const char *p = frame + length;
    size_t field = strspn(p, "0123456789");
    return field && field <= C3X2_STATION_MAX && !strcmp(p + field, "##");
}

/* The floor bell of this apartment: *8*1#13#2*<station>## when pressed,
 * *8*9#13#2*<station>## when released. Neither is a call of its own, and
 * neither takes anything from an entrance call. */
static inline bool c3x2_floor_call(const char *frame)
{
    return c3x2_floor_frame(frame, "*8*1#13#2*");
}

static inline bool c3x2_floor_release(const char *frame)
{
    return c3x2_floor_frame(frame, "*8*9#13#2*");
}

/* A frame <prefix><station>## naming exactly this station address. */
static inline bool c3x2_station_frame(const char *frame, const char *prefix,
                                      const char *station)
{
    size_t head = strlen(prefix), length = station ? strlen(station) : 0;
    return frame && length && !strncmp(frame, prefix, head) &&
           !strncmp(frame + head, station, length) && !strcmp(frame + head + length, "##");
}

#endif

#ifndef C3X2_AM_BUILD_H
#define C3X2_AM_BUILD_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <glib.h>

#include "code_patch.h"

enum {
    AM_TOP_REQUESTS = 0x38,
    AM_TOP_MONITOR = 0x40,
    AM_STATE_PENDING = 0x3b0,
    AM_MESSAGE_ID = 0x18,
    AM_MESSAGE_CHANNEL = 0x30,
    AM_MESSAGE_DIRECTION = 0x2c,
    AM_MESSAGE_FRAME = 8,
};

/* Adapter for the one supported build of the call service; am_build_load
 * refuses any other. It changes no account or authentication setting. The
 * free-channel option is applied by c3x2_am_build_free_channel and only
 * where the SHA-256 matches. */
struct c3x2_am_build {
    uintptr_t base;
    void *top;
    unsigned char *state;
    void *local_rtc;
    bool bus_gate_owned;
    bool (*filter)(void *, void *, void *);
    void (*view)(void *, void *);
    void (*tvcc_view)(void *, void *);
    bool (*home_audio)(void *);
    void (*ring_incoming)(void *);
    uint32_t (*stack_send)(void *, const char *, void *);
    void (*notify)(void *, void *);
    void (*remote_sdp)(void *, void *, int);
    void (*remote_ice)(void *, void *);
    void (*accept)(void *);
    void (*set_state)(void *, int);
    void (*end)(void *, void *);
    void (*free_rtc)(void **);
    char *(*scs_address)(void *);
    int (*new_open)(void **);
    int (*parse_open)(const char *, void **);
    int (*print_open)(void *, char **);
    void (*free_open_message)(void **);
    int (*parse_json)(const char *, void **);
    int (*print_json)(void *, char **, int);
    void (*free_json)(void **);
};

bool c3x2_am_build_load(struct c3x2_am_build *);
bool c3x2_am_build_attach(struct c3x2_am_build *, GMainContext *, void *);
bool c3x2_am_build_idle(const struct c3x2_am_build *);
bool c3x2_am_build_needs_gui_ready(const struct c3x2_am_build *);
bool c3x2_am_build_owned(const struct c3x2_am_build *);
bool c3x2_am_build_prepare(struct c3x2_am_build *, const char *entrance,
                             const char *remote_offer);
/* Frees the context of a ring that Home Assistant receives, so that prepare()
 * can install the local one. False when the ring was already offered. */
bool c3x2_am_build_take_ring(struct c3x2_am_build *);
/* tvcc: the unit is a CCTV camera. */
bool c3x2_am_build_start_view(struct c3x2_am_build *, const char *entrance, bool tvcc);
bool c3x2_am_build_home_ready(const struct c3x2_am_build *);
bool c3x2_am_build_start_home(struct c3x2_am_build *, const char *, const char *);
bool c3x2_am_build_ring_home(struct c3x2_am_build *);
bool c3x2_am_build_sdp(struct c3x2_am_build *, const char *, bool answer);
bool c3x2_am_build_ice(struct c3x2_am_build *, const char *, unsigned);
bool c3x2_am_build_notify(struct c3x2_am_build *, const char *json);
/* Passes one buffer notice on before a caller or peer has been claimed. */
bool c3x2_am_build_observe_buffer(struct c3x2_am_build *, const char *json);
bool c3x2_am_build_accept(struct c3x2_am_build *);
bool c3x2_am_build_end(struct c3x2_am_build *, bool decline);
void c3x2_am_build_forget(struct c3x2_am_build *);
int c3x2_am_build_kind(const struct c3x2_am_build *);
int c3x2_am_build_scs_state(const struct c3x2_am_build *);
/* The release frame to send when a session ends, or false when none is due. */
bool c3x2_am_build_display_free(const struct c3x2_am_build *, char frame[16]);
bool c3x2_am_build_entrance(const struct c3x2_am_build *, const char *);
void c3x2_am_build_applied(struct c3x2_am_build *);
/* Stop only the locally owned signaling join before native teardown. */
void c3x2_am_build_begin_close(struct c3x2_am_build *);
/* The free-channel option: other stations and Home Assistant can start a view
 * while this station's screen is on. */
enum c3x2_code_patch c3x2_am_build_free_channel(const struct c3x2_am_build *);
/* Whether a view we started has settled. */
bool c3x2_am_build_view_settled(const struct c3x2_am_build *);

#endif

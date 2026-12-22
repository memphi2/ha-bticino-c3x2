#define _GNU_SOURCE
#include "am_build.h"
#include "unit_address.h"

#include <dlfcn.h>
#include <fcntl.h>
#include <link.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define AM_SHA256 "44b0ef1fb3fd45ac5063b216235bdb0d37053b9fa126bef1ad9a5987315d75e7"
#define RTC_OFFSET 0x898u
#define PHASE_OFFSET 0x894u
#define BUS_GATE_OFFSET 0x42cu
#define RTC_TIMER_OFFSET 0x888u
#define HOME_KIND 15
#define HOME_TYPE 2
#define FREE_CHANNEL_OFFSET 0x1cffcu

extern bool json_string(const char *, size_t, const char *const *, char *, size_t);

static void *read_pointer(const void *p, size_t offset)
{
    void *value;
    memcpy(&value, (const unsigned char *)p + offset, sizeof value);
    return value;
}

static void write_pointer(void *p, size_t offset, void *value)
{
    memcpy((unsigned char *)p + offset, &value, sizeof value);
}

static int read_int(const void *p, size_t offset)
{
    int value;
    memcpy(&value, (const unsigned char *)p + offset, sizeof value);
    return value;
}

static void write_int(void *p, size_t offset, int value)
{
    memcpy((unsigned char *)p + offset, &value, sizeof value);
}

static int find_main(struct dl_phdr_info *info, size_t size, void *userdata)
{
    (void)size;
    if (info->dlpi_name && *info->dlpi_name)
        return 0;
    *(uintptr_t *)userdata = info->dlpi_addr;
    return 1;
}

static bool supported_executable(void)
{
    unsigned char data[16384];
    struct stat info;
    int fd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return false;
    bool ok = !fstat(fd, &info) && S_ISREG(info.st_mode) && info.st_size > 0 &&
              info.st_size < 1048576;
    GChecksum *sum = g_checksum_new(G_CHECKSUM_SHA256);
    ssize_t count = 0;
    while (ok && (count = read(fd, data, sizeof data)) > 0)
        g_checksum_update(sum, data, (gsize)count);
    if (!ok || count < 0)
        ok = false;
    else
        ok = !strcmp(g_checksum_get_string(sum), AM_SHA256);
    g_checksum_free(sum);
    close(fd);
    return ok;
}

bool c3x2_am_build_load(struct c3x2_am_build *f)
{
    if (!f || !supported_executable())
        return false;
    memset(f, 0, sizeof *f);
    dl_iterate_phdr(find_main, &f->base);
    if (!f->base)
        return false;
#define ORIGINAL(field, offset) do { \
        uintptr_t address = f->base + (offset); \
        _Static_assert(sizeof f->field == sizeof address, "AArch64 function ABI"); \
        memcpy(&f->field, &address, sizeof address); \
    } while (0)
    ORIGINAL(filter, 0x13df0);
    ORIGINAL(view, 0x292b0);
    ORIGINAL(tvcc_view, 0x29f60);
    ORIGINAL(home_audio, 0x18710);
    ORIGINAL(ring_incoming, 0x3bd40);
    ORIGINAL(notify, 0x17720);
    ORIGINAL(remote_sdp, 0x3b010);
    ORIGINAL(remote_ice, 0x3b0f0);
    ORIGINAL(accept, 0x3c380);
    ORIGINAL(set_state, 0x16fd0);
    ORIGINAL(end, 0x1fed0);
    ORIGINAL(free_rtc, 0x3b1d0);
    ORIGINAL(scs_address, 0x193e0);
#undef ORIGINAL
#define IMPORT(field, name) do { \
        void *address = dlsym(RTLD_DEFAULT, name); \
        if (!address) return false; \
        memcpy(&f->field, &address, sizeof address); \
    } while (0)
    IMPORT(new_open, "new_openmsg_cmd");
    IMPORT(parse_open, "buf_to_openmsg");
    IMPORT(print_open, "openmsg_to_buf");
    IMPORT(free_open_message, "free_message");
    IMPORT(parse_json, "jsonbuf_to_jsonmsg");
    IMPORT(print_json, "jsonmsg_to_jsonbuf");
    IMPORT(free_json, "free_json_msg");
#undef IMPORT
    return true;
}

enum c3x2_code_patch c3x2_am_build_free_channel(const struct c3x2_am_build *f)
{
    static const char expected_sha256[] =
        "0b6546c338619e4d45cd080fc15cb4550508ae7330caab0a6761062ae5f7b49b";
    static const unsigned char replacement[] = {0x1f, 0x20, 0x03, 0xd5};
    if (!f || !f->base)
        return C3X2_CODE_FAILED;
    return c3x2_code_replace(f->base + FREE_CHANNEL_OFFSET, expected_sha256,
                             replacement, sizeof replacement);
}

bool c3x2_am_build_attach(struct c3x2_am_build *f, GMainContext *context,
                            void *top)
{
    if (!f || !f->base || !top || !context || (f->top && f->top != top))
        return false;
    unsigned char *state = read_pointer(top, 0x20);
    if (!state || read_pointer(state, 0) != context)
        return false;
    f->top = top;
    f->state = state;
    return true;
}

bool c3x2_am_build_owned(const struct c3x2_am_build *f)
{
    return f && f->state && f->local_rtc &&
           read_pointer(f->state, RTC_OFFSET) == f->local_rtc;
}

bool c3x2_am_build_display_free(const struct c3x2_am_build *f, char frame[16])
{
    if (!f || !f->state || !read_int(f->state, 0x508))
        return false;
    int station = read_int(f->state, 0x1d8);
    if (station < 0 || station > 99)
        return false;
    /* The release frame we send when our session ends. */
    char *text = g_strdup_printf("*8*201#0*1%d##", station);
    memcpy(frame, text, strlen(text) + 1);
    g_free(text);
    return true;
}

int c3x2_am_build_kind(const struct c3x2_am_build *f)
{
    return f && f->state ? read_int(f->state, 0x3c8) : -1;
}

int c3x2_am_build_scs_state(const struct c3x2_am_build *f)
{
    return f && f->state ? read_int(f->state, 0x1a8) : -1;
}

bool c3x2_am_build_idle(const struct c3x2_am_build *f)
{
    return f && f->state && c3x2_am_build_scs_state(f) == 0 &&
           !read_pointer(f->state, RTC_OFFSET);
}

bool c3x2_am_build_needs_gui_ready(const struct c3x2_am_build *f)
{
    return c3x2_am_build_idle(f) && !read_int(f->state, BUS_GATE_OFFSET) &&
           !read_int(f->state, 0x484) && c3x2_am_build_view_settled(f);
}

bool c3x2_am_build_entrance(const struct c3x2_am_build *f, const char *entrance)
{
    if (!f || !f->state || !entrance)
        return false;
    void *current = read_pointer(f->state, 0x1b8);
    if (!current)
        current = read_pointer(f->state, 0x1b0);
    if (!current)
        return false;
    char *address = f->scs_address(current);
    bool same = address && !strcmp(address, entrance);
    g_free(address);
    return same;
}

bool c3x2_am_build_take_ring(struct c3x2_am_build *f)
{
    if (!f || !f->state || f->local_rtc || c3x2_am_build_kind(f) != 1)
        return false;
    unsigned char *rtc = read_pointer(f->state, RTC_OFFSET);
    if (!rtc)
        return true;
    /* Refuse a context that is already in use. */
    if (read_pointer(rtc, 0) || read_pointer(rtc, 0x10))
        return false;
    GSource *timer = read_pointer(f->state, RTC_TIMER_OFFSET);
    if (timer && !g_source_is_destroyed(timer))
        g_source_destroy(timer);
    write_pointer(f->state, RTC_TIMER_OFFSET, NULL);
    f->free_rtc((void **)(f->state + RTC_OFFSET));
    return !read_pointer(f->state, RTC_OFFSET);
}

bool c3x2_am_build_prepare(struct c3x2_am_build *f, const char *entrance,
                             const char *remote_offer)
{
    if (!f || !f->state || !c3x2_unit_address(entrance) ||
        read_pointer(f->state, RTC_OFFSET))
        return false;
    /* A new, locally authorized RTC context. Cloud pairing, tokens and
     * account state are neither read nor changed. */
    unsigned char *rtc = g_malloc0(0x70);
    write_pointer(rtc, 8, remote_offer ? g_strdup(remote_offer) : NULL);
    write_pointer(rtc, 0x68, g_strdup(entrance));
    write_pointer(f->state, RTC_OFFSET, rtc);
    f->local_rtc = rtc;
    write_int(f->state, 0x520, 0);
    write_int(f->state, 0x524, 0);
    write_int(f->state, PHASE_OFFSET, remote_offer ? 5 : 0);
    return true;
}

bool c3x2_am_build_start_view(struct c3x2_am_build *f, const char *entrance, bool tvcc)
{
    if (!c3x2_am_build_owned(f) || !c3x2_unit_address(entrance) ||
        c3x2_am_build_scs_state(f) != 0)
        return false;
    int station = read_int(f->state, 0x1d8);
    if (station < 0 || station > 99)
        return false;
    int bus_gate = read_int(f->state, BUS_GATE_OFFSET);
    if (bus_gate != 0 && bus_gate != 1)
        return false;
    void *message = NULL;
    if (f->new_open(&message) || !message)
        return false;
    /* Open the view of one unit with this station's address, built from the
     * entrance alone, so a unit needs no inventory row. */
    /* A CCTV camera is opened with 86, an outdoor unit with 4. */
    char *frame = g_strdup_printf("*8*%d#1%d*%s##", tvcc ? 86 : 4, station, entrance);
    void **open = (void **)((unsigned char *)message + AM_MESSAGE_FRAME);
    bool ok = !f->parse_open(frame, open);
    g_free(frame);
    write_int(message, 0, 1);
    if (ok) {
        write_int(message, AM_MESSAGE_CHANNEL, 4);
        write_int(message, 0x38, 2);
        /* A local-only view holds this gate until the native leg has
         * settled. */
        if (!bus_gate) {
            write_int(f->state, BUS_GATE_OFFSET, 1);
            f->bus_gate_owned = true;
        }
        write_int(f->state, 0x54c, 1);
        if (tvcc) {
            f->tvcc_view(f->top, message);
        } else {
            (void)f->filter(f->top, NULL, NULL);
            f->view(f->top, message);
        }
    }
    f->free_open_message(&message);
    return ok;
}

bool c3x2_am_build_home_ready(const struct c3x2_am_build *f)
{
    return c3x2_am_build_idle(f) && c3x2_am_build_view_settled(f) &&
           read_int(f->state, 0x37c) == 1 && read_int(f->state, BUS_GATE_OFFSET) == 1 &&
           !read_int(f->state, 0x484) && !read_pointer(f->state, 0x88) &&
           !read_pointer(f->state, AM_STATE_PENDING);
}

bool c3x2_am_build_start_home(struct c3x2_am_build *f, const char *module, const char *offer)
{
    if (!c3x2_am_build_home_ready(f) || !module || !offer || !f->stack_send)
        return false;
    const char *identity = read_pointer(f->state, 0x8a8);
    int station = read_int(f->state, 0x1d8);
    int aux = read_int(f->state, 0x3a4);
    if (!identity || g_ascii_strcasecmp(module, identity) || station < 0 || station > 99 ||
        (aux != 0 && aux != 1))
        return false;

    /* Local session authorization is already established. Set up a Home
     * Call, leaving cloud and account state alone. */
    f->local_rtc = g_malloc0(0x70);
    write_pointer(f->local_rtc, 8, g_strdup(offer));
    write_pointer(f->state, RTC_OFFSET, f->local_rtc);
    write_int(f->state, 0x3c8, HOME_KIND);
    write_int(f->state, 0x3cc, HOME_TYPE);
    write_int(f->state, 0x520, 0);
    write_int(f->state, 0x524, 0);
    write_int(f->state, 0x54c, 0);
    write_int(f->state, PHASE_OFFSET, 5);
    f->set_state(f->top, 1);
    if (aux) {
        (void)f->home_audio(f->top);
    } else {
        /* Ask for the Home Call channel (*8*80#6#2) and track its
         * acknowledgement. */
        uint32_t *pending = g_malloc0(0x30);
        char *frame = g_strdup_printf("*8*80#6#2*1%d##", station);
        uint32_t id = f->stack_send(f->top, frame, NULL);
        g_free(frame);
        if (id) {
            pending[0] = 13;
            pending[1] = id;
            write_pointer(f->state, AM_STATE_PENDING,
                          g_list_append(read_pointer(f->state, AM_STATE_PENDING), pending));
        } else {
            g_free(pending);
            f->set_state(f->top, 0);
            c3x2_am_build_forget(f);
            return false;
        }
    }
    /* The ring itself is started by c3x2_am_build_ring_home once the media
     * start (*7*79#1) of this setup has been acknowledged. */
    return true;
}

/* Start the ring for the Home Call set up by start_home, only after its
 * media start (*7*79#1) is acknowledged. */
bool c3x2_am_build_ring_home(struct c3x2_am_build *f)
{
    if (!c3x2_am_build_owned(f) || c3x2_am_build_kind(f) != HOME_KIND)
        return false;
    f->ring_incoming(f->top);
    return true;
}

bool c3x2_am_build_sdp(struct c3x2_am_build *f, const char *sdp, bool answer)
{
    if (!c3x2_am_build_owned(f) || !sdp || !answer)
        return false;
    g_free(read_pointer(f->local_rtc, 8));
    write_pointer(f->local_rtc, 8, g_strdup(sdp));
    f->remote_sdp(f->top, f->local_rtc, 1);
    write_int(f->state, PHASE_OFFSET, 4);
    return true;
}

bool c3x2_am_build_ice(struct c3x2_am_build *f, const char *ice, unsigned mline)
{
    if (!c3x2_am_build_owned(f) || !ice || mline > 7)
        return false;
    g_free(read_pointer(f->local_rtc, 0x30));
    write_pointer(f->local_rtc, 0x30, g_strdup(ice));
    write_int(f->local_rtc, 0x38, (int)mline);
    f->remote_ice(f->top, f->local_rtc);
    return true;
}

static bool deliver_notification(struct c3x2_am_build *f, const char *json)
{
    if (!f || !f->state || !f->top || !json)
        return false;
    void *message = NULL;
    if (f->parse_json(json, &message) || !message)
        return false;
    f->notify(f->top, message);
    f->free_json(&message);
    return true;
}

bool c3x2_am_build_notify(struct c3x2_am_build *f, const char *json)
{
    return c3x2_am_build_owned(f) && deliver_notification(f, json);
}

bool c3x2_am_build_observe_buffer(struct c3x2_am_build *f, const char *json)
{
    /* Pass the notification on once. We claim nothing here. */
    const char *path[] = {"method", NULL};
    char method[64];
    return json && !c3x2_am_build_owned(f) &&
           json_string(json, strlen(json), path, method, sizeof method) &&
           !strcmp(method, "webrtc.onBufferTrigger") && deliver_notification(f, json);
}

void c3x2_am_build_applied(struct c3x2_am_build *f)
{
    if (c3x2_am_build_owned(f))
        /* Our signaling is done; media readiness is checked separately. */
        write_int(f->state, PHASE_OFFSET, 6);
}

void c3x2_am_build_begin_close(struct c3x2_am_build *f)
{
    if (!c3x2_am_build_owned(f))
        return;
    /* Nothing late of the closed session may join the next one. */
    write_int(f->state, PHASE_OFFSET, 0);
    write_int(f->state, 0x524, 0);
}

bool c3x2_am_build_view_settled(const struct c3x2_am_build *f)
{
    return f && f->state && c3x2_am_build_scs_state(f) == 0 &&
           !read_pointer(f->state, 0x90) &&
           !read_pointer(f->state, 0x1b0) && !read_pointer(f->state, 0x1b8);
}

bool c3x2_am_build_accept(struct c3x2_am_build *f)
{
    if (!c3x2_am_build_owned(f) || !read_int(f->state, 0x520))
        return false;
    int kind = c3x2_am_build_kind(f);
    if (kind != 1 && kind != 5 && kind != 105)
        return false;
    f->accept(f->top);
    return true;
}

bool c3x2_am_build_end(struct c3x2_am_build *f, bool decline)
{
    if (!c3x2_am_build_owned(f))
        return false;
    c3x2_am_build_begin_close(f);
    if (decline) {
        /* Declining ends only our part of the call. */
        write_int(f->local_rtc, 0x60, 1);
        return true;
    }
    write_int(f->state, 0x54c, 0);
    (void)f->filter(f->top, NULL, NULL);
    f->set_state(f->top, 6);
    f->end(f->top, NULL);
    return true;
}

void c3x2_am_build_forget(struct c3x2_am_build *f)
{
    if (!f)
        return;
    if (c3x2_am_build_owned(f))
    {
        c3x2_am_build_begin_close(f);
        f->free_rtc((void **)(f->state + RTC_OFFSET));
        if (f->bus_gate_owned && read_int(f->state, BUS_GATE_OFFSET) == 1)
            write_int(f->state, BUS_GATE_OFFSET, 0);
    }
    f->local_rtc = NULL;
    f->bus_gate_owned = false;
}

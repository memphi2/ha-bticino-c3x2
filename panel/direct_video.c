/* Only the UI thread touches Wayland objects. The appsink holds one latest sample. */
#include "direct_video.h"
#include "lvgl.h"
#include "src/drivers/wayland/lv_wayland_private.h"
#include "dmabuf.h"
#include "viewport.h"
#include <gst/app/gstappsrc.h>
#include <gst/app/gstappsink.h>
#include <gst/allocators/gstdmabuf.h>
#include <gst/video/video.h>
#include <string.h>
#include <poll.h>
#include <unistd.h>

#define NV12 ((uint32_t)0x3231564e)
#define IMPLICIT UINT64_C(0x00ffffffffffffff)
struct frame {
    bool cancelled;
    struct video_rect source;
    GstSample *sample;
    struct wl_buffer *buffer;
    struct zwp_linux_buffer_params_v1 *params;
};
static struct frame frames[3];
static struct {
    struct wl_subcompositor *subcompositor;
    struct zwp_linux_dmabuf_v1 *dma;
    struct wp_viewporter *porter;
    struct wl_surface *surface;
    struct wl_subsurface *sub;
    struct wp_viewport *viewport;
    bool linear, implicit, failed, presented, revealed;
    GstElement *pipeline;
    GstAppSrc *src;
    GstAppSink *sink;
} output;

struct video_rect video_rect(int ratio)
{
    int w = LV_MIN(1024, (576 * ratio + 5000) / 10000);
    int h = LV_MIN(576, (1024 * 10000 + ratio / 2) / ratio);
    return (struct video_rect){(1024-w)/2, (600-h)/2, w, h};
}

int video_bars(int ratio, struct video_rect bars[4])
{
    struct video_rect r = video_rect(ratio);
    int n = 0;
    if (r.y) bars[n++] = (struct video_rect){0, 0, 1024, r.y};
    if (r.y + r.h < 600) bars[n++] = (struct video_rect){0, r.y + r.h, 1024, 600 - r.y - r.h};
    if (r.x) bars[n++] = (struct video_rect){0, r.y, r.x, r.h};
    if (r.x + r.w < 1024) bars[n++] = (struct video_rect){r.x + r.w, r.y, 1024 - r.x - r.w, r.h};
    return n;
}

/* Tell the compositor where the window covers the picture below it. The
 * request takes effect with the next window frame. */
static void set_opaque(int ratio, bool aperture)
{
    lv_display_t *display = lv_display_get_default();
    struct wl_surface *window = display ? lv_wayland_get_window_surface(display) : NULL;
    if (!window) return;
    struct wl_region *region = wl_compositor_create_region(lv_wl_ctx.wl_compositor);
    if (!region) return;
    struct video_rect bars[4] = {{0, 0, 1024, 600}};
    int n = aperture ? video_bars(ratio, bars) : 1;
    for (int i = 0; i < n; i++) wl_region_add(region, bars[i].x, bars[i].y, bars[i].w, bars[i].h);
    wl_surface_set_opaque_region(window, region);
    wl_region_destroy(region);
}

void direct_reveal(int ratio)
{
    set_opaque(ratio, true);
    output.revealed = true;
}

static void format(void *data, struct zwp_linux_dmabuf_v1 *dma, uint32_t fourcc)
{
    (void)data; (void)dma;
    if (fourcc == NV12) output.implicit = true;
}

static void modifier(void *data, struct zwp_linux_dmabuf_v1 *dma, uint32_t fourcc,
                     uint32_t hi, uint32_t lo)
{
    (void)data; (void)dma;
    if (fourcc != NV12) return;
    uint64_t value = ((uint64_t)hi << 32) | lo;
    if (value == 0) output.linear = true;
    if (value == IMPLICIT) output.implicit = true;
}

static const struct zwp_linux_dmabuf_v1_listener formats = {format, modifier};

static void global(void *data, struct wl_registry *r, uint32_t name,
                   const char *iface, uint32_t version)
{
    (void)data;
    if (!strcmp(iface, "wl_subcompositor") && !output.subcompositor)
        output.subcompositor = wl_registry_bind(r,name,&wl_subcompositor_interface,1);
    if (!strcmp(iface, "wp_viewporter") && !output.porter)
        output.porter = wl_registry_bind(r,name,&wp_viewporter_interface,1);
    if (!strcmp(iface, "zwp_linux_dmabuf_v1") && !output.dma && version >= 3) {
        output.dma = wl_registry_bind(r,name,&zwp_linux_dmabuf_v1_interface,3);
        if (output.dma) zwp_linux_dmabuf_v1_add_listener(output.dma,&formats,NULL);
    }
}
static void removed(void *data, struct wl_registry *r, uint32_t name)
{ (void)data; (void)r; (void)name; }
static const struct wl_registry_listener globals = {global,removed};

static bool open_surface(int ratio)
{
    struct wl_display *d = lv_wl_ctx.wl_display;
    if (!d) return false;
    struct wl_registry *registry = wl_display_get_registry(d);
    if (!registry) return false;
    wl_registry_add_listener(registry,&globals,NULL);
    bool ok = wl_display_roundtrip(d) >= 0 && wl_display_roundtrip(d) >= 0;
    wl_registry_destroy(registry);
    if (!ok || !output.subcompositor || !output.porter || !(output.linear || output.implicit))
        return false;
    struct wl_surface *parent = lv_wayland_get_window_surface(lv_display_get_default());
    output.surface = wl_compositor_create_surface(lv_wl_ctx.wl_compositor);
    if (!output.surface) return false;
    output.sub = wl_subcompositor_get_subsurface(output.subcompositor,output.surface,parent);
    output.viewport = wp_viewporter_get_viewport(output.porter,output.surface);
    if (!output.sub || !output.viewport) return false;
    struct wl_region *empty = wl_compositor_create_region(lv_wl_ctx.wl_compositor);
    if (!empty) return false;
    wl_surface_set_input_region(output.surface,empty);
    wl_region_destroy(empty);
    struct video_rect rect = video_rect(ratio);
    wl_subsurface_place_below(output.sub,parent);
    wl_subsurface_set_position(output.sub,rect.x,rect.y);
    wp_viewport_set_destination(output.viewport,rect.w,rect.h);
    wl_subsurface_set_desync(output.sub);
    wl_surface_commit(parent);
    return true;
}

static void clear_frame(struct frame *f)
{
    if (f->buffer) wl_buffer_destroy(f->buffer);
    if (f->params) zwp_linux_buffer_params_v1_destroy(f->params);
    if (f->sample) gst_sample_unref(f->sample);
    *f = (struct frame){0};
}

static void released(void *data, struct wl_buffer *buffer)
{
    (void)buffer;
    clear_frame(data);
}
static const struct wl_buffer_listener release_listener = {released};

static void created(void *data, struct zwp_linux_buffer_params_v1 *params, struct wl_buffer *buffer)
{
    struct frame *f = data;
    zwp_linux_buffer_params_v1_destroy(params);
    f->params = NULL;
    f->buffer = buffer;
    if (f->cancelled) {
        clear_frame(f);
        return;
    }
    wl_buffer_add_listener(buffer,&release_listener,f);
    wp_viewport_set_source(output.viewport,wl_fixed_from_int(f->source.x),
                           wl_fixed_from_int(f->source.y),wl_fixed_from_int(f->source.w),
                           wl_fixed_from_int(f->source.h));
    wl_surface_attach(output.surface,buffer,0,0);
    wl_surface_damage(output.surface,0,0,INT32_MAX,INT32_MAX);
    wl_surface_commit(output.surface);
    wl_display_flush(lv_wl_ctx.wl_display);
    output.presented = true;
}
static void failed(void *data, struct zwp_linux_buffer_params_v1 *params)
{
    (void)params;
    struct frame *f = data;
    if (!f->cancelled) output.failed = true;
    clear_frame(f);
}
static const struct zwp_linux_buffer_params_v1_listener import_listener = {created,failed};

static struct frame *free_frame(void)
{
    for (size_t i = 0; i < G_N_ELEMENTS(frames); i++)
        if (!frames[i].sample) return &frames[i];
    return NULL;
}

struct plane { int fd; uint32_t offset, stride; };

static bool plane_layout(GstBuffer *b, const GstVideoInfo *info, const GstVideoMeta *meta,
                         unsigned p, struct plane *out)
{
    guint w = meta ? meta->width : (guint)info->width;
    guint h = meta ? meta->height : (guint)info->height;
    gsize offset = meta ? meta->offset[p] : info->offset[p], skip;
    gint stride = meta ? meta->stride[p] : info->stride[p];
    guint index, count, rows = p ? (h+1)/2 : h, row = p ? (w+1)/2*2 : w;
    if (stride < 1 || (guint)stride < row ||
        !gst_buffer_find_memory(b,offset,(gsize)(rows-1)*stride+row,&index,&count,&skip) ||
        count != 1) return false;
    GstMemory *m = gst_buffer_peek_memory(b,index);
    if (!gst_is_dmabuf_memory(m) || m->offset + skip > UINT32_MAX) return false;
    *out = (struct plane){gst_dmabuf_memory_get_fd(m),m->offset + skip,stride};
    return out->fd >= 0;
}

static bool select_modifier(const GstStructure *layout, bool implicit, bool linear, uint64_t *mod)
{
    if (gst_structure_has_field(layout,"arm-afbc")) {
        gint flag;
        gboolean enabled;
        if (gst_structure_get_boolean(layout,"arm-afbc",&enabled)) {
            if (enabled) return false;
        } else if (!gst_structure_get_int(layout,"arm-afbc",&flag) || flag) return false;
    }
    if (!gst_structure_has_field(layout,"modifier")) {
        *mod = implicit ? IMPLICIT : 0;
        return implicit || linear;
    }
    guint64 value;
    if (!gst_structure_get_uint64(layout,"modifier",&value)) return false;
    if (!(linear && value == 0) && !(implicit && value == IMPLICIT)) return false;
    *mod = value;
    return true;
}

static bool submit(struct frame *f, GstSample *sample)
{
    GstVideoInfo info;
    GstBuffer *b = gst_sample_get_buffer(sample);
    if (!b || !gst_video_info_from_caps(&info,gst_sample_get_caps(sample)) ||
        GST_VIDEO_INFO_FORMAT(&info) != GST_VIDEO_FORMAT_NV12)
        return false;
    GstVideoMeta *meta = gst_buffer_get_video_meta(b);
    if (meta && (meta->format != GST_VIDEO_FORMAT_NV12 || meta->n_planes != 2))
        return false;
    guint w = meta ? meta->width : (guint)info.width;
    guint h = meta ? meta->height : (guint)info.height;
    GstVideoCropMeta *crop = gst_buffer_get_video_crop_meta(b);
    guint x = crop ? crop->x : 0, y = crop ? crop->y : 0;
    guint width = crop ? crop->width : (guint)info.width;
    guint height = crop ? crop->height : (guint)info.height;
    if (!width || !height || w > INT32_MAX/256 || h > INT32_MAX/256 ||
        x > w || width > w-x || y > h || height > h-y) return false;
    f->source = (struct video_rect){x,y,width,height};
    const GstStructure *layout = gst_caps_get_structure(gst_sample_get_caps(sample),0);
    uint64_t mod;
    if (!select_modifier(layout,output.implicit,output.linear,&mod)) return false;
    f->params = zwp_linux_dmabuf_v1_create_params(output.dma);
    if (!f->params) return false;
    for (unsigned p = 0; p < 2; p++) {
        struct plane plane;
        if (!plane_layout(b,&info,meta,p,&plane)) return false;
        zwp_linux_buffer_params_v1_add(f->params,plane.fd,p,plane.offset,plane.stride,
                                       mod >> 32,(uint32_t)mod);
    }
    zwp_linux_buffer_params_v1_add_listener(f->params,&import_listener,f);
    zwp_linux_buffer_params_v1_create(f->params,w,h,NV12,0);
    wl_display_flush(lv_wl_ctx.wl_display);
    return true;
}

void direct_stop(void)
{
    for (size_t i = 0; i < G_N_ELEMENTS(frames); i++)
        if (frames[i].params) frames[i].cancelled = true;
    if (output.revealed) set_opaque(0, false);
    if (output.viewport) wp_viewport_destroy(output.viewport);
    if (output.sub) wl_subsurface_destroy(output.sub);
    if (output.surface) wl_surface_destroy(output.surface);
    if (output.porter) wp_viewporter_destroy(output.porter);
    if (output.dma) zwp_linux_dmabuf_v1_destroy(output.dma);
    if (output.subcompositor) wl_subcompositor_destroy(output.subcompositor);
    if (output.pipeline) gst_element_set_state(output.pipeline,GST_STATE_NULL);
    if (output.src) gst_object_unref(output.src);
    if (output.sink) gst_object_unref(output.sink);
    if (output.pipeline) gst_object_unref(output.pipeline);
    memset(&output,0,sizeof output);
}

static bool init_plugins(void)
{
    static bool attempted, ready;
    if (attempted) return ready;
    attempted = true;
    g_setenv("GST_REGISTRY","/dev/null",TRUE);
    g_setenv("GST_REGISTRY_UPDATE","no",TRUE);
    g_setenv("GST_REGISTRY_FORK","no",TRUE);
    g_setenv("GST_PLUGIN_SYSTEM_PATH_1_0","",TRUE);
    g_setenv("GST_PLUGIN_PATH_1_0","",TRUE);
    if (!gst_init_check(NULL,NULL,NULL)) return false;
    if (!gst_element_register(NULL,"appsrc",GST_RANK_NONE,GST_TYPE_APP_SRC) ||
        !gst_element_register(NULL,"appsink",GST_RANK_NONE,GST_TYPE_APP_SINK)) return false;
    const char *names[] = {"rockchipmpp","jpegformat","videoparsersbad"};
    for (size_t i=0; i<G_N_ELEMENTS(names); i++) {
        char *path = g_strdup_printf("/usr/lib/gstreamer-1.0/libgst%s.so",names[i]);
        GstPlugin *plugin = gst_plugin_load_file(path,NULL);
        g_free(path);
        if (plugin) gst_object_unref(plugin);
    }
    return ready = true;
}

bool direct_start(char codec, int ratio)
{
    if (!open_surface(ratio) || !init_plugins()) goto fail;
    const char *parse = codec == 'H' ? "h264parse" : codec == 'V' ? "h265parse" : "jpegparse";
    char *desc = g_strdup_printf("appsrc name=input ! %s ! %s name=dec ! appsink name=out "
                                 "sync=false max-buffers=1 drop=true enable-last-sample=false",
                                 parse,codec == 'J' ? "mppjpegdec" : "mppvideodec");
    GError *error = NULL;
    output.pipeline = gst_parse_launch(desc,&error);
    g_free(desc);
    if (error) { g_error_free(error); goto fail; }
    if (!output.pipeline) goto fail;
    output.src = GST_APP_SRC(gst_bin_get_by_name(GST_BIN(output.pipeline),"input"));
    output.sink = GST_APP_SINK(gst_bin_get_by_name(GST_BIN(output.pipeline),"out"));
    GstElement *decoder = gst_bin_get_by_name(GST_BIN(output.pipeline),"dec");
    if (g_object_class_find_property(G_OBJECT_GET_CLASS(decoder),"arm-afbc"))
        g_object_set(decoder,"arm-afbc",FALSE,NULL);
    if (g_object_class_find_property(G_OBJECT_GET_CLASS(decoder),"dma-feature"))
        g_object_set(decoder,"dma-feature",TRUE,NULL);
    gst_object_unref(decoder);
    GstCaps *raw = gst_caps_from_string("video/x-raw(memory:DMABuf),format=NV12;"
                                        "video/x-raw,format=NV12");
    gst_app_sink_set_caps(output.sink,raw);
    gst_caps_unref(raw);
    GstCaps *caps = gst_caps_new_empty_simple(codec == 'J' ? "image/jpeg" :
                                             codec == 'H' ? "video/x-h264" : "video/x-h265");
    if (codec != 'J') gst_caps_set_simple(caps,"stream-format",G_TYPE_STRING,"byte-stream",NULL);
    gst_app_src_set_caps(output.src,caps);
    gst_caps_unref(caps);
    if (gst_element_set_state(output.pipeline,GST_STATE_PLAYING) != GST_STATE_CHANGE_FAILURE)
        return true;
fail:
    direct_stop();
    return false;
}

const char *direct_push(const unsigned char *data, size_t size)
{
    if (gst_app_src_get_current_level_bytes(output.src) + size > 2097152) return "queue";
    GstBuffer *buffer = gst_buffer_new_allocate(NULL,size,NULL);
    if (!buffer) return "memory";
    gst_buffer_fill(buffer,0,data,size);
    return gst_app_src_push_buffer(output.src,buffer) == GST_FLOW_OK ? NULL : "write";
}

enum direct_result direct_poll(void)
{
    struct wl_display *d = lv_wl_ctx.wl_display;
    struct pollfd fd = {wl_display_get_fd(d),POLLIN,0};
    if (wl_display_dispatch_pending(d) < 0 ||
        (poll(&fd,1,0) > 0 && wl_display_dispatch(d) < 0)) return DIRECT_EOF;
    if (output.failed) return DIRECT_FALLBACK;
    GstBus *bus = gst_element_get_bus(output.pipeline);
    GstMessage *msg = gst_bus_pop_filtered(bus,GST_MESSAGE_ERROR | GST_MESSAGE_EOS);
    gst_object_unref(bus);
    if (msg) {
        bool end = GST_MESSAGE_TYPE(msg) == GST_MESSAGE_EOS;
        gst_message_unref(msg);
        return end ? DIRECT_EOF : DIRECT_FALLBACK;
    }
    struct frame *f = free_frame();
    if (f && (f->sample = gst_app_sink_try_pull_sample(output.sink,0))) {
        if (!submit(f,f->sample)) {
            clear_frame(f);
            return DIRECT_FALLBACK;
        }
    }
    if (!output.presented) return DIRECT_WAIT;
    output.presented = false;
    return DIRECT_FRAME;
}

bool direct_self_test(void)
{
    if (lv_wl_ctx.wl_display || direct_start('H',17778)) return false;
    if (!init_plugins()) return false;
    GstStructure *layout = gst_structure_new_empty("video/x-raw");
    uint64_t mod;
    bool ok = select_modifier(layout,true,true,&mod) && mod == IMPLICIT &&
              select_modifier(layout,false,true,&mod) && mod == 0 &&
              !select_modifier(layout,false,false,&mod);
    gst_structure_set(layout,"modifier",G_TYPE_UINT64,(guint64)0,NULL);
    ok = ok && select_modifier(layout,true,true,&mod) && mod == 0 &&
         !select_modifier(layout,true,false,&mod);
    gst_structure_set(layout,"modifier",G_TYPE_UINT64,(guint64)42,NULL);
    ok = ok && !select_modifier(layout,true,true,&mod);
    gst_structure_set(layout,"modifier",G_TYPE_UINT64,(guint64)IMPLICIT,
                      "arm-afbc",G_TYPE_BOOLEAN,TRUE,NULL);
    ok = ok && !select_modifier(layout,true,true,&mod);
    gst_structure_set(layout,"arm-afbc",G_TYPE_INT,0,NULL);
    ok = ok && select_modifier(layout,true,false,&mod) && mod == IMPLICIT &&
         !select_modifier(layout,false,true,&mod);
    gst_structure_free(layout);
    if (!ok) return false;
    GstElement *src = gst_element_factory_make("appsrc",NULL);
    GstElement *sink = gst_element_factory_make("appsink",NULL);
    if (!src || !sink) return false;
    gst_object_unref(src);
    gst_object_unref(sink);
    GstVideoInfo info;
    gst_video_info_set_format(&info,GST_VIDEO_FORMAT_NV12,32,16);
    struct plane plane;
    GstBuffer *b = gst_buffer_new_allocate(NULL,info.size,NULL);
    bool rejected = !plane_layout(b,&info,NULL,0,&plane);
    gst_buffer_unref(b);
    int fds[2];
    if (!rejected || pipe(fds)) return false;
    close(fds[1]);
    GstAllocator *allocator = gst_dmabuf_allocator_new();
    b = gst_buffer_new();
    gst_buffer_append_memory(b,gst_dmabuf_allocator_alloc(allocator,fds[0],info.size));
    bool valid = plane_layout(b,&info,NULL,0,&plane) && plane.fd == fds[0] &&
                 plane.offset == 0 && plane.stride == 32 && plane_layout(b,&info,NULL,1,&plane) &&
                 plane.offset == 512 && plane.stride == 32;
    gst_buffer_unref(b);
    gst_object_unref(allocator);
    if (!valid) return false;
    for (unsigned i=0; i<G_N_ELEMENTS(frames); i++) {
        struct frame *f = free_frame();
        if (f != &frames[i]) return false;
        f->sample = gst_sample_new(NULL,NULL,NULL,NULL);
    }
    bool full = !free_frame();
    direct_stop();
    bool retained = !free_frame();
    for (unsigned i=0; i<G_N_ELEMENTS(frames); i++) released(&frames[i],NULL);
    struct video_rect r = video_rect(13333), bars[4];
    int area = 0, n = video_bars(13333, bars);
    for (int i = 0; i < n; i++) area += bars[i].w * bars[i].h;
    bool framed = n == 4 && area + r.w * r.h == 1024 * 600 && bars[2].w == 128 && bars[3].x == 896 &&
                  video_bars(17778, bars) == 2 && bars[0].h == 12 && bars[1].y == 588;
    return full && retained && framed && free_frame()==frames && r.w==768 && r.h==576 && r.x==128 && r.y==12;
}

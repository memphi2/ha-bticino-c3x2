/* Entry point of the media adapter. This shared object contains neither a
 * peer of its own nor a capture or PCM tap. */
#define _GNU_SOURCE
#include "av_owner.h"

#include <dlfcn.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#define AV_SHA256 "2165961b9d3a77a3f4aeef159b7f07650b6c896d8218c78fbaea23bfa0f7f7d0"

typedef GstElement *(*factory_fn)(const gchar *, const gchar *);
typedef GstElement *(*create_fn)(GstElementFactory *, const gchar *);
typedef gboolean (*name_fn)(GstObject *, const gchar *);
static factory_fn next_make;
static create_fn next_create;
static name_fn next_name;
static gsize resolved;
static gboolean enabled;

static gboolean supported(void)
{
    struct stat info;
    int fd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return FALSE;
    gboolean ok = !fstat(fd, &info) && S_ISREG(info.st_mode) && info.st_size > 0 &&
                  info.st_size < 1048576;
    GChecksum *sum = g_checksum_new(G_CHECKSUM_SHA256);
    unsigned char buffer[16384];
    ssize_t size = 0;
    while (ok && (size = read(fd, buffer, sizeof buffer)) > 0)
        g_checksum_update(sum, buffer, (gsize)size);
    ok = ok && size == 0 && !strcmp(g_checksum_get_string(sum), AV_SHA256);
    g_checksum_free(sum);
    close(fd);
    return ok;
}

__attribute__((constructor)) static void loaded(void)
{
    const char *base = g_getenv("C3X2_LOCAL_AM_DIRECTORY");
    enabled = base && *base && supported();
    if (enabled)
        c3x2_av_owner_init(base);
}

static void resolve(void)
{
    if (g_once_init_enter(&resolved)) {
        void *address = dlsym(RTLD_NEXT, "gst_element_factory_make");
        memcpy(&next_make, &address, sizeof address);
        address = dlsym(RTLD_NEXT, "gst_element_factory_create");
        memcpy(&next_create, &address, sizeof address);
        address = dlsym(RTLD_NEXT, "gst_object_set_name");
        memcpy(&next_name, &address, sizeof address);
        g_once_init_leave(&resolved, 1);
    }
}

GstElement *gst_element_factory_make(const gchar *factory, const gchar *name)
{
    resolve();
    GstElement *element = next_make ? next_make(factory, name) : NULL;
    if (enabled)
        c3x2_av_owner_register(element, name);
    return element;
}

GstElement *gst_element_factory_create(GstElementFactory *factory, const gchar *name)
{
    resolve();
    GstElement *element = next_create ? next_create(factory, name) : NULL;
    if (enabled)
        c3x2_av_owner_register(element, name);
    return element;
}

gboolean gst_object_set_name(GstObject *object, const gchar *name)
{
    resolve();
    gboolean result = next_name && next_name(object, name);
    if (result && enabled && GST_IS_ELEMENT(object))
        c3x2_av_owner_register(GST_ELEMENT(object), name);
    return result;
}

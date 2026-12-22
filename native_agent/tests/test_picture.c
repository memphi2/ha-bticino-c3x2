/* A synthetic V4L2 device. This fixture never opens a real camera. */
#include <assert.h>
#include <stdarg.h>
#include "../src/picture.c"

static int values[] = {128, 51, 204, 2, 0};
static int writes;
static bool ignored;
static unsigned missing, failed;

static int number(unsigned id)
{
    for (int i = 0; i < COUNT; i++)
        if (controls[i].id == id)
            return i;
    assert(0);
    return -1;
}

int __wrap_open(const char *path, int flags, ...)
{
    assert(!strcmp(path, "/dev/video0") && (flags & O_NONBLOCK));
    return 42;
}

int __wrap_close(int fd)
{
    assert(fd == 42);
    return 0;
}

int __wrap_ioctl(int fd, unsigned long op, ...)
{
    assert(fd == 42);
    va_list ap;
    va_start(ap, op);
    if (op == VIDIOC_QUERYCTRL) {
        struct v4l2_queryctrl *q = va_arg(ap, struct v4l2_queryctrl *);
        int i = number(q->id);
        q->maximum = controls[i].high;
        q->minimum = controls[i].low;
        q->default_value = controls[i].initial;
        if (q->id == missing)
            q->flags = V4L2_CTRL_FLAG_INACTIVE;
        q->step = 1;
        q->type = V4L2_CTRL_TYPE_INTEGER;
    } else {
        struct v4l2_control *c = va_arg(ap, struct v4l2_control *);
        int i = number(c->id);
        if (op == VIDIOC_G_CTRL)
            c->value = values[i];
        else {
            assert(op == VIDIOC_S_CTRL);
            writes++;
            if (!ignored && c->id != failed)
                values[i] = c->value;
        }
    }
    va_end(ap);
    return 0;
}

int main(void)
{
    char result[128];
    const char *error;
#define REQUEST(s) picture_request(s, strlen(s), result, sizeof result, &error)
    assert(REQUEST("{}") == 200 && !writes);
    assert(!strcmp(result,"{\"ok\":true,\"brightness\":50,\"contrast\":20,\"saturation\":80,\"sharpness\":2,\"hue\":0}"));
    assert(REQUEST("{\"control\":\"brightness\",\"value\":100}") == 200 && values[0] == 255);
    assert(REQUEST("{\"control\":\"brightness\",\"value\":0}") == 200 && values[0] == 0);
    assert(REQUEST("{\"control\":\"contrast\",\"value\":60}") == 200 && values[1] == 153);
    values[1] = 125;
    ignored = true;
    assert(REQUEST("{\"control\":\"saturation\",\"value\":40}") == 409);
    assert(!strcmp(error, "picture_not_applied"));
    ignored = false;
    assert(REQUEST("{}") == 200);
    assert(values[0] == 0 && values[1] == 125 && values[2] == 204 && writes == 4);
    assert(REQUEST("{\"control\":\"hue\",\"value\":-128}") == 200 && values[4] == -128);
    assert(REQUEST("{\"control\":\"sharpness\",\"value\":-1}") == 200 && values[3] == -1);
    assert(REQUEST("{\"control\":\"sharpness\",\"value\":4}") == 400);
    assert(REQUEST("{\"control\":\"hue\",\"value\":128}") == 400);
    assert(REQUEST("{\"control\":\"hue\",\"value\":-129}") == 400);
    assert(REQUEST("{\"control\":\"hue\",\"value\":-1.0}") == 400);
    assert(REQUEST("{\"control\":\"hue\",\"value\":-1,\"reset\":true}") == 400);
    assert(REQUEST("{\"reset\":false}") == 400);
    failed = V4L2_CID_SHARPNESS;
    assert(REQUEST("{\"reset\":true}") == 409);
    assert(values[0] == 0 && values[1] == 125 && values[2] == 204 && values[3] == -1);
    failed = 0;
    assert(REQUEST("{\"reset\":true}") == 200);
    assert(values[0] == 128 && values[1] == 128 && values[2] == 128);
    assert(values[3] == 0 && values[4] == 0);
    missing = V4L2_CID_HUE;
    assert(REQUEST("{}") == 200 && !strstr(result, "hue"));
    assert(REQUEST("{\"control\":\"hue\",\"value\":5}") == 503);
    assert(REQUEST("{\"control\":\"sharpness\",\"value\":3}") == 200);
}

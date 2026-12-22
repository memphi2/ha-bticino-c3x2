/* Live source controls only. Never change format, capture or test pattern. */
#include "agent.h"
#include <fcntl.h>
#include <linux/videodev2.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

static const struct {
    unsigned id;
    const char *name;
    int low, high, initial;
    bool percent;
} controls[] = {
    {V4L2_CID_BRIGHTNESS, "brightness", 0, 255, 128, true},
    {V4L2_CID_CONTRAST, "contrast", 0, 255, 128, true},
    {V4L2_CID_SATURATION, "saturation", 0, 255, 128, true},
    {V4L2_CID_SHARPNESS, "sharpness", -1, 3, 0, false},
    {V4L2_CID_HUE, "hue", -128, 127, 0, false},
};
enum { COUNT = sizeof controls / sizeof controls[0] };

static bool get(int fd, int i, int *value)
{
    struct v4l2_control c = {.id = controls[i].id};
    if (ioctl(fd, VIDIOC_G_CTRL, &c) < 0 ||
        c.value < controls[i].low || c.value > controls[i].high)
        return false;
    *value = c.value;
    return true;
}

static bool available(int fd, int i, int *value)
{
    struct v4l2_queryctrl q = {.id = controls[i].id};
    return ioctl(fd, VIDIOC_QUERYCTRL, &q) == 0 &&
           q.type == V4L2_CTRL_TYPE_INTEGER && q.step == 1 &&
           !(q.flags & (V4L2_CTRL_FLAG_DISABLED | V4L2_CTRL_FLAG_INACTIVE |
                        V4L2_CTRL_FLAG_READ_ONLY | V4L2_CTRL_FLAG_GRABBED |
                        V4L2_CTRL_FLAG_WRITE_ONLY)) &&
           q.minimum == controls[i].low && q.maximum == controls[i].high &&
           q.default_value == controls[i].initial && get(fd, i, value);
}

static bool set(int fd, int i, int value)
{
    struct v4l2_control c = {.id = controls[i].id, .value = value};
    int actual;
    return ioctl(fd, VIDIOC_S_CTRL, &c) == 0 && get(fd, i, &actual) && actual == value;
}

static int adjust(int fd, int index, int value, bool reset,
                  char *out, size_t cap, const char **error)
{
    int raw[COUNT] = {0}, before[COUNT] = {0};
    bool present[COUNT], changed[COUNT] = {0};
    int count = 0;
    for (int i = 0; i < COUNT; i++) {
        present[i] = available(fd, i, &raw[i]);
        count += present[i];
    }
    if (!count || (index >= 0 && !present[index]))
        return 503;
    for (int i = 0; i < COUNT; i++) {
        if (!present[i] || (!reset && index != i))
            continue;
        int target = reset ? controls[i].initial :
            controls[i].percent ? (255 * value + 50) / 100 : value;
        if (target == raw[i])
            continue;
        before[i] = raw[i];
        if (!set(fd, i, target)) {
            /* Best effort rollback of confirmed changes during a reset. */
            for (int j = 0; j < i; j++) {
                int current;
                if (changed[j] && get(fd, j, &current) && current == raw[j])
                    set(fd, j, before[j]);
            }
            *error = "picture_not_applied";
            return 409;
        }
        changed[i] = true;
        raw[i] = target;
    }
    int n = snprintf(out, cap, "{\"ok\":true");
    if (n < 0 || (size_t)n >= cap)
        return 500;
    size_t used = (size_t)n;
    for (int i = 0; i < COUNT; i++) {
        if (!present[i])
            continue;
        int shown = controls[i].percent ? (raw[i] * 10 + 127) / 255 * 10 : raw[i];
        n = snprintf(out + used, cap - used, ",\"%s\":%d", controls[i].name, shown);
        if (n < 0 || (size_t)n >= cap - used)
            return 500;
        used += (size_t)n;
    }
    if (cap - used < 2)
        return 500;
    memcpy(out + used, "}", 2);
    return 200;
}

int picture_request(const char *body, size_t len,
                    char *out, size_t cap, const char **error)
{
    const char *raw, *path[] = {"control", NULL};
    size_t size;
    int index = -1, value = 0;
    *error = "invalid_picture_control";
    if (!json_valid(body, len))
        return 400;
    bool reset = json_raw(body, len, "reset", &raw, &size);
    if (reset && !json_true(body, len, "reset"))
        return 400;
    if (json_raw(body, len, "control", &raw, &size) || json_raw(body, len, "value", &raw, &size)) {
        char name[24];
        if (reset || !json_string(body, len, path, name, sizeof name) ||
            !json_raw(body, len, "value", &raw, &size) || !size || size > 4)
            return 400;
        for (int i = 0; i < COUNT; i++)
            if (!strcmp(name, controls[i].name))
                index = i;
        if (index < 0)
            return 400;
        bool negative = raw[0] == '-';
        for (size_t i = negative; i < size; i++) {
            if (raw[i] < '0' || raw[i] > '9')
                return 400;
            value = value * 10 + raw[i] - '0';
        }
        if (negative)
            value = -value;
        if (controls[index].percent ? (value < 0 || value > 100 || value % 10) :
            (value < controls[index].low || value > controls[index].high))
            return 400;
    }
    *error = "picture_unavailable";
    int fd = open("/dev/video0", O_RDWR | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0)
        return 503;
    int status = adjust(fd, index, value, reset, out, cap, error);
    close(fd);
    return status;
}

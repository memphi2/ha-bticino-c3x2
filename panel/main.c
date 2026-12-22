/* The station executable: the guarded launch check and the live window. */
#include "lvgl.h"
#include "live.h"
#include "src/display/lv_display_private.h"
#include "src/drivers/wayland/lv_wayland_private.h"
#include <errno.h>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define WIDTH 1024
#define HEIGHT 600

static bool done;
static void deleted(lv_event_t *event)
{
    (void)event;
    done = true;
}

/* The compositor may stop presenting frames when the display sleeps. */
static void wait_frame(lv_display_t *d)
{
    uint32_t start = lv_tick_get();
    while (d->flushing) {
        if (lv_tick_elaps(start) > 1500)
            _exit(3);
        if (wl_display_dispatch_pending(lv_wl_ctx.wl_display) < 0)
            _exit(4);
        if (!d->flushing)
            break;
        wl_display_flush(lv_wl_ctx.wl_display);
        struct pollfd fds[] = {{lv_wayland_get_fd(), POLLIN, 0}};
        int rc = poll(fds, 1, 100);
        if (rc < 0 && errno == EINTR)
            continue;
        if (rc < 0 ||
            (fds[0].revents && wl_display_dispatch(lv_wl_ctx.wl_display) < 0))
            _exit(4);
    }
}

/* The launcher passes the backlight directory on fd 6 only for a wake. */
static bool set_light(const char *name, const char *value)
{
    int fd = openat(6, name, O_WRONLY | O_TRUNC | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0)
        return false;
    ssize_t size = (ssize_t)strlen(value);
    bool ok = write(fd, value, size) == size;
    close(fd);
    return ok;
}

static bool reveal(void)
{
    const char *level = getenv("C3X2_WAKE_LEVEL");
    if (!level)
        return true;
    if ((strlen(level) != 1 || *level < '1' || *level > '9') && strcmp(level, "10"))
        return false;
    if (!set_light("brightness", level) || !set_light("bl_power", "0"))
        return false;
    int fd = openat(6, "actual_brightness", O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    close(6);
    if (fd < 0)
        return false;
    char digit;
    for (int i = 0; i < 12; ++i) {
        if (pread(fd, &digit, 1, 0) != 1)
            break;
        if (digit >= '1' && digit <= '9') {
            close(fd);
            return true;
        }
        usleep(100000);
    }
    close(fd);
    return false;
}

/* Keep the last frame mapped until the display transition completes. */
static int display_script(const char *path)
{
    pid_t pid = fork();
    if (pid < 0) return 9;
    if (!pid) {
        int input = open("/dev/null", O_RDONLY);
        if (input < 0 || dup2(input, 0) < 0 || dup2(2, 1) < 0) _exit(1);
        execl("/bin/sh", "sh", path, (char *)NULL);
        _exit(1);
    }
    int status;
    while (waitpid(pid, &status, 0) < 0)
        if (errno != EINTR) return 11;
    return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? 10 : 11;
}

/* Name the start check that failed so the integration can report it. */
static int fail(const char *check)
{
    printf("FAIL %s\n", check);
    fflush(stdout);
    return 9;
}

int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--version")) {
        puts("BTicino-C3X2-Panel/" PANEL_VERSION);
        return 0;
    }
    signal(SIGPIPE, SIG_IGN);
    if (argc == 3 && !strcmp(argv[1], "--attach"))
        return window_attach(argv[2]);
    if (argc == 3 && !strcmp(argv[1], "--listen-guarded")) {
        bool alarm_page;
        if (!wait_for_open(argv[2], &alarm_page)) return 2;
        alarm(5);
        if (!panel_guard()) return fail("guard");
        if (alarm_page) return 14;
        return 0;
    }
    if (argc != 3 || strcmp(argv[1], "--live"))
        return 2;
    alarm(12);
    lv_init();
    /* Only the window process owns this lock. The kernel releases it on exit. */
    int lease = open(argv[2], O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (lease < 0 || flock(lease, LOCK_EX | LOCK_NB) < 0)
        return fail("lease");
    const char *dir = getenv("C3X2_WINDOW");
    if (!window_start(dir)) return fail("window");
    lv_display_t *d = lv_wayland_window_create(WIDTH, HEIGHT, "homescreen", NULL);
    if (!d)
        return 1;
    lv_display_add_event_cb(d, deleted, LV_EVENT_DELETE, NULL);
    lv_display_set_flush_wait_cb(d, wait_frame);
    if (!live_start())
        return 1;
    bool announced = false, presented = false;
    if (getenv("C3X2_HANDOVER")) live_disconnect();
    int priority = 0;
    while (!done) {
        priority = window_check(lease, lv_tick_get());
        if (priority) break;
        if (!live_step()) {
            if (!dir || (!presented && !getenv("C3X2_HANDOVER")) ||
                (live_result() != 8 && live_result() != 7)) break;
            if (live_result() == 7) {
                puts("END 7");
                fflush(stdout);
            }
            window_end(8);
            live_disconnect();
            announced = false;
        }
        /* Leave the previous surface visible until the initial layout is ready. */
        if (!presented && !live_loaded()) {
            live_wait(30);
            continue;
        }
        uint32_t delay = lv_timer_handler();
        if (!done && live_loaded() && !announced) {
            lv_refr_now(d);
            wait_frame(d);
            if (done)
                return 9;
            if (!presented && !reveal())
                return fail("backlight");
            puts("READY " PANEL_VERSION);
            fflush(stdout);
            announced = presented = true;
        }
        delay = delay < 4 ? 4 : delay > 30 ? 30 : delay;
        live_wait(delay);
    }
    if (priority == 9) fail("lease_removed");
    int result = priority ? priority : done ? 4 : live_result();
    if ((result == 0 || result == 5) && getenv("C3X2_RETURN")) {
        /* Allow standby, but keep the last panel frame on screen until dark. */
        bool timeout = result == 5;
        alarm(15);
        result = close(lease) ? fail("lease_close") : display_script("./return-display");
        if (timeout && result == 10) result = 15;
    }
    if (result == 12 && !getenv("C3X2_WAKE_LEVEL")) {
        /* Permit standby without exposing the underlying window. */
        alarm(15);
        if (close(lease) || display_script("./release-display") != 10)
            result = fail("release");
    }
    if (!done)
        lv_wayland_window_close(d);
    if (window_end(result) && result == 12) return 17;
    return result;
}

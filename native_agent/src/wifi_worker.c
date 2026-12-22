/* The worker of the Wi-Fi power save setting, and the setting itself.
 *
 * Every nl80211 exchange runs on one worker thread, one job at a time. The
 * kernel runs the driver's handlers inside send() and recvmsg(), and a
 * driver waiting on a wedged chip holds them up to its own timeout; the
 * main loop only queues work.
 *
 * The setting is a marker in the agent's RAM directory: a station restart
 * removes it, and Home Assistant sets it again with the next connection. */
#include "agent.h"
#include "wifi_nl80211.h"

#include <errno.h>
#include <fcntl.h>

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define WIFI_WORKER_STACK (128 * 1024)

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t wake = PTHREAD_COND_INITIALIZER;
static int started, start_failed;
static int want_enforce, want_write = -1;
static int64_t next_check_ms;
/* Seconds between two checks that power save is still off. */
#define CHECK_SECONDS 30
static const char marker[] = "wifi-power-save-off";

struct wifi {
    const struct config *cfg;
    bool power_save; /* true is the default setting */
};
/* Worker only. */
static int last_failed;

static void note(int ok, int changed)
{
    if (ok && changed) fprintf(stderr, "wifi: power save turned off\n");
    if (!ok && !last_failed) fprintf(stderr, "wifi: power save could not be turned off\n");
    last_failed = !ok;
}

static void *worker(void *unused)
{
    (void)unused;
    for (;;) {
        struct c3x2_wifi_link link;
        pthread_mutex_lock(&lock);
        while (!want_enforce && want_write < 0) pthread_cond_wait(&wake, &lock);
        int target = want_write, enforce = want_enforce;
        want_write = -1;
        want_enforce = 0;
        pthread_mutex_unlock(&lock);

        if (target >= 0) {
            int ok = c3x2_wifi_set_power_save(target, &link);
            if (!target) note(ok, ok);
        }
        if (enforce) {
            if (c3x2_wifi_read_power_save(&link) && link.power_save == 0) note(1, 0);
            else note(c3x2_wifi_set_power_save(0, &link), 1);
        }
    }
    return NULL;
}

/* Called with lock held. */
static void start_locked(void)
{
    pthread_t thread;
    pthread_attr_t attr;
    if (started) return;
    int status = pthread_attr_init(&attr);
    if (!status) {
        status = pthread_attr_setstacksize(&attr, WIFI_WORKER_STACK);
        if (!status) status = pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
        if (!status) status = pthread_create(&thread, &attr, worker, NULL);
        pthread_attr_destroy(&attr);
    }
    started = !status;
    if (status && !start_failed) fprintf(stderr, "wifi: worker could not start\n");
    start_failed = status != 0;
}

static int request_power_save(int enabled)
{
    pthread_mutex_lock(&lock);
    start_locked();
    want_write = enabled ? 1 : 0;
    /* A queued check must not undo a write back to the default setting. */
    if (enabled) want_enforce = 0;
    pthread_cond_signal(&wake);
    int running = started;
    pthread_mutex_unlock(&lock);
    return running;
}

static bool marker_path(const struct wifi *w, char *path, size_t len)
{
    return (size_t)snprintf(path, len, "%s/%s", w->cfg->base_dir, marker) < len;
}

/* Only the station's own kernel is written to and read from. */
static bool on_station(const struct wifi *w) { return w->cfg->state_root[0] == '\0'; }

struct wifi *wifi_new(const struct config *cfg)
{
    struct wifi *w = calloc(1, sizeof *w);
    char path[256];
    if (!w)
        return NULL;
    w->cfg = cfg;
    w->power_save = !(marker_path(w, path, sizeof path) && access(path, F_OK) == 0);
    return w;
}

int wifi_set_power_save(struct wifi *w, bool enabled)
{
    char path[256];
    if (!marker_path(w, path, sizeof path))
        return WIFI_NOT_SAVED;
    if (enabled) {
        if (unlink(path) != 0 && errno != ENOENT)
            return WIFI_NOT_SAVED;
    } else {
        int fd = open(path, O_WRONLY | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd < 0)
            return WIFI_NOT_SAVED;
        close(fd);
    }
    w->power_save = enabled;
    if (!on_station(w))
        return WIFI_APPLIED;
    /* Saved and queued all the same: the next request that starts the
     * worker, such as the regular check under false, applies it. */
    return request_power_save(enabled) ? WIFI_APPLIED : WIFI_NO_WORKER;
}

bool wifi_status(const struct wifi *w, char *out, size_t len)
{
    return (size_t)snprintf(out, len, "{\"power_save_setting\":%s}",
                            w->power_save ? "true" : "false") < len;
}

/* With the setting off, queues a check every CHECK_SECONDS that turns power
 * save off again whenever it finds it on, the first one right at start. The
 * default setting leaves the kernel alone. */
void wifi_tick(struct wifi *w, int64_t now)
{
    if (w->power_save || !on_station(w) || now < next_check_ms)
        return;
    next_check_ms = now + CHECK_SECONDS * 1000LL;
    pthread_mutex_lock(&lock);
    start_locked();
    want_enforce = 1;
    pthread_cond_signal(&wake);
    pthread_mutex_unlock(&lock);
}

/* Recheck the staged RAM view on a tap, without launching shell utilities. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <unistd.h>

#define ROOT "/var/volatile/c3x2-bootguard"
#define VIEW ROOT "/display"
#define CFG "/home/bticino/cfg/extra"
#define TMPFS_MAGIC 0x01021994

static bool marker(const char *path, const char *expected)
{
    FILE *f = fopen(path, "r");
    if (!f) return false;
    char buf[96];
    size_t n = fread(buf, 1, sizeof buf, f);
    bool ok = feof(f) && !ferror(f);
    fclose(f);
    if (n && buf[n - 1] == '\n') n--;
    return ok && n == strlen(expected) && !memcmp(buf, expected, n);
}

static bool same(const char *a, const char *b)
{
    struct stat x, y;
    return !stat(a, &x) && !stat(b, &y) && x.st_dev == y.st_dev && x.st_ino == y.st_ino;
}

static bool on_device(const char *path, dev_t device)
{
    struct stat st;
    return !stat(path, &st) && st.st_dev == device;
}

/* Covered mounts may have identical paths. Match the visible descriptor. */
static unsigned visible(const char *path)
{
    int fd = open(path, O_PATH | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return 0;
    char name[64], line[128];
    snprintf(name, sizeof name, "/proc/self/fdinfo/%d", fd);
    FILE *f = fopen(name, "r");
    unsigned id = 0;
    if (f) {
        while (fgets(line, sizeof line, f))
            if (sscanf(line, "mnt_id: %u", &id) == 1) break;
        fclose(f);
    }
    close(fd);
    return id;
}

static bool mounted(const char *path, unsigned parent)
{
    unsigned target = visible(path);
    if (!target) return false;
    FILE *f = fopen("/proc/self/mountinfo", "r");
    if (!f) return false;
    char *line = NULL, name[256], options[256];
    size_t size = 0;
    bool ok = false;
    while (getline(&line, &size, f) > 0) {
        unsigned id, up;
        if (sscanf(line, "%u %u %*s %*s %255s %255s", &id, &up, name, options) != 4 ||
            id != target || strcmp(name, path)) continue;
        if (!parent) {
            ok = true;
            break;
        }
        bool ro = false, noatime = false;
        char *rest = options, *opt;
        while ((opt = strsep(&rest, ","))) {
            if (!strcmp(opt, "ro")) ro = true;
            if (!strcmp(opt, "noatime")) noatime = true;
        }
        ok = up == parent && ro && noatime;
        break;
    }
    free(line);
    fclose(f);
    return ok;
}

static bool archive_ready(dev_t device)
{
    if (access(ROOT "/archive-mode", F_OK) && errno == ENOENT &&
        access(ROOT "/archive-id", F_OK) && errno == ENOENT)
        return on_device(CFG "/47/messages", device);
    struct stat st;
    struct statfs fs;
    const char *path = CFG "/47/messages";
    if (stat(path, &st) || statfs(path, &fs) || !mounted(path, 0) ||
        !same(path, VIEW "/47/messages")) return false;
    char identity[64];
    snprintf(identity, sizeof identity, "%ju:%ju", (uintmax_t)st.st_dev, (uintmax_t)st.st_ino);
    if (!marker(ROOT "/archive-id", identity)) return false;
    if (fs.f_type != TMPFS_MAGIC) return marker(ROOT "/archive-mode", "device");
    return marker(ROOT "/archive-mode", "ram_empty") || marker(ROOT "/archive-mode", "ram_copy");
}

static bool kept_ready(void)
{
    FILE *f = fopen(ROOT "/kept", "r");
    if (!f) return errno == ENOENT;
    char part[64];
    while (fscanf(f, "%63s", part) == 1) {
        const char *a, *b;
        if (!strcmp(part, "70")) {
            a = CFG "/70";
            b = VIEW "/70";
        } else if (!strcmp(part, "72/connman")) {
            a = CFG "/72/connman";
            b = VIEW "/72/connman";
        } else {
            fclose(f);
            return false;
        }
        struct statfs fs;
        if (statfs(a, &fs) || fs.f_type == TMPFS_MAGIC || !same(a, b) || !mounted(a, 0)) {
            fclose(f);
            return false;
        }
    }
    bool ok = feof(f) && !ferror(f);
    fclose(f);
    return ok;
}

static bool usb_ready(dev_t device)
{
    if (access(ROOT "/blank", F_OK))
        return errno == ENOENT && on_device(CFG "/usbkey", device) &&
               on_device(CFG "/usbkey_dir", device);
    unsigned cfg = visible(CFG), view = visible(VIEW);
    return cfg && view && mounted(CFG, 0) && mounted(VIEW, 0) &&
           same(CFG "/usbkey", VIEW "/usbkey") && same(CFG "/usbkey_dir", VIEW "/usbkey_dir") &&
           mounted(CFG "/usbkey", cfg) && mounted(CFG "/usbkey_dir", cfg) &&
           mounted(VIEW "/usbkey", view) && mounted(VIEW "/usbkey_dir", view);
}

static bool backup_ready(dev_t device)
{
    const char *path = CFG "/95/persistent";
    if (!on_device(CFG "/95", device)) return false;
    if (access(ROOT "/empty-backup", F_OK))
        return errno == ENOENT && on_device(path, device);
    struct statfs fs;
    unsigned cfg = visible(CFG), view = visible(VIEW);
    return cfg && view && !statfs(path, &fs) && fs.f_type == TMPFS_MAGIC &&
           same(path, ROOT "/empty") && same(path, VIEW "/95/persistent") &&
           mounted(path, cfg) && mounted(VIEW "/95/persistent", view);
}

bool panel_guard(void)
{
    struct stat st;
    struct statfs fs;
    if (lstat(ROOT, &st) || !S_ISDIR(st.st_mode) || st.st_uid || (st.st_mode & 07777) != 0700 ||
        !marker(ROOT "/active", "full") || !same(CFG, VIEW) || stat(CFG, &st) ||
        statfs(CFG, &fs) || fs.f_type != TMPFS_MAGIC ||
        (uint64_t)fs.f_bavail * fs.f_bsize < 16 * 1024 * 1024 ||
        statfs("/var/tmp/flags", &fs) || fs.f_type != TMPFS_MAGIC) return false;
    FILE *f = fopen("/proc/swaps", "r");
    if (!f) return false;
    char header[512];
    bool ok = fgets(header, sizeof header, f) && fgetc(f) == EOF && !ferror(f);
    fclose(f);
    return ok && on_device(CFG "/0", st.st_dev) && on_device(CFG "/3", st.st_dev) &&
           on_device(CFG "/47", st.st_dev) && backup_ready(st.st_dev) &&
           archive_ready(st.st_dev) && kept_ready() && usb_ready(st.st_dev);
}

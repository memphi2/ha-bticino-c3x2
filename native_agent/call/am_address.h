#ifndef C3X2_AM_ADDRESS_H
#define C3X2_AM_ADDRESS_H

#include <inttypes.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

/* Private local control, distinct from the station MQTT namespace. Both endpoints additionally verify SO_PEERCRED.
 * A new installation inode necessarily gets a different socket address. */
static inline socklen_t c3x2_am_address(struct sockaddr_un *address,
                                       const char *base, const char *role)
{
    struct stat info;
    if (!address || !base || !role ||
        (strcmp(role, "agent") && strcmp(role, "av")) ||
        lstat(base, &info) || !S_ISDIR(info.st_mode) ||
        info.st_uid != geteuid() || (info.st_mode & 0077))
        return 0;
    memset(address, 0, sizeof *address);
    address->sun_family = AF_UNIX;
    int count = snprintf(address->sun_path + 1, sizeof address->sun_path - 1,
                         "bticino-c3x2-am-%jx-%jx-%s",
                         (uintmax_t)info.st_dev, (uintmax_t)info.st_ino, role);
    if (count < 0 || (size_t)count >= sizeof address->sun_path - 1)
        return 0;
    return (socklen_t)(offsetof(struct sockaddr_un, sun_path) + 1 + count);
}

#endif

#include "agent.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#define PROGRAM_MAX (256 * 1024)

char *program_load(const struct config *cfg, const char *const *names, const char *tail,
                   size_t *len)
{
    char *program = malloc(PROGRAM_MAX);
    size_t n = 0, tail_len = tail ? strlen(tail) : 0;
    if (!program)
        return NULL;
    for (; *names; names++) {
        char path[320];
        FILE *file;
        snprintf(path, sizeof path, "%s/%s", cfg->script_dir, *names);
        file = fopen(path, "r");
        if (!file) {
            free(program);
            return NULL;
        }
        n += fread(program + n, 1, PROGRAM_MAX - n, file);
        fclose(file);
        if (n + tail_len + 2 >= PROGRAM_MAX) {
            free(program);
            return NULL;
        }
        program[n++] = '\n';
    }
    if (tail_len) {
        memcpy(program + n, tail, tail_len);
        n += tail_len;
        program[n++] = '\n';
    }
    *len = n;
    return program;
}

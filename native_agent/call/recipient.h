#ifndef C3X2_RECIPIENT_H
#define C3X2_RECIPIENT_H

#include "call_owner.h"

/* In the integration-owned installation directory. Missing marker selects
 * the app; an unreadable directory or invalid marker is an error. */
enum participant c3x2_read_recipient(const char *base_dir);
bool c3x2_write_recipient(const char *base_dir, enum participant recipient);
uint64_t c3x2_begin_entrance(struct call_owner *call, const char *base_dir);

#endif

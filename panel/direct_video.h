#ifndef PANEL_DIRECT_VIDEO_H
#define PANEL_DIRECT_VIDEO_H
#include <stdbool.h>
#include <stddef.h>

struct video_rect { int x, y, w, h; };
struct video_rect video_rect(int ratio);
/* The opaque window area around the picture. */
int video_bars(int ratio, struct video_rect bars[4]);
bool direct_start(char codec, int ratio);
/* Open the window over the picture once its first frame is on screen. */
void direct_reveal(int ratio);
void direct_stop(void);
const char *direct_push(const unsigned char *data, size_t size);
enum direct_result { DIRECT_WAIT, DIRECT_FRAME, DIRECT_FALLBACK, DIRECT_EOF };
enum direct_result direct_poll(void);
bool direct_self_test(void);
#endif

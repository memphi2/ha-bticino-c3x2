#pragma once
#include <stdbool.h>
#include <stdint.h>

/* The live window that HA starts on the station, and its launch checks. */
bool live_start(void);
bool live_step(void);
bool live_loaded(void);
int live_result(void);
void live_wait(unsigned delay);
bool panel_guard(void);
bool wait_for_open(const char *dir, bool *alarm_page);
bool live_offline(void);
void live_disconnect(void);
void live_reconnect(void);
bool window_start(const char *dir);
int window_attach(const char *dir);
int window_check(int lease, uint32_t now);
bool window_end(unsigned char code);

# All dependencies, generated protocols and build products stay outside the checkout.
CACHE ?= $(HOME)/.cache/c3x2-panel
LVGL ?= $(CACHE)/lvgl
PREFIX ?= /usr
ARCH ?= host
OUT := $(CACHE)/build/9.6.1/$(ARCH)
OUTXML := $(PREFIX)/share/wayland-protocols/unstable/xdg-output/xdg-output-unstable-v1.xml
XML := $(PREFIX)/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml
CFLAGS := -std=gnu11 -Os -ffunction-sections -fdata-sections -DLV_CONF_INCLUDE_SIMPLE -I. -I$(LVGL) -I$(LVGL)/include -I$(OUT)
LDLIBS := -l:libwayland-client.so.0 -l:libwayland-cursor.so.0 -l:libxkbcommon.so.0 -l:libm.so.6
ifeq ($(ARCH),arm64)
ifndef C3X2_SYSROOT
$(error Set C3X2_SYSROOT)
endif
ifndef C3X2_CROSS
$(error Set C3X2_CROSS)
endif
CC := clang
CFLAGS += --target=aarch64-linux-gnu -nostdinc -isystem $(shell clang -print-resource-dir)/include -isystem $(C3X2_CROSS)/include
LINK := $(LINK_EXTRA) --ld-path=$(LLD) -nostdlib -L$(C3X2_SYSROOT)/lib -L$(C3X2_SYSROOT)/usr/lib $(C3X2_CROSS)/lib/crt1.o $(C3X2_CROSS)/lib/crti.o
LDLIBS += -l:libc.so.6 $(C3X2_CROSS)/lib/libc_nonshared.a $(C3X2_CROSS)/lib/crtn.o -Wl,--dynamic-linker=/lib/ld-linux-aarch64.so.1
endif
ifeq ($(ARCH),arm64)
ifeq ($(PREFIX),/usr)
CFLAGS += -idirafter /usr/include
endif
endif
ifneq ($(PREFIX),/usr)
CFLAGS += -idirafter $(PREFIX)/include
endif
GST_MULTIARCH ?= $(if $(filter arm64,$(ARCH)),aarch64-linux-gnu,$(shell $(CC) -print-multiarch 2>/dev/null || gcc -print-multiarch))
GST_CFLAGS ?= -isystem $(PREFIX)/include/gstreamer-1.0 -isystem $(PREFIX)/include/glib-2.0 -isystem $(PREFIX)/lib/$(GST_MULTIARCH)/glib-2.0/include
ifneq ($(wildcard $(C3X2_CROSS)/include/gstreamer-1.0/gst/gst.h),)
ifeq ($(ARCH),arm64)
GST_CFLAGS := -isystem $(C3X2_CROSS)/include/gstreamer-1.0 -isystem $(C3X2_CROSS)/include/glib-2.0 -isystem $(C3X2_CROSS)/lib/glib-2.0/include
endif
endif
GST_LIBS := $(foreach lib,gstapp-1.0 gstvideo-1.0 gstallocators-1.0 gstreamer-1.0 gobject-2.0 glib-2.0,-l:lib$(lib).so.0)
SRC := $(shell cd $(LVGL) && find src -name '*.c' | grep -Ev '^src/(libs/|drivers/|draw/[^/]+/|font/lv_font_montserrat_)' ) \
       $(shell cd $(LVGL) && find src/drivers/wayland src/draw/convert src/draw/sw src/libs/rle src/libs/tjpgd -name '*.c') \
       $(foreach size,14 16 18 20 24 32 48,src/font/lv_font_montserrat_$(size).c)
SRC := $(sort $(SRC))
OBJ := $(addprefix $(OUT)/,$(SRC:.c=.o)) $(OUT)/protocol.o $(OUT)/output.o $(OUT)/dmabuf.o $(OUT)/viewport.o $(OUT)/direct_video.o
LIVE := live.c symbols.c symbols.h live.h design.h design_list.h entry.h entry_date.h entry_font.h color_wheel.h playback.h shades.h controls.h access.h charts.h navigation.h detail_slide.h map.h visit_scroll.h neighbor.h tile_style.h tiles.h cameras.h energy.h extras.h assist.h
.PHONY: all dev deps test
all: $(OUT)/c3x2-panel
# The demo, screenshots and self-tests stay in a separate development executable.
dev: $(OUT)/c3x2-panel-dev
deps: $(OBJ)
test: all dev
	$(RUNNER) $(OUT)/c3x2-panel-dev --test
	python check_listener.py $(RUNNER) $(OUT)/c3x2-panel
DMABUF_XML := $(PREFIX)/share/wayland-protocols/unstable/linux-dmabuf/linux-dmabuf-unstable-v1.xml
VIEWPORT_XML := $(PREFIX)/share/wayland-protocols/stable/viewporter/viewporter.xml
$(OUT)/dmabuf.h $(OUT)/dmabuf.c: $(DMABUF_XML)
	@mkdir -p $(@D)
	wayland-scanner $(if $(filter %.c,$@),private-code,client-header) $< $@
$(OUT)/viewport.h $(OUT)/viewport.c: $(VIEWPORT_XML)
	@mkdir -p $(@D)
	wayland-scanner $(if $(filter %.c,$@),private-code,client-header) $< $@
$(OUT)/%.o: $(OUT)/%.c
	$(CC) $(CFLAGS) -c $< -o $@
$(OUT)/direct_video.o: direct_video.c direct_video.h $(OUT)/dmabuf.h $(OUT)/viewport.h $(OUT)/wayland_xdg_shell.h $(OUT)/wayland_xdg_output.h
	$(CC) $(CFLAGS) $(GST_CFLAGS) -Wall -Wextra -Werror -c $< -o $@
$(OUT)/wayland_xdg_output.h: $(OUTXML)
	@mkdir -p $(@D)
	wayland-scanner client-header $< $@
$(OUT)/output.c: $(OUTXML)
	@mkdir -p $(@D)
	wayland-scanner private-code $< $@
$(OUT)/output.o: $(OUT)/output.c
	@$(CC) $(CFLAGS) -c $< -o $@
$(OUT)/wayland_xdg_shell.h: $(XML)
	@mkdir -p $(@D)
	wayland-scanner client-header $< $@
$(OUT)/protocol.c: $(XML)
	@mkdir -p $(@D)
	wayland-scanner private-code $< $@
$(OUT)/protocol.o: $(OUT)/protocol.c
	@$(CC) $(CFLAGS) -c $< -o $@
$(OUT)/src/%.o: $(LVGL)/src/%.c lv_conf.h $(OUT)/wayland_xdg_shell.h $(OUT)/wayland_xdg_output.h
	@mkdir -p $(@D)
	@$(CC) $(CFLAGS) -c $< -o $@
$(OUT)/c3x2-panel: $(OBJ) main.c launcher.c guard.c $(LIVE) Makefile ../native_agent/VERSION
	@$(CC) $(CFLAGS) '-DPANEL_VERSION="$(strip $(file <../native_agent/VERSION))"' $(LINK) -Wall -Wextra -Werror main.c live.c symbols.c launcher.c guard.c $(OBJ) -Wl,--gc-sections -s $(GST_LIBS) $(LDLIBS) -o $@
$(OUT)/c3x2-panel-dev: $(OBJ) dev.c view.c view.h $(LIVE) Makefile
	@$(CC) $(CFLAGS) $(LINK) -Wall -Wextra -Werror dev.c view.c symbols.c $(OBJ) -Wl,--gc-sections -s $(GST_LIBS) $(LDLIBS) -o $@

# Keep the Wayland client header this build compiled in: the archive repeats its notice.
all: $(OUT)/wayland-client-protocol.h
$(OUT)/wayland-client-protocol.h: Makefile
	@mkdir -p $(@D)
	@cp "$$(printf '#include <wayland-client-protocol.h>\n' | $(CC) $(filter-out -I$(OUT),$(CFLAGS)) -M -x c - | tr -s ' \\' '\n\n' | grep -m1 '/wayland-client-protocol\.h$$')" $@

ifeq ($(ARCH),arm64)
OBJCOPY ?= $(shell command -v llvm-objcopy || command -v llvm-objcopy-21)
all: $(OUT)/favourite.bin
$(OUT)/favourite.bin: favourite.S
	@mkdir -p $(@D)
	$(CC) --target=aarch64-linux-gnu -c $< -o $(OUT)/favourite.o
	$(OBJCOPY) -O binary -j .text $(OUT)/favourite.o $@
endif

VERSION := $(shell cat VERSION)
SOURCES := $(sort $(wildcard src/*.c) call/call_owner.c call/call_dispatch.c)
CFLAGS ?= -std=c11 -O2 -Wall -Wextra -Werror -pedantic -D_DEFAULT_SOURCE -D_POSIX_C_SOURCE=200809L
CPPFLAGS += -DC3X2_AGENT_VERSION=\"$(VERSION)\"
BUILD ?= build

# Device build: clang and ld.lld against a target sysroot.
#   C3X2_SYSROOT  target library root
#   C3X2_CROSS   unpacked libc6-dev-arm64-cross/linux-libc-dev-arm64-cross (usr/aarch64-linux-gnu)
#   LLD          path to ld.lld
#   STRIP        llvm-strip for the bundle
CLANG ?= clang
LLD ?= ld.lld
STRIP ?= llvm-strip
ARM64_FLAGS = --target=aarch64-linux-gnu -nostdinc -isystem $(shell $(CLANG) -print-resource-dir)/include \
	-isystem $(C3X2_CROSS)/include $(ARM64_SYSTEM_HEADERS) --ld-path=$(LLD) -nostdlib
TARGET_LIB ?= $(C3X2_SYSROOT)/lib
ARM64_LINK = -L$(TARGET_LIB) -L$(C3X2_SYSROOT)/lib -L$(C3X2_SYSROOT)/usr/lib -l:libc.so.6 $(C3X2_CROSS)/lib/libc_nonshared.a \
	$(C3X2_CROSS)/lib/crtn.o -Wl,--dynamic-linker=/lib/ld-linux-aarch64.so.1

.PHONY: host arm64 clean
host: $(BUILD)/host/c3x2-agent
arm64: $(BUILD)/arm64/c3x2-agent

.PHONY: check-sysroot
check-sysroot:
	@test -n "$(strip $(C3X2_SYSROOT))" || { echo "Set C3X2_SYSROOT" >&2; exit 2; }
	@test -n "$(strip $(C3X2_CROSS))" || { echo "Set C3X2_CROSS" >&2; exit 2; }
	@test -f "$(TARGET_LIB)/libc.so.6" || { echo "Invalid C3X2_SYSROOT" >&2; exit 2; }
	@test -f "$(C3X2_CROSS)/lib/crt1.o" || { echo "Invalid C3X2_CROSS" >&2; exit 2; }

$(BUILD)/host/c3x2-agent: $(SOURCES) src/transport.h src/agent.h src/private_files.h src/stream_limits.h call/unit_address.h call/recipient.h call/call_owner.h call/call_dispatch.h VERSION
	@mkdir -p $(dir $@)
	$(CC) $(CPPFLAGS) $(CFLAGS) -o $@ $(SOURCES) -lssl -lcrypto

$(BUILD)/arm64/c3x2-agent: $(SOURCES) src/transport.h src/agent.h src/private_files.h src/stream_limits.h call/unit_address.h call/recipient.h call/call_owner.h call/call_dispatch.h VERSION | check-sysroot
	@mkdir -p $(dir $@)
	$(CLANG) $(ARM64_FLAGS) $(CPPFLAGS) $(CFLAGS) -o $@ $(C3X2_CROSS)/lib/crt1.o $(C3X2_CROSS)/lib/crti.o \
		$(SOURCES) -l:libssl.so.3 -l:libcrypto.so.3 $(ARM64_LINK)

clean:
	rm -rf $(BUILD)

# The release Home Assistant installs into RAM: program, installer, scripts and checksums.
BUNDLE := $(BUILD)/device_agent
.PHONY: bundle
bundle: check-sysroot arm64 adapters-arm64
	@for elf in c3x2-agent c3x2-am-link libc3x2-am-local.so libc3x2-av-owner.so; do \
		! readelf -V $(BUILD)/arm64/$$elf | grep -oE 'GLIBC_[0-9.]+' | sort -uV | tail -1 | \
		awk -F_ '{split($$2,v,"."); exit !(v[1]>2 || (v[1]==2 && v[2]>35))}' || \
		{ echo "$$elf needs a newer glibc than 2.35"; exit 1; }; done
	rm -rf $(BUNDLE) && mkdir -p $(BUNDLE)
	cp $(BUILD)/arm64/c3x2-agent scripts/ram-install.bash scripts/wrapper-am scripts/wrapper-av scripts/patches.conf scripts/patch-*.awk scripts/panel.bash scripts/recordings.bash scripts/status.bash scripts/station-idle.sh $(BUNDLE)/
	cp $(BUILD)/arm64/c3x2-am-link $(BUILD)/arm64/libc3x2-am-local.so $(BUILD)/arm64/libc3x2-av-owner.so $(BUNDLE)/
	# The station needs no static symbol table; .dynsym stays.
	$(STRIP) --strip-unneeded $(BUNDLE)/c3x2-agent $(BUNDLE)/c3x2-am-link $(BUNDLE)/libc3x2-am-local.so $(BUNDLE)/libc3x2-av-owner.so
	cp VERSION $(BUNDLE)/version
	export LC_ALL=C; cd $(BUNDLE) && sha256sum -- * > ../device_agent.manifest && mv ../device_agent.manifest manifest

# Call and media adapters: authenticated local signalling, same station peer.
AM_LOCAL_SOURCES := call/am_local_hook.c call/am_build.c call/am_local_session.c call/code_patch.c \
	src/json.c src/private_files.c
AV_OWNER_SOURCES := media/av_adapter_entry.c media/av_owner.c src/json.c src/private_files.c
AV_OWNER_LIBS := -l:libgstreamer-1.0.so.0 -l:libgstwebrtc-1.0.so.0 -l:libgstsdp-1.0.so.0 \
	-l:libgobject-2.0.so.0 -l:libglib-2.0.so.0 -l:libdl.so.2
.PHONY: adapters-arm64 am-contract-host
adapters-arm64: $(BUILD)/arm64/libc3x2-am-local.so $(BUILD)/arm64/libc3x2-av-owner.so $(BUILD)/arm64/c3x2-am-link
am-contract-host: $(BUILD)/host/c3x2-am-local-test $(BUILD)/host/c3x2-am-hook-test

.PHONY: av-owner-contract-host
av-owner-contract-host: $(BUILD)/host/c3x2-av-owner-test

$(BUILD)/host/c3x2-av-owner-test: tests/test_av_owner.c media/av_owner.c media/av_owner.h src/json.c src/private_files.c src/private_files.h call/am_address.h call/unit_address.h
	@mkdir -p $(dir $@)
	$(CC) -O2 -Wall -Wextra -Werror $(GST_SDK_CFLAGS) -o $@ $< src/json.c src/private_files.c $(AV_OWNER_LIBS)

$(BUILD)/arm64/libc3x2-am-local.so: $(AM_LOCAL_SOURCES) src/private_files.h src/stream_limits.h call/am_address.h call/unit_address.h call/am_build.h call/code_patch.h call/am_local_session.h | check-sysroot
	@mkdir -p $(dir $@)
	$(CLANG) $(ARM64_FLAGS) -O2 -Wall -Wextra -Werror -fPIC -shared $(GST_SDK_CFLAGS) \
		-Wl,-z,defs,-soname,libc3x2-am-local.so -o $@ $(AM_LOCAL_SOURCES) \
		-L$(TARGET_LIB) -L$(C3X2_SYSROOT)/usr/lib -L$(C3X2_SYSROOT)/lib -l:libglib-2.0.so.0 -l:libdl.so.2 -l:libc.so.6

$(BUILD)/arm64/libc3x2-av-owner.so: $(AV_OWNER_SOURCES) src/private_files.h media/av_owner.h call/am_address.h call/unit_address.h | check-sysroot
	@mkdir -p $(dir $@)
	$(CLANG) $(ARM64_FLAGS) -O2 -Wall -Wextra -Werror -fPIC -shared $(GST_SDK_CFLAGS) \
		-Wl,-z,defs,-soname,libc3x2-av-owner.so -o $@ $(AV_OWNER_SOURCES) \
		-L$(TARGET_LIB) -L$(C3X2_SYSROOT)/usr/lib -L$(C3X2_SYSROOT)/lib $(AV_OWNER_LIBS) -l:libc.so.6

$(BUILD)/arm64/c3x2-am-link: call/am_link.c call/am_address.h call/unit_address.h src/json.c src/private_files.c src/private_files.h | check-sysroot
	@mkdir -p $(dir $@)
	$(CLANG) $(ARM64_FLAGS) $(CFLAGS) -o $@ $(C3X2_CROSS)/lib/crt1.o $(C3X2_CROSS)/lib/crti.o \
		call/am_link.c src/json.c src/private_files.c $(ARM64_LINK)

$(BUILD)/host/c3x2-am-local-test: tests/test_am_local_session.c call/am_local_session.c call/am_local_session.h src/private_files.h
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) -o $@ $(filter %.c,$^)

$(BUILD)/host/c3x2-am-hook-test: tests/test_am_local_hook.c call/am_local_hook.c call/am_build.h call/code_patch.h call/am_local_session.c call/am_local_session.h call/am_address.h call/unit_address.h src/json.c src/private_files.c src/private_files.h src/stream_limits.h
	@mkdir -p $(dir $@)
	$(CC) -O2 -Wall -Wextra -Werror $(GST_SDK_CFLAGS) -o $@ $< call/am_local_session.c src/json.c src/private_files.c \
		-l:libglib-2.0.so.0 -ldl

# The guarded code replacement of the AM adapter, tested on the workstation.
.PHONY: code-patch-test-host
code-patch-test-host: $(BUILD)/host/c3x2-code-patch-test

$(BUILD)/host/c3x2-code-patch-test: tests/test_code_patch.c call/code_patch.c call/code_patch.h
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) $(or $(GST_SDK_CFLAGS),$(shell pkg-config --cflags glib-2.0)) -o $@ $< -l:libglib-2.0.so.0

# Call owner and dispatcher of the agent, tested on the workstation.
.PHONY: call-test-host
call-test-host: $(BUILD)/host/c3x2-call-dispatch-test

$(BUILD)/host/c3x2-call-dispatch-test: tests/test_dispatch.c \
		call/call_owner.c call/call_dispatch.c src/recipient.c call/call_owner.h \
		call/call_dispatch.h call/recipient.h
	@mkdir -p $(dir $@)
	$(CC) $(CPPFLAGS) $(CFLAGS) -Icall -o $@ $(filter %.c,$^)

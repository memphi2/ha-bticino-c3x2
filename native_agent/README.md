# Build and test the C3X2 agent

Run the commands below from the repository root. See the [API contract](../docs/dev/native-agent.md)
for authenticated requests and [architecture](../docs/dev/architecture.md)
for RAM installation and recovery.

## Host checks

With a C11 compiler, Make, pkg-config, OpenSSL 3 and GLib development headers,
and the project Python environment available,
build the local agent and run the call dispatcher check.

```sh
make -C native_agent host call-test-host
native_agent/build/host/c3x2-call-dispatch-test
python -m pytest -q tests/test_native_agent.py tests/test_native_am_session.py tests/test_agent_link.py
```

These checks use simulated inputs. No physical station is required.
For a change to ring matching, exercise a matching pickup, a different
station and a different call type. Verify that only the matching pickup
prevents an incoming preview.

## Release build

Follow the [container build](../docs/dev/panel.md#build-and-run-the-panel)
to build all native files together. Install the resulting ZIP. A source
checkout contains no agent executables or generated manifest.

## ARM64 bundle

The only supported target is C3X2 firmware 1.2.1, AArch64, glibc 2.35.
Keep SDKs and cross-build dependencies outside the repository.

| Variable | Local input |
| --- | --- |
| `C3X2_SYSROOT` | AArch64 development sysroot containing lib and usr/lib for linking |
| `C3X2_CROSS` | AArch64 development directory containing libc and Linux headers, startup objects and the nonshared libc archive |
| `CLANG`, `LLD` | Clang and LLVM linker executables, defaulting to `clang` and `ld.lld` |
| `ARM64_SYSTEM_HEADERS` | Additional include flags for OpenSSL 3 development headers if outside the cross include directory |
| `GST_SDK_CFLAGS` | Include flags for the matching GStreamer and GLib ARM64 development headers |

Export the variables, then run the following commands. Use a fresh build
directory when switching SDKs or sysroots.

```sh
make -C native_agent bundle
(cd native_agent/build/device_agent && sha256sum -c manifest)
python -m pytest -q tests/test_am_adapter_contract.py tests/test_av_adapter_contract.py \
    tests/test_ram_install.py tests/test_device_installer.py
```

`bundle` writes to `native_agent/build/device_agent/` by default. It
builds the agent, signalling helper and two project libraries, checks
their glibc requirements and includes the runtime scripts, version and
SHA-256 manifest. Edit sources here and rebuild the bundle together.
Do not edit generated files by hand.

The host tests use synthetic inputs. Verify calls separately on a physical station.

## Integration package

Build the [panel](../docs/dev/panel.md) separately, then run
`python scripts/package.py` from the repository root. The resulting
`dist/bticino_c3x2.zip` contains both the integration and its station
components. Building the package does not deploy it.

# Legal and Asset Hygiene

This repository is an independent community project for local Home Assistant
use with the BTicino Classe 300X2 (C3X2) indoor station.

## License

The project code and project documentation are released under the Apache
License, Version 2.0. See [../LICENSE](../LICENSE) and [../NOTICE](../NOTICE).

The Apache License, Version 2.0 covers the project’s own contributions.
Third-party components retain their respective licenses. The project
license does not grant rights to BTicino/Legrand firmware, assets,
applications, protocols, trademarks, or third-party projects.

## Trademark notice

BTicino, Classe 300X, Classe 300X2, Legrand, Netatmo, Home Assistant, Nabu
Casa, OpenAI, Codex, Anthropic, Claude, Ko-fi and other referenced names are
trademarks or names of their respective owners. They are used only for
compatibility, attribution, and descriptive reference.

This project is not affiliated with, endorsed by, sponsored by, or certified by
BTicino, Legrand, Netatmo, Home Assistant, Nabu Casa, OpenAI, Anthropic, or
the referenced community projects.

## Use at your own risk

The integration runs its own software on the indoor station and covers some
of its files while it is active. It is not tested or approved by the
manufacturer. This may affect the manufacturer's warranty or support. Calls,
door release and the display can be interrupted during setup, updates and
failures. If the station's call services do not come back within about three
minutes, the installer restarts the station. This discards everything held
in RAM. Do not rely on it as the only way to open a door or to be reached.
The Apache License 2.0 applies: no warranty and no liability, see its
sections 7 and 8. [Update and removal](c3x2/4-update-and-removal.md)
describes how to end it and return to the station's own state.

## Project-owned assets

The integration icon `custom_components/bticino_c3x2/brand/icon.png` is the
project-owned generic artwork of the sister project for the Classe 300X
(a house, display and network-node motif). It is not a BTicino, Legrand,
Home Assistant or third-party logo and is not copied from firmware, apps or
product images. Its SHA-256 hash is:

```text
cd64c8c333ae2cfde2f32a8681054c1a5755a2edafadec1183501cd774088834
```

The doorbell card in `custom_components/bticino_c3x2/frontend/` is ported
from the same project's own card. The further integration modules and the
station agent's Wi-Fi reader that come from that project's own code are
listed in [NOTICE](../NOTICE).

The two README card pictures under `docs/images/readme/` are taken unchanged from
the sister project's documentation (commit `41714085`). They are browser
captures of that project's Home Assistant test instance showing its own card.
The camera pictures in both cards are AI-generated views of an entrance and
a garden, supplied by the maintainer. They contain no firmware artwork.

`docs/images/readme/support-ko-fi.webp` is a drawn link badge for the
maintainer's Ko-fi page; it uses no Ko-fi artwork.

The project’s panel screenshots in `docs/images/panel/` show the optional
client running with simulated devices. They show no manufacturer interface
or real household data.

## Check the archive before distribution

Publish `bticino_c3x2-sources.tar.gz` and both checksum files with the installation
ZIP at the same download location with the same access conditions. Keep
them available together. The [build and relinking guide](dev/panel.md#release-and-relinking)
explains how to use the corresponding source materials. The source archive
contains separately licensed dependency sources. Keep them out of the
project checkout and the installation ZIP.

Check the archive against the exact source revision and build inputs.
Include the project license, the attribution file, the privacy notice and
both sets of third-party notices. The [agent and panel notices](../THIRD_PARTY_NOTICES)
identify build inputs and relinking steps. The build generates
`PANEL_NOTICES` from the external library, font and protocol inputs.
Keep a record of the versions used to generate them.

Before distributing a build, verify the availability of the matching
source and the ability to rebuild with replacement library components.
Review modified files for change notices and preserve applicable upstream
copyright and attribution notices. A source tree and a built archive have
different contents. Check each separately.

## No firmware or APK payloads

The repository must not contain:

- BTicino/Legrand firmware images, extracted firmware trees or single files
  taken from them.
- Android APKs or extracted mobile-application payloads.
- Manufacturer code, scripts, configuration or excerpts in any form.
- Local device backups, network captures, logs with private data, or local
  secrets.
- Generated native build artifacts, including the agent programs, shared
  libraries, display client and launcher. The release workflow compiles all
  six from source in a separate build directory. The packager verifies the
  agent manifest, target architecture, scripts and version before adding
  the bundle to the ZIP.

Keep compatibility checks in project code. Describe user-visible behavior
and operational risks in the documentation. Keep device data outside the
repository.

The public test suite uses synthetic inputs and runs without a firmware image.
The integration prepares temporary changes on the station in RAM and
checks the supported build before activation.

Enabling root SSH access on a stock station is intentionally out of scope.
Users need a separate SSH-enablement workflow before this integration can
install its agent.

## No vendored third-party code

The repository does not vendor or copy third-party source trees.
The [station agent notices](../THIRD_PARTY_NOTICES) list build inputs,
including the glibc startup objects, and provide relinking instructions.
The [panel build](dev/panel.md) uses external LVGL sources with their
JPEG decoder and easing code, font subsets, the Wayland client header and
generated Wayland bindings. The installation ZIP includes their notices in
`PANEL_NOTICES`. Keep that file together with `LICENSE`,
`NOTICE` and `THIRD_PARTY_NOTICES` when distributing the archive.

Runtime dependencies such as `asyncssh` and `aiortc` are installed by Home
Assistant from their own sources under their own licenses. The agent links at
run time against libraries already present on the station (OpenSSL 3, GLib, GStreamer
and others). The archive does not include those shared libraries.

## Online street maps

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)
under the [Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/1-0/).
The optional raster tiles come from `tile.openstreetmap.org` under the
[OpenStreetMap Foundation Tile Usage Policy](https://operations.osmfoundation.org/policies/tiles/).
Availability is not guaranteed. The Foundation can block access without
notice. Use this service only for interactive viewing. Bulk downloads
and offline use of these tiles are prohibited. The panel displays the
credit and copyright address on the map. See [Privacy](../PRIVACY.md)
for the data sent when online maps are enabled.

## Media codecs and patents

The media path carries video and audio that the station encodes through the
user's local Home Assistant and browser. The panel includes a JPEG decoder as described in its notices.
The archive does not ship FFmpeg, OpenH264 or x264 binaries. Home Assistant installs PyAV through the
integration’s `aiortc` dependency. Video message playback and panel streams
use PyAV. For oversized camera feeds, Home Assistant can decode and resize
video locally and send JPEG frames to the panel. For video message playback
and ring recordings the integration encodes AAC sound at run time with the
encoder of that PyAV package and copies H.264 video without encoding it. It
ships no encoder.

The Apache-2.0 license for this repository does not grant any third-party codec
patent licenses. Users and distributors are responsible for codec availability
and any jurisdiction-specific patent or licensing requirements.

## Repository gate

`scripts/check_repo.py` is the gate for this policy; `tests/test_repo_gate.py`
runs it with every test run. It checks the files that are tracked or would be
added and rejects:

- top-level entries and kinds of file the project does not write itself,
  among them fonts, vector graphics and PDF documents, and any file of the
  source, test, documentation and workflow trees that is not listed;
- binary data in files named as text;
- firmware, archive, capture and binary payloads by suffix or file signature
  (ELF, zip, gzip, xz, 7z, squashfs, UBI, pcap) including in the agent directory;
- unexpected files in the agent directory and scripts or versions that
  differ from their sources;
- licence files, copyright lines and licence headers of other works outside
  `LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES`;
- files in directories such as `extracted`, `rootfs`, `vendor`, `third_party`
  or `captures`;
- signs of recovered code: generated symbol names, instruction listings
  and field reads at fixed pointer offsets; station program, library and
  function names in documents, comments and test data, and addresses and
  offsets in documents and comments;
- private values: private keys, tokens, URL credentials, personal home paths,
  private and public network addresses outside the documentation ranges,
  credential-shaped values, MAC addresses that are not synthetic, real module
  ids and device ids, serial numbers, phone numbers, coordinates, log lines
  of a host, SSH keys, password hashes, Wi-Fi names and keys, street addresses,
  mail addresses outside the reserved example domains, links to other GitHub
  repositories than this project's and the named upstream sources, and the
  maintainer's personal account names;
- startup scripts, sound settings and paths of a station image;
- long blocks of encoded data, hex dumps and long tables of numbers;
- set phrases of notes on where or how something about the station was
  found out, of version history outside versioned release notes, of
  references to a lab or scratch area,
  open tasks and authorship notes of tools;
- public tests that connect to a station named by an environment variable;
- third-party project names in code;
- a missing `NOTICE`, `THIRD_PARTY_NOTICES`, `PRIVACY.md` or this page, a
  missing or changed `LICENSE`, required statements missing from `NOTICE` or
  this page, and a changed brand icon.

The patterns catch known forms, not every description of the station's
software in other words, and they do not compare file contents with the
manufacturer's software or with other projects. Review each change before
committing.

The public gate reads only project files. Its comparison tests use synthetic
text and Python string literals. Setting a target sysroot for a build does
not enable image checks in the public suite.

Before distribution, verify the build on each supported firmware version
and record the result separately from the public test result. Review the source of each change before committing.

The private-value checks use `scripts/audit_github_privacy.py`, which can also
check single files (`--file`). Its read-only check of the public GitHub
releases, issues and pull requests runs only with `--repository <owner/repo>
--allow-network`.
For each release with a source bundle, add `--reviewed-source PATH` pointing
to an independently rebuilt and reviewed source archive. The audit compares
the GitHub SHA-256 digest and reports matches separately from scanned files.
Missing or unmatched digests fail the audit. Do not use the download itself
as the reference.

The release workflow runs the repository check and scans the final ZIP.
The scanner recognizes the station's two system home directories and
specific password field labels. Other values in the same files remain
subject to scanning.

The gate covers the current checkout. Review outgoing commits, older
asset versions and binary provenance separately. Inspect all applicable
[Apache 2.0 redistribution terms](https://www.apache.org/licenses/LICENSE-2.0)
and [LGPL 2.1 source and relinking conditions](https://www.gnu.org/licenses/old-licenses/lgpl-2.1.en.html)
for the actual build inputs before distributing binaries. Automated checks
cannot establish authorship or grant legal clearance.

### Release checks

The public test suite uses synthetic inputs. Its static check keeps test code and
workflows to host executables and synthetic inputs.
It does not prove that arbitrary code cannot read an external file.
The [release checks](dev/panel.md#verify-a-release-before-publication)
compare native build inputs and outputs, archive contents and permissions.
Review changes to the lock files and license notices together.

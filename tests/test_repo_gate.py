"""The repository gate runs with every suite and rejects foreign content."""

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_repo", ROOT / "scripts" / "check_repo.py"
)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


def test_repository_passes_the_gate():
    assert gate.check() == []


class AnyFile:
    """Stands in for the file list where a test plants files of its own."""

    def get(self, folder, default=()):
        return self

    def __contains__(self, name):
        return True


LISTED = gate.OWN_FILES


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A minimal checkout with the legal documents of this repository."""
    monkeypatch.setattr(gate, "OWN_FILES", AnyFile())
    for name in (
        "LICENSE",
        "NOTICE",
        "THIRD_PARTY_NOTICES",
        "PRIVACY.md",
        "README.md",
        "docs/legal.md",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    (tmp_path / "docs/reference.md").write_text("# Reference\n")
    icon = tmp_path / gate.BRAND_ICON
    icon.parent.mkdir(parents=True)
    shutil.copy(ROOT / gate.BRAND_ICON, icon)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def plant(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return gate.check(root)


def test_minimal_repository_passes(repo):
    assert gate.check(repo) == []


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        ("firmware/update.fwz", b"synthetic", "forbidden foreign/runtime directory"),
        ("tests/rootfs.img", b"synthetic", "payload"),
        ("tests/capture.pcap", b"synthetic", "payload"),
        ("tests/fixtures/bt_daemon", b"\x7fELF\x02\x01\x01", "ELF"),
        ("tests/fixtures/data", b"PK\x03\x04synthetic", "zip archive"),
        ("tests/fixtures/ring.jpg", b"\xff\xd8\xff\xe0synthetic", "picture, recording"),
        ("tests/fixtures/still", b"\x89PNG\r\n\x1a\nsynthetic", "picture, recording"),
        ("tests/fixtures/clip.bin2", b"\0\0\0\x18ftypisomsynth", "picture, recording"),
        (
            "tests/fixtures/visitor.wav",
            b"RIFF\x24\0\0\0WAVEsynth",
            "picture, recording",
        ),
        ("tests/fixtures/station.log", "boot\n", "picture, recording or log"),
        (
            "docs/images/readme/ha-doorbell-card-en.webp",
            b"RIFF\x24\0\0\0WEBPother",
            "picture, recording",
        ),
        (
            "tests/extracted/etc/init.d/wifi.sh",
            "#!/bin/sh\n",
            "forbidden foreign/runtime directory",
        ),
        (
            "tests/excerpt.py",
            "x = 'FUN_abcdef12(param_1,local_80);'\n",
            "generated-symbol",
        ),
        ("tests/excerpt.c", "/* uVar15 = g_strdup(...) */\n", "generated-symbol"),
        (
            "docs/listing.md",
            "    abcdef12:  aa bb cc dd   test example\n",
            "instruction-listing",
        ),
        ("docs/example.md", "Binary analysis of example", "development-note"),
        ("tests/key.txt", "-----BEGIN OPENSSH " + "PRIVATE KEY-----\n", "private-key"),
        (
            "tests/token.py",
            "TOKEN = '"
            + "eyJ"
            + "hbGciOiJIUzI1NiJ9"
            + "."
            + "eyJzdWIiOiJleGFtcGxlIn0"
            + ".sig'\n",
            "jwt-token",
        ),
        (
            "docs/token.md",
            "Create a " + "LL" + "AT in your profile.\n",
            "home-assistant-token",
        ),
        ("tests/home.py", "PATH = '/home/" + "someone/rootfs'\n", "personal-home-path"),
        ("tests/lan.py", "HOST = '192.168." + "1.10'\n", "private-network-address"),
        ("tests/mac.py", "MAC = '00:03:" + "50:12:34:56'\n", "station-mac"),
        (
            "tests/module.py",
            "ID = 'a1b2c3-0000-" + "a1b2c3d4e5f6'\n",
            "station-module-id",
        ),
        (
            "native_agent/src/x.c",
            "/* As seen on " + "firmware 1.2.1. */\n",
            "development-note",
        ),
        ("docs/x.md", "Sent as " + "bt_" + "x does.\n", "development-note"),
        ("docs/y.md", "Sent as `" + "bt_" + "x` does.\n", "development-note"),
        ("tests/seen.py", "# Seen on " + "firmware 1.2.1\n", "development-note"),
        (
            "custom_components/bticino_c3x2/wrapped.py",
            "# The frame was recorded on the\n# physical " + "station.\n",
            "development-note",
        ),
        (
            "native_agent/src/y.c",
            "/* Read from\n * Firm" + "ware 1.2.1. */\n",
            "development-note",
        ),
        ("tests/owner.md", "contact mem" + "phi2 for access\n", "personal-owner"),
        (
            "custom_components/bticino_c3x2/helper.py",
            "# taken from c300x-" + "controller\n",
            "third-party reference",
        ),
    ],
)
def test_planted_foreign_content_is_rejected(repo, name, content, rule):
    failures = plant(repo, name, content)
    assert any(rule in failure and name in failure for failure in failures), failures


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (
            "native_agent/call/hook.c",
            "/* The handler at 0x" + "ddddd forwards it. */\n",
        ),
        ("native_agent/call/hook.h", "int x; // see 0x" + "AABBC\n"),
        (
            "custom_components/bticino_c3x2/session.py",
            "FRAME = 1  # handled at 0x" + "aabbc\n",
        ),
        (
            "custom_components/bticino_c3x2/docs.py",
            '"""Starts the view via 0x' + 'aaaaa."""\n',
        ),
        ("native_agent/scripts/probe.bash", "# original 0x" + "bbbbb\n"),
        ("docs/dev/notes.md", "The cleanup at 0x" + "ccccc publishes it.\n"),
    ],
)
def test_firmware_address_in_comment_or_document_is_rejected(repo, name, content):
    failures = plant(repo, name, content)
    assert failures == [f"firmware address in a comment or document: {name}"]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        # Code, not prose: a bound and a mask.
        ("custom_components/bticino_c3x2/limits.py", "MAX = 0x" + "FFFFFFFF\n"),
        ("native_agent/src/x.c", "static const unsigned k = 0x" + "428a2f98;\n"),
        # Small structure offsets in code; a size in a comment.
        ("native_agent/call/x.c", "int v = read_int(state, 0xabc); /* 0x70 bytes */\n"),
        # The code's own address table.
        (
            "native_agent/call/am_build.c",
            "ORIGINAL(f, 0x" + "bababa);\n",
        ),
    ],
)
def test_code_values_and_the_address_table_are_allowed(repo, name, content):
    assert plant(repo, name, content) == []


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("native_agent/call/x.c", "/* The field at +0xabc holds it. */\n"),
        ("native_agent/call/x.h", "// read at top + 0x40\n"),
        (
            "custom_components/bticino_c3x2/state.py",
            "# state + 0xdef lists the requests\n",
        ),
        ("docs/dev/notes.md", "The field at offset 0x" + "abc is the phase.\n"),
        ("README.md", "Reads `0x" + "3c8`.\n"),
        ("NOTICE", "Uses 0x" + "1a8.\n"),
    ],
)
def test_firmware_offset_in_comment_or_document_is_rejected(repo, name, content):
    failures = plant(repo, name, content)
    assert f"firmware offset in a comment or document: {name}" in failures


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("docs/dev/notes.md", "The adapter calls send_msg_" + "to_mon.\n"),
        ("docs/c3x2/x.md", "The hook covers `bt_" + "answering_machine`.\n"),
        ("README.md", "It wraps jsonbuf_" + "to_jsonmsg.\n"),
        ("NOTICE", "Loaded into bt_" + "av_media.\n"),
    ],
)
def test_firmware_names_in_documents_are_rejected(repo, name, content):
    failures = plant(repo, name, content)
    assert f"firmware program or function name in a document: {name}" in failures


@pytest.mark.parametrize(
    ("name", "content"),
    [
        # Documents say what the project does.
        (
            "docs/dev/notes.md",
            (
                "The agent loads an adapter into the station's answering-machine "
                "program. Frame `*8*201#1*11##`, port `0600`, size 960x576.\n"
            ),
        ),
        # Code names what it binds to, and its comments may say so.
        (
            "native_agent/call/x.c",
            '/* Wraps send_msg_to_mon. */ void *f = dlsym(RTLD_NEXT, "send_msg_to_mon");\n',
        ),
        (
            "native_agent/scripts/wrapper-am",
            "exec /home/bticino/bin/bt_" + "av_media\n",
        ),
    ],
)
def test_project_descriptions_and_code_names_are_allowed(repo, name, content):
    assert plant(repo, name, content) == []


def test_every_resolved_firmware_name_is_listed():
    """A name the code resolves at run time is kept out of documents."""
    resolved = set()
    for path in (ROOT / "native_agent").rglob("*.c"):
        text = path.read_text(encoding="utf-8")
        resolved.update(re.findall(r'(?:dlsym\(\w+, *|IMPORT\(\w+, *)"(\w+)"', text))
    public = {
        name for name in resolved if name.startswith(("g_", "gst_", "soup_", "__"))
    }
    assert resolved - public
    assert resolved - public <= set(gate.FIRMWARE_SYMBOLS)


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        ("tests/dotted.py", "MAC = '0003." + "5012.3456'\n", "station-mac"),
        ("tests/other.py", "MAC = '3c:5a:" + "b4:12:9f:07'\n", "hardware-address"),
        ("tests/other2.py", "MAC = '3c5a." + "b412.9f07'\n", "hardware-address"),
        ("tests/host.py", "HOST = '93.184." + "216.34'\n", "public-address"),
        ("tests/tool.py", "# reverse " + "engineered from it\n", "development-note"),
        ("docs/tool.md", "Sniffed " + "with a tool.\n", "development-note"),
        ("tests/tool2.py", "# decompiler " + "output\n", "development-note"),
        ("tests/tool3.c", "/* from the disas" + "sembly */\n", "development-note"),
        ("docs/dump.md", "From the firmware " + "analysis.\n", "development-note"),
        (
            "tests/real.py",
            "# observed at a real " + "station\n",
            "development-note",
        ),
        ("docs/de.md", "An der Station " + "gemessen.\n", "development-note"),
        (
            "native_agent/src/z.c",
            "/* " + "bt_" + "daemon answers first. */\nint x;\n",
            "firmware program name in a comment",
        ),
        (
            "custom_components/bticino_c3x2/z.py",
            "# " + "bt_" + "daemon answers first.\nX = 1\n",
            "firmware program name in a comment",
        ),
        ("tests/excerpt.cpp", "x = FUN_abcdef12(param_1);\n", "generated-symbol"),
        ("tests/excerpt.qml", "// uVar15 = call()\n", "generated-symbol"),
        ("tests/excerpt.dart", "var a = FUN_abcdef12();\n", "generated-symbol"),
        ("tests/excerpt.html", "<p>FUN_abcdef12</p>\n", "generated-symbol"),
        ("tests/blob.py", "DATA = '" + "Ab3/" * 60 + "'\n", "encoded data block"),
        ("tests/blob.txt", "0123456789abcdef" * 9 + "\n", "encoded data block"),
        ("docs/logo.svg", "<svg/>\n", "payload"),
        ("docs/manual.pdf", b"%PDF-1.4 synthetic", "payload"),
        ("panel/font.ttf", b"\0\x01\0\0synthetic", "payload"),
        (
            "docs/trailer.md",
            "Co-Authored" + "-By: Someone <a@example.invalid>\n",
            "authorship-trailer",
        ),
        (
            "docs/path.md",
            "It is kept in /home/" + "bticino/cfg/x.conf.\n",
            "station-path",
        ),
        ("docs/ui.md", "The stock " + "Flutter UI writes it.\n", "vendor-behaviour"),
        ("docs/app.md", "The original " + "app does the same.\n", "vendor-behaviour"),
        (
            "tests/call.py",
            "# The station's daemon " + "calls send() first.\n",
            "vendor-behaviour",
        ),
        (
            "native_agent/src/q.c",
            "/* QSettings::" + 'value("v") */\n',
            "vendor-behaviour",
        ),
        ("docs/we.md", "We " + "discovered a table.\n", "found-out"),
        ("tests/v.py", "# Values from the " + "station of 2026-01-01.\n", "found-out"),
        ("tests/de.py", "# Im Image " + "gefunden: der Wert\n", "found-out"),
        ("docs/de.md", "Laut " + "Firmware setzt er.\n", "found-out"),
        ("docs/seen.md", "An der Station am 1.1. " + "gesehen.\n", "found-out"),
        ("docs/wifi.md", "ssid" + "=Home Net\n", "station-network"),
        ("docs/net.md", "Network" + ": Home-5G\n", "station-network"),
        ("tests/mac.py", "# WLAN adapter " + "a1b2c3d4e5f6\n", "station-network"),
        ("docs/host.md", "Host BTicino-" + "C3X2-ABCDEF.\n", "station-network"),
        ("docs/thanks.md", "Thanks to " + "Ol" + "li.\n", "maintainer-name"),
    ],
)
def test_private_values_notes_and_foreign_assets_are_rejected(
    repo, name, content, rule
):
    failures = plant(repo, name, content)
    assert any(rule in failure and name in failure for failure in failures), failures


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tests/dotted.py", "MAC = '0011.2233.4455'\n"),
        ("tests/other.py", "MAC = '66:77:88:99:aa:bb'\nNONE = '00:00:00:00:00:00'\n"),
        ("tests/host.py", "HOST = '203.0.113.7'\nGROUP = '239.1.1.1'\nV = '1.2.1'\n"),
        ("tests/sniff.py", "# never cached, never sniffed\n"),
        ("docs/hash.md", "sha256 " + "0123456789abcdef" * 4 + "\n"),
        ("tests/hash.py", "DIGEST = '" + "0123456789abcdef" * 8 + "'\n"),
        (
            "custom_components/bticino_c3x2/run.py",
            'SCRIPT = """\npidof ' + "bt_" + 'daemon\n"""\n',
        ),
        ("native_agent/src/run.c", 'const char *name = "' + "bt_" + 'daemon";\n'),
        ("docs/people.md", "Written by the project's authors.\n"),
    ],
)
def test_synthetic_values_and_run_time_names_are_allowed(repo, name, content):
    assert plant(repo, name, content) == []


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        ("lvgl/src/core.c", "int x;\n", "unexpected top-level entry"),
        ("panel/lvgl/LICENCE.txt", "MIT\n", "licence or notice file of another work"),
        ("panel/lib/COPYING", "text\n", "licence or notice file of another work"),
        ("panel/widget.cpp", "int x;\n", "file kind the project does not write"),
        (
            "custom_components/bticino_c3x2/data.xml",
            "<a/>\n",
            "file kind the project does not",
        ),
        (
            "panel/easing.c",
            "/* Copy" + "right (c) 2020 Someone */\nint x;\n",
            "copyright or licence header of another work",
        ),
        (
            "custom_components/bticino_c3x2/lib.js",
            "/* @lic" + "ense MIT */\n",
            "copyright or licence header of another work",
        ),
        (
            "tests/helper.py",
            "# SPDX-License" + "-Identifier: MIT\n",
            "copyright or licence header of another work",
        ),
        (
            "panel/font.h",
            "/* Permission is hereby" + " granted, free of charge */\n",
            "copyright or licence header of another work",
        ),
    ],
)
def test_foreign_trees_licences_and_headers_are_rejected(repo, name, content, rule):
    failures = plant(repo, name, content)
    assert any(rule in failure and name in failure for failure in failures), failures


def test_own_kinds_and_notice_pictures_are_allowed(repo):
    assert plant(repo, "panel/Makefile", "all:\n") == []
    assert plant(repo, "docs/legal2.md", "Keeps copyright and notices.\n") == []
    assert plant(repo, "SECURITY.md", "# Security\n") == []


def test_changed_licence_text_is_reported(repo):
    (repo / "LICENSE").write_text("Another licence\n")
    assert "LICENSE differs from the project's licence text" in gate.check(repo)


def test_agent_bundle_takes_only_its_own_files(repo):
    bundle = repo / gate.AGENT_BUNDLE
    bundle.mkdir(parents=True)
    script = b"echo 1\n"
    (bundle / "other.sh").write_bytes(script)
    (bundle / "c3x2-agent").write_bytes(script)
    failures = gate.check(repo)
    assert any(
        "unexpected agent bundle file" in f and "other.sh" in f for f in failures
    )
    assert any(
        "unexpected agent bundle file" in f and "c3x2-agent" in f for f in failures
    )


def test_single_matching_line_is_not_an_excerpt(repo):
    name = "sample.sh"
    (repo / name).write_text("echo example-first\necho unrelated-value\n")
    scripts = (gate._script_lines("echo example-first\necho example-second"),)
    assert gate.check_firmware_excerpts(repo, [name], scripts) == []


def test_ignored_files_are_not_checked(repo):
    (repo / ".gitignore").write_text("dist/\n")
    assert plant(repo, "dist/bticino_c3x2.zip", b"PK\x03\x04") == []


def test_station_paths_and_documentation_addresses_are_allowed(repo):
    assert (
        plant(
            repo,
            "native_agent/scripts/probe.bash",
            "cat /home/bticino/cfg/x /home/root/y\nHOST=192.0.2.10\nMAC=00:11:22:33:44:55\n",
        )
        == []
    )


def test_public_repository_url_is_allowed(repo):
    assert (
        plant(
            repo,
            "custom_components/bticino_c3x2/manifest.json",
            f'{{"documentation": "{gate.PUBLIC_REPOSITORY_URL}"}}',
        )
        == []
    )


def test_public_handle_is_allowed(repo):
    owner = "mem" + "phi2"
    text = f'{{"codeowners": ["@{owner}"]}}'
    assert plant(repo, "custom_components/bticino_c3x2/manifest.json", text) == []
    # The bare name, another repository or a longer handle stay private.
    for text in (
        f"ask {owner}\n",
        f"https://github.com/{owner}/other\n",
        f"@{owner}-x\n",
    ):
        assert "possible private value (personal-owner) in docs/notes.md" in plant(
            repo, "docs/notes.md", text
        )


def test_no_executable_in_agent_sources(repo):
    assert any(
        "ELF" in f for f in plant(repo, gate.AGENT_BUNDLE + "/c3x2-agent", b"\x7fELF")
    )


def test_agent_bundle_scripts_and_version_match_their_sources(repo):
    bundle = repo / gate.AGENT_BUNDLE
    bundle.mkdir(parents=True)
    scripts = repo / "native_agent/scripts"
    scripts.mkdir(parents=True)
    for name, data in (("status.bash", b"echo 1\n"), ("version", b"0.3.0\n")):
        (bundle / name).write_bytes(data)
    (scripts / "status.bash").write_bytes(b"echo 1\n")
    (repo / "native_agent/VERSION").write_bytes(b"0.3.0\n")
    assert gate.check(repo) == []
    # Reject stale copies in the checkout.
    (scripts / "status.bash").write_bytes(b"echo 2\n")
    (repo / "native_agent/VERSION").write_bytes(b"0.3.1\n")
    failures = gate.check(repo)
    assert any("script differs from its source" in f for f in failures)
    assert any("version differs from its source" in f for f in failures)


def test_legal_documents_are_required(repo):
    (repo / "docs/legal.md").write_text("# Legal\n")
    (repo / "PRIVACY.md").unlink()
    failures = gate.check(repo)
    assert "missing required path: PRIVACY.md" in failures
    assert any("docs/legal.md must mention" in f for f in failures)


def test_changed_brand_icon_is_reported(repo):
    (repo / gate.BRAND_ICON).write_bytes(b"\x89PNG other artwork")
    assert any("brand" in f for f in gate.check(repo))


def test_reports_name_rule_and_path_but_not_the_value(repo):
    secret = "/home/" + "someone/very-private"
    failures = plant(repo, "tests/x.py", f"P = '{secret}'\n")
    assert failures and all(secret not in failure for failure in failures)


def test_command_line_exit_status():
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_repo.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_embedded_script_matches_synthetic_reference(repo):
    example = "echo example-first\n  echo example-second"
    name = "sample.py"
    (repo / name).write_text(f"example = {example!r}")
    scripts = ({"echo example-first", "echo example-second"},)
    assert gate.check_firmware_excerpts(repo, [name], scripts) == [
        "possible external startup script in sample.py"
    ]


LINE = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVphYmNkZWZnaGlqa2xtbm9wcXJzdHV2d3h5"


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        # Licence wording without a year.
        ("panel/a.c", "/* All rights " + "reserved. */\n", "copyright or licence"),
        ("panel/b.c", "/* Licensed " + "under the Example terms. */\n", "licence"),
        (
            "panel/c.c",
            "/* GNU General " + "Public License applies. */\n",
            "copyright or licence",
        ),
        (
            "panel/d.py",
            "# This is free " + "software; you can redistribute it.\n",
            "copyright or licence",
        ),
        # Folders and files the project does not have.
        ("panel/lib/x.c", "int x;\n", "unexpected folder in panel"),
        ("native_agent/import/x.c", "int x;\n", "unexpected folder in native_agent"),
        (
            "custom_components/bticino_c3x2/libs/x.py",
            "X = 1\n",
            "unexpected folder in custom_components/bticino_c3x2",
        ),
        (
            "custom_components/bticino_c3x2/frontend/x.min.js",
            "var a=1;\n",
            "minified file",
        ),
        # Encoded data in its wrapped forms.
        ("tests/wrapped.py", "DATA = (\n" + f'    "{LINE}"\n' * 3 + ")\n", "encoded"),
        ("panel/table.c", "char t[] = {" + "0x12, " * 48 + "};\n", "encoded data"),
        ("panel/text.c", 'char t[] = "' + "\\x41" * 24 + '";\n', "encoded data"),
        ("panel/data.S", ".word 0x11223344\n" * 12, "encoded data"),
        # Addresses.
        ("tests/v6.py", "HOST = '2a01:" + "4f8:1:2::3'\n", "public-address"),
        ("tests/mac.py", "MAC = '0003" + "50123456'\n", "station-mac"),
        # Where something was learned.
        ("tests/a.py", "# We found " + "that the station waits.\n", "development-note"),
        ("tests/b.py", "# Traced " + "in the binary.\n", "development-note"),
        ("tests/c.py", "# Measured " + "on a real device.\n", "development-note"),
        ("tests/d.py", "def test_x_as_the_" + "app_does():\n    pass\n", "development"),
        ("docs/d.md", "Use it as the " + "app does.\n", "development-note"),
        ("docs/e.md", "Im " + "Mitschnitt gesehen.\n", "development-note"),
        ("docs/f.md", "Durch " + "Ausprobieren gefunden.\n", "development-note"),
        ("docs/g.md", "Am Montag mit" + "geschnitten.\n", "development-note"),
        # Identifiers a tool generates.
        ("panel/e.c", "int sub_" + "1A2B4(void);\n", "generated-symbol"),
        ("panel/f.c", "int __fast" + "call f(void);\n", "generated-symbol"),
        ("panel/g.c", "x = *(_DW" + "ORD *)p;\n", "generated-symbol"),
        # A program name the code does not address.
        (
            "native_agent/src/z.c",
            'const char *n = "' + "bt_" + 'example_service";\n',
            "firmware program name in data",
        ),
        (
            "custom_components/bticino_c3x2/z.json",
            '{"name": "' + "bt_" + 'example_service"}\n',
            "firmware program name in data",
        ),
        (
            "native_agent/scripts/wrapper-am",
            "#!/bin/sh\n# Runs " + "bt_" + "daemon first.\n",
            "firmware program name in a comment",
        ),
    ],
)
def test_further_foreign_content_is_rejected(repo, name, content, rule):
    failures = plant(repo, name, content)
    assert any(rule in failure and name in failure for failure in failures), failures


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("panel/a.c", "/* Every right to the buffer is reserved here. */\nint x;\n"),
        ("docs/b.md", "The project is licensed under the Apache License 2.0.\n"),
        ("native_agent/src/x.c", "int x;\n"),
        ("custom_components/bticino_c3x2/frontend/x.js", "var a = 1;\n"),
        ("tests/wrapped.py", "DATA = (\n" + f'    "{LINE}"\n' * 2 + ")\n"),
        ("panel/table.c", "char t[] = {" + "0x12, " * 16 + "};\n"),
        ("panel/text.c", 'char t[] = "' + "\\x41" * 8 + '";\n'),
        ("panel/data.S", ".word 0x11223344\n" * 4),
        ("tests/v6.py", "HOST = '2001:db8::7'\nT = '12:00:00'\n"),
        ("tests/a.py", "# The reply is found once that station answers.\n"),
        ("docs/d.md", "Use it as in the app.\n"),
        ("panel/e.c", "int subtotal_1(void);\nint dword;\n"),
        ("native_agent/src/z.c", 'const char *n = "' + "bt_" + 'av_media";\n'),
        (
            "native_agent/scripts/wrapper-am",
            "#!/bin/sh\n# Runs the program.\nexec " + "bt_" + "daemon\n",
        ),
    ],
)
def test_near_misses_are_allowed(repo, name, content):
    assert plant(repo, name, content) == []


def test_an_incomplete_licence_text_is_reported(repo):
    path = repo / "THIRD_PARTY_NOTICES"
    path.write_text(path.read_text().replace(gate.LICENCE_END, ""))
    assert gate.check(repo) == [
        "THIRD_PARTY_NOTICES must hold the complete licence text"
    ]


def test_an_unlisted_file_in_a_source_tree_is_reported(repo, monkeypatch):
    monkeypatch.setattr(gate, "OWN_FILES", LISTED)
    assert plant(repo, "panel/live.c", "int x;\n") == []
    assert plant(repo, "panel/extra.c", "int x;\n") == [
        "file not listed for panel: panel/extra.c"
    ]
    assert sorted(plant(repo, "docs/extra.md", "Text.\n")) == [
        "file not listed for docs: docs/extra.md",
        "file not listed for panel: panel/extra.c",
    ]


@pytest.mark.parametrize(
    "name",
    [
        "custom_components/other/__init__.py",
        "custom_components/bticino_c3x2_extra/frontend/card.js",
        "custom_components/extra.py",
        "tests/extra_test.py",
        "tests/samples/wifi.sh",
        "scripts/extra.py",
        ".github/workflows/extra.yml",
        "docs/c3x2/extra.md",
    ],
)
def test_an_unlisted_test_document_or_workflow_is_reported(repo, monkeypatch, name):
    monkeypatch.setattr(gate, "OWN_FILES", LISTED)
    failures = plant(repo, name, "x = 1\n")
    assert any(
        "not listed for" in f and name in f or "unexpected folder" in f and name in f
        for f in failures
    ), failures


def test_listed_tests_documents_and_workflows_are_allowed(repo, monkeypatch):
    monkeypatch.setattr(gate, "OWN_FILES", LISTED)
    for name in ("tests/test_repo_gate.py", "docs/c3x2/de.md", "scripts/package.py"):
        plant(repo, name, "x = 1\n")
    assert plant(repo, ".github/workflows/release.yml", "on: push\n") == []


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tests/fragment.txt", b"\x00\x00\xa0\xe1" * 8 + b"text"),
        ("docs/a.md", b"caf\xe9 latin-1\n"),
    ],
)
def test_binary_data_in_a_text_file_is_rejected(repo, name, content):
    failures = plant(repo, name, content)
    assert f"binary data in a text file: {name}" in failures, failures


def test_utf8_text_is_allowed(repo):
    assert plant(repo, "docs/a.md", "Grüße, Größe und Maß.\n") == []


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        (
            "native_agent/src/a.c",
            "/* Taken from a memory " + "dump. */\n",
            "analysis-note",
        ),
        (
            "custom_components/bticino_c3x2/b.py",
            "# The original " + "binary checks it.\n",
            "analysis-note",
        ),
        (
            "custom_components/bticino_c3x2/c.py",
            "# The firm" + "ware sends it twice.\n",
            "analysis-note",
        ),
        (
            "custom_components/bticino_c3x2/d.py",
            "# Seen in a bus " + "capture.\n",
            "analysis-note",
        ),
        (
            "custom_components/bticino_c3x2/e.py",
            "# Laut Analyse " + "der Datei.\n",
            "analysis-note",
        ),
        (
            "custom_components/bticino_c3x2/f.py",
            "# Until the 0.3.0 test " + "build.\n",
            "analysis-note",
        ),
        ("docs/g.md", "It took 2 s on 2026-01-02 " + "at 10:11.\n", "analysis-note"),
        (
            "custom_components/bticino_c3x2/h.py",
            "# The factory root " + "password.\n",
            "analysis-note",
        ),
        (
            "native_agent/src/i.c",
            "/* lib" + "btfoo.so resolves it. */\n",
            "analysis-note",
        ),
        (
            "custom_components/bticino_c3x2/j.py",
            "# TO" + "DO: check it.\n",
            "open-task",
        ),
        (
            "custom_components/bticino_c3x2/k.py",
            "# Written by Clau" + "de.\n",
            "authorship-note",
        ),
        (
            "tests/l.py",
            'K = "ssh-ed25519 AAAA' + "C3NzaC1lZDI1NTE5AAAAIJq3" + '"\n',
            "personal-data",
        ),
        ("tests/m.py", 'H = "root:$' + '6$abcdefgh$xyz"\n', "personal-data"),
        ("tests/n.py", 'W = {"ss' + 'id": "Home-KL"}\n', "personal-data"),
        ("tests/o.py", 'WLAN_RAW = "a4cf' + '129b3e71"\n', "personal-data"),
        ("tests/p.py", 'HOST = "ha.fritz' + '.box"\n', "personal-data"),
        ("tests/q.py", 'LABEL = "Linden' + 'weg 14"\n', "personal-data"),
        ("tests/r.sh", "### BEGIN INIT" + " INFO\n", "foreign-material"),
        ("tests/s.py", 'P = "/mnt/x/unpacked/' + 'home/x"\n', "foreign-material"),
        (
            "tests/t.py",
            'P = """' + "\nmap geq set a 0" * 3 + '"""\n',
            "foreign-material",
        ),
        ("docs/u.md", "Contact: some" + "one@mail.example.de\n", "mail-address"),
        (
            "docs/v.md",
            "See https://github.com/some" + "one/notes.\n",
            "foreign-repository",
        ),
    ],
)
def test_analysis_notes_and_personal_data_are_rejected(repo, name, content, rule):
    failures = plant(repo, name, content)
    assert f"possible private value ({rule}) in {name}" in failures, failures


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("docs/a.md", "The station keeps the call open for 30 s.\n"),
        ("docs/b.md", "Event on 2026-01-02, 10:11 in the logbook.\n"),
        ("tests/c.py", 'MAIL = "a@example.invalid"\nW = {"ssid": ""}\n'),
        ("tests/d.py", 'ID = "123456789abc"\nHOST = "station.local"\n'),
        ("docs/e.md", "See https://github.com/lvgl/lvgl for LVGL.\n"),
        (
            "custom_components/bticino_c3x2/f.py",
            "# The default password field stays empty.\n",
        ),
    ],
)
def test_near_misses_of_the_new_rules_are_allowed(repo, name, content):
    assert plant(repo, name, content) == []


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        (
            "native_agent/src/a.c",
            "char d[] = {" + "12, " * 60 + "};\n",
            "encoded data block",
        ),
        ("tests/b.py", 'B = "' + "Ab3dE5fG7h" * 11 + '"\n', "encoded data block"),
        ("docs/c.md", "   12340:\t12345678 \ttest\tr1, r2\n", "instruction-listing"),
        ("tests/d.c", "long s = *(long *)(top + 0x20);\n", "pointer-arithmetic"),
        (
            "panel/e.c",
            "/* (C) 2019 Example Corp. */\nint x;\n",
            "copyright or licence header",
        ),
        (
            "panel/f.c",
            "/* MIT" + " License */\nint x;\n",
            "copyright or licence header",
        ),
        (
            "panel/g.c",
            "/* @author" + " J. Doe */\nint x;\n",
            "copyright or licence header",
        ),
        (
            "custom_components/bticino_c3x2/h.py",
            "# Same order as mqtt_" + "publish uses.\nX = 1\n",
            "firmware function name in a comment",
        ),
        (
            "tests/i.py",
            'S = "' + "bt_" + 'device_manager[412]: ready"\n',
            "firmware program name in test data",
        ),
        (
            "tests/j.py",
            'S = "calls send_msg_' + 'to_mon"\n',
            "firmware function name in test data",
        ),
    ],
)
def test_encoded_listings_headers_and_station_names_are_rejected(
    repo, name, content, rule
):
    failures = plant(repo, name, content)
    assert any(rule in f and name in f for f in failures), failures


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("native_agent/src/a.c", "char d[] = {" + "12, " * 20 + "};\n"),
        ("tests/b.py", 'B = "' + "abcdefghij" * 11 + '"\n'),
        ("native_agent/src/c.c", "long s = ((long *)top)[4];\n"),
        ("tests/d.py", 'S = "' + "bt_" + 'daemon is running"\n'),
    ],
)
def test_near_misses_of_encoded_and_station_names_are_allowed(repo, name, content):
    assert plant(repo, name, content) == []


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("tests/check.py", "path = os.getenv('C3X2_" + "ROOTFS')"),
        ("tests/open.py", "data = (base / 'root" + "fs-1.0' / 'bin').read_bytes()"),
        ("tests/build.py", "path = os.getenv('C3X2_' + 'SYSROOT')"),
        ("tests/paths.py", "path = base / '../example-" + "lab/images'"),
        ("tests/helper.py", "# use ../firmware-" + "tests for the samples"),
        ("panel/check_demo.sh", "test -d ../example-" + "fwpatch"),
        ("tests/run.py", "run(['qemu-' + 'aarch64', name])"),
        (".github/workflows/test.yml", "run: qemu-" + "arm-static app"),
        ("native_agent/tests/run.sh", "test -d /tmp/root" + "fs"),
    ],
)
def test_external_inputs_stay_out_of_public_tests(repo, path, text):
    assert any("public test references" in e for e in plant(repo, path, text))


def test_public_test_cannot_read_indirect_target(repo):
    text = "folder = base / 'usr' / 'bin'\nprogram = folder / 'example'\nraw = program.read_bytes()"
    assert any(
        "reads a target program" in e for e in plant(repo, "tests/demo.py", text)
    )


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        ("docs/a.md", "Changed " + "in 0.4.0: it is encrypted.\n", "history-note"),
        (
            "custom_components/bticino_c3x2/b.py",
            "# The token " + "it used to send.\n",
            "history-note",
        ),
        ("docs/c.md", "Earlier " + "versions patched it.\n", "history-note"),
        ("docs/d.md", "Die Werte gelten seit " + "0.5.0.\n", "history-note"),
        ("docs/e.md", "Run it from the lab " + "checkout.\n", "lab-reference"),
        (
            "tests/f.py",
            'R = "/var/tmp/c3x2-ram-' + '20260101/x.json"\n',
            "lab-reference",
        ),
        (
            "custom_components/bticino_c3x2/g.py",
            "# The strings " + "of the library list it.\n",
            "analysis-note",
        ),
        (
            "native_agent/src/h.c",
            "/* Found by preloading " + "a logger into it. */\n",
            "analysis-note",
        ),
        ("docs/i.md", "Internally, the " + "station keeps a timer.\n", "analysis-note"),
        ("docs/j.md", "Averaged " + "over 20 rings.\n", "analysis-note"),
        ("native_agent/tests/k.c", "int x = ((int *)v3" + ")[106];\n", "analysis-note"),
        ("tests/l.py", 'L = "Type 1 S/' + 'N 2231K04217"\n', "personal-data"),
        ("tests/l2.py", 'SERIAL = "C3X2-' + '2219-004711"\n', "personal-data"),
        ("tests/m.py", 'P = "+49 171 ' + '4839921"\n', "personal-data"),
        ("tests/n.py", 'H = {"latitude": 50.' + "93127}\n", "personal-data"),
        ("tests/o.py", 'W = {"key": "Sommer' + '2025haus"}\n', "personal-data"),
        ("tests/p.py", 'HOST = "ha-pi4.' + 'lan"\n', "personal-data"),
        ("docs/q.md", "Write to someone(" + "at)example-home.de.\n", "personal-data"),
        (
            "tests/r.py",
            'T = "x7Kq2_Pz9LmA0vB3nR8sT1uW4' + 'yC6dE5fG7hJ2kM9pQ0"\n',
            "personal-data",
        ),
        (
            "tests/s.py",
            'L = "Dec 19 07:42:13 box daemon' + '[731]: up"\n',
            "personal-data",
        ),
        ("docs/t.md", "```q" + "ml\nItem {}\n```\n", "foreign-material"),
        (
            "tests/u.py",
            'S = """\n[service_wifi' + '_x_managed_psk]\n"""\n',
            "foreign-material",
        ),
        (
            "tests/v.py",
            'U = """\n[Un' + 'it]\nDescription=x\n"""\n',
            "foreign-material",
        ),
        (
            "custom_components/bticino_c3x2/w.js",
            'const i = "M12 2C6.47 2 2 6.47 2 12'
            + 's4.47 10 10 10 10-4.47 10-10S17.53 2 12 2z";\n',
            "foreign-material",
        ),
        ("tests/x.py", 'ID = "b827eb4c' + '1d2e"\n', "device-id"),
        ("tests/y.py", 'HOME = "61b8d3f2a9c4e1002b7f6a3c"\n', "device-id"),
    ],
)
def test_history_lab_and_station_data_are_rejected(repo, name, content, rule):
    failures = plant(repo, name, content)
    assert f"possible private value ({rule}) in {name}" in failures, failures


@pytest.mark.parametrize(
    ("name", "content", "rule"),
    [
        (
            "docs/a.md",
            "```\n00000000: 7f45 4c46 0201 0100 0000 0000 0000 0000  .ELF\n```\n",
            "foreign-material",
        ),
        (
            "native_agent/src/b.c",
            "char b[] = {" + "0x1f, " * 24 + "};\n",
            "encoded data block",
        ),
        (
            "native_agent/src/c.c",
            "short t[] = {" + "0x1021, " * 32 + "};\n",
            "encoded data block",
        ),
        ("panel/d.S", "    .word 0x1\n" * 6, "encoded data block"),
        (
            "tests/e2.py",
            "B = (\n" + ('    "' + "/9j/4AAQSkZJRgABAQEASABI" * 2 + '"\n') * 4 + ")\n",
            "encoded data block",
        ),
        (
            "tests/e.py",
            "B = (\n" + ('    "' + "Ab3dE5fG" * 5 + '"\n') * 8 + ")\n",
            "encoded data block",
        ),
        (
            "panel/f.c",
            "/* (C) ChaN, " + "2021 */\nint x;\n",
            "copyright or licence header",
        ),
    ],
)
def test_dumps_tables_and_short_headers_are_rejected(repo, name, content, rule):
    failures = plant(repo, name, content)
    assert any(rule in f and name in f for f in failures), failures


def test_public_test_connecting_to_a_station_is_rejected(repo):
    text = (
        'host = os.environ.get("C3X2_'
        + 'STATION")\nasync with asyncssh.connect(host):\n    pass\n'
    )
    assert any("connects to a station" in e for e in plant(repo, "tests/real.py", text))


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("docs/a.md", "The values apply to version 0.9.0.\nCheck it before.\n"),
        (
            "custom_components/bticino_c3x2/b.py",
            "# The key is used to sign requests.\n",
        ),
        (
            "docs/c.md",
            "Die Werte gelten seit dem Neustart. Prüfe vorher die Freigaben.\n",
        ),
        ("tests/d.py", 'ID = "123456789abc"\nUNIT = "000000000001"\n'),
        ("tests/e.py", 'T = "t' + "t" * 42 + '"\nW = {"key": "Passwords"}\n'),
        ("tests/f.py", 'E = "weather.home"\nL = {"latitude": 52.5}\n'),
        ("native_agent/src/g.c", "char b[] = {" + "0x1f, " * 20 + "};\n"),
        ("panel/h.S", "    .word 0x1\n" * 5),
        (
            "tests/i.py",
            'path = os.environ["PATH"]\nmonkeypatch.setattr(x.asyncssh, "connect", f)\n',
        ),
        ("docs/j.md", "Measured values appear in the diagnostics.\n"),
    ],
)
def test_near_misses_of_the_history_and_data_rules_are_allowed(repo, name, content):
    assert plant(repo, name, content) == []


def test_only_versioned_release_notes_allow_history(repo):
    text = "Previ" + "ously the display closed.\n"
    name = ".github/release-notes/v0.9.1.md"
    assert plant(repo, name, text) == []
    failures = plant(repo, name, text + "Run it from the lab " + "checkout.\n")
    assert any("lab-reference" in failure for failure in failures)
    for path in ("docs/example.md", ".github/release-notes/example.md"):
        assert any("history-note" in f and path in f for f in plant(repo, path, text))

"""Public release contracts using only synthetic archives and tracked inputs."""

import json
from zipfile import ZipFile, ZipInfo

import pytest

from scripts import check_release as release


def test_native_locks_match_sources():
    outputs = release.check_inputs(release.ROOT, release.tracked())
    assert len(outputs) == 7
    assert all(len(bytes.fromhex(value)) == 32 for value in outputs.values())


def test_panel_build_depends_on_shared_version(tmp_path):
    version = tmp_path / "native_agent/VERSION"
    version.parent.mkdir()
    version.write_text("1.0.0")
    names = ["native_agent/VERSION"]
    before = release.inputs(tmp_path, names, "panel")
    version.write_text("1.0.1")
    assert release.inputs(tmp_path, names, "panel") != before


def test_inputs_are_bound_to_contents_and_names(tmp_path):
    p = tmp_path / "panel"
    p.mkdir()
    f = p / "example.c"
    f.write_bytes(b"a")
    names = ["panel/example.c"]
    before = release.inputs(tmp_path, names, "panel")
    f.write_bytes(b"b")
    assert release.inputs(tmp_path, names, "panel") != before
    f.write_bytes(b"a")
    f.rename(p / "another.c")
    assert release.inputs(tmp_path, ["panel/another.c"], "panel") != before


@pytest.mark.parametrize(
    "bad", ["missing", "additional", "duplicate", "changed", "mode", "link", None]
)
def test_archive_is_exact(tmp_path, bad):
    path = tmp_path / "check.zip"
    content = {"LICENSE": b"text", "c3x2-panel": b"panel"}
    files = {name: release.digest(data) for name, data in content.items()}
    if bad == "missing":
        content.pop("LICENSE")
    if bad == "additional":
        content["extra"] = b""
    if bad == "changed":
        content["c3x2-panel"] = b"different"
    with ZipFile(path, "w") as archive:
        for name, data in content.items():
            entry = ZipInfo(name)
            entry.external_attr = (0o100755 if name == "c3x2-panel" else 0o100644) << 16
            if bad == "mode":
                entry.external_attr = 0o100777 << 16
            if bad == "link":
                entry.external_attr = 0o120777 << 16
            archive.writestr(entry, data)
        if bad == "duplicate":
            with pytest.warns(UserWarning):
                archive.writestr("LICENSE", b"text")
    if bad:
        with pytest.raises(ValueError):
            release.verify_zip(path, files)
    else:
        release.verify_zip(path, files)


def test_release_notices_and_privacy_choices():
    root = release.ROOT
    for name in release.DOCS:
        assert (root / name).is_file()
    notices = (root / "THIRD_PARTY_NOTICES").read_text()
    for item in (
        "glibc",
        "GStreamer",
        "GLib",
        "LGPL 2.1",
        "bticino_c3x2-sources.tar.gz",
        "SHA256SUMS",
    ):
        assert item in notices
    assert any(
        line.startswith("Copyright") and "BTicino C300X contributors" in line
        for line in (root / "NOTICE").read_text().splitlines()
    )
    privacy = " ".join((root / "PRIVACY.md").read_text().split())
    for item in (
        "TLS 1.3",
        "with the panel closed",
        "Cloud",
        "without signing in",
        "door release",
        "visitor",
    ):
        assert item.lower() in privacy.lower()
    for language in ("en", "de"):
        data = json.loads(
            (root / release.COMPONENT / "translations" / f"{language}.json").read_text()
        )
        setup = data["config"]["step"]["features"]
        panel = data["options"]["step"]["smart_home"]
        for key in ("smart_home_wall_edit", "smart_home_assist"):
            assert setup["data_description"][key]
        assert (
            setup["data_description"]["smart_home_assist"]
            == panel["sections"]["display"]["data_description"]["smart_home_assist"]
        )
        assert "cloud" in setup["data_description"]["smart_home_assist"].lower()
    for file in [root / "PRIVACY.md", *(root / ".github/release-notes").glob("*.md")]:
        assert "Dashboard setup" not in file.read_text()

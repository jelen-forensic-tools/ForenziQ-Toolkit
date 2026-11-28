"""Safe local paths for names that come from phones and backups (core/pathsafe.py)."""
import io
import os
import tarfile

import pytest

from core.pathsafe import (safe_component, safe_extract_tar, safe_join, safe_relpath,
                           unique_path)


@pytest.mark.parametrize("name, expected", [
    ("IMG_0001.jpg", "IMG_0001.jpg"),
    ("a:b?.txt", "a_b_.txt"),
    ("con", "_con"),
    ("NUL.tar.gz", "_NUL.tar.gz"),
    ("COM1", "_COM1"),
    ("console.log", "console.log"),
    ("..", "_"),
    ("", "_"),
    ("name. ", "name"),
    ("a/b\\c", "a_b_c"),
    ("tab\there", "tab_here"),
    ("žluťoučký kůň.png", "žluťoučký kůň.png"),
])
def test_safe_component(name, expected):
    assert safe_component(name) == expected


@pytest.mark.parametrize("path, expected", [
    ("DCIM/Camera/a.jpg", "DCIM/Camera/a.jpg"),
    ("/abs/path.txt", "abs/path.txt"),
    ("../../etc/passwd", "etc/passwd"),
    ("a/./b/../c", "a/b/c"),
    ("win\\style\\path", "win/style/path"),
    ("data/aux/x", "data/_aux/x"),
    ("..", ""),
])
def test_safe_relpath(path, expected):
    assert safe_relpath(path) == expected


def test_safe_join_stays_inside(tmp_path):
    base = str(tmp_path)
    for evil in ("../../x", "/etc/passwd", "..\\..\\x", "a/../../../x"):
        p = os.path.abspath(safe_join(base, evil))
        assert os.path.commonpath([p, base]) == base
    assert safe_join(base, "..") == base


def test_unique_path(tmp_path):
    p = tmp_path / "a.txt"
    assert unique_path(str(p)) == str(p)
    p.write_text("1")
    assert unique_path(str(p)) == str(tmp_path / "a_1.txt")
    (tmp_path / "a_1.txt").write_text("2")
    assert unique_path(str(p)) == str(tmp_path / "a_2.txt")


def _tar(members) -> tarfile.TarFile:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, kind, payload in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = len(payload)
                t.addfile(info, io.BytesIO(payload))
            elif kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, payload
                t.addfile(info)
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                t.addfile(info)
    buf.seek(0)
    return tarfile.open(fileobj=buf)


def test_safe_extract_tar_blocks_traversal(tmp_path):
    dest = tmp_path / "out"
    dest.mkdir()
    tar = _tar([
        ("apps/com.example/db/app.db", "file", b"SQLite"),
        ("../escape.txt", "file", b"evil"),
        ("/abs.txt", "file", b"abs"),
        ("apps/com.example/f/a:b?.txt", "file", b"win"),
        ("apps/com.example/f/con.txt", "file", b"reserved"),
        ("apps/link", "symlink", "../../../outside"),
        ("apps/dir", "dir", b""),
    ])
    done = safe_extract_tar(tar, str(dest))
    assert sorted(done) == ["abs.txt", "apps/com.example/db/app.db", "apps/com.example/f/_con.txt",
                            "apps/com.example/f/a_b_.txt", "escape.txt"]
    assert (dest / "escape.txt").read_bytes() == b"evil"          # kept, but inside dest
    assert not (tmp_path / "escape.txt").exists()
    assert not (dest / "apps" / "link").exists()                  # link out of dest rejected
    assert (dest / "apps" / "com.example" / "db" / "app.db").read_bytes() == b"SQLite"


def test_safe_extract_tar_stops(tmp_path):
    tar = _tar([(f"f{i}.txt", "file", b"x") for i in range(5)])
    calls = []
    done = safe_extract_tar(tar, str(tmp_path), stopped=lambda: len(calls.append(1) or calls) > 2)
    assert done == ["f0.txt", "f1.txt"]


def test_smartswitch_local_parts():
    from core.smartswitch import local_parts
    assert local_parts("/storage/emulated/0/DCIM/a:b.jpg") == ["storage", "emulated", "0", "DCIM", "a_b.jpg"]
    assert local_parts("/data/../../x") == ["data", "x"]
    assert local_parts("sdcard/aux/back\\slash") == ["sdcard", "_aux", "back_slash"]
    assert local_parts("/") == []


def test_keyword_list_names(isolated_home):
    from core import case_tags
    assert case_tags._safe_name("CON") == "_CON"
    assert case_tags._safe_name("drugs: street names?") == "drugs_ street names_"
    assert case_tags._safe_name("  ") == "list"
    assert case_tags._safe_name("x" * 200) == "x" * 80


def test_safe_join_keeps_device_backslashes(tmp_path):
    """On a phone a backslash is part of the file name, not a folder separator."""
    p = safe_join(str(tmp_path), "trash", "a\\b.jpg")
    assert os.path.dirname(p) == str(tmp_path / "trash")
    assert os.path.basename(p) == "a_b.jpg"


def test_safe_extract_tar_no_silent_overwrite(tmp_path):
    tar = _tar([
        ("db/Cache.db", "file", b"upper"),
        ("db/cache.db", "file", b"lower"),            # same file on Windows
        ("db/a:b.db", "file", b"colon"),
        ("db/a_b.db", "file", b"underscore"),          # same name after sanitizing
    ])
    done = safe_extract_tar(tar, str(tmp_path))
    assert len(done) == len(set(n.lower() for n in done)) == 4
    contents = sorted((tmp_path / n).read_bytes() for n in done)
    assert contents == sorted([b"upper", b"lower", b"colon", b"underscore"])


def test_safe_extract_tar_hard_link_to_renamed_target(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        info = tarfile.TarInfo("data/x:y.db")
        info.size = 3
        t.addfile(info, io.BytesIO(b"abc"))
        link = tarfile.TarInfo("data/copy.db")
        link.type, link.linkname = tarfile.LNKTYPE, "data/x:y.db"
        t.addfile(link)
    buf.seek(0)
    done = safe_extract_tar(tarfile.open(fileobj=buf), str(tmp_path))
    assert sorted(done) == ["data/copy.db", "data/x_y.db"]
    assert (tmp_path / "data" / "copy.db").read_bytes() == b"abc"


def test_keyword_list_names_stay_compatible(isolated_home):
    """Names saved by older versions ('?' -> '_.txt') must still open."""
    from core import case_tags
    assert case_tags._safe_name("?") == "_"
    assert case_tags._safe_name("_") == "_"
    assert case_tags._safe_name("list") == "list"

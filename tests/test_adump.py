"""Android dump readers (core/adump) on synthetic images.

ext4 images come from tests/mkext4.py, F2FS images from tests/mkf2fs.py.
Every file is compared byte for byte with what was written.
"""
import hashlib
import os
import random
import struct
import uuid

import pytest

import mkext4
import mkf2fs
from core.adump.abx import parse_xml
from core.adump.ext4 import Ext4
from core.adump.f2fs import F2FS
from core.adump.image import (RawImage, SparseImage, SubReader, list_partitions,
                              open_image, pick_userdata)

RND = random.Random(1)


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _read_all(fs) -> dict[str, bytes]:
    return {full.lstrip("/"): fs.read_file(ino)
            for full, _e, ino in fs.walk("") if ino.is_file}


# ── ext4 ─────────────────────────────────────────────────────────────────────

def _ext4_files(bs):
    files = {
        "system/packages.xml": b"<packages><package name='a'/></packages>",
        "system/users/0.xml": b"<user id='0'/>",
        "data/com.example/databases/app.db": RND.randbytes(9000),
        "data/com.example/files/fragmented.bin": RND.randbytes(bs * 7 + 123),
        "data/com.example/files/legacy.bin": RND.randbytes(bs * 300 + 5),     # double indirect at 1 KiB
        "data/com.example/files/sparse.bin": RND.randbytes(bs * 2) + bytes(bs * 5) + RND.randbytes(77),
        "data/com.example/files/prealloc.bin": RND.randbytes(bs * 3),
        "data/com.example/files/empty.txt": b"",
        "data/secret/enc.bin": RND.randbytes(5000),
        "media/0/DCIM/Camera/IMG_0001.jpg": RND.randbytes(300_000),
        "media/0/Pictures/žluťoučký kůň.png": b"\x89PNG" + RND.randbytes(1000),
    }
    for i in range(150):              # several directory blocks
        files[f"media/0/Pictures/many/file_with_a_rather_long_name_{i:04d}.png"] = f"p{i}".encode()
    layouts = {
        "system/packages.xml": mkext4.INLINE,
        "data/com.example/files/fragmented.bin": mkext4.FRAGMENTED,
        "data/com.example/files/legacy.bin": mkext4.BLOCKMAP,
        "data/com.example/files/sparse.bin": mkext4.SPARSE,
        "data/com.example/files/prealloc.bin": mkext4.UNINIT,
    }
    return files, layouts


@pytest.fixture(scope="module", params=[4096, 1024], ids=["4k", "1k"])
def ext4_image(request, tmp_path_factory):
    bs = request.param
    files, layouts = _ext4_files(bs)
    path = str(tmp_path_factory.mktemp(f"ext4_{bs}") / "userdata.img")
    expected = mkext4.build(files, path, block_size=bs, layouts=layouts,
                            encrypted={"data/secret/enc.bin", "data/secret"},
                            inline_dirs={"system/users"}, encrypt_feature=True)
    return path, expected


def test_ext4_reads_every_file_exactly(ext4_image):
    path, expected = ext4_image
    img = RawImage(path)
    try:
        got = _read_all(Ext4(img))
    finally:
        img.close()
    assert set(got) == set(expected)
    bad = [k for k in expected if _sha(got[k]) != _sha(expected[k])]
    assert not bad, bad
    assert got["data/com.example/files/prealloc.bin"] == bytes(len(expected["data/com.example/files/prealloc.bin"]))


def test_ext4_metadata_and_lookup(ext4_image):
    path, _ = ext4_image
    img = RawImage(path)
    try:
        fs = Ext4(img)
        info = fs.info()
        assert info["volume_name"] == "userdata" and info["last_mounted_dir"] == "/data"
        assert info["fbe_feature"] is True
        assert fs.lookup("data/secret/enc.bin").encrypted
        assert fs.lookup("data/secret").encrypted
        assert not fs.lookup("data/com.example").encrypted
        assert fs.lookup("SYSTEM/Packages.xml") is not None          # case-insensitive fallback
        assert fs.lookup("system/missing.xml") is None
        ino = fs.lookup("media/0/DCIM/Camera/IMG_0001.jpg")
        assert ino.mtime == mkext4.MTIME and ino.crtime == mkext4.CRTIME
        names = {e.name for e in fs.listdir(fs.lookup("system/users"))}  # inline directory
        assert "0.xml" in names
    finally:
        img.close()


def test_ext4_single_partition_detected(ext4_image):
    path, _ = ext4_image
    img = RawImage(path)
    try:
        layout, parts = list_partitions(img)
    finally:
        img.close()
    assert layout == "single" and parts[0].fs == "ext4"
    assert parts[0].info["volume"] == "userdata"


# ── F2FS ─────────────────────────────────────────────────────────────────────

F2FS_VARIANTS = {
    "basic_extra":   dict(extra_attr=True),
    "no_extra_attr": dict(extra_attr=False),
    "nat2_journal":  dict(nat_second_copy=True, journal_nids=(3, 5, 40, 120)),
    "compact_cp2":   dict(compact=True, journal_nids=(3, 7), cp2_newer=True),
    "large_bitmap":  dict(large_nat_bitmap=True, nat_second_copy=True),
    "cp_payload":    dict(cp_payload=2, nat_second_copy=True),
}


@pytest.fixture(scope="module")
def f2fs_source(tmp_path_factory):
    rnd = random.Random(2)
    files = {
        "system/packages.xml": b"<packages/>",                         # inline data
        "data/com.example/databases/app.db": rnd.randbytes(9000),      # addresses in the inode
        "media/0/DCIM/Camera/IMG_0001.jpg": rnd.randbytes(5_000_000),  # > 923 blocks: direct nodes
        "media/0/Movies/big.mp4": rnd.randbytes(13_000_000),           # > 2959 blocks: indirect node
        "media/0/hole.bin": rnd.randbytes(8192) + bytes(4096 * 5) + rnd.randbytes(100),
        "media/0/empty.txt": b"",
        "data/secret/enc.bin": rnd.randbytes(5000),
    }
    for i in range(300):                                               # several dentry blocks
        files[f"media/0/Pictures/many/file_with_a_rather_long_name_{i:04d}.png"] = f"p{i}".encode()
    root = tmp_path_factory.mktemp("f2src")
    mkext4.write_tree(files, str(root))
    return str(root), files


@pytest.mark.parametrize("variant", list(F2FS_VARIANTS))
def test_f2fs_reads_every_file_exactly(f2fs_source, tmp_path, variant):
    src, files = f2fs_source
    path = str(tmp_path / f"{variant}.img")
    mkf2fs.build(src, path, hole_files={"media/0/hole.bin"}, encrypted={"data/secret/enc.bin"},
                 total_blocks=10240, **F2FS_VARIANTS[variant])
    img = RawImage(path)
    try:
        layout, parts = list_partitions(img)
        fs = F2FS(img)
        got = _read_all(fs)
        assert layout == "single" and parts[0].fs == "f2fs"
        assert fs.info()["volume_name"] == "userdata"
        assert fs.lookup("data/secret/enc.bin").encrypted
        assert not fs.lookup("data").encrypted
        assert fs.lookup("SYSTEM/Packages.xml") is not None
    finally:
        img.close()
    assert set(got) == set(files)
    bad = [k for k in files if _sha(got[k]) != _sha(files[k])]
    assert not bad, bad


# ── containers: GPT, sparse, superblock scan ─────────────────────────────────

def _gpt_disk(path, partitions, ss=512):
    """partitions: [(name, bytes)] → raw disk image with a GPT, 1 MiB aligned."""
    entries = bytearray(128 * 128)
    lba = 2048
    layout = []
    for i, (name, data) in enumerate(partitions):
        n = (len(data) + ss - 1) // ss
        struct.pack_into("<16s16sQQQ", entries, i * 128,
                         uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le,
                         uuid.uuid4().bytes_le, lba, lba + n - 1, 0)
        nm = name.encode("utf-16le")
        entries[i * 128 + 56:i * 128 + 56 + len(nm)] = nm
        layout.append((lba, data))
        lba += (n + 2047) // 2048 * 2048
    hdr = bytearray(92)
    hdr[:8] = b"EFI PART"
    struct.pack_into("<QII", hdr, 0x48, 2, 128, 128)
    with open(path, "wb") as f:
        f.truncate(lba * ss)
        mbr = bytearray(512)
        mbr[446 + 4] = 0xEE
        mbr[510:512] = b"\x55\xaa"
        f.write(mbr)
        f.seek(ss)
        f.write(hdr)
        f.seek(2 * ss)
        f.write(entries)
        for start, data in layout:
            f.seek(start * ss)
            f.write(data)


def _to_sparse(raw: bytes, path: str, bs=4096):
    """Android sparse image: RAW chunks for data, FILL for 0xAA blocks, DONT_CARE for zeros."""
    assert len(raw) % bs == 0
    blocks = [raw[i:i + bs] for i in range(0, len(raw), bs)]

    def kind(b):
        if not b.strip(b"\x00"):
            return "zero"
        if b == b"\xAA" * bs:
            return "fill"
        return "raw"

    chunks = []
    for b in blocks:
        k = kind(b)
        if chunks and chunks[-1][0] == k:
            chunks[-1][1].append(b)
        else:
            chunks.append((k, [b]))
    out = bytearray(struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, 28, 12, bs, len(blocks), len(chunks), 0))
    for k, bl in chunks:
        if k == "raw":
            body = b"".join(bl)
            out += struct.pack("<HHII", 0xCAC1, 0, len(bl), 12 + len(body)) + body
        elif k == "fill":
            out += struct.pack("<HHII", 0xCAC2, 0, len(bl), 16) + b"\xAA" * 4
        else:
            out += struct.pack("<HHII", 0xCAC3, 0, len(bl), 12)
    with open(path, "wb") as f:
        f.write(out)


@pytest.fixture(scope="module")
def small_ext4(tmp_path_factory):
    d = tmp_path_factory.mktemp("small")
    files = {"system/packages.xml": b"<packages/>",
             "media/0/a.bin": RND.randbytes(20000),
             "media/0/frag.bin": RND.randbytes(4096 * 5)}
    path = str(d / "userdata.img")
    expected = mkext4.build(files, path, layouts={"media/0/frag.bin": mkext4.FRAGMENTED})
    with open(path, "rb") as f:
        return f.read(), expected


def test_gpt_disk_finds_userdata(small_ext4, tmp_path):
    raw, expected = small_ext4
    disk = str(tmp_path / "disk.img")
    _gpt_disk(disk, [("boot_a", b"\x01" * 65536), ("userdata", raw)])
    img = open_image(disk)
    try:
        layout, parts = list_partitions(img)
        assert layout == "gpt" and [p.name for p in parts] == ["boot_a", "userdata"]
        ud = pick_userdata(parts)
        assert ud.name == "userdata" and ud.fs == "ext4"
        got = _read_all(Ext4(SubReader(img, ud.offset, ud.size)))
    finally:
        img.close()
    assert got == expected


def test_sparse_image_expands_exactly(small_ext4, tmp_path):
    raw, expected = small_ext4
    path = str(tmp_path / "userdata.simg")
    _to_sparse(raw, path)
    img = open_image(path)
    try:
        assert isinstance(img, SparseImage) and img.size == len(raw)
        for off, n in ((0, 4096), (1024, 1024), (4000, 10000), (len(raw) - 100, 500)):
            assert img.read(off, n) == raw[off:off + n]
        assert _read_all(Ext4(img)) == expected
    finally:
        img.close()


def test_superblock_scan_without_partition_table(small_ext4, tmp_path):
    raw, expected = small_ext4
    path = str(tmp_path / "noise.img")
    with open(path, "wb") as f:
        f.write(b"\x01" * (1 << 20))
        f.write(raw)
    img = RawImage(path)
    try:
        layout, parts = list_partitions(img)
        assert layout == "scan" and parts[0].offset == 1 << 20 and parts[0].fs == "ext4"
        assert _read_all(Ext4(SubReader(img, parts[0].offset, parts[0].size))) == expected
    finally:
        img.close()


# ── Android Binary XML ───────────────────────────────────────────────────────

class _AbxWriter:
    def __init__(self):
        self.b = bytearray(b"ABX\x00")
        self.pool: list[str] = []

    def _str(self, s):
        e = s.encode()
        self.b += struct.pack(">H", len(e)) + e

    def _interned(self, s):
        if s in self.pool:
            self.b += struct.pack(">H", self.pool.index(s))
        else:
            self.pool.append(s)
            self.b += b"\xff\xff"
            self._str(s)

    def tok(self, cmd, typ):
        self.b.append(cmd | (typ << 4))

    def start(self, name):
        self.tok(2, 3)
        self._interned(name)

    def end(self, name):
        self.tok(3, 3)
        self._interned(name)

    def attr(self, name, typ, payload=b""):
        self.tok(15, typ)
        self._interned(name)
        self.b += payload


def test_abx_and_plain_xml():
    w = _AbxWriter()
    w.tok(0, 1)                                                      # START_DOCUMENT
    w.start("packages")
    for name, ver, ts in (("com.whatsapp", 241, 1_700_000_000_123), ("org.telegram", 52, 1_600_000_000_000)):
        w.start("package")
        w.attr("name", 3)
        w._interned(name)
        w.attr("version", 6, struct.pack(">i", ver))
        w.attr("ft", 9, struct.pack(">Q", ts))
        w.attr("system", 13)
        w.end("package")
    w.tok(4, 2)                                                      # TEXT
    w._str("tail text")
    w.end("packages")
    w.tok(1, 1)                                                      # END_DOCUMENT
    root = parse_xml(bytes(w.b))
    pk = root.findall("package")
    assert root.tag == "packages" and len(pk) == 2
    assert pk[0].attrib == {"name": "com.whatsapp", "version": "241",
                            "ft": format(1_700_000_000_123, "x"), "system": "false"}
    assert pk[1].get("name") == "org.telegram"
    assert pk[1].tail == "tail text"
    assert parse_xml(b"<packages><package name='x'/></packages>")[0].get("name") == "x"

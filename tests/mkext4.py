"""Synthetic ext4 image writer for testing core/adump/ext4.py.

build(files, out_img, ...) packs {relative_path: bytes} into an ext4 image.
Per-file layouts exercise the reader's code paths: contiguous extents,
fragmented files (depth-1 extent tree), legacy block maps (single and double
indirect), sparse files with holes, uninitialized extents, inline data,
inline directories, multi-block directories and the encryption flag.

Not a general mkfs: no journal, no checksums, all inodes live in group 0.
"""
from __future__ import annotations

import os
import stat
import struct

FL_ENCRYPT = 0x800
FL_EXTENTS = 0x80000
FL_INLINE_DATA = 0x10000000
INCOMPAT_FILETYPE = 0x2
INCOMPAT_EXTENTS = 0x40
INCOMPAT_INLINE_DATA = 0x8000
INCOMPAT_ENCRYPT = 0x10000
INODE_SIZE = 256
FIRST_INO = 11
ROOT_INO = 2
MTIME = 1_700_000_000
CRTIME = 1_690_000_000

# layouts
EXTENT, FRAGMENTED, BLOCKMAP, SPARSE, UNINIT, INLINE = (
    "extent", "fragmented", "blockmap", "sparse", "uninit", "inline")


def _extent_header(entries: int, max_entries: int, depth: int) -> bytes:
    return struct.pack("<HHHHI", 0xF30A, entries, max_entries, depth, 0)


class _Image:
    def __init__(self, bs: int, first_free: int):
        self.bs = bs
        self.blocks: dict[int, bytes] = {}
        self.next = first_free

    def alloc(self, data: bytes = b"") -> int:
        b = self.next
        self.next += 1
        if data:
            self.blocks[b] = data.ljust(self.bs, b"\x00")
        return b


def build(files: dict[str, bytes], out: str, *, block_size: int = 4096,
          layouts: dict[str, str] | None = None, encrypted: set[str] = frozenset(),
          inline_dirs: set[str] = frozenset(), volume: str = "userdata",
          encrypt_feature: bool = False) -> dict[str, bytes]:
    """Write the image; return {path: expected content} as the reader should see it."""
    layouts = layouts or {}
    bs = block_size

    # directory tree
    dirs: dict[str, list[str]] = {"": []}
    for path in sorted(files):
        parts = path.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            if d not in dirs:
                dirs[d] = []
                dirs["/".join(parts[:i - 1])].append(parts[i - 1])
        dirs["/".join(parts[:-1])].append(parts[-1])

    inos: dict[str, int] = {"": ROOT_INO}
    nxt = FIRST_INO + 1
    for p in sorted(set(dirs) | set(files)):
        if p:
            inos[p] = nxt
            nxt += 1
    per_block = bs // INODE_SIZE
    ipg = max(64, (nxt + per_block) // per_block * per_block)
    first_data_block = 1 if bs == 1024 else 0
    bpg = bs * 8
    # metadata of group 0: [boot+sb] gdt(reserve 4 blocks) block-bitmap inode-bitmap inode-table
    sb_block = first_data_block
    gdt_block = sb_block + 1
    gdt_blocks = 4
    bbitmap = gdt_block + gdt_blocks
    ibitmap = bbitmap + 1
    itable = ibitmap + 1
    img = _Image(bs, itable + ipg * INODE_SIZE // bs)
    inode_raw: dict[int, bytes] = {}
    expected: dict[str, bytes] = {}

    def inode(ino, mode, size, flags, iblock, links=1):
        raw = bytearray(INODE_SIZE)
        struct.pack_into("<HHIIIII", raw, 0, mode, 1000, size & 0xFFFFFFFF,
                         MTIME - 20, MTIME - 10, MTIME, 0)
        struct.pack_into("<HHI", raw, 0x18, 1000, links, 0)
        struct.pack_into("<I", raw, 0x20, flags)
        raw[0x28:0x28 + len(iblock)] = iblock
        struct.pack_into("<I", raw, 0x6C, size >> 32)
        struct.pack_into("<H", raw, 0x80, 32)
        struct.pack_into("<I", raw, 0x90, CRTIME)
        inode_raw[ino] = bytes(raw)

    def extents_iblock(runs, uninit=False):
        """runs: [(logical, physical, count)] → 60-byte i_block (depth 0 or 1)."""
        def leaf(r):
            lb, pb, n = r
            return struct.pack("<IHHI", lb, n + (32768 if uninit else 0), pb >> 32, pb & 0xFFFFFFFF)
        if len(runs) <= 4:
            return _extent_header(len(runs), 4, 0) + b"".join(map(leaf, runs))
        per_leaf = (bs - 12) // 12
        idx = []
        for i in range(0, len(runs), per_leaf):
            chunk = runs[i:i + per_leaf]
            blk = _extent_header(len(chunk), per_leaf, 0) + b"".join(map(leaf, chunk))
            idx.append((chunk[0][0], img.alloc(blk)))
        assert len(idx) <= 4, "file too fragmented for a depth-1 tree"
        return _extent_header(len(idx), 4, 1) + b"".join(
            struct.pack("<IIHH", lb, pb & 0xFFFFFFFF, pb >> 32, 0) for lb, pb in idx)

    def blockmap_iblock(phys):
        """phys: list of physical blocks per logical block (0 = hole)."""
        per = bs // 4
        ptrs = list(phys[:12]) + [0] * max(0, 12 - len(phys))
        rest = phys[12:]

        def table(entries):
            return img.alloc(struct.pack(f"<{len(entries)}I", *entries))

        single = rest[:per]
        rest = rest[per:]
        ptrs.append(table(single) if single else 0)
        if rest:
            assert len(rest) <= per * per, "file too large for this builder"
            children = [table(rest[i:i + per]) for i in range(0, len(rest), per)]
            ptrs.append(table(children))
        else:
            ptrs.append(0)
        ptrs.append(0)
        return struct.pack("<15I", *ptrs)

    def write_data(data, layout):
        n = (len(data) + bs - 1) // bs
        chunks = [data[i * bs:(i + 1) * bs] for i in range(n)]
        if layout == FRAGMENTED:
            phys = []
            for c in chunks:
                phys.append(img.alloc(c))
                img.alloc(b"\xAA" * bs)                 # foreign block between fragments
            return [(i, p, 1) for i, p in enumerate(phys)], phys
        if layout == SPARSE:
            runs, phys = [], []
            for i, c in enumerate(chunks):
                if not c.strip(b"\x00"):
                    phys.append(0)
                    continue
                p = img.alloc(c)
                phys.append(p)
                if runs and runs[-1][0] + runs[-1][2] == i and runs[-1][1] + runs[-1][2] == p:
                    runs[-1] = (runs[-1][0], runs[-1][1], runs[-1][2] + 1)
                else:
                    runs.append((i, p, 1))
            return runs, phys
        start = img.next
        phys = [img.alloc(c) for c in chunks]
        return ([(0, start, n)] if n else []), phys

    def dirents(entries, size):
        out = bytearray()
        for k, (name, ino, ft) in enumerate(entries):
            nb = name.encode()
            rec = (8 + len(nb) + 3) // 4 * 4
            if k == len(entries) - 1:
                rec = size - len(out)
            out += struct.pack("<IHBB", ino, rec, len(nb), ft) + nb
            out += bytes(rec - 8 - len(nb))
        return bytes(out)

    # files
    for path, data in files.items():
        layout = layouts.get(path, EXTENT)
        flags = FL_ENCRYPT if path in encrypted else 0
        mode = stat.S_IFREG | 0o660
        if layout == INLINE:
            assert len(data) <= 60
            inode(inos[path], mode, len(data), flags | FL_INLINE_DATA, data)
        elif layout == BLOCKMAP:
            _runs, phys = write_data(data, SPARSE)          # zero blocks become holes
            inode(inos[path], mode, len(data), flags, blockmap_iblock(phys))
        else:
            runs, _phys = write_data(data, layout)
            inode(inos[path], mode, len(data), flags | FL_EXTENTS,
                  extents_iblock(runs, uninit=(layout == UNINIT)))
            if layout == UNINIT:
                data = bytes(len(data))
        expected[path] = data

    # directories (children first so the tree is complete)
    for d in sorted(dirs, key=lambda p: -p.count("/") if p else 1):
        ino = inos[d]
        parent = inos["/".join(d.split("/")[:-1])] if d else ROOT_INO
        kids = [(name, inos[f"{d}/{name}" if d else name],
                 2 if (f"{d}/{name}" if d else name) in dirs else 1) for name in dirs[d]]
        flags = FL_ENCRYPT if d in encrypted else 0
        mode = stat.S_IFDIR | 0o771
        links = 2 + sum(1 for _, _, ft in kids if ft == 2)
        if d in inline_dirs:
            body = struct.pack("<I", parent) + dirents(kids, 56)
            inode(ino, mode, 60, flags | FL_INLINE_DATA, body, links)
            continue
        entries = [(".", ino, 2), ("..", parent, 2)] + kids
        blocks, cur = [], []
        used = 0
        for e in entries:
            need = (8 + len(e[0].encode()) + 3) // 4 * 4
            if used + need > bs:
                blocks.append(cur)
                cur, used = [], 0
            cur.append(e)
            used += need
        blocks.append(cur)
        data = b"".join(dirents(b, bs) for b in blocks)
        runs, _ = write_data(data, EXTENT)
        inode(ino, mode, len(data), flags | FL_EXTENTS, extents_iblock(runs), links)

    # layout and superblock
    total = max(img.next + 16, 64)
    groups = (total - first_data_block + bpg - 1) // bpg
    assert groups * 32 <= gdt_blocks * bs
    sb = bytearray(1024)
    incompat = INCOMPAT_FILETYPE | INCOMPAT_EXTENTS | INCOMPAT_INLINE_DATA
    if encrypt_feature:
        incompat |= INCOMPAT_ENCRYPT
    struct.pack_into("<IIIIIIIIIIIIIHHH", sb, 0, ipg * groups, total, 0, 0, 0,
                     first_data_block, {1024: 0, 2048: 1, 4096: 2}[bs], 0, bpg, bpg, ipg,
                     MTIME + 100, MTIME + 200, 3, 20, 0xEF53)
    struct.pack_into("<I", sb, 0x4C, 1)                                # rev 1
    struct.pack_into("<IH", sb, 0x54, FIRST_INO, INODE_SIZE)
    struct.pack_into("<III", sb, 0x5C, 0, incompat, 0)
    sb[0x68:0x78] = bytes(range(16))
    vb = volume.encode()[:16]
    sb[0x78:0x78 + len(vb)] = vb
    sb[0x88:0x88 + 5] = b"/data"
    struct.pack_into("<I", sb, 0x108, CRTIME)

    gdt = bytearray(gdt_blocks * bs)
    struct.pack_into("<III", gdt, 0, bbitmap, ibitmap, itable)

    with open(out, "wb") as f:
        f.truncate(total * bs)
        f.seek(1024)
        f.write(sb)
        f.seek(gdt_block * bs)
        f.write(gdt)
        for ino, raw in inode_raw.items():
            f.seek(itable * bs + (ino - 1) * INODE_SIZE)
            f.write(raw)
        for b, data in img.blocks.items():
            f.seek(b * bs)
            f.write(data)
    return expected


def write_tree(files: dict[str, bytes], root: str):
    for rel, data in files.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)

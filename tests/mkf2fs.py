"""Synthetic F2FS image writer for testing core/adump/f2fs.py (layout per include/linux/f2fs_fs.h).

build(src_dir, out_img, **opts) packs a directory tree into an F2FS image.
Options exercise reader paths: extra_attr/flexible xattr, NAT second copy, NAT journal,
compact summaries, large NAT bitmap, newer second CP pack, holes, encrypted flag.
"""
import os, struct, stat, time

BLK = 4096
LOG_BPS = 9
BPS = 1 << LOG_BPS
MAGIC = 0xF2F52010
DEF_ADDRS = 923
ADDRS_PB = 1018
NIDS_PB = 1018
I_ADDR = 0x168


class Img:
    def __init__(self, nblocks):
        self.b = bytearray(nblocks * BLK)

    def put(self, addr, data, off=0):
        assert len(data) + off <= BLK
        self.b[addr * BLK + off: addr * BLK + off + len(data)] = data


def build(src, out, *, extra_attr=True, nat_second_copy=False, journal_nids=(), compact=False,
          large_nat_bitmap=False, cp_payload=0, cp2_newer=False, hole_files=(), encrypted=(),
          total_blocks=40960, volume="userdata"):
    img = Img(total_blocks)
    seg0 = 512
    cp_blk = seg0                    # 2 segments
    sit_blk = cp_blk + 2 * BPS       # 2 segments
    nat_blk = sit_blk + 2 * BPS      # 2 segments (copy A + copy B)
    ssa_blk = nat_blk + 2 * BPS      # 1 segment
    main_blk = ssa_blk + BPS
    nxt = [main_blk]

    def alloc():
        a = nxt[0]
        nxt[0] += 1
        assert a < total_blocks, "image too small"
        return a

    features = (0x0008 | 0x0040 | 0x0100) if extra_attr else 0
    nat = {}                         # nid -> block addr
    nid_ctr = [4]
    cp_ver = 7

    def node_block(payload: bytes, nid: int, ino: int, ofs: int):
        blk = bytearray(BLK)
        blk[:len(payload)] = payload
        struct.pack_into("<IIIQI", blk, BLK - 24, nid, ino, ofs, cp_ver, 0)
        a = alloc()
        img.put(a, bytes(blk))
        nat[nid] = a
        return a

    def new_nid():
        n = nid_ctr[0]
        nid_ctr[0] += 1
        return n

    def layout(inline_flags, extra):
        isize = 36 if extra else 0
        if extra:
            xattr = 50 if inline_flags & (0x01 | 0x04) else 0     # flexible: stored per inode
        else:
            xattr = 50 if inline_flags & (0x01 | 0x04) else 0
        n = DEF_ADDRS - isize // 4 - xattr
        return isize, xattr, n

    def write_inode(nid, mode, size, inline, addrs, nids, name, pino, links, mt, advise=0, inline_payload=b""):
        raw = bytearray(BLK - 24)
        isize, xattr, n = layout(inline, extra_attr)
        if extra_attr:
            inline |= 0x20
        struct.pack_into("<HBB", raw, 0, mode, advise, inline)
        struct.pack_into("<IIIQQ", raw, 4, 1000, 1000, links, size, (size + 511) // 512)
        struct.pack_into("<QQQ", raw, 0x20, mt - 10, mt - 5, mt)
        struct.pack_into("<I", raw, 0x50, 0)
        struct.pack_into("<I", raw, 0x54, pino)
        nb = name.encode()[:255]
        struct.pack_into("<I", raw, 0x58, len(nb))
        raw[0x5C:0x5C + len(nb)] = nb
        if extra_attr:
            struct.pack_into("<HHIIQI", raw, I_ADDR, isize, xattr, 0, 0, mt - 100, 0)
        base = I_ADDR + isize
        if inline_payload:
            start = base + 4
            assert len(inline_payload) <= (n - 1) * 4
            raw[start:start + len(inline_payload)] = inline_payload
        else:
            for i, a in enumerate(addrs[:n]):
                struct.pack_into("<I", raw, base + i * 4, a)
        struct.pack_into("<5I", raw, I_ADDR + DEF_ADDRS * 4, *nids)
        node_block(bytes(raw), nid, nid, 0)
        return n

    def map_blocks(ino_nid, blocks, n_inode):
        """Distribute data block addresses into inode / direct / indirect / dind nodes."""
        inode_addrs = blocks[:n_inode]
        rest = blocks[n_inode:]
        nids = [0] * 5

        def direct(chunk):
            nid = new_nid()
            p = bytearray(ADDRS_PB * 4)
            for i, a in enumerate(chunk):
                struct.pack_into("<I", p, i * 4, a)
            node_block(bytes(p), nid, ino_nid, 1)
            return nid

        def indirect(chunk, level):
            nid = new_nid()
            p = bytearray(NIDS_PB * 4)
            span = ADDRS_PB * NIDS_PB ** (level - 1)
            for i in range(0, len(chunk), span):
                part = chunk[i:i + span]
                child = direct(part) if level == 1 else indirect(part, level - 1)
                struct.pack_into("<I", p, (i // span) * 4, child)
            node_block(bytes(p), nid, ino_nid, 2)
            return nid

        for k in (0, 1):
            if rest:
                nids[k] = direct(rest[:ADDRS_PB]); rest = rest[ADDRS_PB:]
        for k in (2, 3):
            if rest:
                span = ADDRS_PB * NIDS_PB
                nids[k] = indirect(rest[:span], 1); rest = rest[span:]
        if rest:
            nids[4] = indirect(rest, 2)
        return inode_addrs, nids

    def dentry_blocks(entries):
        """entries: list of (name_bytes, ino, ftype) → list of 4 KiB dentry blocks."""
        blocks, cur, slot = [], None, 0
        for name, ino, ft in entries:
            slots = max(1, (len(name) + 7) // 8)
            if cur is None or slot + slots > 214:
                cur = bytearray(BLK); blocks.append(cur); slot = 0
            cur[slot >> 3] |= 0  # placeholder
            for s in range(slots):
                cur[(slot + s) >> 3] |= 1 << ((slot + s) & 7)
            struct.pack_into("<IIHB", cur, 30 + slot * 11, 0, ino, len(name), ft)
            fn = 30 + 214 * 11 + slot * 8
            cur[fn:fn + len(name)] = name
            slot += slots
        return [bytes(b) for b in blocks]

    def inline_dentry(entries, n):
        max_inline = (n - 1) * 4
        nr = max_inline * 8 // ((11 + 8) * 8 + 1)
        bm = (nr + 7) // 8
        reserved = max_inline - ((11 + 8) * nr + bm)
        area = bytearray(max_inline)
        slot = 0
        for name, ino, ft in entries:
            slots = max(1, (len(name) + 7) // 8)
            if slot + slots > nr:
                return None
            for s in range(slots):
                area[(slot + s) >> 3] |= 1 << ((slot + s) & 7)
            struct.pack_into("<IIHB", area, bm + reserved + slot * 11, 0, ino, len(name), ft)
            fn = bm + reserved + nr * 11 + slot * 8
            area[fn:fn + len(name)] = name
            slot += slots
        return bytes(area)

    mt = int(time.time()) - 86400
    ROOT = 3

    def add(path, nid, pino, name):
        st = os.lstat(path)
        rel = os.path.relpath(path, src).replace(os.sep, "/")
        adv = 0x04 if rel in encrypted else 0
        if stat.S_ISDIR(st.st_mode):
            kids = []
            for nm in sorted(os.listdir(path)):
                cn = new_nid()
                kids.append((nm, cn, os.path.join(path, nm)))
            entries = [(b".", nid, 2), (b"..", pino, 2)] + [
                (nm.encode(), cn, 2 if os.path.isdir(p) else 1) for nm, cn, p in kids]
            for nm, cn, p in kids:
                add(p, cn, nid, nm)
            _is, _x, n_inl = layout(0x04, extra_attr)
            area = inline_dentry(entries, n_inl) if len(kids) < 4 else None
            if area is not None:
                write_inode(nid, stat.S_IFDIR | 0o771, BLK, 0x04 | 0x10, [], [0] * 5, name, pino, 2,
                            mt, adv, inline_payload=area)
            else:
                blks = [alloc() for _ in dentry_blocks(entries)]
                for a, data in zip(blks, dentry_blocks(entries)):
                    img.put(a, data)
                _is, _x, n = layout(0, extra_attr)
                ia, nids = map_blocks(nid, blks, n)
                write_inode(nid, stat.S_IFDIR | 0o771, len(blks) * BLK, 0, ia, nids, name, pino, 2, mt, adv)
        else:
            with open(path, "rb") as fh:
                data = fh.read()
            _is, _x, n_inl = layout(0x02, extra_attr)
            if len(data) <= (n_inl - 1) * 4 and len(data) < 3000 and rel not in hole_files:
                write_inode(nid, stat.S_IFREG | 0o660, len(data), 0x02, [], [0] * 5, name, pino, 1,
                            mt, adv, inline_payload=data or b"\x00")
                return
            nblk = (len(data) + BLK - 1) // BLK
            addrs = []
            for i in range(nblk):
                chunk = data[i * BLK:(i + 1) * BLK]
                if rel in hole_files and not chunk.strip(b"\x00"):
                    addrs.append(0)                    # NULL_ADDR → hole
                    continue
                a = alloc()
                img.put(a, chunk)
                addrs.append(a)
            _is, _x, n = layout(0, extra_attr)
            ia, nids = map_blocks(nid, addrs, n)
            write_inode(nid, stat.S_IFREG | 0o660, len(data), 0, ia, nids, name, pino, 1, mt, adv)

    add(src, ROOT, ROOT, "")

    # ── NAT ──
    max_nid = max(nat) + 1
    nat_blocks = (max_nid + 454) // 455
    assert nat_blocks <= BPS
    bitmap_bytes = (2 * BPS) // 8 // 2 if not large_nat_bitmap else 64   # NAT bitmap size
    bitmap = bytearray(bitmap_bytes)
    journal = {n: nat[n] for n in journal_nids if n in nat}
    for bi in range(nat_blocks):
        blk = bytearray(BLK)
        for k in range(455):
            nid = bi * 455 + k
            if nid in nat and nid not in journal:
                struct.pack_into("<BII", blk, k * 9, 0, nid, nat[nid])
        second = nat_second_copy and bi % 2 == 0
        if second:
            bitmap[bi >> 3] |= 0x80 >> (bi & 7)
        addr = nat_blk + (BPS if second else 0) + bi
        img.put(addr, bytes(blk))
        # stale garbage in the other copy must be ignored
        other = nat_blk + (0 if second else BPS) + bi
        junk = bytearray(BLK)
        for k in range(455):
            struct.pack_into("<BII", junk, k * 9, 0, 0, 12345)
        img.put(other, bytes(junk))

    # ── summary block (NAT journal) ──
    sumblk = bytearray(BLK)
    joff = 0 if compact else 7 * 512
    struct.pack_into("<H", sumblk, joff, len(journal))
    for i, (nid, a) in enumerate(journal.items()):
        struct.pack_into("<IBII", sumblk, joff + 2 + i * 13, nid, 0, nid, a)

    # ── checkpoint packs ──
    def cp_pack(start, ver, real):
        cp = bytearray(BLK)
        flags = 0x1 | (0x4 if compact else 0) | (0x400 if large_nat_bitmap else 0)
        total = 5 + cp_payload
        sit_bytes = 64
        struct.pack_into("<QQQ", cp, 0, ver, 0, 0)
        struct.pack_into("<IIII", cp, 0x84, flags, total, 1 + cp_payload, 0)
        struct.pack_into("<II", cp, 0x9C, sit_bytes, len(bitmap))
        if real:
            if large_nat_bitmap:
                cp[0xC4:0xC4 + len(bitmap)] = bitmap
            elif cp_payload:
                cp[0xC0:0xC0 + len(bitmap)] = bitmap
            else:
                cp[0xC0 + sit_bytes:0xC0 + sit_bytes + len(bitmap)] = bitmap
        img.put(start, bytes(cp))
        img.put(start + 1 + cp_payload, bytes(sumblk) if real else bytes(BLK))
        foot = bytearray(BLK)
        struct.pack_into("<Q", foot, 0, ver)
        img.put(start + total - 1, bytes(foot))

    if cp2_newer:
        cp_pack(cp_blk, cp_ver - 1, real=False)
        cp_pack(cp_blk + BPS, cp_ver, real=True)
    else:
        cp_pack(cp_blk, cp_ver, real=True)
        cp_pack(cp_blk + BPS, cp_ver - 2, real=False)
        # torn newer pack would be invalid: footer mismatch
        tb = bytearray(BLK); struct.pack_into("<QQQ", tb, 0, cp_ver + 5, 0, 0)
        struct.pack_into("<II", tb, 0x88, 5, 1)   # total at 0x88
        img.put(cp_blk + BPS, bytes(tb))

    # ── superblock (+ backup) ──
    sb = bytearray(3072)
    struct.pack_into("<IHHIIIIIII", sb, 0, MAGIC, 1, 16, 9, 3, 12, LOG_BPS, 1, 1, 0)
    struct.pack_into("<QIIIIIIII", sb, 0x24, total_blocks, 0, 0, 2, 2, 2, 1, 0, seg0)
    struct.pack_into("<IIIII", sb, 0x4C, cp_blk, sit_blk, nat_blk, ssa_blk, main_blk)
    struct.pack_into("<III", sb, 0x60, ROOT, 1, 2)
    sb[0x6C:0x7C] = bytes(range(16))
    vn = volume.encode("utf-16le")
    sb[0x7C:0x7C + len(vn)] = vn
    struct.pack_into("<I", sb, 0x680, cp_payload)
    kv = b"5.10.177-android12-9"
    sb[0x684:0x684 + len(kv)] = kv
    struct.pack_into("<I", sb, 0x884, features | 0x1)
    img.b[1024:1024 + len(sb)] = sb
    img.b[BLK + 1024:BLK + 1024 + len(sb)] = sb
    with open(out, "wb") as f:
        f.write(img.b)
    return nat

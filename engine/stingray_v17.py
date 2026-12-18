"""stingray_v17.py - Self-contained pure Python stdlib Stingray v17 archive
unpacker, packer, verifier, and MurmurHash utilities for HD2 Scope Charm Studio.
Zero third-party dependencies (works on any Python 3.9+ including Blender's Python).
"""
from collections import Counter
from pathlib import Path
import struct
import zipfile

MAGIC_V17 = 0xf0000011
ROW = struct.Struct("<7Q6I")       # 80 bytes per resource row
TYPE_ROW = struct.Struct("<3Q2I")  # 32 bytes per type summary row

UNIT_TID    = 0xe0a48d0be9a7453f
BONES_TID   = 0x18dead01056b72e9
LUA_TID     = 0xa14e8dfa2cd117e2
MAT_TID     = 0xeac0b497876adedf
TEX_TID     = 0xcd4238c6a0c69e32
PACKAGE_TID = 0xad9c6d9ed1e5e77a


def murmur64(s: str) -> int:
    d = s.encode("utf-8")
    m = 0xc6a4a7935bd1e995
    r = 47
    mask = (1 << 64) - 1
    h = (0 ^ ((len(d) * m) & mask)) & mask
    for i in range(len(d) // 8):
        k = struct.unpack_from("<Q", d, i * 8)[0]
        k = (k * m) & mask
        k ^= (k >> r)
        k = (k * m) & mask
        h ^= k
        h = (h * m) & mask
    rem = len(d) & 7
    if rem:
        off = len(d) - rem
        for idx in range(rem - 1, -1, -1):
            h ^= (d[off + idx] << (idx * 8))
        h = (h * m) & mask
    h ^= (h >> r)
    h = (h * m) & mask
    h ^= (h >> r)
    return h


def murmur32(s: str) -> int:
    return (murmur64(s) >> 32) & 0xffffffff


def _parse_table(main_blob: bytes):
    if len(main_blob) < 72:
        raise ValueError(f"Invalid Stingray v17 archive: header too short ({len(main_blob)}B)")
    magic, n_types, n_files = struct.unpack_from("<3I", main_blob, 0)
    if magic != MAGIC_V17:
        raise ValueError(f"Unsupported archive magic: 0x{magic:08x} (expected 0x{MAGIC_V17:08x})")
    off = 72
    types = []
    for _ in range(n_types):
        types.append(TYPE_ROW.unpack_from(main_blob, off))
        off += TYPE_ROW.size
    rows = []
    for _ in range(n_files):
        rows.append(ROW.unpack_from(main_blob, off))
        off += ROW.size
    return types, rows


def unpack_file_group(fp):
    """Unpack a loose HD2 patch group (main + .stream + .gpu_resources) from disk."""
    fp = Path(fp)
    if not fp.exists():
        raise FileNotFoundError(f"Missing patch main: {fp}")
    main_b = fp.read_bytes()
    stream_p = Path(str(fp) + ".stream")
    gpu_p = Path(str(fp) + ".gpu_resources")
    stream_b = stream_p.read_bytes() if stream_p.exists() else b""
    gpu_b = gpu_p.read_bytes() if gpu_p.exists() else b""

    blocks = (memoryview(main_b), memoryview(stream_b), memoryview(gpu_b))
    types, rows = _parse_table(main_b)
    out = {}
    for r in rows:
        pieces = tuple(
            blob[off:off + size]
            for blob, off, size in zip(blocks, r[2:5], r[7:10])
        )
        if tuple(map(len, pieces)) != r[7:10]:
            raise ValueError(f"Truncated resource in {fp.name}: tid=0x{r[1]:016x} fid=0x{r[0]:016x}")
        out[(r[1], r[0])] = pieces
    return blocks, types, rows, out


def pack_group_full(records: dict, prior_types=(), prior_rows=()):
    """Pack {(type_id, file_id): (main, stream, gpu)} -> (main_bytes, stream_bytes, gpu_bytes)."""
    main = bytearray(72)
    tid_map = {r[1]: r for r in prior_types}
    row_map = {(r[1], r[0]): r for r in prior_rows}
    counts = Counter(k for k, _ in records)
    struct.pack_into("<3I", main, 0, MAGIC_V17, len(counts), len(records))
    for k, count in sorted(counts.items()):
        r = list(tid_map.get(k, (0, k, 0, 16, 16 if k == LUA_TID else 64)))
        r[2] = count
        main += TYPE_ROW.pack(*r)
    start = len(main)
    main += bytes(ROW.size * len(records))
    stream_buf = bytearray()
    gpu_buf = bytearray()
    for i, ((k, h), (body, stream, graphics)) in enumerate(sorted(records.items())):
        body = bytes(body)
        stream = bytes(stream)
        graphics = bytes(graphics)
        r = list(row_map.get((k, h), (h, k, 0, 0, 0, 0, 0, 0, 0, 0, 16, 16 if k == LUA_TID else 64, 0)))
        r[0], r[1] = h, k
        main += bytes(-len(main) % 16)
        r[2] = len(main)
        r[7] = len(body)
        if stream:
            stream_buf += bytes(-len(stream_buf) % 16)
            r[3] = len(stream_buf)
            stream_buf += stream
        else:
            r[3] = 0
        r[8] = len(stream)
        if graphics:
            gpu_buf += bytes(-len(gpu_buf) % 64)
            r[4] = len(gpu_buf)
            gpu_buf += graphics
        else:
            r[4] = 0
        r[9] = len(graphics)
        r[12] = i + 1
        ROW.pack_into(main, start + ROW.size * i, *r)
        main += body
    main += bytes(-len(main) % 16)
    struct.pack_into("<Q", main, 32, len(main))
    struct.pack_into("<Q", main, 40, len(gpu_buf))
    return bytes(main), bytes(stream_buf), bytes(gpu_buf)


def verify_group(z: zipfile.ZipFile, stem: str):
    """Verify every row offset/size in a Stingray v17 patch group inside a ZIP."""
    namelist = set(z.namelist())
    names = [stem + ext if (stem + ext) in namelist else None for ext in ("", ".stream", ".gpu_resources")]
    if names[0] is None:
        raise ValueError(f"Missing patch main {stem} in ZIP")
    sizes = [z.getinfo(n).file_size if n is not None else 0 for n in names]
    with z.open(names[0]) as mf:
        hdr = mf.read(72)
        if len(hdr) < 72:
            raise ValueError(f"Header too short in {stem}")
        magic, n_types, n_files = struct.unpack_from("<3I", hdr, 0)
        if magic != MAGIC_V17:
            raise ValueError(f"Bad magic 0x{magic:08x} in {stem}")
        start = 72 + TYPE_ROW.size * n_types
        data_start = start + ROW.size * n_files
        if data_start > sizes[0]:
            raise ValueError(f"Directory exceeds file size in {stem}")
        mf.read(TYPE_ROW.size * n_types)
        seen = set()
        for _ in range(n_files):
            row = ROW.unpack(mf.read(ROW.size))
            key = (row[1], row[0])
            if key in seen:
                raise ValueError(f"Duplicate resource entry in {stem}: {key}")
            seen.add(key)
            if (row[7] and row[2] < data_start) or any(
                size and (off + size > limit)
                for off, size, limit in zip(row[2:5], row[7:10], sizes)
            ):
                raise ValueError(f"Truncated resource in {stem}: tid=0x{row[1]:016x} fid=0x{row[0]:016x}")
    return True

"""extract_vanilla_template.py - Optional maintainer utility to re-extract
the clean vanilla IronSight (0xf9f37dcce764fad6) template archive from a local
Helldivers 2 Steam installation into assets/vanilla_template/9ba626afa44a3aa3.
Usage: python extract_vanilla_template.py [path/to/Helldivers 2/data]
"""
import struct
import sys
from pathlib import Path

STUDIO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(STUDIO_ROOT / "engine"))
import stingray_v17 as s17

OUT_DIR = STUDIO_ROOT / "assets" / "vanilla_template"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def find_hd2_data() -> Path:
    if len(sys.argv) > 1:
        p = Path(sys.argv[1])
        if p.is_dir():
            return p
    for drive in ("C", "D", "E", "F", "G"):
        for sub in (
            r"Program Files (x86)\Steam\steamapps\common\Helldivers 2\data",
            r"SteamLibrary\steamapps\common\Helldivers 2\data",
            r"Steam\steamapps\common\Helldivers 2\data",
        ):
            cand = Path(f"{drive}:\\{sub}")
            if cand.is_dir():
                return cand
    raise FileNotFoundError("Could not locate Helldivers 2/data. Pass its path as CLI argument.")


HD2_DATA = find_hd2_data()
PKG_ID = 0x686c085d91781491
UNIT_ID = 0xf9f37dcce764fad6

pkg_bytes = (STUDIO_ROOT / "assets" / "vanilla_scope_pkgs" / "686c085d91781491.pkg").read_bytes()
ver, unk4, cnt, _ = struct.unpack_from("<IIII", pkg_bytes, 0)
wanted = {(s17.PACKAGE_TID, PKG_ID)}
for i in range(cnt):
    tid, fid = struct.unpack_from("<QQ", pkg_bytes, 16 + i * 16)
    wanted.add((tid, fid))

candidates = []
for p in HD2_DATA.glob("9ba626afa44a3aa3.patch_*"):
    if p.name.endswith(".gpu_resources") or p.name.endswith(".stream"):
        continue
    candidates.append((int(p.name.split(".patch_")[1]), p))
candidates.sort(key=lambda x: -x[0])
base = HD2_DATA / "9ba626afa44a3aa3"
if base.exists():
    candidates.append((-1, base))

found_recs, found_rows, type_by_tid = {}, {}, {}
for idx, arc_p in candidates:
    if len(found_recs) == len(wanted):
        break
    try:
        _, types, rows, recs = s17.unpack_file_group(arc_p)
    except Exception:
        continue
    for t in types:
        type_by_tid.setdefault(t[1], t)
    row_by_key = {(r[1], r[0]): r for r in rows}
    for k in wanted:
        if k not in found_recs and k in recs:
            found_recs[k] = recs[k]
            found_rows[k] = row_by_key[k]

assert (s17.UNIT_TID, UNIT_ID) in found_recs, "Vanilla IronSight UNIT not found!"
assert (s17.BONES_TID, UNIT_ID) in found_recs, "Vanilla IronSight BONES not found!"

final_types, ordered_rows, seq = [], [], 1
for tid in sorted({k[0] for k in found_recs}):
    trows = sorted([list(found_rows[k]) for k in found_recs if k[0] == tid], key=lambda r: r[0])
    t0, t1, _, t3, t4 = type_by_tid[tid]
    final_types.append((t0, t1, len(trows), t3, t4))
    for r in trows:
        r[12] = seq; seq += 1
        ordered_rows.append(tuple(r))

m_main, m_stream, m_gpu = s17.pack_group_full(found_recs, final_types, ordered_rows)
out_arc = OUT_DIR / "9ba626afa44a3aa3"
out_arc.write_bytes(m_main)
Path(str(out_arc) + ".stream").write_bytes(m_stream)
Path(str(out_arc) + ".gpu_resources").write_bytes(m_gpu)
print(f"[VANILLA TEMPLATE READY] {out_arc} ({len(m_main):,}B main, {len(m_gpu):,}B gpu)")

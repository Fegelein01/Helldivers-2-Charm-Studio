"""blender_compile_charm.py -
Universal headless Blender -> Stingray HD2 Animated/Static Scope Charm Compiler!
Usage:
  blender.exe --background --python blender_compile_charm.py -- <job_json_path>

Job JSON fields:
  model_path:       str (.glb / .gltf / .fbx / .obj)
  out_dir:          str (e.g. <STUDIO_ROOT>/charms/<charm_id>)
  texconv_exe:      str (optional; defaults to <STUDIO_ROOT>/assets/bin/texconv.exe)
  keep_meshes:      list[str] (mesh object names to include)
  animation:        str (action name, or "__STATIC__")
  height_cm:        float (default 4.8)
  yaw_deg:          float (default 16.0)
  max_bones:        int (default 38)
  brightness:       float (default 1.0, optional 0.6..1.5)
"""
import json, math, os, pathlib, re, subprocess, sys
import bpy
import numpy as np
from mathutils import Matrix, Vector, Quaternion
from mathutils.bvhtree import BVHTree
from mathutils.geometry import barycentric_transform

argv = sys.argv
args = argv[argv.index("--") + 1:] if "--" in argv else []
assert len(args) >= 1, "Expected: <job_json_path>"
JOB = json.loads(pathlib.Path(args[0]).read_text(encoding="utf-8-sig"))

STUDIO_ROOT = pathlib.Path(__file__).resolve().parent.parent
MODEL_PATH  = pathlib.Path(JOB["model_path"])
OUT_DIR     = pathlib.Path(JOB["out_dir"])
_tc_raw     = JOB.get("texconv_exe") or str(STUDIO_ROOT / "assets" / "bin" / "texconv.exe")
TEXCONV_EXE = pathlib.Path(_tc_raw)
if not TEXCONV_EXE.is_absolute():
    TEXCONV_EXE = (STUDIO_ROOT / TEXCONV_EXE).resolve()
KEEP_MESHES   = list(JOB.get("keep_meshes") or [])
ANIM_NAME     = str(JOB.get("animation") or "__STATIC__")
ANIM_START_S  = JOB.get("anim_start_s", None)
ANIM_END_S    = JOB.get("anim_end_s", None)
ANIM_SEQ_RAW  = list(JOB.get("animations") or [])
ANIMATE_MOUTH = bool(JOB.get("animate_mouth", True))
HEIGHT_M      = max(0.015, min(0.15, float(JOB.get("height_cm", 4.8)) * 0.01))
YAW_DEG       = float(JOB.get("yaw_deg", 16.0))
MAX_BONES     = max(1, min(72, int(JOB.get("max_bones", 64))))
BRIGHTNESS    = max(0.5, min(1.6, float(JOB.get("brightness", 1.0))))

DDS_DIR = OUT_DIR / "dds"
RAW_DIR = OUT_DIR / "raw_patch"
DDS_DIR.mkdir(parents=True, exist_ok=True)
RAW_DIR.mkdir(parents=True, exist_ok=True)
ATLAS_PREV       = OUT_DIR / "atlas_preview.png"
MOUTH_ATLAS_PREV = OUT_DIR / "mouth_atlas_preview.png"
FK_VERIFY        = OUT_DIR / "fk_verify.png"
CLIP_JSON        = OUT_DIR / "anim_clip.json"

sdk_mod = next(m for k, m in list(sys.modules.items()) if "HD2SDK" in k and hasattr(m, "Global_TocManager"))
tm = sdk_mod.Global_TocManager
UnitID     = int(getattr(sdk_mod, "UnitID", 0xe0a48d0be9a7453f))
MaterialID = int(getattr(sdk_mod, "MaterialID", 0xeac0b497876adedf))
TextureID  = int(getattr(sdk_mod, "TextureID", 0xcd4238c6a0c69e32))

# Clear scene cleanly (keep HD2SDK loaded!)
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o, do_unlink=True)
for col in (bpy.data.meshes, bpy.data.armatures, bpy.data.materials, bpy.data.images, bpy.data.actions):
    for d in list(col):
        try:
            col.remove(d)
        except Exception:
            pass

print(f"[COMPILE] Importing {MODEL_PATH.name}...")
ext = MODEL_PATH.suffix.lower()
if ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=str(MODEL_PATH))
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=str(MODEL_PATH))
elif ext == ".obj":
    bpy.ops.wm.obj_import(filepath=str(MODEL_PATH))
else:
    raise RuntimeError(f"Unsupported format: {ext}")

# CRITICAL FIX: Blender's glTF importer converts sparse CUBICSPLINE tangents into runaway BEZIER handles
# (e.g. bone_Mouth shooting to -0.80m, Xtra_eyeR shooting to -0.19m causing blank white eyes,
# bone_cheek_l exploding to 2.2x scale when both keyframes are 1.0!).
# Strictly clamp every BEZIER handle Y inside its segment's [min(y0,y1), max(y0,y1)] so curves stay smooth
# with ZERO overshoot!
def _iter_action_fcurves(act):
    if hasattr(act, "layers") and len(act.layers) > 0:
        for layer in act.layers:
            for strip in layer.strips:
                for bag in getattr(strip, "channelbags", []):
                    for fc in bag.fcurves:
                        yield fc
    elif hasattr(act, "fcurves"):
        for fc in act.fcurves:
            yield fc

clamped_handles = 0
for act_s in bpy.data.actions:
    for fc in _iter_action_fcurves(act_s):
        kps = fc.keyframe_points
        n_kp = len(kps)
        if n_kp < 2:
            continue
        changed = False
        for i in range(n_kp - 1):
            k0 = kps[i]
            k1 = kps[i + 1]
            if k0.interpolation != "BEZIER":
                continue
            y_lo = min(k0.co.y, k1.co.y)
            y_hi = max(k0.co.y, k1.co.y)
            if k0.handle_right.y < y_lo - 1e-5 or k0.handle_right.y > y_hi + 1e-5:
                k0.handle_right_type = "FREE"
                k0.handle_right.y = max(y_lo, min(y_hi, k0.handle_right.y))
                clamped_handles += 1
                changed = True
            if k1.handle_left.y < y_lo - 1e-5 or k1.handle_left.y > y_hi + 1e-5:
                k1.handle_left_type = "FREE"
                k1.handle_left.y = max(y_lo, min(y_hi, k1.handle_left.y))
                clamped_handles += 1
                changed = True
        if changed:
            fc.update()
if clamped_handles > 0:
    print(f"[ANIM] Clamped {clamped_handles} runaway glTF BEZIER tangent handles (fixes white-eye / exploding cheek / stretched mouth!)")

# Resolve animation sequence (supports both single `animation` and chained `animations: [{name, repeat}]`!)
armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]

def _find_action(name: str):
    if not name or name == "__STATIC__":
        return None
    a = bpy.data.actions.get(name)
    if a is not None:
        return a
    nl = name.lower()
    for cand in bpy.data.actions:
        if cand.name.lower() == nl:
            return cand
    return None

def _opt_float(v):
    if v is None or v == "":
        return None
    try:
        return max(0.0, float(v))
    except Exception:
        return None

def quat_angle_deg(q0: Quaternion, q1: Quaternion) -> float:
    """Shortest-arc rotation angle in degrees (prevents 360-deg sign-flip bug when q0.dot(q1) < 0!)."""
    q = -q1 if q0.dot(q1) < 0.0 else q1
    return q0.rotation_difference(q).angle * 180.0 / math.pi

def clip_frame_window(act, start_s=None, end_s=None):
    """Return (fw0, fw1, win_dur, full_dur, fps) for an action optionally trimmed to [start_s .. end_s]."""
    f0 = float(act.frame_range[0])
    f1 = float(act.frame_range[1])
    fps = float(bpy.context.scene.render.fps or 24.0)
    full_dur = max(0.05, (f1 - f0) / fps)
    ts = 0.0 if start_s is None else max(0.0, min(full_dur - 0.05, float(start_s)))
    te = full_dur if (end_s is None or float(end_s) <= 0.0) else max(ts + 0.05, min(full_dur, float(end_s)))
    fw0 = f0 + ts * fps
    fw1 = f0 + te * fps
    return (fw0, fw1, max(0.05, te - ts), full_dur, fps)

ANIM_CLIPS = []  # list of (action_obj, repeat_count, start_s, end_s)
if ANIM_SEQ_RAW and len(armatures) > 0:
    for item in ANIM_SEQ_RAW:
        nm = item.get("name") if isinstance(item, dict) else str(item)
        rep = max(1, min(5, int(item.get("repeat", 1)))) if isinstance(item, dict) else 1
        ts = _opt_float(item.get("start_s")) if isinstance(item, dict) else None
        te = _opt_float(item.get("end_s")) if isinstance(item, dict) else None
        a = _find_action(nm)
        if a is not None:
            ANIM_CLIPS.append((a, rep, ts, te))
elif ANIM_NAME and ANIM_NAME != "__STATIC__" and len(armatures) > 0:
    a = _find_action(ANIM_NAME)
    if a is not None:
        ANIM_CLIPS.append((a, 1, _opt_float(ANIM_START_S), _opt_float(ANIM_END_S)))

use_anim = len(ANIM_CLIPS) > 0

def clear_all_animation_state():
    """Reset ALL NLA tracks, actions, pose bones, micro-scales, and shape keys cleanly."""
    for o in bpy.data.objects:
        if o.animation_data:
            for tr in list(o.animation_data.nla_tracks):
                o.animation_data.nla_tracks.remove(tr)
            o.animation_data.action = None
            o.animation_data.use_nla = False
        if o.type in ("EMPTY", "ARMATURE") and min(abs(s) for s in o.scale) < 0.05:
            o.scale = (1.0, 1.0, 1.0)
        if o.type == "ARMATURE" and o.pose:
            for pb in o.pose.bones:
                pb.location = (0.0, 0.0, 0.0)
                pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
                pb.rotation_euler = (0.0, 0.0, 0.0)
                pb.scale = (1.0, 1.0, 1.0)
        if o.type == "MESH" and o.data and o.data.shape_keys:
            sk = o.data.shape_keys
            if sk.animation_data:
                for tr in list(sk.animation_data.nla_tracks):
                    sk.animation_data.nla_tracks.remove(tr)
                sk.animation_data.action = None
                sk.animation_data.use_nla = False
            for kb in list(sk.key_blocks)[1:]:
                kb.value = 0.0

def bind_action_exact(act):
    """Bind EXACT action (both OBJECT and KEY/ShapeKey slots) after clearing stale state."""
    clear_all_animation_state()
    if act is None:
        return (0.0, 0.0, 24.0, 1.0, [], 0)
    slots = list(getattr(act, "slots", []))
    bound_objs = []
    bound_keys = []
    if slots:
        sk_by_name = {}
        for o in bpy.data.objects:
            if o.type == "MESH" and o.data and o.data.shape_keys:
                sk_by_name[o.name] = o.data.shape_keys
                sk_by_name[o.data.name] = o.data.shape_keys
                sk_by_name[o.data.shape_keys.name] = o.data.shape_keys
        for sl in slots:
            if sl.target_id_type == "OBJECT":
                o = bpy.data.objects.get(sl.name_display)
                if o is None and len(armatures) == 1 and sl.name_display.lower() in ("armature", "root", "bip001"):
                    o = armatures[0]
                if o is not None:
                    if not o.animation_data:
                        o.animation_data_create()
                    o.animation_data.use_nla = False
                    o.animation_data.action = act
                    o.animation_data.action_slot = sl
                    bound_objs.append(o.name)
            elif sl.target_id_type == "KEY":
                sk = sk_by_name.get(sl.name_display)
                if sk is not None:
                    if not sk.animation_data:
                        sk.animation_data_create()
                    sk.animation_data.use_nla = False
                    sk.animation_data.action = act
                    sk.animation_data.action_slot = sl
                    bound_keys.append(sl.name_display)
    if not bound_objs:
        for arm in armatures:
            if not arm.animation_data:
                arm.animation_data_create()
            arm.animation_data.use_nla = False
            arm.animation_data.action = act
            if slots:
                for sl in slots:
                    if sl.target_id_type == "OBJECT":
                        try:
                            arm.animation_data.action_slot = sl
                            break
                        except Exception:
                            pass
            bound_objs.append(arm.name)
    f0 = float(act.frame_range[0])
    f1 = float(act.frame_range[1])
    fps = float(bpy.context.scene.render.fps or 24.0)
    dur = max(0.25, (f1 - f0) / fps)
    return (f0, f1, fps, dur, bound_objs, len(bound_keys))

# Resolve kept mesh objects + smart animated Mouth_* shape-key detection BEFORE atlas packing!
all_meshes = [o for o in bpy.data.objects if o.type == "MESH"]
if KEEP_MESHES:
    kept_objs = [bpy.data.objects[n] for n in KEEP_MESHES if n in bpy.data.objects and bpy.data.objects[n].type == "MESH"]
else:
    kept_objs = [o for o in all_meshes if len(o.data.vertices) >= 3]
assert kept_objs, "No valid meshes selected to compile!"

swapping_mouth_names = []  # Mouth_* meshes that swap visibility via ShapeKey target_0 across the clip(s)
if ANIMATE_MOUTH and use_anim:
    mouth_cands = [
        o for o in all_meshes
        if o.name.lower().startswith("mouth")
        and o.data and o.data.shape_keys
        and len(o.data.shape_keys.key_blocks) >= 2
        and len(o.data.vertices) >= 3
    ]
    if mouth_cands:
        vis_counts = {o.name: 0 for o in mouth_cands}
        for act_i, _, ts_i, te_i in ANIM_CLIPS:
            bind_action_exact(act_i)
            f0_i, f1_i, _, _, _ = clip_frame_window(act_i, ts_i, te_i)
            for si in range(20):
                fr = f0_i + (f1_i - f0_i) * (si / 19.0)
                bpy.context.scene.frame_set(int(round(fr)))
                bpy.context.view_layer.update()
                for mo in mouth_cands:
                    if mo.data.shape_keys.key_blocks[1].value < 0.5:
                        vis_counts[mo.name] += 1
        active_mouths = [o for o in mouth_cands if vis_counts[o.name] > 0]
        active_mouths.sort(key=lambda o: -vis_counts[o.name])
        active_mouths = active_mouths[:6]  # support up to 6 expression mouths (e.g. Renge Cafe_Reaction)!
        if active_mouths:
            # Replace any always-hidden Mouth_* in kept_objs with the actually visible/swapping mouth(s)!
            kept_objs = [o for o in kept_objs if not (o.name.lower().startswith("mouth") and vis_counts.get(o.name, 0) == 0)]
            for mo in active_mouths:
                if mo not in kept_objs:
                    kept_objs.append(mo)
            if len(active_mouths) >= 2:
                swapping_mouth_names = [mo.name for mo in active_mouths]
                print(f"[MOUTH] Auto-enabled bone-driven expression swap for {len(swapping_mouth_names)} mouths: {swapping_mouth_names}")
            else:
                print(f"[MOUTH] Selected active visible mouth: {active_mouths[0].name}")

print(f"[COMPILE] Kept meshes ({len(kept_objs)}): {[o.name for o in kept_objs]}")

# =====================================================================
# STEP 1: Universal Texture Atlas Builder (pure numpy + bpy.data.images!)
#         -> texconv BC7_UNORM DDS
# =====================================================================
def resize_rgba_np(arr: np.ndarray, dst_h: int, dst_w: int) -> np.ndarray:
    """Fast bilinear resize of (H, W, 4) uint8 RGBA array using pure numpy."""
    src_h, src_w = arr.shape[:2]
    if src_h == dst_h and src_w == dst_w:
        return arr
    ys = np.linspace(0, src_h - 1, dst_h)
    xs = np.linspace(0, src_w - 1, dst_w)
    y0 = np.floor(ys).astype(np.int32); y1 = np.minimum(y0 + 1, src_h - 1); wy = (ys - y0)[:, None, None]
    x0 = np.floor(xs).astype(np.int32); x1 = np.minimum(x0 + 1, src_w - 1); wx = (xs - x0)[None, :, None]
    a = arr.astype(np.float32)
    out = (
        a[y0[:, None], x0[None, :]] * (1.0 - wy) * (1.0 - wx)
        + a[y0[:, None], x1[None, :]] * (1.0 - wy) * wx
        + a[y1[:, None], x0[None, :]] * wy * (1.0 - wx)
        + a[y1[:, None], x1[None, :]] * wy * wx
    )
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)

def save_rgba_np(arr_topdown: np.ndarray, out_path: pathlib.Path, fmt: str = "PNG"):
    """Saves a (H, W, 4) top-down uint8 RGBA array via bpy.data.images cleanly."""
    h, w = arr_topdown.shape[:2]
    # Blender expects bottom-up float32 [0..1]
    bot = arr_topdown[::-1, :, :].astype(np.float32) / 255.0
    bi = bpy.data.images.new(name="_tmp_save_img", width=w, height=h, alpha=True)
    bi.pixels.foreach_set(bot.ravel())
    bi.filepath_raw = str(out_path)
    bi.file_format = fmt
    bi.save()
    bpy.data.images.remove(bi)

def extract_mat_rgba(mat, size=512) -> np.ndarray:
    """Extracts a top-down (size, size, 4) uint8 RGBA array from any Blender material."""
    img_node = None
    solid_rgba = (210, 210, 215, 255)
    if mat and mat.use_nodes and mat.node_tree:
        bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf:
            bc = bsdf.inputs.get("Base Color")
            if bc:
                if bc.is_linked:
                    src_n = bc.links[0].from_node
                    if src_n.type == "TEX_IMAGE" and src_n.image:
                        img_node = src_n
                    else:
                        for inp in src_n.inputs:
                            if inp.is_linked and inp.links[0].from_node.type == "TEX_IMAGE" and inp.links[0].from_node.image:
                                img_node = inp.links[0].from_node
                                break
                else:
                    c = bc.default_value
                    solid_rgba = (
                        int(min(255, max(0, (c[0] ** (1.0 / 2.2)) * 255.0))),
                        int(min(255, max(0, (c[1] ** (1.0 / 2.2)) * 255.0))),
                        int(min(255, max(0, (c[2] ** (1.0 / 2.2)) * 255.0))),
                        255,
                    )
        if img_node is None:
            for n in mat.node_tree.nodes:
                if n.type == "TEX_IMAGE" and n.image:
                    img_node = n
                    break

    if img_node and img_node.image:
        bimg = img_node.image
        w, h = bimg.size[0], bimg.size[1]
        if w > 0 and h > 0:
            arr = np.empty(w * h * 4, dtype=np.float32)
            bimg.pixels.foreach_get(arr)
            arr = arr.reshape((h, w, 4))[::-1, :, :]  # top-down
            u8 = np.clip(arr * 255.0 + 0.5, 0, 255).astype(np.uint8)
            return resize_rgba_np(u8, size, size)
    out = np.empty((size, size, 4), dtype=np.uint8)
    out[:, :, 0] = solid_rgba[0]; out[:, :, 1] = solid_rgba[1]; out[:, :, 2] = solid_rgba[2]; out[:, :, 3] = solid_rgba[3]
    return out

def dilate_rgb_from_alpha(tile: np.ndarray, alpha_thresh: int = 28, iters: int = 18) -> np.ndarray:
    """Bleed opaque edge RGB outward into transparent pixels so alphaclip bilinear/mip filtering has ZERO halo!"""
    rgb = tile[:, :, :3].astype(np.float32)
    mask = tile[:, :, 3] >= alpha_thresh
    if not np.any(mask) or np.all(mask):
        return tile[:, :, :3].copy()
    mean_rgb = np.array([rgb[:, :, c][mask].mean() for c in range(3)], dtype=np.float32)
    cur = rgb.copy()
    valid = mask.copy()
    h, w = valid.shape
    for _ in range(iters):
        if np.all(valid):
            break
        acc = np.zeros_like(cur)
        cnt = np.zeros((h, w, 1), dtype=np.float32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            sy0, sy1 = max(0, -dy), h - max(0, dy)
            dy0, dy1 = max(0, dy), h - max(0, -dy)
            sx0, sx1 = max(0, -dx), w - max(0, dx)
            dx0, dx1 = max(0, dx), w - max(0, -dx)
            v = valid[sy0:sy1, sx0:sx1, None].astype(np.float32)
            acc[dy0:dy1, dx0:dx1] += cur[sy0:sy1, sx0:sx1] * v
            cnt[dy0:dy1, dx0:dx1] += v
        grow = (~valid) & (cnt[:, :, 0] > 0.5)
        if not np.any(grow):
            break
        cur[grow] = acc[grow] / cnt[grow]
        valid[grow] = True
    if not np.all(valid):
        cur[~valid] = mean_rgb
    return np.clip(cur + 0.5, 0, 255).astype(np.uint8)

# Partition materials into Body (opaque advanced_default) vs Transparent Mouth (true alphaclip cutout!)
mouth_cutout_names = set()
body_mats = []
seen_body_mats = set()
mouth_mats = []
seen_mouth_mats = set()

# Pre-check each Mouth_* object to see if its texture actually uses alpha transparency
for o in kept_objs:
    is_m = o.name.lower().startswith("mouth")
    mats = list(o.data.materials)
    if is_m and mats:
        used_idx = {p.material_index for p in o.data.polygons}
        has_alpha = False
        for mi in sorted(used_idx):
            m = mats[mi] if mi < len(mats) else None
            if m is not None:
                probe = extract_mat_rgba(m, size=64)
                if int(probe[:, :, 3].min()) < 200 and int(probe[:, :, 3].max()) > 80:
                    has_alpha = True
        if has_alpha:
            mouth_cutout_names.add(o.name)

for o in kept_objs:
    mats = list(o.data.materials)
    in_mouth_ac = o.name in mouth_cutout_names
    if not mats:
        if not in_mouth_ac and "__DEFAULT__" not in seen_body_mats:
            seen_body_mats.add("__DEFAULT__")
            body_mats.append(("__DEFAULT__", None))
        continue
    used_idx = {p.material_index for p in o.data.polygons}
    for mi in sorted(used_idx):
        m = mats[mi] if mi < len(mats) else None
        mname = m.name if m else "__DEFAULT__"
        if in_mouth_ac:
            if mname not in seen_mouth_mats:
                seen_mouth_mats.add(mname)
                mouth_mats.append((mname, m))
        else:
            if mname not in seen_body_mats:
                seen_body_mats.add(mname)
                body_mats.append((mname, m))

if not body_mats:
    body_mats = mouth_mats[:]
    mouth_mats = []
    mouth_cutout_names.clear()

has_mouth_alphaclip = len(mouth_mats) > 0 and len(mouth_cutout_names) > 0
used_mats = body_mats

n_mats = len(used_mats)
grid_n = 1
while grid_n * grid_n < n_mats:
    grid_n += 1
atlas_sz = 1024 if grid_n <= 2 else 2048
cell_sz = atlas_sz // grid_n
print(f"[ATLAS] Packing {n_mats} body material(s) into {grid_n}x{grid_n} grid ({atlas_sz}x{atlas_sz}, cell={cell_sz}px)")

raw_tiles = {}
skin_rgb = (248, 224, 218)
for mname, m in used_mats:
    tile = extract_mat_rgba(m, size=cell_sz)
    raw_tiles[mname] = tile
    if "face" in mname.lower() and "mouth" not in mname.lower() and "eye" not in mname.lower():
        mask = (tile[:, :, 3] > 240) & (tile[:, :, 0] > 180)
        if np.any(mask):
            skin_rgb = tuple(int(np.median(tile[:, :, c][mask])) for c in range(3))

atlas_arr = np.full((atlas_sz, atlas_sz, 4), 255, dtype=np.uint8)
uv_rects = {}
pad_uv = 1.5 / float(atlas_sz)

for idx, (mname, m) in enumerate(used_mats):
    col = idx % grid_n
    row = idx // grid_n
    arr = raw_tiles[mname].copy()
    if int(arr[:, :, 3].min()) < 245:
        bg_col = skin_rgb if any(k in mname.lower() for k in ("mouth", "eye", "brow", "face", "blush")) else (245, 245, 245)
        alpha = arr[:, :, 3:4].astype(np.float32) / 255.0
        bg_np = np.array(bg_col, dtype=np.float32)[None, None, :]
        comp = arr[:, :, :3].astype(np.float32) * alpha + bg_np * (1.0 - alpha)
        arr[:, :, :3] = np.clip(comp + 0.5, 0, 255).astype(np.uint8)
    if abs(BRIGHTNESS - 1.0) > 1e-3:
        arr[:, :, :3] = np.clip(arr[:, :, :3].astype(np.float32) * BRIGHTNESS, 0, 255).astype(np.uint8)
    arr[:, :, 3] = 255
    y0p, x0p = row * cell_sz, col * cell_sz
    atlas_arr[y0p:y0p + cell_sz, x0p:x0p + cell_sz] = arr

    u0 = (col / float(grid_n)) + pad_uv
    v0 = (1.0 - (row + 1) / float(grid_n)) + pad_uv
    su = (1.0 / float(grid_n)) - 2.0 * pad_uv
    sv = (1.0 / float(grid_n)) - 2.0 * pad_uv
    uv_rects[mname] = (u0, v0, su, sv)

save_rgba_np(atlas_arr, ATLAS_PREV, fmt="PNG")

# Convert Body atlas -> TGA with A=0 (non-metallic!) -> BC7_UNORM mipmapped DDS via texconv!
tga_dir = OUT_DIR / "tga_tmp"
tga_dir.mkdir(parents=True, exist_ok=True)
col_arr = atlas_arr.copy()
col_arr[:, :, 3] = 0
save_rgba_np(col_arr, tga_dir / "charm_color.tga", fmt="TARGA_RAW")

nar_arr = np.zeros((256, 256, 4), dtype=np.uint8)
nar_arr[:, :, 0] = 128; nar_arr[:, :, 1] = 128; nar_arr[:, :, 2] = 255; nar_arr[:, :, 3] = 185
save_rgba_np(nar_arr, tga_dir / "charm_nar.tga", fmt="TARGA_RAW")

met_arr = np.zeros((64, 64, 4), dtype=np.uint8)
met_arr[:, :, 3] = 255
save_rgba_np(met_arr, tga_dir / "charm_metal.tga", fmt="TARGA_RAW")

texconv_jobs = [
    ("charm_color.tga", ["-f", "BC7_UNORM", "-m", "0", "-sepalpha", "-tgazeroalpha", "-y"]),
    ("charm_nar.tga",   ["-f", "BC7_UNORM", "-m", "0", "-y"]),
    ("charm_metal.tga", ["-f", "BC7_UNORM", "-m", "0", "-y"]),
]

# Build dedicated TRUE TRANSPARENCY (alphaclip) atlas for Mouth_* decals (ZERO opaque sticker card!)
mouth_uv_rects = {}
if has_mouth_alphaclip:
    nm = len(mouth_mats)
    m_grid = 1
    while m_grid * m_grid < nm:
        m_grid += 1
    m_atlas_sz = 512 if m_grid == 1 else (1024 if m_grid == 2 else 2048)
    m_cell_sz = m_atlas_sz // m_grid
    print(f"[ATLAS-MOUTH] Packing {nm} transparent mouth(s) into {m_grid}x{m_grid} alphaclip atlas ({m_atlas_sz}x{m_atlas_sz}, cell={m_cell_sz}px)")

    m_col_atlas  = np.zeros((m_atlas_sz, m_atlas_sz, 4), dtype=np.uint8)
    m_mask_atlas = np.zeros((m_atlas_sz, m_atlas_sz, 4), dtype=np.uint8)
    m_mask_atlas[:, :, 3] = 255
    m_prev_atlas = np.zeros((m_atlas_sz, m_atlas_sz, 4), dtype=np.uint8)
    m_pad = 2.0 / float(m_atlas_sz)

    for idx, (mname, m) in enumerate(mouth_mats):
        col_i = idx % m_grid
        row_i = idx // m_grid
        tile = extract_mat_rgba(m, size=m_cell_sz)
        # Edge-bleed mouth RGB outward so bilinear/mipmap filtering NEVER creates a white/peach halo!
        bleed_rgb = dilate_rgb_from_alpha(tile, alpha_thresh=28, iters=20)
        if abs(BRIGHTNESS - 1.0) > 1e-3:
            bleed_rgb = np.clip(bleed_rgb.astype(np.float32) * BRIGHTNESS, 0, 255).astype(np.uint8)
        # Crisp alpha mask (preserves thin anime smile lines across mipmaps while cutting 100% of background!)
        a_f = tile[:, :, 3].astype(np.float32) / 255.0
        mask_u8 = np.clip(((a_f - 0.14) / 0.50) * 255.0 + 0.5, 0, 255).astype(np.uint8)

        y0p, x0p = row_i * m_cell_sz, col_i * m_cell_sz
        m_col_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, :3] = bleed_rgb
        m_col_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, 3]  = 0  # A=0 = non-metallic in alphaclip!
        m_mask_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, 0] = mask_u8
        m_mask_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, 1] = mask_u8
        m_mask_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, 2] = mask_u8
        m_mask_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, 3] = 255
        m_prev_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, :3] = bleed_rgb
        m_prev_atlas[y0p:y0p + m_cell_sz, x0p:x0p + m_cell_sz, 3]  = mask_u8

        u0 = (col_i / float(m_grid)) + m_pad
        v0 = (1.0 - (row_i + 1) / float(m_grid)) + m_pad
        su = (1.0 / float(m_grid)) - 2.0 * m_pad
        sv = (1.0 / float(m_grid)) - 2.0 * m_pad
        mouth_uv_rects[mname] = (u0, v0, su, sv)

    save_rgba_np(m_prev_atlas, MOUTH_ATLAS_PREV, fmt="PNG")
    save_rgba_np(m_col_atlas,  tga_dir / "mouth_color.tga", fmt="TARGA_RAW")
    save_rgba_np(m_mask_atlas, tga_dir / "mouth_mask.tga",  fmt="TARGA_RAW")
    mnar_arr = np.zeros((128, 128, 4), dtype=np.uint8)
    mnar_arr[:, :, 0] = 128; mnar_arr[:, :, 1] = 128; mnar_arr[:, :, 2] = 255; mnar_arr[:, :, 3] = 195
    save_rgba_np(mnar_arr, tga_dir / "mouth_nar.tga", fmt="TARGA_RAW")

    texconv_jobs.extend([
        ("mouth_color.tga", ["-f", "BC7_UNORM", "-dx10", "-m", "0", "-sepalpha", "-tgazeroalpha", "-y"]),
        ("mouth_mask.tga",  ["-f", "BC1_UNORM", "-dx10", "-m", "0", "-y"]),
        ("mouth_nar.tga",   ["-f", "BC7_UNORM", "-dx10", "-m", "0", "-y"]),
    ])

for tga_name, extra in texconv_jobs:
    cmd = [str(TEXCONV_EXE), *extra, "-o", str(DDS_DIR), str(tga_dir / tga_name)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"texconv failed on {tga_name}: {r.stdout}\n{r.stderr}")
print(f"[ATLAS] Compiled mipmapped DDS maps (body=3 BC7{', mouth=3 alphaclip [BC7+BC1+BC7]' if has_mouth_alphaclip else ''})!")

# =====================================================================
# STEP 2: Animation Sequence Binding, Auto-Bone-Reduction & Sampling
# =====================================================================
if use_anim:
    act0, rep0, ts0, te0 = ANIM_CLIPS[0]
    _, _, _, _, b_objs, b_keys = bind_action_exact(act0)
    f_start, f_end, core_dur, _, fps = clip_frame_window(act0, ts0, te0)
    def _clip_tag(a, r, ts, te):
        s = a.name
        if ts is not None or te is not None:
            s += f"[{ts if ts is not None else 0:.1f}-{te if te is not None else 'end'}s]"
        if r > 1:
            s += f"x{r}"
        return s
    seq_desc = " -> ".join(_clip_tag(a, r, ts, te) for a, r, ts, te in ANIM_CLIPS)
    print(f"[ANIM] Sequence ({len(ANIM_CLIPS)} clip(s)): {seq_desc} | first=[{f_start:.1f}..{f_end:.1f}] ({core_dur:.2f}s) objs={b_objs[:5]} keys={b_keys}")
else:
    clear_all_animation_state()
    f_start = f_end = 0.0
    fps = 24.0
    core_dur = 1.0
    print("[ANIM] Static pose mode (all rest poses cleanly reset)")

# Measure EVERY kept mesh across 5 frames of the first clip to detect hidden/micro-scaled meshes
# AND warn if any mesh exhibits abnormal triangle stretching (>3x rest edge length)!
sample_frs = [f_start] if not use_anim else [f_start + (f_end - f_start) * (i / 4.0) for i in range(5)]
mesh_max_h = {o.name: 0.0 for o in kept_objs}
mesh_f0_pts = {}
mesh_rest_edge = {}
mesh_anim_edge = {o.name: 0.0 for o in kept_objs}
for o in kept_objs:
    if len(o.data.edges) > 0 and len(o.data.vertices) > 0:
        verts_r = o.data.vertices
        step_e = max(1, len(o.data.edges) // 1500)
        re_max = max((verts_r[o.data.edges[ei].vertices[0]].co - verts_r[o.data.edges[ei].vertices[1]].co).length for ei in range(0, len(o.data.edges), step_e))
        mesh_rest_edge[o.name] = re_max
    else:
        mesh_rest_edge[o.name] = 0.0

for si, fr in enumerate(sample_frs):
    bpy.context.scene.frame_set(int(round(fr)))
    bpy.context.view_layer.update()
    deps_s = bpy.context.evaluated_depsgraph_get()
    for o in kept_objs:
        ev = o.evaluated_get(deps_s)
        me = ev.to_mesh()
        if len(me.vertices) > 0:
            pts = [ev.matrix_world @ v.co for v in me.vertices]
            zh = max(p.z for p in pts) - min(p.z for p in pts)
            xh = max(p.x for p in pts) - min(p.x for p in pts)
            yh = max(p.y for p in pts) - min(p.y for p in pts)
            dim = max(xh, yh, zh)
            if dim > mesh_max_h[o.name]:
                mesh_max_h[o.name] = dim
            if si == 0:
                mesh_f0_pts[o.name] = pts
            if use_anim and len(me.edges) > 0:
                step_e = max(1, len(me.edges) // 1500)
                ae_max = max((pts[me.edges[ei].vertices[0]] - pts[me.edges[ei].vertices[1]]).length for ei in range(0, len(me.edges), step_e))
                if ae_max > mesh_anim_edge[o.name]:
                    mesh_anim_edge[o.name] = ae_max
        ev.to_mesh_clear()

for o in kept_objs:
    re_m = mesh_rest_edge.get(o.name, 0.0)
    ae_m = mesh_anim_edge.get(o.name, 0.0)
    if use_anim and re_m > 0.005 and ae_m > max(re_m * 2.8, 0.28):
        print(f"[WARN] Mesh '{o.name}' bị kéo dãn bất thường trong animation (edge={ae_m:.3f}m vs gốc={re_m:.3f}m) — hãy thử bỏ tích mesh này nếu thấy hình bị kéo nhọn!")

global_max_h = max(mesh_max_h.values()) if mesh_max_h else 1.0
swapping_mouth_set = set(swapping_mouth_names)
# Auto-drop meshes that stay shrunk < 1.5% across the animation (except active swapping mouths!)
visible_kept = []
for o in kept_objs:
    h_o = mesh_max_h.get(o.name, 0.0)
    if o.name not in swapping_mouth_set and global_max_h > 0.05 and h_o < global_max_h * 0.015:
        print(f"[SCALE] Auto-skipped hidden/micro-scaled mesh '{o.name}' (max_dim={h_o:.5f}m vs visible={global_max_h:.3f}m)")
    else:
        visible_kept.append(o)
if visible_kept:
    kept_objs = visible_kept

bpy.context.scene.frame_set(int(round(f_start)))
bpy.context.view_layer.update()
deps = bpy.context.evaluated_depsgraph_get()

all_pts = []
for o in kept_objs:
    if o.name in swapping_mouth_set:
        continue
    pts = mesh_f0_pts.get(o.name)
    if pts:
        all_pts.extend(pts)
if not all_pts:
    for o in kept_objs:
        pts = mesh_f0_pts.get(o.name)
        if pts:
            all_pts.extend(pts)
assert all_pts, "No visible vertices found in kept meshes!"

bx0, bx1 = min(p.x for p in all_pts), max(p.x for p in all_pts)
by0, by1 = min(p.y for p in all_pts), max(p.y for p in all_pts)
bz0, bz1 = min(p.z for p in all_pts), max(p.z for p in all_pts)
raw_h = max(bz1 - bz0, 1e-4)
raw_cx = 0.5 * (bx0 + bx1)
raw_cy = 0.5 * (by0 + by1)
raw_z0 = bz0

SCALE = HEIGHT_M / raw_h
R_YAW = Matrix.Rotation(math.radians(YAW_DEG), 3, "Z")
M_CHARM = (
    R_YAW.to_4x4()
    @ Matrix.Scale(SCALE, 4)
    @ Matrix.Translation((-raw_cx, -raw_cy, -raw_z0))
)
print(f"[SCALE] raw_h={raw_h:.4f}m across {len(kept_objs)} visible mesh(es) -> target={HEIGHT_M*100:.2f}cm (SCALE={SCALE:.6f})")

def find_driving_arm_and_bone(obj):
    for m in obj.modifiers:
        if m.type == "ARMATURE" and m.object and m.object.type == "ARMATURE":
            return (m.object, None)
    if obj.parent and obj.parent.type == "ARMATURE" and obj.parent_type == "OBJECT":
        if len(obj.vertex_groups) > 0:
            return (obj.parent, None)
    cur = obj
    while cur is not None:
        if cur.parent and cur.parent.type == "ARMATURE" and cur.parent_type == "BONE" and cur.parent_bone:
            return (cur.parent, cur.parent_bone)
        cur = cur.parent
    return (None, None)

def find_dominant_bone(obj, arm_o):
    """Find the most heavily weighted bone for a mesh (e.g. Bip001 Head for Mouth_*)."""
    if arm_o is None:
        return None
    vgs = [g.name for g in obj.vertex_groups]
    totals = {}
    for v in obj.data.vertices:
        for g in v.groups:
            if g.weight > 1e-4 and g.group < len(vgs):
                bn = vgs[g.group]
                if bn in arm_o.data.bones:
                    totals[bn] = totals.get(bn, 0.0) + g.weight
    if totals:
        return max(totals.items(), key=lambda x: x[1])[0]
    for b in arm_o.data.bones:
        if "head" in b.name.lower():
            return b.name
    return arm_o.data.bones[0].name if len(arm_o.data.bones) > 0 else None

mesh_drivers = {o.name: find_driving_arm_and_bone(o) for o in kept_objs}

used_arm_bones = set()
for o in kept_objs:
    arm_o, pbone = mesh_drivers[o.name]
    if arm_o is None:
        continue
    if pbone:
        used_arm_bones.add((arm_o.name, pbone))
    else:
        vgs = [g.name for g in o.vertex_groups]
        for v in o.data.vertices:
            for g in v.groups:
                if g.weight > 1e-4 and g.group < len(vgs):
                    bn = vgs[g.group]
                    if bn in arm_o.data.bones:
                        used_arm_bones.add((arm_o.name, bn))

# Auto-select up to (MAX_BONES - len(swapping_mouths)) moving bones across ALL clips in the sequence!
ALL_BONES = []   # (short_name, parent_short_or_None, arm_name_or_None, orig_bone_name_or_None)
bone_key_to_short = {}
mouth_bone_by_mesh = {}    # mouth_mesh_name -> short_name ("c_m0"..)
mouth_hide_offset_local = {}  # short_name -> Vector local hide offset inside head bone!

if use_anim and used_arm_bones:
    arm_by_name = {a.name: a for a in armatures}
    cand_bones = set()
    for aname, bname in used_arm_bones:
        b = arm_by_name[aname].data.bones.get(bname)
        while b is not None:
            cand_bones.add((aname, b.name))
            b = b.parent

    # Measure motion across EVERY trimmed clip in ANIM_CLIPS so clip 2/3 & face bones are accurately scored!
    motion_score = {k: 0.0 for k in cand_bones}
    seen_rank_keys = set()
    for act_i, _, ts_i, te_i in ANIM_CLIPS:
        rk = (act_i.name, ts_i, te_i)
        if rk in seen_rank_keys:
            continue
        seen_rank_keys.add(rk)
        bind_action_exact(act_i)
        f0_i, f1_i, dur_i, _, _ = clip_frame_window(act_i, ts_i, te_i)
        bpy.context.scene.frame_set(int(round(f0_i)))
        bpy.context.view_layer.update()
        f0_loc = {}
        for aname, bname in cand_bones:
            pb = arm_by_name[aname].pose.bones[bname]
            f0_loc[(aname, bname)] = (pb.parent.matrix.inverted() @ pb.matrix) if pb.parent else pb.matrix.copy()
        n_rank = max(12, min(28, int(round(dur_i * 4.0)))) if len(ANIM_CLIPS) == 1 else max(10, min(18, int(round(dur_i * 3.0))))
        for si in range(1, n_rank + 1):
            fr = f0_i + (f1_i - f0_i) * (si / float(n_rank))
            bpy.context.scene.frame_set(int(round(fr)))
            bpy.context.view_layer.update()
            for k in cand_bones:
                aname, bname = k
                pb = arm_by_name[aname].pose.bones[bname]
                m = (pb.parent.matrix.inverted() @ pb.matrix) if pb.parent else pb.matrix.copy()
                m0 = f0_loc[k]
                dp = (m.to_translation() - m0.to_translation()).length * SCALE * 1000.0
                dq = quat_angle_deg(m0.to_quaternion(), m.to_quaternion())
                sc = dq + dp * 3.0
                if sc > motion_score[k]:
                    motion_score[k] = sc

    def find_mirror_bone(aname, bname):
        """Find symmetric L/R partner bone (e.g. eye_L_1 <-> eye_R_1, eyeblowL2 <-> eyeblowR2, cheek_l <-> cheek_r)."""
        bones_map = arm_by_name[aname].data.bones
        patterns = [
            (r"_L(?=_|$|\d)", "_R"), (r"_R(?=_|$|\d)", "_L"),
            (r"_l(?=_|$|\d)", "_r"), (r"_r(?=_|$|\d)", "_l"),
            (r"L(?=\d|$)", "R"),     (r"R(?=\d|$)", "L"),
            (r"\.L$", ".R"),         (r"\.R$", ".L"),
        ]
        for pat, rep in patterns:
            cand = re.sub(pat, rep, bname)
            if cand != bname and cand in bones_map:
                return (aname, cand)
        return None

    FACE_EXPR_TOKS = ("eye", "eyeblow", "eyebrow", "mouth", "jaw", "lip", "lid", "cheek")
    if ANIMATE_MOUTH:
        # Never penalize eyes/eyebrows/mouth/cheek when facial animation is enabled!
        MICRO_TOKS = ("finger", "toe", "twist", "knee", "wrist", "tongue")
    else:
        MICRO_TOKS = ("finger", "toe", "eye", "eyeblow", "eyebrow", "twist", "knee", "wrist", "mouth", "cheek", "lip", "tongue", "jaw")

    ranked = []
    for k in cand_bones:
        bl = k[1].lower()
        pen = 0.05 if any(t in bl for t in MICRO_TOKS) else 1.0
        if ANIMATE_MOUTH and any(t in bl for t in ("jaw", "mouth", "lip", "eye", "eyeblow", "eyebrow")):
            pen = 1.6
        # Symmetric L/R score pairing so left & right eyes/brows never get split across the cutoff!
        mk = find_mirror_bone(k[0], k[1])
        sc_eff = motion_score[k]
        if mk and mk in motion_score:
            sc_eff = max(sc_eff, motion_score[mk])
        ranked.append((sc_eff * pen, k))
    ranked.sort(key=lambda x: -x[0])

    # Reserve slots for swapping mouth bones + always keep dominant head bone of swapping mouths!
    active_swap_objs = [bpy.data.objects[n] for n in swapping_mouth_names if n in bpy.data.objects]
    budget_skel = max(4, MAX_BONES - len(active_swap_objs))

    selected = set()
    for aname in sorted({k[0] for k in cand_bones}):
        for b in arm_by_name[aname].data.bones:
            if (aname, b.name) in cand_bones and (b.parent is None or (aname, b.parent.name) not in cand_bones):
                selected.add((aname, b.name))
    # Force-include dominant head bones for swapping mouths
    mouth_head_key = {}
    for mo in active_swap_objs:
        arm_o, pbone = mesh_drivers.get(mo.name, (None, None))
        hbn = pbone or find_dominant_bone(mo, arm_o)
        if arm_o and hbn:
            mouth_head_key[mo.name] = (arm_o.name, hbn)
            b = arm_o.data.bones.get(hbn)
            while b is not None and (arm_o.name, b.name) in cand_bones:
                selected.add((arm_o.name, b.name))
                b = b.parent

    def _collect_chain(k_item, cur_sel):
        ch = []
        aname_c, bname_c = k_item
        b_c = arm_by_name[aname_c].data.bones.get(bname_c)
        while b_c is not None and (aname_c, b_c.name) in cand_bones:
            if (aname_c, b_c.name) not in cur_sel:
                ch.append((aname_c, b_c.name))
            b_c = b_c.parent
        return ch

    # Priority Pass 1: Keep ALL active facial expression bones as symmetric L+R pairs (prevents one-eye/broken-eyelid glitch!)
    if ANIMATE_MOUTH:
        face_moving = [
            k for k in cand_bones
            if any(t in k[1].lower() for t in FACE_EXPR_TOKS) and motion_score.get(k, 0.0) >= 1.2
        ]
        face_moving.sort(key=lambda k: -motion_score.get(k, 0.0))
        face_added = 0
        for k in face_moving:
            pair_keys = [k]
            mk = find_mirror_bone(k[0], k[1])
            if mk and mk in cand_bones:
                pair_keys.append(mk)
            add_set = set()
            for pk in pair_keys:
                add_set.update(_collect_chain(pk, selected))
            if add_set and len(selected) + len(add_set) <= budget_skel:
                selected.update(add_set)
                face_added += len(add_set)
        if face_added > 0:
            print(f"[RIG] Protected {face_added} symmetric facial expression bones (eyes/brows/mouth/cheeks)!")

    # Priority Pass 2: Allocate remaining budget to highest-motion body/limb/hair/prop bones (pairing L+R symmetrically when possible!)
    for sc, k in ranked:
        if sc < 0.25 and len(selected) >= 8:
            break
        pair_keys = [k]
        mk = find_mirror_bone(k[0], k[1])
        if mk and mk in cand_bones and any(t in k[1].lower() for t in FACE_EXPR_TOKS):
            pair_keys.append(mk)
        add_set = set()
        for pk in pair_keys:
            add_set.update(_collect_chain(pk, selected))
        if add_set and len(selected) + len(add_set) <= budget_skel:
            selected.update(add_set)

    def emit_topo(aname, b):
        k = (aname, b.name)
        if k in selected and k not in bone_key_to_short:
            p_short = None
            p = b.parent
            while p is not None:
                if (aname, p.name) in bone_key_to_short:
                    p_short = bone_key_to_short[(aname, p.name)]
                    break
                p = p.parent
            sn = f"c_b{len(ALL_BONES):02d}"
            bone_key_to_short[k] = sn
            ALL_BONES.append((sn, p_short, aname, b.name))
        for c in b.children:
            emit_topo(aname, c)

    for aname in sorted({k[0] for k in selected}):
        for b in arm_by_name[aname].data.bones:
            if b.parent is None:
                emit_topo(aname, b)

    # Append 1 tiny child bone c_mX under Head for each swapping Mouth_* expression mesh!
    if active_swap_objs:
        bind_action_exact(ANIM_CLIPS[0][0])
        bpy.context.scene.frame_set(int(round(f_start)))
        for mo in active_swap_objs:
            if mo.data and mo.data.shape_keys and len(mo.data.shape_keys.key_blocks) >= 2:
                mo.data.shape_keys.key_blocks[1].value = 0.0
        bpy.context.view_layer.update()
        deps_m = bpy.context.evaluated_depsgraph_get()
        for mi, mo in enumerate(active_swap_objs):
            hk = mouth_head_key.get(mo.name)
            p_short = bone_key_to_short.get(hk) if hk else ALL_BONES[0][0]
            sn = f"c_m{mi}"
            mouth_bone_by_mesh[mo.name] = sn
            ALL_BONES.append((sn, p_short, "__MOUTH_SWAP__", mo.name))
            # Compute inward hide vector in Head bone's local charm space (tucks mouth ~10mm into skull!)
            ev_m = mo.evaluated_get(deps_m)
            me_m = ev_m.to_mesh()
            if len(me_m.vertices) > 0 and hk and hk[0] in arm_by_name:
                m_center_w = sum((ev_m.matrix_world @ v.co for v in me_m.vertices), Vector((0, 0, 0))) / len(me_m.vertices)
                m_center_c = M_CHARM @ m_center_w
                arm_h = arm_by_name[hk[0]]
                pb_h = arm_h.pose.bones[hk[1]]
                mw_h = arm_h.matrix_world @ pb_h.matrix
                h_mat_c = Matrix.Translation(M_CHARM @ mw_h.to_translation()) @ (R_YAW @ mw_h.to_3x3().normalized()).to_4x4()
                rel_m = h_mat_c.inverted() @ m_center_c
                inward = -rel_m.normalized() if rel_m.length > 1e-5 else Vector((0.0, 0.0, -1.0))
                hide_dist = min(0.012, max(0.005, rel_m.length * 0.75))
                mouth_hide_offset_local[sn] = inward * hide_dist
            else:
                mouth_hide_offset_local[sn] = Vector((0.0, -0.008, 0.0))
            ev_m.to_mesh_clear()
else:
    ALL_BONES = [("c_b00", None, None, None)]

print(f"[RIG] Kept {len(ALL_BONES)} clean bones under 'boss' (mouth_swap_bones={len(mouth_bone_by_mesh)})!")

def map_bone_to_short(arm_o, orig_bn):
    if arm_o is None or orig_bn is None:
        return ALL_BONES[0][0]
    k = (arm_o.name, orig_bn)
    if k in bone_key_to_short:
        return bone_key_to_short[k]
    b = arm_o.data.bones.get(orig_bn)
    while b is not None:
        if (arm_o.name, b.name) in bone_key_to_short:
            return bone_key_to_short[(arm_o.name, b.name)]
        b = b.parent
    return ALL_BONES[0][0]

# Sample chained animation sequence in exact Stingray orthonormal Charm space!
frames_charm_world = []
frames_local = []
arm_by_name = {a.name: a for a in armatures}
mouth_bone_set = set(mouth_bone_by_mesh.values())

def sample_bone_charm_world(aname, orig_bn):
    if aname is None or aname == "__MOUTH_SWAP__":
        return Matrix.Identity(4)
    arm_o = arm_by_name[aname]
    pb = arm_o.pose.bones[orig_bn]
    mw = arm_o.matrix_world @ pb.matrix
    pos = M_CHARM @ mw.to_translation()
    rot = R_YAW @ mw.to_3x3().normalized()
    return Matrix.Translation(pos) @ rot.to_4x4()

def sample_current_frame_dicts():
    wdict = {}
    for sn, p_sn, an, ob in ALL_BONES:
        if an == "__MOUTH_SWAP__":
            wdict[sn] = wdict[p_sn] if p_sn else Matrix.Identity(4)
        else:
            wdict[sn] = sample_bone_charm_world(an, ob)
    ldict = {}
    for sn, p_sn, an, ob in ALL_BONES:
        if an == "__MOUTH_SWAP__":
            mo = bpy.data.objects.get(ob)
            is_vis = True
            if mo and mo.data and mo.data.shape_keys and len(mo.data.shape_keys.key_blocks) >= 2:
                is_vis = (mo.data.shape_keys.key_blocks[1].value < 0.5)
            pos_m = Vector((0.0, 0.0, 0.0)) if is_vis else mouth_hide_offset_local.get(sn, Vector((0, -0.008, 0)))
            ldict[sn] = (pos_m.copy(), Quaternion((1.0, 0.0, 0.0, 0.0)))
        else:
            ml = wdict[sn] if p_sn is None else (wdict[p_sn].inverted() @ wdict[sn])
            ldict[sn] = (ml.to_translation().copy(), ml.to_quaternion().copy())
    return wdict, ldict

def append_smooth_blend(ld_from, ld_to, n_steps):
    for s in range(1, n_steps + 1):
        u = s / float(n_steps + 1)
        u_sm = u * u * (3.0 - 2.0 * u)
        ld = {}
        for sn, _, _, _ in ALL_BONES:
            pA, qA = ld_from[sn]
            pB, qB = ld_to[sn]
            if sn in mouth_bone_set:
                # Snap expression mouths cleanly at midpoint so hidden mouths never slide across face!
                ld[sn] = (pB.copy() if u >= 0.5 else pA.copy(), Quaternion((1.0, 0.0, 0.0, 0.0)))
            else:
                ld[sn] = (pA.lerp(pB, u_sm), qA.slerp(qB, u_sm))
        frames_local.append(ld)

if use_anim and ALL_BONES[0][2] is not None:
    # Expand clip instances: [(act, ts, te), ...]
    expanded_clips = []
    for act_i, rep_i, ts_i, te_i in ANIM_CLIPS:
        for _ in range(rep_i):
            expanded_clips.append((act_i, ts_i, te_i))

    # Adaptive frame rate (~9 FPS, capped nicely so 10s clips get ~88 smooth frames instead of choppy 25!)
    total_raw_dur = sum(clip_frame_window(a, ts, te)[2] for a, ts, te in expanded_clips)
    target_fps = 9.5 if total_raw_dur <= 6.0 else (8.5 if total_raw_dur <= 12.0 else max(4.5, 110.0 / max(total_raw_dur, 1.0)))
    clip_samples = {}  # (act.name, ts, te) -> (dur, w0_dict, [ldict, ...])
    for act_i, ts_i, te_i in dict.fromkeys(expanded_clips):
        ck = (act_i.name, ts_i, te_i)
        bind_action_exact(act_i)
        f0_i, f1_i, dur_i, _, _ = clip_frame_window(act_i, ts_i, te_i)
        n_per_clip = max(16, min(92, int(round(dur_i * target_fps)) + 1))
        if len(expanded_clips) == 1:
            n_per_clip = max(25, n_per_clip)
        w0_i = None
        lds = []
        for fi in range(n_per_clip):
            fr = f0_i + (f1_i - f0_i) * (fi / float(max(1, n_per_clip - 1)))
            bpy.context.scene.frame_set(int(round(fr)))
            bpy.context.view_layer.update()
            wd, ld = sample_current_frame_dicts()
            if fi == 0:
                w0_i = wd
            lds.append(ld)
        clip_samples[ck] = (dur_i, w0_i, lds)

    # Assemble sequence with smooth cross-clip transitions!
    first_ck = (expanded_clips[0][0].name, expanded_clips[0][1], expanded_clips[0][2])
    frames_charm_world.append(clip_samples[first_ck][1])
    total_dur = 0.0
    for idx_c, (act_i, ts_i, te_i) in enumerate(expanded_clips):
        dur_i, _, lds = clip_samples[(act_i.name, ts_i, te_i)]
        if idx_c > 0:
            prev_ld = frames_local[-1]
            next_ld = lds[0]
            seam_d = max(quat_angle_deg(q0, q1)
                         for sn in prev_ld for _, q0 in [prev_ld[sn]] for _, q1 in [next_ld[sn]])
            if seam_d > 3.0:
                append_smooth_blend(prev_ld, next_ld, 3)
                total_dur += 0.16
        frames_local.extend(lds)
        total_dur += dur_i

    # Check loop seam closure back to frame 0 -> append smooth return frames if needed!
    seam_deg = 0.0
    seam_pos = 0.0
    for sn, _, _, _ in ALL_BONES:
        if sn in mouth_bone_set:
            continue
        p0, q0 = frames_local[0][sn]
        pE, qE = frames_local[-1][sn]
        seam_pos = max(seam_pos, (pE - p0).length)
        seam_deg = max(seam_deg, quat_angle_deg(q0, qE))
    if seam_deg > 2.0 or seam_pos > 0.001:
        append_smooth_blend(frames_local[-1], frames_local[0], 5)
        frames_local.append({sn: (frames_local[0][sn][0].copy(), frames_local[0][sn][1].copy()) for sn in frames_local[0]})
        total_dur += 0.22
    else:
        for sn, _, _, _ in ALL_BONES:
            frames_local[-1][sn] = frames_local[0][sn]
else:
    wdict = {sn: Matrix.Identity(4) for sn, _, _, _ in ALL_BONES}
    frames_charm_world.append(wdict)
    frames_local.append({sn: (Vector((0, 0, 0)), Quaternion((1, 0, 0, 0))) for sn, _, _, _ in ALL_BONES})
    total_dur = 1.0

TOTAL_FRAMES = len(frames_local)
frames_local_ser = [{} for _ in range(TOTAL_FRAMES)]
animated_bones = []
for sn, _, _, _ in ALL_BONES:
    p0, q0 = frames_local[0][sn]
    prev_q = q0.copy()
    max_dp = 0.0
    max_dq = 0.0
    for fi in range(TOTAL_FRAMES):
        pf, qf = frames_local[fi][sn]
        q_use = qf.copy()
        if fi > 0 and prev_q.dot(q_use) < 0.0:
            q_use.negate()
        prev_q = q_use
        max_dp = max(max_dp, (pf - p0).length)
        max_dq = max(max_dq, quat_angle_deg(q0, q_use))
        frames_local_ser[fi][sn] = (
            [round(pf.x, 6), round(pf.y, 6), round(pf.z, 6)],
            [round(q_use.x, 6), round(q_use.y, 6), round(q_use.z, 6), round(q_use.w, 6)],
        )
    if TOTAL_FRAMES > 1 and (max_dp > 1e-5 or max_dq > 0.15 or sn in mouth_bone_set):
        animated_bones.append(sn)

print(f"[ANIM] Sampled {TOTAL_FRAMES} seamless frames ({total_dur:.3f}s, {TOTAL_FRAMES/max(total_dur,0.01):.1f} FPS), animated_bones={len(animated_bones)}/{len(ALL_BONES)}")

# =====================================================================
# STEP 3: Bake Frame-0 Skinned Mesh with Unified Atlas UVs
# =====================================================================
if use_anim:
    bind_action_exact(ANIM_CLIPS[0][0])
bpy.context.scene.frame_set(int(round(f_start)))
# Force all active swapping mouths to full visible shape (target_0 = 0.0) at bake time
# so every expression mouth is baked cleanly at rest and driven by its c_mX bone!
for mname in mouth_bone_by_mesh:
    mo = bpy.data.objects.get(mname)
    if mo and mo.data and mo.data.shape_keys and len(mo.data.shape_keys.key_blocks) >= 2:
        if mo.data.shape_keys.animation_data:
            mo.data.shape_keys.animation_data.action = None
        mo.data.shape_keys.key_blocks[1].value = 0.0
bpy.context.view_layer.update()
deps = bpy.context.evaluated_depsgraph_get()

# Build Face surface BVHTree + smooth vertex normals in Charm space so Mouth_* patches
# inherit exact seamless Face normals (eliminating the dark faceted rim around anime mouths!).
face_bvh = None
face_v_coords = []
face_v_normals = []
face_poly_verts = []
try:
    for src in kept_objs:
        if src.name.lower().startswith("mouth"):
            continue
        f_idxs = {i for i, mm in enumerate(src.data.materials) if mm and "face" in mm.name.lower() and "mouth" not in mm.name.lower() and "eye" not in mm.name.lower()}
        if not f_idxs:
            continue
        ev_f = src.evaluated_get(deps)
        me_f = bpy.data.meshes.new_from_object(ev_f, preserve_all_data_layers=True, depsgraph=deps)
        me_f.transform(M_CHARM @ ev_f.matrix_world)
        v_off = len(face_v_coords)
        cn = [Vector(c.vector).normalized() for c in me_f.corner_normals]
        v_acc = [Vector((0.0, 0.0, 0.0)) for _ in range(len(me_f.vertices))]
        for p in me_f.polygons:
            if p.material_index not in f_idxs:
                continue
            for li in p.loop_indices:
                vi = me_f.loops[li].vertex_index
                v_acc[vi] += cn[li]
            face_poly_verts.append(tuple(v_off + vi for vi in p.vertices))
        for vi, v in enumerate(me_f.vertices):
            face_v_coords.append(v.co.copy())
            vn = v_acc[vi].normalized() if v_acc[vi].length > 1e-6 else v.normal.copy()
            face_v_normals.append(vn)
        bpy.data.meshes.remove(me_f)
    if face_poly_verts:
        face_bvh = BVHTree.FromPolygons(face_v_coords, face_poly_verts)
except Exception as _ex_fb:
    print(f"[MOUTH-NORM] Face BVH setup skipped: {_ex_fb}")

def _interp_face_normal(pt: Vector, fallback_n: Vector) -> Vector:
    loc, f_norm, f_idx, _ = face_bvh.find_nearest(pt)
    if f_idx is None or f_idx >= len(face_poly_verts):
        return fallback_n
    pvs = face_poly_verts[f_idx]
    if len(pvs) >= 3:
        # Fan triangulate polygon & barycentrically interpolate smooth vertex normals
        v0 = face_v_coords[pvs[0]]
        n0 = face_v_normals[pvs[0]]
        best_n = None
        best_err = 1e9
        for ti in range(1, len(pvs) - 1):
            v1, v2 = face_v_coords[pvs[ti]], face_v_coords[pvs[ti + 1]]
            n1, n2 = face_v_normals[pvs[ti]], face_v_normals[pvs[ti + 1]]
            e0 = v1 - v0; e1 = v2 - v0; ep = loc - v0
            d00 = e0.dot(e0); d01 = e0.dot(e1); d11 = e1.dot(e1)
            d20 = ep.dot(e0); d21 = ep.dot(e1)
            denom = d00 * d11 - d01 * d01
            if abs(denom) > 1e-12:
                w1 = (d11 * d20 - d01 * d21) / denom
                w2 = (d00 * d21 - d01 * d20) / denom
                w0 = 1.0 - w1 - w2
                err = max(0.0, -w0) + max(0.0, -w1) + max(0.0, -w2)
                if err < best_err:
                    best_err = err
                    cw0, cw1, cw2 = max(0.0, w0), max(0.0, w1), max(0.0, w2)
                    nn = (n0 * cw0 + n1 * cw1 + n2 * cw2)
                    if nn.length > 1e-6:
                        best_n = nn.normalized()
        if best_n is not None:
            return best_n
    return f_norm.normalized() if f_norm.length > 1e-6 else fallback_n

m_tmp = bpy.data.materials.new("Charm_Atlas_Tmp")
m_tmp_mouth = bpy.data.materials.new("Charm_Mouth_AlphaClip_Tmp") if has_mouth_alphaclip else None
baked_objs = []
for src in kept_objs:
    ev = src.evaluated_get(deps)
    me = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True, depsgraph=deps)
    me.transform(M_CHARM @ ev.matrix_world)

    # Preserve smooth custom normals on every mesh & transfer exact Face normals onto Mouth_* patches!
    for poly in me.polygons:
        poly.use_smooth = True
    orig_cn = [Vector(c.vector).normalized() for c in me.corner_normals]
    if src.name.lower().startswith("mouth") and face_bvh is not None:
        new_cn = []
        dots_before = []
        for li, loop in enumerate(me.loops):
            vco = me.vertices[loop.vertex_index].co
            fn = _interp_face_normal(vco, orig_cn[li])
            dots_before.append(orig_cn[li].dot(fn))
            new_cn.append(tuple(fn))
        me.normals_split_custom_set(new_cn)
        if dots_before:
            print(f"[MOUTH-NORM] Smoothed '{src.name}' normals to Face surface (min_dot {min(dots_before):.3f} -> 1.000)")
    else:
        me.normals_split_custom_set([tuple(n) for n in orig_cn])

    if len(me.uv_layers) == 0:
        me.uv_layers.new(name="UVMap")
    while len(me.uv_layers) > 1:
        me.uv_layers.remove(me.uv_layers[-1])
    me.uv_layers[0].name = "UVMap"
    uv_l = me.uv_layers["UVMap"]
    mat_names = [m.name if m else "__DEFAULT__" for m in me.materials]
    use_mouth_mat = has_mouth_alphaclip and (src.name in mouth_cutout_names)
    rect_tbl = mouth_uv_rects if use_mouth_mat else uv_rects
    fallback_rect = next(iter(rect_tbl.values()))
    for poly in me.polygons:
        mname = mat_names[poly.material_index] if poly.material_index < len(mat_names) else "__DEFAULT__"
        u0, v0, su, sv = rect_tbl.get(mname, fallback_rect)
        for li in poly.loop_indices:
            uv = uv_l.data[li].uv
            uv.x = u0 + (uv.x % 1.0 if (uv.x < 0.0 or uv.x > 1.0) else uv.x) * su
            uv.y = v0 + (uv.y % 1.0 if (uv.y < 0.0 or uv.y > 1.0) else uv.y) * sv

    me.materials.clear()
    me.materials.append(m_tmp_mouth if use_mouth_mat else m_tmp)
    for poly in me.polygons:
        poly.material_index = 0
    for cname in [c.name for c in me.color_attributes]:
        me.color_attributes.remove(me.color_attributes[cname])

    o_new = bpy.data.objects.new(f"Baked_{src.name}", me)
    bpy.context.scene.collection.objects.link(o_new)
    # CRITICAL: clear copied vertex group names & weights BEFORE populating clean c_bXX weights!
    o_new.vertex_groups.clear()
    vg_map = {sn: o_new.vertex_groups.new(name=sn) for sn, _, _, _ in ALL_BONES}

    arm_o, pbone = mesh_drivers[src.name]
    n_verts = len(me.vertices)
    if src.name in mouth_bone_by_mesh:
        # Expression mouth mesh -> 100% bound to its dedicated c_mX child bone under Head!
        vg_map[mouth_bone_by_mesh[src.name]].add(list(range(n_verts)), 1.0, "REPLACE")
    elif (not use_anim) or arm_o is None or ALL_BONES[0][2] is None:
        vg_map[ALL_BONES[0][0]].add(list(range(n_verts)), 1.0, "REPLACE")
    elif pbone is not None:
        sn = map_bone_to_short(arm_o, pbone)
        vg_map[sn].add(list(range(n_verts)), 1.0, "REPLACE")
    else:
        src_vgs = [g.name for g in src.vertex_groups]
        if len(src.data.vertices) == n_verts and len(src_vgs) > 0:
            for vi, sv in enumerate(src.data.vertices):
                acc = {}
                for g in sv.groups:
                    if g.weight <= 1e-5 or g.group >= len(src_vgs):
                        continue
                    sn = map_bone_to_short(arm_o, src_vgs[g.group])
                    acc[sn] = acc.get(sn, 0.0) + g.weight
                if not acc:
                    acc = {ALL_BONES[0][0]: 1.0}
                items = sorted(acc.items(), key=lambda x: -x[1])[:4]
                tot = sum(w for _, w in items)
                for sn, w in items:
                    vg_map[sn].add([vi], w / tot, "REPLACE")
        else:
            vg_map[ALL_BONES[0][0]].add(list(range(n_verts)), 1.0, "REPLACE")
    baked_objs.append(o_new)

for o in list(bpy.data.objects):
    if o not in baked_objs:
        bpy.data.objects.remove(o, do_unlink=True)

# Ensure a Body object is active before join so material slot 0 = Body, slot 1 = Mouth AlphaClip!
body_first = next((o for o in baked_objs if o.data.materials and o.data.materials[0] == m_tmp), baked_objs[0])
bpy.ops.object.select_all(action="DESELECT")
for o in baked_objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = body_first
if len(baked_objs) > 1:
    bpy.ops.object.join()
charm = bpy.context.active_object
charm.name = "Compiled_Charm"

while len(charm.data.uv_layers) < 3:
    nu = charm.data.uv_layers.new(name=f"UVMap.{len(charm.data.uv_layers):03d}")
    src_uv = charm.data.uv_layers[0].data
    for li in range(len(nu.data)):
        nu.data[li].uv = src_uv[li].uv
vc = charm.data.color_attributes.new(name="VertexColors", type="FLOAT_COLOR", domain="CORNER")
vc.data.foreach_set("color", [1.0, 1.0, 1.0, 1.0] * len(vc.data))

# =====================================================================
# STEP 4: Inject into Vanilla IronSight Template (0xf9f37dcce764fad6)
#         Directly from HD2 vanilla data (ZERO external mod dependency!)
# =====================================================================
TEMPLATE_UID = 0xf9f37dcce764fad6
STUDIO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VANILLA_TEMPLATE_ARC = STUDIO_ROOT / "assets" / "vanilla_template" / "9ba626afa44a3aa3"
assert VANILLA_TEMPLATE_ARC.exists(), f"Missing vanilla template archive {VANILLA_TEMPLATE_ARC}"

bpy.context.preferences.addons["HD2SDK-AQ-Edition"].preferences.ImportStatic = True
bpy.ops.helldiver2.patches_unloadall()
bpy.ops.helldiver2.archive_unloadall()
assert "FINISHED" in bpy.ops.helldiver2.archive_import(filepath=str(VANILLA_TEMPLATE_ARC))

s = bpy.context.scene.Hd2ToolPanelSettings
s.IndependentPackagingMode = False
s.GenerateRandomTextureIDs = True
s.AutoLods = False
s.ImportLods = True
s.ImportGroup0 = True
s.ImportCulling = False
s.RemoveGoreMeshes = False
s.IsChangeOutPath = True
s.NewPatchOutPath = str(RAW_DIR)
s.IsRenamePatch = True
s.NewPatchName = "9ba626afa44a3aa3.patch_0"

assert "FINISHED" in bpy.ops.helldiver2.archive_createpatch()

before_ids = {int(e.FileID) for e in tm.ActivePatch.TocEntries if int(e.TypeID) == MaterialID}
assert "FINISHED" in bpy.ops.helldiver2.material_add(selected_material="advanced_default")
after_ids = {int(e.FileID) for e in tm.ActivePatch.TocEntries if int(e.TypeID) == MaterialID}
charm_mid = next(iter(after_ids - before_ids))

entry_m = tm.GetEntry(charm_mid, MaterialID)
if not entry_m.IsLoaded:
    entry_m.Load(False, False)
md = entry_m.LoadedData
for sv in md.ShaderVariables:
    nm = getattr(sv, "name", "")
    if nm == "EmissiveIntensity": sv.values = [0.0]
    elif nm == "EmissiveColor":   sv.values = [0.0, 0.0, 0.0]
    elif nm == "TintMaskColor":   sv.values = [1.0, 1.0, 1.0]
    elif nm == "SubsurfaceIntensity": sv.values = [0.0]
    elif nm == "SubsurfaceDiffusion": sv.values = [0.5]
    elif nm == "MicroAoIntensity": sv.values = [0.05]
    elif nm == "ClearcoatIntensity": sv.values = [0.0]

md.DEV_DDSPaths[2] = str(DDS_DIR / "charm_nar.dds")
md.DEV_DDSPaths[3] = str(DDS_DIR / "charm_metal.dds")
md.DEV_DDSPaths[5] = str(DDS_DIR / "charm_color.dds")
assert "FINISHED" in bpy.ops.helldiver2.material_save(object_id=str(charm_mid))

entry_m.Load(False, False)
md2 = entry_m.LoadedData
tex_ids = {}
for sidx, target_unk, tag in [(2, 24307606, "nar"), (3, 24307606, "metal"), (5, 2781654951, "color")]:
    tid = int(md2.TexIDs[sidx])
    te = tm.ActivePatch.GetEntry(tid, TextureID)
    assert te is not None
    te.Load(False, False)
    te.LoadedData.UnkID = target_unk
    te.Save()
    tex_ids[tag] = tid

charm_mat_obj = bpy.data.materials.get(str(charm_mid)) or bpy.data.materials.new(str(charm_mid))

# Optional Material 1: TRUE alpha-cutout shader (`alphaclip`, 448B, 0B GPU) exclusively for Mouth_* decals!
mouth_mid = None
mouth_mat_obj = None
if has_mouth_alphaclip:
    before_m = {int(e.FileID) for e in tm.ActivePatch.TocEntries if int(e.TypeID) == MaterialID}
    assert "FINISHED" in bpy.ops.helldiver2.material_add(selected_material="alphaclip")
    after_m = {int(e.FileID) for e in tm.ActivePatch.TocEntries if int(e.TypeID) == MaterialID}
    mouth_mid = next(iter(after_m - before_m))

    entry_ac = tm.GetEntry(mouth_mid, MaterialID)
    if not entry_ac.IsLoaded:
        entry_ac.Load(False, False)
    md_ac = entry_ac.LoadedData
    for sv in md_ac.ShaderVariables:
        nm = getattr(sv, "name", "")
        if nm == "OpacityThreshold":     sv.values = [0.35]
        elif nm == "DirtGlobalAmount":   sv.values = [0.0]
        elif nm == "DirtAoCoverage":     sv.values = [0.0]
        elif nm == "WeatheringCoverage": sv.values = [0.0]
        elif nm == "WeatheringMasking":  sv.values = [0.0]

    md_ac.DEV_DDSPaths[0] = str(DDS_DIR / "mouth_nar.dds")
    md_ac.DEV_DDSPaths[1] = str(DDS_DIR / "mouth_mask.dds")
    md_ac.DEV_DDSPaths[2] = str(DDS_DIR / "mouth_color.dds")
    assert "FINISHED" in bpy.ops.helldiver2.material_save(object_id=str(mouth_mid))

    entry_ac.Load(False, False)
    md_ac2 = entry_ac.LoadedData
    for sidx, target_unk, tag in [(0, 24307606, "mouth_nar"), (1, 164579826, "mouth_mask"), (2, 4133269736, "mouth_color")]:
        tid = int(md_ac2.TexIDs[sidx])
        te = tm.ActivePatch.GetEntry(tid, TextureID)
        assert te is not None
        te.Load(False, False)
        te.LoadedData.UnkID = target_unk
        te.Save()
        tex_ids[tag] = tid

    mouth_mat_obj = bpy.data.materials.get(str(mouth_mid)) or bpy.data.materials.new(str(mouth_mid))
    print(f"[MAT] Created dedicated transparent alphaclip Mouth material 0x{mouth_mid:016x} (ZERO opaque sticker card!)")

assert "FINISHED" in bpy.ops.helldiver2.archive_mesh_import(object_id=str(TEMPLATE_UID))
arm_tpl = next(o for o in bpy.data.objects if o.type == "ARMATURE")
orig_meshes = [o for o in bpy.data.objects if o.type == "MESH" and o != charm and o.get("Z_ObjectID") == str(TEMPLATE_UID)]
orig_meshes.sort(key=lambda o: int(o.get("BoneInfoIndex", 99)))

M_boss_w = arm_tpl.matrix_world @ arm_tpl.data.bones["boss"].matrix_local
M_arm_inv = arm_tpl.matrix_world.inverted()
f0_world = frames_charm_world[0]

bpy.ops.object.select_all(action="DESELECT")
arm_tpl.select_set(True)
bpy.context.view_layer.objects.active = arm_tpl
bpy.ops.object.mode_set(mode="EDIT")
eb_boss = arm_tpl.data.edit_bones["boss"]
for sn, p_sn, _, _ in ALL_BONES:
    eb = arm_tpl.data.edit_bones.new(sn)
    eb.parent = arm_tpl.data.edit_bones[p_sn] if p_sn else eb_boss
    eb.head = Vector((0.0, 0.0, 0.0))
    eb.tail = Vector((0.0, 0.008, 0.0))
    eb.matrix = M_arm_inv @ (M_boss_w @ f0_world[sn])
bpy.ops.object.mode_set(mode="OBJECT")

for orig in orig_meshes:
    bi = int(orig.get("BoneInfoIndex", -1))
    M_to_orig = orig.matrix_world.inverted() @ M_boss_w
    orig_uv_names = [u.name for u in orig.data.uv_layers] or ["UVMap", "UVMap.001", "UVMap.002"]
    vc_name = orig.data.color_attributes[0].name if len(orig.data.color_attributes) > 0 else "Col"

    if bi == 3:
        me_s = bpy.data.meshes.new(orig.name + "_micro")
        vs = [M_to_orig @ Vector((0, 0, 0.001)), M_to_orig @ Vector((0.0001, 0, 0.001)), M_to_orig @ Vector((0, 0.0001, 0.001))]
        me_s.from_pydata(vs, [], [(0, 1, 2)])
        me_s.materials.append(charm_mat_obj)
        for uname in orig_uv_names:
            me_s.uv_layers.new(name=uname)
        vcs = me_s.color_attributes.new(name=vc_name, type="FLOAT_COLOR", domain="CORNER")
        vcs.data.foreach_set("color", [1.0, 1.0, 1.0, 1.0] * len(vcs.data))
        orig.data = me_s
        orig.vertex_groups.clear()
        orig.vertex_groups.new(name="boss").add([0, 1, 2], 1.0, "REPLACE")
    else:
        me_c = charm.data.copy()
        me_c.transform(M_to_orig)
        while len(me_c.uv_layers) > 1:
            me_c.uv_layers.remove(me_c.uv_layers[-1])
        me_c.uv_layers[0].name = orig_uv_names[0]
        for uname in orig_uv_names[1:]:
            nu = me_c.uv_layers.new(name=uname)
            for li in range(len(nu.data)):
                nu.data[li].uv = me_c.uv_layers[0].data[li].uv
        me_c.color_attributes[0].name = vc_name
        # Remap material slots IN-PLACE (never call .materials.clear() which resets poly.material_index to 0!)
        if has_mouth_alphaclip and mouth_mat_obj is not None and len(me_c.materials) >= 2:
            for si in range(len(me_c.materials)):
                me_c.materials[si] = mouth_mat_obj if (me_c.materials[si] == m_tmp_mouth) else charm_mat_obj
        else:
            me_c.materials.clear()
            me_c.materials.append(charm_mat_obj)
            for p in me_c.polygons:
                p.material_index = 0
        orig.data = me_c
        orig.vertex_groups.clear()
        for src_vg in charm.vertex_groups:
            orig.vertex_groups.new(name=src_vg.name)
        for vi, sv in enumerate(charm.data.vertices):
            for g in sv.groups:
                if g.weight > 1e-5:
                    bn = charm.vertex_groups[g.group].name
                    orig.vertex_groups[bn].add([vi], g.weight, "REPLACE")
    am = next((m for m in orig.modifiers if m.type == "ARMATURE"), None)
    if am is None:
        am = orig.modifiers.new(name="Armature", type="ARMATURE")
    am.object = arm_tpl

verts_final = len(charm.data.vertices)
polys_final = len(charm.data.polygons)
bpy.data.objects.remove(charm, do_unlink=True)

bpy.ops.object.select_all(action="DESELECT")
for o in orig_meshes:
    o.select_set(True)
bpy.context.view_layer.objects.active = orig_meshes[0]
assert "FINISHED" in bpy.ops.helldiver2.archive_mesh_batchsave()

tm.ActivePatch.UpdateTypes()
assert "FINISHED" in bpy.ops.helldiver2.archive_export()
print("[EXPORT] Saved compiled Stingray raw_patch!")

# Render FK Verification Preview (Frame 0 vs Mid-Animation side-by-side!)
vis_o = orig_meshes[0]
for o in orig_meshes:
    o.hide_render = (o != vis_o)
mp = bpy.data.materials.new("FKPrevMat")
mp.use_nodes = True
nt = mp.node_tree; nt.nodes.clear()
no = nt.nodes.new("ShaderNodeOutputMaterial")
nb = nt.nodes.new("ShaderNodeBsdfPrincipled")
nb.inputs["Roughness"].default_value = 0.78
ntx = nt.nodes.new("ShaderNodeTexImage")
ntx.image = bpy.data.images.load(str(ATLAS_PREV))
nt.links.new(ntx.outputs["Color"], nb.inputs["Base Color"])
nt.links.new(nb.outputs["BSDF"], no.inputs["Surface"])
# Replace material slots IN-PLACE on vis_o so Mouth polygons keep material_index == 1!
if has_mouth_alphaclip and MOUTH_ATLAS_PREV.exists() and len(vis_o.data.materials) >= 2:
    mp_m = bpy.data.materials.new("FKPrevMouthMat")
    mp_m.use_nodes = True
    ntm = mp_m.node_tree; ntm.nodes.clear()
    nom = ntm.nodes.new("ShaderNodeOutputMaterial")
    nbm = ntm.nodes.new("ShaderNodeBsdfPrincipled")
    nbm.inputs["Roughness"].default_value = 0.80
    ntxm = ntm.nodes.new("ShaderNodeTexImage")
    ntxm.image = bpy.data.images.load(str(MOUTH_ATLAS_PREV))
    ntm.links.new(ntxm.outputs["Color"], nbm.inputs["Base Color"])
    ntm.links.new(ntxm.outputs["Alpha"], nbm.inputs["Alpha"])
    ntm.links.new(nbm.outputs["BSDF"], nom.inputs["Surface"])
    for si in range(len(vis_o.data.materials)):
        vis_o.data.materials[si] = mp_m if (vis_o.data.materials[si] == mouth_mat_obj) else mp
else:
    vis_o.data.materials.clear()
    vis_o.data.materials.append(mp)

if len(animated_bones) > 0 and TOTAL_FRAMES > 2:
    # Apply Frame-0 poses on left clone too (so hidden swapping mouths at Frame 0 tuck cleanly inside head!)
    fr0 = frames_local_ser[0]
    for sn in animated_bones:
        pb = arm_tpl.pose.bones.get(sn)
        if not pb: continue
        p, q = fr0[sn]
        anim_l = Matrix.Translation(Vector(p)) @ Quaternion((q[3], q[0], q[1], q[2])).to_matrix().to_4x4()
        rest_l = (pb.parent.bone.matrix_local.inverted() @ pb.bone.matrix_local) if pb.parent else pb.bone.matrix_local
        pb.matrix_basis = rest_l.inverted() @ anim_l

    arm2 = arm_tpl.copy(); arm2.data = arm_tpl.data.copy()
    vis2 = vis_o.copy(); vis2.data = vis_o.data.copy()
    bpy.context.scene.collection.objects.link(arm2)
    bpy.context.scene.collection.objects.link(vis2)
    vis2.parent = arm2
    for m in vis2.modifiers:
        if m.type == "ARMATURE":
            m.object = arm2
    arm2.location.x += HEIGHT_M * 1.25
    mid_fi = TOTAL_FRAMES // 2
    fr_mid = frames_local_ser[mid_fi]
    for sn in animated_bones:
        pb = arm2.pose.bones.get(sn)
        if not pb: continue
        p, q = fr_mid[sn]
        anim_l = Matrix.Translation(Vector(p)) @ Quaternion((q[3], q[0], q[1], q[2])).to_matrix().to_4x4()
        rest_l = (pb.parent.bone.matrix_local.inverted() @ pb.bone.matrix_local) if pb.parent else pb.bone.matrix_local
        pb.matrix_basis = rest_l.inverted() @ anim_l
    cam_cx = HEIGHT_M * 0.625
    res_x, res_y = 768, 432
else:
    cam_cx = 0.0
    res_x, res_y = 512, 512

bpy.context.view_layer.update()
sc = bpy.context.scene
world = bpy.data.worlds.new("W"); sc.world = world; world.use_nodes = True
world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.14, 0.16, 0.20, 1.0)
world.node_tree.nodes["Background"].inputs["Strength"].default_value = 1.35
sun_d = bpy.data.lights.new("Sun", type="SUN"); sun_d.energy = 2.4
sun = bpy.data.objects.new("Sun", sun_d); sc.collection.objects.link(sun)
sun.rotation_euler = (math.radians(38), math.radians(12), math.radians(-35))
cam_d = bpy.data.cameras.new("Cam"); cam_d.lens = 50
cam = bpy.data.objects.new("Cam", cam_d); sc.collection.objects.link(cam); sc.camera = cam
sc.render.engine = "CYCLES"; sc.cycles.device = "CPU"; sc.cycles.samples = 16; sc.cycles.use_denoising = True
sc.render.resolution_x = res_x; sc.render.resolution_y = res_y
sc.view_settings.view_transform = "Standard"
target = Vector((cam_cx, 0.0, HEIGHT_M * 0.56))
cam.location = Vector((cam_cx, -HEIGHT_M * 3.0, HEIGHT_M * 0.85))
cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
sc.render.filepath = str(FK_VERIFY)
bpy.ops.render.render(write_still=True)

def _rel_to_studio(p: pathlib.Path) -> str:
    try:
        return p.resolve().relative_to(STUDIO_ROOT.resolve()).as_posix()
    except Exception:
        return p.name

clip_data = {
    "duration": round(total_dur, 6),
    "num_frames": TOTAL_FRAMES,
    "template_uid": f"0x{TEMPLATE_UID:016x}",
    "charm_mid": f"0x{charm_mid:016x}",
    "mouth_mid": f"0x{mouth_mid:016x}" if mouth_mid is not None else None,
    "tex_ids": {k: f"0x{v:016x}" for k, v in tex_ids.items()},
    "boss_rest_pos": [round(x, 6) for x in M_boss_w.to_translation()],
    "verts": verts_final,
    "polys": polys_final,
    "all_bones": [b[0] for b in ALL_BONES],
    "animated_bones": animated_bones,
    "frames": [
        {bn: frames_local_ser[fi][bn] for bn in animated_bones}
        for fi in range(TOTAL_FRAMES)
    ],
    "fk_verify_png": _rel_to_studio(FK_VERIFY),
    "atlas_preview_png": _rel_to_studio(ATLAS_PREV),
}
CLIP_JSON.write_text(json.dumps(clip_data, indent=1), encoding="utf-8")
print(f"[DONE COMPILE] verts={verts_final} bones={len(ALL_BONES)} anim_bones={len(animated_bones)} frames={TOTAL_FRAMES}")

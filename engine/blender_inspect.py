"""blender_inspect.py -
Universal headless Blender inspector for ANY .glb / .gltf / .fbx model.
Usage:
  blender.exe --background --python blender_inspect.py -- <model_path> <out_json> <out_preview_png>
Outputs JSON:
  {
    "model_path": ...,
    "meshes": [{"name": ..., "verts": int, "polys": int, "materials": [...], "default_keep": bool, "reason": str}],
    "animations": [{"name": ..., "start": float, "end": float, "duration": float, "fps": float}],
    "has_armature": bool,
    "bone_count": int,
    "preview_png": ...
  }
"""
import json, math, os, pathlib, sys
import bpy
from mathutils import Vector

argv = sys.argv
args = argv[argv.index("--") + 1:] if "--" in argv else []
assert len(args) >= 3, "Expected: <model_path> <out_json> <out_preview_png> [out_preview_glb]"
MODEL_PATH = pathlib.Path(args[0])
OUT_JSON   = pathlib.Path(args[1])
OUT_PNG    = pathlib.Path(args[2])
OUT_GLB    = pathlib.Path(args[3]) if len(args) >= 4 else None

# Clear scene cleanly without unloading addons
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o, do_unlink=True)
for col in (bpy.data.meshes, bpy.data.armatures, bpy.data.materials, bpy.data.images, bpy.data.actions):
    for d in list(col):
        try:
            col.remove(d)
        except Exception:
            pass

ext = MODEL_PATH.suffix.lower()
if ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=str(MODEL_PATH))
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=str(MODEL_PATH))
elif ext == ".obj":
    bpy.ops.wm.obj_import(filepath=str(MODEL_PATH))
else:
    raise RuntimeError(f"Unsupported 3D format: {ext} (supported: .glb, .gltf, .fbx, .obj)")

armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]
total_bones = sum(len(a.data.bones) for a in armatures)

# Collect animations (identify which actions actually drive armatures vs root-only helpers!)
arm_names = {a.name for a in armatures}
fps = float(bpy.context.scene.render.fps or 24.0)
anims = []
seen_acts = set()
for act in sorted(bpy.data.actions, key=lambda a: a.name):
    if act.name in seen_acts:
        continue
    seen_acts.add(act.name)
    f0, f1 = float(act.frame_range[0]), float(act.frame_range[1])
    dur = max(0.0, (f1 - f0) / fps)
    slots = list(getattr(act, "slots", []))
    slot_objs = [s.name_display for s in slots if s.target_id_type == "OBJECT"]
    has_arm = (not slots) or any(sn in arm_names for sn in slot_objs)
    anims.append({
        "name": act.name,
        "start": round(f0, 2),
        "end": round(f1, 2),
        "duration": round(dur, 3),
        "fps": fps,
        "has_armature": has_arm,
    })
# Sort armature-driving animations first so root-only helpers sink to the bottom!
anims.sort(key=lambda a: (not a["has_armature"], a["name"].lower()))

# Helper: smart default mesh keep/hide heuristic (still 100% overridable in UI!)
mesh_objs = sorted([o for o in bpy.data.objects if o.type == "MESH"], key=lambda o: -len(o.data.vertices))
mouth_objs = [o for o in mesh_objs if o.name.lower().startswith("mouth_")]
# If multiple Mouth_* exist, pick one default (prefer Mouth_402 or first)
default_mouth = None
if mouth_objs:
    for mo in mouth_objs:
        if "402" in mo.name or "default" in mo.name.lower() or "normal" in mo.name.lower():
            default_mouth = mo.name
            break
    if not default_mouth:
        default_mouth = mouth_objs[0].name

HIDE_TOKENS = ("icosphere", "weapon", "gun", "rifle", "bullet", "collision", "collider", "hitbox", "shadow", "camera", "light", "plane_bg")

# Detect alternate costume/form bodies (e.g. CH0187_A_Body vs CH0187_B_Body, or *_Machine when *_Body exists)
import re
all_lower_names = [o.name.lower() for o in mesh_objs]
has_a_body = any(re.search(r"_a_body(\.\d+)?$", n) for n in all_lower_names)
has_char_body = any("body" in n for n in all_lower_names)

meshes_info = []
kept_for_preview = []
for o in mesh_objs:
    nl = o.name.lower()
    mats = [m.name for m in o.data.materials if m]
    keep = True
    reason = ""
    if len(o.data.vertices) < 3:
        keep = False; reason = "empty"
    elif any(tok in nl for tok in HIDE_TOKENS):
        keep = False; reason = "helper/weapon"
    elif nl.startswith("mouth_") and o.name != default_mouth:
        keep = False; reason = "alt mouth"
    elif has_a_body and re.search(r"_[b-z]_body(\.\d+)?$", nl):
        keep = False; reason = "alt body"
    elif has_char_body and re.search(r"_machine(\.\d+)?$", nl):
        keep = False; reason = "alt form"
    meshes_info.append({
        "name": o.name,
        "verts": len(o.data.vertices),
        "polys": len(o.data.polygons),
        "materials": mats,
        "default_keep": keep,
        "reason": reason,
    })
    if keep:
        kept_for_preview.append(o)

if not kept_for_preview and mesh_objs:
    kept_for_preview = [mesh_objs[0]]
    meshes_info[0]["default_keep"] = True

# Prepare interactive 3D preview GLB!
# Fast-path: if input is already .glb, copy it in 0.01s (instant, preserves exact textures & all animations).
# For .fbx / .obj / .gltf: export clean GLB from Blender with blender_mesh_name tags.
import shutil
glb_exported = False
if OUT_GLB is not None:
    OUT_GLB.parent.mkdir(parents=True, exist_ok=True)
    if ext == ".glb":
        shutil.copy2(MODEL_PATH, OUT_GLB)
        glb_exported = OUT_GLB.exists() and OUT_GLB.stat().st_size > 256
    else:
        for o in mesh_objs:
            o.hide_viewport = False
            o.hide_render = False
            o["blender_mesh_name"] = o.name
            if o.data:
                o.data["blender_mesh_name"] = o.name
        for kw in (
            dict(export_format='GLB', export_extras=True, export_materials='EXPORT',
                 export_skins=True, export_animations=True, export_force_sampling=False,
                 export_optimize_animation_size=False, export_cameras=False, export_lights=False),
            dict(export_format='GLB', export_extras=True, export_materials='EXPORT',
                 export_skins=True, export_animations=False, export_cameras=False, export_lights=False),
            dict(export_format='GLB', export_extras=True, export_materials='EXPORT',
                 export_skins=False, export_animations=False, export_cameras=False, export_lights=False),
        ):
            try:
                bpy.ops.export_scene.gltf(filepath=str(OUT_GLB), **kw)
                if OUT_GLB.exists() and OUT_GLB.stat().st_size > 256:
                    glb_exported = True
                    break
            except Exception as ex:
                print(f"[INSPECT] glTF preview retry: {ex}")
    print(f"[INSPECT] 3D preview GLB: {'OK ' + str(round(OUT_GLB.stat().st_size/1024, 1)) + ' KB' if glb_exported else 'FAILED'}")

# Fallback 2D render ONLY if 3D GLB preview was not created (keeps inspect super fast!)
if not glb_exported:
    for o in mesh_objs:
        o.hide_render = (o not in kept_for_preview)

    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    pts = []
    for o in kept_for_preview:
        eo = o.evaluated_get(deps)
        me = eo.to_mesh()
        pts.extend([eo.matrix_world @ v.co for v in me.vertices])
        eo.to_mesh_clear()

    if pts:
        x0, x1 = min(p.x for p in pts), max(p.x for p in pts)
        y0, y1 = min(p.y for p in pts), max(p.y for p in pts)
        z0, z1 = min(p.z for p in pts), max(p.z for p in pts)
        center = Vector(((x0 + x1) * 0.5, (y0 + y1) * 0.5, (z0 + z1) * 0.5))
        size = max(x1 - x0, y1 - y0, z1 - z0, 0.05)

        sc = bpy.context.scene
        world = bpy.data.worlds.new("PrevW"); sc.world = world; world.use_nodes = True
        world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.12, 0.14, 0.18, 1.0)
        world.node_tree.nodes["Background"].inputs["Strength"].default_value = 1.4
        sun_d = bpy.data.lights.new("Sun", type='SUN'); sun_d.energy = 2.6
        sun = bpy.data.objects.new("Sun", sun_d); sc.collection.objects.link(sun)
        sun.rotation_euler = (math.radians(40), math.radians(15), math.radians(-30))
        fill_d = bpy.data.lights.new("Fill", type='SUN'); fill_d.energy = 1.1
        fill = bpy.data.objects.new("Fill", fill_d); sc.collection.objects.link(fill)
        fill.rotation_euler = (math.radians(20), math.radians(-20), math.radians(145))

        cam_d = bpy.data.cameras.new("Cam"); cam_d.lens = 50
        cam = bpy.data.objects.new("Cam", cam_d); sc.collection.objects.link(cam); sc.camera = cam
        cam.location = center + Vector((size * 0.45, -size * 1.95, size * 0.25))
        cam.rotation_euler = (center - cam.location).to_track_quat('-Z', 'Y').to_euler()

        sc.render.engine = 'CYCLES'
        sc.cycles.device = 'CPU'
        sc.cycles.samples = 16
        sc.cycles.use_denoising = True
        sc.render.resolution_x = 480
        sc.render.resolution_y = 480
        sc.view_settings.view_transform = 'Standard'
        OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
        sc.render.filepath = str(OUT_PNG)
        bpy.ops.render.render(write_still=True)

_studio_root = pathlib.Path(__file__).resolve().parent.parent
def _rel(p: pathlib.Path) -> str:
    try:
        return p.resolve().relative_to(_studio_root.resolve()).as_posix()
    except Exception:
        return str(p)

res = {
    "model_path": str(MODEL_PATH),
    "model_name": MODEL_PATH.name,
    "meshes": meshes_info,
    "animations": anims,
    "has_armature": len(armatures) > 0,
    "armature_count": len(armatures),
    "bone_count": total_bones,
    "preview_png": _rel(OUT_PNG) if OUT_PNG.exists() else "",
    "preview_glb": _rel(OUT_GLB) if (OUT_GLB and glb_exported) else "",
}
OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
OUT_JSON.write_text(json.dumps(res, indent=2), encoding="utf-8")
print(f"[INSPECT OK] meshes={len(meshes_info)} anims={len(anims)} bones={total_bones}")

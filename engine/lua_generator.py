"""lua_generator.py -
Generates the multi-charm Chef Shared Loader >= 1.4.0 Lua addon for
HD2 Weapon Charm Studio (v3.2.0 — CLEAN F9 MENU · INSTANT PER-GUN AUTO-SAVE!).

Key v3.2.0 UX upgrades:
  - Streamlined F9 menu (~12 visible rows, zero clutter, zero duplicate offset/class sliders!)
  - Instant Auto-Save per specific gun: adjusting Charm, Show, Size, Left/Right, Back/Forward,
    Down/Up, or Rotate Yaw immediately updates AND auto-saves for the exact gun in your hands!
  - Switching weapons automatically updates the F9 sliders to that gun's saved settings.
  - Rarely used controls (Tilt Pitch/Roll, Reset Gun, Copy To All Guns, Weapon Group toggles)
    are neatly folded (`fold = true`) and accompanied by helpful bottom-bar `hint` text.
  - Uses `chef.camera()` + aim alignment (`pick_held_gun`) for rock-solid held-gun tracking.
  - Applies transforms to child node (`optics_ironsight` / `FbxAxisSystem_ConvertNode` / `boss`)
    every frame so Stingray's World.link_unit never overrides position/scale.
"""
import json, pathlib

SKIP_WEPS = {"a32621e3bde13379", "03f31caf3a7d8f4e"}

SECONDARY_HINTS = ("pistol", "revolver", "redeemer", "peacemaker", "senator", "verdict", "bushwhacker", "dagger", "crisper", "loyalist", "ultimatum", "sidearm", "stim")
SUPPORT_HINTS   = ("machine_gun", "mg_", "mgx", "stalwart", "hmg", "autocannon", "railgun", "flamethrower", "laser_cannon", "quasar", "recoilless", "spear", "speargun", "eat", "commando", "airburst", "wasp", "sterilizer", "arc_thrower", "grenade_launcher", "anti_materiel", "amr", "support")


def _fmt_num(v: float) -> str:
    s = f"{v:.5f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _lua_str(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ") + "'"


def _guess_class_from_map(info: dict) -> str:
    sc = (info.get("scope") or "").lower()
    nm = (info.get("name") or "").lower()
    if sc == "pistol_reflex" or any(h in nm for h in SECONDARY_HINTS):
        return "secondary"
    if sc == "support_holo" or any(h in nm for h in SUPPORT_HINTS):
        return "support"
    return "primary"


def generate_studio_lua(charms: list, wep_map_path: pathlib.Path, addon_path: str = "mods/babi/weapon_charm_studio") -> str:
    assert len(charms) >= 1, "At least 1 compiled charm is required to build a pack!"
    wep_map_raw = json.loads(wep_map_path.read_text(encoding="utf-8")) if wep_map_path.exists() else {}

    wep_lines = []
    for uh, info in sorted(wep_map_raw.items()):
        if uh in SKIP_WEPS:
            continue
        cls = _guess_class_from_map(info)
        safe_nm = info.get("name", "?").replace("'", "")
        wep_lines.append(f"  ['{uh}'] = '{cls}', -- {safe_nm}")
    wep_table_lua = "{\n" + "\n".join(wep_lines) + "\n}"

    charm_blocks = []
    for ch in charms:
        clip = ch["clip"]
        abones = clip.get("animated_bones") or []
        frames = clip.get("frames") or []
        dur = float(clip.get("duration", 1.0))
        nframes = max(1, int(clip.get("num_frames", len(frames) or 1)))
        nseg = max(1, nframes - 1)
        bones_lua = "{" + ",".join(_lua_str(b) for b in abones) + "}"
        flines = []
        if abones and frames:
            for fr in frames:
                vals = []
                for bn in abones:
                    p, q = fr[bn]
                    vals.extend([
                        _fmt_num(p[0]), _fmt_num(p[1]), _fmt_num(p[2]),
                        _fmt_num(q[0]), _fmt_num(q[1]), _fmt_num(q[2]), _fmt_num(q[3]),
                    ])
                flines.append("      {" + ",".join(vals) + "},")
        frames_lua = "{\n" + "\n".join(flines) + "\n    }" if flines else "{}"
        charm_blocks.append(
            f"  {{\n"
            f"    id = {_lua_str(ch['id'])},\n"
            f"    name = {_lua_str(ch['name'])},\n"
            f"    unit_hex = {_lua_str(ch['unit_hex'])},\n"
            f"    duration = {dur:.6f},\n"
            f"    nseg = {nseg},\n"
            f"    bones = {bones_lua},\n"
            f"    frames = {frames_lua},\n"
            f"  }},"
        )
    charms_lua = "{\n" + "\n".join(charm_blocks) + "\n}"

    return f"""-- HD2-Addon: {addon_path}
-- HD2-Requires: chef-shared-loader >= 1.4.0
-- HD2-Keep-On-Crash: yes
-- HD2 Weapon Charm Studio (v3.2.0 — CLEAN F9 MENU · INSTANT PER-GUN AUTO-SAVE!)
-- Works on ALL Primary, Secondary & Support guns (left-side snug mount by default).

local chef = ...
local M = {{ version = '3.2.4' }}

local PRESET_STORE = 'weapon_charm_studio_presets_v31'

local CHARMS = {charms_lua}
local N_CHARMS = #CHARMS
local CHARM_NAMES = {{}}
local CHARM_OVERRIDE_CHOICES = {{ 'Use Default' }}
local CHARM_IDX_BY_ID = {{}}
for i = 1, N_CHARMS do
  CHARM_NAMES[i] = CHARMS[i].name
  CHARM_OVERRIDE_CHOICES[i + 1] = CHARMS[i].name
  CHARM_IDX_BY_ID[CHARMS[i].id] = i
end

-- Left-side snug default templates per weapon group (used for any gun not customized yet)
local CLASSES = {{
  {{
    key = 'primary',
    def = {{ scale = 95, x = -46, y = 15, z = -26, yaw = 0, pitch = 0, roll = 0, charm_id = '' }},
    no_optic_dy = 90, no_optic_dz = 145,
  }},
  {{
    key = 'secondary',
    def = {{ scale = 75, x = -32, y = -5, z = -18, yaw = 0, pitch = 0, roll = 0, charm_id = '' }},
    no_optic_dy = 80, no_optic_dz = 120,
  }},
  {{
    key = 'support',
    def = {{ scale = 105, x = -62, y = 25, z = -28, yaw = 0, pitch = 0, roll = 0, charm_id = '' }},
    no_optic_dy = 130, no_optic_dz = 165,
  }},
}}

local CLASS_BY_KEY = {{}}
for i = 1, #CLASSES do
  CLASS_BY_KEY[CLASSES[i].key] = CLASSES[i]
end

local KNOWN_WEAPONS = {wep_table_lua}

local EXCLUDE_BONES = {{
  'Spine', 'spine', 'Pelvis', 'pelvis', 'Bip001', 'L_thigh', 'l_thigh',
  'turret', 'rotator', 'gunhousing', 'IK_left_turret', 'wheel_fl', 'chassis',
  'drone_flamethrower', 'drone_gas_projector',
  'optics_reddot', 'optics_midpower_scope', 'optics_highpower_scope', 'optics_ironsight',
  'optics_small_reddot_01', 'optics_railgun',
}}

local SECONDARY_BONES = {{
  'slide', 'slide_lock', 'cylinder', 'cylinder_swivel', 'eject_rod', 'hammer',
}}

local SUPPORT_BONES = {{
  'bipod', 'bipod_leg_l', 'bipod_leg_r', 'feed_tray', 'feed_tray_cover',
  'loading_tube', 'grenade_1', 'attach_ammo', 'barrel_main', 'igniter',
}}

local WEP_CONFIRM_BONES = {{
  'trigger', 'bolt', 'fire_selector', 'fireselector', 'charging_handle',
  'ejector', 'bolt_carrier', 'mag_release', 'magrelease', 'IK_left',
  'muzzle', 'attach_muzzle', 'barrel', 'eject_port', 'ejection_port',
  'pump', 'feed_hatch', 'feed_bullet', 'sight', 'selector',
}}

local class_presets  = {{}}   -- class_key -> base preset
local weapon_presets = {{}}   -- wkind (unique gun hash) -> saved preset
local class_enabled  = {{ primary = true, secondary = true, support = true }}
local opts = {{
  default_charm = 1,
  anim_speed    = 1.0,
  target_mode   = 1, -- 1 = All Guns, 2 = Held Gun Only
}}

local loading_ui = false
local save_dirty = false
local save_timer = 0
local tracked = {{}}        -- host_u -> {{ charm, charm_idx, class_key, wkind, has_optic, root, mount_node, nodes }}
local own_charms = {{}}
local seen_unit = {{}}
local held_u = nil
local held_wkind = nil
local held_class = 'primary'
local last_ui_wkind = nil
local last_wid = 0
local scan_accum = 0
local global_time = 0
local logged_first = false
local logged_scan = false
local logged_not_res = false
local logged_link_err = false
local logged_pose_err = false
local hk_next_charm = nil
local hk_prev_charm = nil
local hk_toggle_charm = nil

local math_floor = math.floor
local math_sqrt  = math.sqrt
local math_sin   = math.sin
local math_cos   = math.cos
local math_acos  = math.acos
local DEG2RAD    = math.pi / 180.0

local function log_msg(msg)
  if chef and chef.log then chef.log('%s', '[WeaponCharmStudio] ' .. tostring(msg)) end
end

local function toast(msg, r, g, b)
  if chef and type(chef.notify) == 'function' then
    pcall(chef.notify, '[WeaponCharm] ' .. tostring(msg), 3.0, r or 0.35, g or 1.0, b or 0.5)
  end
end

local function clamp(v, lo, hi)
  if type(v) ~= 'number' then return lo end
  if v < lo then return lo end
  if v > hi then return hi end
  return v
end

local function copy_preset(src, fallback_def)
  local fb = fallback_def or CLASSES[1].def
  local en = true
  if src and src.enabled == false then en = false end
  return {{
    enabled  = en,
    scale    = clamp((src and src.scale) or fb.scale or 95, 30, 240),
    x        = clamp((src and src.x) or fb.x or -46, -250, 250),
    y        = clamp((src and src.y) or fb.y or 15, -450, 450),
    z        = clamp((src and src.z) or fb.z or -26, -250, 250),
    yaw      = clamp((src and src.yaw) or fb.yaw or 0, -180, 180),
    pitch    = clamp((src and src.pitch) or fb.pitch or 0, -90, 90),
    roll     = clamp((src and src.roll) or fb.roll or 0, -90, 90),
    charm_id = (src and type(src.charm_id) == 'string') and src.charm_id or '',
  }}
end

local function init_presets()
  local saved = nil
  if chef and type(chef.load_table) == 'function' then
    local ok, tbl = pcall(chef.load_table, PRESET_STORE)
    if ok and type(tbl) == 'table' then saved = tbl end
  end
  for i = 1, #CLASSES do
    local cl = CLASSES[i]
    local sp = saved and type(saved.classes) == 'table' and saved.classes[cl.key] or nil
    class_presets[cl.key] = sp and copy_preset(sp, cl.def) or copy_preset(cl.def, cl.def)
    class_enabled[cl.key] = true
  end
  weapon_presets = {{}}
  if saved and type(saved.weapons) == 'table' then
    local wcnt = 0
    for wk, wp in pairs(saved.weapons) do
      if type(wk) == 'string' and type(wp) == 'table' then
        weapon_presets[wk] = copy_preset(wp, CLASSES[1].def)
        wcnt = wcnt + 1
      end
    end
    if wcnt > 0 then
      log_msg(string.format('Loaded %d saved per-gun preset(s).', wcnt))
    end
  end
end

local function flush_save_presets()
  save_dirty = false
  save_timer = 0
  if chef and type(chef.save_table) == 'function' then
    local blob = {{
      classes = {{}},
      weapons = weapon_presets,
    }}
    for i = 1, #CLASSES do
      local k = CLASSES[i].key
      blob.classes[k] = class_presets[k]
    end
    pcall(chef.save_table, PRESET_STORE, blob)
  end
end

local function queue_save()
  save_dirty = true
  save_timer = 0.25
end

local function despawn_one(host_u)
  local rec = tracked[host_u]
  if not rec then return end
  if rec.charm then
    own_charms[rec.charm] = nil
    if chef and chef.despawn then pcall(chef.despawn, rec.charm) end
  end
  tracked[host_u] = nil
end

local function despawn_all()
  for host_u in pairs(tracked) do
    despawn_one(host_u)
  end
  own_charms = {{}}
end

local function get_preset_for_gun(wkind, class_key)
  if wkind and weapon_presets[wkind] then
    return weapon_presets[wkind]
  end
  local cl = CLASS_BY_KEY[class_key] or CLASSES[1]
  return class_presets[cl.key] or cl.def
end

local function ensure_held_preset()
  if not held_wkind then return nil end
  local wp = weapon_presets[held_wkind]
  if not wp then
    local cl = CLASS_BY_KEY[held_class] or CLASSES[1]
    local base = class_presets[cl.key] or cl.def
    wp = copy_preset(base, cl.def)
    wp.charm_id = ''
    weapon_presets[held_wkind] = wp
  end
  return wp
end

local function is_gun_enabled(wkind, class_key)
  if wkind and weapon_presets[wkind] and weapon_presets[wkind].enabled == false then
    return false
  end
  return class_enabled[class_key] ~= false
end

local function resolve_charm_idx(wkind, class_key)
  local wp = wkind and weapon_presets[wkind] or nil
  if wp and wp.charm_id and wp.charm_id ~= '' then
    local ci = CHARM_IDX_BY_ID[wp.charm_id]
    if ci then return ci end
  end
  local di = opts.default_charm or 1
  if di < 1 or di > N_CHARMS then di = 1 end
  return di
end

local function euler_to_quat(yaw_deg, pitch_deg, roll_deg)
  local hz = (yaw_deg * DEG2RAD) * 0.5
  local hx = (pitch_deg * DEG2RAD) * 0.5
  local hy = (roll_deg * DEG2RAD) * 0.5
  local cz, sz = math_cos(hz), math_sin(hz)
  local cx, sx = math_cos(hx), math_sin(hx)
  local cy, sy = math_cos(hy), math_sin(hy)
  local qw = cz * cx * cy - sz * sx * sy
  local qx = cz * sx * cy - sz * cx * sy
  local qy = cz * cx * sy + sz * sx * cy
  local qz = sz * cx * cy + cz * sx * sy
  return qx, qy, qz, qw
end

local function apply_mount_pose(rec)
  local u = rec.charm
  local cl = CLASS_BY_KEY[rec.class_key] or CLASSES[1]
  local pr = get_preset_for_gun(rec.wkind, rec.class_key)

  local x_mm = pr.x
  local y_mm = pr.y
  local z_mm = pr.z
  if not rec.has_optic then
    y_mm = y_mm + (cl.no_optic_dy or 90)
    z_mm = z_mm + (cl.no_optic_dz or 140)
  end

  local sc = clamp(pr.scale or 95, 25, 260) * 0.01
  local qx, qy, qz, qw = euler_to_quat(pr.yaw or 0, pr.pitch or 0, pr.roll or 0)
  local q = chef.call('Quaternion.from_elements', qx, qy, qz, qw)
  local p = chef.call('Vector3', x_mm * 0.001, y_mm * 0.001, z_mm * 0.001)
  if not (q and p) then return end
  local m = chef.call('Matrix4x4.from_quaternion_position', q, p)
  if not m then return end
  local sv = chef.call('Vector3', sc, sc, sc)
  if sv then chef.call('Matrix4x4.set_scale', m, sv) end

  local _, err = chef.call('Unit.set_local_pose', u, rec.mount_node, m)
  if sv then
    pcall(chef.call, 'Unit.set_local_scale', u, rec.mount_node, sv)
  end
  if err and not logged_pose_err then
    logged_pose_err = true
    log_msg('mount set_local_pose err: ' .. tostring(err))
  end
end

local function has_any_bone(u, list)
  for i = 1, #list do
    if chef.unit_node(u, list[i]) then return list[i] end
  end
  return nil
end

local function classify_unit(u)
  if has_any_bone(u, EXCLUDE_BONES) then return false end

  local optic_n = chef.unit_node(u, 'attach_optic')
  local mag_n   = chef.unit_node(u, 'attach_mag')
  local trig_n  = chef.unit_node(u, 'trigger')
  local sec_b   = has_any_bone(u, SECONDARY_BONES)
  local sup_b   = has_any_bone(u, SUPPORT_BONES)

  local wk = chef.unit_kind and chef.unit_kind(u) or nil
  local wkl = type(wk) == 'string' and wk:lower() or nil
  local known_cls = wkl and KNOWN_WEAPONS[wkl] or nil

  local is_weapon = false
  local why = nil
  if optic_n then
    is_weapon = true; why = 'attach_optic'
  elseif known_cls then
    is_weapon = true; why = 'known:' .. wkl
  elseif sec_b and (mag_n or trig_n or chef.unit_node(u, 'slide_lock') or chef.unit_node(u, 'eject_rod') or chef.unit_node(u, 'feed_bullet')) then
    is_weapon = true; why = 'sidearm:' .. sec_b
  elseif mag_n and has_any_bone(u, WEP_CONFIRM_BONES) then
    is_weapon = true; why = 'mag+wep'
  elseif trig_n and (sup_b or has_any_bone(u, {{ 'pump', 'muzzle', 'attach_muzzle', 'ejector', 'bolt', 'feed_hatch', 'feed_bullet', 'barrel', 'sight', 'IK_left', 'charging_handle' }})) then
    is_weapon = true; why = 'trigger+wep'
  elseif sup_b and (chef.unit_node(u, 'muzzle') or chef.unit_node(u, 'attach_muzzle') or chef.unit_node(u, 'sight') or chef.unit_node(u, 'IK_left') or chef.unit_node(u, 'charging_handle')) then
    is_weapon = true; why = 'support:' .. sup_b
  end

  if not is_weapon then return false end

  local cls = known_cls
  if not cls then
    if sec_b then
      cls = 'secondary'
    elseif sup_b then
      cls = 'support'
    else
      local muz = chef.unit_node(u, 'attach_muzzle') or chef.unit_node(u, 'muzzle')
      if muz then
        local rx, ry, rz = chef.unit_position(u, 1)
        local mx, my, mz = chef.unit_position(u, muz)
        if rx and mx then
          local dx, dy, dz = mx - rx, my - ry, mz - rz
          local dist2 = dx * dx + dy * dy + dz * dz
          if dist2 > 0.78 * 0.78 then
            cls = 'support'
          elseif dist2 < 0.28 * 0.28 and not chef.unit_node(u, 'IK_left') then
            cls = 'secondary'
          end
        end
      end
      if not cls then cls = 'primary' end
    end
  end

  local anchor = optic_n or chef.unit_node(u, 'StingrayEntityRoot') or 1
  return {{
    node = anchor,
    has_optic = optic_n ~= nil,
    class_key = cls,
    wkind = wkl or ('u_' .. tostring(anchor)),
    why = why,
  }}
end

local function spawn_for_host(host_u, info)
  local cidx = resolve_charm_idx(info.wkind, info.class_key)
  local ch = CHARMS[cidx] or CHARMS[1]
  local u, err = chef.spawn(ch.unit_hex, 0, 0, 0)
  if not u then
    if not logged_not_res then
      logged_not_res = true
      log_msg('spawn deferred/failed (' .. ch.name .. '): ' .. tostring(err))
    end
    return nil
  end
  own_charms[u] = true
  seen_unit[u] = false

  local c_root = chef.unit_node(u, 'StingrayEntityRoot') or 1
  local ok_link, lerr = chef.link(u, host_u, info.node, c_root)
  if not ok_link then
    if not logged_link_err then
      logged_link_err = true
      log_msg('chef.link failed on ' .. tostring(info.wkind) .. ': ' .. tostring(lerr))
    end
    own_charms[u] = nil
    pcall(chef.despawn, u)
    return nil
  end

  local mount_node = chef.unit_node(u, 'optics_ironsight')
    or chef.unit_node(u, 'FbxAxisSystem_ConvertNode')
    or chef.unit_node(u, 'boss')
    or c_root

  local nodes = {{}}
  local is_snap = {{}}
  local nb = #ch.bones
  local resolved_cnt = 0
  for i = 1, nb do
    local bname = ch.bones[i]
    local ni = chef.unit_node(u, bname)
    nodes[i] = ni or false
    is_snap[i] = (type(bname) == 'string' and bname:sub(1, 3) == 'c_m')
    if ni then resolved_cnt = resolved_cnt + 1 end
  end

  local rec = {{
    charm = u,
    charm_idx = cidx,
    class_key = info.class_key,
    wkind = info.wkind,
    has_optic = info.has_optic,
    root = c_root,
    mount_node = mount_node,
    nodes = nodes,
    is_snap = is_snap,
  }}
  apply_mount_pose(rec)

  if not logged_first then
    logged_first = true
    log_msg(string.format('Attached "%s" onto gun=%s (class=%s, anim_bones=%d/%d)',
      ch.name, tostring(info.wkind), tostring(info.class_key), resolved_cnt, nb))
  end
  return rec
end

local function animate_charm(rec, t_sec)
  local ch = CHARMS[rec.charm_idx]
  if not ch then return end
  local nb = #ch.bones
  if nb == 0 or #ch.frames < 2 then return end

  local u = rec.charm
  local nodes = rec.nodes
  local is_snap = rec.is_snap
  local f_pos = (t_sec % ch.duration) / ch.duration * ch.nseg
  local i0 = math_floor(f_pos)
  local a = f_pos - i0
  local f0 = ch.frames[i0 + 1]
  local f1 = ch.frames[i0 + 2]
  if not (f0 and f1) then return end
  local inv_a = 1.0 - a

  for bi = 1, nb do
    local ni = nodes[bi]
    if ni then
      local o = (bi - 1) * 7
      local px, py, pz, qx, qy, qz, qw
      if is_snap and is_snap[bi] then
        -- Instant 0ms step-snap for c_m* expression/mouth swap bones (crisp like Blue Archive!)
        local fs = (a < 0.5) and f0 or f1
        px, py, pz = fs[o + 1], fs[o + 2], fs[o + 3]
        qx, qy, qz, qw = fs[o + 4], fs[o + 5], fs[o + 6], fs[o + 7]
      else
        px = f0[o + 1] * inv_a + f1[o + 1] * a
        py = f0[o + 2] * inv_a + f1[o + 2] * a
        pz = f0[o + 3] * inv_a + f1[o + 3] * a

        local x0, y0, z0, w0 = f0[o + 4], f0[o + 5], f0[o + 6], f0[o + 7]
        local x1, y1, z1, w1 = f1[o + 4], f1[o + 5], f1[o + 6], f1[o + 7]
        local dot = x0 * x1 + y0 * y1 + z0 * z1 + w0 * w1
        if dot < 0 then
          dot = -dot
          x1, y1, z1, w1 = -x1, -y1, -z1, -w1
        end
        if dot > 0.9995 then
          qx = x0 * inv_a + x1 * a
          qy = y0 * inv_a + y1 * a
          qz = z0 * inv_a + z1 * a
          qw = w0 * inv_a + w1 * a
        else
          if dot > 1.0 then dot = 1.0 end
          local theta = math_acos(dot)
          local sin_t = math_sin(theta)
          local s0 = math_sin(inv_a * theta) / sin_t
          local s1 = math_sin(a * theta) / sin_t
          qx = x0 * s0 + x1 * s1
          qy = y0 * s0 + y1 * s1
          qz = z0 * s0 + z1 * s1
          qw = w0 * s0 + w1 * s1
        end
        local inv_len = 1.0 / math_sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
        qx, qy, qz, qw = qx * inv_len, qy * inv_len, qz * inv_len, qw * inv_len
      end

      local q = chef.call('Quaternion.from_elements', qx, qy, qz, qw)
      local p = chef.call('Vector3', px, py, pz)
      if q and p then
        local m = chef.call('Matrix4x4.from_quaternion_position', q, p)
        if m then
          chef.call('Unit.set_local_pose', u, ni, m)
        end
      end
    end
  end
end

-- Populate all CURRENT GUN sliders with the actual saved settings of the gun in your hands!
local function sync_held_gun_ui(force)
  if not (chef and chef.set and held_wkind) then return end
  if not force and held_wkind == last_ui_wkind then return end
  last_ui_wkind = held_wkind

  local pr = get_preset_for_gun(held_wkind, held_class)
  local wp = weapon_presets[held_wkind]
  local en_val = not (wp and wp.enabled == false)
  local ch_val = 1
  if wp and wp.charm_id and wp.charm_id ~= '' and CHARM_IDX_BY_ID[wp.charm_id] then
    ch_val = CHARM_IDX_BY_ID[wp.charm_id] + 1
  end

  loading_ui = true
  chef.set('g_charm',   ch_val)
  chef.set('g_enabled', en_val)
  chef.set('g_scale',   pr.scale)
  chef.set('g_x',       pr.x)
  chef.set('g_y',       pr.y)
  chef.set('g_z',       pr.z)
  chef.set('g_yaw',     pr.yaw)
  chef.set('g_pitch',   pr.pitch)
  chef.set('g_roll',    pr.roll)
  loading_ui = false
end

-- Identify the exact gun currently held in your hands using chef.camera() + chef.unit_rotation()!
-- Distinguishes held weapons (aimed forward in front of camera) from holstered weapons
-- strapped vertically on the back or hip (which can be physically closer to the 1st-person
-- ADS camera when holding a pistol at arm's length!). Includes anti-flicker hysteresis.
local function pick_held_gun(all_guns)
  if #all_guns == 0 then return nil, nil end
  if #all_guns == 1 then return all_guns[1].u, all_guns[1].info end

  local cam = (chef and type(chef.camera) == 'function') and chef.camera() or nil
  if not (cam and cam.x) then
    return all_guns[1].u, all_guns[1].info
  end

  local cx, cy, cz = cam.x, cam.y, cam.z
  local fx, fy, fz = cam.fx or 0, cam.fy or 1, cam.fz or 0

  local best_u, best_info, best_score = nil, nil, -1e30
  for i = 1, #all_guns do
    local g = all_guns[i]
    local u = g.u
    local sx, sy, sz = chef.unit_position(u, 1)
    if sx then
      local dx, dy, dz = sx - cx, sy - cy, sz - cz
      local dist2 = dx * dx + dy * dy + dz * dz
      local dist = math_sqrt(dist2)
      local in_front = (dx * fx + dy * fy + dz * fz)
      local perp2 = dist2 - in_front * in_front
      if perp2 < 0 then perp2 = 0 end
      local perp_dist = math_sqrt(perp2)

      -- Exact world barrel forward vector (+Y of every HD2 weapon) via chef.unit_rotation!
      local gx, gy, gz = nil, nil, nil
      if chef and type(chef.unit_rotation) == 'function' then
        gx, gy, gz = chef.unit_rotation(u, 1)
      end
      local aim_dot = 0
      local is_vertical = false
      if gx then
        aim_dot = gx * fx + gy * fy + gz * fz
        is_vertical = (gz > 0.68 or gz < -0.68)
      end

      local score = 0
      if dist < 1.35 and in_front > 0.12 and perp_dist < 0.34 and (not is_vertical) and aim_dot > 0.45 then
        -- True 1st-person ADS weapon held directly in front of camera eyes & aimed forward!
        score = 120.0 + aim_dot * 25.0 - perp_dist * 30.0 - dist * 4.0
      elseif dist < 5.5 then
        -- Player's nearby weapons (3rd-person held gun vs back/hip holstered guns)
        score = 20.0 - dist * 2.0
        if in_front > 0.25 then score = score + 5.0 end
        if gx then
          if aim_dot > 0.20 then
            score = score + aim_dot * 18.0
          elseif aim_dot < -0.15 then
            score = score - 5.0
          end
          -- Strongly penalize vertically slung guns (Support on back / Secondary in holster!)
          if is_vertical then
            score = score - 14.0
          end
        end
        -- Penalize guns behind/at camera plane (backpack/shoulder-slung weapons during ADS)
        if in_front < 0.12 then
          score = score - 12.0
        end
      else
        score = -dist
      end

      -- Anti-flicker hysteresis: keep current held gun unless another clearly wins
      if held_u and u == held_u and dist < 5.5 then
        score = score + 4.0
      end

      if score > best_score then
        best_score = score
        best_u = u
        best_info = g.info
      end
    end
  end
  return best_u or all_guns[1].u, best_info or all_guns[1].info
end

-- Detect whether a weapon unit is currently attached/linked to a parent (player hand / back / holster)
-- vs dropped loose on the ground as a free physics pickup (where local_position == world_position!).
local function is_unit_linked(u, wx, wy, wz)
  if not (u and wx) then return false end
  local lv = chef.call('Unit.local_position', u, 1)
  if not lv then return false end
  local lx, ly, lz = chef.call('Vector3.to_elements', lv)
  if not lx then return false end
  local dx, dy, dz = wx - lx, wy - ly, wz - lz
  local diff2 = dx * dx + dy * dy + dz * dz
  if diff2 > 0.0025 then return true end
  -- Near world origin (0,0,0), fall back to comparing local vs world rotation!
  if (wx * wx + wy * wy + wz * wz) < 0.36 then
    return true
  end
  return false
end

local function scan_hosts(w)
  local found, all_guns, linked_guns = {{}}, {{}}, {{}}
  local total_world_units = 0
  local count_by_cls = {{ primary = 0, secondary = 0, support = 0 }}
  local dropped_skipped = 0

  local cam = (chef and type(chef.camera) == 'function') and chef.camera() or nil
  local cx = cam and cam.x or nil
  local cy = cam and cam.y or nil
  local cz = cam and cam.z or nil

  local all_u = chef.call('World.units', w)
  if type(all_u) == 'table' then
    total_world_units = #all_u
    for i = 1, total_world_units do
      local u = all_u[i]
      if u and not own_charms[u] then
        local cached = seen_unit[u]
        if cached == nil then
          if chef.unit_alive(u) then
            cached = classify_unit(u)
            seen_unit[u] = cached
          end
        end
        if cached and cached ~= false and chef.unit_alive(u) then
          local ck = cached.class_key
          count_by_cls[ck] = (count_by_cls[ck] or 0) + 1
          local wx, wy, wz = chef.unit_position(u, 1)
          local linked = is_unit_linked(u, wx, wy, wz)
          local item = {{ u = u, info = cached, wx = wx, wy = wy, wz = wz, linked = linked }}
          all_guns[#all_guns + 1] = item
          if linked then
            linked_guns[#linked_guns + 1] = item
          end
        end
      end
    end
  end

  -- Prefer linked (equipped/carried) weapons when picking held gun so staring at a dropped EAT-17 never steals focus!
  local use_linked_filter = (#linked_guns > 0)
  local pick_pool = use_linked_filter and linked_guns or all_guns
  local nearest_u, nearest_info = pick_held_gun(pick_pool)
  local hx, hy, hz = nil, nil, nil
  if nearest_u and nearest_info then
    held_u = nearest_u
    hx, hy, hz = chef.unit_position(nearest_u, 1)
    if held_wkind ~= nearest_info.wkind then
      held_wkind = nearest_info.wkind
      held_class = nearest_info.class_key
      sync_held_gun_ui(false)
    end
  end

  -- Build active charm host set strictly on equipped player weapons (never dropped ground guns!)
  -- target_mode: 1 = My Equipped Guns (Default), 2 = Held Gun Only, 3 = All Equipped (Co-op <= 30m)
  local candidates = {{}}
  for i = 1, #all_guns do
    local g = all_guns[i]
    local u, info = g.u, g.info
    if is_gun_enabled(info.wkind, info.class_key) then
      local allow = false
      local dist_cam = 0
      if cx and g.wx then
        local ddx, ddy, ddz = g.wx - cx, g.wy - cy, g.wz - cz
        dist_cam = math_sqrt(ddx * ddx + ddy * ddy + ddz * ddz)
      end

      if use_linked_filter and (not g.linked) then
        -- Unlinked loose pickup dropped on the ground (EAT-17, dead player's gun, etc.) -> skip!
        dropped_skipped = dropped_skipped + 1
      elseif opts.target_mode == 2 then
        allow = (u == nearest_u)
      elseif opts.target_mode == 3 then
        allow = (not cx) or (dist_cam <= 30.0)
      else
        -- Default (mode 1): My Equipped Guns only (in-hand + holstered on YOUR Helldiver, within 1.35m of held gun!)
        if u == nearest_u then
          allow = true
        elseif hx and g.wx then
          local ddx, ddy, ddz = g.wx - hx, g.wy - hy, g.wz - hz
          local d_held = math_sqrt(ddx * ddx + ddy * ddy + ddz * ddz)
          allow = (d_held <= 1.35)
        elseif cx and g.wx then
          allow = (dist_cam <= 3.5)
        end
      end

      if allow then
        candidates[#candidates + 1] = {{ u = u, info = info, dist = dist_cam }}
      end
    end
  end

  -- Hard performance cap (max 10 active charms closest to camera, even in 4-player co-op!)
  if #candidates > 10 then
    table.sort(candidates, function(a, b) return a.dist < b.dist end)
  end
  local cap = math.min(#candidates, 10)
  for i = 1, cap do
    found[candidates[i].u] = candidates[i].info
  end

  if not logged_scan and total_world_units > 0 then
    logged_scan = true
    log_msg(string.format('World scan: wid=%s charms=%d guns=(pri:%d sec:%d sup:%d) linked=%d/%d dropped_skip=%d held=%s',
      tostring(last_wid), N_CHARMS, count_by_cls.primary, count_by_cls.secondary, count_by_cls.support,
      #linked_guns, #all_guns, dropped_skipped, tostring(held_wkind)))
  end

  for host_u, rec in pairs(tracked) do
    local info = found[host_u]
    if not info or not chef.unit_alive(host_u) or not chef.unit_alive(rec.charm) then
      despawn_one(host_u)
    else
      local want_cidx = resolve_charm_idx(info.wkind, info.class_key)
      if rec.charm_idx ~= want_cidx then
        despawn_one(host_u)
      end
    end
  end

  for host_u, info in pairs(found) do
    if not tracked[host_u] then
      local rec = spawn_for_host(host_u, info)
      if rec then tracked[host_u] = rec end
    end
  end
end

-- Instant hotkey charm switcher: swaps to next/prev model on the currently held gun
-- while keeping 100% of that gun's saved X/Y/Z/Size/Yaw/Pitch/Roll position!
local function cycle_held_gun_charm(w, step)
  if N_CHARMS <= 1 then
    toast('Only 1 charm in pack — add more in Studio!', 1.0, 0.8, 0.25)
    return
  end
  if (not held_wkind) and w then
    scan_hosts(w)
  end
  local wp = ensure_held_preset()
  if not wp then
    toast('Equip a gun first!', 1.0, 0.8, 0.2)
    return
  end
  local cur_idx = resolve_charm_idx(held_wkind, held_class)
  local next_idx = ((cur_idx - 1 + step) % N_CHARMS) + 1
  wp.charm_id = CHARMS[next_idx].id
  wp.enabled = true
  flush_save_presets()
  sync_held_gun_ui(true)
  scan_accum = 0
  if w then scan_hosts(w) end
  toast(string.format('Charm: %s (%d/%d)', CHARMS[next_idx].name, next_idx, N_CHARMS), 0.35, 1.0, 0.55)
end

local function toggle_held_gun_charm(w)
  if (not held_wkind) and w then
    scan_hosts(w)
  end
  local wp = ensure_held_preset()
  if not wp then
    toast('Equip a gun first!', 1.0, 0.8, 0.2)
    return
  end
  wp.enabled = (wp.enabled == false)
  flush_save_presets()
  sync_held_gun_ui(true)
  scan_accum = 0
  if w then scan_hosts(w) end
  if wp.enabled then
    toast('Charm on this gun: ON', 0.35, 1.0, 0.55)
  else
    toast('Charm on this gun: OFF', 1.0, 0.75, 0.3)
  end
end

local function on_gun_slider(field, val)
  if loading_ui then return end
  local wp = ensure_held_preset()
  if not wp then return end
  wp[field] = val
  queue_save()
end

local function sync_global_opts()
  if not (chef and chef.get) then return end
  local v
  v = chef.get('default_charm'); if v ~= nil then opts.default_charm = clamp(v, 1, N_CHARMS) end
  v = chef.get('anim_speed');    if v ~= nil then opts.anim_speed = v end
  v = chef.get('target_mode');   if v ~= nil then opts.target_mode = v end
  for i = 1, #CLASSES do
    local k = CLASSES[i].key
    local tv = chef.get('en_' .. k)
    if tv ~= nil then class_enabled[k] = tv end
  end
end

local function init_options()
  if not (chef and chef.option) then return end
  if type(chef.own_log) == 'function' then pcall(chef.own_log, 'weapon_charm_studio') end
  init_presets()

  local def_p = CLASSES[1].def

  -- 1. CURRENT GUN (OPEN BY DEFAULT — DIRECT LIVE CONTROLS, AUTO-SAVED PER SPECIFIC WEAPON!)
  chef.option('g_charm', {{
    heading = 'CURRENT GUN (AUTO-SAVED PER WEAPON)',
    type = 'choice', label = 'Charm', choices = CHARM_OVERRIDE_CHOICES, default = 1,
    hint = 'Pick a charm just for the gun in your hands (auto-saved).',
  }})
  chef.option('g_enabled', {{
    type = 'toggle', label = 'Show On This Gun', default = true,
    hint = 'Turn charm ON or OFF for this specific gun only.',
  }})
  chef.option('g_scale', {{
    type = 'slider', label = 'Size (%)', min = 30, max = 240, step = 5, default = def_p.scale,
    hint = 'Resize charm on this gun (auto-saved).',
  }})
  chef.option('g_x', {{
    type = 'slider', label = 'Left (-) / Right (+)', min = -250, max = 250, step = 2, default = def_p.x,
    hint = 'Move charm left or right in mm (auto-saved).',
  }})
  chef.option('g_y', {{
    type = 'slider', label = 'Back (-) / Forward (+)', min = -450, max = 450, step = 4, default = def_p.y,
    hint = 'Move charm toward stock (-) or muzzle (+) in mm (auto-saved).',
  }})
  chef.option('g_z', {{
    type = 'slider', label = 'Down (-) / Up (+)', min = -250, max = 250, step = 2, default = def_p.z,
    hint = 'Move charm down or up in mm (auto-saved).',
  }})
  chef.option('g_yaw', {{
    type = 'slider', label = 'Rotate Yaw (deg)', min = -180, max = 180, step = 5, default = def_p.yaw,
    hint = 'Spin charm left/right to face how you like (auto-saved).',
  }})

  -- 2. GLOBAL SETTINGS (3 ESSENTIAL ROWS)
  chef.option('default_charm', {{
    heading = 'GLOBAL SETTINGS',
    type = 'choice', label = 'Default Charm', choices = CHARM_NAMES, default = 1,
    hint = 'Used on every gun that has Charm set to Use Default.',
  }})
  chef.option('anim_speed', {{
    type = 'slider', label = 'Animation Speed', min = 0.0, max = 2.5, step = 0.1, default = 1.0,
    hint = '0 = freeze pose, 1.0 = normal speed.',
  }})
  chef.option('target_mode', {{
    type = 'choice', label = 'Show On', choices = {{ 'My Equipped Guns', 'Held Gun Only', 'All Equipped (Co-op)' }}, default = 1,
    hint = 'Auto-hides charms on dropped ground weapons for max FPS!',
  }})
  if type(chef.bind) == 'function' then
    hk_next_charm = chef.bind('hk_next_charm', 'off', 'Quick Switch Charm Hotkey')
  end

  -- 3. FOLDED EXTRA: TILT & RESET / COPY
  chef.option('g_pitch', {{
    heading = 'MORE: TILT, RESET & COPY', fold = true,
    type = 'slider', label = 'Tilt Pitch (deg)', min = -90, max = 90, step = 5, default = 0,
    hint = 'Tilt charm forward/backward for this gun.',
  }})
  chef.option('g_roll', {{
    type = 'slider', label = 'Tilt Roll (deg)', min = -90, max = 90, step = 5, default = 0,
    hint = 'Tilt charm sideways for this gun.',
  }})
  chef.option('btn_reset_gun', {{
    type = 'button', label = 'Reset This Gun To Default', text = 'RESET',
    hint = 'Restore default left-side position for the gun in your hands.',
    run = function()
      if not held_wkind then
        toast('Equip a gun first!', 1.0, 0.8, 0.2)
        return
      end
      weapon_presets[held_wkind] = nil
      flush_save_presets()
      sync_held_gun_ui(true)
      scan_accum = 99
      toast('Reset gun ' .. tostring(held_wkind):sub(1, 8) .. ' to default!', 1.0, 0.85, 0.25)
    end,
  }})
  chef.option('btn_copy_all', {{
    type = 'button', label = 'Use This Position As Default For All Guns', text = 'APPLY',
    hint = 'Copies current gun X/Y/Z/Size/Angle as default for new guns.',
    run = function()
      if not held_wkind then
        toast('Equip a gun first!', 1.0, 0.8, 0.2)
        return
      end
      local src = get_preset_for_gun(held_wkind, held_class)
      for i = 1, #CLASSES do
        local k = CLASSES[i].key
        class_presets[k] = copy_preset(src, CLASSES[i].def)
        class_presets[k].charm_id = ''
      end
      flush_save_presets()
      toast('Copied position to all weapon groups!', 0.35, 1.0, 0.5)
    end,
  }})
  if type(chef.bind) == 'function' then
    hk_prev_charm   = chef.bind('hk_prev_charm',   'off', 'Previous Charm Hotkey')
    hk_toggle_charm = chef.bind('hk_toggle_charm', 'off', 'Toggle Charm On/Off Hotkey')
  end

  -- 4. FOLDED EXTRA: WEAPON GROUPS ON/OFF
  chef.option('en_primary', {{
    heading = 'MORE: WEAPON GROUPS (ON / OFF)', fold = true,
    type = 'toggle', label = 'Primary Guns', default = true,
    hint = 'Show or hide charms on all Primary weapons.',
  }})
  chef.option('en_secondary', {{
    type = 'toggle', label = 'Secondary Guns (Pistols)', default = true,
    hint = 'Show or hide charms on all Secondary pistols & revolvers.',
  }})
  chef.option('en_support', {{
    type = 'toggle', label = 'Support Guns (Heavy)', default = true,
    hint = 'Show or hide charms on all Support stratagem weapons.',
  }})

  if chef.on_change then
    chef.on_change('g_charm', function(v)
      if loading_ui then return end
      local wp = ensure_held_preset()
      if wp then
        if v and v >= 2 and CHARMS[v - 1] then
          wp.charm_id = CHARMS[v - 1].id
          toast('Gun ' .. tostring(held_wkind):sub(1, 8) .. ' -> ' .. CHARMS[v - 1].name)
        else
          wp.charm_id = ''
          toast('Gun ' .. tostring(held_wkind):sub(1, 8) .. ' -> Default Charm')
        end
        flush_save_presets()
        scan_accum = 99
      end
    end)
    chef.on_change('g_enabled', function(v)
      if loading_ui then return end
      local wp = ensure_held_preset()
      if wp then
        wp.enabled = (v ~= false)
        flush_save_presets()
        scan_accum = 99
      end
    end)
    chef.on_change('g_scale', function(v) on_gun_slider('scale', v) end)
    chef.on_change('g_x',     function(v) on_gun_slider('x', v) end)
    chef.on_change('g_y',     function(v) on_gun_slider('y', v) end)
    chef.on_change('g_z',     function(v) on_gun_slider('z', v) end)
    chef.on_change('g_yaw',   function(v) on_gun_slider('yaw', v) end)
    chef.on_change('g_pitch', function(v) on_gun_slider('pitch', v) end)
    chef.on_change('g_roll',  function(v) on_gun_slider('roll', v) end)

    chef.on_change('default_charm', function(v)
      opts.default_charm = clamp(v or 1, 1, N_CHARMS)
      scan_accum = 99
    end)
    chef.on_change('anim_speed',  function(v) opts.anim_speed = v end)
    chef.on_change('target_mode', function(v) opts.target_mode = v; scan_accum = 99 end)

    chef.on_change('en_primary',   function(v) class_enabled.primary   = v; scan_accum = 99 end)
    chef.on_change('en_secondary', function(v) class_enabled.secondary = v; scan_accum = 99 end)
    chef.on_change('en_support',   function(v) class_enabled.support   = v; scan_accum = 99 end)
  end

  sync_global_opts()
  log_msg(string.format('Loaded Weapon Charm Studio v3.2.4 (%d charms: %s)', N_CHARMS, table.concat(CHARM_NAMES, ', ')))
end

init_options()

function M.update(dt)
  if type(dt) ~= 'number' or dt < 0 or dt > 0.25 then dt = 0.016 end
  local w = chef.world()
  local wid = chef.world_id()

  if save_dirty then
    save_timer = save_timer - dt
    if save_timer <= 0 then
      flush_save_presets()
    end
  end

  if not w or wid == 0 then
    if last_wid ~= 0 then
      if save_dirty then flush_save_presets() end
      despawn_all()
      seen_unit = {{}}
      held_u = nil
      held_wkind = nil
      last_ui_wkind = nil
      last_wid = 0
    end
    return
  end

  if wid ~= last_wid then
    if save_dirty then flush_save_presets() end
    despawn_all()
    seen_unit = {{}}
    held_wkind = nil
    last_ui_wkind = nil
    last_wid = wid
    scan_accum = 99
    logged_first = false
    logged_scan = false
  end

  scan_accum = scan_accum + dt
  if scan_accum >= 0.35 then
    scan_accum = 0
    scan_hosts(w)
  end

  if hk_next_charm and hk_next_charm.pressed() then
    cycle_held_gun_charm(w, 1)
  elseif hk_prev_charm and hk_prev_charm.pressed() then
    cycle_held_gun_charm(w, -1)
  elseif hk_toggle_charm and hk_toggle_charm.pressed() then
    toggle_held_gun_charm(w)
  end

  global_time = global_time + dt * opts.anim_speed
  for host_u, rec in pairs(tracked) do
    if chef.unit_alive(host_u) and chef.unit_alive(rec.charm) then
      apply_mount_pose(rec)
      animate_charm(rec, global_time)
    else
      despawn_one(host_u)
    end
  end
end

function M.on_stop()
  if save_dirty then flush_save_presets() end
  despawn_all()
  seen_unit = {{}}
end

function M.shutdown()
  if save_dirty then flush_save_presets() end
  despawn_all()
  seen_unit = {{}}
end

return M
"""

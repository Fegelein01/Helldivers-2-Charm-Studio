"""env_detect.py - Portable path resolution & comprehensive auto-detection for
HD2 Weapon Charm Studio (v3.3). Zero hardcoded drive letters or user-specific directories!
"""
import json
import os
import pathlib
import re
import shutil
import string
import sys

STUDIO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def resolve_studio_path(val: str, default_rel: str = "") -> pathlib.Path:
    """Resolve a config path: empty -> default_rel under STUDIO_ROOT; relative -> under STUDIO_ROOT."""
    s = (val or "").strip()
    if not s:
        return (STUDIO_ROOT / default_rel).resolve() if default_rel else STUDIO_ROOT
    p = pathlib.Path(s)
    if not p.is_absolute():
        return (STUDIO_ROOT / p).resolve()
    return p


def to_portable_path(p: pathlib.Path) -> str:
    """Store paths inside STUDIO_ROOT as portable forward-slash relative paths."""
    try:
        rel = p.resolve().relative_to(STUDIO_ROOT.resolve())
        return rel.as_posix()
    except Exception:
        return str(p)


def _iter_windows_drives():
    drives = []
    for ch in string.ascii_uppercase:
        d = pathlib.Path(f"{ch}:\\")
        if d.exists():
            drives.append(d)
    return drives


def find_hd2sdk_for_blender(blender_exe: pathlib.Path):
    """Check if HD2SDK-AQ-Edition is installed for the given blender.exe; return (addon_dir, texconv_path).
    Supports Blender 3.x/4.x standard addons, portable installs, AND Blender 4.2+ extensions!"""
    candidates = []
    if blender_exe and blender_exe.exists():
        bdir = blender_exe.parent
        for pat in (
            "portable/scripts/addons/HD2SDK*",
            "portable/extensions/*/HD2SDK*",
            "4.*/scripts/addons/HD2SDK*",
            "4.*/scripts/addons_core/HD2SDK*",
            "4.*/extensions/*/HD2SDK*",
            "3.*/scripts/addons/HD2SDK*",
        ):
            candidates += list(bdir.glob(pat))
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        bf = pathlib.Path(appdata) / "Blender Foundation" / "Blender"
        if bf.exists():
            for pat in (
                "*/scripts/addons/HD2SDK*",
                "*/extensions/*/HD2SDK*",
                "*/extensions/*/*/HD2SDK*",
            ):
                candidates += list(bf.glob(pat))
    for c in candidates:
        if c.is_dir():
            tc = c / "deps" / "texconv.exe"
            return c, (tc if tc.exists() else None)
    return None, None


def _blender_version_key(p: pathlib.Path):
    """Sort candidates: prefer HD2SDK installed first, then highest Blender version (4.5 > 4.2 > 3.6)."""
    has_sdk = find_hd2sdk_for_blender(p)[0] is not None
    # Extract version tuple from folder or sibling 4.x folder
    ver = (0, 0)
    m = re.search(r"(\d+)\.(\d+)", p.parent.name)
    if m:
        ver = (int(m.group(1)), int(m.group(2)))
    else:
        for sub in p.parent.iterdir():
            if sub.is_dir():
                m2 = re.fullmatch(r"(\d+)\.(\d+)", sub.name)
                if m2:
                    ver = max(ver, (int(m2.group(1)), int(m2.group(2))))
    return (1 if has_sdk else 0, ver)


def _find_steam_blenders() -> list:
    """Locate Blender installed via Steam (reads SteamPath + libraryfolders.vdf across all drives)."""
    out = []
    steam_roots = []
    try:
        import winreg
        for rk in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for sub in (r"SOFTWARE\Valve\Steam", r"SOFTWARE\WOW6432Node\Valve\Steam"):
                try:
                    with winreg.OpenKey(rk, sub) as k:
                        for vname in ("SteamPath", "InstallPath"):
                            try:
                                val, _ = winreg.QueryValueEx(k, vname)
                                if val and pathlib.Path(val).is_dir():
                                    steam_roots.append(pathlib.Path(val))
                            except OSError:
                                pass
                except OSError:
                    pass
    except Exception:
        pass

    for drv in _iter_windows_drives():
        for sub in (r"Program Files (x86)\Steam", r"Steam", r"SteamLibrary"):
            p = drv / sub
            if p.is_dir():
                steam_roots.append(p)

    lib_paths = set()
    for sr in steam_roots:
        lib_paths.add(sr)
        vdf = sr / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            try:
                txt = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    lp = pathlib.Path(m.group(1).replace("\\\\", "\\"))
                    if lp.is_dir():
                        lib_paths.add(lp)
            except Exception:
                pass

    for lp in lib_paths:
        cand = lp / "steamapps" / "common" / "Blender" / "blender.exe"
        if cand.is_file():
            out.append(cand.resolve())
    return out


def detect_blender(configured: str = "") -> str:
    """Auto-detect Blender 4.x/3.x executable on ANY Windows PC:
    configured -> embedded Python parent -> local portable -> Registry (Uninstall / App Paths / .blend)
    -> Steam library -> Program Files & Blender dirs across ALL drives -> Scoop -> PATH.
    """
    # 1. Explicit configured path
    if configured:
        p = resolve_studio_path(configured)
        if p.is_file():
            return str(p)

    found = []
    seen = set()

    def add_cand(p: pathlib.Path):
        try:
            rp = p.resolve()
        except Exception:
            rp = p
        if rp.is_file():
            k = str(rp).lower()
            if k not in seen:
                seen.add(k)
                found.append(rp)

    # 2. Running inside Blender's own embedded Python
    try:
        py_p = pathlib.Path(sys.executable).resolve()
        for anc in py_p.parents[:4]:
            add_cand(anc / "blender.exe")
    except Exception:
        pass

    # 3. Local bundled or sibling tools folder
    for p in (
        STUDIO_ROOT / "tools" / "Blender" / "blender.exe",
        STUDIO_ROOT / "Blender" / "blender.exe",
        STUDIO_ROOT.parent / "Workspace" / "tools" / "Blender" / "blender.exe",
        STUDIO_ROOT.parent / "Blender" / "blender.exe",
    ):
        add_cand(p)

    # 4. Windows Registry: Uninstall entries (MSI installs on ANY drive!), App Paths, .blend association
    try:
        import winreg
        for rk in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            # 4a. App Paths & .blend file association
            for sub in (
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\blender.exe",
                r"SOFTWARE\Classes\blendfile\shell\open\command",
                r"SOFTWARE\BlenderFoundation\Blender",
            ):
                try:
                    with winreg.OpenKey(rk, sub) as k:
                        val, _ = winreg.QueryValueEx(k, "")
                        if isinstance(val, str) and "blender.exe" in val.lower():
                            for seg in val.split('"'):
                                if seg.strip().lower().endswith("blender.exe"):
                                    add_cand(pathlib.Path(seg.strip()))
                except OSError:
                    pass
            # 4b. Uninstall registry keys (finds Blender 4.x installed to ANY custom path/drive!)
            for uninst in (
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
            ):
                try:
                    with winreg.OpenKey(rk, uninst) as root_u:
                        n_sub = winreg.QueryInfoKey(root_u)[0]
                        for i in range(n_sub):
                            try:
                                sname = winreg.EnumKey(root_u, i)
                                with winreg.OpenKey(root_u, sname) as sk:
                                    dn = ""
                                    try:
                                        dn = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                                    except OSError:
                                        pass
                                    if "blender" not in dn.lower():
                                        continue
                                    for vname in ("InstallLocation", "DisplayIcon"):
                                        try:
                                            iv = str(winreg.QueryValueEx(sk, vname)[0]).strip().strip('"')
                                            if not iv:
                                                continue
                                            ip = pathlib.Path(iv.split(",")[0])
                                            if ip.is_dir():
                                                add_cand(ip / "blender.exe")
                                            elif ip.name.lower() == "blender.exe":
                                                add_cand(ip)
                                        except OSError:
                                            pass
                            except OSError:
                                pass
                except OSError:
                    pass
    except Exception:
        pass

    # 5. Steam Blender installs
    for sp in _find_steam_blenders():
        add_cand(sp)

    # 6. Program Files / Blender Foundation / root Blender dirs across ALL mounted drives
    for env_k in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        base = os.environ.get(env_k, "")
        if not base:
            continue
        for sub in ("Blender Foundation", r"Programs\Blender Foundation"):
            bf = pathlib.Path(base) / sub
            if bf.is_dir():
                for exe in bf.glob("Blender*/blender.exe"):
                    add_cand(exe)

    for drv in _iter_windows_drives():
        for pat in (
            "Program Files/Blender Foundation/Blender*/blender.exe",
            "Blender Foundation/Blender*/blender.exe",
            "HD2_Blender_Portable/blender.exe",
            "HD2_Blender_Portable/Blender*/blender.exe",
            "Blender*/blender.exe",
            "Tools/Blender*/blender.exe",
            "Apps/Blender*/blender.exe",
        ):
            for exe in drv.glob(pat):
                add_cand(exe)

    # 7. Scoop / Winget / PATH
    home = pathlib.Path.home()
    add_cand(home / "scoop" / "apps" / "blender" / "current" / "blender.exe")
    w = shutil.which("blender")
    if w:
        add_cand(pathlib.Path(w))

    if found:
        found.sort(key=_blender_version_key, reverse=True)
        return str(found[0])
    return ""


def detect_texconv(configured: str = "", blender_exe: str = "") -> str:
    """Auto-detect texconv.exe (prefers bundled assets/bin/texconv.exe -> HD2SDK deps -> PATH)."""
    if configured:
        p = resolve_studio_path(configured)
        if p.is_file():
            return str(p)

    bundled = STUDIO_ROOT / "assets" / "bin" / "texconv.exe"
    if bundled.is_file():
        return str(bundled.resolve())

    if blender_exe:
        _, tc = find_hd2sdk_for_blender(pathlib.Path(blender_exe))
        if tc and tc.is_file():
            return str(tc.resolve())

    local_tc = STUDIO_ROOT / "tools" / "texconv.exe"
    if local_tc.is_file():
        return str(local_tc.resolve())

    w = shutil.which("texconv")
    if w:
        return str(pathlib.Path(w).resolve())

    return ""


def detect_hd2_mods_dir(configured: str = "") -> str:
    """Optional HD2Arsenal/ModManager mods directory for conflict scanning."""
    if configured:
        p = resolve_studio_path(configured)
        if p.is_dir():
            return str(p)
    for cand in (
        STUDIO_ROOT.parent / "hd2arsenal_mods",
        STUDIO_ROOT / "mods_check",
    ):
        if cand.is_dir():
            return str(cand.resolve())
    return ""


def default_config() -> dict:
    return {
        "language": "en",
        "blender_exe": "",
        "texconv_exe": "assets/bin/texconv.exe",
        "hd2_mods_dir": "",
        "models_dir": "models",
        "last_browse_dir": "",
        "temp_dir": "_temp",
        "output_zip": "output/WeaponCharmStudio_Pack.zip",
        "pack_name": "Weapon Charm Studio Pack (All Guns)",
        "addon_path": "mods/babi/weapon_charm_studio",
        "host": "127.0.0.1",
        "port": 8765,
    }


def load_effective_config(cfg_path: pathlib.Path) -> tuple[dict, dict]:
    """Load studio_config.json merged with defaults, auto-detect missing tools,
    and return (raw_saved_cfg, effective_resolved_cfg)."""
    raw = default_config()
    if cfg_path.exists():
        try:
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                raw.update(saved)
        except Exception:
            pass

    blender = detect_blender(raw.get("blender_exe", ""))
    texconv = detect_texconv(raw.get("texconv_exe", ""), blender)
    hd2_mods = detect_hd2_mods_dir(raw.get("hd2_mods_dir", ""))
    temp_dir = resolve_studio_path(raw.get("temp_dir", ""), "_temp")
    models_dir = resolve_studio_path(raw.get("models_dir", ""), "models")
    output_zip = resolve_studio_path(raw.get("output_zip", ""), "output/WeaponCharmStudio_Pack.zip")

    temp_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)
    output_zip.parent.mkdir(parents=True, exist_ok=True)

    hd2sdk_dir, _ = find_hd2sdk_for_blender(pathlib.Path(blender)) if blender else (None, None)

    last_bd = (raw.get("last_browse_dir") or "").strip()
    if last_bd and not pathlib.Path(last_bd).is_dir():
        last_bd = ""

    lang = str(raw.get("language", "en") or "en").strip().lower()
    if lang not in ("en", "vi"):
        lang = "en"

    eff = {
        "language": lang,
        "studio_root": str(STUDIO_ROOT),
        "python_exe": sys.executable,
        "blender_exe": blender,
        "texconv_exe": texconv,
        "hd2_mods_dir": hd2_mods,
        "models_dir": str(models_dir),
        "last_browse_dir": last_bd,
        "temp_dir": str(temp_dir),
        "output_zip": str(output_zip),
        "pack_name": raw.get("pack_name", "Weapon Charm Studio Pack (All Guns)"),
        "addon_path": raw.get("addon_path", "mods/babi/weapon_charm_studio"),
        "host": raw.get("host", "127.0.0.1"),
        "port": int(raw.get("port", 8765)),
        "health": {
            "blender_ok": bool(blender and pathlib.Path(blender).is_file()),
            "hd2sdk_ok": bool(hd2sdk_dir and hd2sdk_dir.is_dir()),
            "hd2sdk_path": str(hd2sdk_dir) if hd2sdk_dir else "",
            "texconv_ok": bool(texconv and pathlib.Path(texconv).is_file()),
            "mods_scan_enabled": bool(hd2_mods and pathlib.Path(hd2_mods).is_dir()),
        },
    }
    return raw, eff

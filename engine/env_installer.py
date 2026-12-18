"""env_installer.py -
Pure Python stdlib auto-installer & drive picker for HD2 Weapon Charm Studio.
Downloads & installs official Blender 4.5 LTS Portable (download.blender.org)
and HD2SDK-AQ-Edition (github.com/Estecsky/HD2SDK-AQ-Edition) to any user-chosen
drive or folder, creates portable config, enables HD2SDK, and verifies headless load!
"""
import ctypes
import os
import pathlib
import re
import shutil
import string
import subprocess
import time
import urllib.request
import zipfile

STUDIO_ROOT = pathlib.Path(__file__).resolve().parent.parent

BLENDER_INDEX_URL = "https://download.blender.org/release/Blender4.5/"
BLENDER_FALLBACK_FILE = "blender-4.5.18-windows-x64.zip"
HD2SDK_REPO_URL = "https://github.com/Estecsky/HD2SDK-AQ-Edition"
HD2SDK_RELEASES_LATEST = f"{HD2SDK_REPO_URL}/releases/latest"
HD2SDK_MAIN_ZIP = f"{HD2SDK_REPO_URL}/archive/refs/heads/main.zip"
UA_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HD2WeaponCharmStudio/3.6"}

MIN_FREE_GB_FULL = 1.6
MIN_FREE_GB_SDK = 0.2


def _get_drive_type(root_str: str) -> int:
    try:
        return int(ctypes.windll.kernel32.GetDriveTypeW(root_str))
    except Exception:
        return 3


def list_install_drives() -> list:
    """Return available Windows fixed/removable drives with free space & default install folder."""
    drives = []
    studio_drv = str(STUDIO_ROOT.drive).upper() if STUDIO_ROOT.drive else ""
    for ch in string.ascii_uppercase:
        root = f"{ch}:\\"
        if not os.path.exists(root):
            continue
        dtype = _get_drive_type(root)
        # 2 = removable, 3 = fixed local disk (skip CD-ROM=5, remote=4, ram=6)
        if dtype not in (2, 3):
            continue
        try:
            usage = shutil.disk_usage(root)
            free_gb = round(usage.free / (1024 ** 3), 1)
            total_gb = round(usage.total / (1024 ** 3), 1)
        except OSError:
            continue
        drives.append({
            "drive": f"{ch}:",
            "root": root,
            "free_gb": free_gb,
            "total_gb": total_gb,
            "enough_space": free_gb >= MIN_FREE_GB_FULL,
            "is_studio_drive": (f"{ch}:" == studio_drv),
            "default_path": f"{ch}:\\HD2_Blender_Portable",
        })

    # Pick recommended drive: studio drive if >= 2 GB free, else non-C fixed drive with most free space, else most free space
    rec_idx = -1
    for i, d in enumerate(drives):
        if d["is_studio_drive"] and d["free_gb"] >= 2.0:
            rec_idx = i
            break
    if rec_idx < 0 and drives:
        cands = [i for i, d in enumerate(drives) if d["enough_space"]]
        if cands:
            cands.sort(key=lambda i: (0 if drives[i]["drive"] != "C:" else 1, -drives[i]["free_gb"]))
            rec_idx = cands[0]
        else:
            rec_idx = 0
    for i, d in enumerate(drives):
        d["recommended"] = (i == rec_idx)
    return drives


def _http_get_text(url: str, timeout: int = 15) -> tuple:
    req = urllib.request.Request(url, headers=UA_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.geturl(), resp.read().decode("utf-8", errors="replace")


def resolve_blender_45_url() -> tuple:
    """Return (download_url, version_label, filename) for latest Blender 4.5 LTS portable ZIP."""
    try:
        _, html = _http_get_text(BLENDER_INDEX_URL, timeout=15)
        zips = sorted(
            set(re.findall(r"blender-4\.5\.\d+-windows-x64\.zip", html)),
            key=lambda s: [int(x) for x in re.findall(r"\d+", s)],
        )
        if zips:
            fn = zips[-1]
            m = re.search(r"blender-(4\.5\.\d+)", fn)
            ver = m.group(1) if m else "4.5 LTS"
            return BLENDER_INDEX_URL + fn, f"Blender {ver} LTS", fn
    except Exception:
        pass
    return BLENDER_INDEX_URL + BLENDER_FALLBACK_FILE, "Blender 4.5.18 LTS", BLENDER_FALLBACK_FILE


def resolve_hd2sdk_url() -> tuple:
    """Return (download_url, version_label, filename) for latest HD2SDK-AQ-Edition release ZIP."""
    try:
        final_url, _ = _http_get_text(HD2SDK_RELEASES_LATEST, timeout=15)
        tag = final_url.rstrip("/").split("/")[-1]
        if tag and tag.lower() != "releases":
            _, html = _http_get_text(f"{HD2SDK_REPO_URL}/releases/expanded_assets/{tag}", timeout=15)
            hrefs = re.findall(r'href="([^"]+/releases/download/[^"]+\.zip)"', html)
            if hrefs:
                rel_path = hrefs[0]
                full_url = rel_path if rel_path.startswith("http") else ("https://github.com" + rel_path)
                fn = full_url.split("/")[-1]
                return full_url, f"HD2SDK-AQ-Edition {tag}", fn
            # Fallback to tag source archive
            return f"{HD2SDK_REPO_URL}/archive/refs/tags/{tag}.zip", f"HD2SDK-AQ-Edition {tag}", f"HD2SDK-{tag}.zip"
    except Exception:
        pass
    return HD2SDK_MAIN_ZIP, "HD2SDK-AQ-Edition (main)", "HD2SDK-AQ-Edition-main.zip"


def _check_cancel(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Installation cancelled by user.")


def download_file(url: str, dst_path: pathlib.Path, label: str, p_start: int, p_end: int,
                  progress_cb=None, log_cb=None, cancel_event=None):
    """Stream-download URL to dst_path atomically with progress & speed reporting."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    part = dst_path.with_suffix(dst_path.suffix + ".part")
    if part.exists():
        part.unlink(missing_ok=True)

    if log_cb:
        log_cb(f"[SETUP] Downloading {label}: {url}")

    req = urllib.request.Request(url, headers=UA_HEADERS)
    t0 = time.monotonic()
    last_emit = 0.0
    got = 0
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            with open(part, "wb") as f:
                while True:
                    _check_cancel(cancel_event)
                    chunk = resp.read(262144)  # 256 KB
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    now = time.monotonic()
                    if progress_cb and (now - last_emit >= 0.25):
                        last_emit = now
                        elapsed = max(now - t0, 0.1)
                        mb_s = (got / (1024 * 1024)) / elapsed
                        got_mb = got / (1024 * 1024)
                        if total > 0:
                            frac = min(1.0, got / total)
                            pct = int(p_start + (p_end - p_start) * frac)
                            tot_mb = total / (1024 * 1024)
                            progress_cb(
                                "download", pct,
                                f"Downloading {label}: {got_mb:.1f} / {tot_mb:.1f} MB ({mb_s:.1f} MB/s)",
                                f"Đang tải {label}: {got_mb:.1f} / {tot_mb:.1f} MB ({mb_s:.1f} MB/s)",
                            )
                        else:
                            pct = min(p_end - 1, p_start + int((p_end - p_start) * 0.5))
                            progress_cb(
                                "download", pct,
                                f"Downloading {label}: {got_mb:.1f} MB ({mb_s:.1f} MB/s)",
                                f"Đang tải {label}: {got_mb:.1f} MB ({mb_s:.1f} MB/s)",
                            )
        if dst_path.exists():
            dst_path.unlink(missing_ok=True)
        part.replace(dst_path)
        if log_cb:
            log_cb(f"[SETUP] Downloaded {label} ({got / (1024 * 1024):.1f} MB).")
    except Exception:
        part.unlink(missing_ok=True)
        raise


def _safe_extract_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, rel_parts: list, dst_root: pathlib.Path):
    if not rel_parts:
        return
    clean_parts = [p for p in rel_parts if p and p not in (".", "..")]
    if not clean_parts:
        return
    target = (dst_root / pathlib.Path(*clean_parts)).resolve()
    target.relative_to(dst_root.resolve())  # ZipSlip guard
    if info.is_dir():
        target.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out, length=262144)


def extract_blender_zip(zip_path: pathlib.Path, install_dir: pathlib.Path,
                        progress_cb=None, log_cb=None, cancel_event=None) -> pathlib.Path:
    """Extract official Blender 4.5 portable ZIP directly into install_dir (stripping outer folder)."""
    install_dir.mkdir(parents=True, exist_ok=True)
    if log_cb:
        log_cb(f"[SETUP] Extracting Blender to {install_dir} ...")

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        # Detect single common top-level wrapper folder (e.g. blender-4.5.18-windows-x64/)
        top_dirs = {i.filename.replace("\\", "/").split("/")[0] for i in infos if i.filename.strip("/")}
        strip_top = (len(top_dirs) == 1)
        total = max(len(infos), 1)
        last_emit = 0.0
        for idx, info in enumerate(infos):
            _check_cancel(cancel_event)
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
            if strip_top and len(parts) > 0:
                parts = parts[1:]
            _safe_extract_member(zf, info, parts, install_dir)
            now = time.monotonic()
            if progress_cb and (now - last_emit >= 0.25 or idx == total - 1):
                last_emit = now
                pct = int(50 + 25 * ((idx + 1) / total))
                progress_cb(
                    "extract_blender", pct,
                    f"Extracting Blender: {idx + 1:,} / {total:,} files",
                    f"Đang giải nén Blender: {idx + 1:,} / {total:,} tệp",
                )

    blender_exe = install_dir / "blender.exe"
    if not blender_exe.is_file():
        # Fallback search 1 level down
        found = list(install_dir.glob("*/blender.exe"))
        if found:
            blender_exe = found[0]
    if not blender_exe.is_file():
        raise RuntimeError(f"blender.exe was not found inside {install_dir} after extraction!")

    # Create portable/ folder so Blender 4.5 runs in 100% self-contained portable mode!
    (blender_exe.parent / "portable" / "scripts" / "addons").mkdir(parents=True, exist_ok=True)
    if log_cb:
        log_cb(f"[SETUP] Blender Portable ready: {blender_exe}")
    return blender_exe


def _detect_blender_addons_dir(blender_exe: pathlib.Path) -> pathlib.Path:
    """Return the exact scripts/addons directory for portable or standard Blender 4.x installs."""
    bdir = blender_exe.parent
    if (bdir / "portable").is_dir():
        d = bdir / "portable" / "scripts" / "addons"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # Standard installed Blender: find version folder (e.g. 4.5) -> %APPDATA%\Blender Foundation\Blender\4.5\scripts\addons
    ver_str = ""
    for sub in sorted(bdir.iterdir(), reverse=True):
        if sub.is_dir() and re.fullmatch(r"\d+\.\d+", sub.name):
            ver_str = sub.name
            break
    if not ver_str:
        m = re.search(r"(\d+\.\d+)", bdir.name)
        ver_str = m.group(1) if m else "4.5"

    appdata = os.environ.get("APPDATA", "")
    if appdata:
        d = pathlib.Path(appdata) / "Blender Foundation" / "Blender" / ver_str / "scripts" / "addons"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # Fallback: portable inside Blender folder
    d = bdir / "portable" / "scripts" / "addons"
    d.mkdir(parents=True, exist_ok=True)
    return d


def install_hd2sdk_zip(zip_path: pathlib.Path, blender_exe: pathlib.Path,
                       progress_cb=None, log_cb=None, cancel_event=None) -> pathlib.Path:
    """Extract HD2SDK-AQ-Edition cleanly into Blender's addons/HD2SDK-AQ-Edition/ and enable it!"""
    addons_dir = _detect_blender_addons_dir(blender_exe)
    target_dir = addons_dir / "HD2SDK-AQ-Edition"
    staging_dir = addons_dir / f"_hd2sdk_staging_{int(time.time())}"
    if log_cb:
        log_cb(f"[SETUP] Installing HD2SDK-AQ-Edition into: {target_dir}")

    if progress_cb:
        progress_cb("extract_sdk", 84, "Extracting HD2SDK-AQ-Edition...", "Đang giải nén addon HD2SDK-AQ-Edition...")

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            # Locate the directory containing the root __init__.py with bl_info
            prefix_parts = []
            for info in infos:
                norm = info.filename.replace("\\", "/")
                if norm.endswith("/__init__.py") or norm == "__init__.py":
                    try:
                        head = zf.read(info)[:1024].decode("utf-8", errors="ignore")
                    except Exception:
                        head = ""
                    if "bl_info" in head or "HD2SDK" in head or "Helldivers" in head:
                        parts = [p for p in norm.split("/") if p]
                        prefix_parts = parts[:-1]  # strip __init__.py
                        break
            if not prefix_parts:
                top_dirs = {i.filename.replace("\\", "/").split("/")[0] for i in infos if i.filename.strip("/")}
                if len(top_dirs) == 1:
                    prefix_parts = [next(iter(top_dirs))]

            staging_dir.mkdir(parents=True, exist_ok=True)
            for info in infos:
                _check_cancel(cancel_event)
                parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
                if prefix_parts:
                    if parts[:len(prefix_parts)] != prefix_parts:
                        continue
                    parts = parts[len(prefix_parts):]
                _safe_extract_member(zf, info, parts, staging_dir)

        if not (staging_dir / "__init__.py").is_file():
            raise RuntimeError("Downloaded HD2SDK archive did not contain a valid Blender addon (__init__.py)!")

        # Copy bundled texconv.exe if HD2SDK deps/texconv.exe is absent
        bundled_tc = STUDIO_ROOT / "assets" / "bin" / "texconv.exe"
        sdk_tc = staging_dir / "deps" / "texconv.exe"
        if bundled_tc.is_file() and not sdk_tc.is_file():
            sdk_tc.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bundled_tc, sdk_tc)

        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        staging_dir.replace(target_dir)
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    # Enable HD2SDK-AQ-Edition inside Blender and persist userpref.blend!
    if progress_cb:
        progress_cb(
            "verify", 92,
            "Enabling HD2SDK-AQ-Edition in Blender & verifying...",
            "Đang bật addon HD2SDK-AQ-Edition trong Blender & kiểm tra...",
        )
    if log_cb:
        log_cb("[SETUP] Enabling HD2SDK-AQ-Edition addon in Blender and saving preferences...")

    verify_expr = (
        "import bpy, sys; "
        "bpy.ops.preferences.addon_enable(module='HD2SDK-AQ-Edition'); "
        "bpy.ops.wm.save_userpref(); "
        "ok = any('HD2SDK' in k and hasattr(m, 'Global_TocManager') for k, m in sys.modules.items()); "
        "print('[SETUP-VERIFY] HD2SDK_LOADED=', ok); "
        "assert ok, 'HD2SDK-AQ-Edition failed to register in Blender!'"
    )
    env = os.environ.copy()
    tmp_dir = STUDIO_ROOT / "_temp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    proc = subprocess.run(
        [str(blender_exe), "--background", "--python-exit-code", "1", "--python-expr", verify_expr],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120,
    )
    if proc.returncode != 0:
        tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-12:]
        raise RuntimeError("Blender failed to enable HD2SDK-AQ-Edition:\n" + "\n".join(tail))

    if log_cb:
        log_cb("[SETUP] Verified: Blender + HD2SDK-AQ-Edition enabled and ready!")
    return target_dir


def run_auto_install(mode: str, install_dir_str: str = "", existing_blender: str = "",
                     log_cb=None, progress_cb=None, cancel_event=None) -> dict:
    """Run full (Blender 4.5 Portable + HD2SDK) or sdk_only (HD2SDK into existing Blender) install."""
    dl_dir = STUDIO_ROOT / "_temp" / "downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)

    blender_exe = None
    blender_ver = ""
    sdk_ver = ""

    if mode == "sdk_only":
        if not existing_blender or not pathlib.Path(existing_blender).is_file():
            raise RuntimeError("No existing blender.exe found. Please select Full Install instead.")
        blender_exe = pathlib.Path(existing_blender).resolve()
        blender_ver = blender_exe.parent.name
        if progress_cb:
            progress_cb("resolve", 5, "Finding latest HD2SDK-AQ-Edition release...", "Đang tìm bản HD2SDK-AQ-Edition mới nhất...")
        sdk_url, sdk_ver, sdk_fn = resolve_hd2sdk_url()
        sdk_zip = dl_dir / sdk_fn
        try:
            download_file(sdk_url, sdk_zip, sdk_ver, 10, 75, progress_cb=progress_cb, log_cb=log_cb, cancel_event=cancel_event)
            sdk_dir = install_hd2sdk_zip(sdk_zip, blender_exe, progress_cb=progress_cb, log_cb=log_cb, cancel_event=cancel_event)
        finally:
            sdk_zip.unlink(missing_ok=True)
    else:
        if not install_dir_str or not install_dir_str.strip():
            raise RuntimeError("Please choose an installation drive or folder.")
        install_dir = pathlib.Path(install_dir_str.strip()).resolve()
        # Verify target drive exists and has >= MIN_FREE_GB_FULL free space
        drv_root = install_dir.anchor or str(install_dir)
        if not os.path.exists(drv_root):
            raise RuntimeError(f"Drive or path does not exist: {drv_root}")
        free_gb = shutil.disk_usage(drv_root).free / (1024 ** 3)
        if free_gb < MIN_FREE_GB_FULL:
            raise RuntimeError(f"Not enough free space on {drv_root} ({free_gb:.1f} GB free, need at least {MIN_FREE_GB_FULL} GB).")

        # Put temp download ZIP on the chosen drive/folder so C: drive is NEVER filled!
        dl_dir = install_dir / "_dl_tmp"
        dl_dir.mkdir(parents=True, exist_ok=True)

        if progress_cb:
            progress_cb("resolve", 2, "Resolving official Blender 4.5 LTS & HD2SDK URLs...", "Đang lấy link tải chính thức Blender 4.5 LTS & HD2SDK...")
        b_url, blender_ver, b_fn = resolve_blender_45_url()
        sdk_url, sdk_ver, sdk_fn = resolve_hd2sdk_url()
        b_zip = dl_dir / b_fn
        sdk_zip = dl_dir / sdk_fn
        try:
            download_file(b_url, b_zip, blender_ver, 4, 50, progress_cb=progress_cb, log_cb=log_cb, cancel_event=cancel_event)
            blender_exe = extract_blender_zip(b_zip, install_dir, progress_cb=progress_cb, log_cb=log_cb, cancel_event=cancel_event)
            b_zip.unlink(missing_ok=True)
            download_file(sdk_url, sdk_zip, sdk_ver, 76, 84, progress_cb=progress_cb, log_cb=log_cb, cancel_event=cancel_event)
            sdk_dir = install_hd2sdk_zip(sdk_zip, blender_exe, progress_cb=progress_cb, log_cb=log_cb, cancel_event=cancel_event)
        finally:
            shutil.rmtree(dl_dir, ignore_errors=True)

    if progress_cb:
        progress_cb(
            "done", 100,
            f"All set! {blender_ver} + {sdk_ver} ready.",
            f"Hoàn tất! {blender_ver} + {sdk_ver} đã sẵn sàng.",
        )

    return {
        "blender_exe": str(blender_exe),
        "hd2sdk_dir": str(sdk_dir),
        "blender_ver": blender_ver,
        "sdk_ver": sdk_ver,
    }

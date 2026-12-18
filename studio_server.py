"""studio_server.py -
Portable Local HTTP Studio Server for HD2 Scope Charm Studio (Multi-Charm Pack Builder).
100% pure Python stdlib (zero pip packages, zero hardcoded paths — runs from ANY folder!).
"""
import json, mimetypes, os, pathlib, re, shutil, subprocess, sys, threading, time, uuid, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

STUDIO_ROOT = pathlib.Path(__file__).resolve().parent
CFG_PATH    = STUDIO_ROOT / "studio_config.json"
LIB_PATH    = STUDIO_ROOT / "library.json"
UI_INDEX    = STUDIO_ROOT / "ui" / "index.html"

sys.path.insert(0, str(STUDIO_ROOT / "engine"))
from env_detect import load_effective_config, resolve_studio_path, to_portable_path
from env_installer import list_install_drives, run_auto_install, BLENDER_INDEX_URL, HD2SDK_REPO_URL
from pack_builder import build_multi_charm_pack

STATE_LOCK = threading.Lock()
INSTALL_CANCEL = threading.Event()
JOB_STATE = {
    "busy": False,
    "task": "",
    "logs": [],
    "last_result": None,
    "last_error": None,
    "progress": None,
}


def get_cfg():
    return load_effective_config(CFG_PATH)


def save_raw_cfg(raw_cfg: dict):
    CFG_PATH.write_text(json.dumps(raw_cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def load_lib() -> list:
    if not LIB_PATH.exists():
        return []
    try:
        return json.loads(LIB_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_lib(lib: list):
    LIB_PATH.write_text(json.dumps(lib, indent=2, ensure_ascii=False), encoding="utf-8")


def append_log(msg: str):
    ts = time.strftime("%H:%M:%S")
    with STATE_LOCK:
        JOB_STATE["logs"].append(f"[{ts}] {msg}")
        if len(JOB_STATE["logs"]) > 400:
            JOB_STATE["logs"] = JOB_STATE["logs"][-400:]


def set_progress(stage: str, pct: int, en: str, vi: str):
    with STATE_LOCK:
        JOB_STATE["progress"] = {
            "stage": stage,
            "pct": max(0, min(100, int(pct))),
            "en": en,
            "vi": vi,
        }


def start_job(task_name: str, fn):
    with STATE_LOCK:
        if JOB_STATE["busy"]:
            return False, f"Task already running: {JOB_STATE['task']}"
        JOB_STATE["busy"] = True
        JOB_STATE["task"] = task_name
        JOB_STATE["logs"] = [f"[{time.strftime('%H:%M:%S')}] === Started: {task_name} ==="]
        JOB_STATE["last_result"] = None
        JOB_STATE["last_error"] = None
        JOB_STATE["progress"] = None

    def runner():
        try:
            res = fn()
            with STATE_LOCK:
                JOB_STATE["last_result"] = res
                JOB_STATE["busy"] = False
                JOB_STATE["task"] = ""
            append_log(f"=== COMPLETED: {task_name} ===")
        except Exception as ex:
            with STATE_LOCK:
                JOB_STATE["last_error"] = str(ex)
                JOB_STATE["busy"] = False
                JOB_STATE["task"] = ""
            append_log(f"[ERROR] {ex}")

    threading.Thread(target=runner, daemon=True).start()
    return True, "started"


def run_blender_stream(eff_cfg: dict, script_path: pathlib.Path, extra_args: list):
    blender = eff_cfg.get("blender_exe", "")
    if not blender or not pathlib.Path(blender).is_file():
        raise RuntimeError(
            "blender.exe not found! Open 'Setup & Guide' or 'Settings' (top-right) to auto-install "
            "Blender 4.5 LTS + HD2SDK-AQ-Edition or select your existing blender.exe."
        )
    env = os.environ.copy()
    env["TEMP"] = eff_cfg["temp_dir"]
    env["TMP"]  = eff_cfg["temp_dir"]
    pathlib.Path(eff_cfg["temp_dir"]).mkdir(parents=True, exist_ok=True)
    cmd = [blender, "--background", "--python-exit-code", "1", "--python", str(script_path), "--", *extra_args]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", env=env
    )
    tail_lines = []
    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    skip_noise = (
        "unable to get package",
        "Unable to find original material slot",
        "already in collection 'Collection'",
        "Applied modifier was not first",
    )
    for line in proc.stdout:
        s = ansi_re.sub("", line.rstrip())
        if not s:
            continue
        if any(tok in s for tok in skip_noise):
            continue
        tail_lines.append(s)
        if len(tail_lines) > 40:
            tail_lines = tail_lines[-40:]
        if s.startswith("[") or "Error" in s or "Traceback" in s or "Exception" in s or "Info:" in s:
            append_log(s)
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"Blender exited with error code {rc}:\n" + "\n".join(tail_lines[-12:]))


def list_quick_models(eff_cfg: dict) -> list:
    out = []
    scan_dirs = [
        pathlib.Path(eff_cfg["models_dir"]),
        STUDIO_ROOT / "uploads",
        STUDIO_ROOT.parent,  # convenient if user keeps .glb files right beside ScopeCharmStudio
    ]
    seen = set()
    for d in scan_dirs:
        if not d.is_dir():
            continue
        try:
            items = sorted(d.iterdir())
        except OSError:
            continue
        for p in items:
            if p.is_file() and p.suffix.lower() in (".glb", ".gltf", ".fbx", ".obj"):
                sp = str(p.resolve())
                if sp.lower() not in seen:
                    seen.add(sp.lower())
                    out.append({
                        "name": p.name,
                        "path": sp,
                        "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                    })
    return out


def _ps_escape(s: str) -> str:
    return s.replace("'", "''")


def remember_browse_dir(file_or_dir: pathlib.Path):
    """Remember the user's last opened model folder in studio_config.json (never locks to STUDIO_ROOT)."""
    try:
        target = file_or_dir.parent if file_or_dir.is_file() else file_or_dir
        if not target.is_dir():
            return
        # Skip internal _temp folders
        try:
            target.resolve().relative_to((STUDIO_ROOT / "_temp").resolve())
            return
        except ValueError:
            pass
        raw_cfg, _ = get_cfg()
        new_val = str(target.resolve())
        if raw_cfg.get("last_browse_dir") != new_val:
            raw_cfg["last_browse_dir"] = new_val
            save_raw_cfg(raw_cfg)
    except Exception:
        pass


def native_open_file(title: str, flt: str, init_dir: str) -> str:
    d_str = _ps_escape(init_dir) if (init_dir and pathlib.Path(init_dir).is_dir()) else ""
    init_line = f"$d.InitialDirectory = '{d_str}'; " if d_str else ""
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        f"$d.Title = '{_ps_escape(title)}'; "
        f"$d.Filter = '{_ps_escape(flt)}'; "
        "$d.RestoreDirectory = $true; "
        f"{init_line}"
        "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.FileName }"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True)
    return r.stdout.strip()


def native_open_folder(title: str, init_dir: str) -> str:
    d_str = _ps_escape(init_dir) if (init_dir and pathlib.Path(init_dir).is_dir()) else _ps_escape(str(STUDIO_ROOT))
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"$d.Description = '{_ps_escape(title)}'; "
        f"$d.SelectedPath = '{d_str}'; "
        "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True)
    return r.stdout.strip()


def slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", name.strip()).strip("_").lower()
    return (s[:28] or "charm") + "_" + uuid.uuid4().hex[:6]


class StudioHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def read_json(self) -> dict:
        n = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(n) if n > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        p = parsed.path

        if p == "/" or p == "/index.html":
            html = UI_INDEX.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if p == "/viewer3d.js" or p.startswith("/vendor/"):
            rel_ui = p.lstrip("/")
            fp = (STUDIO_ROOT / "ui" / rel_ui).resolve()
            try:
                fp.relative_to((STUDIO_ROOT / "ui").resolve())
            except ValueError:
                self.send_response(403); self.end_headers(); return
            if not fp.is_file():
                self.send_response(404); self.end_headers(); return
            data = fp.read_bytes()
            ctype = "application/javascript; charset=utf-8" if fp.suffix.lower() == ".js" else (mimetypes.guess_type(str(fp))[0] or "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if p == "/api/state":
            raw_cfg, eff_cfg = get_cfg()
            lib = load_lib()
            with STATE_LOCK:
                st = dict(JOB_STATE)
                st["logs"] = list(JOB_STATE["logs"])
            out_zip = pathlib.Path(eff_cfg["output_zip"])
            self.send_json({
                "config": eff_cfg,
                "raw_config": raw_cfg,
                "library": lib,
                "quick_models": list_quick_models(eff_cfg),
                "job": st,
                "pack_exists": out_zip.exists(),
                "pack_size_mb": round(out_zip.stat().st_size / (1024 * 1024), 2) if out_zip.exists() else 0,
            })
            return

        if p == "/api/setup_info":
            _, eff_cfg = get_cfg()
            self.send_json({
                "ok": True,
                "drives": list_install_drives(),
                "studio_tools_path": str((STUDIO_ROOT / "tools" / "Blender").resolve()),
                "health": eff_cfg["health"],
                "blender_exe": eff_cfg.get("blender_exe", ""),
                "links": {
                    "blender_lts": "https://www.blender.org/download/lts/4-5/",
                    "blender_mirror": BLENDER_INDEX_URL,
                    "hd2sdk_releases": f"{HD2SDK_REPO_URL}/releases/latest",
                    "hd2sdk_repo": HD2SDK_REPO_URL,
                },
            })
            return

        if p == "/api/image" or p == "/api/file":
            qs = parse_qs(parsed.query)
            rel = (qs.get("path") or [""])[0].strip()
            if not rel:
                self.send_response(404); self.end_headers(); return
            fp = pathlib.Path(rel)
            if not fp.is_absolute():
                fp = (STUDIO_ROOT / fp).resolve()
            else:
                fp = fp.resolve()
            # Restrict strictly to files inside STUDIO_ROOT
            try:
                fp.relative_to(STUDIO_ROOT.resolve())
            except ValueError:
                self.send_response(403); self.end_headers(); return
            if not fp.is_file():
                self.send_response(404); self.end_headers(); return
            ext_l = fp.suffix.lower()
            if ext_l == ".glb":
                ctype = "model/gltf-binary"
            elif ext_l == ".gltf":
                ctype = "model/gltf+json"
            else:
                ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
            data = fp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_response(404); self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        p = parsed.path

        if p == "/api/browse_model":
            _, eff = get_cfg()
            # Priority: last_browse_dir -> models_dir (only if it has 3D files) -> Downloads -> Desktop -> empty (Windows default)
            init_d = ""
            lbd = eff.get("last_browse_dir", "")
            if lbd and pathlib.Path(lbd).is_dir():
                init_d = lbd
            else:
                mdir = pathlib.Path(eff["models_dir"])
                has_models = mdir.is_dir() and any(
                    f.is_file() and f.suffix.lower() in (".glb", ".gltf", ".fbx", ".obj")
                    for f in mdir.iterdir()
                )
                if has_models:
                    init_d = str(mdir)
                else:
                    for cand in (pathlib.Path.home() / "Downloads", pathlib.Path.home() / "Desktop"):
                        if cand.is_dir():
                            init_d = str(cand)
                            break
            chosen = native_open_file(
                "Select 3D Model for Weapon Charm Studio",
                "3D Models (*.glb;*.gltf;*.fbx;*.obj)|*.glb;*.gltf;*.fbx;*.obj|All Files (*.*)|*.*",
                init_d,
            )
            if chosen:
                remember_browse_dir(pathlib.Path(chosen))
            self.send_json({"ok": True, "path": chosen})
            return

        if p == "/api/browse_exe":
            body = self.read_json()
            kind = body.get("kind", "blender")
            _, eff = get_cfg()
            cur = eff.get("blender_exe" if kind == "blender" else "texconv_exe", "")
            init_d = str(pathlib.Path(cur).parent) if (cur and pathlib.Path(cur).exists()) else r"C:\Program Files\Blender Foundation"
            title = "Select blender.exe (Blender 4.x with HD2SDK)" if kind == "blender" else "Select texconv.exe"
            chosen = native_open_file(title, "Executable (*.exe)|*.exe|All Files (*.*)|*.*", init_d)
            self.send_json({"ok": True, "path": chosen})
            return

        if p == "/api/browse_folder":
            body = self.read_json()
            cur = body.get("current", "")
            init_d = str(resolve_studio_path(cur)) if cur else str(STUDIO_ROOT)
            chosen = native_open_folder(body.get("title", "Select Folder"), init_d)
            self.send_json({"ok": True, "path": chosen})
            return

        if p == "/api/autodetect":
            raw_cfg, _ = get_cfg()
            raw_cfg["blender_exe"] = ""
            raw_cfg["texconv_exe"] = "assets/bin/texconv.exe"
            raw_cfg["hd2_mods_dir"] = ""
            save_raw_cfg(raw_cfg)
            raw_cfg, eff_cfg = get_cfg()
            self.send_json({"ok": True, "config": eff_cfg, "raw_config": raw_cfg})
            return

        if p == "/api/open_output_folder":
            _, eff = get_cfg()
            out_zip = pathlib.Path(eff["output_zip"])
            if out_zip.exists():
                subprocess.Popen(["explorer", "/select,", str(out_zip)])
            else:
                out_zip.parent.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(["explorer", str(out_zip.parent)])
            self.send_json({"ok": True})
            return

        if p == "/api/config":
            body = self.read_json()
            raw_cfg, _ = get_cfg()
            if "language" in body and isinstance(body["language"], str):
                lv = body["language"].strip().lower()
                if lv in ("en", "vi"):
                    raw_cfg["language"] = lv
            for k in ("pack_name", "output_zip", "blender_exe", "texconv_exe", "hd2_mods_dir", "models_dir"):
                if k in body and isinstance(body[k], str):
                    val = body[k].strip()
                    if k in ("output_zip", "blender_exe", "texconv_exe", "hd2_mods_dir", "models_dir") and val:
                        val = to_portable_path(resolve_studio_path(val))
                    raw_cfg[k] = val
            save_raw_cfg(raw_cfg)
            raw_cfg, eff_cfg = get_cfg()
            self.send_json({"ok": True, "config": eff_cfg, "raw_config": raw_cfg})
            return

        if p == "/api/auto_install":
            body = self.read_json()
            if body.get("consent") is not True:
                self.send_json({"ok": False, "error": "Explicit user consent is required before downloading/installing."}, 400)
                return
            mode = str(body.get("mode") or "full").strip().lower()
            if mode not in ("full", "sdk_only"):
                mode = "full"
            install_dir = str(body.get("install_dir") or "").strip()
            _, eff = get_cfg()
            existing_blender = eff.get("blender_exe", "")
            if mode == "full" and not install_dir:
                self.send_json({"ok": False, "error": "Please select an installation drive or folder."}, 400)
                return
            if mode == "sdk_only" and (not existing_blender or not pathlib.Path(existing_blender).is_file()):
                self.send_json({"ok": False, "error": "No existing blender.exe detected. Choose Full Install instead."}, 400)
                return

            INSTALL_CANCEL.clear()
            task_lbl = "Auto-Install HD2SDK-AQ-Edition" if mode == "sdk_only" else "Auto-Install Blender 4.5 LTS + HD2SDK"

            def do_install():
                res = run_auto_install(
                    mode=mode,
                    install_dir_str=install_dir,
                    existing_blender=existing_blender,
                    log_cb=append_log,
                    progress_cb=set_progress,
                    cancel_event=INSTALL_CANCEL,
                )
                raw_cfg, _ = get_cfg()
                raw_cfg["blender_exe"] = to_portable_path(pathlib.Path(res["blender_exe"]))
                save_raw_cfg(raw_cfg)
                append_log(f"[SETUP] Saved blender_exe to studio_config.json: {raw_cfg['blender_exe']}")
                return {"kind": "auto_install", "install": res}

            ok, msg = start_job(task_lbl, do_install)
            self.send_json({"ok": ok, "message": msg}, 200 if ok else 409)
            return

        if p == "/api/cancel_install":
            INSTALL_CANCEL.set()
            append_log("[SETUP] Cancellation requested...")
            self.send_json({"ok": True})
            return

        if p == "/api/inspect":
            body = self.read_json()
            mpath = pathlib.Path(body.get("model_path", "").strip())
            if not mpath.is_file():
                self.send_json({"ok": False, "error": f"File not found: {mpath}"}, 400)
                return
            remember_browse_dir(mpath)
            _, eff = get_cfg()
            if not eff["health"]["blender_ok"]:
                self.send_json({"ok": False, "error": "Blender not found! Open Setup & Guide to auto-install or select blender.exe in Settings."}, 400)
                return
            insp_dir = STUDIO_ROOT / "_temp" / "inspect_cache"
            insp_dir.mkdir(parents=True, exist_ok=True)
            # Prune old cache files (keep last 3 inspects so _temp stays tidy)
            old_glbs = sorted(insp_dir.glob("insp_*.glb"), key=lambda x: x.stat().st_mtime, reverse=True)
            for old in old_glbs[3:]:
                for suf in (".glb", ".json", ".png"):
                    try: old.with_suffix(suf).unlink(missing_ok=True)
                    except Exception: pass
            tag = uuid.uuid4().hex[:8]
            out_json = insp_dir / f"insp_{tag}.json"
            out_png  = insp_dir / f"insp_{tag}.png"
            out_glb  = insp_dir / f"insp_{tag}.glb"

            def do_inspect():
                append_log(f"Inspecting 3D model: {mpath.name} ...")
                run_blender_stream(eff, STUDIO_ROOT / "engine" / "blender_inspect.py", [str(mpath), str(out_json), str(out_png), str(out_glb)])
                res = json.loads(out_json.read_text(encoding="utf-8"))
                append_log(f"Detected {len(res['meshes'])} mesh(es), {len(res['animations'])} animation(s), {res['bone_count']} bone(s).")
                return {"kind": "inspect", "data": res}

            ok, msg = start_job(f"Inspect {mpath.name}", do_inspect)
            self.send_json({"ok": ok, "message": msg}, 200 if ok else 409)
            return

        if p == "/api/compile_charm":
            body = self.read_json()
            mpath = pathlib.Path(body.get("model_path", "").strip())
            if not mpath.is_file():
                self.send_json({"ok": False, "error": f"File not found: {mpath}"}, 400)
                return
            _, eff = get_cfg()
            if not eff["health"]["blender_ok"]:
                self.send_json({"ok": False, "error": "Blender not found! Open Setup & Guide to auto-install or select blender.exe in Settings."}, 400)
                return
            if not eff["health"]["hd2sdk_ok"]:
                self.send_json({"ok": False, "error": "HD2SDK-AQ-Edition addon not found in Blender! Open Setup & Guide to auto-install it."}, 400)
                return
            if not eff["health"]["texconv_ok"]:
                self.send_json({"ok": False, "error": "texconv.exe not found! Check Settings."}, 400)
                return

            name = str(body.get("name") or mpath.stem).strip()[:40]
            cid = str(body.get("id") or "").strip() or slugify(name)
            cdir = STUDIO_ROOT / "charms" / cid
            cdir.mkdir(parents=True, exist_ok=True)
            job_file = pathlib.Path(eff["temp_dir"]) / f"compile_job_{cid}.json"
            anim_seq = body.get("animations")
            def _opt_float(v):
                if v is None or v == "":
                    return None
                try:
                    return max(0.0, float(v))
                except Exception:
                    return None
            if isinstance(anim_seq, list) and len(anim_seq) > 0:
                seq_norm = []
                for item in anim_seq:
                    if isinstance(item, dict) and item.get("name"):
                        seq_norm.append({
                            "name": str(item["name"]),
                            "repeat": max(1, min(5, int(item.get("repeat", 1)))),
                            "start_s": _opt_float(item.get("start_s")),
                            "end_s": _opt_float(item.get("end_s")),
                        })
                    elif isinstance(item, str) and item.strip():
                        seq_norm.append({"name": item.strip(), "repeat": 1, "start_s": None, "end_s": None})
            else:
                seq_norm = []
            anim_single = str(body.get("animation") or "__STATIC__")
            anim_start_s = _opt_float(body.get("anim_start_s"))
            anim_end_s = _opt_float(body.get("anim_end_s"))
            def _fmt_clip_lbl(nm, rep=1, ts=None, te=None):
                s = nm
                if ts is not None or te is not None:
                    a_s = f"{ts:.1f}" if ts is not None else "0"
                    b_s = f"{te:.1f}" if te is not None else "end"
                    s += f"[{a_s}-{b_s}s]"
                if rep > 1:
                    s += f"x{rep}"
                return s
            anim_label = (
                " -> ".join(_fmt_clip_lbl(x["name"], x["repeat"], x["start_s"], x["end_s"]) for x in seq_norm)
                if seq_norm else (_fmt_clip_lbl(anim_single, 1, anim_start_s, anim_end_s) if anim_single != "__STATIC__" else anim_single)
            )
            animate_mouth = bool(body.get("animate_mouth", True))
            job_cfg = {
                "model_path": str(mpath),
                "out_dir": str(cdir),
                "texconv_exe": eff["texconv_exe"],
                "keep_meshes": list(body.get("keep_meshes") or []),
                "animation": anim_single,
                "anim_start_s": anim_start_s,
                "anim_end_s": anim_end_s,
                "animations": seq_norm,
                "animate_mouth": animate_mouth,
                "height_cm": float(body.get("height_cm", 4.8)),
                "yaw_deg": float(body.get("yaw_deg", 16.0)),
                "max_bones": int(body.get("max_bones", 64)),
                "brightness": float(body.get("brightness", 1.0)),
            }
            job_file.write_text(json.dumps(job_cfg, indent=2, ensure_ascii=False), encoding="utf-8")

            def do_compile():
                append_log(f"Compiling charm '{name}' ({anim_label}, {job_cfg['height_cm']} cm, mouth_anim={animate_mouth})...")
                try:
                    run_blender_stream(eff, STUDIO_ROOT / "engine" / "blender_compile_charm.py", [str(job_file)])
                finally:
                    try:
                        job_file.unlink(missing_ok=True)
                    except Exception:
                        pass
                clip = json.loads((cdir / "anim_clip.json").read_text(encoding="utf-8"))
                entry = {
                    "id": cid,
                    "name": name,
                    "model_name": mpath.name,
                    "keep_meshes": job_cfg["keep_meshes"],
                    "animation": anim_label,
                    "animations": seq_norm,
                    "animate_mouth": animate_mouth,
                    "height_cm": job_cfg["height_cm"],
                    "yaw_deg": job_cfg["yaw_deg"],
                    "max_bones": job_cfg["max_bones"],
                    "brightness": job_cfg["brightness"],
                    "enabled": True,
                    "status": "compiled",
                    "verts": clip.get("verts", 0),
                    "polys": clip.get("polys", 0),
                    "bone_count": len(clip.get("all_bones", [])),
                    "anim_bones": len(clip.get("animated_bones", [])),
                    "duration": clip.get("duration", 0),
                    "fk_verify_png": clip.get("fk_verify_png", f"charms/{cid}/fk_verify.png"),
                    "atlas_preview_png": clip.get("atlas_preview_png", f"charms/{cid}/atlas_preview.png"),
                }
                lib = load_lib()
                replaced = False
                for i, it in enumerate(lib):
                    if it["id"] == cid:
                        lib[i] = entry; replaced = True; break
                if not replaced:
                    lib.append(entry)
                save_lib(lib)
                append_log(f"Compiled & saved '{name}' to library ({entry['verts']} verts, {entry['anim_bones']} animated bones)!")
                return {"kind": "compile", "charm": entry}

            ok, msg = start_job(f"Compile charm '{name}'", do_compile)
            self.send_json({"ok": ok, "message": msg}, 200 if ok else 409)
            return

        if p == "/api/toggle_charm":
            body = self.read_json()
            cid = body.get("id")
            lib = load_lib()
            for it in lib:
                if it["id"] == cid:
                    it["enabled"] = bool(body.get("enabled", True))
                    break
            save_lib(lib)
            self.send_json({"ok": True, "library": lib})
            return

        if p == "/api/rename_charm":
            body = self.read_json()
            cid = body.get("id")
            new_name = str(body.get("name", "")).strip()[:40]
            if not new_name:
                self.send_json({"ok": False, "error": "Name cannot be empty."}, 400); return
            lib = load_lib()
            for it in lib:
                if it["id"] == cid:
                    it["name"] = new_name; break
            save_lib(lib)
            self.send_json({"ok": True, "library": lib})
            return

        if p == "/api/delete_charm":
            body = self.read_json()
            cid = body.get("id")
            lib = [it for it in load_lib() if it["id"] != cid]
            save_lib(lib)
            cdir = STUDIO_ROOT / "charms" / str(cid)
            try:
                cdir.resolve().relative_to((STUDIO_ROOT / "charms").resolve())
                if cdir.exists():
                    shutil.rmtree(cdir, ignore_errors=True)
            except ValueError:
                pass
            self.send_json({"ok": True, "library": lib})
            return

        if p == "/api/build_pack":
            _, eff = get_cfg()
            lib = load_lib()

            def do_build():
                res = build_multi_charm_pack(STUDIO_ROOT, eff, lib, log_fn=append_log)
                return {"kind": "build_pack", "pack": res}

            ok, msg = start_job("Build Multi-Charm Pack (.zip)", do_build)
            self.send_json({"ok": ok, "message": msg}, 200 if ok else 409)
            return

        self.send_response(404); self.end_headers()


def main():
    _, eff = get_cfg()
    host = eff.get("host", "127.0.0.1")
    port = int(eff.get("port", 8765))
    if "--port" in sys.argv:
        idx = sys.argv.index("--port")
        if idx + 1 < len(sys.argv):
            port = int(sys.argv[idx + 1])
    srv = ThreadingHTTPServer((host, port), StudioHandler)
    url = f"http://{host}:{port}"
    h = eff["health"]
    print("=======================================================")
    print("  HD2 WEAPON CHARM STUDIO v3.6 (EN/VI · Auto-Setup · AlphaClip Mouth)")
    print(f"  Root   : {STUDIO_ROOT}")
    print(f"  URL    : {url}")
    print(f"  Lang   : {eff.get('language', 'en').upper()}")
    print(f"  Blender: {'OK -> ' + eff['blender_exe'] if h['blender_ok'] else 'NOT FOUND (open Setup Wizard in browser)'}")
    print(f"  HD2SDK : {'OK' if h['hd2sdk_ok'] else 'NOT FOUND (open Setup Wizard in browser)'}")
    print(f"  texconv: {'OK' if h['texconv_ok'] else 'NOT FOUND'}")
    print("  Press Ctrl+C to stop.")
    print("=======================================================")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Weapon Charm Studio...")
        srv.shutdown()


if __name__ == "__main__":
    main()

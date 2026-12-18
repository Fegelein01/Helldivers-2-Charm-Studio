// viewer3d.js - Offline Interactive Three.js 3D Mesh & Animation Previewer
// for HD2 Scope Charm Studio. Supports:
//  - 360° Orbit / Zoom / Pan
//  - Real-time Mesh Visibility toggle synced 1:1 with Blender mesh checkboxes
//  - Hover-to-highlight (including translucent peek for hidden meshes!)
//  - Click / Double-click directly on 3D model to locate or toggle a mesh
//  - Live Animation playback & Yaw facing preview
import * as THREE from './vendor/three.module.min.js';
import { OrbitControls } from './vendor/OrbitControls.js';
import { GLTFLoader } from './vendor/GLTFLoader.js';

class Studio3DViewer {
  constructor() {
    this.container = null;
    this.renderer = null;
    this.scene = null;
    this.camera = null;
    this.controls = null;
    this.rootGroup = null;
    this.modelRoot = null;
    this.gridHelper = null;
    this.frontArrow = null;
    this.mixer = null;
    this.clips = [];
    this.activeAction = null;
    this._seqList = [];
    this._seqIdx = 0;
    this._seqStepLoop = 0;
    this._seqListener = null;
    this._trimStart = 0;
    this._trimEnd = null;
    this._lastTimeNotify = 0;
    this.playing = true;
    this.clock = new THREE.Clock();
    this.meshBuckets = new Map(); // blenderMeshName -> [THREE.Mesh, ...]
    this.visibleSet = new Set();
    this.hoveredName = null;
    this.origMaterials = new Map(); // THREE.Mesh -> orig material(s)
    this.initialNodeStates = new Map(); // THREE.Object3D -> {pos, quat, scale, morphs}
    this.autoMouthSync = true;
    this.isAnimating = false;
    this.brightMode = false;
    this.hemiLight = null;
    this.keyLight = null;
    this.fillLight = null;
    this.raycaster = new THREE.Raycaster();
    this.pointer = new THREE.Vector2();
    this.onPickMesh = null;
    this.onToggleMesh = null;
    this.onStatus = null;
    this.onTimeUpdate = null;
    this._initialized = false;
    this._animFrame = null;
    this._yawDeg = 16;
  }

  init(containerEl, callbacks = {}) {
    this.container = containerEl;
    this.onPickMesh = callbacks.onPickMesh || null;
    this.onToggleMesh = callbacks.onToggleMesh || null;
    this.onStatus = callbacks.onStatus || null;
    this.onTimeUpdate = callbacks.onTimeUpdate || null;
    if (this._initialized) {
      this.resize();
      return;
    }

    const w = Math.max(containerEl.clientWidth || 420, 200);
    const h = Math.max(containerEl.clientHeight || 320, 200);

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x0f131a);

    this.camera = new THREE.PerspectiveCamera(40, w / h, 0.01, 200);
    this.camera.position.set(0.7, 0.9, 2.2);

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(w, h);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.15;
    containerEl.innerHTML = '';
    containerEl.appendChild(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.target.set(0, 0.5, 0);

    this.hemiLight = new THREE.HemisphereLight(0xf0f6ff, 0x263042, 1.35);
    this.scene.add(this.hemiLight);
    this.keyLight = new THREE.DirectionalLight(0xffffff, 1.85);
    this.keyLight.position.set(2.5, 4.0, 3.0);
    this.scene.add(this.keyLight);
    this.fillLight = new THREE.DirectionalLight(0xb8d4ff, 0.85);
    this.fillLight.position.set(-2.5, 1.8, -2.5);
    this.scene.add(this.fillLight);

    // Subtle studio floor grid + golden arrow showing "front" (+Z in glTF)
    this.gridHelper = new THREE.GridHelper(2.4, 16, 0x3b4454, 0x1e2530);
    this.scene.add(this.gridHelper);

    this.frontArrow = new THREE.ArrowHelper(
      new THREE.Vector3(0, 0, 1),
      new THREE.Vector3(0, 0.005, 0),
      0.85,
      0xf5c518,
      0.16,
      0.1
    );
    this.scene.add(this.frontArrow);

    this.rootGroup = new THREE.Group();
    this.scene.add(this.rootGroup);

    // Click & double-click picking directly on the 3D model
    let downPos = null;
    this.renderer.domElement.addEventListener('pointerdown', (e) => {
      downPos = { x: e.clientX, y: e.clientY };
    });
    this.renderer.domElement.addEventListener('pointerup', (e) => {
      if (!downPos) return;
      const dist = Math.hypot(e.clientX - downPos.x, e.clientY - downPos.y);
      downPos = null;
      if (dist > 5) return; // was an orbit drag, not a click
      const picked = this._raycastMesh(e);
      if (picked && this.onPickMesh) this.onPickMesh(picked);
    });
    this.renderer.domElement.addEventListener('dblclick', (e) => {
      const picked = this._raycastMesh(e);
      if (picked && this.onToggleMesh) this.onToggleMesh(picked);
    });

    window.addEventListener('resize', () => this.resize());
    if (typeof ResizeObserver !== 'undefined') {
      new ResizeObserver(() => this.resize()).observe(containerEl);
    }

    this._initialized = true;
    const tick = () => {
      this._animFrame = requestAnimationFrame(tick);
      const dt = Math.min(this.clock.getDelta(), 0.05);
      if (this.mixer && this.playing) {
        this.mixer.update(dt);
        this._enforcePlaybackBounds();
      }
      this._emitTimeUpdate(false);
      this.controls.update();
      this.renderer.render(this.scene, this.camera);
    };
    tick();
  }

  resize() {
    if (!this._initialized || !this.container) return;
    const w = this.container.clientWidth;
    const h = this.container.clientHeight;
    if (w < 20 || h < 20) return;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h);
  }

  _setStatus(txt) {
    if (this.onStatus) this.onStatus(txt);
  }

  _clearModel() {
    if (this.mixer) {
      if (this._seqListener) {
        this.mixer.removeEventListener('finished', this._seqListener);
        this._seqListener = null;
      }
      this.mixer.stopAllAction();
      this.mixer = null;
    }
    this._seqList = [];
    this._seqIdx = 0;
    this.activeAction = null;
    this.clips = [];
    this.meshBuckets.clear();
    this.origMaterials.clear();
    this.initialNodeStates.clear();
    this.hoveredName = null;
    if (this.modelRoot) {
      this.rootGroup.remove(this.modelRoot);
      this.modelRoot.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        if (obj.material) {
          const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
          mats.forEach((m) => { if (m && m.dispose) m.dispose(); });
        }
      });
      this.modelRoot = null;
    }
  }

  _normalizeName(s) {
    return (s || '').replace(/\.\d{3}$/, '').replace(/_\d+$/, '').toLowerCase();
  }

  _resolveBlenderMeshName(threeObj, blenderNames) {
    // 1. Explicit Blender custom property tag (from glTF extras)
    let cur = threeObj;
    for (let depth = 0; cur && depth < 3; depth++, cur = cur.parent) {
      const tag = cur.userData && cur.userData.blender_mesh_name;
      if (tag && blenderNames.includes(tag)) return tag;
    }
    // 2. Exact match on mesh or immediate parent node name
    const candidates = [threeObj.name, threeObj.parent ? threeObj.parent.name : ''].filter(Boolean);
    for (const c of candidates) {
      if (blenderNames.includes(c)) return c;
    }
    // 3. Match stripping Blender .001/.002 or glTF _1/_2 multi-primitive suffix
    for (const c of candidates) {
      const nc = this._normalizeName(c);
      for (const bn of blenderNames) {
        if (this._normalizeName(bn) === nc) return bn;
      }
    }
    // 4. Case-insensitive prefix match (e.g. CH0255_Body_primitive0 -> CH0255_Body)
    for (const c of candidates) {
      const cl = c.toLowerCase();
      for (const bn of blenderNames) {
        const bnl = bn.replace(/\.\d{3}$/, '').toLowerCase();
        if (bnl.length >= 3 && (cl.startsWith(bnl + '_') || cl.startsWith(bnl + '.'))) {
          return bn;
        }
      }
    }
    return threeObj.name || (threeObj.parent ? threeObj.parent.name : 'Mesh');
  }

  async loadModel(glbUrl, blenderMeshList, initialVisibleNames, initialAnimName, yawDeg = 16) {
    this._clearModel();
    this._yawDeg = yawDeg;
    this._setStatus(window.studioT ? window.studioT('v3d_loading') : 'Loading 3D model...');

    const blenderNames = (blenderMeshList || []).map((m) => m.name);
    const loader = new GLTFLoader();

    return new Promise((resolve, reject) => {
      loader.load(
        glbUrl,
        (gltf) => {
          this.modelRoot = gltf.scene;
          this.clips = gltf.animations || [];

          // Normalize model scale so tallest dimension is ~1.2 units, resting cleanly on Y=0
          const rawBox = new THREE.Box3().setFromObject(this.modelRoot);
          const rawSize = new THREE.Vector3();
          const rawCenter = new THREE.Vector3();
          rawBox.getSize(rawSize);
          rawBox.getCenter(rawCenter);
          const maxDim = Math.max(rawSize.x, rawSize.y, rawSize.z, 0.01);
          const scale = 1.2 / maxDim;
          this.modelRoot.scale.setScalar(scale);
          this.modelRoot.position.set(
            -rawCenter.x * scale,
            -rawBox.min.y * scale,
            -rawCenter.z * scale
          );

          // Register every Three.js Mesh into its Blender mesh bucket
          this.modelRoot.traverse((obj) => {
            if (obj.isMesh) {
              obj.frustumCulled = false; // prevent SkinnedMesh culling during animations
              const bname = this._resolveBlenderMeshName(obj, blenderNames);
              obj.userData._studioMeshName = bname;
              if (!this.meshBuckets.has(bname)) this.meshBuckets.set(bname, []);
              this.meshBuckets.get(bname).push(obj);

              // Ensure double-sided & keep original materials for hover highlight restore
              const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
              const cloned = mats.map((m) => {
                if (!m) return new THREE.MeshStandardMaterial({ color: 0xcccccc });
                const cm = m.clone();
                cm.side = THREE.DoubleSide;
                return cm;
              });
              obj.material = Array.isArray(obj.material) ? cloned : cloned[0];
              this.origMaterials.set(obj, obj.material);
            }
          });

          // Snapshot rest transforms & morphs of EVERY node BEFORE playing any animation,
          // so switching animations always resets cleanly and never leaks poses from previous clips!
          this.modelRoot.traverse((obj) => {
            this.initialNodeStates.set(obj, {
              pos: obj.position.clone(),
              quat: obj.quaternion.clone(),
              scale: obj.scale.clone(),
              morphs: obj.morphTargetInfluences ? obj.morphTargetInfluences.slice() : null,
            });
          });

          this.rootGroup.add(this.modelRoot);
          this.setYaw(this._yawDeg);
          this.setVisibleMeshes(new Set(initialVisibleNames || blenderNames));

          if (this.clips.length > 0) {
            this.mixer = new THREE.AnimationMixer(this.modelRoot);
            this.playAnimation(initialAnimName);
          }

          this.resetCamera();
          this._setStatus(window.studioT ? window.studioT('v3d_ready') : '3D Ready · Drag to orbit, scroll to zoom · Click mesh to inspect');
          resolve({ mapped: this.meshBuckets.size, anims: this.clips.length });
        },
        undefined,
        (err) => {
          console.error('[Studio3D] GLB load failed:', err);
          this._setStatus(window.studioT ? window.studioT('v3d_failed') : 'Failed to load 3D preview');
          reject(err);
        }
      );
    });
  }

  setVisibleMeshes(nameSet) {
    this.visibleSet = new Set(nameSet);
    this._applyVisibilityAndHighlight();
  }

  hoverMesh(nameOrNull) {
    if (this.hoveredName === nameOrNull) return;
    this.hoveredName = nameOrNull;
    this._applyVisibilityAndHighlight();
  }

  setAutoMouthSync(enabled) {
    this.autoMouthSync = !!enabled;
    this._applyVisibilityAndHighlight();
  }

  _applyVisibilityAndHighlight() {
    for (const [bname, meshes] of this.meshBuckets.entries()) {
      const isChecked = this.visibleSet.has(bname);
      const isHovered = this.hoveredName === bname;
      const isMorphMouth = this.autoMouthSync && this.isAnimating && /^mouth/i.test(bname) && meshes.some((m) => m.morphTargetInfluences && m.morphTargetInfluences.length > 0);
      for (const m of meshes) {
        // When autoMouthSync is ON during animation playback, let glTF morph weights (0=show, 1=collapse)
        // drive ALL Mouth_* meshes automatically — identical to bluearchive.wiki!
        m.visible = isChecked || isHovered || isMorphMouth;
        const orig = this.origMaterials.get(m);
        if (!orig) continue;
        if (isHovered) {
          if (!isChecked) {
            m.material = new THREE.MeshStandardMaterial({
              color: 0xf5c518,
              emissive: 0x996600,
              emissiveIntensity: 0.7,
              transparent: true,
              opacity: 0.58,
              wireframe: false,
              side: THREE.DoubleSide,
              depthWrite: false,
            });
          } else {
            const arr = Array.isArray(orig) ? orig : [orig];
            const hi = arr.map((mat) => {
              const c = mat.clone();
              if (c.emissive) {
                c.emissive.setHex(0xf5c518);
                c.emissiveIntensity = 0.45;
              }
              return c;
            });
            m.material = Array.isArray(orig) ? hi : hi[0];
          }
        } else {
          m.material = orig;
        }
      }
    }
  }

  _restoreInitialPose() {
    for (const [obj, st] of this.initialNodeStates.entries()) {
      obj.position.copy(st.pos);
      obj.quaternion.copy(st.quat);
      obj.scale.copy(st.scale);
      if (st.morphs && obj.morphTargetInfluences) {
        for (let i = 0; i < st.morphs.length && i < obj.morphTargetInfluences.length; i++) {
          obj.morphTargetInfluences[i] = st.morphs[i];
        }
      }
    }
    // IMPORTANT: Do NOT call skeleton.pose() here! Three.js Skeleton.pose() overwrites
    // bone matrices using unscaled world-space boneInverses, which corrupts scaled glTF
    // root models & multi-skin rigs (like Toki.glb). Restoring initialNodeStates already
    // resets every bone cleanly in local space!
    if (this.modelRoot) {
      this.modelRoot.updateMatrixWorld(true);
    }
  }

  _findClipByName(animName) {
    if (!animName || animName === '__STATIC__') return null;
    let clip = this.clips.find((c) => c.name === animName);
    if (!clip) {
      const m = animName.match(/^(.*)\.(\d{3})$/);
      if (m) {
        const base = m[1];
        const idx = parseInt(m[2], 10);
        const matches = this.clips.filter((c) => c.name === base);
        clip = matches[idx] || matches[0];
      }
    }
    if (!clip) {
      clip = this.clips.find((c) => c.name.toLowerCase() === animName.toLowerCase());
    }
    return clip || null;
  }

  _getStepBounds(clip, startS, endS) {
    const dur = (clip && clip.duration) ? clip.duration : 0;
    const tS = Math.max(0, Math.min(Math.max(0, dur - 0.02), Number(startS) || 0));
    const hasE = (endS !== null && endS !== undefined && endS !== '' && Number(endS) > 0);
    const tE = hasE ? Math.max(tS + 0.02, Math.min(dur, Number(endS))) : dur;
    return { dur, tS, tE };
  }

  _enforcePlaybackBounds() {
    if (!this.activeAction || !this.mixer) return;
    const clip = this.activeAction.getClip();
    if (!clip || !clip.duration) return;

    if (this._seqList.length > 0) {
      const step = this._seqList[this._seqIdx];
      if (!step) return;
      const { tS, tE } = this._getStepBounds(step.clip, step.start_s, step.end_s);
      if (this.activeAction.time >= tE - 0.002) {
        this._seqStepLoop++;
        if (this._seqStepLoop < step.repeat) {
          this.activeAction.reset();
          this.activeAction.setLoop(THREE.LoopOnce, 1);
          this.activeAction.clampWhenFinished = true;
          this.activeAction.time = tS;
          this.activeAction.play();
          this.mixer.update(0.0001);
        } else {
          const prev = this.activeAction;
          this._seqIdx = (this._seqIdx + 1) % this._seqList.length;
          this._seqStepLoop = 0;
          this._playSeqStep(this._seqIdx, prev);
        }
      } else if (this.activeAction.time < tS - 0.005) {
        this.activeAction.time = tS;
      }
      return;
    }

    const { tS, tE } = this._getStepBounds(clip, this._trimStart, this._trimEnd);
    if (this.activeAction.time >= tE - 0.002 || this.activeAction.time < tS - 0.005) {
      this.activeAction.reset();
      this.activeAction.setLoop(THREE.LoopOnce, 1);
      this.activeAction.clampWhenFinished = true;
      this.activeAction.time = tS;
      this.activeAction.play();
      this.mixer.update(0.0001);
    }
  }

  _emitTimeUpdate(force) {
    if (!this.onTimeUpdate) return;
    const now = performance.now();
    if (!force && now - this._lastTimeNotify < 55) return;
    this._lastTimeNotify = now;
    if (!this.activeAction) {
      this.onTimeUpdate(0, 0, 0, 0);
      return;
    }
    const clip = this.activeAction.getClip();
    const step = this._seqList.length > 0 ? this._seqList[this._seqIdx] : null;
    const { dur, tS, tE } = step
      ? this._getStepBounds(step.clip, step.start_s, step.end_s)
      : this._getStepBounds(clip, this._trimStart, this._trimEnd);
    const cur = Math.max(0, Math.min(dur, this.activeAction.time || 0));
    this.onTimeUpdate(cur, dur, tS, tE);
  }

  _stopSequence() {
    if (this.mixer && this._seqListener) {
      this.mixer.removeEventListener('finished', this._seqListener);
      this._seqListener = null;
    }
    this._seqList = [];
    this._seqIdx = 0;
    this._seqStepLoop = 0;
  }

  playAnimation(animName, startS = 0, endS = null) {
    this._stopSequence();
    if (this.mixer) {
      this.mixer.stopAllAction();
      if (this.modelRoot) this.mixer.uncacheRoot(this.modelRoot);
    }
    this.activeAction = null;
    this.isAnimating = false;
    this._trimStart = Number(startS) || 0;
    this._trimEnd = (endS !== null && endS !== undefined && endS !== '' && Number(endS) > 0) ? Number(endS) : null;
    this._restoreInitialPose();
    if (!this.mixer || !animName || animName === '__STATIC__') {
      this._applyVisibilityAndHighlight();
      this._emitTimeUpdate(true);
      return;
    }
    const clip = this._findClipByName(animName);
    if (clip) {
      const { tS } = this._getStepBounds(clip, this._trimStart, this._trimEnd);
      this.activeAction = this.mixer.clipAction(clip);
      this.activeAction.setLoop(THREE.LoopOnce, 1);
      this.activeAction.clampWhenFinished = true;
      this.activeAction.reset().play();
      this.activeAction.time = tS;
      this.mixer.update(0.0005);
      this.playing = true;
      this.isAnimating = true;
      this._applyVisibilityAndHighlight();
      this._emitTimeUpdate(true);
    }
  }

  setTrimRange(startS, endS) {
    this._trimStart = Number(startS) || 0;
    this._trimEnd = (endS !== null && endS !== undefined && endS !== '' && Number(endS) > 0) ? Number(endS) : null;
    if (this.activeAction && this._seqList.length === 0) {
      const clip = this.activeAction.getClip();
      const { tS, tE } = this._getStepBounds(clip, this._trimStart, this._trimEnd);
      if (this.activeAction.time < tS || this.activeAction.time > tE) {
        this.activeAction.time = tS;
        if (this.mixer) this.mixer.update(0.0001);
      }
      this._emitTimeUpdate(true);
    }
  }

  seekTo(timeSec) {
    if (!this.activeAction || !this.mixer) return;
    const clip = this.activeAction.getClip();
    const dur = (clip && clip.duration) ? clip.duration : 0;
    const t = Math.max(0, Math.min(dur, Number(timeSec) || 0));
    this.activeAction.enabled = true;
    this.activeAction.paused = false;
    this.activeAction.play();
    this.activeAction.time = t;
    this.mixer.update(0.00001);
    this._emitTimeUpdate(true);
  }

  getCurrentTime() {
    if (!this.activeAction) return { time: 0, duration: 0 };
    const clip = this.activeAction.getClip();
    const dur = (clip && clip.duration) ? clip.duration : 0;
    return { time: Math.max(0, Math.min(dur, this.activeAction.time || 0)), duration: dur };
  }

  _playSeqStep(idx, prevAction) {
    const step = this._seqList[idx];
    if (!step || !this.mixer) return;
    const { tS, tE, dur } = this._getStepBounds(step.clip, step.start_s, step.end_s);
    const act = this.mixer.clipAction(step.clip);
    act.setLoop(THREE.LoopOnce, 1);
    act.clampWhenFinished = true;
    act.reset();
    act.time = tS;
    if (prevAction && prevAction !== act) {
      act.play();
      act.crossFadeFrom(prevAction, 0.14, false);
    } else {
      this._restoreInitialPose();
      act.play();
    }
    this.activeAction = act;
    this.playing = true;
    this.isAnimating = true;
    this._applyVisibilityAndHighlight();
    const trimTag = (tS > 0.01 || tE < dur - 0.02) ? ` [${tS.toFixed(1)}-${tE.toFixed(1)}s]` : '';
    this._setStatus(`3D Sequence [${idx + 1}/${this._seqList.length}]: ${step.name}${trimTag}${step.repeat > 1 ? ' ×' + step.repeat : ''}`);
    this._emitTimeUpdate(true);
  }

  playSequence(seqItems) {
    this._stopSequence();
    if (!this.mixer || !Array.isArray(seqItems) || seqItems.length === 0) return;
    const resolved = [];
    for (const it of seqItems) {
      const clip = this._findClipByName(it.name);
      if (clip) {
        resolved.push({
          name: it.name,
          clip,
          repeat: Math.max(1, parseInt(it.repeat || 1, 10)),
          start_s: it.start_s != null ? Number(it.start_s) : 0,
          end_s: (it.end_s != null && it.end_s !== '') ? Number(it.end_s) : null,
        });
      }
    }
    if (resolved.length === 0) return;
    if (resolved.length === 1 && resolved[0].repeat === 1) {
      this.playAnimation(resolved[0].name, resolved[0].start_s, resolved[0].end_s);
      return;
    }

    this._seqList = resolved;
    this._seqIdx = 0;
    this._seqStepLoop = 0;
    this.mixer.stopAllAction();
    if (this.modelRoot) this.mixer.uncacheRoot(this.modelRoot);
    this._restoreInitialPose();
    this._playSeqStep(0, null);
    this.mixer.update(0.0005);
  }

  togglePlay() {
    this.playing = !this.playing;
    return this.playing;
  }

  setYaw(deg) {
    this._yawDeg = Number(deg) || 0;
    if (this.rootGroup) {
      this.rootGroup.rotation.y = THREE.MathUtils.degToRad(this._yawDeg);
    }
  }

  toggleGrid() {
    if (this.gridHelper) this.gridHelper.visible = !this.gridHelper.visible;
    if (this.frontArrow) this.frontArrow.visible = this.gridHelper ? this.gridHelper.visible : true;
    return this.gridHelper ? this.gridHelper.visible : true;
  }

  toggleBrightness() {
    this.brightMode = !this.brightMode;
    this.scene.background = new THREE.Color(this.brightMode ? 0x2a3140 : 0x0f131a);
    if (this.renderer) this.renderer.toneMappingExposure = this.brightMode ? 1.45 : 1.15;
    return this.brightMode;
  }

  resetCamera() {
    if (!this.modelRoot) return;
    // Frame around currently visible meshes (fallback to whole model)
    const box = new THREE.Box3();
    let count = 0;
    this.modelRoot.traverse((o) => {
      if (o.isMesh && o.visible) {
        box.expandByObject(o);
        count++;
      }
    });
    if (count === 0 || box.isEmpty()) box.setFromObject(this.modelRoot);
    const center = new THREE.Vector3();
    const size = new THREE.Vector3();
    box.getCenter(center);
    box.getSize(size);
    const radius = Math.max(size.length() * 0.5, 0.25);
    this.controls.target.copy(center);
    this.camera.position.set(center.x + radius * 0.55, center.y + radius * 0.35, center.z + radius * 2.15);
    this.controls.update();
  }

  _raycastMesh(event) {
    if (!this.modelRoot) return null;
    const rect = this.renderer.domElement.getBoundingClientRect();
    this.pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    this.pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
    this.raycaster.setFromCamera(this.pointer, this.camera);
    const targets = [];
    this.modelRoot.traverse((o) => {
      if (o.isMesh && o.visible) targets.push(o);
    });
    const hits = this.raycaster.intersectObjects(targets, false);
    if (hits.length > 0) {
      return hits[0].object.userData._studioMeshName || null;
    }
    return null;
  }
}

window.Studio3D = new Studio3DViewer();

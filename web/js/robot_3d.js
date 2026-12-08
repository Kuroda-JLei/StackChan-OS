import * as THREE from '../vendor/three.module.js';
import { GLTFLoader } from '../vendor/loaders/GLTFLoader.js';
import { CENTER_POSE, clamp, getSafeBounds } from './protocol.js';

export class Robot3DStage {
  constructor(canvas, { screenCanvas = null, modelUrl = './assets/stack_chan_model.glb?detail=full', onFps = () => { }, onPoke = () => { }, onProximity = () => { }, onGaze = null, onDragStart = () => { } } = {}) {
    this.canvas = canvas;
    this.screenCanvas = screenCanvas;
    this.onFps = onFps;
    this.onPoke = onPoke;
    // P4d 拟人互动回调：滚轮凑近/拉远（带滞回+心跳）、拖拽眼神目标、拖拽开始
    this.onProximity = onProximity;
    this.onGaze = onGaze;
    this.onDragStart = onDragStart;
    this.modelSource = 'loading';
    this.currentYawRad = this.targetYawRad = 0;
    this.currentPitchRad = this.targetPitchRad = 0;
    // P4d 弹簧速度状态（缓入缓出 + 轻柔过冲）
    this._velYaw = 0;
    this._velPitch = 0;
    this.orbitAzimuth = this.targetOrbitAzimuth = 0;
    this.orbitElevation = this.targetOrbitElevation = .18;
    this.cameraZoom = this.targetCameraZoom = 1;
    this.idleEnabled = true;
    this._pokeStart = -Infinity;
    this._pokeSign = 1;
    this._motion = null;
    this._orbitMovedAt = 0;
    // P4d 互动状态：凑近滞回/心跳，拖拽姿态
    this._near = false;
    this._nearCandidateAt = 0;
    this._nearHeartbeatAt = 0;
    this._dragging = false;
    this._dragMoved = false;
    this._dragVelX = 0;
    this._roll = 0;
    this.rollAxis = null;   // 歪头承载组：GLB 加载后插在 pitchAxis 与 headAssembly 之间
    this._stepYaw = 0; this._stepPitch = 0;   // 步表回放当前偏移（relative 动作直接叠加到最终姿态）
    this.fps = 60;
    this._lastFrame = this._fpsStart = performance.now();
    this._frames = 0;
    this._lastUpload = 0;
    this._destroyed = false;
    this._webglOk = false;
    this._events = new AbortController();
    // Reusable scratch vectors for the camera math; allocating per frame caused
    // GC pressure that showed up as stutter while dragging the joystick.
    this._vecA = new THREE.Vector3();
    this._vecB = new THREE.Vector3();
    this._vecC = new THREE.Vector3();
    this._vecD = new THREE.Vector3();
    try {
      this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'default' });
    } catch {
      this.modelSource = 'unavailable';
      this.canvas.setAttribute('aria-label', '当前浏览器无法显示三维模型');
      return;
    }
    this._webglOk = true;
    this.renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(28, 1, .1, 40);
    this.modelRoot = new THREE.Group();
    this.scene.add(this.modelRoot);
    this._buildStudio();
    this._bindOrbit();
    this._resizeObserver = new ResizeObserver(() => this._resize());
    this._resizeObserver.observe(canvas);
    this._resize();
    if (screenCanvas) {
      this.faceTexture = new THREE.CanvasTexture(screenCanvas);
      this.faceTexture.colorSpace = THREE.SRGBColorSpace;
      this.faceTexture.minFilter = THREE.LinearMipmapLinearFilter; // 降采样走 mipmap 均值，细笔画不被整根吞掉（WebGL2 支持 NPOT）
      this.faceTexture.magFilter = THREE.LinearFilter;
      this.faceTexture.flipY = false;
      this.faceTexture.wrapS = THREE.RepeatWrapping;
      this.faceTexture.repeat.set(-1, 1);
      this.faceTexture.offset.set(1, 0);
    }
    new GLTFLoader().load(modelUrl, ({ scene }) => {
      if (this._destroyed) { this._disposeModel(scene); return; }
      if (!this._mountModel(scene)) this.modelSource = 'unavailable';
    }, undefined, () => { if (!this._destroyed) this.modelSource = 'unavailable'; });
    this._frame = requestAnimationFrame((now) => this._render(now));
  }

  _buildStudio() {
    const environment = new THREE.Scene();
    environment.background = new THREE.Color(0x56595e);
    for (const [w, h, x, y, z, r, g, b] of [
      [5, 6, -4.5, 3.5, 4.5, 3.4, 3.35, 3.25],
      [4, 5, 4.5, 2.2, 2.5, 1.8, 1.9, 2.1],
      [6, 3, 0, 5.5, -2.5, 2.4, 2.4, 2.5],
      [8, 2, 0, -3.5, 2, .85, .85, .82],
    ]) {
      const panel = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({
        color: new THREE.Color().setRGB(r, g, b), side: THREE.DoubleSide,
      }));
      panel.position.set(x, y, z);
      panel.lookAt(0, 0, 0);
      environment.add(panel);
    }
    const generator = new THREE.PMREMGenerator(this.renderer);
    this._environment = generator.fromScene(environment, .04);
    this.scene.environment = this._environment.texture;
    generator.dispose();
    this._disposeModel(environment);
    const key = new THREE.DirectionalLight(0xfffcf6, 1.85);
    key.position.set(-3, 7, 5);
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    key.shadow.radius = 8;
    Object.assign(key.shadow.camera, { left: -4, right: 4, top: 4, bottom: -4, near: .5, far: 18 });
    key.shadow.normalBias = .012;
    key.shadow.bias = -.0001;
    this.scene.add(key);
    const fill = new THREE.DirectionalLight(0xeef3ff, .65);
    fill.position.set(4, 2.5, 3.5);
    this.scene.add(fill);
    const rim = new THREE.DirectionalLight(0xffffff, .8);
    rim.position.set(1.2, 4.5, -3.5);
    this.scene.add(rim);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0xbcbab4, .65));
    const floor = new THREE.Mesh(new THREE.PlaneGeometry(30, 30), new THREE.ShadowMaterial({ opacity: .07 }));
    floor.rotation.x = -Math.PI / 2;
    floor.receiveShadow = true;
    this.scene.add(floor);
    const contactCanvas = document.createElement('canvas');
    contactCanvas.width = contactCanvas.height = 256;
    const ctx = contactCanvas.getContext('2d');
    const grad = ctx.createRadialGradient(128, 128, 12, 128, 128, 124);
    grad.addColorStop(0, 'rgba(20, 22, 24, 0.28)');
    grad.addColorStop(.45, 'rgba(20, 22, 24, 0.12)');
    grad.addColorStop(.78, 'rgba(20, 22, 24, 0.03)');
    grad.addColorStop(1, 'rgba(20, 22, 24, 0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, 256, 256);
    this._contactTexture = new THREE.CanvasTexture(contactCanvas);
    const contact = new THREE.Mesh(new THREE.PlaneGeometry(2.2, 2.2),
      new THREE.MeshBasicMaterial({ map: this._contactTexture, transparent: true, depthWrite: false }));
    contact.rotation.x = -Math.PI / 2;
    contact.position.y = .002;
    this.scene.add(contact);
    // Subtle precision turntable ring on the studio floor for spatial grounding
    const ringCanvas = document.createElement('canvas');
    ringCanvas.width = ringCanvas.height = 512;
    const rctx = ringCanvas.getContext('2d');
    rctx.strokeStyle = 'rgba(22, 23, 25, 0.08)';
    rctx.lineWidth = 2;
    rctx.beginPath();
    rctx.arc(256, 256, 210, 0, Math.PI * 2);
    rctx.stroke();
    rctx.strokeStyle = 'rgba(22, 23, 25, 0.045)';
    rctx.lineWidth = 1.5;
    rctx.setLineDash([4, 10]);
    rctx.beginPath();
    rctx.arc(256, 256, 236, 0, Math.PI * 2);
    rctx.stroke();
    this._ringTexture = new THREE.CanvasTexture(ringCanvas);
    const turntable = new THREE.Mesh(new THREE.PlaneGeometry(2.65, 2.65),
      new THREE.MeshBasicMaterial({ map: this._ringTexture, transparent: true, depthWrite: false }));
    turntable.rotation.x = -Math.PI / 2;
    turntable.position.y = .001;
    this.scene.add(turntable);
  }

  _mountModel(model) {
    const foundation = model.getObjectByName('_00_stackchan450_3');
    const neck = model.getObjectByName('_00_stackchan450_2');
    const head = model.getObjectByName('_00_stackchan450_1');
    const assembly = model.getObjectByName('_00_stackchan450_1001')
      || model.getObjectByName('_00_stackchan450_1.001') || head;
    if (!foundation || !neck || !head || !assembly) { this._disposeModel(model); return false; }
    model.traverse((node) => {
      if (node.name === 'plane' || node.isCamera || node.isLight) node.visible = false;
      if (!node.isMesh) return;
      node.castShadow = true;
      node.receiveShadow = true;
      for (const material of Array.isArray(node.material) ? node.material : [node.material]) {
        if (!material) continue;
        const name = material.name;
        material.envMapIntensity = .85;
        if (name === 'MTL7' || name === 'MTL8') {
          material.color?.setHex(0x090a0d);
          material.roughness = .14;
          material.metalness = .08;
          material.envMapIntensity = 1.1;
        } else if (name === 'MTL1') {
          material.color?.setHex(0xc89a84);
          material.roughness = .35;
          material.metalness = .35;
          material.envMapIntensity = .9;
        } else if (['MTL0_002', 'MTL2_001', 'MTL0_001', 'MTL2', 'MTL10'].includes(name)) {
          material.color?.setHex(0x2b2e33);
          material.roughness = .38;
          material.metalness = .32;
          material.envMapIntensity = .88;
        } else if (name === 'MTL12' || name === 'MTL12_001') {
          material.color?.setHex(0xdadcd8);
          material.emissive?.setHex(0x000000);
          material.roughness = .45;
          material.metalness = .04;
        } else if (material.color) {
          if (material.color.r * .299 + material.color.g * .587 + material.color.b * .114 > .72) {
            material.color.setHex(0xf0efe9);
            material.roughness = .28;
            material.metalness = .04;
            material.envMapIntensity = .88;
          } else {
            material.roughness = .46;
            material.metalness = .16;
          }
        }
      }
    });
    this.modelRoot.add(model);
    // GLB 模型导出时是仰卧姿态，需旋转 -90° 围绕 X 轴使其立直（原厂正确朝向）
    model.rotation.x = -Math.PI / 2;
    model.updateMatrixWorld(true);
    const raw = new THREE.Box3().setFromObject(model).getSize(new THREE.Vector3());
    model.scale.setScalar(1.88 / Math.max(raw.x, raw.y, raw.z, 1));
    model.updateMatrixWorld(true);
    const fitted = new THREE.Box3().setFromObject(model);
    const center = fitted.getCenter(new THREE.Vector3());
    model.position.set(-center.x, .015 - fitted.min.y, -center.z);
    model.updateMatrixWorld(true);
    const baseBounds = new THREE.Box3().setFromObject(foundation);
    const neckCenter = new THREE.Box3().setFromObject(neck).getCenter(new THREE.Vector3());
    const bearing = head.getObjectByName('_00_stackchan450_1_15') || head;
    const hinge = new THREE.Box3().setFromObject(bearing).getCenter(new THREE.Vector3());
    hinge.x = 0;
    this.yawAxis = new THREE.Group();
    this.yawAxis.position.set(0, baseBounds.max.y, neckCenter.z);
    this.modelRoot.add(this.yawAxis);
    this.yawAxis.attach(neck);
    this.pitchAxis = new THREE.Group();
    this.yawAxis.add(this.pitchAxis);
    this.pitchAxis.position.copy(this.yawAxis.worldToLocal(new THREE.Vector3(0, hinge.y, hinge.z)));
    // 歪头（Roll）必须绕世界 Z 轴。assembly 经 attach 后自带 ±90° X 局部旋转，
    // 直接写 assembly.rotation.z 实测等于绕竖直轴扭头（左右灯条 dy=0、只有 dx/dz）；
    // 故插入无初始旋转的 rollAxis 组承载 roll，assembly 保持原样不动。
    this.rollAxis = new THREE.Group();
    this.pitchAxis.add(this.rollAxis);
    this.rollAxis.attach(assembly);
    this.foundation = foundation;
    this.headAssembly = assembly;
    this._hinge = this.pitchAxis.position.clone();
    if (this.faceTexture) {
      const screen = new THREE.Mesh(new THREE.PlaneGeometry(42.4, 31.8),
        new THREE.MeshBasicMaterial({ map: this.faceTexture, toneMapped: false }));
      screen.name = 'face-display';
      screen.position.set(0, 15.86, .4);
      screen.rotation.set(-Math.PI / 2, 0, Math.PI);
      head.add(screen);
    }
    // Dual flush LED accent strips recessed into the top-left & top-right edge grooves
    this._ledMaterial = new THREE.MeshStandardMaterial({
      color: 0xf8fafc,
      emissive: 0xf8fafc,
      emissiveIntensity: 1.45,
      roughness: .2,
      metalness: .05,
      toneMapped: false,
    });
    for (const side of [-1, 1]) {
      const ledStrip = new THREE.Mesh(new THREE.BoxGeometry(1.2, 30, 0.7), this._ledMaterial);
      ledStrip.name = side < 0 ? 'head-led-top-left' : 'head-led-top-right';
      ledStrip.position.set(side * 24.2, -16.5, -26.55);
      head.add(ledStrip);
    }
    this._ledLightLeft = new THREE.PointLight(0xf8fafc, 0.24, 1.5, 2);
    this._ledLightLeft.position.set(-25, -16, -32);
    head.add(this._ledLightLeft);
    this._ledLightRight = new THREE.PointLight(0xf8fafc, 0.24, 1.5, 2);
    this._ledLightRight.position.set(25, -16, -32);
    head.add(this._ledLightRight);
    this._measureMotionBounds();
    this.modelSource = 'official-glb';
    return true;
  }

  _measureMotionBounds() {
    const envelope = new THREE.Box3();
    const corners = [];
    const travel = getSafeBounds().pitch;
    for (const yaw of [-90, -45, 0, 45, 90]) for (const pitch of [travel[0], CENTER_POSE.pitch, travel[1]]) {
      this.yawAxis.rotation.y = THREE.MathUtils.degToRad(yaw);
      const deltaPitch = pitch - CENTER_POSE.pitch;
      this.pitchAxis.rotation.x = -THREE.MathUtils.degToRad(deltaPitch * (deltaPitch >= 0 ? .72 : .55));
      this.modelRoot.updateMatrixWorld(true);
      for (const point of this._modelCorners()) {
        envelope.expandByPoint(point);
        corners.push(point);
      }
    }
    this.yawAxis.rotation.y = this.currentYawRad;
    this.pitchAxis.rotation.x = this.currentPitchRad;
    this.modelRoot.updateMatrixWorld(true);
    this._frameCenter = envelope.getCenter(new THREE.Vector3());
    this._framePoints = corners.map((point) => point.sub(this._frameCenter));
    this._cameraFrame = null;
  }

  _modelCorners() {
    const points = [];
    this.modelRoot.traverse((node) => {
      if (!node.isMesh || !node.visible) return;
      if (!node.geometry.boundingBox) node.geometry.computeBoundingBox();
      const box = node.geometry.boundingBox;
      for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z]) {
        points.push(new THREE.Vector3(x, y, z).applyMatrix4(node.matrixWorld));
      }
    });
    return points;
  }

  _resize() {
    if (!this._webglOk || this._destroyed) return;
    const box = this.canvas.getBoundingClientRect();
    const width = Math.max(1, Math.round(box.width));
    const height = Math.max(1, Math.round(box.height));
    const dpr = Math.min(devicePixelRatio || 1, 2);
    if (this.canvas.width !== Math.round(width * dpr) || this.canvas.height !== Math.round(height * dpr)) {
      this.renderer.setPixelRatio(dpr);
      this.renderer.setSize(width, height, false);
      this.camera.aspect = width / height;
      this.camera.updateProjectionMatrix();
    }
  }

  _updateCamera() {
    const azimuth = this.orbitAzimuth, elevation = this.orbitElevation, zoom = this.cameraZoom;
    const previous = this._cameraFrame;
    if (previous && Math.abs(previous.azimuth - azimuth) < 0.001
      && Math.abs(previous.elevation - elevation) < 0.001
      && Math.abs(previous.zoom - zoom) < 0.001 && previous.aspect === this.camera.aspect) return;
    this._cameraFrame = { azimuth, elevation, zoom, aspect: this.camera.aspect };
    const forward = this._vecA.set(Math.sin(azimuth) * Math.cos(elevation), Math.sin(elevation), Math.cos(azimuth) * Math.cos(elevation));
    const right = this._vecB.set(Math.cos(azimuth), 0, -Math.sin(azimuth));
    const up = this._vecC.crossVectors(forward, right);
    const halfHeight = Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)) * .88;
    const halfWidth = halfHeight * this.camera.aspect;
    let distance = this._framePoints ? 2.55 : 5.5;
    for (const point of this._framePoints || []) {
      const depth = point.dot(forward);
      distance = Math.max(distance, Math.abs(point.dot(right)) / halfWidth + depth,
        Math.abs(point.dot(up)) / halfHeight + depth);
    }
    distance /= zoom;
    const center = this._frameCenter || this._vecD.set(0, .95, 0);
    this.camera.position.copy(center).addScaledVector(forward, distance);
    this.camera.lookAt(center);
  }

  _bindOrbit() {
    const options = { signal: this._events.signal };
    let pointer = null, downX = 0, downY = 0, lastX = 0, lastY = 0, moved = false;
    this.canvas.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || pointer !== null) return;
      pointer = event.pointerId;
      downX = lastX = event.clientX;
      downY = lastY = event.clientY;
      moved = false;
      this._dragging = true;
      this._dragMoved = false;
      this.canvas.setPointerCapture(pointer);
    }, options);
    this.canvas.addEventListener('pointermove', (event) => {
      if (event.pointerId !== pointer) return;
      if (Math.hypot(event.clientX - downX, event.clientY - downY) > 6) {
        if (!moved) this.onDragStart();   // P4d：拖拽视角开始的微表情钩子
        moved = true;
        this._dragMoved = true;
      }
      // Full 360° unconstrained horizontal orbit + generous vertical elevation
      this.targetOrbitAzimuth -= (event.clientX - lastX) * .0075;
      this.targetOrbitElevation = clamp(this.targetOrbitElevation + (event.clientY - lastY) * .0045, -.15, 1.35);
      // P4d：横向拖拽速度（指数平滑）驱动歪头
      this._dragVelX = this._dragVelX * 0.75 + (event.clientX - lastX) * 0.25;
      this._orbitMovedAt = performance.now();
      lastX = event.clientX;
      lastY = event.clientY;
    }, options);
    const release = (event) => {
      if (event.pointerId !== pointer) return;
      if (event.type === 'pointerup' && !moved) this.poke();
      pointer = null;
      this._dragging = false;
      this._dragMoved = false;
    };
    for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) this.canvas.addEventListener(name, release, options);

    // 滚轮缩放：向前滚拉近，向后滚拉远，带阻尼缓动；只拦截模型区域内的滚轮
    this.canvas.addEventListener('wheel', (event) => {
      event.preventDefault();
      const magnitude = event.deltaMode === 1 ? 18 : event.deltaMode === 2 ? 320 : 1;
      this.targetCameraZoom = clamp(
        this.targetCameraZoom * Math.exp(-event.deltaY * magnitude * 0.0012), 0.6, 1.9);
    }, { ...options, passive: false });

    this.canvas.addEventListener('dblclick', () => {
      this.resetOrbit();
    }, options);
  }

  poke() {
    this._pokeStart = performance.now();
    this._pokeSign *= -1;
    this.onPoke();
  }

  /** 回放注册表 steps（[[yaw, pitch, ms], ...]，与固件 motion 原语同一份步表）。
   *  relative：每步是相对起始姿态的偏移；absolute：每步是绝对 yaw/pitch（度）。 */
  playSteps(steps, { absolute = false } = {}) {
    if (!Array.isArray(steps) || !steps.length) return false;
    const segs = [];
    let t = 0;
    for (const step of steps) {
      if (!Array.isArray(step) || step.length < 3) continue;
      const dur = Math.max(1, Number(step[2]) || 200);
      const pitch = Number(step[1]) || 0;
      // 统一存成「相对中位的 pitch 偏移」，absolute 步先减去 CENTER_POSE.pitch。
      segs.push({ t0: t, dur, yaw: Number(step[0]) || 0, pitch: absolute ? pitch - CENTER_POSE.pitch : pitch });
      t += dur;
    }
    if (!segs.length) return false;
    if (absolute) {
      // absolute 动作结束后固件停在末帧（DANCE 回 IDLE 不回中）：目标预先设成末步，
      // 否则演示一结束头会滑回动作前的旧姿态。
      const last = segs[segs.length - 1];
      this.setPose(last.yaw, CENTER_POSE.pitch + last.pitch);
    }
    this._motion = { name: 'steps', start: performance.now(), duration: t, segs, absolute: Boolean(absolute) };
    return true;
  }


  setLedColor(hex) {
    const color = new THREE.Color(hex || '#ffffff');
    if (this._ledMaterial) {
      this._ledMaterial.color.copy(color);
      this._ledMaterial.emissive.copy(color);
    }
    if (this._ledLightLeft) this._ledLightLeft.color.copy(color);
    if (this._ledLightRight) this._ledLightRight.color.copy(color);
  }

  setIdleEnabled(enabled) {
    this.idleEnabled = Boolean(enabled);
  }

  resetOrbit() {
    this.targetOrbitAzimuth = 0;
    this.targetOrbitElevation = .18;
    this.targetCameraZoom = 1;
  }

  setPose(yaw, pitch) {
    const bounds = getSafeBounds();
    const safeYaw = clamp(Number.isFinite(Number(yaw)) ? Number(yaw) : CENTER_POSE.yaw, bounds.yaw[0], bounds.yaw[1]);
    const safePitch = clamp(Number.isFinite(Number(pitch)) ? Number(pitch) : CENTER_POSE.pitch, bounds.pitch[0], bounds.pitch[1]);
    this.targetYawRad = THREE.MathUtils.degToRad(safeYaw);
    // CENTER_POSE.pitch (45°) is level forward (0 rad); higher pitch tilts head up (-X), lower looks down (+X).
    const deltaPitch = safePitch - CENTER_POSE.pitch;
    this.targetPitchRad = -THREE.MathUtils.degToRad(deltaPitch * (deltaPitch >= 0 ? .72 : .55));
  }

  _render(now) {
    if (this._destroyed) return;
    this._frame = requestAnimationFrame((time) => this._render(time));
    if (document.hidden) return;
    const dt = Math.max(0, Math.min(.05, (now - this._lastFrame) / 1000));
    this._lastFrame = now;
    this._frames++;
    if (now - this._fpsStart >= 500) {
      this.fps = this._frames * 1000 / (now - this._fpsStart);
      this.onFps(this.fps);
      this._fpsStart = now;
      this._frames = 0;
    }
    const orbitAlpha = 1 - Math.exp(-9 * dt);
    let goalYaw = this.targetYawRad;
    let goalPitch = this.targetPitchRad;

    // ---- P4d 滚轮凑近互动：zoom 滞回（进 1.45 / 出 1.25），持续 400ms 才认定，
    // 凑近期间 1.6s 心跳续反应；本体轻微后仰+歪头贴贴 ----
    if (this.cameraZoom > 1.45) {
      if (!this._nearCandidateAt) this._nearCandidateAt = now;
      if (!this._near && now - this._nearCandidateAt > 400) {
        this._near = true;
        this._nearHeartbeatAt = now;
        this.onProximity(true);
      } else if (this._near && now - this._nearHeartbeatAt > 1600) {
        this._nearHeartbeatAt = now;
        this.onProximity(true);   // 心跳：续害羞表情时长
      }
    } else {
      this._nearCandidateAt = 0;
      if (this._near && this.cameraZoom < 1.25) {
        this._near = false;
        this.onProximity(false);
      }
    }

    // ---- P4d 拖拽视角拟人：拖拽中眼神追镜头 + 随拖拽速度轻歪头 ----
    if (this._dragMoved && this.onGaze) {
      const wrappedAz = Math.atan2(Math.sin(this.orbitAzimuth), Math.cos(this.orbitAzimuth));
      this.onGaze(
        clamp(wrappedAz * 1.15, -1, 1),
        clamp(-(this.orbitElevation - 0.18) * 1.6, -1, 1));
    }
    const rollTarget = this._near
      ? 0.12
      : this._dragMoved ? clamp(-this._dragVelX * 0.006, -0.13, 0.13) : 0;
    this._roll += (rollTarget - this._roll) * (1 - Math.exp(-8 * dt));
    if (this._dragging) this._dragVelX *= Math.exp(-3 * dt);   // 无新移动时速度自然衰减

    if (this.idleEnabled) {
      const t = now * 0.001;
      // Gentle curious look-around & subtle breathing nod in home/chat view
      goalYaw += Math.sin(t * 0.55) * 0.16 + Math.sin(t * 1.15) * 0.04;
      goalPitch += Math.sin(t * 0.8) * 0.055 + Math.cos(t * 1.7) * 0.025;
      // When the user orbits/turns to look from any direction, hesitate slightly then turn toward them
      const sinceOrbit = now - this._orbitMovedAt;
      if (sinceOrbit > 320 && (Math.abs(this.orbitAzimuth) > 0.12 || Math.abs(this.orbitElevation - 0.18) > 0.12)) {
        // Wrap azimuth to [-PI, PI] so 360° spins always take the shortest path toward the camera
        const wrappedAzimuth = Math.atan2(Math.sin(this.orbitAzimuth), Math.cos(this.orbitAzimuth));
        goalYaw += clamp(wrappedAzimuth * 0.92, -1.75, 1.75);
        goalPitch += clamp(-(this.orbitElevation - 0.18) * 0.65, -0.42, 0.35);
      }
    }
    // Organic, smooth curve for click-to-poke reaction (no abrupt stop or robotic bounce)
    const pokeElapsed = (now - this._pokeStart) / 1000;
    if (pokeElapsed >= 0 && pokeElapsed < 1.3) {
      const env = Math.sin(Math.min(1, pokeElapsed / 1.3) * Math.PI);
      const smoothWave = Math.sin(pokeElapsed * Math.PI * 2.2) * env * env;
      goalPitch -= smoothWave * 0.19;
      goalYaw += this._pokeSign * Math.sin(pokeElapsed * Math.PI * 1.3) * env * 0.16;
      this.modelRoot.position.y = Math.sin(Math.min(1, pokeElapsed / 0.65) * Math.PI) * 0.022 * env;
    } else {
      this.modelRoot.position.y = 0;
    }

    // 注册表步表回放（与固件 motion 原语同一份关键帧）。relative：步表偏移直接叠加到最终姿态，
    // 不经弹簧——220ms 的短步会被弹簧吃掉幅度（实测点头只到 41…47，步表要求 36…52）；
    // absolute：接管目标，由弹簧跟随。
    let stepYaw = 0, stepPitch = 0;
    if (this._motion) {
      const u = (now - this._motion.start) / this._motion.duration;
      if (u >= 1) {
        this._motion = null;
      } else {
        const elapsed = now - this._motion.start;
        const segs = this._motion.segs;
        const idx = Math.max(0, segs.findIndex((s) => elapsed < s.t0 + s.dur));
        const seg = segs[idx];
        const prev = idx > 0 ? segs[idx - 1] : { yaw: 0, pitch: 0 };
        const k = Math.min(1, Math.max(0, (elapsed - seg.t0) / seg.dur));
        const ease = k * k * (3 - 2 * k);   // 每步内缓入缓出，段间首尾相接不跳变
        const yawOff = prev.yaw + (seg.yaw - prev.yaw) * ease;
        const pitchOff = prev.pitch + (seg.pitch - prev.pitch) * ease;
        const pitchRad = -THREE.MathUtils.degToRad(pitchOff * (pitchOff >= 0 ? .72 : .55));
        if (this._motion.absolute) {
          goalYaw = THREE.MathUtils.degToRad(yawOff);
          goalPitch = pitchRad;
        } else {
          stepYaw = THREE.MathUtils.degToRad(yawOff);
          stepPitch = pitchRad;
        }
      }
    }

    // P4d 凑近本体反应：轻微后仰（看向凑近的脸）+ 身子微微后让
    if (this._near) {
      goalPitch -= 0.10;
      this.modelRoot.position.z = -0.045 * (1 - Math.exp(-3 * dt)) + this.modelRoot.position.z * Math.exp(-3 * dt);
    } else if (Math.abs(this.modelRoot.position.z) > 0.001) {
      this.modelRoot.position.z *= Math.exp(-3 * dt);
    } else {
      this.modelRoot.position.z = 0;
    }

    const isAnimating = (pokeElapsed >= 0 && pokeElapsed < 1.3) || Boolean(this._motion);
    // P4d 弹簧阻尼跟随（缓入缓出 + 轻柔过冲）：ω≈11 ζ≈0.91，
    // 替代原指数逼近——起步柔、中段稳、落点带一点回弹生命力。
    const stiff = isAnimating ? 150 : 120;
    const damp = 2 * 0.91 * Math.sqrt(stiff);
    this._velYaw += ((goalYaw - this.currentYawRad) * stiff - this._velYaw * damp) * dt;
    this._velPitch += ((goalPitch - this.currentPitchRad) * stiff - this._velPitch * damp) * dt;
    this.currentYawRad += this._velYaw * dt;
    this.currentPitchRad += this._velPitch * dt;
    this._stepYaw = stepYaw;
    this._stepPitch = stepPitch;
    if (this.yawAxis) this.yawAxis.rotation.y = this.currentYawRad + stepYaw;
    if (this.pitchAxis) this.pitchAxis.rotation.x = this.currentPitchRad + stepPitch;
    if (this.rollAxis) this.rollAxis.rotation.z = this._roll;
    this.orbitAzimuth += (this.targetOrbitAzimuth - this.orbitAzimuth) * orbitAlpha;
    this.orbitElevation += (this.targetOrbitElevation - this.orbitElevation) * orbitAlpha;
    this.cameraZoom += (this.targetCameraZoom - this.cameraZoom) * orbitAlpha;
    this._updateCamera();
    if (this.faceTexture && now - this._lastUpload > 32) {
      this.faceTexture.needsUpdate = true;
      this._lastUpload = now;
    }
    this.renderer.render(this.scene, this.camera);
  }

  getDebugState() {
    let ndcBounds = null;
    if (this.modelSource === 'official-glb') {
      this.scene.updateMatrixWorld(true);
      this.camera.updateMatrixWorld(true);
      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (const corner of this._modelCorners()) {
        const point = corner.project(this.camera);
        minX = Math.min(minX, point.x); maxX = Math.max(maxX, point.x);
        minY = Math.min(minY, point.y); maxY = Math.max(maxY, point.y);
      }
      ndcBounds = { minX, maxX, minY, maxY };
    }
    const pitchDegDelta = -THREE.MathUtils.radToDeg(this.currentPitchRad + (this._stepPitch || 0));
    return {
      webgl: this._webglOk, source: this.modelSource, fps: Math.round(this.fps), ndcBounds,
      faceTexture: Boolean(this.faceTexture),
      yawDeg: THREE.MathUtils.radToDeg(this.currentYawRad + (this._stepYaw || 0)),
      pitchDeg: CENTER_POSE.pitch + pitchDegDelta / (pitchDegDelta >= 0 ? .72 : .55),
      // N94 验收观测：缩放/凑近/拖拽中间态（滚轮→targetZoom→cameraZoom→_near 链路）
      zoom: +this.cameraZoom.toFixed(3), targetZoom: +this.targetCameraZoom.toFixed(3),
      near: Boolean(this._near), roll: +this._roll.toFixed(3), dragging: Boolean(this._dragMoved),
      motion: this._motion?.name || null, rollAxis: Boolean(this.rollAxis),
      headAssembly: this.headAssembly?.name || null, hinge: this._hinge?.toArray() || null
    };
  }

  _disposeModel(model) {
    const geometries = new Set(), materials = new Set();
    model.traverse((node) => {
      if (node.geometry) geometries.add(node.geometry);
      if (node.material) for (const material of Array.isArray(node.material) ? node.material : [node.material]) materials.add(material);
    });
    geometries.forEach((geometry) => geometry.dispose());
    materials.forEach((material) => material.dispose());
  }

  destroy() {
    this._destroyed = true;
    cancelAnimationFrame(this._frame);
    this._events.abort();
    this._resizeObserver?.disconnect();
    if (this.scene) {
      this.scene.traverse((node) => node.shadow?.dispose());
      this._disposeModel(this.scene);
    }
    this.faceTexture?.dispose();
    this._contactTexture?.dispose();
    this._ringTexture?.dispose();
    this._environment?.dispose();
    this.renderer?.dispose();
  }
}

/**
 * StackChan-OS Flagship 3D Robot Stage (Real Optimized GLB + Studio Lighting + Base RGB Bounce)
 *
 * Loads local vendored compressed GLB (`./assets/stack_chan_model.glb`, < 800KB, KHR_mesh_quantization)
 * with ZERO external CDN or WASM decoder dependencies.
 *
 * Authentic dual-axis servo rigging strictly aligned to tests/PROTOCOL.md (E_mid calibrated):
 *   - foundation (`_00_stackchan450_3`): stationary sculpted dark anodized twin-foot base
 *   - yawAxis (`_00_stackchan450_2` + gimbal): rotates around base neck vertical axis across [-123°, +123°] (zero = 0°)
 *   - pitchAxis (`_00_stackchan450_1.001` / `_00_stackchan450_1`): rotates around E_mid pivot (0, 0.60, 0.40) across [8°, 82°] (level = 45°)
 *   - Live 320x240 vector OLED expression CanvasTexture flush-mounted onto the GLB obsidian screen plane
 *   - Real-time Base RGB LED ring + physical matte desk optical light-spill reflection
 */

import * as THREE from '../vendor/three.module.js';
import { GLTFLoader } from '../vendor/loaders/GLTFLoader.js';
import { CENTER_POSE, clamp } from './protocol.js';

function createSoftRadialTexture(stops) {
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 256;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(128, 128, 4, 128, 128, 124);
  for (const [offset, color] of stops) {
    g.addColorStop(offset, color);
  }
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 256, 256);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function setLocalTransformFromWorld(object, parent, worldMatrix) {
  parent.updateWorldMatrix(true, false);
  const localMatrix = parent.matrixWorld.clone().invert().multiply(worldMatrix);
  localMatrix.decompose(object.position, object.quaternion, object.scale);
  object.updateMatrixWorld(true);
}

export class Robot3DStage {
  constructor(canvas, { screenCanvas = null, modelUrl = './assets/stack_chan_model.glb', onFps = () => {} } = {}) {
    this.canvas = canvas;
    this.screenCanvas = screenCanvas;
    this.modelUrl = modelUrl;
    this.onFps = onFps;

    this.targetYawRad = 0;
    this.targetPitchRad = 0;
    this.currentYawRad = 0;
    this.currentPitchRad = 0;

    this.rgbColor = new THREE.Color('#8EC5FC');
    this.brightness = 0.72; // 0..1

    // Tasteful 3/4 flagship product angle (shows rounded white shell, side details, OLED face & base)
    this.defaultOrbitAzimuth = -0.32;
    this.defaultOrbitElevation = 0.08;
    this.orbitAzimuth = this.defaultOrbitAzimuth;
    this.orbitElevation = this.defaultOrbitElevation;
    this.targetOrbitAzimuth = this.defaultOrbitAzimuth;
    this.targetOrbitElevation = this.defaultOrbitElevation;
    this._draggingOrbit = false;
    this._orbitPointerId = null;
    this._orbitLastX = 0;
    this._orbitLastY = 0;

    this.modelSource = 'loading';
    this.foundation = null;
    this.yawAxis = null;
    this.pitchAxis = null;
    this.ledMaterials = [];

    // FPS telemetry
    this.fps = 60;
    this._fpsFrames = 0;
    this._fpsWindowStart = performance.now();
    this._lastFrameTime = performance.now();
    this._lastTexUpload = 0;
    this._rafId = null;
    this._destroyed = false;
    this._webglOk = false;

    this._initRenderer();
    if (this._webglOk) {
      this._buildStudioScene();
      this._bindInteractions();
      this._resize();
      this._resizeObserver = new ResizeObserver(() => this._resize());
      this._resizeObserver.observe(this.canvas);
      this._loadRealGlb();
    }

    this.setPose(CENTER_POSE.yaw, CENTER_POSE.pitch);
    this.setRgb('#8EC5FC', 72);
    this._startLoop();
  }

  _initRenderer() {
    try {
      this.renderer = new THREE.WebGLRenderer({
        canvas: this.canvas,
        antialias: true,
        alpha: true,
        powerPreference: 'high-performance',
      });
      this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      this.renderer.outputColorSpace = THREE.SRGBColorSpace;
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.08;
      this._webglOk = true;
    } catch {
      this._webglOk = false;
      this._fallbackCtx = this.canvas.getContext('2d');
    }
  }

  _buildStudioScene() {
    this.scene = new THREE.Scene();

    this.camera = new THREE.PerspectiveCamera(26, 1, 0.1, 60);
    this._updateCameraPosition();

    // Warm porcelain consumer-hardware studio 3-point lighting (aligned to design references)
    const keyLight = new THREE.DirectionalLight(0xfffdf9, 2.25);
    keyLight.position.set(3.8, 5.6, 4.8);
    this.scene.add(keyLight);

    const fillLight = new THREE.DirectionalLight(0xf6f2ec, 1.05);
    fillLight.position.set(-4.0, 3.2, 3.2);
    this.scene.add(fillLight);

    const rimLight = new THREE.DirectionalLight(0xffffff, 0.82);
    rimLight.position.set(0.4, 3.8, -4.4);
    this.scene.add(rimLight);

    const hemiLight = new THREE.HemisphereLight(0xffffff, 0xe8e2d9, 1.32);
    this.scene.add(hemiLight);

    // Seamless warm cyclorama floor shadow + subtle RGB optical bounce (no hard circle edge!)
    const shadowTex = createSoftRadialTexture([
      [0.0, 'rgba(38, 34, 30, 0.24)'],
      [0.36, 'rgba(38, 34, 30, 0.13)'],
      [0.68, 'rgba(38, 34, 30, 0.035)'],
      [1.0, 'rgba(38, 34, 30, 0.0)'],
    ]);
    const contactShadow = new THREE.Mesh(
      new THREE.PlaneGeometry(2.35, 1.85),
      new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, depthWrite: false }),
    );
    contactShadow.rotation.x = -Math.PI / 2;
    contactShadow.position.y = 0.002;
    this.scene.add(contactShadow);

    // Soft matte translucent desk reflection plane catching real-time RGB PointLight spill
    const spillTex = createSoftRadialTexture([
      [0.0, 'rgba(255, 255, 255, 0.84)'],
      [0.26, 'rgba(255, 255, 255, 0.56)'],
      [0.54, 'rgba(255, 255, 255, 0.20)'],
      [0.80, 'rgba(255, 255, 255, 0.045)'],
      [1.0, 'rgba(255, 255, 255, 0.0)'],
    ]);
    this.deskSpillMat = new THREE.MeshBasicMaterial({
      map: spillTex,
      color: this.rgbColor.clone(),
      transparent: true,
      opacity: 0.46,
      depthWrite: false,
    });
    const deskSpill = new THREE.Mesh(new THREE.PlaneGeometry(3.15, 2.55), this.deskSpillMat);
    deskSpill.rotation.x = -Math.PI / 2;
    deskSpill.position.y = 0.004;
    this.scene.add(deskSpill);

    // Subtle frosted base ambient light ring tucked cleanly beneath the base seam
    this.baseHaloMat = new THREE.MeshBasicMaterial({
      color: this.rgbColor.clone(),
      transparent: true,
      opacity: 0.52,
      depthWrite: false,
    });

    // Real-time PointLights for authentic RGB bounce onto lower anodized base & warm desk
    this.baseRgbLight = new THREE.PointLight(this.rgbColor.getHex(), 2.1, 3.8, 1.7);
    this.baseRgbLight.position.set(0, 0.16, 0.42);
    this.scene.add(this.baseRgbLight);

    this.baseRgbLightBack = new THREE.PointLight(this.rgbColor.getHex(), 1.2, 3.0, 1.7);
    this.baseRgbLightBack.position.set(0, 0.16, -0.42);
    this.scene.add(this.baseRgbLightBack);

    // Live 320x240 OLED expression CanvasTexture (wrapS Repeat + repeat.x=-1 corrects horizontal UV orientation on GLB screen plane)
    if (this.screenCanvas) {
      this.faceTexture = new THREE.CanvasTexture(this.screenCanvas);
      this.faceTexture.colorSpace = THREE.SRGBColorSpace;
      this.faceTexture.minFilter = THREE.LinearFilter;
      this.faceTexture.magFilter = THREE.LinearFilter;
      this.faceTexture.flipY = false;
      this.faceTexture.wrapS = THREE.RepeatWrapping;
      this.faceTexture.repeat.set(-1, 1);
      this.faceTexture.offset.set(1, 0);
    }

    this.modelRoot = new THREE.Group();
    this.scene.add(this.modelRoot);
  }

  _loadRealGlb() {
    const loader = new GLTFLoader();
    loader.load(
      this.modelUrl,
      (gltf) => {
        if (this._destroyed) return;
        const ok = this._setupOfficialGlb(gltf.scene);
        if (!ok) {
          this._buildMinimalFallback();
        }
        this.setRgb(this.rgbColor.getStyle(), Math.round(this.brightness * 100));
        this._updateCameraPosition();
      },
      undefined,
      () => {
        if (this._destroyed) return;
        this._buildMinimalFallback();
      },
    );
  }

  _tuneGlbMaterials(model) {
    this.ledMaterials = [];
    model.traverse((node) => {
      if (node.name === 'plane' || node.isCamera || node.isLight) {
        node.visible = false;
        return;
      }
      if (!node.isMesh) return;

      const mats = Array.isArray(node.material) ? node.material : [node.material];
      for (const m of mats) {
        if (!m) continue;
        const name = m.name || '';

        if (name === 'MTL12' || name === 'MTL12_001') {
          this.ledMaterials.push(m);
          m.roughness = 0.28;
          m.metalness = 0.05;
          m.emissive = this.rgbColor.clone();
          m.emissiveIntensity = 1.1;
          continue;
        }

        // Deep obsidian glass screen bezel (seamlessly matches OLED #060709 canvas)
        if (name === 'MTL7' || name === 'MTL8') {
          m.color?.setHex(0x060709);
          m.roughness = 0.14;
          m.metalness = 0.10;
          continue;
        }

        // Signature warm coral-orange hardware side button (MTL1)
        if (name === 'MTL1') {
          m.color?.setRGB(0.92, 0.42, 0.34);
          m.roughness = 0.42;
          m.metalness = 0.04;
          continue;
        }

        // Sculpted dark satin-anodized twin-foot base & inner mechanical yoke
        if (name === 'MTL0_002' || name === 'MTL2_001' || name === 'MTL0_001' || name === 'MTL2' || name === 'MTL10') {
          m.color?.setHex(name === 'MTL2_001' ? 0x3b3f47 : 0x5c616b);
          m.roughness = 0.42;
          m.metalness = 0.38;
          continue;
        }

        // Warm matte porcelain-white outer hardware shell
        if (m.color) {
          const lum = m.color.r * 0.299 + m.color.g * 0.587 + m.color.b * 0.114;
          if (lum > 0.72) {
            m.color.setHex(0xf5f4f1);
            m.roughness = 0.42;
            m.metalness = 0.03;
          } else {
            m.roughness = 0.48;
            m.metalness = 0.16;
          }
        }
      }
    });
  }

  _setupOfficialGlb(model) {
    const foundation = model.getObjectByName('_00_stackchan450_3');
    const centralComponent = model.getObjectByName('_00_stackchan450_2');
    const head = model.getObjectByName('_00_stackchan450_1');
    const headAssembly = model.getObjectByName('_00_stackchan450_1.001') || head;

    if (!foundation || !centralComponent || !head || !headAssembly) {
      return false;
    }

    this._tuneGlbMaterials(model);
    this.modelRoot.add(model);

    // Orient upright & normalize to consistent ~1.88 world-unit height standing cleanly on y = 0.01
    model.rotation.x = -Math.PI / 2;
    model.updateMatrixWorld(true);

    const rawBox = new THREE.Box3().setFromObject(model);
    const rawSize = rawBox.getSize(new THREE.Vector3());
    const largestDim = Math.max(rawSize.x, rawSize.y, rawSize.z, 1);
    model.scale.setScalar(1.88 / largestDim);
    model.updateMatrixWorld(true);

    const fittedBox = new THREE.Box3().setFromObject(model);
    const fittedCenter = fittedBox.getCenter(new THREE.Vector3());
    model.position.x -= fittedCenter.x;
    model.position.y += 0.015 - fittedBox.min.y;
    model.position.z -= fittedCenter.z;
    model.updateMatrixWorld(true);

    // Extract exact world transforms and calibrated dual-axis servo pivots (approved E_mid rig):
    //   - foundation (`_00_stackchan450_3`) stays fixed on `model`
    //   - yawPivotWorld sits on the neck vertical servo shaft axis (0, foundation.max.y, central.center.z)
    //   - pitchPivotWorld uses calibrated E_mid (0, 0.60, 0.40) in normalized model space so
    //     pitch 8°/82° extremes neither penetrate the base nor detach from the neck gimbal.
    const centralWorldMatrix = centralComponent.matrixWorld.clone();
    const headWorldMatrix = headAssembly.matrixWorld.clone();
    const foundationBounds = new THREE.Box3().setFromObject(foundation);
    const centralBoundsCenter = new THREE.Box3().setFromObject(centralComponent).getCenter(new THREE.Vector3());
    const centralOrigin = centralComponent.getWorldPosition(new THREE.Vector3());

    const yawPivotWorld = new THREE.Vector3(
      centralOrigin.x,
      foundationBounds.max.y,
      centralBoundsCenter.z,
    );
    const pitchPivotWorld = new THREE.Vector3(
      yawPivotWorld.x,
      0.60,
      0.40,
    );

    this.modelRoot.updateMatrixWorld(true);

    // Rig Yaw Axis
    this.yawAxis = new THREE.Group();
    this.yawAxis.name = 'yawAxis';
    this.modelRoot.add(this.yawAxis);
    this.yawAxis.position.copy(this.modelRoot.worldToLocal(yawPivotWorld.clone()));
    this.yawAxis.updateMatrixWorld(true);
    this.yawAxis.add(centralComponent);
    setLocalTransformFromWorld(centralComponent, this.yawAxis, centralWorldMatrix);

    // Rig Pitch Axis on top of Yaw Axis at calibrated E_mid pivot
    this.pitchAxis = new THREE.Group();
    this.pitchAxis.name = 'pitchAxis';
    this.yawAxis.add(this.pitchAxis);
    this.pitchAxis.position.copy(this.yawAxis.worldToLocal(pitchPivotWorld.clone()));
    this.pitchAxis.updateMatrixWorld(true);
    this.pitchAxis.add(headAssembly);
    setLocalTransformFromWorld(headAssembly, this.pitchAxis, headWorldMatrix);

    this.foundation = foundation;

    // Subtle physical RGB under-glow ring hugging the sculpted dark base perimeter
    const baseSize = foundationBounds.getSize(new THREE.Vector3());
    const ringRadius = Math.max(baseSize.x, baseSize.z) * 0.45;
    const underGlow = new THREE.Mesh(
      new THREE.RingGeometry(ringRadius * 0.72, ringRadius * 1.18, 48),
      this.baseHaloMat,
    );
    underGlow.rotation.x = -Math.PI / 2;
    underGlow.position.set(0, 0.008, 0);
    this.modelRoot.add(underGlow);

    // Mount live 320x240 OLED expression plane flush onto the GLB front obsidian glass screen
    if (this.faceTexture) {
      // Aligned cleanly to GLB head local mm space (exact center of obsidian glass bezel)
      const screenPlane = new THREE.Mesh(
        new THREE.PlaneGeometry(42.4, 31.8),
        new THREE.MeshBasicMaterial({ map: this.faceTexture, toneMapped: false }),
      );
      screenPlane.position.set(0, 15.86, 0.4);
      screenPlane.rotation.x = -Math.PI / 2;
      screenPlane.rotation.z = Math.PI;
      head.add(screenPlane);
    }

    this.modelSource = 'official-glb';
    return true;
  }

  _buildMinimalFallback() {
    // Safety fallback only if GLB fetch ever fails
    const grp = new THREE.Group();
    const whiteMat = new THREE.MeshStandardMaterial({ color: 0xf5f4f1, roughness: 0.44, metalness: 0.04 });
    const darkMat = new THREE.MeshStandardMaterial({ color: 0x4b505a, roughness: 0.44, metalness: 0.35 });
    const base = new THREE.Mesh(new THREE.BoxGeometry(1.1, 0.36, 0.82), darkMat);
    base.position.set(0, 0.18, 0);
    grp.add(base);

    this.yawAxis = new THREE.Group();
    this.yawAxis.position.set(0, 0.56, 0);
    this.pitchAxis = new THREE.Group();
    this.pitchAxis.position.set(0, 0.2, 0);
    const head = new THREE.Mesh(new THREE.BoxGeometry(1.45, 1.18, 0.92), whiteMat);
    head.position.set(0, 0.62, 0);
    this.pitchAxis.add(head);
    if (this.faceTexture) {
      const texClone = this.faceTexture;
      texClone.flipY = true;
      const scr = new THREE.Mesh(
        new THREE.PlaneGeometry(1.16, 0.87),
        new THREE.MeshBasicMaterial({ map: texClone, toneMapped: false }),
      );
      scr.position.set(0, 0.62, 0.466);
      this.pitchAxis.add(scr);
    }
    this.yawAxis.add(this.pitchAxis);
    grp.add(this.yawAxis);
    this.modelRoot.add(grp);
    this.foundation = base;
    this.modelSource = 'fallback';
  }

  _bindInteractions() {
    this.canvas.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'touch') return;
      this._draggingOrbit = true;
      this._orbitPointerId = e.pointerId;
      this._orbitLastX = e.clientX;
      this._orbitLastY = e.clientY;
      try {
        this.canvas.setPointerCapture?.(e.pointerId);
      } catch {
        // ignore synthetic pointer events
      }
    });

    this.canvas.addEventListener('pointermove', (e) => {
      if (!this._draggingOrbit || e.pointerId !== this._orbitPointerId) return;
      const dx = e.clientX - this._orbitLastX;
      const dy = e.clientY - this._orbitLastY;
      this._orbitLastX = e.clientX;
      this._orbitLastY = e.clientY;
      this.targetOrbitAzimuth = clamp(this.targetOrbitAzimuth - dx * 0.006, -0.95, 0.95);
      this.targetOrbitElevation = clamp(this.targetOrbitElevation + dy * 0.004, -0.16, 0.40);
    });

    const endOrbit = (e) => {
      if (e.pointerId === this._orbitPointerId) {
        this._draggingOrbit = false;
        this._orbitPointerId = null;
      }
    };
    this.canvas.addEventListener('pointerup', endOrbit);
    this.canvas.addEventListener('pointercancel', endOrbit);
    this.canvas.addEventListener('dblclick', () => {
      this.targetOrbitAzimuth = this.defaultOrbitAzimuth;
      this.targetOrbitElevation = this.defaultOrbitElevation;
    });
  }

  _updateCameraPosition() {
    if (!this.camera) return;
    const aspect = this.camera.aspect || 1;
    const cssHeight = this.canvas?.clientHeight || 500;
    const isNarrow = aspect < 1.15 || cssHeight < 390;

    const fovRad = THREE.MathUtils.degToRad(this.camera.fov);
    const halfTanV = Math.tan(fovRad / 2);
    const halfTanH = halfTanV * aspect;

    // Guaranteed generous breathing room across all yaw (±128°) & pitch (3..87°) poses on desktop and 390x844 mobile
    const minDistV = (isNarrow ? 1.58 : 1.40) / halfTanV + 0.72;
    const minDistH = (isNarrow ? 2.08 : 1.44) / Math.max(0.28, halfTanH) + 0.95;
    const baseDist = Math.max(isNarrow ? 8.2 : 5.95, minDistV, minDistH);

    const targetY = isNarrow ? 0.96 : 0.92;
    const elev = 0.16 + this.orbitElevation;
    const x = Math.sin(this.orbitAzimuth) * Math.cos(elev) * baseDist;
    const y = targetY + Math.sin(elev) * baseDist * 0.78;
    const z = Math.cos(this.orbitAzimuth) * Math.cos(elev) * baseDist;
    this.camera.position.set(x, y, z);
    this.camera.lookAt(0, targetY, 0);
  }

  _resize() {
    if (!this._webglOk || !this.canvas) return;
    const rect = this.canvas.getBoundingClientRect();
    const width = Math.max(1, Math.floor(rect.width));
    const height = Math.max(1, Math.floor(rect.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetW = Math.floor(width * dpr);
    const targetH = Math.floor(height * dpr);
    if (this.canvas.width !== targetW || this.canvas.height !== targetH) {
      this.renderer.setPixelRatio(dpr);
      this.renderer.setSize(width, height, false);
      this.camera.aspect = width / height;
      this.camera.updateProjectionMatrix();
      this._updateCameraPosition();
    }
  }

  setPose(yawDeg, pitchDeg) {
    const parsedYaw = Number(yawDeg);
    const parsedPitch = Number(pitchDeg);
    const safeYaw = clamp(Number.isFinite(parsedYaw) ? parsedYaw : CENTER_POSE.yaw, -123, 123);
    const safePitch = clamp(Number.isFinite(parsedPitch) ? parsedPitch : CENTER_POSE.pitch, 8, 82);
    // Yaw: 0° faces forward (+Z), negative turns left, positive turns right (aligned with joystick & firmware).
    this.targetYawRad = THREE.MathUtils.degToRad(safeYaw);
    // Pitch: 45° is level (0 rad); 82° looks upward (-X rotation in Three.js), 8° looks downward (+X rotation).
    this.targetPitchRad = THREE.MathUtils.degToRad(-(safePitch - CENTER_POSE.pitch));
  }

  setRgb(hexOrRgb, brightnessPct = 72) {
    const b = clamp(Number(brightnessPct), 0, 100) / 100;
    this.brightness = b;
    if (Array.isArray(hexOrRgb) && hexOrRgb.length === 3) {
      this.rgbColor.setRGB(hexOrRgb[0] / 255, hexOrRgb[1] / 255, hexOrRgb[2] / 255);
    } else if (typeof hexOrRgb === 'string') {
      this.rgbColor.set(hexOrRgb);
    }

    if (!this._webglOk) return;

    // Gentle optical chroma preservation under ACESFilmicToneMapping (refined light spill, never gaudy neon)
    const opticalColor = this.rgbColor.clone();
    const hsl = { h: 0, s: 0, l: 0 };
    opticalColor.getHSL(hsl);
    if (hsl.s > 0.10) {
      opticalColor.setHSL(hsl.h, Math.min(0.88, hsl.s * 1.12), Math.max(0.50, Math.min(0.72, hsl.l * 0.90)));
    }

    for (const mat of this.ledMaterials) {
      if (mat.color) mat.color.copy(opticalColor);
      if (mat.emissive) {
        mat.emissive.copy(opticalColor);
        mat.emissiveIntensity = b * 1.35;
      }
      mat.needsUpdate = true;
    }

    this.baseHaloMat.color.copy(opticalColor);
    this.baseHaloMat.opacity = b * 0.54;

    this.baseRgbLight.color.copy(opticalColor);
    this.baseRgbLight.intensity = b * 2.8;
    this.baseRgbLightBack.color.copy(opticalColor);
    this.baseRgbLightBack.intensity = b * 1.5;

    this.deskSpillMat.color.copy(opticalColor);
    this.deskSpillMat.opacity = b * 0.68;
  }

  getDebugState() {
    let ndcBounds = null;
    if (this._webglOk && this.modelRoot && this.camera && this.modelRoot.children.length > 0) {
      this.scene.updateMatrixWorld(true);
      this.camera.updateMatrixWorld(true);
      const box = new THREE.Box3().setFromObject(this.modelRoot);
      if (!box.isEmpty()) {
        const corners = [
          new THREE.Vector3(box.min.x, box.min.y, box.min.z),
          new THREE.Vector3(box.min.x, box.min.y, box.max.z),
          new THREE.Vector3(box.min.x, box.max.y, box.min.z),
          new THREE.Vector3(box.min.x, box.max.y, box.max.z),
          new THREE.Vector3(box.max.x, box.min.y, box.min.z),
          new THREE.Vector3(box.max.x, box.min.y, box.max.z),
          new THREE.Vector3(box.max.x, box.max.y, box.min.z),
          new THREE.Vector3(box.max.x, box.max.y, box.max.z),
        ];
        let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
        for (const c of corners) {
          c.project(this.camera);
          minX = Math.min(minX, c.x);
          maxX = Math.max(maxX, c.x);
          minY = Math.min(minY, c.y);
          maxY = Math.max(maxY, c.y);
        }
        ndcBounds = {
          minX: Number(minX.toFixed(3)),
          maxX: Number(maxX.toFixed(3)),
          minY: Number(minY.toFixed(3)),
          maxY: Number(maxY.toFixed(3)),
        };
      }
    }
    return {
      webgl: this._webglOk,
      source: this.modelSource,
      fps: Number(this.fps.toFixed(1)),
      yawDeg: Number(THREE.MathUtils.radToDeg(this.currentYawRad).toFixed(2)),
      pitchDeg: Number((CENTER_POSE.pitch - THREE.MathUtils.radToDeg(this.currentPitchRad)).toFixed(2)),
      rgbHex: `#${this.rgbColor.getHexString()}`,
      brightness: Math.round(this.brightness * 100),
      ndcBounds,
    };
  }

  _startLoop() {
    const tick = (now) => {
      if (this._destroyed) return;
      this._rafId = requestAnimationFrame(tick);

      const dt = Math.min(Math.max((now - this._lastFrameTime) / 1000, 0.001), 0.05);
      this._lastFrameTime = now;

      this._fpsFrames++;
      const winMs = now - this._fpsWindowStart;
      if (winMs >= 500) {
        this.fps = (this._fpsFrames * 1000) / winMs;
        this._fpsFrames = 0;
        this._fpsWindowStart = now;
        this.onFps(this.fps);
      }

      if (!this._webglOk) {
        this._drawFallback2D();
        return;
      }

      this._resize();

      const alpha = 1 - Math.exp(-15 * dt);
      this.currentYawRad += (this.targetYawRad - this.currentYawRad) * alpha;
      this.currentPitchRad += (this.targetPitchRad - this.currentPitchRad) * alpha;

      if (this.yawAxis) this.yawAxis.rotation.y = this.currentYawRad;
      if (this.pitchAxis) this.pitchAxis.rotation.x = this.currentPitchRad;

      // Subtle living ambient breathing on the base RGB light pool
      const breathe = 0.94 + Math.sin(now * 0.0022) * 0.06;
      this.deskSpillMat.opacity = this.brightness * 0.68 * breathe;
      this.baseRgbLight.intensity = this.brightness * 2.8 * breathe;

      const orbitAlpha = 1 - Math.exp(-10 * dt);
      const orbitChanged =
        Math.abs(this.targetOrbitAzimuth - this.orbitAzimuth) > 0.0004 ||
        Math.abs(this.targetOrbitElevation - this.orbitElevation) > 0.0004;
      if (orbitChanged) {
        this.orbitAzimuth += (this.targetOrbitAzimuth - this.orbitAzimuth) * orbitAlpha;
        this.orbitElevation += (this.targetOrbitElevation - this.orbitElevation) * orbitAlpha;
        this._updateCameraPosition();
      }

      // Upload live 320x240 face texture at ~30Hz for crisp 60fps rendering
      if (this.faceTexture && now - this._lastTexUpload >= 32) {
        this.faceTexture.needsUpdate = true;
        this._lastTexUpload = now;
      }

      this.renderer.render(this.scene, this.camera);
    };

    this._rafId = requestAnimationFrame(tick);
  }

  _drawFallback2D() {
    if (!this._fallbackCtx) return;
    const w = this.canvas.clientWidth || 320;
    const h = this.canvas.clientHeight || 240;
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    const ctx = this._fallbackCtx;
    ctx.fillStyle = '#F7F4EF';
    ctx.fillRect(0, 0, w, h);
    if (this.screenCanvas) {
      const sw = Math.min(w * 0.58, 240);
      const sh = sw * 0.75;
      ctx.drawImage(this.screenCanvas, (w - sw) / 2, (h - sh) / 2, sw, sh);
    }
  }

  destroy() {
    this._destroyed = true;
    if (this._rafId !== null) cancelAnimationFrame(this._rafId);
    if (this._resizeObserver) this._resizeObserver.disconnect();
    if (this.faceTexture) this.faceTexture.dispose();
    if (this.renderer) this.renderer.dispose();
  }
}

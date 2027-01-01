import * as THREE from 'three'
import { OrbitControls } from './vendor/controls/OrbitControls.js'
import { GLTFLoader } from './vendor/loaders/GLTFLoader.js'
import { RoomEnvironment } from './vendor/environments/RoomEnvironment.js'
import { createTinter } from './tint.js'

const poses = {
  studio: { env: 0.47, key: [0xffeed5, 1.9], fill: [0xb5d5ff, 0.73], rim: [0xd7ebff, 2.6] },
  rain: { env: 0.18, key: [0x45dfff, 2.5], fill: [0x41b7ff, 0.6], rim: [0xff933d, 7.8] },
  clay: { env: 0.46, key: [0xfff3df, 2.6], fill: [0xdbeaff, 0.65], rim: [0xffdfc2, 2.4] },
}
// Vehicles face +X. Favour the grille, keep signs legible and look down
// onto low modules or up into the decorative underside of a ceiling.
function homeView(asset) {
  const [width, depth, height] = asset.dimensions_m || [1, 1, 1]
  if (asset.collection === 'vehicles') return [1.05, 0.47, 1]
  if (asset.slug === 'ceiling_coffer_4m') return [0.6, -1.25, 1]
  if (height < 0.3 * Math.min(width, depth)) return [0.6, 1.25, 1]
  if (depth > 4 * width) return [1, 0.32, 0.39]
  return [0.48, 0.37, 1]
}
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')

// Fading, anti-aliased meter lines and decimeter subdivisions stay in world units.
function scaleGrid() {
  const material = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, side: THREE.DoubleSide,
    uniforms: { extent: { value: 1 }, accent: { value: new THREE.Color() } },
    vertexShader: `
      varying vec2 ground;
      void main() {
        vec4 world = modelMatrix * vec4(position, 1.);
        ground = world.xz;
        gl_Position = projectionMatrix * viewMatrix * world;
      }`,
    fragmentShader: `
      varying vec2 ground;
      uniform float extent;
      uniform vec3 accent;
      float grid(vec2 p) {
        vec2 derivative = max(fwidth(p), vec2(0.0001));
        vec2 dist = abs(fract(p - .5) - .5) / derivative;
        vec2 lines = (1. - smoothstep(vec2(.0), vec2(1.), dist))
                   * (1. - smoothstep(vec2(.08), vec2(.55), derivative));
        return max(lines.x, lines.y);
      }
      void main() {
        float opacity = grid(ground * 10.) * .041 + grid(ground) * .19;
        vec2 axis = 1. - smoothstep(vec2(.1), vec2(1.3), abs(ground) / max(fwidth(ground), vec2(.0001)));
        vec3 ink = mix(vec3(.74,.80,.87), accent, axis.x);
        ink = mix(ink, vec3(.99,.46,.43), axis.y);
        float fade = 1. - smoothstep(.22, 1., length(ground)/extent);
        gl_FragColor = vec4(ink, fade * (opacity + .16 * max(axis.x,axis.y)));
      }`,
  })
  const grid = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), material)
  grid.rotation.x = -Math.PI / 2
  return grid
}

function disposeModel(root) {
  const resources = new Set()
  root.traverse(mesh => {
    if (!mesh.isMesh) return
    resources.add(mesh.geometry)
    for (const material of [mesh.material].flat()) {
      resources.add(material)
      for (const value of Object.values(material)) {
        if (value?.isTexture) resources.add(value)
      }
    }
  })
  for (const resource of resources) resource.dispose()
  root.removeFromParent()
}

// Fit to the actual silhouettes, including wide signs and objects above the floor.
// Project each point onto the four sides of the frustum. Midpoints of the
// limiting planes center asymmetric silhouettes without moving the model.
function frameDistance(model, center, target, camera, height, homeDirection) {
  const view = new THREE.Quaternion().setFromRotationMatrix(
    new THREE.Matrix4().lookAt(homeDirection, new THREE.Vector3(), camera.up)
  )
  const inverseView = view.clone().invert()
  const slope = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))
  const horizontal = slope * camera.aspect * 0.87
  const vertical = slope * Math.min(0.75, 1 - 212 / Math.max(370, height))
  const point = new THREE.Vector3()
  let left = Infinity, right = -Infinity, bottom = Infinity, top = -Infinity
  model.traverse(mesh => {
    if (!mesh.isMesh) return
    const vertices = mesh.geometry.attributes.position
    for (let i = 0; i < vertices.count; i++) {
      point.fromBufferAttribute(vertices, i).applyMatrix4(mesh.matrixWorld).sub(center).applyQuaternion(inverseView)
      left = Math.min(left, point.x - point.z * horizontal)
      right = Math.max(right, point.x + point.z * horizontal)
      bottom = Math.min(bottom, point.y - point.z * vertical)
      top = Math.max(top, point.y + point.z * vertical)
    }
  })
  target.set((left + right) / 2, (bottom + top) / 2, 0).applyQuaternion(view).add(center)
  return Math.max((right - left) / (2 * horizontal), (top - bottom) / (2 * vertical))
}

export function createViewport(canvas, compass) {
  const context = canvas.getContext('webgl2', { alpha: true, antialias: true })
  if (!context) return null

  const renderer = new THREE.WebGLRenderer({ canvas, context, antialias: true, alpha: true })
  renderer.setPixelRatio(THREE.MathUtils.clamp(devicePixelRatio, 1.5, 2))
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.toneMappingExposure = 0.86
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = THREE.PCFSoftShadowMap
  renderer.shadowMap.autoUpdate = false

  // Room reflections give polished metals detail without fetching an HDR image.
  const scene = new THREE.Scene()
  const room = new RoomEnvironment()
  const pmrem = new THREE.PMREMGenerator(renderer)
  scene.environment = pmrem.fromScene(room, 0.04).texture
  pmrem.dispose()
  room.dispose()

  const homeDirection = new THREE.Vector3()
  const camera = new THREE.PerspectiveCamera(33)
  camera.position.z = 1
  const orbit = new OrbitControls(camera, canvas)
  orbit.enableDamping = true
  orbit.dampingFactor = 0.12
  orbit.autoRotateSpeed = 1.45

  const key = new THREE.DirectionalLight()
  const fill = new THREE.DirectionalLight()
  const rim = new THREE.DirectionalLight()
  key.castShadow = true
  key.shadow.mapSize.set(1024, 1024)
  key.shadow.bias = -0.00035
  const grid = scaleGrid()
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(2, 2),
    new THREE.ShadowMaterial({ opacity: 0.49, depthWrite: false }))
  floor.receiveShadow = true
  floor.rotation.x = -Math.PI / 2
  floor.renderOrder = 1
  scene.add(key, key.target, rim, rim.target, fill, fill.target, floor, grid)

  const clay = new THREE.MeshStandardMaterial({ color: 0xd9a47c, roughness: 0.9 })
  const wire = new THREE.MeshBasicMaterial({ color: 0xaddfed, wireframe: true })
  const loader = new GLTFLoader()
  const tinter = createTinter()
  const center = new THREE.Vector3()
  const target = new THREE.Vector3()
  const axes = [
    // Sculta Z up maps to glTF +Y, Sculta +Y to glTF -Z.
    new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 0, -1), new THREE.Vector3(0, 1, 0),
  ].map((axis, index) => ({ axis, group: compass.querySelectorAll('g')[index] }))

  let model, tween, frame, previousTime
  let sequence = 0
  let span = 1
  let preset = 'studio'
  let useWire = false
  let active = true

  function updateAxes() {
    if (!grid.visible) return
    const inverse = camera.quaternion.clone().invert()
    for (const { axis, group } of axes) {
      const { x, y } = axis.clone().applyQuaternion(inverse).multiplyScalar(31)
      group.querySelector('line').setAttribute('x2', x)
      group.querySelector('line').setAttribute('y2', -y)
      group.querySelector('circle').setAttribute('cx', x)
      group.querySelector('circle').setAttribute('cy', -y)
      group.querySelector('text').setAttribute('x', x)
      group.querySelector('text').setAttribute('y', -y)
    }
  }

  // OrbitControls requests new frames while damping. Idle tabs do no WebGL work.
  function invalidate() {
    if (active && !frame) frame = requestAnimationFrame(render)
  }

  function render(now) {
    frame = null
    if (!active) return
    const delta = Math.min(((now - previousTime) || 0) / 1000, 0.06)
    previousTime = now
    if (tween) {
      const t = THREE.MathUtils.clamp((now - tween.start) / 460, 0, 1)
      const ease = 1 - (1 - t) ** 3
      orbit.target.lerpVectors(tween.fromTarget, target, ease)
      const angle = tween.rotation.clone().slerp(new THREE.Quaternion(), ease)
      camera.position.copy(homeDirection).applyQuaternion(angle)
        .multiplyScalar(THREE.MathUtils.lerp(tween.fromDistance, tween.distance, ease)).add(orbit.target)
      if (t >= 1) tween = null
      else invalidate()
    }
    orbit.update(tween ? 0 : delta)
    updateAxes()
    renderer.render(scene, camera)
    if (orbit.autoRotate) invalidate()
  }
  function updateGridColor() {
    grid.material.uniforms.accent.value.set(getComputedStyle(document.documentElement).getPropertyValue('--accent').trim())
    invalidate()
  }
  window.addEventListener('studio-theme', updateGridColor)
  updateGridColor()
  orbit.addEventListener('change', invalidate)
  orbit.addEventListener('start', () => { tween = null })

  function reset(entering = false) {
    if (!model) return
    const distance = frameDistance(model, center, target, camera, canvas.clientHeight, homeDirection)
    const direction = entering ? homeDirection : camera.position.clone().sub(orbit.target).normalize()
    const fromDistance = entering ? distance * 1.16 : orbit.getDistance()
    // Clear any momentum from a previous drag.
    orbit.enableDamping = false
    orbit.update(0)
    orbit.enableDamping = true
    orbit.maxDistance = distance * 10
    orbit.minDistance = span * 0.025
    camera.near = span / 1000
    camera.far = orbit.maxDistance + span * 20
    camera.updateProjectionMatrix()
    if (reducedMotion.matches) {
      tween = null
      orbit.target.copy(target)
      camera.position.copy(homeDirection).multiplyScalar(distance).add(target)
    } else {
      tween = {
        fromTarget: entering ? target.clone() : orbit.target.clone(), fromDistance, distance,
        rotation: new THREE.Quaternion().setFromUnitVectors(homeDirection, direction),
        start: performance.now(),
      }
    }
    invalidate()
  }

  function appearance() {
    const lighting = poses[preset]
    scene.environmentIntensity = lighting.env
    for (const [light, [color, intensity]] of [[key, lighting.key], [fill, lighting.fill], [rim, lighting.rim]]) {
      light.color.setHex(color)
      light.intensity = intensity
    }
    floor.visible = !useWire
    model?.traverse(mesh => {
      if (!mesh.isMesh) return
      mesh.material = useWire ? wire : preset === 'clay' ? clay : tinter.material(mesh.userData.original)
      mesh.castShadow = preset === 'clay' || !mesh.userData.original.transparent
    })
    renderer.shadowMap.needsUpdate = true
    invalidate()
  }

  async function load(asset) {
    const ticket = ++sequence
    tween = null
    if (model) {
      model.traverse(mesh => { if (mesh.isMesh) mesh.material = mesh.userData.original })
      disposeModel(model)
      tinter.dispose()
      model = null
      renderer.shadowMap.needsUpdate = true
      invalidate()
    }
    const { scene: next } = await loader.loadAsync(asset.urls.glb)
    if (ticket !== sequence) return disposeModel(next)
    const bounds = new THREE.Box3().setFromObject(next, true)
    if (bounds.isEmpty()) throw new Error('GLB contains no geometry')
    model = next
    homeDirection.set(...homeView(asset)).normalize()
    model.traverse(mesh => {
      if (!mesh.isMesh) return
      mesh.userData.original = mesh.material
      mesh.receiveShadow = true
    })
    scene.add(model)

    bounds.getCenter(center)
    const size = bounds.getSize(new THREE.Vector3())
    span = Math.max(size.x, size.y, size.z)
    // The ceiling is viewed from below, floor decks can sit below the origin.
    const ceiling = homeDirection.y < 0
    grid.position.y = ceiling ? bounds.max.y : Math.min(0, bounds.min.y)
    const extent = Math.max(2, span * 2.4 + center.length())
    grid.material.uniforms.extent.value = extent
    grid.scale.setScalar(extent)
    floor.scale.setScalar(extent)
    floor.position.y = grid.position.y - span * 0.0002
    key.position.set(-1.65, ceiling ? -2.8 : 2.8, 1.4).multiplyScalar(span).add(center)
    fill.position.set(2, 0.8, 1.4).multiplyScalar(span).add(center)
    rim.position.set(1.3, 1.2, -2).multiplyScalar(span).add(center)
    for (const light of [key, fill, rim]) light.target.position.copy(center)
    Object.assign(key.shadow.camera, {
      top: span, right: span, left: -span, bottom: -span, near: span, far: 8 * span + center.length(),
    })
    key.shadow.camera.updateProjectionMatrix()
    key.shadow.normalBias = span * 0.001
    appearance()
    reset(true)
  }

  new ResizeObserver(() => {
    const { clientWidth: width, clientHeight: height } = canvas
    if (!width || !height) return
    renderer.setSize(width, height, false)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
    reset(true)
  }).observe(canvas)

  return {
    load, reset,
    show(visible) {
      active = visible
      if (active) invalidate()
    },
    light(mode) { preset = mode; appearance() },
    tint(color, strength) { tinter.set(color, strength); appearance() },
    wire(enabled) { useWire = enabled; appearance() },
    grid(enabled) {
      grid.visible = enabled
      compass.toggleAttribute('hidden', !enabled)
      invalidate()
    },
    rotate(enabled) { orbit.autoRotate = enabled; invalidate() },
  }
}

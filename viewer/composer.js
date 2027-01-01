import * as THREE from 'three'
import { GLTFLoader } from './vendor/loaders/GLTFLoader.js'
import { OrbitControls } from './vendor/controls/OrbitControls.js'
import { RoomEnvironment } from './vendor/environments/RoomEnvironment.js'
import {
  cleanGrips, cleanRotations, cloneActor, poses, setItemPose, withoutLimbs,
} from './poses.js'
import { createPoseGizmo, createPosePanel } from './pose_gizmo.js'
import {
  api, capabilityRow, confirmDialog, createHistory, el, icon, isCast, isFormField, onShelf, post, relativeUrl, shelves,
  titleCase,
} from './ui_helpers.js'
import { cleanTint, createTintControl, createTinter, isTint } from './tint.js'

const slots = {
  wall_interior: ['Interior wall', 0xb8a590], wall_exterior: ['Exterior wall', 0x704835],
  floor_main: ['Floor', 0x785c42], ceiling_main: ['Ceiling', 0xc4bdb1], trim_wood: ['Wood trim', 0x5d361f],
}
const moods = {
  noir_night: [0x9fc1ff, 0xff9241], rain_dusk: [0x62cbff, 0xff7056],
  tungsten_interior: [0xffbf85, 0xff5d32], sodium_street: [0xff8f31, 0x7cbeff],
  arcane_cyan: [0x40f5ff, 0xb966ff],
}
const round = n => Math.round(n * 1000) / 1000
const practicals = {
  Spot: ['spot', '#ffdfaf', 180, 0.15, 2.6],
  Lamp: ['point', '#ffbb77', 65, 0.14, 1.4],
  Neon: ['area', '#ff478f', 120, 0.55, 2.2],
  Arcane: ['point', '#46f7ff', 95, 0.22, 1.2],
}
// Blender Z up → Three/glTF Y up. Keep the authored prop origin in the floor plane.
const toView = ([x, y, z]) => new THREE.Vector3(x, z, -y)
const toScene = ({ x, y, z }) => [x, -z, y].map(round)

// Normalized proportions and wardrobe match stage/compose_scene.py.
const pegColors = ['#ef4058', '#168bff', '#ffac18', '#06c58d', '#a560ff', '#f54db6', '#07cddd', '#98cd24']
function pegColor(scene, item, assets) {
  if (isTint(item.peg_color)) return item.peg_color
  const index = scene.items.filter(i => isCast(assets.get(i.slug))).findIndex(i => i.id === item.id)
  if (pegColors[index]) return pegColors[index]
  const channel = n => {
    const k = (n + 6 * (index * .61803398875 % 1)) % 6
    return Math.round(255 * .96 * (1 - .84 * Math.max(0, Math.min(k, 4-k, 1)))).toString(16).padStart(2, '0')
  }
  return '#' + channel(5) + channel(3) + channel(1)
}

function makePeg(height, seated, scale) {
  const body = new THREE.Group()
  body.name = 'Peg'
  body.scale.setScalar(height)
  const coat = new THREE.MeshStandardMaterial({ roughness: .9 })
  const hip = seated ? Math.max(.24, .46 / (height * scale)) : .48
  function part(name, geometry, x, y, z, parent = body, material = coat) {
    const mesh = new THREE.Mesh(geometry, material)
    mesh.name = name
    mesh.position.set(x, y, z)
    mesh.castShadow = true
    parent.add(mesh)
    return mesh
  }
  for (const x of [-.055, .055]) {
    if (seated) part('Thigh', new THREE.CylinderGeometry(.036, .036, .24, 32),
      x, hip+.034, .12).rotation.x = Math.PI/2
    const length = seated ? .274 : hip
    part('Leg', new THREE.CylinderGeometry(.034, .034, length, 32),
      x, hip + (seated ? .034 : 0) - length/2, seated ? .24 : 0)
  }
  part('Torso', new THREE.CylinderGeometry(1.25, 1, .30, 32), 0, hip+.15, 0).scale.set(.092, 1, .065)
  part('Neck', new THREE.CylinderGeometry(.039, .039, .05, 32), 0, hip+.322, 0)
  const gaze = new THREE.Group()
  gaze.position.y = hip+.43
  body.add(gaze)
  part('Head', new THREE.SphereGeometry(1, 32, 16), 0, 0, 0, gaze).scale.set(.075, .09, .078)
  part('Nose', new THREE.ConeGeometry(.027, .09, 32), 0, 0, .114, gaze,
    new THREE.MeshBasicMaterial({ color: 0xffffff, toneMapped: false })).rotation.x = Math.PI/2
  body.updatePeg = (item, color) => {
    coat.color.set(color)
    const [x, y, z] = item.bone_rotations?.Head ?? [0, 0, 0]
    const rad = THREE.MathUtils.degToRad
    // Apply the local Head delta after the look, mapping Blender XYZ into Three axes.
    gaze.rotation.set(rad(-item.head_pitch_deg), rad(item.head_yaw_deg), 0, 'YZX')
    gaze.quaternion.multiply(new THREE.Quaternion().setFromEuler(new THREE.Euler(rad(x), rad(z), rad(-y), 'YZX')))
  }
  return body
}

const defaults = {
  shell: {
    width_m: 8, depth_m: 8, height_m: 3.2, open_front: true, outdoor: false,
    skybox: 'mood_auto', backdrop: 'none', backdrop_rot_deg: 0, backdrop_height_m: 0, backdrop_scale: 1,
  },
  materials: {
    wall_interior: 'office_aged_plaster', wall_exterior: 'brooklyn_noir_brick',
    floor_main: 'restaurant_wainscot_oak', ceiling_main: 'office_aged_plaster', trim_wood: 'native',
  },
  lighting: {
    mood: 'noir_night', exposure: 0.35, key_angle_deg: 240, key_elevation_deg: 38,
    key_color: null, key_strength: 1, fill_softness: 0.45, haze: 0, hide_actors: false,
  },
  camera: { pos: [2.8, -2.9, 1.58], target: [-0.4, 1.5, 1.06], lens_mm: 28, motion: 'static' },
  item: { pos: [0, 0, 0], rot_z_deg: 0, scale: 1, pose: 'standing_idle', head_yaw_deg: 0, head_pitch_deg: 0 },
  light: {
    kind: 'point', label: 'Lamp', pos: [0, 0, 1.4], target: [0, 0, 0],
    color: '#ffbb77', watts: 65, radius: 0.14, spot_angle_deg: 55,
  },
}

// Templates come from the catalog. These two keep the Composer usable
// when only the generated ./manifest.json is available.
const fallbackTemplates = [
  { id: 'empty', title: 'Empty 8×8m', group: 'Starter Sets', scene: {} },
  { id: 'office', title: 'Detective Office', group: 'Starter Sets', scene: { items: [
    { slug: 'executive_oak_desk', pos: [0.6, 1.2, 0], rot_z_deg: 200 },
    { slug: 'swivel_banker_chair', pos: [0.29, 2.05, 0], rot_z_deg: 20 },
    { slug: 'noir_tape_recorder', pos: [1.01, 1.24, 0.78], rot_z_deg: 20 },
    { slug: 'rolling_casefile_cart', pos: [-1.18, 1.85, 0], rot_z_deg: 35 },
    { slug: 'venetian_blind_window', pos: [-2.75, 3.95, 0.78] },
    { slug: 'venetian_blind_window', pos: [-1.15, 3.95, 0.78] },
    { slug: 'brass_floor_lamp', pos: [-2.35, 2.2, 0] },
    { slug: 'chesterfield_noir_sofa', pos: [-3.28, 0, 0], rot_z_deg: 90 },
    { slug: 'interior_parlor_palm', pos: [-3.32, 3.28, 0] },
    { slug: 'draped_trenchcoat_rack', pos: [1.95, 3.37, 0] },
  ] } },
]
export const templatesFor = manifest => manifest.templates?.length ? manifest.templates : fallbackTemplates

const isRecord = value => !!value && typeof value === 'object' && !Array.isArray(value)

/** Drop anything unusable from an actor's optional pose fields. Scenes without them stay as they are. */
function cleanItemPose(item) {
  if ('bone_rotations' in item || 'hand_grips' in item) setItemPose(item, item.bone_rotations, item.hand_grips)
}

const mapLimits = { width_m: [0.5, 200], depth_m: [0.5, 200], opacity: [0.05, 1], offset_x: [-100, 100], offset_y: [-100, 100] }
const mapDefaults = { width_m: 8, depth_m: 8, opacity: 0.85, offset_x: 0, offset_y: 0 }
/** A battlemap with every field in range, or null. The picture must be a file on this studio server. */
export function cleanBattlemap(value) {
  if (!isRecord(value)) return null
  const link = relativeUrl(value.url)
  const id = value.file_id ?? value.id ?? (link && new URL(link, location.href).searchParams.get('id'))
  if (typeof id !== 'string' || !id) return null
  const map = { file_id: id, url: '../api/media?id=' + encodeURIComponent(id) }
  for (const [key, [min, max]] of Object.entries(mapLimits)) {
    const n = Number.isFinite(value[key]) ? value[key] : mapDefaults[key]
    map[key] = round(THREE.MathUtils.clamp(n, min, max))
  }
  if ('show_in_render' in value && typeof value.show_in_render !== 'boolean') return null
  map.show_in_render = value.show_in_render ?? true
  return map
}

// ---- Top-down battlemap camera ----
const shotAspect = 1.5 // Render Shot is always 3:2.
const squareSize = 1.5 // One 5 ft grid square, in metres.
const spanLimits = [1, 100], topdownHeights = [4, 80]
const battlecamFlags = ['hide_ceiling', 'grid_overlay']
/** The narrowest 3:2 view that shows the whole floor, in half-metre steps. */
export const roomSpan = ({ width_m: w, depth_m: d }) =>
  THREE.MathUtils.clamp(Math.ceil(2 * Math.max(w, d * shotAspect)) / 2, 2, spanLimits[1])
/** Drop unusable top-down fields. A top-down camera gets all of them, and other cameras stay as they are. */
export function cleanBattlecam(camera, shell) {
  if (!isRecord(camera)) return
  if ('mode' in camera && !['perspective', 'topdown'].includes(camera.mode)) delete camera.mode
  for (const [key, limits] of [['ortho_scale', spanLimits], ['topdown_height', topdownHeights]]) {
    if (!(key in camera)) continue
    if (Number.isFinite(camera[key])) camera[key] = round(THREE.MathUtils.clamp(camera[key], ...limits))
    else delete camera[key]
  }
  for (const key of battlecamFlags) if (key in camera && typeof camera[key] !== 'boolean') delete camera[key]
  if (camera.mode !== 'topdown') return
  camera.ortho_scale ??= roomSpan(shell)
  camera.hide_ceiling ??= true
  camera.grid_overlay ??= false
  camera.topdown_height ??= THREE.MathUtils.clamp(round(shell.height_m + 4), 14, topdownHeights[1])
}
/** Grid squares across and down the rendered picture. */
export function gridReadout(span) {
  const count = metres => String(Math.round(metres / squareSize * 10) / 10)
  return `${count(span)} × ${count(span / shotAspect)} squares @ 1.5m (5 ft)`
}

// ---- Backlot Sets: whole 3D worlds from a pack's sets/ folder ----
const slugPattern = /^[a-z0-9][a-z0-9_-]{0,63}$/
const setScales = [0.1, 10], setTurns = [-180, 180], reach = 500
const clampTo = (value, [min, max], fallback) =>
  round(THREE.MathUtils.clamp(Number.isFinite(value) ? value : fallback, min, max))
function setRotation(value) {
  const angle = Number.isFinite(value) ? value % 360 : 0
  return angle <= -180 ? angle + 360 : angle > 180 ? angle - 360 : angle
}
const isPoint = value => Array.isArray(value) && value.length === 3 && value.every(Number.isFinite)
/** Put the Backlot fields of a room shell in range. A shell without any of them stays exactly as it is. */
export function cleanBacklot(shell) {
  if (!isRecord(shell)) return
  const fields = ['mode', 'backlot_set', 'backlot_scale', 'backlot_rot_deg', 'backlot_use_set_lights']
  if (!fields.some(key => key in shell)) return
  shell.mode = shell.mode === 'backlot' ? 'backlot' : 'modular'
  shell.backlot_set = typeof shell.backlot_set === 'string' && slugPattern.test(shell.backlot_set) ? shell.backlot_set : null
  shell.backlot_scale = clampTo(shell.backlot_scale, setScales, 1)
  shell.backlot_rot_deg = setRotation(shell.backlot_rot_deg)
  shell.backlot_use_set_lights = typeof shell.backlot_use_set_lights === 'boolean' ? shell.backlot_use_set_lights : true
}
/** The usable sets in a server answer, with only same-origin links and complete camera bookmarks. */
export function cleanSets(rows) {
  const found = new Map()
  for (const row of Array.isArray(rows) ? rows : []) {
    if (!isRecord(row) || typeof row.slug !== 'string' || !slugPattern.test(row.slug) || found.has(row.slug)) continue
    const preview_url = relativeUrl(row.preview_url)
    if (!preview_url) continue
    const cameras = (Array.isArray(row.cameras) ? row.cameras : [])
      .filter(shot => isRecord(shot) && typeof shot.id === 'string' && shot.id && isPoint(shot.pos) && isPoint(shot.target) &&
        Math.hypot(...shot.pos.map((n, i) => n - shot.target[i])) >= 0.2)
      .map(shot => ({
        id: shot.id, label: String(shot.label || titleCase(shot.id)), pos: shot.pos, target: shot.target,
        lens_mm: clampTo(shot.lens_mm, [12, 200], 28),
      }))
    found.set(row.slug, {
      slug: row.slug, title: String(row.title || titleCase(row.slug)), category: String(row.category || 'Set'),
      description: String(row.description || ''), pack_title: String(row.pack_title || ''),
      bounds_m: isPoint(row.bounds_m) && row.bounds_m.every(n => n > 0) ? row.bounds_m : [20, 20, 8],
      spawn_pos: isPoint(row.spawn_pos) ? row.spawn_pos : [0, 0, 0],
      default_camera: row.default_camera, cameras, has_blend: row.has_blend === true,
      preview_url, thumb_url: relativeUrl(row.thumb_url),
    })
  }
  return [...found.values()]
}
/** A point authored inside a set, after the set is scaled and turned around Z. */
export function placeInSet([x, y, z], { backlot_scale: scale = 1, backlot_rot_deg: degrees = 0 }) {
  const turn = THREE.MathUtils.degToRad(degrees)
  const cos = Math.cos(turn), sin = Math.sin(turn)
  return [x * cos - y * sin, x * sin + y * cos, z].map(n => clampTo(n * scale, [-reach, reach], 0))
}
/** The footprint and height of a placed set, in the same fields as a room shell. */
export function setSpace({ bounds_m: [w, d, h] }, { backlot_scale: scale = 1, backlot_rot_deg: degrees = 0 }) {
  const turn = THREE.MathUtils.degToRad(degrees)
  const cos = Math.abs(Math.cos(turn)), sin = Math.abs(Math.sin(turn))
  return { width_m: round(scale * (w * cos + d * sin)), depth_m: round(scale * (w * sin + d * cos)), height_m: round(scale * h) }
}

/** Both clamping and downscaling can collapse a previously valid sight line. */
function boundedShot(pos, target, lens_mm) {
  const limit = n => clampTo(n, [-reach, reach], 0)
  pos = pos.map(limit)
  target = target.map(limit)
  if (Math.hypot(...pos.map((n, i) => n - target[i])) < 0.2) {
    pos[1] = round(target[1] + (target[1] < 0 ? 0.25 : -0.25))
  }
  return { pos, target, lens_mm }
}

function setShot({ pos, target, lens_mm }, shell) {
  return boundedShot(placeInSet(pos, shell), placeInSet(target, shell), lens_mm)
}

export function openingShot(set, shell) {
  const saved = set.cameras.find(shot => shot.id === set.default_camera) ?? set.cameras[0]
  if (saved) return setShot(saved, shell)
  const { width_m, depth_m, height_m } = setSpace(set, shell)
  const base = placeInSet(set.spawn_pos, shell)[2]
  const lens = 28
  const away = Math.hypot(width_m, depth_m, height_m) / 2 / Math.sin(Math.atan(12 / lens))
  const target = [0, 0, base + height_m / 4]
  return boundedShot([0.2, -0.85, 0.49].map((n, i) => target[i] + n * away), target, lens)
}

/** Keep every nested GLTFLoader request inside this preview. */
export function backlotLoader(preview) {
  if (relativeUrl(preview) !== preview) throw new Error('Invalid Backlot preview')
  const manager = new THREE.LoadingManager()
  manager.setURLModifier(url => {
    if (url === preview || /^(?:blob:|data:image\/(?:png|jpeg|webp);base64,)/.test(url)) return url
    throw new Error('External Backlot resource blocked')
  })
  return new GLTFLoader(manager)
}

/** Build a complete scene from a template, using only what the catalog has. */
export function starter(key, manifest) {
  const template = templatesFor(manifest).find(t => t.id === key) ?? fallbackTemplates[0]
  const source = structuredClone(template.scene)
  const { walls, materials = {}, ...room } = source.shell ?? {}
  const outdoor = !!room.outdoor
  const available = new Set(['native', ...manifest.materials.map(m => m.slug)])
  const pick = (...slugs) => slugs.find(slug => available.has(slug)) ?? 'native'
  const assets = new Set(manifest.assets.map(a => a.slug))
  const items = (source.items ?? []).filter(item => assets.has(item.slug))
  if (items.length < (source.items?.length ?? 0)) {
    console.warn(`Template ${key} uses props that are not in the loaded packs`)
  }
  const lighting = { ...defaults.lighting, ...source.lighting }
  if (!moods[lighting.mood]) lighting.mood = defaults.lighting.mood
  const base = structuredClone(defaults)
  const complete = (list, extra, prefix) => list.map((entry, i) => ({
    id: prefix + (i + 1), ...structuredClone(extra), ...entry,
  }))
  return {
    name: String(source.name || template.id + '_scene').replace(/[^\w-]+/g, '_'),
    shell: {
      ...base.shell, has_ceiling: !outdoor, extended_floor: outdoor, ...room,
      walls: {
        back: !outdoor, left: !outdoor, right: !outdoor, front: !outdoor && room.open_front === false, ...walls,
      },
      materials: Object.fromEntries(Object.keys(slots)
        .map(slot => [slot, pick(materials[slot], base.materials[slot])])),
    },
    lighting,
    camera: { ...base.camera, ...source.camera },
    items: complete(items, base.item, 'item_'),
    lights: complete(source.lights ?? [], base.light, 'light_'),
  }
}

function createView({ $, assets, packs, imageUrl, select, move, lift, spin, message, showRig, poseTools, zoomSpan, stageSet, stageSize, setReady }) {
  const canvas = $('canvas')
  const panel = canvas.closest('[role=tabpanel]')
  const defaultHint = $('hint').textContent
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true })
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2))
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = THREE.PCFShadowMap
  const world = new THREE.Scene()
  const room = new RoomEnvironment()
  const pmrem = new THREE.PMREMGenerator(renderer)
  world.environment = pmrem.fromScene(room, 0.04).texture
  world.environmentIntensity = 0.45
  pmrem.dispose()
  room.dispose()
  const camera = new THREE.PerspectiveCamera(42, 1, 0.01, 2000)
  // The battlemap view: north up, straight down on the room centre, exactly as Blender frames it.
  const overhead = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.01, 2000)
  overhead.up.set(0, 0, -1)
  const orbit = new OrbitControls(camera, canvas)
  orbit.minDistance = 0.15
  orbit.maxDistance = 300
  const key = new THREE.DirectionalLight(0xffffff, 2.2)
  const fill = new THREE.PointLight(0xffffff, 18)
  const sky = new THREE.HemisphereLight(0xdae9ff, 0x947c69, 0.6)
  key.castShadow = true
  key.shadow.mapSize.set(1536, 1536)
  key.shadow.bias = -0.0003
  key.shadow.normalBias = 0.008
  const shell = new THREE.Group()
  const props = new THREE.Group()
  const cursor = new THREE.Mesh(new THREE.RingGeometry(0.115, 0.155, 36),
    new THREE.MeshBasicMaterial({ color: 0xffbd55, side: THREE.DoubleSide }))
  cursor.rotation.x = -Math.PI / 2
  cursor.visible = false
  // Drawn with the see-through objects so a battlemap underneath cannot cover it.
  cursor.material.transparent = true
  cursor.renderOrder = 1
  world.add(cursor)
  const accent = () => getComputedStyle(document.documentElement).getPropertyValue('--gold').trim()
  const outline = new THREE.Box3Helper(new THREE.Box3(), accent())
  outline.material.depthTest = false
  outline.material.transparent = true
  outline.renderOrder = 10
  world.add(shell, props, outline, key, fill, sky)
  const loader = new GLTFLoader()
  const models = new Map()
  const textures = new Map()
  const backdropTextures = new Map()
  const skyboxTextures = new Map()
  const nodes = new Map()
  let pendingFrame, grid, spec, selected, shot = false, drag, gesture = 0, backdropMesh, skyboxMesh
  let ceiling = null, squares = null, glide = null
  const backlotGroup = new THREE.Group()
  backlotGroup.name = 'backlot-set'
  world.add(backlotGroup)
  // The set on show: { url, title, loading, surfaces, lights }. The surfaces are what props can stand on.
  let backlot = null
  const staged = () => spec?.shell.mode === 'backlot'
  const surfaces = () => backlot?.surfaces ?? []
  /** Height of the flat ground used where there is no set under the pointer. */
  const ground = () => {
    const set = stageSet()
    return set ? placeInSet(set.spawn_pos, spec.shell)[2] : 0
  }
  const topdown = () => spec?.camera.mode === 'topdown'
  const activeCamera = () => topdown() && !glide ? overhead : camera
  const restHint = () => topdown()
    ? 'Battlemap view · Drag to move · Shift + drag to raise or lower · Alt + drag or Q / E to turn · Scroll to change the span'
    : defaultHint

  // Cached vertical alpha gradient (opaque 0..80%, softly feathered to 0% at top) so backdrops blend into the 360° skybox.
  const featherCanvas = document.createElement('canvas')
  featherCanvas.width = 4
  featherCanvas.height = 256
  const fctx = featherCanvas.getContext('2d')
  const fgrad = fctx.createLinearGradient(0, 0, 0, 256)
  fgrad.addColorStop(0.0, '#000000')
  fgrad.addColorStop(0.20, '#ffffff')
  fgrad.addColorStop(1.0, '#ffffff')
  fctx.fillStyle = fgrad
  fctx.fillRect(0, 0, 4, 256)
  const featherAlpha = new THREE.CanvasTexture(featherCanvas)
  const poser = createPoseGizmo({
    world, getCamera: activeCamera, canvas, orbit, draw,
    onPick: poseTools.pick, onRotate: poseTools.rotate, onRelease: poseTools.release,
    onPickLimb: poseTools.pickLimb, onSolve: poseTools.solve,
  })
  let posing = false, joint = null, limb = null
  let mapMesh = null, mapUrl = null
  const materials = Object.fromEntries(Object.keys(slots).map(slot => [slot, new THREE.MeshStandardMaterial()]))

  function render() {
    if (panel.hidden) return
    const model = nodes.get(selected)
    const actor = posing && !shot && model?.visible && !model.peg?.parent ? model.actor : null
    poser.update(actor ?? null, joint, model?.userData.item.bone_rotations, limb)
    outline.visible = !!model?.visible && !!model.children.length && !shot && !actor
    if (outline.visible) outline.box.setFromObject(model)
    if (mapMesh) mapMesh.visible = !shot || spec.battlemap?.show_in_render !== false
    const mapGrid = topdown() && !!spec.camera.grid_overlay
    if (squares) squares.visible = mapGrid && !glide
    if (grid) grid.visible = !shot && !mapGrid && $('grid').getAttribute('aria-pressed') === 'true'
    renderer.render(world, activeCamera())
  }
  function draw() {
    // A set keeps its shadows while the camera moves, and only redraws them when something changes.
    renderer.shadowMap.needsUpdate = true
    schedule()
  }
  function schedule() {
    if (pendingFrame || panel.hidden) return
    pendingFrame = requestAnimationFrame(() => {
      pendingFrame = null
      render()
    })
  }
  orbit.addEventListener('change', schedule)
  window.addEventListener('studio-theme', () => {
    for (const node of [outline, grid, squares, cursor]) node?.material.color.set(accent())
    schedule()
  })

  function resize() {
    let { clientWidth: w, clientHeight: h } = canvas.parentElement
    if (!w || !h) return
    if (shot || topdown()) {
      w = Math.min(w, h * shotAspect)
      h = w / shotAspect
    }
    renderer.setSize(Math.floor(w), Math.floor(h))
    camera.aspect = w / h
    // A street is much deeper than a room, so it needs a finer depth range.
    camera.near = staged() ? 0.1 : 0.01
    camera.fov = shot ? THREE.MathUtils.radToDeg(2 * Math.atan(12 / spec.camera.lens_mm)) : 42
    camera.updateProjectionMatrix()
    if (topdown()) aimOverhead()
    // Resizing clears the canvas. Repaint now so opening a sidebar never flashes an empty stage.
    render()
  }
  new ResizeObserver(resize).observe(canvas.parentElement)

  /** Fit the overhead camera, its ceiling and its grid to the scene. */
  function aimOverhead() {
    const { ortho_scale: span, topdown_height: height } = spec.camera
    const halfW = span / 2, halfH = halfW / shotAspect
    Object.assign(overhead, { left: -halfW, right: halfW, top: halfH, bottom: -halfH })
    const { center_x: x = 0, center_y: y = 0 } = spec.camera
    overhead.position.set(x, height, -y)
    overhead.lookAt(x, 0, -y)
    squares?.position.set(x, 0, -y)
    overhead.updateProjectionMatrix()
    overhead.updateMatrixWorld()
    if (squares?.userData.span === span) return
    dropSquares()
    // Foundry counts squares from the top left corner of the picture.
    const lines = []
    for (let x = -halfW; x <= halfW + 1e-6; x += squareSize) lines.push(x, 0.02, -halfH, x, 0.02, halfH)
    for (let z = -halfH; z <= halfH + 1e-6; z += squareSize) lines.push(-halfW, 0.02, z, halfW, 0.02, z)
    const geometry = new THREE.BufferGeometry()
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(lines, 3))
    squares = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({
      color: accent(), transparent: true, opacity: 0.45, depthTest: false, depthWrite: false, fog: false, toneMapped: false,
    }))
    squares.name = 'battlecam-grid'
    squares.renderOrder = 5
    squares.userData.span = span
    squares.position.set(x, 0, -y)
    world.add(squares)
  }
  function dropSquares() {
    if (!squares) return
    squares.geometry.dispose()
    squares.material.dispose()
    squares.removeFromParent()
    squares = null
  }
  // The cutaway roof only has its underside. Seen from above it needs its top as well.
  function syncCeiling() {
    if (!ceiling) return
    ceiling.visible = !topdown() || !spec.camera.hide_ceiling
    ceiling.geometry.groups = ceiling.userData.groups.filter(group => topdown() || group.materialIndex === 3)
  }

  /** End a camera move at once, with the orbit camera back where the user left it. */
  function settle() {
    if (!glide) return
    camera.position.copy(glide.position)
    camera.quaternion.copy(glide.quaternion)
    glide = null
    orbit.enabled = !topdown()
  }
  /** Follow a change of camera mode, swinging between the orbit view and the overhead one. */
  function switchCamera() {
    settle()
    poser.stop()
    endDrag()
    shot = false
    for (const node of nodes.values()) if (node.gizmo) node.gizmo.visible = true
    cursor.visible = false
    $('shot').setAttribute('aria-pressed', false)
    $('hint').textContent = restHint()
    syncCeiling()
    resize()
    const down = topdown()
    if (!down) dropSquares()
    if (panel.hidden || matchMedia('(prefers-reduced-motion: reduce)').matches) return draw()
    const run = glide = { position: camera.position.clone(), quaternion: camera.quaternion.clone() }
    orbit.enabled = false
    // From this height the perspective camera sees the same stretch of floor.
    const above = new THREE.Vector3(0, overhead.top / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)), 0)
    const start = performance.now()
    const step = () => {
      if (glide !== run) return
      const t = THREE.MathUtils.smoothstep((performance.now() - start) / 380, 0, 1)
      const k = down ? t : 1 - t
      camera.position.lerpVectors(run.position, above, k)
      camera.quaternion.slerpQuaternions(run.quaternion, overhead.quaternion, k)
      if (t === 1) settle()
      render()
      if (glide) requestAnimationFrame(step)
    }
    step()
  }

  /** Put the orbit camera at a saved view, gliding there when asked. */
  function look({ pos, target }, smooth = false) {
    settle()
    endDrag()
    resize()
    const start = { position: camera.position.clone(), quaternion: camera.quaternion.clone() }
    orbit.target.copy(toView(target))
    camera.position.copy(toView(pos))
    camera.lookAt(orbit.target)
    if (!smooth || topdown() || panel.hidden || matchMedia('(prefers-reduced-motion: reduce)').matches) {
      orbit.update()
      return draw()
    }
    const run = glide = { position: camera.position.clone(), quaternion: camera.quaternion.clone() }
    orbit.enabled = false
    const began = performance.now()
    const step = () => {
      if (glide !== run) return
      const t = THREE.MathUtils.smoothstep((performance.now() - began) / 650, 0, 1)
      camera.position.lerpVectors(start.position, run.position, t)
      camera.quaternion.slerpQuaternions(start.quaternion, run.quaternion, t)
      if (t === 1) {
        settle()
        orbit.update()
      }
      render()
      if (glide) requestAnimationFrame(step)
    }
    step()
  }

  function frame(asShot = false) {
    settle()
    // Overhead, the view already is the shot.
    shot = asShot && !topdown()
    orbit.enabled = !topdown()
    for (const node of nodes.values()) if (node.gizmo) node.gizmo.visible = !shot
    cursor.visible = false
    $('hint').textContent = shot ? 'Shot preview · Orbit to reframe, then use the current view to save the camera' : restHint()
    $('shot').setAttribute('aria-pressed', shot)
    syncCeiling()
    resize()
    if (shot) {
      camera.position.copy(toView(spec.camera.pos))
      orbit.target.copy(toView(spec.camera.target))
    } else {
      const { width_m: w, depth_m: d, height_m: h } = stageSize()
      // Fit all eight corners against the horizontal and vertical field of view.
      orbit.target.set(0, h * 0.25, 0)
      const direction = new THREE.Vector3(0.27, 0.83, 1).normalize()
      camera.position.copy(orbit.target).add(direction)
      camera.lookAt(orbit.target)
      const inverse = camera.quaternion.clone().invert()
      const slope = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))
      let distance = 0
      for (const x of [-w/2, w/2]) for (const y of [0, h]) for (const z of [-d/2, d/2]) {
        const p = new THREE.Vector3(x, y, z).sub(orbit.target).applyQuaternion(inverse)
        distance = Math.max(distance, p.z + 1.12 * Math.max(Math.abs(p.x) / camera.aspect, Math.abs(p.y)) / slope)
      }
      camera.position.copy(orbit.target).addScaledVector(direction, distance)
    }
    orbit.update()
    draw()
  }

  const flat = () => spec.lighting.cast_mode === 'pegdoll' && spec.lighting.previs_flat_light
  const ambient = new THREE.AmbientLight(0xffffff, 2.6)
  world.add(ambient)

  function updateLight() {
    const light = spec.lighting
    const [side, pool] = moods[light.mood]
    const azimuth = THREE.MathUtils.degToRad(light.key_angle_deg)
    const altitude = THREE.MathUtils.degToRad(light.key_elevation_deg)
    const { width_m: w, depth_m: d, height_m: h } = stageSize()
    key.position.set(Math.cos(azimuth)*Math.cos(altitude), Math.sin(altitude),
      -Math.sin(azimuth)*Math.cos(altitude)).multiplyScalar(Math.max(w,d,h)*1.8)
    key.color.set(light.key_color || side)
    key.intensity = 2.2 * light.key_strength
    key.shadow.radius = 0.5 + 5*light.fill_softness
    fill.color.setHex(pool)
    sky.intensity = 0.08 + 1.15*light.fill_softness
    world.environmentIntensity = 0.12 + 0.73*light.fill_softness
    world.fog = light.haze ? new THREE.FogExp2(key.color.clone().multiplyScalar(0.45), light.haze*0.066) : null
    renderer.toneMappingExposure = 0.86 * 2 ** light.exposure
    for (const node of props.children) {
      if (node.light) node.light.visible = !flat()
      else if (isCast(assets.get(node.userData.item.slug))) displayCast(node, node.userData.item)
    }
    for (const lamp of backlot?.lights ?? []) lamp.visible = !flat() && spec.shell.backlot_use_set_lights
    ambient.visible = flat()
    fill.visible = sky.visible = !flat()
    if (flat()) {
      key.color.setHex(0xffffff)
      key.intensity = .85
      world.environmentIntensity = .15
      renderer.toneMappingExposure = 1
      world.fog = null
    }
    draw()
  }

  // UVs match build_soundstage.write_world_uv in metres, including mirrored faces.
  function box(x, y, z, w, d, h, slot, exteriorFace = -1) {
    const geom = new THREE.BoxGeometry(w, h, d)
    geom.translate(x, z, -y)
    const { position: p, normal: n, uv } = geom.attributes
    for (let i = 0; i < p.count; i++) {
      const u = n.getX(i) ? -n.getX(i) * p.getZ(i) : (n.getZ(i) || 1) * p.getX(i)
      const v = n.getY(i) ? -n.getY(i) * p.getZ(i) : p.getY(i)
      uv.setXY(i, u, v)
    }
    const mats = Array(6).fill(materials[slot])
    if (exteriorFace >= 0) mats[exteriorFace] = materials.wall_exterior
    const mesh = new THREE.Mesh(geom, mats)
    mesh.receiveShadow = true
    shell.add(mesh)
    return mesh
  }

  function finish() {
    const albedo = slug => packs.get(slug)?.urls.maps.albedo
    const active = new Set(Object.values(spec.shell.materials).map(albedo))
    for (const [url, texture] of textures) {
      if (active.has(url)) continue
      texture.dispose()
      textures.delete(url)
    }
    for (const [slot, slug] of Object.entries(spec.shell.materials)) {
      const pack = packs.get(slug)
      const url = albedo(slug)
      const mat = materials[slot]
      if (url && !textures.has(url)) {
        const texture = new THREE.TextureLoader().load(url, draw)
        texture.wrapS = texture.wrapT = THREE.RepeatWrapping
        texture.colorSpace = THREE.SRGBColorSpace
        texture.anisotropy = 4
        textures.set(url, texture)
        if (pack.urls.export_json) fetch(pack.urls.export_json).then(r => r.json()).then(data => {
          texture.repeat.setScalar(1 / data.material.tile_size)
          draw()
        }).catch(() => message('Could not read the tile size for ' + pack.title))
      }
      mat.map = textures.get(url) || null
      mat.color.setHex(url ? 0xffffff : slots[slot][1])
      mat.needsUpdate = true
    }
    draw()
  }

  function buildBackdrop() {
    if (skyboxMesh) {
      skyboxMesh.geometry.dispose()
      skyboxMesh.material.dispose()
      skyboxMesh.removeFromParent()
      skyboxMesh = null
    }
    if (backdropMesh) {
      backdropMesh.geometry.dispose()
      backdropMesh.material.dispose()
      backdropMesh.removeFromParent()
      backdropMesh = null
    }
    const { width_m: w, depth_m: d, height_m: h } = stageSize()
    const skySlug = spec.shell.skybox || 'mood_auto'
    const bdSlug = spec.shell.backdrop || 'none'
    const rotRad = THREE.MathUtils.degToRad(Number(spec.shell.backdrop_rot_deg) || 0)

    // 1. 360° Skybox Dome
    if (skySlug !== 'mood_auto' || bdSlug === 'black_void') {
      const sGeom = new THREE.SphereGeometry(Math.max(220, Math.max(w, d) * 2), 48, 24)
      let sMat
      if (skySlug === 'black_void' || bdSlug === 'black_void') {
        sMat = new THREE.MeshBasicMaterial({ color: 0x050608, side: THREE.BackSide, fog: false, depthWrite: false })
      } else if (skySlug === 'green_screen') {
        sMat = new THREE.MeshBasicMaterial({ color: 0x00b140, side: THREE.BackSide, fog: false, depthWrite: false })
      } else {
        const url = imageUrl('skybox', skySlug)
        if (!skyboxTextures.has(url)) {
          const stex = new THREE.TextureLoader().load(url, draw)
          stex.colorSpace = THREE.SRGBColorSpace
          skyboxTextures.set(url, stex)
        }
        sMat = new THREE.MeshBasicMaterial({ map: skyboxTextures.get(url), side: THREE.BackSide, fog: false, depthWrite: false })
      }
      skyboxMesh = new THREE.Mesh(sGeom, sMat)
      skyboxMesh.rotation.y = rotRad
      skyboxMesh.renderOrder = -2
      world.add(skyboxMesh)
    }

    // 2. Horizon-Locked Curved Backdrop Scrim
    if (bdSlug === 'none' || bdSlug === 'black_void') return
    if (bdSlug === 'green_screen') {
      const r = Math.max(w, d, 22) * 1.5
      const gh = Math.max(h * 3.5, 28)
      const gGeom = new THREE.CylinderGeometry(r, r, gh, 64, 1, true)
      gGeom.translate(0, gh / 2 - 0.5, 0)
      backdropMesh = new THREE.Mesh(gGeom, new THREE.MeshBasicMaterial({ color: 0x00b140, side: THREE.BackSide, fog: false }))
      world.add(backdropMesh)
      return
    }

    const radius = Math.max(w, d, 26) * 1.65
    const scale = Number(spec.shell.backdrop_scale) || 1.0
    const arcRad = THREE.MathUtils.degToRad(Math.min(300, 140 * scale))
    const aspect = 1664 / 768
    const height = (radius * arcRad) / aspect
    const yHorizon = 0.6 + (Number(spec.shell.backdrop_height_m) || 0)
    const y0 = yHorizon - 0.45 * height
    // Center arc on -Z (Blender +Y) with Three.js thetaStart = PI - arcRad/2
    const geom = new THREE.CylinderGeometry(radius, radius, height, 64, 1, true, Math.PI - arcRad / 2, arcRad)
    // Flip horizontal UV for BackSide inward viewing so left=West, right=East matches Cycles
    const uv = geom.attributes.uv
    for (let i = 0; i < uv.count; i++) uv.setX(i, 1 - uv.getX(i))
    geom.translate(0, y0 + height / 2, 0)
    const url = imageUrl('backdrop', bdSlug)
    if (!backdropTextures.has(url)) {
      const tex = new THREE.TextureLoader().load(url, draw)
      tex.colorSpace = THREE.SRGBColorSpace
      backdropTextures.set(url, tex)
    }
    const mat = new THREE.MeshBasicMaterial({
      map: backdropTextures.get(url),
      alphaMap: featherAlpha,
      transparent: true,
      side: THREE.BackSide,
      fog: false,
      depthWrite: false,
    })
    backdropMesh = new THREE.Mesh(geom, mat)
    backdropMesh.rotation.y = rotRad
    backdropMesh.renderOrder = -1
    world.add(backdropMesh)
  }

  // The map lies 5 mm above the floor. The depth offset keeps the two apart from far away.
  function buildBattlemap() {
    const map = spec.battlemap
    if (mapMesh && mapUrl !== map?.url) {
      mapMesh.material.map?.dispose()
      mapMesh.material.dispose()
      mapMesh.geometry.dispose()
      mapMesh.removeFromParent()
      mapMesh = mapUrl = null
    }
    if (!map) return draw()
    if (!mapMesh) {
      mapUrl = map.url
      const texture = new THREE.TextureLoader().load(map.url, draw, undefined,
        () => message('Could not load the battlemap picture'))
      texture.colorSpace = THREE.SRGBColorSpace
      texture.anisotropy = 8
      mapMesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshStandardMaterial({
        map: texture, roughness: 0.9, transparent: true, depthWrite: false,
        polygonOffset: true, polygonOffsetFactor: 0, polygonOffsetUnits: -2,
      }))
      mapMesh.name = 'battlemap-floor'
      mapMesh.rotation.x = -Math.PI / 2
      mapMesh.receiveShadow = true
      // After the backdrop, before the grid and any glass.
      mapMesh.renderOrder = -0.5
      world.add(mapMesh)
    }
    mapMesh.scale.set(map.width_m, map.depth_m, 1)
    mapMesh.position.set(map.offset_x, 0.005, -map.offset_y)
    mapMesh.material.opacity = map.opacity
    draw()
  }

  // ---- Backlot Set ----
  function disposeSet(root) {
    const spent = new Set()
    root.traverse(node => {
      if (node.geometry) spent.add(node.geometry)
      if (node.skeleton) spent.add(node.skeleton)
      if (node.isLight || node.isInstancedMesh) spent.add(node)
      for (const material of [node.material ?? []].flat()) {
        spent.add(material)
        for (const value of Object.values(material)) if (value?.isTexture) spent.add(value)
      }
    })
    for (const thing of spent) {
      thing.dispose()
      // Decoded pictures stay in memory until they are closed.
      if (thing.isTexture) thing.source.data?.close?.()
    }
    root.removeFromParent()
  }
  function dropBacklot() {
    backlot = null
    for (const child of [...backlotGroup.children]) disposeSet(child)
  }
  /** Show the scene's set, or clear it away. Loading the same set twice is free. */
  function syncBacklot() {
    const set = stageSet()
    if (backlot && backlot.url !== set?.preview_url) dropBacklot()
    if (set) {
      const { backlot_scale: scale, backlot_rot_deg: degrees } = spec.shell
      backlotGroup.scale.setScalar(scale)
      backlotGroup.rotation.y = THREE.MathUtils.degToRad(degrees)
      backlotGroup.updateMatrixWorld(true)
      if (!backlot) loadBacklot(set)
      for (const light of backlot.lights) light.visible = !flat() && spec.shell.backlot_use_set_lights
    }
    progress()
  }
  async function loadBacklot(set) {
    const run = backlot = { url: set.preview_url, title: set.title, loading: true, surfaces: [], lights: [] }
    try {
      const { scene } = await backlotLoader(run.url).loadAsync(run.url)
      // Another set was picked, or the room came back, while this one was loading.
      if (backlot !== run) return disposeSet(scene)
      const lights = []
      scene.traverse(node => {
        if (node.isLight) lights.push(node)
        if (!node.isMesh) return
        node.castShadow = ![node.material].flat().some(material => material.transparent)
        node.receiveShadow = true
        run.surfaces.push(node)
      })
      // glTF stores candela. Bring lamps to the same preview brightness as practical lights.
      for (const light of lights) if (!light.isDirectionalLight) light.intensity *= 0.1 * 4 * Math.PI / 683
      // Every extra light costs time on every pixel, so the preview keeps the brightest few.
      lights.sort((a, b) => b.intensity - a.intensity)
      for (const light of lights.slice(8)) light.visible = false
      run.lights = lights.slice(0, 8)
      backlotGroup.add(scene)
    } catch (error) {
      if (backlot !== run) return
      console.warn('Could not preview the set ' + set.slug, error)
      message('Could not load the 3D preview of ' + set.title)
      run.failed = true
    }
    run.loading = false
    syncBacklot()
    draw()
    setReady()
  }

  function buildShell() {
    for (const child of shell.children) child.geometry.dispose()
    grid?.material.dispose()
    shell.clear()
    ceiling = null
    const { has_ceiling, extended_floor, walls } = spec.shell
    const { width_m: w, depth_m: d, height_m: h } = stageSize()
    const base = ground()
    syncBacklot()
    if (staged()) clearDrop()
    renderer.shadowMap.autoUpdate = !staged()
    orbit.maxDistance = Math.max(300, 3 * Math.max(w, d))
    if (!staged()) {
      const fw = extended_floor ? Math.max(w, 60) : w
      const fd = extended_floor ? Math.max(d, 60) : d
      box(0, 0, -0.06, fw, fd, 0.12, 'floor_main')
      if (has_ceiling) {
        // The cutaway roof is visible from below, just as in the Blender shot.
        ceiling = box(0, 0, h + 0.06, w, d, 0.12, 'ceiling_main')
        ceiling.name = 'room-ceiling'
        ceiling.userData.groups = ceiling.geometry.groups
        syncCeiling()
      }
      const wallDefs = [[-1, 0, 1, 'left'], [1, 0, 0, 'right'], [0, 1, 5, 'back'], [0, -1, 4, 'front']]
      for (const [x, y, face, key] of wallDefs) {
        if (!walls?.[key]) continue
        box(x * (w/2 + 0.06), y * (d/2 + 0.06), h/2, x ? 0.12 : w + 0.24, x ? d : 0.12, h, 'wall_interior', face)
        for (const [z, height] of [[0.07, 0.14], [h - 0.0425, 0.085]]) {
          box(x * (w/2 - 0.016), y * (d/2 - 0.016), z, x ? 0.032 : w - 0.064, x ? d : 0.032, height, 'trim_wood')
        }
      }
    }
    buildBackdrop()
    const lines = []
    for (let i = -Math.floor(w/2); i <= w/2; i++) lines.push(i, base + 0.005, -d/2, i, base + 0.005, d/2)
    for (let i = -Math.floor(d/2); i <= d/2; i++) lines.push(-w/2, base + 0.005, i, w/2, base + 0.005, i)
    const geometry = new THREE.BufferGeometry()
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(lines, 3))
    grid = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({
      color: accent(), transparent: true, opacity: 0.38, depthWrite: false,
    }))
    shell.add(grid)
    const radius = Math.max(w, d, h)
    Object.assign(key.shadow.camera, { left: -radius, right: radius, top: radius, bottom: -radius, far: radius * 4 })
    key.shadow.camera.updateProjectionMatrix()
    // Across a whole street one shadow pixel covers several centimetres of wall.
    key.shadow.normalBias = staged() ? Math.max(0.008, 1.5 * radius / key.shadow.mapSize.x) : 0.008
    fill.position.set(w * 0.13, h * 0.72, -d * 0.12)
    updateLight()
    finish()
  }

  function progress() {
    const count = props.children.filter(n => !n.children.length).length
    $('progress').textContent = backlot?.loading ? 'Loading set · ' + backlot.title : 'Loading props · ' + count
    $('progress').hidden = !count && !backlot?.loading
  }

  function makeLamp(root, item) {
    // The offline preview approximates an area emitter with a broad cone.
    // Blender renders the full area with the specified diameter.
    const light = root.light = item.kind === 'point' ? new THREE.PointLight() : new THREE.SpotLight()
    root.add(light)
    if (light.target) root.add(light.target)
    const gizmo = root.gizmo = new THREE.Group()
    root.add(gizmo)
    gizmo.visible = !shot
    const bulb = new THREE.MeshBasicMaterial({ toneMapped: false })
    const glow = new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.24,
      depthWrite: false, blending: THREE.AdditiveBlending, toneMapped: false })
    gizmo.add(new THREE.Mesh(new THREE.SphereGeometry(0.09), bulb),
      new THREE.Mesh(new THREE.SphereGeometry(0.155), glow))
    if (item.kind === 'spot') {
      const cone = new THREE.ConeGeometry(1, 1, 18, 1, true).translate(0, -0.5, 0)
      gizmo.add(new THREE.Mesh(cone, new THREE.MeshBasicMaterial({
        transparent: true, opacity: 0.42, wireframe: true, toneMapped: false,
      })))
    }
  }

  function displayCast(root, item) {
    root.visible = !spec.lighting.hide_actors
    if (spec.lighting.cast_mode === 'pegdoll') {
      root.real?.removeFromParent()
      const seated = item.pose.startsWith('sitting')
      const height = assets.get(item.slug)?.dimensions_m?.[2]
      const shape = [height, seated, seated && item.scale].join('/')
      if (root.shape !== shape) {
        if (root.peg) disposeModel(root.peg.removeFromParent())
        root.peg = makePeg(Number.isFinite(height) && height > 0 ? height : 1.75, seated, item.scale)
        root.shape = shape
      }
      if (!root.peg.parent) root.add(root.peg)
      root.peg.updatePeg(item, pegColor(spec, item, assets))
    } else {
      root.peg?.removeFromParent()
      if (root.real && !root.real.parent) root.add(root.real)
      root.applyPose?.(item)
      paint(root, item)
    }
  }

  function transform(item) {
    const root = nodes.get(item.id)
    root.position.copy(toView(item.pos))
    if (root.light) {
      const light = root.light
      light.visible = !flat()
      light.color.set(item.color)
      light.intensity = item.watts * 0.1
      if (light.target) {
        light.target.position.copy(toView(item.target)).sub(root.position)
        if (light.target.position.lengthSq() === 0) light.target.position.set(0, -1, 0)
        light.angle = item.kind === 'spot' ? THREE.MathUtils.degToRad(item.spot_angle_deg/2) : 1.48
        light.penumbra = item.kind === 'spot' ? 0.45 : 1
      }
      for (const child of root.gizmo.children) child.material.color.set(item.color)
      const cone = root.gizmo.children[2]
      if (cone) {
        cone.quaternion.setFromUnitVectors(new THREE.Vector3(0, -1, 0), light.target.position.clone().normalize())
        const width = Math.min(0.45, 0.38*Math.tan(light.angle))
        cone.scale.set(width, 0.38, width)
      }
    } else {
      root.rotation.y = THREE.MathUtils.degToRad(item.rot_z_deg)
      root.scale.setScalar(item.scale)
      if (isCast(assets.get(item.slug))) displayCast(root, item)
      else paint(root, item)
    }
    draw()
  }

  // Each placed copy gets its own tinted materials. The cached GLB keeps its originals.
  function paint(root, item) {
    const key = (item.tint || '') + '/' + (item.tint_strength ?? '') + '/' + root.children.length
    if (root.painted === key) return
    root.painted = key
    root.tinter.set(item.tint, item.tint_strength)
    root.tinter.apply(root)
  }

  function disposeModel(model) {
    model.traverse(child => {
      if (!child.isMesh) return
      child.geometry.dispose()
      for (const m of [child.material].flat()) {
        for (const texture of Object.values(m)) if (texture?.isTexture) texture.dispose()
        m.dispose()
      }
    })
  }

  const modelUrl = slug => assets.get(slug)?.urls.glb || 'missing:' + slug
  async function add(item) {
    const root = new THREE.Group()
    root.userData.item = item
    nodes.set(item.id, root)
    props.add(root)
    if (item.kind) {
      makeLamp(root, item)
      transform(item)
      return
    }
    root.tinter = createTinter()
    const cast = isCast(assets.get(item.slug))
    root.visible = !cast || !spec.lighting.hide_actors
    transform(item)
    progress()
    const slug = item.slug
    const url = root.userData.url = modelUrl(slug)
    if (!models.has(url)) {
      const loading = assets.has(slug) ? loader.loadAsync(url) : Promise.reject(new Error('Not in the loaded packs'))
      const promise = loading.then(({ scene }) => {
        if (!cast) scene.position.y -= new THREE.Box3().setFromObject(scene, true).min.y
        scene.traverse(child => {
          if (child.isMesh) child.castShadow = child.receiveShadow = true
        })
        return scene
      })
      models.set(url, promise)
    }
    try {
      const model = await models.get(url)
      if (root.parent && cast) {
        const actor = cloneActor(model)
        root.real = actor.model
        root.applyPose = actor.applyPose
        root.actor = actor.model
        root.rig = actor.rig
        if (selected === item.id) showRig(root.rig)
        // Undo can replace the item while its model is loading.
        transform(root.userData.item)
      } else if (root.parent) {
        // An imported prop may carry a skeleton, and a plain clone would keep following the original.
        root.add(model.getObjectByProperty('isSkinnedMesh', true) ? cloneActor(model).model : model.clone())
        paint(root, root.userData.item)
      }
    } catch (error) {
      if (root.parent) {
        console.warn('Could not preview ' + slug, error)
        root.clear()
        delete root.applyPose
        delete root.actor
        message('GLB preview unavailable for ' + slug)
        const [w, d, h] = assets.get(slug)?.dimensions_m || [1, 1, 1]
        const proxy = new THREE.Mesh(new THREE.BoxGeometry(w, h, d),
          new THREE.MeshBasicMaterial({ color: 0xf3a572, wireframe: true }))
        proxy.position.y = h / 2
        root.add(proxy)
        if (cast) {
          root.real = proxy
          displayCast(root, root.userData.item)
        }
      }
    }
    progress()
    draw()
  }

  function remove(item) {
    const root = nodes.get(item.id)
    root.removeFromParent()
    nodes.delete(item.id)
    if (root.peg) disposeModel(root.peg)
    const model = root.real ?? root
    model.traverse(n => n.skeleton?.dispose())
    root.tinter?.dispose()
    if (root.light) {
      root.light.dispose()
      disposeModel(root.gizmo)
    } else if (!props.children.some(n => n.userData.url === root.userData.url)) {
      models.get(root.userData.url).then(disposeModel, () => {})
      models.delete(root.userData.url)
    }
    progress()
    draw()
  }

  const ray = new THREE.Raycaster()
  const floor = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0)
  let floorPress
  function point(event) {
    const rect = canvas.getBoundingClientRect()
    ray.setFromCamera(new THREE.Vector2(
      2 * (event.clientX - rect.left) / rect.width - 1,
      1 - 2 * (event.clientY - rect.top) / rect.height,
    ), activeCamera())
    return ray.ray.intersectPlane(floor, new THREE.Vector3())
  }
  const down = new THREE.Raycaster()
  /** The first surface of the set straight below a point. */
  function below(origin) {
    down.set(origin, new THREE.Vector3(0, -1, 0))
    return down.intersectObjects(surfaces(), false)[0]?.point ?? null
  }
  /** Where something dropped under the pointer comes to rest: on the set, or on flat ground beside it. */
  function land(event) {
    floor.constant = -ground()
    const flat = point(event)
    if (!staged()) return flat
    const hit = ray.intersectObjects(surfaces(), false)[0]
    if (!hit) {
      // Close to the horizon the flat ground is very far away.
      const { width_m: w, depth_m: d } = stageSize()
      flat?.set(THREE.MathUtils.clamp(flat.x, -w/2, w/2), flat.y, THREE.MathUtils.clamp(flat.z, -d/2, d/2))
      return flat
    }
    const matrix = hit.object.matrixWorld.clone()
    if (hit.object.isInstancedMesh) {
      const copy = new THREE.Matrix4()
      hit.object.getMatrixAt(hit.instanceId, copy)
      matrix.multiply(copy)
    }
    const normal = hit.face.normal.clone().applyNormalMatrix(new THREE.Matrix3().getNormalMatrix(matrix))
    if (normal.dot(ray.ray.direction) > 0) normal.negate()
    if (normal.y >= 0.5) return hit.point
    // A wall or an underside cannot hold anything, so step off it and stand at its foot.
    const foot = hit.point.clone().addScaledVector(normal, 0.05)
    return below(foot) ?? foot.setY(ground())
  }
  function clearDrop() {
    if (!cursor.visible) return
    cursor.visible = false
    $('hint').textContent = shot ? $('hint').textContent : restHint()
  }
  // Take ownership before OrbitControls only when the pointer hits a prop.
  canvas.addEventListener('pointerdown', e => {
    floorPress = null
    // Commit a half-typed value before the selection moves, and free the keyboard shortcuts.
    if (isFormField(document.activeElement)) document.activeElement.blur()
    if (e.button || !e.isPrimary || drag || shot || glide) return
    if (posing && poser.press(e)) {
      e.stopImmediatePropagation()
      return
    }
    floor.constant = 0
    point(e)
    const touch = ray.intersectObjects(props.children.filter(node => node.visible), true)[0]
    // Something behind a building is out of reach.
    const wall = touch && ray.intersectObjects(surfaces(), false)[0]
    let root = wall && wall.distance < touch.distance - 0.05 ? null : touch?.object
    if (!root) {
      floorPress = e
      return
    }
    while (root.parent !== props) root = root.parent
    const item = root.userData.item
    // While posing, a press on the actor itself orbits the view and leaves the actor in place.
    if (posing && item.id === selected) return
    select(item)
    // Lights slide at their own height. In a set, everything else follows the surface under the pointer.
    const follow = staged() && !item.kind
    floor.constant = item.kind ? -item.pos[2] : -ground()
    const hit = point(e)
    if (!hit && !follow) return
    e.stopImmediatePropagation()
    canvas.setPointerCapture(e.pointerId)
    // Shift raises or lowers, Alt turns, a plain drag slides along the floor.
    const mode = e.shiftKey ? 'lift' : e.altKey && !item.kind ? 'spin' : 'move'
    const across = topdown() ? overhead.top - overhead.bottom
      : 2 * camera.position.distanceTo(root.position) * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))
    // Aim at the foot of the prop, however high up it was grabbed.
    const rect = canvas.getBoundingClientRect()
    const foot = root.position.clone().project(activeCamera())
    const inView = Math.abs(foot.z) < 1
    drag = {
      item, mode, follow, pointer: e.pointerId, offset: hit && root.position.clone().sub(hit),
      aimX: inView ? rect.left + (foot.x + 1) / 2 * rect.width - e.clientX : 0,
      aimY: inView ? rect.top + (1 - foot.y) / 2 * rect.height - e.clientY : 0,
      key: mode + ++gesture,
      x: e.clientX, y: e.clientY, height: item.pos[2], turn: item.rot_z_deg,
      metres: across / canvas.clientHeight,
    }
    canvas.dataset.drag = mode
    orbit.enabled = false
  }, true)
  canvas.addEventListener('pointerup', e => {
    if (e.pointerId !== floorPress?.pointerId || Math.hypot(e.clientX - floorPress.clientX, e.clientY - floorPress.clientY) > 4) return
    const hit = land(e)
    const { width_m, depth_m } = spec.shell
    cursor.visible = !!hit && (staged() || Math.abs(hit.x) <= width_m/2 && Math.abs(hit.z) <= depth_m/2)
    if (cursor.visible) cursor.position.set(hit.x, hit.y + 0.012, hit.z)
    $('hint').textContent = cursor.visible ? 'Drop point set · Choose a prop, actor or light' : restHint()
    select(null)
  })
  canvas.addEventListener('pointermove', e => {
    if (drag?.pointer !== e.pointerId) return
    if (drag.mode === 'lift') {
      return lift(drag.item, drag.height + (drag.y - e.clientY) * drag.metres, drag.key)
    }
    if (drag.mode === 'spin') return spin(drag.item, Math.round(drag.turn + (e.clientX - drag.x) * 0.5), drag.key)
    if (drag.follow) {
      // A click with a shaky hand must not pull a prop off the shelf it was raised to.
      if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) <= 4) return
      drag.moved = true
      const spot = land({ clientX: e.clientX + drag.aimX, clientY: e.clientY + drag.aimY })
      if (spot) move(drag.item, ...toScene(spot).map(n => THREE.MathUtils.clamp(n, -reach, reach)), drag.key)
      return
    }
    const hit = point(e)
    if (!hit) return
    hit.add(drag.offset)
    const { width_m, depth_m } = stageSize()
    move(drag.item, round(THREE.MathUtils.clamp(hit.x, -width_m/2, width_m/2)),
      round(THREE.MathUtils.clamp(-hit.z, -depth_m/2, depth_m/2)), drag.item.pos[2], drag.key)
  })
  function endDrag() {
    drag = null
    delete canvas.dataset.drag
    orbit.enabled = !topdown() && !glide
  }
  function release(e) {
    if (e.pointerId === drag?.pointer) endDrag()
  }
  for (const event of ['pointerup', 'pointercancel', 'lostpointercapture']) canvas.addEventListener(event, release)
  canvas.addEventListener('wheel', e => {
    if (!topdown()) return
    e.preventDefault()
    if (e.deltaY && !drag && !glide && !poser.dragging) zoomSpan(Math.sign(e.deltaY))
  }, { passive: false })

  return {
    reset(scene) {
      for (const node of [...props.children]) remove(node.userData.item)
      settle()
      spec = scene
      if (!topdown()) dropSquares()
      buildShell()
      buildBattlemap()
      frame()
      if (stageSet()) look(scene.camera)
      scene.items.forEach(add)
      scene.lights.forEach(add)
    },
    // Move to another version of the same scene without reloading unchanged models.
    sync(next) {
      endDrag()
      poser.stop()
      const { shell: oldShell, camera: oldCamera } = spec
      const oldSet = backlot?.url
      spec = next
      const wanted = new Map([...next.items, ...next.lights].map(item => [item.id, item]))
      for (const node of [...props.children]) {
        const old = node.userData.item
        const item = wanted.get(old.id)
        if (!item || item.slug !== old.slug || item.kind !== old.kind) remove(old)
      }
      for (const item of wanted.values()) {
        const root = nodes.get(item.id)
        if (!root) { add(item); continue }
        root.userData.item = item
        transform(item)
      }
      if (JSON.stringify(oldShell) === JSON.stringify(next.shell)) updateLight()
      else buildShell()
      buildBattlemap()
      const world = stageSet()?.preview_url
      const resized = (oldShell.mode === 'backlot') !== staged() || ['width_m', 'depth_m', 'height_m'].some(key => oldShell[key] !== next.shell[key])
      if ((oldCamera.mode === 'topdown') !== topdown()) switchCamera()
      else if (topdown()) {
        syncCeiling()
        resize()
      }
      if (world && world !== oldSet) {
        frame()
        look(next.camera)
      } else if (shot ? JSON.stringify(oldCamera) !== JSON.stringify(next.camera) : resized) frame(shot)
    },
    // A rescan can move a model or texture to another pack.
    refreshCatalog() {
      // Try a set that would not load once more.
      if (backlot?.failed) dropBacklot()
      for (const node of [...props.children]) {
        const { item, url } = node.userData
        if (item.kind || url === modelUrl(item.slug)) continue
        remove(item)
        add(item)
      }
      buildShell()
    },
    add, remove, transform, frame, look, buildShell, buildBattlemap, updateLight, finish, draw, resize,
    render,
    dropPoint() {
      if (!cursor.visible) {
        const set = stageSet()
        return set ? placeInSet(set.spawn_pos, spec.shell) : [0, 0, 0]
      }
      cursor.visible = false
      $('hint').textContent = restHint()
      return [round(cursor.position.x), round(-cursor.position.z), round(cursor.position.y - 0.012)]
    },
    /** Height of the surface under an object. A small step up still counts, so a sunken prop can climb back out. */
    floorUnder(item) {
      if (!staged()) return 0
      const from = toView(item.pos)
      from.y += 0.3
      return round(below(from)?.y ?? ground())
    },
    highlight(item) {
      selected = item?.id
      if (isCast(assets.get(item?.slug))) showRig(nodes.get(selected)?.rig)
      draw()
    },
    /** Show the joint handles on the selected actor, with rings on one joint, or its limb targets when given a limb. */
    pose(active, name, grabbed = null) {
      if (!active) {
        poser.stop()
        poser.rest()
      } else if (shot && !posing) frame()
      posing = active
      joint = name
      limb = grabbed
      draw()
    },
    switchCamera,
    /** Apply new top-down settings without moving between modes. */
    refreshBattlecam() {
      syncCeiling()
      resize()
    },
    capture() {
      spec.camera.pos = toScene(camera.position)
      spec.camera.target = toScene(orbit.target)
      frame(true)
    },
  }
}

export function initComposer({
  $: find, card, thumbnail, getCollections, message, manifest, capabilities, showImage, browseMaterials,
  sendToPipeline,
}) {
  const $ = id => find('composer-' + id)
  const panel = $('canvas').closest('[role=tabpanel]')
  const assets = new Map()
  const packs = new Map()
  const history = createHistory()
  let scene, selected, view, template
  let availableBackdrops = [], availableSkyboxes = []
  let sets = [], setsState = 'loading'
  // The Backlot panel is open, but there is no set to stage the scene in yet. The scene stays a modular room.
  let browsing = false
  const onBacklot = () => scene?.shell.mode === 'backlot'
  /** The Backlot Set in use, or null in a modular room or when its pack is not loaded. */
  const stageSet = () => onBacklot() ? sets.find(set => set.slug === scene.shell.backlot_set) ?? null : null
  /** Width, depth and height of whatever the scene is staged in. */
  function stageSize() {
    const set = stageSet()
    return set ? setSpace(set, scene.shell) : scene.shell
  }
  function indexCatalog() {
    assets.clear()
    packs.clear()
    for (const asset of manifest.assets) assets.set(asset.slug, asset)
    for (const pack of manifest.materials) packs.set(pack.slug, pack)
    availableBackdrops = manifest.backdrops
    availableSkyboxes = manifest.skyboxes
  }
  indexCatalog()
  const assetTitle = slug => assets.get(slug)?.title || titleCase(slug) + ' (missing)'
  function imageUrl(kind, slug) {
    const known = (kind === 'skybox' ? availableSkyboxes : availableBackdrops).find(image => image.slug === slug)
    return known?.url || `../assets/${kind === 'skybox' ? 'skyboxes' : 'backdrops'}/${encodeURIComponent(slug)}.png`
  }
  const poseTools = {
    pick: name => pickJoint(name),
    rotate: (name, degrees, gesture) => rotateJoint(name, degrees, gesture),
    release: () => history.endGesture(),
    pickLimb: name => pickLimb(name),
    solve: (name, solved, gesture) => solveLimb(name, solved, gesture),
  }
  try {
    view = createView({
      $, assets, packs, imageUrl, select, move, lift, spin, message, showRig, poseTools, zoomSpan,
      stageSet, stageSize, setReady: () => syncTransform(),
    })
  } catch (error) {
    console.warn('Composer WebGL unavailable', error)
    $('progress').hidden = false
    $('progress').textContent = 'WebGL 2 unavailable · Edit with the controls below'
    for (const id of ['frame', 'shot', 'use-camera', 'grid']) $(id).disabled = true
  }

  let timer, draftKey, draftProject, baseline, previewTimer, activeShot = -1
  const projectKey = () => 'veil_draft:' + (find('project-pill').dataset.project || 'default')
  function persist() {
    if (!draftKey || !history.dirty) return
    try {
      localStorage.setItem(draftKey, JSON.stringify({ baseline, template, scene }))
      localStorage.setItem(draftProject, draftKey)
    } catch { $('dirty').textContent = 'Unsaved · draft storage unavailable' }
  }
  function clearDraft() {
    clearTimeout(timer)
    try {
      localStorage.removeItem(draftKey)
      if (localStorage.getItem(draftProject) === draftKey) localStorage.removeItem(draftProject)
    } catch {}
    $('restored').hidden = true
  }
  window.addEventListener('beforeunload', event => {
    if (!history.dirty) return
    persist()
    event.preventDefault()
    event.returnValue = true
  })
  $('discard').addEventListener('click', () => {
    clearDraft()
    open(structuredClone(baseline), template)
  })
  function syncHistory() {
    clearTimeout(timer)
    if (history.dirty) timer = setTimeout(persist, 350)
    else clearDraft()
    drawShots()
    density()

    $('dirty').textContent = history.dirty ? 'Unsaved changes' : ''
    $('title').textContent = (scene.name || 'Untitled').replaceAll('_', ' ')
    $('undo').disabled = !history.canUndo
    $('redo').disabled = !history.canRedo
  }
  // Record a change. Calls that share a gesture key become one undo step.
  function mark(gesture) {
    history.record(scene, gesture)
    syncHistory()
  }

  function travel(step) {
    stopSequence()
    activeShot = -1
    const before = new Set(placed().map(item => item.id))
    const state = history[step]()
    if (!state) return
    const keep = selected?.id
    scene = state
    syncSettings()
    view?.sync(scene)
    // Point at whatever came back, otherwise stay on the same object.
    listItems(placed().find(item => !before.has(item.id)) ?? placed().find(item => item.id === keep) ?? null)
    syncHistory()
  }
  $('undo').onclick = () => travel('undo')
  $('redo').onclick = () => travel('redo')

  function syncTransform() {
    for (const [id, n] of Object.entries({
      x: selected?.pos[0], y: selected?.pos[1], z: selected?.pos[2],
      scale: selected?.scale, rot: selected?.rot_z_deg,
    })) $(id).value = n ?? ''
    if (selected?.kind) {
      $('light-color').value = selected.color
      $('watts').value = selected.watts
      $('spot-angle').value = selected.spot_angle_deg
      $('radius').value = selected.radius
    }
    const rest = selected ? view?.floorUnder(selected) ?? 0 : 0
    $('floor').disabled = !selected || selected.pos[2] === rest
    $('adjust').querySelector('[data-raise^="-"]').disabled = !(selected?.pos[2] > rest)
    $('size-reset').disabled = !selected || selected.scale === 1
    tintControl.sync(selected?.tint, selected?.tint_strength)
    // Only plain hex reaches CSS. The background shorthand would also accept url(...).
    const dot = $('tint-dot')
    const hasTint = isTint(selected?.tint)
    dot.classList.toggle('has-tint', hasTint)
    dot.style.backgroundColor = hasTint ? selected.tint : ''
    if (!$('actor').hidden) {
      $('pose').value = poseChoice()
      for (const id of ['yaw', 'pitch']) {
        const value = selected['head_' + id + '_deg']
        $(id).value = value
        $(id + '-value').value = value + '°'
      }
    }
    syncPosePanel()
  }

  const tintControl = createTintControl($('tint-control'), (tint, strength, gesture) => {
    if (!selected || selected.kind) return
    if (tint) Object.assign(selected, { tint, tint_strength: strength })
    else {
      delete selected.tint
      delete selected.tint_strength
    }
    changeProp(gesture)
  })

  // ---- Joint posing ----
  let posing = false, joint = 'Head', poseMode = 'fk', limb = 'left_hand', rig, customPoses = []
  const customGroup = el('optgroup')
  customGroup.label = 'Custom Poses'
  for (const [key, label] of Object.entries(poses)) $('pose').add(new Option(label, key))
  const basePose = name => Object.hasOwn(poses, name) ? name : 'standing_idle'
  // Compare by value. The server may store keys in another order.
  const poseKey = (pose, rotations, grips) => {
    const { left, right } = cleanGrips(grips)
    return JSON.stringify([pose, cleanRotations(rotations), left, right])
  }
  /** The saved pose the selected actor is in right now, if any. */
  function currentCustom() {
    if (!selected || selected.kind) return null
    const key = poseKey(selected.pose, selected.bone_rotations, selected.hand_grips)
    const matches = customPoses.filter(pose => poseKey(pose.base_pose, pose.bone_rotations, pose.hand_grips) === key)
    return matches.find(pose => pose.id === selectedCustom) ?? matches[0] ?? null
  }
  let selectedCustom = null
  // Exactly a built-in pose reads as that pose, unless a saved one was picked by name.
  function poseChoice() {
    const custom = currentCustom()
    return custom && (custom.id === selectedCustom || selected.bone_rotations || selected.hand_grips)
      ? 'custom:' + custom.id : selected.pose
  }
  $('pose').onchange = () => {
    const { value } = $('pose')
    const custom = customPoses.find(pose => 'custom:' + pose.id === value)
    if (custom) {
      selectedCustom = custom.id
      selected.pose = custom.base_pose
      setItemPose(selected, custom.bone_rotations, custom.hand_grips)
    } else {
      // Joint tweaks carry over to another built-in pose, but a saved pose is left as a whole.
      if (currentCustom()) setItemPose(selected)
      selectedCustom = null
      selected.pose = value
    }
    changeProp()
  }
  async function refreshPoses(list) {
    try {
      const rows = list ?? (await api('poses')).custom_poses
      customPoses = (Array.isArray(rows) ? rows : []).filter(row => isRecord(row) && typeof row.id === 'string' && row.id)
        .map(row => ({
          id: row.id, title: String(row.title || row.id), base_pose: basePose(row.base_pose),
          bone_rotations: cleanRotations(row.bone_rotations), hand_grips: cleanGrips(row.hand_grips),
        }))
    } catch {
      return // Offline or an older server: the built-in poses still work.
    }
    customGroup.replaceChildren(...customPoses.map(pose => new Option(pose.title, 'custom:' + pose.id)))
    if (customPoses.length) $('pose').append(customGroup)
    else customGroup.remove()
    limitPoses()
    syncTransform()
  }
  function setPosing(active) {
    posing = active && isCast(assets.get(selected?.slug))
    showPosing()
  }
  function showPosing() {
    if (poseMode === 'ik' && rig && !rig.limbs?.length) poseMode = 'fk'
    view?.pose(posing, joint, poseMode === 'ik' ? limb : null)
    syncPosePanel()
  }
  function pickJoint(name) {
    joint = name
    showPosing()
  }
  function pickLimb(name) {
    limb = name
    showPosing()
  }
  // Solved limbs are ordinary joint degrees, so grips, saved poses and Blender need nothing new.
  function solveLimb(name, solved, gesture) {
    limb = name
    setItemPose(selected, { ...selected.bone_rotations, ...solved }, selected.hand_grips)
    changeProp(gesture)
  }
  function resetLimbs(...limbs) {
    setItemPose(selected, withoutLimbs(selected.bone_rotations, ...limbs), selected.hand_grips)
    changeProp()
  }
  function rotateJoint(name, degrees, gesture) {
    setItemPose(selected, { ...selected.bone_rotations, [name]: degrees }, selected.hand_grips)
    changeProp(gesture)
  }
  const posePanel = createPosePanel({
    onToggle: () => setPosing(!posing),
    onPick: pickJoint,
    onMode(mode) {
      poseMode = mode
      setPosing(true)
    },
    onPickLimb: pickLimb,
    onResetLimb: () => resetLimbs([limb]),
    onResetLimbs: () => resetLimbs(),
    onRotate: degrees => rotateJoint(joint, degrees),
    onReset: () => rotateJoint(joint, null),
    onResetAll() {
      setItemPose(selected, null, selected.hand_grips)
      changeProp()
    },
    onGrip(side, grip) {
      setItemPose(selected, selected.bone_rotations, { ...selected.hand_grips, [side]: grip })
      changeProp()
    },
    async onSave(title) {
      try {
        const { pose, custom_poses: list } = await post('poses/save', {
          title, base_pose: selected.pose,
          bone_rotations: cleanRotations(selected.bone_rotations), hand_grips: cleanGrips(selected.hand_grips),
        })
        selectedCustom = pose?.id ?? null
        await refreshPoses(list)
        message('Saved pose ' + title)
        return true
      } catch (err) { message(err.message) }
    },
    async onDelete() {
      const custom = currentCustom()
      if (!custom || !await confirmDialog({
        title: 'Delete this pose?', body: `“${custom.title}” is removed from the pose list. Actors already in it keep their pose.`,
        confirm: 'Delete Pose', cancel: 'Keep Pose', danger: true,
      })) return
      try {
        await refreshPoses((await post('poses/delete', { id: custom.id })).custom_poses)
        message('Deleted pose ' + custom.title)
      } catch (err) { message(err.message) }
    },
  })
  $('actor').after(posePanel.root)
  function syncPosePanel() {
    posePanel.root.hidden = $('actor').hidden || scene?.lighting.cast_mode === 'pegdoll'
    if (posePanel.root.hidden) return
    posePanel.sync({
      active: posing, joint, mode: poseMode, limb, rig, rotations: selected.bone_rotations, grips: selected.hand_grips, custom: currentCustom(),
    })
  }
  for (const id of ['yaw', 'pitch']) {
    $(id).oninput = () => { selected['head_' + id + '_deg'] = Number($(id).value); changeProp(id) }
  }

  function limitPoses() {
    for (const option of $('pose').options) {
      option.disabled = rig?.humanoid === false && !['standing_idle', 'lying_down'].includes(option.value)
    }
  }
  function showRig(found) {
    rig = found
    const { humanoid = true, head = true } = rig ?? {}
    $('rig-note').hidden = humanoid
    $('rig-note').textContent = head ? 'Creature rig · Head and body only' : 'Single root · Body placement only'
    $('yaw').disabled = $('pitch').disabled = !head
    limitPoses()
    if (rig && posing) showPosing()
    else syncPosePanel()
  }

  function select(item) {
    const same = !!item && item.id === selected?.id
    selected = item
    const kind = !item ? 'Room' : item.kind ? 'Light' : isCast(assets.get(item.slug)) ? 'Actor' : 'Prop'
    $('kind').textContent = kind
    $('room').hidden = !!item
    if (!item && !$('transform').hidden) $('exact').click()
    for (const id of ['duplicate', 'delete', 'adjust']) $(id).hidden = !item
    if (!same) $('side').scrollTop = 0
    $('items').value = item?.id || ''
    const light = !!item?.kind
    for (const button of $('adjust').querySelectorAll('button')) button.disabled = !item && button !== $('exact')
    $('transform').disabled = $('duplicate').disabled = $('delete').disabled = !item
    $('turn').hidden = $('size').hidden = $('tint-toggle').hidden = light
    $('brightness').hidden = $('light-color').hidden = !light
    if (!item || light) openTint(false)
    $('transform').classList.toggle('lamp', light)
    for (const id of ['rot', 'scale']) $(id).parentElement.hidden = light
    for (const id of ['watts', 'radius', 'spot-angle']) {
      $(id).parentElement.hidden = !light || (id === 'spot-angle' && item.kind !== 'spot')
    }
    syncPegColor()
    $('actor').hidden = !isCast(assets.get(item?.slug))
    if (!same) {
      selectedCustom = null
      rig = undefined
    }
    if (posing && (!same || $('actor').hidden || scene.lighting.cast_mode !== 'full')) setPosing(false)
    view?.highlight(item)
    syncTransform()
  }

  const placed = () => [...scene.items, ...scene.lights]
  function listItems(active) {
    const options = placed().map((item, i) => new Option((i + 1) + ' · ' +
      (item.kind ? item.label + ' light' : assetTitle(item.slug)), item.id))
    $('items').replaceChildren(new Option('Placed objects (' + options.length + ')', ''), ...options)
    select(active)
  }
  $('items').onchange = () => select(placed().find(item => item.id === $('items').value))

  function changeProp(gesture) {
    view?.transform(selected)
    syncTransform()
    mark(gesture)
  }
  function move(item, x, y, z, gesture) {
    if (posing) setPosing(false)
    if (item.kind) {
      item.target[0] = round(item.target[0] + x - item.pos[0])
      item.target[1] = round(item.target[1] + y - item.pos[1])
    }
    item.pos[0] = x
    item.pos[1] = y
    item.pos[2] = z
    changeProp(gesture)
  }
  // Stepping or dragging down stops at the floor. Exact numbers can still go below it.
  function lift(item, height, gesture) {
    if (posing) setPosing(false)
    const rest = view?.floorUnder(item) ?? 0
    const top = onBacklot() ? reach : 50
    item.pos[2] = round(THREE.MathUtils.clamp(height, Math.min(rest, item.pos[2]), top))
    changeProp(gesture)
  }
  function spin(item, degrees, gesture) {
    if (posing) setPosing(false)
    item.rot_z_deg = round(degrees % 360)
    changeProp(gesture)
  }
  function resize(scale) {
    if (posing) setPosing(false)
    selected.scale = round(THREE.MathUtils.clamp(scale, 0.01, 20))
    changeProp()
  }
  for (const button of $('adjust').querySelectorAll('[data-raise]')) {
    button.onclick = () => lift(selected, selected.pos[2] + Number(button.dataset.raise))
  }
  $('floor').onclick = () => lift(selected, view?.floorUnder(selected) ?? 0)
  for (const button of $('adjust').querySelectorAll('[data-turn]')) {
    button.onclick = () => spin(selected, selected.rot_z_deg + Number(button.dataset.turn))
  }
  for (const button of $('adjust').querySelectorAll('[data-size]')) {
    const step = Number(button.dataset.size)
    button.onclick = () => resize('shrink' in button.dataset ? selected.scale / step : selected.scale * step)
  }
  $('size-reset').onclick = () => resize(1)
  for (const button of $('adjust').querySelectorAll('[data-bright]')) {
    button.onclick = () => {
      const watts = Math.max(selected.watts, 1) * Number(button.dataset.bright)
      selected.watts = Math.min(100000, Math.round(watts * 10) / 10)
      changeProp()
    }
  }
  $('exact').onclick = () => {
    const open = $('transform').hidden
    $('transform').hidden = !open
    $('exact').setAttribute('aria-expanded', open)
    $('exact').textContent = open ? 'Hide numbers' : 'Exact numbers'
  }

  function openTint(open) {
    $('tint').hidden = !open
    $('tint-toggle').setAttribute('aria-expanded', open)
  }
  $('tint-toggle').onclick = () => openTint($('tint').hidden)
  document.addEventListener('pointerdown', e => {
    if (!$('tint').hidden && !$('tint').contains(e.target) && !$('tint-toggle').contains(e.target)) openTint(false)
  }, true)

  function openSidebar(open) {
    panel.classList.toggle('side-closed', !open)
    $('side-toggle').setAttribute('aria-expanded', open)
    $('side-toggle').textContent = open ? 'Hide Inspector ⇥' : '⇤ Inspector'
    view?.resize()
  }
  $('side-toggle').onclick = () => openSidebar(panel.classList.contains('side-closed'))
  $('browse-materials').onclick = () => browseMaterials()

  function numeric(id, set) {
    const input = $(id)
    input.onchange = () => {
      const n = Number(input.value)
      if (input.value && Number.isFinite(n)) set(THREE.MathUtils.clamp(n, +input.min, +input.max))
      if ($('transform').contains(input)) syncTransform()
      else syncSettings()
    }
  }
  numeric('x', n => move(selected, n, selected.pos[1], selected.pos[2]))
  numeric('y', n => move(selected, selected.pos[0], n, selected.pos[2]))
  numeric('z', n => { setPosing(false); selected.pos[2] = n; changeProp() })
  numeric('watts', n => { selected.watts = n; changeProp() })
  numeric('radius', n => { selected.radius = n; changeProp() })
  numeric('spot-angle', n => { selected.spot_angle_deg = n; changeProp() })
  $('light-color').oninput = () => { selected.color = $('light-color').value; changeProp('light-color') }
  numeric('scale', n => { setPosing(false); selected.scale = n; changeProp() })
  numeric('rot', n => { setPosing(false); selected.rot_z_deg = n; changeProp() })

  function nextId(prefix, count) {
    let next = count + 1
    while (placed().some(item => item.id === prefix + next)) next++
    return prefix + next
  }

  function dropLight(preset, source) {
    if (scene.lights.length >= 24) return message('This scene has reached 24 practical lights.')
    let lamp
    if (source) {
      lamp = { ...source, pos: source.pos.slice(), target: source.target.slice() }
      const shift = lamp.pos[0] > 0 ? -0.5 : 0.5
      lamp.pos[0] = round(lamp.pos[0] + shift)
      lamp.target[0] = round(lamp.target[0] + shift)
    } else {
      const [kind, color, watts, radius, z] = practicals[preset]
      const [x, y, base] = view?.dropPoint() ?? [0, 0, 0]
      const height = onBacklot() ? base + z : Math.min(z, scene.shell.height_m - 0.1)
      lamp = { kind, color, watts, radius, label: preset, target: [x, y, base],
        pos: [x, y, round(height)], spot_angle_deg: 55 }
    }
    lamp.id = nextId('light_', scene.lights.length)
    scene.lights.push(lamp)
    view?.add(lamp)
    listItems(lamp)
    mark()
  }
  for (const button of $('practicals').querySelectorAll('[data-light]')) {
    button.style.setProperty('--swatch', practicals[button.dataset.light][1])
    button.onclick = () => dropLight(button.dataset.light)
  }

  function drop(slug, source) {
    if (scene.items.length >= 256) return message('This scene has reached 256 props.')
    const pos = source ? source.pos.slice() : view?.dropPoint() ?? [0, 0, 0]
    if (source) {
      const offset = (assets.get(slug)?.dimensions_m?.[0] ?? 1) * source.scale + 0.1
      const edge = onBacklot() ? reach : scene.shell.width_m / 2
      pos[0] = round(THREE.MathUtils.clamp(pos[0] + (pos[0] > 0 ? -offset : offset), -edge, edge))
    }
    const item = { pose: 'standing_idle', head_yaw_deg: 0, head_pitch_deg: 0, rot_z_deg: 0, scale: 1,
      ...structuredClone(source), id: nextId('item_', scene.items.length), slug, pos }
    scene.items.push(item)
    view?.add(item)
    listItems(item)
    mark()
  }
  $('duplicate').onclick = () => selected.kind ? dropLight(null, selected) : drop(selected.slug, selected)
  function removeSelected() {
    const list = selected.kind ? scene.lights : scene.items
    list.splice(list.indexOf(selected), 1)
    view?.remove(selected)
    view?.updateLight()
    listItems(null)
    mark()
  }
  $('delete').onclick = removeSelected

  const makeCards = () => manifest.assets.map(asset => {
    const group = getCollections().label(asset.collection)
    const button = card(asset, group, thumbnail(asset.urls.iso_png, asset.source === 'sculta'))
    button.title = 'Add ' + asset.title + ' at the marked point or room centre'
    button.onclick = () => drop(asset.slug)
    const keywords = [asset.title, group, asset.slug, asset.category, asset.summary].join(' ').toLowerCase()
    return { asset, button, keywords, type: isCast(asset) ? 'cast' : 'props' }
  })
  let cards = makeCards()
  // All lists everything. Props and Cast open on their categories, then list the one you pick.
  let category = 'all', shelf = null
  for (const button of $('filters').children) {
    button.onclick = () => {
      category = button.dataset.filter
      shelf = null
      for (const other of $('filters').children) other.setAttribute('aria-pressed', button === other)
      filter()
    }
  }
  function pickShelf(key) {
    shelf = key
    filter()
    $('categories').querySelector('[aria-pressed=true]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
  function renderShelves(pool) {
    const options = category === 'all' ? [] : shelves(pool.map(c => c.asset), category === 'cast', getCollections())
    if (shelf && !options.some(([key]) => key === shelf)) shelf = null
    $('categories').hidden = !options.length
    const buttons = options.map(([key, label, count]) => {
      const button = el('button', label)
      button.type = 'button'
      button.dataset.shelf = key
      button.setAttribute('aria-pressed', key === shelf)
      button.append(el('b', count))
      button.onclick = () => pickShelf(key)
      return button
    })
    if (shelf) {
      const back = el('button', '← Categories', 'back')
      back.type = 'button'
      back.onclick = () => pickShelf(null)
      buttons.unshift(back)
    }
    $('categories').replaceChildren(...buttons)
  }
  function filter() {
    const query = $('query').value.toLowerCase().trim()
    const words = query.split(/\s+/)
    const pool = cards.filter(c => category === 'all' || category === c.type)
    renderShelves(pool)
    // Until a category is picked, the pills are the list. Typing searches all of them.
    const choosing = category !== 'all' && !shelf && !query && pool.length > 1
    const matches = choosing ? [] : pool.filter(c => (category === 'all' || onShelf(c.asset, shelf ?? 'all')) &&
      words.every(word => c.keywords.includes(word)))
    if (!scene?.shell.outdoor && !onBacklot()) {
      const rank = c => /chair|desk|table|sofa|couch|lamp|book/i.test(c.asset.slug) ? 0
        : /car|street|taxi|cab_|vehicle/i.test(c.asset.slug) ? 2 : 1
      matches.sort((a, b) => rank(a) - rank(b))
    }
    $('palette').replaceChildren(...matches.map(c => c.button))
    $('palette').scrollTop = 0
    $('count').textContent = choosing ? pool.length + ' ' + category : matches.length + ' / ' + pool.length
    $('empty').hidden = matches.length > 0
    $('empty').textContent = choosing ? 'Pick a category to see what is inside, or search.'
      : !pool.length && category === 'cast'
        ? 'No cast loaded yet. Mount a pack with rigged characters and they appear here, ready to pose.'
        : 'No matches'
  }
  $('query').oninput = filter
  $('query').onkeydown = e => {
    if (e.key === 'Enter') $('palette').firstElementChild?.click()
  }
  filter()

  for (const [slot, [label]] of Object.entries(slots)) {
    const row = el('label', null, 'slot-row')
    const menu = el('select')
    menu.id = 'composer-' + slot
    menu.onchange = () => {
      scene.shell.materials[slot] = menu.value
      view?.finish()
      mark()
    }
    row.append(el('span', label), menu)
    $('slots').append(row)
  }
  function fillMaterials() {
    for (const slot of Object.keys(slots)) {
      $(slot).replaceChildren(new Option('Native finish', 'native'),
        ...manifest.materials.map(m => new Option(m.title, m.slug)))
    }
  }
  fillMaterials()
  // Keep a saved choice visible when its pack is not loaded.
  function choose(select, value) {
    if (![...select.options].some(option => option.value === value)) {
      select.add(new Option(titleCase(value) + ' (missing)', value))
    }
    select.value = value
  }
  const director = {
    angle: 'key_angle_deg', elevation: 'key_elevation_deg', strength: 'key_strength',
    softness: 'fill_softness', haze: 'haze',
  }
  const colors = {
    Auto: null, Tungsten: '#ffbf85', Moonlight: '#9fc1ff', Sodium: '#ff8f31',
    Crimson: '#ff3055', Cyan: '#40f5ff', Green: '#68e591',
  }
  function syncDirector() {
    const lighting = scene.lighting
    for (const [id, field] of Object.entries(director)) {
      const n = lighting[field]
      $(id).value = n
      $(id + '-value').value = id === 'strength' ? n + '×' :
        field.endsWith('_deg') ? n + '°' : Math.round(n*100) + '%'
    }
    $('key-color').value = lighting.key_color ?? '#' + moods[lighting.mood][0].toString(16).padStart(6, '0')
    for (const button of $('swatches').children) {
      button.setAttribute('aria-pressed', colors[button.textContent] === lighting.key_color?.toLowerCase() ||
        (!lighting.key_color && button.textContent === 'Auto'))
    }
    $('hide-actors').checked = lighting.hide_actors
    for (const button of $('cast-mode').children) {
      button.setAttribute('aria-pressed', button.dataset.castMode === lighting.cast_mode)
    }
    $('previs-flat-light').parentElement.hidden = lighting.cast_mode !== 'pegdoll'
    $('previs-flat-light').checked = lighting.previs_flat_light
    syncPegColor()
  }
  function setLighting(changes, gesture) {
    Object.assign(scene.lighting, changes)
    syncDirector()
    view?.updateLight()
    mark(gesture)
  }
  for (const [id, field] of Object.entries(director)) {
    $(id).oninput = () => setLighting({ [field]: Number($(id).value) }, field)
  }
  for (const button of $('director').querySelectorAll('[data-angle]')) {
    button.onclick = () => setLighting({
      key_angle_deg: Number(button.dataset.angle), key_elevation_deg: button.dataset.angle === '270' ? 85 : 38,
    })
  }
  for (const [name, color] of Object.entries(colors)) {
    const button = el('button', name, 'btn-ghost')
    if (color) button.style.setProperty('--swatch', color)
    button.onclick = () => setLighting({ key_color: color })
    $('swatches').append(button)
  }
  $('key-color').oninput = () => setLighting({ key_color: $('key-color').value }, 'key-color')
  function syncPegColor() {
    const show = scene.lighting.cast_mode === 'pegdoll' && isCast(assets.get(selected?.slug))
    $('peg-color').parentElement.hidden = !show
    if (show) $('peg-color').value = pegColor(scene, selected, assets)
  }
  function setCastMode(mode) {
    if (posing && mode !== 'full') setPosing(false)
    setLighting({ cast_mode: mode, hide_actors: mode === 'hidden' })
    syncPosePanel()
  }
  for (const button of $('cast-mode').children) button.onclick = () => setCastMode(button.dataset.castMode)
  $('hide-actors').onchange = () => setCastMode($('hide-actors').checked ? 'hidden' : 'full')
  $('previs-flat-light').onchange = e => setLighting({ previs_flat_light: e.target.checked })
  $('peg-color').oninput = e => {
    if (!selected || !isTint(e.target.value)) return
    selected.peg_color = e.target.value
    view?.transform(selected)
    mark('peg-color-' + selected.id)
  }

  function fillEnvironments() {
    const studio = [new Option('Black Studio Void', 'black_void'), new Option('Green Screen (Chroma)', 'green_screen')]
    $('skybox').replaceChildren(new Option('Match Lighting Mood', 'mood_auto'), ...studio,
      ...availableSkyboxes.map(s => new Option(s.title, s.slug)))
    $('backdrop').replaceChildren(new Option('None (Skybox Only)', 'none'), ...studio.map(o => o.cloneNode(true)),
      ...availableBackdrops.map(b => new Option(b.title, b.slug)))
  }
  fillEnvironments()
  // Pick up backdrops generated on the Pipeline Desk since the catalog was loaded.
  async function refreshBackdrops() {
    try {
      const { backdrops, skyboxes } = await api('backdrops')
      const merge = (known, fresh = []) => [...new Map([...known, ...fresh].map(image => [image.slug, image])).values()]
      availableBackdrops = merge(manifest.backdrops, backdrops)
      availableSkyboxes = merge(manifest.skyboxes, skyboxes)
      fillEnvironments()
      syncSettings()
    } catch {
      // Offline mode keeps built-in studio options
    }
  }

  function syncShellPresetButtons() {
    const { has_ceiling, walls } = scene.shell
    const mode = onBacklot() || browsing ? 'backlot' : has_ceiling
      ? 'indoor'
      : (!walls.back && !walls.front && (walls.left || walls.right)) ? 'alley'
        : (!walls.back && !walls.left && !walls.right && !walls.front) ? 'outdoor' : ''
    for (const btn of $('shell-presets').children) {
      btn.setAttribute('aria-pressed', (btn.dataset.shell ?? btn.dataset.shellMode) === mode ? 'true' : 'false')
    }
  }

  // ---- Backlot Set ----
  const setPanel = el('div', null, 'backlot-panel')
  setPanel.id = 'composer-backlot-panel'
  setPanel.setAttribute('role', 'group')
  setPanel.setAttribute('aria-label', 'Backlot Set')
  const setNote = el('p', null, 'backlot-note')
  setNote.id = 'composer-backlot-note'
  setNote.setAttribute('role', 'status')
  const setPicker = el('div', null, 'backlot-picker')
  setPicker.id = 'composer-backlot-sets'
  setPicker.setAttribute('role', 'group')
  setPicker.setAttribute('aria-label', 'Choose a set')
  const setControls = el('div', null, 'backlot-controls')
  const setShots = el('div', null, 'backlot-cameras')
  setShots.id = 'composer-backlot-cameras'
  setShots.setAttribute('role', 'group')
  setShots.setAttribute('aria-label', 'Set camera bookmarks')
  const setShotsNote = el('small', 'This set has no saved cameras. Orbit to a view you like, then use it as the shot camera.')
  const setSliders = [
    ['backlot_scale', 'Set Scale', ...setScales, 0.05, 1, n => n.toFixed(2) + '×'],
    ['backlot_rot_deg', 'Set Rotation', ...setTurns, 1, 0, n => n + '°'],
  ].map(([key, text, min, max, step, value, format]) => {
    const row = el('label', null, 'field backlot-field')
    const caption = el('span', text + ' ')
    const output = el('output')
    const input = el('input')
    Object.assign(input, { type: 'range', min, max, step, value, id: 'composer-' + key.replaceAll('_', '-') })
    input.oninput = () => {
      scene.shell[key] = key === 'backlot_rot_deg' ? setRotation(Number(input.value)) : Number(input.value)
      syncBacklot()
      view?.buildShell()
      syncTransform()
      mark(key)
    }
    caption.append(output)
    row.append(caption, input)
    return { key, row, input, output, format }
  })
  const setLights = el('input')
  setLights.type = 'checkbox'
  setLights.id = 'composer-backlot-use-set-lights'
  setLights.onchange = () => {
    scene.shell.backlot_use_set_lights = setLights.checked
    view?.buildShell()
    mark()
  }
  const setLightsRow = el('label', null, 'check-inline')
  setLightsRow.append(setLights, "Use Set's Built-In Lights")
  setControls.append(el('h3', 'Set cameras'), setShots, setShotsNote, ...setSliders.map(slider => slider.row), setLightsRow,
    el('small', 'Click or drag props & cast onto any floor, sidewalk, or stair in the set.', 'backlot-snap'))
  setPanel.append(el('h3', 'Backlot Set'), setNote, setPicker, setControls)
  $('shell-presets').after(setPanel)
  // These build the modular room, which a set replaces.
  const roomControls = [
    $('width').closest('.composer-size'), $('ceiling').closest('.shell-toggles'),
    $('browse-materials').closest('h3'), $('slots'),
  ]

  function renderSets() {
    setPicker.replaceChildren(...sets.map(set => {
      const button = el('button', null, 'backlot-card')
      button.type = 'button'
      button.dataset.set = set.slug
      button.title = [set.description, set.pack_title].filter(Boolean).join(' · ')
      const text = el('span', null, 'backlot-card-text')
      text.append(el('strong', set.title), el('small', `${set.category} · ${set.bounds_m.map(n => Math.round(n * 10) / 10).join(' × ')} m`),
        el('span', set.has_blend ? 'Cycles .blend' : 'GLB', 'backlot-badge'))
      const picture = el('span', null, 'backlot-thumb')
      if (set.thumb_url) {
        const image = el('img')
        Object.assign(image, { alt: '', loading: 'lazy', src: set.thumb_url })
        image.onerror = () => image.remove()
        picture.append(image)
      }
      button.append(picture, text)
      button.onclick = () => { if (scene.shell.backlot_set !== set.slug) useSet(set) }
      return button
    }))
  }
  function syncBacklot() {
    const on = onBacklot() || browsing, set = stageSet(), { shell, camera } = scene
    setPanel.hidden = !on
    for (const node of roomControls) node.hidden = on
    $('dimensions').hidden = $('finishes').hidden = on
    $('frame').textContent = onBacklot() ? 'Frame set' : 'Frame room'
    if (!on) return
    setPicker.hidden = !sets.length
    setControls.hidden = !set
    for (const button of setPicker.children) button.setAttribute('aria-pressed', button.dataset.set === set?.slug)
    if (!set && shell.backlot_set && setsState === 'ready') {
      setNote.replaceChildren(`${titleCase(shell.backlot_set)} is not in the active packs. Enable its pack to bring it back${sets.length ? ', or pick another set' : ''}.`)
    } else if (sets.length) {
      setNote.replaceChildren('Pick a world to stage this scene in.')
    } else if (setsState === 'ready') {
      setNote.replaceChildren('No Backlot Sets installed in active packs yet — enable a pack with ', el('code', 'sets/'), ' to load full 3D worlds.')
    } else {
      setNote.replaceChildren(setsState === 'failed' ? 'Could not reach the studio server for its Backlot Sets.' : 'Looking for Backlot Sets…')
    }
    setNote.hidden = !!set
    if (!set) return setShots.replaceChildren()
    for (const { key, input, output, format } of setSliders) {
      input.value = shell[key]
      output.value = format(shell[key])
    }
    setLights.checked = shell.backlot_use_set_lights
    setShotsNote.hidden = set.cameras.length > 0
    const chips = set.cameras.map(shot => {
      const chip = el('button', shot.label, 'chip-btn')
      const { pos, target, lens_mm } = setShot(shot, scene.shell)
      chip.type = 'button'
      chip.dataset.camera = shot.id
      chip.title = lens_mm + ' mm'
      chip.setAttribute('aria-pressed', JSON.stringify([pos, target, lens_mm]) === JSON.stringify([camera.pos, camera.target, camera.lens_mm]))
      chip.onclick = () => useBookmark(shot)
      return chip
    })
    // Rebuilding the row must not take the keyboard focus away.
    const focused = setShots.contains(document.activeElement) ? document.activeElement.dataset.camera : null
    setShots.replaceChildren(...chips)
    chips.find(chip => chip.dataset.camera === focused)?.focus()
  }
  function useBookmark(shot) {
    Object.assign(scene.camera, setShot(shot, scene.shell))
    // Bookmarks are ordinary cameras, so they leave the overhead view.
    if (overheadOn()) {
      scene.camera.mode = 'perspective'
      view?.switchCamera()
    }
    syncSettings()
    view?.look(scene.camera, true)
    mark()
  }
  // The room's own shot camera, kept for the way back from a set.
  let roomShot = null
  /** Stage the scene in a set and open on its default view. */
  function useSet(set) {
    const { shell, camera } = scene
    if (!onBacklot()) roomShot = structuredClone({ pos: camera.pos, target: camera.target, lens_mm: camera.lens_mm })
    browsing = false
    shell.mode = 'backlot'
    shell.backlot_set = set.slug
    cleanBacklot(shell)
    Object.assign(camera, openingShot(set, scene.shell))
    if (overheadOn()) camera.ortho_scale = roomSpan(stageSize())
    syncSettings()
    view?.buildShell()
    view?.frame()
    view?.look(camera, true)
    syncTransform()
    mark()
  }
  function leaveBacklot() {
    const { shell, camera } = scene
    shell.mode = 'modular'
    const { pos, target, lens_mm } = roomShot ?? defaults.camera
    Object.assign(camera, structuredClone({ pos, target, lens_mm }))
    if (overheadOn()) camera.ortho_scale = roomSpan(shell)
    roomShot = null
  }
  $('shell-backlot').onclick = () => {
    if (onBacklot()) return
    const last = scene.shell.backlot_set
    const set = sets.find(set => set.slug === last) ?? (last ? null : sets[0])
    if (set) return useSet(set)
    browsing = true
    syncShellPresetButtons()
    syncBacklot()
    refreshBacklots()
  }
  // Packs bring sets with them, so the list is read again whenever the packs or the project change.
  let setsRequest = 0
  async function refreshBacklots() {
    const request = ++setsRequest
    let fresh = null
    try { fresh = cleanSets((await api('sets')).sets) }
    // An older server has no sets. Any other trouble keeps the list there is.
    catch (err) { if (err.status === 404) fresh = [] }
    if (request !== setsRequest) return
    const before = stageSet()
    setsState = fresh ? 'ready' : 'failed'
    if (fresh) sets = fresh
    const after = stageSet()
    renderSets()
    syncBacklot()
    if (JSON.stringify(before) === JSON.stringify(after)) return
    view?.buildShell()
    if (after && !before) view?.look(scene.camera)
    syncTransform()
  }

  // ---- Battlemap floor ----
  const mapPanel = el('div', null, 'battlemap-panel')
  mapPanel.id = 'composer-battlemap-panel'
  const mapFile = el('input')
  Object.assign(mapFile, { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true, id: 'composer-battlemap-file' })
  const mapPick = el('button', 'Upload Battlemap…', 'btn-ghost')
  const mapClear = el('button', 'Clear Battlemap', 'btn-ghost')
  mapPick.type = mapClear.type = 'button'
  mapPick.id = 'composer-battlemap-pick'
  mapClear.id = 'composer-battlemap-clear'
  const mapActions = el('div', null, 'battlemap-actions')
  mapActions.append(mapPick, mapClear, mapFile)
  const mapControls = el('div', null, 'battlemap-controls')
  const mapSliders = [
    ['width_m', 'Scale / Width', 0.5, 60, 0.25, n => n + ' m'],
    ['opacity', 'Opacity', 0.05, 1, 0.05, n => Math.round(n * 100) + '%'],
    ['offset_x', 'Offset X', -25, 25, 0.05, n => n + ' m'],
    ['offset_y', 'Offset Y', -25, 25, 0.05, n => n + ' m'],
  ].map(([key, text, min, max, step, format]) => {
    const row = el('label', null, 'field battlemap-field')
    const caption = el('span', text + ' ')
    const value = el('output')
    const input = el('input')
    Object.assign(input, { type: 'range', min, max, step, id: 'composer-battlemap-' + key.replace('_', '-') })
    input.oninput = () => {
      const n = Number(input.value), map = scene.battlemap
      // Width drives the depth, so the picture keeps its proportions.
      if (key === 'width_m') map.depth_m = round(THREE.MathUtils.clamp(n * map.depth_m / map.width_m, ...mapLimits.depth_m))
      map[key] = n
      changeBattlemap('battlemap-' + key)
    }
    caption.append(value)
    row.append(caption, input)
    mapControls.append(row)
    return { key, input, value, max, min, format }
  })
  const mapRender = el('input')
  mapRender.type = 'checkbox'
  mapRender.id = 'composer-battlemap-render'
  mapRender.onchange = () => {
    scene.battlemap.show_in_render = mapRender.checked
    changeBattlemap()
  }
  const mapRenderRow = el('label', null, 'check-inline')
  mapRenderRow.append(mapRender, 'Include in Blender Render')
  mapControls.append(mapRenderRow)
  const mapSize = el('small')
  mapPanel.append(el('h3', 'Battlemap floor'), mapActions, mapSize, mapControls)
  $('backdrop-controls').after(mapPanel)

  function syncBattlemap() {
    const map = scene.battlemap
    mapControls.hidden = mapClear.hidden = !map
    mapPick.textContent = map ? 'Replace Battlemap…' : 'Upload Battlemap…'
    mapSize.textContent = map ? `${map.width_m} × ${map.depth_m} m on the floor` : 'Lay a PNG, JPG or WebP map on the floor to block out a scene.'
    if (!map) return
    for (const { key, input, value, min, max, format } of mapSliders) {
      // A saved map can be larger than the slider's usual reach.
      input.min = Math.min(min, map[key])
      input.max = Math.max(max, map[key])
      input.value = map[key]
      value.value = format(map[key])
    }
    mapRender.checked = map.show_in_render
  }
  function changeBattlemap(gesture) {
    syncBattlemap()
    view?.buildBattlemap()
    mark(gesture)
  }
  mapClear.onclick = () => {
    delete scene.battlemap
    changeBattlemap()
  }

  const pictureSize = url => new Promise(resolve => {
    const image = new Image()
    image.onload = () => resolve([image.naturalWidth, image.naturalHeight])
    image.onerror = () => resolve([1, 1])
    image.src = url
  })
  /** Lay a picture on the floor at the largest size that fits the room, keeping its proportions. */
  async function layBattlemap(record) {
    const map = cleanBattlemap(record)
    if (!map) return message('That battlemap has no file on this studio server')
    const target = scene
    const [w, h] = record.width > 0 && record.height > 0 ? [record.width, record.height] : await pictureSize(map.url)
    if (target !== scene) return // Another scene was opened meanwhile.
    const { width_m, depth_m } = scene.shell
    const fit = Math.min(width_m / w, depth_m / h)
    const { opacity, show_in_render } = scene.battlemap ?? map
    scene.battlemap = cleanBattlemap({ ...map, opacity, show_in_render, width_m: w * fit, depth_m: h * fit, offset_x: 0, offset_y: 0 })
    changeBattlemap()
    message('Battlemap placed on the floor')
  }
  mapPick.onclick = () => mapFile.click()
  mapFile.onchange = async () => {
    const [file] = mapFile.files
    mapFile.value = ''
    if (!file) return
    if (file.size > 50 * 1024 * 1024) return message('Battlemaps can be up to 50 MB')
    mapPick.disabled = true
    try {
      const url = await new Promise((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(reader.result)
        reader.onerror = () => reject(new Error('Could not read ' + file.name))
        reader.readAsDataURL(file)
      })
      const { battlemap } = await post('imports/battlemap', {
        title: file.name.replace(/\.[^.]+$/, '').slice(0, 80) || 'Battlemap', name: file.name, data: url.slice(url.indexOf(',') + 1),
      })
      await layBattlemap(battlemap)
    } catch (err) { message(err.message) }
    finally { mapPick.disabled = false }
  }
  // The Import window announces a battlemap it just added.
  window.addEventListener('veil:battlemap-selected', event => {
    const { detail } = event
    layBattlemap(isRecord(detail?.battlemap) ? detail.battlemap : isRecord(detail) ? detail : {})
  })

  // ---- Top-down battlemap camera ----
  const camButton = el('button', null, 'btn-ghost battlecam-toggle')
  camButton.type = 'button'
  camButton.id = 'composer-battlecam-btn'
  camButton.title = 'Look straight down on the lit room and render it as a battlemap'
  camButton.append(icon('grid'), 'Battlemap Cam')
  $('shot').after(camButton)

  const camPanel = el('div', null, 'battlecam-panel')
  camPanel.id = 'composer-battlecam-panel'
  camPanel.setAttribute('role', 'group')
  camPanel.setAttribute('aria-label', 'Battlemap camera')
  const camSpan = el('input')
  Object.assign(camSpan, { type: 'range', min: 2, max: 40, step: 0.5, id: 'composer-battlecam-span' })
  const camSpanValue = el('output')
  const camCaption = el('span', 'Ortho Span / Width (m) ')
  camCaption.append(camSpanValue)
  const camField = el('label', null, 'field battlecam-field')
  camField.append(camCaption, camSpan)
  const camChecks = el('div', null, 'battlecam-checks')
  const camFlags = [['hide_ceiling', 'Hide Ceiling'], ['grid_overlay', 'Show TTRPG Grid']].map(([key, text]) => {
    const input = el('input')
    input.type = 'checkbox'
    input.id = 'composer-battlecam-' + key.replace('_', '-')
    input.onchange = () => {
      scene.camera[key] = input.checked
      changeBattlecam()
    }
    const row = el('label', null, 'check-inline')
    row.append(input, text)
    camChecks.append(row)
    return { key, input }
  })
  const camReadout = el('output', null, 'battlecam-readout')
  camReadout.id = 'composer-battlecam-readout'
  const camReturn = el('button', 'Return to 3D Orbit', 'btn-ghost')
  camReturn.type = 'button'
  camReturn.id = 'composer-battlecam-return'
  const camActions = el('div', null, 'battlecam-actions')
  camActions.append(camReturn)
  camPanel.append(el('h3', 'Battlemap camera'), camField, camChecks, camReadout,
    el('small', 'Render Cycles Still uses this view. The grid is only a guide and stays out of the picture.', 'battlecam-note'), camActions)
  $('context').before(camPanel)
  for (const axis of ['x', 'y']) {
    const label = el('label', 'Center ' + axis.toUpperCase() + ' · m ')
    const input = el('input')
    input.type = 'number'
    input.step = '0.5'
    input.id = 'composer-center-' + axis
    input.addEventListener('change', () => {
      scene.camera['center_' + axis] = THREE.MathUtils.clamp(Number(input.value), -500, 500)
      changeBattlecam()
    })
    label.append(input)
    camPanel.append(label)
  }
  $('framing').addEventListener('change', () => {
    if ($('framing').value === 'crop') setBattlecam(true)
    density()
  })
  $('snap').addEventListener('change', density)
  function density() {
    const crop = $('framing').value === 'crop'
    const snap = $('snap').checked
    let w = crop ? scene.camera.ortho_scale : scene.shell.width_m
    let d = crop ? w / 1.5 : scene.shell.depth_m
    if (snap) [w, d] = [w, d].map(n => Math.ceil(n / 1.5) * 1.5)
    let ppm = 2 * Math.min(Math.floor(1024 / Math.max(w, d)), Math.max(64, Math.ceil(512 / Math.min(w, d))))
    if (crop && !snap) ppm = 3 * Math.floor(w * ppm / 3) / w
    $('density').textContent = [w, d].map(n => +(n / 1.5).toFixed(2)).join(' × ') + ' cells · ' + +(ppm * 1.5).toFixed(2) + ' px/cell'
  }

  const overheadOn = () => scene.camera.mode === 'topdown'
  function syncBattlecam() {
    const { camera } = scene
    const on = overheadOn()
    camButton.setAttribute('aria-pressed', on)
    camPanel.hidden = !on
    if (!on) $('framing').value = 'room'
    for (const axis of ['x', 'y']) $('center-' + axis).value = camera['center_' + axis] ?? 0
    // These act on the perspective shot, which is not in use while overhead.
    for (const id of ['shot', 'use-camera']) $(id).disabled = on || !view
    for (const id of ['lens', 'motion']) $(id).disabled = on
    if (!on) return
    // A saved span can be larger or smaller than the slider's usual reach.
    camSpan.min = Math.min(2, camera.ortho_scale)
    camSpan.max = Math.max(40, camera.ortho_scale)
    camSpan.value = camera.ortho_scale
    camSpanValue.value = camera.ortho_scale + ' m'
    for (const { key, input } of camFlags) input.checked = camera[key]
    camReadout.value = gridReadout(camera.ortho_scale)
  }
  function changeBattlecam(gesture) {
    syncBattlecam()
    view?.refreshBattlecam()
    mark(gesture)
  }
  function setBattlecam(on) {
    if (on === overheadOn()) return
    const { camera } = scene
    if (on) camera.grid_overlay ??= true
    camera.mode = on ? 'topdown' : 'perspective'
    cleanBattlecam(camera, stageSize())
    syncBattlecam()
    view?.switchCamera()
    mark()
  }
  function setSpan(span, gesture) {
    scene.camera.ortho_scale = span
    changeBattlecam(gesture)
  }
  let spanRest
  function zoomSpan(direction) {
    const { ortho_scale: span } = scene.camera
    setSpan(THREE.MathUtils.clamp(round(span + direction * (span >= 20 ? 1 : 0.5)), +camSpan.min, +camSpan.max), 'battlecam-wheel')
    clearTimeout(spanRest)
    spanRest = setTimeout(() => history.endGesture(), 400)
  }
  camButton.onclick = () => setBattlecam(!overheadOn())
  camReturn.onclick = () => {
    setBattlecam(false)
    camButton.focus()
  }
  camSpan.oninput = () => setSpan(Number(camSpan.value), 'battlecam-span')

  function syncSettings() {
    const { shell, camera, lighting } = scene
    shell.walls ??= shell.outdoor
      ? { back: false, left: false, right: false, front: false }
      : { back: true, left: true, right: true, front: !shell.open_front }
    shell.has_ceiling ??= !shell.outdoor
    shell.extended_floor ??= !!shell.outdoor
    shell.skybox ??= 'mood_auto'
    shell.backdrop_rot_deg ??= 0
    shell.backdrop_height_m ??= 0
    shell.backdrop_scale ??= 1

    $('name').value = scene.name
    for (const [key, slug] of Object.entries(shell.materials)) choose($(key), slug)
    for (const key of ['width', 'depth', 'height']) $(key).value = shell[key + '_m']
    $('ceiling').checked = !!shell.has_ceiling
    $('extended-floor').checked = !!shell.extended_floor
    $('wall-back').checked = !!shell.walls.back
    $('wall-left').checked = !!shell.walls.left
    $('wall-right').checked = !!shell.walls.right
    $('wall-front').checked = !!shell.walls.front
    syncShellPresetButtons()

    choose($('skybox'), shell.skybox)
    choose($('backdrop'), shell.backdrop || 'none')
    const showBdControls = !['none', 'black_void', 'green_screen'].includes(shell.backdrop)
    $('backdrop-controls').hidden = !showBdControls
    $('bd-rot').value = shell.backdrop_rot_deg
    $('bd-rot-value').value = shell.backdrop_rot_deg + '°'
    $('bd-height').value = shell.backdrop_height_m
    $('bd-height-value').value = (shell.backdrop_height_m >= 0 ? '+' : '') + shell.backdrop_height_m + ' m'
    $('bd-scale').value = shell.backdrop_scale
    $('bd-scale-value').value = Number(shell.backdrop_scale).toFixed(2) + '×'

    $('mood').value = lighting.mood
    $('exposure').value = lighting.exposure
    syncDirector()
    $('motion').value = camera.motion
    if (![...$('lens').options].some(o => +o.value === camera.lens_mm)) {
      $('lens').add(new Option(camera.lens_mm + ' mm', camera.lens_mm))
    }
    $('lens').value = camera.lens_mm
    syncBattlemap()
    syncBattlecam()
    syncBacklot()
  }
  for (const key of ['width', 'depth', 'height']) {
    numeric(key, value => {
      const { shell, camera } = scene
      const fitted = overheadOn() && camera.ortho_scale === roomSpan(shell)
      shell[key + '_m'] = value
      if (fitted) camera.ortho_scale = roomSpan(shell)
      syncBattlecam()
      view?.buildShell()
      view?.frame()
      mark()
    })
  }
  function updateShellGeometry() {
    const s = scene.shell
    s.open_front = !s.walls.front
    s.outdoor = !s.has_ceiling || s.extended_floor || !(s.walls.back && s.walls.left && s.walls.right)
    syncSettings()
    view?.buildShell()
    mark()
  }
  for (const btn of $('shell-presets').querySelectorAll('[data-shell]')) {
    btn.onclick = () => {
      const kind = btn.dataset.shell
      const returning = onBacklot()
      if (returning) leaveBacklot()
      browsing = false
      if (kind === 'indoor') {
        Object.assign(scene.shell, {
          outdoor: false, has_ceiling: true, extended_floor: false, open_front: true,
          walls: { back: true, left: true, right: true, front: false },
          backdrop: 'none',
        })
      } else if (kind === 'alley') {
        Object.assign(scene.shell, {
          outdoor: true, has_ceiling: false, extended_floor: true, open_front: true,
          walls: { back: false, left: true, right: true, front: false },
        })
        if (scene.shell.skybox === 'mood_auto' && availableSkyboxes.some(s => s.slug === 'noir_night')) {
          scene.shell.skybox = 'noir_night'
        }
        if (scene.shell.backdrop === 'none' && availableBackdrops.some(b => b.slug === 'brooklyn_night')) {
          scene.shell.backdrop = 'brooklyn_night'
        }
      } else {
        Object.assign(scene.shell, {
          outdoor: true, has_ceiling: false, extended_floor: true, open_front: true,
          walls: { back: false, left: false, right: false, front: false },
        })
        if (scene.shell.skybox === 'mood_auto' && availableSkyboxes.some(s => s.slug === 'noir_night')) {
          scene.shell.skybox = 'noir_night'
        }
        if (scene.shell.backdrop === 'none' && availableBackdrops.some(b => b.slug === 'brooklyn_night')) {
          scene.shell.backdrop = 'brooklyn_night'
        }
      }
      updateShellGeometry()
      if (returning) {
        view?.frame()
        syncTransform()
      }
    }
  }
  $('ceiling').onchange = () => { scene.shell.has_ceiling = $('ceiling').checked; updateShellGeometry() }
  $('extended-floor').onchange = () => { scene.shell.extended_floor = $('extended-floor').checked; updateShellGeometry() }
  for (const side of ['back', 'left', 'right', 'front']) {
    $('wall-' + side).onchange = () => {
      scene.shell.walls[side] = $('wall-' + side).checked
      updateShellGeometry()
    }
  }
  $('skybox').onchange = () => {
    scene.shell.skybox = $('skybox').value
    view?.buildShell()
    mark()
  }
  $('backdrop').onchange = () => {
    scene.shell.backdrop = $('backdrop').value
    syncSettings()
    view?.buildShell()
    mark()
  }
  $('bd-rot').oninput = () => {
    scene.shell.backdrop_rot_deg = Number($('bd-rot').value)
    $('bd-rot-value').value = scene.shell.backdrop_rot_deg + '°'
    view?.buildShell()
    mark('bd-rot')
  }
  $('bd-height').oninput = () => {
    scene.shell.backdrop_height_m = Number($('bd-height').value)
    $('bd-height-value').value = (scene.shell.backdrop_height_m >= 0 ? '+' : '') + scene.shell.backdrop_height_m + ' m'
    view?.buildShell()
    mark('bd-height')
  }
  $('bd-scale').oninput = () => {
    scene.shell.backdrop_scale = Number($('bd-scale').value)
    $('bd-scale-value').value = scene.shell.backdrop_scale.toFixed(2) + '×'
    view?.buildShell()
    mark('bd-scale')
  }
  $('mood').onchange = () => setLighting({ mood: $('mood').value })
  numeric('exposure', value => setLighting({ exposure: value }))
  $('lens').onchange = () => {
    scene.camera.lens_mm = Number($('lens').value)
    syncBacklot()
    view?.frame(true)
    mark()
  }
  $('motion').onchange = () => { scene.camera.motion = $('motion').value; mark() }
  $('frame').onclick = () => {
    if (overheadOn()) setSpan(roomSpan(stageSize()))
    else view.frame()
  }
  $('shot').onclick = () => view.frame($('shot').getAttribute('aria-pressed') !== 'true')
  $('grid').onclick = () => {
    $('grid').setAttribute('aria-pressed', $('grid').getAttribute('aria-pressed') !== 'true')
    view.draw()
  }
  $('use-camera').onclick = () => {
    view.capture()
    syncBacklot()
    mark()
    message('Shot camera updated · 3:2 frame')
  }
  $('name').oninput = () => {
    scene.name = $('name').value.trim().replace(/\s+/g, '_')
    mark('name')
  }
  $('name').onblur = () => { $('name').value = scene.name }

  function open(doc, key = '', restored = null) {
    stopSequence()
    activeShot = -1
    clearTimeout(timer)
    draftProject = projectKey()
    draftKey = draftProject + ':' + (key || 'scene:' + doc.name)
    $('restored').hidden = !restored
    const lighting = doc.lighting
    lighting.cast_mode ??= lighting.hide_actors ? 'hidden' : 'full'
    lighting.hide_actors = lighting.cast_mode === 'hidden'
    lighting.previs_flat_light ??= true
    doc.items.forEach(cleanTint)
    doc.items.forEach(cleanItemPose)
    const map = cleanBattlemap(doc.battlemap)
    cleanBacklot(doc.shell)
    cleanBattlecam(doc.camera, doc.shell)
    if (map) doc.battlemap = map
    else delete doc.battlemap
    setPosing(false)
    scene = doc
    roomShot = null
    browsing = false
    template = key
    $('template').value = template
    $('reset').disabled = !template
    syncSettings()
    view?.reset(doc)
    listItems(key ? null : doc.items[0])
    filter()
    baseline = structuredClone(restored || scene)
    history.reset(baseline)
    if (restored) history.record(scene)
    syncHistory()
  }
  function fillTemplates() {
    const groups = new Map()
    for (const { id, title, group = 'Starter Sets' } of templatesFor(manifest)) {
      if (!groups.has(group)) {
        const options = el('optgroup')
        options.label = group
        groups.set(group, options)
      }
      groups.get(group).append(new Option(title || titleCase(id), id))
    }
    const saved = new Option('Saved scene', '')
    saved.disabled = true
    $('template').replaceChildren(saved, ...groups.values())
    if (!templatesFor(manifest).some(t => t.id === template)) template = ''
    $('template').value = template
    $('reset').disabled = !template
  }
  const replace = async () => !history.dirty || confirmDialog({
    title: 'Discard unsaved changes?',
    body: `“${scene.name ? titleCase(scene.name) : 'Untitled'}” has changes that are not saved. Opening another scene will lose them.`,
    confirm: 'Discard Changes',
    cancel: 'Keep Editing',
    danger: true,
  })
  $('template').onchange = $('reset').onclick = async () => {
    const key = $('template').value
    if (await replace()) { clearDraft(); open(starter(key, manifest), key) }
    else $('template').value = template
  }
  fillTemplates()
  function openStarter() {
    const templates = templatesFor(manifest)
    const { id } = templates.find(t => t.id === 'office') ?? templates[0]
    try {
      const pointer = localStorage.getItem(projectKey())
      if (pointer?.startsWith(projectKey() + ':')) {
        const draft = JSON.parse(localStorage.getItem(pointer))
        if (draft?.scene && draft.baseline) {
          open(draft.scene, draft.template, draft.baseline)
          draftKey = pointer
          return
        }
      }
    } catch {}
    open(starter(id, manifest), id)
  }
  const rail = [...$('rail').children]
  for (const button of rail) button.addEventListener('click', () => {
    const key = button.dataset.drawer
    const close = key === 'room' || button.getAttribute('aria-pressed') === 'true'
    $('drawer').hidden = close
    for (const other of rail) other.setAttribute('aria-pressed', !close && button === other)
    if (key === 'room') {
      openSidebar(true)
      select(null)
    } else if (!close) {
      $('drawer').classList.toggle('lights-only', key === 'lights')
      if (key !== 'lights') {
        $('query').value = ''
        $('filters').querySelector('[data-filter="' + key + '"]').click()
      }
    }
    view?.resize()
  })
  $('compare').addEventListener('click', () => find('tab-stage').click())
  find('render-menu').addEventListener('click', () => {
    openSidebar(true)
    $('delivery').open = true
    $('delivery').scrollIntoView({ block: 'nearest' })
    $('draft').focus({ preventScroll: true })
  })
  $('draft').disabled = !view
  $('draft').addEventListener('click', () => {
    view.render()
    const link = el('a')
    link.download = (scene.name || 'scene') + '-viewport-draft.png'
    link.href = $('canvas').toDataURL('image/png')
    link.click()
    message('Viewport draft PNG · $0')
  })

  function stopSequence() {
    clearInterval(previewTimer)
    previewTimer = null
    $('play').textContent = '▶ Preview Sequence'
  }
  function recall(index) {
    const shot = scene.shots?.[index]
    if (!shot) return stopSequence()
    activeShot = index
    const next = structuredClone(scene)
    next.camera = structuredClone(shot.camera)
    next.lighting.mood = shot.mood
    next.lighting.cast_mode = shot.cast_mode === 'clean' ? 'hidden' : shot.cast_mode
    next.lighting.hide_actors = shot.cast_mode === 'clean'
    scene = next
    syncSettings()
    view?.sync(scene)
    view?.frame(true)
    listItems(placed().find(item => item.id === selected?.id))
    mark(previewTimer ? 'sequence' : null)
  }
  function drawShots() {
    const shots = scene.shots || []
    $('play').disabled = !shots.length
    $('add-shot').disabled = shots.length >= 64
    $('shots').replaceChildren(...shots.map(({ name }, index) => {
      const group = el('div', null, 'shot-chip')
      const jump = el('button', name)
      jump.setAttribute('aria-pressed', activeShot === index)
      jump.addEventListener('click', () => { stopSequence(); recall(index) })
      const edit = el('button', '⋯')
      edit.title = 'Edit ' + name
      edit.setAttribute('aria-label', edit.title)
      edit.addEventListener('click', () => {
        stopSequence()
        const dialog = $('edit-shot')
        dialog.returnValue = ''
        $('shot-name').value = name
        $('shot-index').max = shots.length
        $('shot-index').value = index + 1
        dialog.addEventListener('close', () => {
          if (scene.shots !== shots || !['delete', 'save'].includes(dialog.returnValue)) return
          const current = shots[activeShot]
          const [shot] = shots.splice(index, 1)
          if (dialog.returnValue === 'save') {
            shot.name = $('shot-name').value.trim() || name
            shots.splice($('shot-index').valueAsNumber - 1, 0, shot)
          }
          activeShot = shots.indexOf(current)
          mark()
        }, { once: true })
        dialog.showModal()
      })
      group.append(jump, edit)
      return group
    }))
  }
  $('add-shot').addEventListener('click', () => {
    stopSequence()
    if (!overheadOn()) view?.capture()
    const shots = (scene.shots ??= [])
    activeShot = shots.length
    const { mood, cast_mode } = scene.lighting
    let serial = activeShot + 1
    while (shots.some(shot => shot.name === 'Shot ' + serial)) serial++
    shots.push({ name: 'Shot ' + serial, camera: structuredClone(scene.camera),
      mood, cast_mode: cast_mode === 'hidden' ? 'clean' : cast_mode })
    mark()
    $('shots').scrollLeft = $('shots').scrollWidth
  })
  $('play').addEventListener('click', () => {
    if (previewTimer) return stopSequence()
    let i = 0
    $('play').textContent = '■ Stop'
    previewTimer = setInterval(() => {
      if (panel.hidden || i >= scene.shots.length) stopSequence()
      else recall(i++)
    }, 1800)
    recall(i++)
  })

  openStarter()

  function status(text, error = false) {
    $('job-status').textContent = text
    $('job-status').classList.toggle('err', error)
    if (error) message(text)
  }
  async function refreshScenes(preferred = $('scenes').value) {
    try {
      const { scenes } = await api('composer/scenes')
      $('scenes').replaceChildren(...scenes.map(name => new Option(name, name)))
      if (scenes.includes(preferred)) $('scenes').value = preferred
      if (!scenes.length) $('scenes').add(new Option('No saved scenes', ''))
      $('load').disabled = !scenes.length
    } catch (err) {
      $('load').disabled = true
      status(err.message, true)
    }
  }
  async function save() {
    if ($('save').disabled) return
    const { snapshot } = history
    $('save').disabled = true
    try {
      const saved = await post('composer/save', { scene })
      await refreshScenes(saved.name)
      baseline = JSON.parse(snapshot)
      history.markSaved(snapshot)
      syncHistory()
      message('Saved ' + saved.name)
    } catch (err) { message(err.message) }
    finally { $('save').disabled = false }
  }
  $('save').onclick = save
  $('load').onclick = async () => {
    if (!await replace()) return
    try {
      const data = await api('composer/load?name=' + encodeURIComponent($('scenes').value))
      clearDraft()
      open(data.scene)
      message('Loaded ' + data.scene.name)
    } catch (err) { message(err.message) }
  }

  function preview(job) {
    const links = job.outputs.map(o => {
      const link = el('a')
      link.href = o.media_url
      link.download = o.name
      link.title = 'Download ' + o.name
      link.append(icon('download'), o.role + ' ' + o.ext.slice(1).toUpperCase())
      return link
    })
    if (['composer_blend', 'composer_export'].includes(job.kind)) {
      $('passes').hidden = false
      $('passes').replaceChildren(...links)
      return
    }
    const output = job.outputs.find(o => o.kind === 'image')
    if (!output) return
    $('preview').hidden = false
    $('result').textContent = job.title
    $('image').src = output.media_url
    $('image').alt = job.title
    $('zoom').hidden = false
    $('zoom').onclick = () => showImage('api/media?id=' + output.id, job.title)
    $('downloads').replaceChildren(...links)
    if (sendToPipeline && output?.id && job.kind !== 'composer_battlemap') {
      const sendBtn = el('button', 'Send to Pipeline Desk →', 'btn-primary composer-send-pipe')
      sendBtn.type = 'button'
      sendBtn.id = 'composer-send-pipeline'
      sendBtn.onclick = () => sendToPipeline(output.id)
      $('downloads').append(sendBtn)
    }
  }

  const buttons = [...$('actions').querySelectorAll('[data-job]')]
  const needs = { render: ['blender'], battlemap: ['blender'], blend: ['blender'], export: ['blender', 'colab_previs'] }
  let working = false, activeJob = null, cancelling = false
  function syncActions() {
    capabilityRow($('cap'), capabilities, [
      { label: 'Foundry Battlemap', tools: needs.battlemap, local: true },
      { label: 'Film Effects', tools: ['cam-finish'], local: true },
      { label: 'Cycles Still', tools: needs.render, local: true },
      { label: 'Previs MP4', tools: needs.export, local: true },
    ])
    for (const button of buttons) {
      const missing = capabilities.missing(needs[button.dataset.job])
      button.disabled = working || missing.length > 0
      button.title = missing.join(' ')
    }
    $('cancel').hidden = !activeJob
    $('cancel').disabled = cancelling
  }
  capabilities.onChange(syncActions)
  syncActions()

  // A dropped poll must not hide a render that is still running.
  async function follow(id) {
    for (let misses = 0; ;) {
      await new Promise(resolve => setTimeout(resolve, 1200))
      try { return await api('jobs/' + id) }
      catch (err) { if (err.status === 404 || ++misses >= 5) throw err }
    }
  }
  for (const button of buttons) {
    button.onclick = async () => {
      const action = button.dataset.job
      working = true
      syncActions()
      try {
        const payload = action === 'battlemap' ? { ...scene, map_export: {
          frame: $('framing').value, snap: $('snap').checked,
        } } : scene
        let { job } = await post('composer/' + action, { scene: payload })
        activeJob = job.id
        $('cancel').textContent = ['blend', 'export'].includes(action) ? 'Cancel export' : 'Cancel render'
        syncActions()
        $('cancel').scrollIntoView({ block: 'nearest' })
        while (['running', 'queued'].includes(job.status)) {
          if (!cancelling) status(job.title + ' · ' + job.status + '…')
          job = await follow(job.id)
        }
        if (job.status === 'cancelled') status(job.title + ' · cancelled')
        else {
          if (job.status !== 'done') throw new Error((job.error || job.status) + ' · See Pipeline Desk logs')
          preview(job)
          status(['blend', 'export'].includes(action) ? 'Exported to Pipeline Desk' : 'Ready to preview')
        }
      } catch (err) { status(err.message, true) }
      finally {
        working = cancelling = false
        activeJob = null
        syncActions()
      }
    }
  }
  $('cancel').onclick = async () => {
    const id = activeJob
    cancelling = true
    syncActions()
    status('Cancelling…')
    try { await post(`jobs/${id}/cancel`) }
    catch (err) {
      if (activeJob !== id) return
      cancelling = false
      syncActions()
      status('Cancel failed: ' + err.message, true)
    }
  }

  // ---- Keyboard ----
  // A half-typed number keeps the browser's own undo until it is committed.
  const editing = new WeakSet()
  panel.addEventListener('input', e => { if (e.target.type === 'number') editing.add(e.target) })
  panel.addEventListener('focusout', e => editing.delete(e.target))
  panel.addEventListener('change', e => {
    editing.delete(e.target)
    history.endGesture()
  })
  const ownsUndo = node => node.matches?.('textarea, input[type=text], input[type=search]') || editing.has(node)

  document.addEventListener('keydown', e => {
    if (panel.hidden || e.isComposing || e.altKey) return
    const key = e.key.toLowerCase()
    const command = e.ctrlKey || e.metaKey
    const modal = document.querySelector('dialog[open]')
    if (command && key === 's' && !e.shiftKey) {
      e.preventDefault()
      if (modal || e.repeat) return
      const field = document.activeElement
      if (editing.has(field)) {
        field.blur()
        field.focus()
      }
      save()
    } else if (modal) {
      return
    } else if (command && (key === 'z' || (key === 'y' && !e.shiftKey))) {
      if (ownsUndo(e.target)) return
      e.preventDefault()
      travel(key === 'y' || e.shiftKey ? 'redo' : 'undo')
    } else if (!command && (key === 'q' || key === 'e') && selected && !selected.kind && !isFormField(e.target)) {
      e.preventDefault()
      spin(selected, selected.rot_z_deg + (key === 'q' ? 5 : -5), 'spin-key')
    } else if (key === 'escape' && posing && $('tint').hidden) {
      setPosing(false)
    } else if (key === 'escape' && !$('tint').hidden) {
      openTint(false)
      $('tint-toggle').focus()
    } else if (!command && (key === 'delete' || key === 'backspace') && selected && !isFormField(e.target)) {
      e.preventDefault()
      removeSelected()
    }
  })

  document.addEventListener('keyup', e => {
    if (['q', 'e'].includes(e.key.toLowerCase())) history.endGesture()
  })

  /** `swap` means the loaded packs changed, so an untouched starter set is rebuilt from what is there now. */
  function refreshCatalog(swap = false) {
    indexCatalog()
    if (swap && template && !history.dirty && !history.canUndo && !history.canRedo) {
      if (!templatesFor(manifest).some(t => t.id === template)) openStarter()
      else {
        const next = starter(template, manifest)
        if (JSON.stringify(next) !== JSON.stringify(scene)) open(next, template)
      }
    }
    cards = makeCards()
    filter()
    fillMaterials()
    fillEnvironments()
    fillTemplates()
    syncSettings()
    listItems(selected)
    view?.refreshCatalog()
    refreshBackdrops()
    refreshBacklots()
  }

  return {
    get dirty() { return history.dirty },
    /** The palette filter in use: all, props or cast. */
    get category() { return category },
    refreshCatalog,
    refreshBacklots,
    /** Start fresh: scenes and previews belong to the project they were made in. */
    openProject() {
      indexCatalog()
      openStarter()
      $('preview').hidden = $('passes').hidden = true
      refreshCatalog()
      refreshScenes()
    },
    onTabOpen() { view?.resize(); refreshScenes(); refreshBackdrops(); refreshBacklots(); refreshPoses() },
  }
}

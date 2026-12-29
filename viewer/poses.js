// Mirror stage/pose_lib.py in character coordinates (+X left, -Y forward, Z up).
import { Box3, Euler, MathUtils, Matrix4, Quaternion, Vector3 } from 'three'

export const poses = {
  standing_idle: 'Standing · Idle', standing_menacing: 'Standing · Menacing',
  sitting_upright: 'Sitting · Upright', sitting_leaning: 'Sitting · Leaning',
  sitting_slouched: 'Sitting · Slouched', lying_down: 'Lying down',
  holding_cig: 'Holding cigarette', holding_phone: 'Holding phone', pointing: 'Pointing',
}

// [canonical Mixamo name, label]. Scenes and custom poses store the canonical name.
export const POSABLE_JOINTS = Object.freeze([
  ['Hips', 'Hips'], ['Spine', 'Spine'], ['Spine2', 'Chest'], ['Neck', 'Neck'], ['Head', 'Head'],
  ['LeftArm', 'L Shoulder'], ['LeftForeArm', 'L Elbow'], ['LeftHand', 'L Wrist'],
  ['RightArm', 'R Shoulder'], ['RightForeArm', 'R Elbow'], ['RightHand', 'R Wrist'],
  ['LeftUpLeg', 'L Hip'], ['LeftLeg', 'L Knee'], ['RightUpLeg', 'R Hip'], ['RightLeg', 'R Knee'],
].map(([name, label]) => Object.freeze({ name, label })))

export const HAND_GRIPS = Object.freeze({
  relaxed: 'Relaxed', fist: 'Fist', pointing: 'Pointing', open: 'Open', holding: 'Holding',
})
// Degrees for the three knuckles of each finger, toward the palm. Keep in sync with stage/compose_scene.py.
const curls = (fingers, Thumb, Index = fingers) => ({ Thumb, Index, Middle: fingers, Ring: fingers, Pinky: fingers })
export const GRIP_CURLS = Object.freeze({
  relaxed: curls([18, 22, 15], [12, 10, 8]),
  fist: curls([78, 88, 72], [35, 45, 35]),
  pointing: curls([78, 88, 72], [30, 35, 25], [4, 4, 2]),
  open: curls([-4, -2, 0], [-8, -4, 0]),
  holding: curls([52, 58, 42], [28, 32, 22]),
})

const vec = (...xyz) => new Vector3(...xyz)
const turn = (axis, degrees) => new Quaternion().setFromAxisAngle(axis, MathUtils.degToRad(degrees))
const rx = degrees => turn(vec(1, 0, 0), degrees)
const rz = degrees => turn(vec(0, 0, 1), degrees)
const aim = (from, to) => new Quaternion().setFromUnitVectors(from.normalize(), to.normalize())
const nameOf = b => (b.userData.name || b.name).replace(/^(mixamorig|tripo):*/, '')

function frame(axis, pole) {
  const n = vec().crossVectors(axis, pole).normalize()
  return new Quaternion().setFromRotationMatrix(new Matrix4().makeBasis(axis, vec().crossVectors(n, axis), n))
}

function rotations(points, { pose, head_yaw_deg: yaw, head_pitch_deg: pitch }) {
  const look = f => rz(yaw*f).multiply(rx(-pitch*f))
  const body = rx(pose === 'lying_down' ? -90 : 0)
  const onBody = q => body.clone().multiply(q)
  if (!points.Hips) {
    // Rigs without hips may have a root alone or a separate head bone.
    return { Root: body, BoneRoot: body, root: body, Head: onBody(look(1)), Head_0: onBody(look(1)) }
  }
  const lean = { sitting_leaning: 26, sitting_slouched: -14, standing_menacing: 7 }[pose] ?? 0
  const nod = { sitting_leaning: 4, sitting_slouched: 9, standing_menacing: 6 }[pose] ?? 0
  const changes = {
    Hips: body, Neck: onBody(look(0.36).multiply(rx((nod + lean)*0.5))),
    Head: onBody(look(1).multiply(rx(nod))),
  }
  for (const [i, spine] of ['Spine', 'Spine1', 'Spine2'].entries()) {
    changes[spine] = onBody(rx(lean * (0.45 + (i+1)*0.18)))
  }
  for (const [side, s] of [['Left', 1], ['Right', -1]]) {
    const joint = key => points[side + key]
    const bone = (a, b) => vec().subVectors(joint(b), joint(a))
    if (pose.startsWith('sitting_')) {
      const shin = vec(0.05*s, pose === 'sitting_slouched' ? -0.27 : 0.10, -1).normalize()
      const kneeZ = joint('Foot').z - shin.z * bone('Leg', 'Foot').length()
      const slope = MathUtils.clamp((kneeZ - 0.46) / bone('UpLeg', 'Leg').length() - 0.31, -0.35, 0.28)
      changes[side+'UpLeg'] = aim(bone('UpLeg', 'Leg'), vec(0.12*s, -1, slope))
      changes[side+'Leg'] = aim(bone('Leg', 'Foot'), shin)
      changes[side+'Foot'] = new Quaternion()
    } else if (pose === 'standing_menacing') {
      changes[side+'UpLeg'] = aim(bone('UpLeg', 'Leg'), vec(0.26*s, -0.09, -1))
      changes[side+'Leg'] = aim(bone('Leg', 'Foot'), vec(0.24*s, 0.14, -1))
      changes[side+'Foot'] = rz(6*s)
    }

    // Upper arm, forearm and palm directions with roll about the forearm.
    const arms = {
      standing_idle: [[0.21, 0.07, -1], [0.03, -0.32, -1], [0, -0.26, -1], 0],
      standing_menacing: [[0.03, -0.94, s === 1 ? -0.57 : -0.92], [-1, 0, 0.24], [-1, 0.62, 0.18], 42],
      sitting_upright: [[0.21, -0.31, -1], [-0.32, -1, -0.24], [-0.08, -1, -0.18], 65],
      sitting_leaning: [[0.39, -1, -0.98], [-0.51, -1, -0.02], [-0.63, -1, -0.03], 56],
      sitting_slouched: [[0.33, -0.38, -1], [-0.35, -1, -0.30], [-0.23, -1, -0.05], 56],
      lying_down: [[0.26, 0.08, -1], [0.12, -0.02, -1], [0.11, -0.02, -1], -48],
      holding_cig: [[0.28, -0.81, -1], [-0.62, -0.39, 1], [-0.38, 0.45, 1], 0],
      holding_phone: [[0.30, -1, -0.39], [-0.51, 0.63, 1], [-0.04, 0.42, 1], 0],
      pointing: [[0.09, -1, -0.23], [0, -1, 0.08], [0, -1, 0.06], 48],
    }
    const gesture = ['holding_cig', 'holding_phone', 'pointing'].includes(pose)
    const [up, fore, hand, roll] = arms[gesture && s === 1 ? 'standing_idle' : pose]
    const [u, f, p] = [up, fore, hand].map(([x, y, z]) => vec(s*x, y, z).normalize())
    const rest = bone('Arm', 'ForeArm').normalize()
    const upper = frame(u, f).multiply(frame(rest, vec(0, -1, 0)).invert())
    const lower = turn(f, s*roll).multiply(aim(bone('ForeArm', 'Hand').applyQuaternion(upper), f)).multiply(upper)
    const wrist = aim(bone('Hand', 'HandMiddle1').applyQuaternion(lower), p).multiply(lower)
    changes[side+'Arm'] = onBody(upper)
    changes[side+'ForeArm'] = onBody(lower)
    changes[side+'Hand'] = onBody(wrist)
    if (gesture && s === -1) {
      for (const finger of ['Index', 'Middle', 'Ring', 'Pinky']) {
        if (pose === 'pointing' && finger === 'Index') continue
        const axis = vec(0, -1, 0).applyQuaternion(wrist)
        for (let i = 1; i <= 3; i++) {
          changes[side+'Hand'+finger+i] = turn(axis, (pose === 'pointing' ? 36 : 14)*i).multiply(wrist)
        }
      }
    }
  }
  return changes
}

// ---- Joint rotations and hand grips ----

const jointNames = new Set(POSABLE_JOINTS.map(joint => joint.name))
const isRecord = value => !!value && typeof value === 'object' && !Array.isArray(value)
const plainName = name => String(name).replace(/^.*[:|]/, '').replace(/^mixamorig\d*_?/i, '').toLowerCase()

// Three's ZYX order is Blender's Euler 'XYZ', so both sides read the same three numbers.
export const jointQuaternion = degrees =>
  new Quaternion().setFromEuler(new Euler(...degrees.map(MathUtils.degToRad), 'ZYX'))
export function jointDegrees(quaternion) {
  const { x, y, z } = new Euler().setFromQuaternion(quaternion, 'ZYX')
  return cleanDegrees([x, y, z].map(MathUtils.radToDeg))
}
/** Three finite degrees clamped to ±180 at 0.1° precision, or null. */
export function cleanDegrees(value) {
  if (!Array.isArray(value) || value.length !== 3 || !value.every(Number.isFinite)) return null
  // Adding zero turns -0 into 0.
  return value.map(n => Math.round(MathUtils.clamp(n, -180, 180) * 10) / 10 + 0)
}

/** Known joints with a real rotation. Untouched joints are left out. */
export function cleanRotations(value) {
  const result = {}
  if (!isRecord(value)) return result
  for (const { name } of POSABLE_JOINTS) {
    const degrees = Object.hasOwn(value, name) ? cleanDegrees(value[name]) : null
    if (degrees?.some(n => n)) result[name] = degrees
  }
  return result
}
export function cleanGrips(value) {
  const result = {}
  if (!isRecord(value)) return result
  for (const side of ['left', 'right']) {
    if (typeof value[side] === 'string' && Object.hasOwn(HAND_GRIPS, value[side])) result[side] = value[side]
  }
  return result
}
/** Store both fields on a scene item, or omit them when there is nothing to store. */
export function setItemPose(item, rotations, grips) {
  for (const [key, value] of [['bone_rotations', cleanRotations(rotations)], ['hand_grips', cleanGrips(grips)]]) {
    if (Object.keys(value).length) item[key] = value
    else delete item[key]
  }
}

/** Find a bone by its canonical name, with or without a mixamorig prefix, in any case. */
export function findRigBone(root, canonicalName) {
  const wanted = plainName(canonicalName)
  let found = null
  root?.traverse(node => {
    if (!found && node.isBone && plainName(node.userData.name || node.name) === wanted) found = node
  })
  return found
}

// Rest data is read once, before the first pose, so every pose is built from
// rest and repeated edits cannot drift.
const rigs = new WeakMap()
function rigOf(root) {
  if (rigs.has(root)) return rigs.get(root)
  root.updateMatrixWorld(true)
  const joints = [], points = {}, byName = new Map()
  root.traverse(node => {
    if (!node.isBone) return
    const key = nameOf(node)
    const { x, y, z } = node.getWorldPosition(vec())
    const { x: qx, y: qy, z: qz, w } = node.getWorldQuaternion(new Quaternion())
    const joint = {
      node, key, at: vec(x, -z, y), bind: node.quaternion.clone(), basis: new Quaternion(qx, -qz, qy, w),
    }
    points[key] = joint.at
    joints.push(joint)
    const name = plainName(node.userData.name || node.name)
    if (!byName.has(name)) byName.set(name, joint)
  })
  const rig = { joints, points, byName, fingers: { left: [], right: [] } }
  for (const side of ['left', 'right']) rig.fingers[side] = fingerHinges(byName, side)
  rigs.set(root, rig)
  return rig
}

// Bone roll differs between rigs, so the hinge comes from the hand's own shape:
// each knuckle bends about (finger direction × palm direction), read at rest.
function fingerHinges(byName, side) {
  const at = part => byName.get(side + 'hand' + part)?.at
  const hand = at(''), middle = at('middle1'), index = at('index1'), pinky = at('pinky1')
  const palm = vec(0, 0, -1)
  if (hand && middle && index && pinky) {
    const across = vec().subVectors(index, pinky)
    const normal = vec().subVectors(middle, hand).cross(across).multiplyScalar(side === 'left' ? 1 : -1)
    if (normal.lengthSq() > 1e-12) palm.copy(normal.normalize())
  }
  const hinges = []
  for (const finger of ['Thumb', 'Index', 'Middle', 'Ring', 'Pinky']) {
    let direction
    for (let i = 1; i <= 3; i++) {
      const name = side + 'hand' + finger.toLowerCase()
      const joint = byName.get(name + i), next = byName.get(name + (i + 1))
      if (!joint) break
      if (next) direction = vec().subVectors(next.at, joint.at)
      const axis = direction && vec().crossVectors(direction, palm)
      if (!axis || axis.lengthSq() < 1e-12) continue
      const { x, y, z } = axis.normalize().applyQuaternion(joint.basis.clone().invert())
      hinges.push({ joint, finger, segment: i - 1, axis: vec(x, z, -y) })
    }
  }
  return hinges
}

// ---- Limbs for IK ----

/** Shoulder or hip, elbow or knee, wrist or ankle. */
export const LIMB_BONES = Object.freeze({
  left_hand: ['LeftArm', 'LeftForeArm', 'LeftHand'], right_hand: ['RightArm', 'RightForeArm', 'RightHand'],
  left_foot: ['LeftUpLeg', 'LeftLeg', 'LeftFoot'], right_foot: ['RightUpLeg', 'RightLeg', 'RightFoot'],
})
const limbJoints = (rig, limb) => LIMB_BONES[limb].map(name => rig.byName.get(plainName(name)))
/** Rest data is in character axes. These turn it back to Three's. */
const toThree = ({ x, y, z }) => vec(x, z, -y)

/**
 * One limb as it stands now, in the form solveTwoBoneLimbIK takes, or null when the rig lacks a bone.
 * World matrices must be current. `boneRotations` are the degrees the actor is posed with.
 */
export function limbChain(root, limb, boneRotations) {
  const rig = rigOf(root)
  const [upper, lower, end] = limbJoints(rig, limb)
  if (!upper || !lower || !end) return null
  const world = node => node.getWorldQuaternion(new Quaternion())
  const place = node => node.getWorldPosition(vec())
  const parent = rig.joints.find(joint => joint.node === upper.node.parent)
  const parentWorld = world(upper.node.parent)
  const body = parent
    ? parentWorld.clone().multiply(new Quaternion(parent.basis.x, parent.basis.z, -parent.basis.y, parent.basis.w).invert())
    : world(root)
  // At rest an elbow folds forward and a knee folds back. Store that hinge on the upper bone itself.
  const fold = vec(0, limb.endsWith('hand') ? -1 : 1, 0)
  const hinge = toThree(vec().subVectors(lower.at, upper.at).cross(fold).applyQuaternion(upper.basis.clone().invert()))
  const upperWorld = world(upper.node)
  const posed = cleanRotations(boneRotations)
  const base = (joint, name) => joint.node.quaternion.clone().multiply(jointQuaternion(posed[name] ?? [0, 0, 0]).invert())
  const [upperName, lowerName] = LIMB_BONES[limb]
  return {
    limb, body, parentWorld, upperWorld,
    root: place(upper.node), mid: place(lower.node), end: place(end.node),
    hinge: hinge.applyQuaternion(upperWorld).normalize(),
    lowerWorld: world(lower.node), lowerParentWorld: world(lower.node.parent),
    upperBase: base(upper, upperName), lowerBase: base(lower, lowerName),
  }
}
/** Joint rotations without any that belong to these limbs, wrist included. */
export function withoutLimbs(boneRotations, limbs = Object.keys(LIMB_BONES)) {
  const result = cleanRotations(boneRotations)
  for (const limb of limbs) for (const name of LIMB_BONES[limb]) delete result[name]
  return result
}

/**
 * Pose a rig from rest: the base pose, then each joint's own XYZ degrees about its local axes,
 * then the finger curls. A grip replaces the base pose's fingers on that hand.
 */
export function applyBoneRotationsAndGrips(root, basePoseName, boneRotations, handGrips, look = {}) {
  const rig = rigOf(root)
  const delta = rotations(rig.points, {
    pose: Object.hasOwn(poses, basePoseName) ? basePoseName : 'standing_idle',
    head_yaw_deg: look.head_yaw_deg || 0, head_pitch_deg: look.head_pitch_deg || 0,
  })
  for (const { key, node, bind, basis } of rig.joints) {
    if (!delta[key]) { node.quaternion.copy(bind); continue }
    let parent = node.parent
    while (parent?.isBone && !delta[nameOf(parent)]) parent = parent.parent
    const inherited = parent?.isBone ? delta[nameOf(parent)] : new Quaternion()
    const q = basis.clone().invert().multiply(inherited.clone().invert()).multiply(delta[key]).multiply(basis)
    node.quaternion.copy(bind).multiply(new Quaternion(q.x, q.z, -q.y, q.w))
  }
  for (const [name, degrees] of Object.entries(cleanRotations(boneRotations))) {
    rig.byName.get(plainName(name))?.node.quaternion.multiply(jointQuaternion(degrees))
  }
  for (const [side, grip] of Object.entries(cleanGrips(handGrips))) {
    for (const { joint, finger, segment, axis } of rig.fingers[side]) {
      joint.node.quaternion.copy(joint.bind).multiply(turn(axis, GRIP_CURLS[grip][finger][segment]))
    }
  }
}

// Object3D.clone shares skeletons by default. Remap each skin to its own copy
// of the hierarchy so duplicates share GPU geometry but pose independently.
export function cloneActor(source) {
  const model = source.clone()
  const copies = new Map()
  function pair(a, b) {
    copies.set(a, b)
    a.children.forEach((child, i) => pair(child, b.children[i]))
  }
  pair(source, model)
  model.updateMatrixWorld(true)
  const skins = []
  for (const [original, node] of copies) {
    if (!node.isSkinnedMesh) continue
    const skin = original.skeleton.clone()
    skin.bones = original.skeleton.bones.map(bone => copies.get(bone))
    node.bind(skin, original.bindMatrix)
    skins.push(node)
  }
  const actorRig = rigOf(model)
  const { points, byName, fingers } = actorRig

  let lastPose, lastLook
  function applyPose(item) {
    const pose = JSON.stringify([item.pose, item.scale, item.bone_rotations, item.hand_grips])
    const look = item.head_yaw_deg + '/' + item.head_pitch_deg
    if (pose === lastPose && look === lastLook) return
    applyBoneRotationsAndGrips(model, item.pose, item.bone_rotations, item.hand_grips, item)
    // Three caches bounds on each skin. Refresh them for picking and outlines.
    for (const skin of skins) skin.boundingBox = skin.boundingSphere = null
    if (pose !== lastPose || item.pose === 'lying_down') {
      model.position.y = 0
      model.parent.updateMatrixWorld(true)
      const floor = new Box3().setFromObject(model, true).min.y
      model.position.y = (item.pos[2] - floor) / item.scale
      if (item.pose.startsWith('sitting_') && points.Hips) {
        model.position.y = Math.max(model.position.y, 0.46 / item.scale + 0.09 - points.Hips.z)
      }
    }
    lastPose = pose
    lastLook = look
  }
  return {
    model, applyPose,
    rig: {
      humanoid: !!points.Hips, head: !!(points.Head || points.Head_0),
      joints: [...jointNames].filter(name => byName.has(plainName(name))),
      limbs: Object.keys(LIMB_BONES).filter(limb => limbJoints(actorRig, limb).every(Boolean)),
      grips: { left: fingers.left.length > 0, right: fingers.right.length > 0 },
    },
  }
}

/* Two-bone limb IK in closed form: the law of cosines, a natural bend direction and a hard hinge limit.
 * Pure maths. It reads positions and rotations and returns the same joint degrees a scene already stores,
 * so the Blender render needs no IK of its own.
 *
 * Body space follows the viewer at rest: +X is the character's left, +Y up, +Z forward.
 */
import { MathUtils, Matrix4, Quaternion, Vector3 } from 'three'
import { LIMB_BONES, jointDegrees } from './poses.js'

/** A limb never quite locks straight, so a far target cannot make it snap. */
export const MAX_REACH = 0.999

const vec = (...xyz) => new Vector3(...xyz)
const limb = (key, label, maxFlex, ahead, pole) => {
  const [upper, lower, end] = LIMB_BONES[key]
  return Object.freeze({ label, upper, lower, end, maxFlex, ahead, pole })
}
// `pole` is where the elbow or knee points while the limb reaches along `ahead`. Other directions swing the
// pair together, which only breaks down straight opposite `ahead`: up behind the back, out of human reach.
const arm = (key, label, s) => limb(key, label, 150, vec(0.1 * s, -0.6, 0.8), vec(0.4 * s, -0.7, -0.6))
const leg = (key, label, s) => limb(key, label, 145, vec(0, -0.9, 0.43), vec(0.12 * s, 0.2, 1))
export const LIMBS = Object.freeze({
  left_hand: arm('left_hand', 'Left Hand', 1), right_hand: arm('right_hand', 'Right Hand', -1),
  left_foot: leg('left_foot', 'Left Foot', 1), right_foot: leg('right_foot', 'Right Foot', -1),
})

const finite = (...values) => values.every(v => [v.x, v.y, v.z, v.w ?? 0].every(Number.isFinite))
const copy = ({ x, y, z }) => vec(x, y, z)
const identity = () => new Quaternion()

/** The part of `vector` square to the unit `axis`, or any square direction when there is none. */
function square(vector, axis) {
  const flat = vector.clone().addScaledVector(axis, -vector.dot(axis))
  if (flat.lengthSq() < 1e-10) {
    flat.set(Math.abs(axis.x) < 0.8 ? 1 : 0, Math.abs(axis.x) < 0.8 ? 0 : 1, 0)
    flat.addScaledVector(axis, -flat.dot(axis))
  }
  return flat.normalize()
}
/** The rotation whose X runs along a bone and whose Z is its hinge. */
function boneFrame(axis, hinge) {
  const z = square(hinge, axis)
  return new Quaternion().setFromRotationMatrix(new Matrix4().makeBasis(axis, vec().crossVectors(z, axis), z))
}

/** World direction the elbow or knee naturally points when the limb reaches along the unit `direction`. */
export function naturalPole(name, direction, body = identity()) {
  const { ahead, pole } = LIMBS[name]
  const from = ahead.clone().normalize()
  const to = direction.clone().applyQuaternion(body.clone().invert()).normalize()
  const swing = new Quaternion().setFromUnitVectors(from, to)
  return square(square(pole, from).applyQuaternion(swing).applyQuaternion(body), direction)
}

/** Radians between the natural bend and the limb's present one, so that a drag starts without a jump. */
export function limbSwivel({ limb: name, root, end, hinge, body = identity() }) {
  if (!hinge) return 0
  const direction = copy(end).sub(root)
  if (direction.lengthSq() < 1e-10) return 0
  direction.normalize()
  const natural = naturalPole(name, direction, body)
  const present = vec().crossVectors(direction, square(copy(hinge), direction))
  return Math.atan2(vec().crossVectors(natural, present).dot(direction), natural.dot(present))
}

/**
 * Bend one limb so its end meets `target`, or comes as close as its length and hinge allow.
 *
 * root, mid, end   present world positions of the shoulder/hip, elbow/knee and wrist/ankle
 * target           wanted world position of the end
 * hinge            present world axis that flexes the lower bone (right-handed). Found from the pose if omitted
 * body             world rotation of the torso, which orients the natural bend
 * swivel           radians to turn the bend away from natural, about the line from root to target
 * upperWorld, lowerWorld, parentWorld, lowerParentWorld   present world rotations of the bones and their parents
 * upperBase, lowerBase   local rotations of the two bones before any joint degrees
 *
 * Returns joint degrees by bone name with the solved positions, or null when the input is unusable.
 */
export function solveTwoBoneLimbIK({
  limb: name, root, mid, end, target, hinge, body = identity(), swivel = 0,
  upperWorld = identity(), lowerWorld = identity(), parentWorld = identity(), lowerParentWorld = upperWorld,
  upperBase = identity(), lowerBase = identity(),
}) {
  const spec = Object.hasOwn(LIMBS, name) ? LIMBS[name] : null
  if (!spec || !root || !mid || !end || !target || !Number.isFinite(swivel)) return null
  if (!finite(root, mid, end, target, body, upperWorld, lowerWorld, parentWorld, lowerParentWorld, upperBase, lowerBase)) return null
  const upperNow = copy(mid).sub(root), lowerNow = copy(end).sub(mid)
  const a = upperNow.length(), b = lowerNow.length()
  if (a < 1e-6 || b < 1e-6) return null
  upperNow.divideScalar(a)
  lowerNow.divideScalar(b)

  // A target on the shoulder or hip itself has no direction. Keep the present one.
  const direction = copy(target).sub(root)
  // Scale before squaring so even a finite target beyond sqrt(MAX_VALUE) retains its direction.
  const scale = Math.max(Math.abs(direction.x), Math.abs(direction.y), Math.abs(direction.z))
  if (!Number.isFinite(scale)) return null
  if (scale > 1) direction.divideScalar(scale)
  const wanted = direction.length() * Math.max(1, scale)
  if (wanted < 1e-5) {
    direction.copy(end).sub(root)
    if (direction.lengthSq() < 1e-10) direction.copy(spec.ahead).applyQuaternion(body)
  }
  direction.normalize()

  // Distance at full flex, from the law of cosines. Anything nearer would break the hinge.
  const most = MathUtils.degToRad(spec.maxFlex)
  const nearest = Math.sqrt(a * a + b * b + 2 * a * b * Math.cos(most))
  const distance = MathUtils.clamp(wanted, nearest, MAX_REACH * (a + b))
  const flex = Math.min(most, Math.acos(MathUtils.clamp((distance * distance - a * a - b * b) / (2 * a * b), -1, 1)))
  const lead = Math.atan2(b * Math.sin(flex), a + b * Math.cos(flex))

  const pole = naturalPole(name, direction, body).applyAxisAngle(direction, swivel)
  const upperAim = direction.clone().multiplyScalar(Math.cos(lead)).addScaledVector(pole, Math.sin(lead)).normalize()
  const midAt = copy(root).addScaledVector(upperAim, a)
  const endAt = copy(root).addScaledVector(direction, distance)
  const lowerAim = endAt.clone().sub(midAt).normalize()

  // Turn each bone together with its hinge. The joint then always folds the way the mesh was built to,
  // and any roll the pose already had stays in place.
  const bend = vec().crossVectors(pole, direction)
  const hingeNow = hinge && finite(hinge) ? copy(hinge) : vec().crossVectors(upperNow, lowerNow)
  if (hingeNow.lengthSq() < 1e-10) {
    hingeNow.copy(naturalPole(name, upperNow, body)).cross(upperNow)
  }
  const turned = (now, aim, world) => boneFrame(aim, bend).multiply(boneFrame(now, hingeNow).invert()).multiply(world).normalize()
  const upperTo = turned(upperNow, upperAim, upperWorld)
  const lowerTo = turned(lowerNow, lowerAim, lowerWorld)
  const lowerParentTo = upperTo.clone().multiply(upperWorld.clone().invert()).multiply(lowerParentWorld)
  const local = (base, parent, world) => base.clone().invert().multiply(parent.clone().invert()).multiply(world).normalize()

  const upper = jointDegrees(local(upperBase, parentWorld, upperTo))
  const lower = jointDegrees(local(lowerBase, lowerParentTo, lowerTo))
  if (!upper || !lower) return null
  return {
    rotations: { [spec.upper]: upper, [spec.lower]: lower },
    mid: midAt, end: endAt, flex: MathUtils.radToDeg(flex), reached: Math.abs(distance - wanted) < 1e-6,
    upperWorld: upperTo, lowerWorld: lowerTo,
  }
}
export { solveTwoBoneLimbIK as solveTwoBoneIK }

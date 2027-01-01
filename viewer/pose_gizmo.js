/* Action-figure posing for the Scene Composer: joint handles and rotation rings, or
 * hands and feet to grab, in the 3D view, plus the panel with the same controls as plain numbers.
 * Neither part touches the scene. Every change goes back through a callback.
 */
import * as THREE from 'three'
import { LIMBS, limbSwivel, solveTwoBoneLimbIK } from './ik_solver.js'
import {
  HAND_GRIPS, POSABLE_JOINTS, cleanDegrees, findRigBone, jointDegrees, jointQuaternion, limbChain,
} from './poses.js'
import { el } from './ui_helpers.js'

const AXES = [['x', 0xff5d5d], ['y', 0x6fdc7a], ['z', 0x5c9dff]]
const GOLD = 0xf0a63c, BRIGHT = 0xffe9a8
const TEAL = 0x2fd6e0, TEAL_BRIGHT = 0xc9fdff

/**
 * Handles and rings for one posed actor.
 * `update(actor, joint, rotations, limb)` runs before every render. Pass null to put everything away.
 * A limb name shows the four hand and foot targets in place of the joints and rings.
 * `getCamera` returns the camera in use, perspective or orthographic.
 */
export function createPoseGizmo({
  world, getCamera, canvas, orbit, draw, onPick, onRotate, onRelease, onPickLimb, onSolve,
}) {
  const overlay = new THREE.Group()
  overlay.name = 'pose-gizmo'
  overlay.visible = false
  world.add(overlay)
  const flat = (color, opacity = 1) => new THREE.MeshBasicMaterial({
    color, opacity, transparent: true, depthTest: false, depthWrite: false, fog: false, toneMapped: false,
  })
  const ball = new THREE.SphereGeometry(1, 16, 12)
  const handles = POSABLE_JOINTS.map(({ name }) => {
    // The soft halo is also the click target. The solid dot marks the joint itself.
    const halo = new THREE.Mesh(ball, flat(GOLD, 0.28))
    const dot = new THREE.Mesh(ball, flat(GOLD))
    dot.scale.setScalar(0.55)
    halo.renderOrder = 20
    dot.renderOrder = 21
    halo.name = 'pose-handle-' + name
    halo.userData.joint = name
    halo.add(dot)
    overlay.add(halo)
    return { name, halo, dot, bone: null }
  })
  const targets = Object.entries(LIMBS).map(([name, { end }]) => {
    const halo = new THREE.Mesh(ball, flat(TEAL, 0.3))
    const dot = new THREE.Mesh(ball, flat(TEAL))
    dot.scale.setScalar(0.6)
    halo.renderOrder = 20
    dot.renderOrder = 21
    halo.material.blending = THREE.AdditiveBlending
    halo.name = 'ik-target-' + name
    halo.userData.limb = name
    halo.add(dot)
    overlay.add(halo)
    return { name, end, halo, dot, bone: null }
  })
  const rings = new THREE.Group()
  overlay.add(rings)
  const ringShape = new THREE.TorusGeometry(1, 0.014, 6, 72)
  const circles = AXES.map(([axis, color], i) => {
    const ring = new THREE.Mesh(ringShape, flat(color, 0.9))
    ring.renderOrder = 19
    if (axis === 'x') ring.rotation.y = Math.PI / 2
    if (axis === 'y') ring.rotation.x = -Math.PI / 2
    ring.name = 'pose-ring-' + axis
    rings.add(ring)
    return { ring, color, local: new THREE.Vector3().setComponent(i, 1) }
  })

  const ray = new THREE.Raycaster()
  const at = new THREE.Vector3()
  let actor = null, joint = null, limb = null, saved = {}, drag = null, hover = null, turns = 0

  const bone = name => handles.find(handle => handle.name === name)?.bone
  /** World metres covered by one screen pixel at a point. */
  function metresPerPixel(point) {
    const camera = getCamera()
    if (camera.isOrthographicCamera) return (camera.top - camera.bottom) / camera.zoom / (canvas.clientHeight || 1)
    const depth = Math.max(0.01, -point.clone().applyMatrix4(camera.matrixWorldInverse).z)
    return 2 * depth * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) / (canvas.clientHeight || 1)
  }
  function toScreen(point) {
    const { x, y } = point.clone().project(getCamera())
    return new THREE.Vector2((x + 1) * canvas.clientWidth / 2, (1 - y) * canvas.clientHeight / 2)
  }
  function aim(event) {
    const rect = canvas.getBoundingClientRect()
    const x = event.clientX - rect.left, y = event.clientY - rect.top
    ray.setFromCamera(new THREE.Vector2(2 * x / rect.width - 1, 1 - 2 * y / rect.height), getCamera())
    return new THREE.Vector2(x, y)
  }

  function update(nextActor, nextJoint, rotations = {}, nextLimb = null) {
    if (!limb !== !nextLimb) {
      stop()
      hover = null
    }
    limb = nextLimb
    if (actor !== nextActor) {
      stop()
      actor = nextActor
      hover = null
      for (const handle of handles) handle.bone = actor ? findRigBone(actor, handle.name) : null
      for (const target of targets) {
        const { upper, lower, end } = LIMBS[target.name]
        const bones = actor ? [upper, lower, end].map(name => findRigBone(actor, name)) : []
        target.bone = bones.length && bones.every(Boolean) ? bones[2] : null
      }
    }
    joint = nextJoint
    saved = rotations
    overlay.visible = !!actor
    if (!actor) return
    actor.updateWorldMatrix(true, true)
    getCamera().updateMatrixWorld()
    // Shrink the dots when the actor is far away so neighbouring joints stay apart.
    const [hips, neck] = [bone('Hips'), bone('Neck')]
    let size = 9
    if (hips && neck) {
      const torso = toScreen(hips.getWorldPosition(new THREE.Vector3())).distanceTo(toScreen(neck.getWorldPosition(at)))
      size = THREE.MathUtils.clamp(torso * 0.13, 5, 10)
    }
    for (const { name, halo, dot, bone: node } of targets) {
      halo.visible = !!limb && !!node
      if (!halo.visible) continue
      node.getWorldPosition(halo.position)
      const active = name === limb, lit = hover === name || drag?.limb === name
      halo.scale.setScalar(metresPerPixel(halo.position) * size * (lit ? 2.1 : active ? 1.85 : 1.6))
      for (const mesh of [halo, dot]) mesh.material.color.setHex(lit ? TEAL_BRIGHT : TEAL)
      halo.material.opacity = lit ? 0.65 : active ? 0.5 : 0.3
    }
    for (const { name, halo, dot, bone: node } of handles) {
      halo.visible = !limb && !!node
      if (!halo.visible) continue
      node.getWorldPosition(halo.position)
      const active = name === joint, lit = active || hover === name
      halo.scale.setScalar(metresPerPixel(halo.position) * size * (active ? 1.3 : 1))
      for (const mesh of [halo, dot]) mesh.material.color.setHex(lit ? BRIGHT : GOLD)
      halo.material.opacity = lit ? 0.5 : 0.28
    }
    const node = limb ? null : bone(joint)
    rings.visible = !!node
    if (!node) return overlay.updateMatrixWorld(true)
    node.getWorldPosition(rings.position)
    node.getWorldQuaternion(rings.quaternion)
    rings.scale.setScalar(metresPerPixel(rings.position) * 58)
    circles.forEach(({ ring, color }, i) => {
      const lit = drag ? drag.axis === i : hover === i
      ring.material.color.setHex(lit ? BRIGHT : color)
      ring.material.opacity = drag && !lit ? 0.25 : 0.9
    })
    overlay.updateMatrixWorld(true)
  }

  /** The ring drawn closest to the pointer. Measured on screen, so a ring seen edge-on cannot cover the others. */
  function nearestRing(pointer) {
    let best = null, reach = 9
    circles.forEach(({ ring }, axis) => {
      for (let i = 0; i < 96; i++) {
        const angle = i * Math.PI / 48
        const point = ring.localToWorld(new THREE.Vector3(Math.cos(angle), Math.sin(angle), 0))
        const off = toScreen(point).distanceTo(pointer)
        if (off < reach) {
          reach = off
          best = { axis, point }
        }
      }
    })
    return best
  }

  /** The dot whose centre is nearest the pointer, among those under it. */
  const nearest = dots => ray.intersectObjects(dots.map(dot => dot.halo), false)
    .map(({ object }) => ({ object, off: ray.ray.distanceToPoint(object.position) / object.scale.x }))
    .sort((a, b) => a.off - b.off)[0]?.object.userData

  /** What is under the pointer: a limb name, a joint name, a ring hit, or null. */
  function pick(pointer) {
    if (limb) {
      const found = nearest(targets.filter(target => target.bone))
      return found ? { limb: found.limb } : null
    }
    const near = nearest(handles.filter(h => h.bone && h.name !== joint))
    if (near) return { joint: near.joint }
    const ring = rings.visible && nearestRing(pointer)
    if (ring) return ring
    // The selected joint sits inside its own rings, so it is tested last.
    const own = handles.find(h => h.bone && h.name === joint)
    return own && ray.intersectObject(own.halo, false).length ? { joint } : null
  }

  function startTurn(event, pointer, { axis, point }) {
    const centre = rings.position.clone()
    const normal = circles[axis].local.clone().applyQuaternion(rings.quaternion).normalize()
    const arm = point.clone().sub(centre).projectOnPlane(normal).setLength(rings.scale.x)
    const facing = normal.dot(getCamera().position.clone().sub(centre).normalize())
    // A ring seen from the side follows its tangent on screen. One seen face-on follows the angle around its centre.
    const step = arm.clone().cross(normal).multiplyScalar(-0.01)
    const along = toScreen(centre.clone().add(arm).add(step)).sub(toScreen(centre.clone().add(arm))).multiplyScalar(100)
    const rate = Math.max(30, along.length())
    drag = {
      axis, joint, id: event.pointerId, key: 'pose-turn-' + ++turns, angle: 0, last: pointer,
      from: jointQuaternion(saved[joint] ?? [0, 0, 0]), local: circles[axis].local,
      round: Math.abs(facing) > 0.45 ? -Math.sign(facing) : 0,
      centre: toScreen(centre), along: along.normalize(), rate,
    }
    hold(event)
  }
  function hold(event) {
    drag.orbit = orbit.enabled
    orbit.enabled = false
    canvas.setPointerCapture(event.pointerId)
    canvas.dataset.drag = 'pose'
  }

  // Every step is solved from the pose at the press, so a drag out and back ends where it began.
  function startReach(event, pointer, name) {
    actor.updateWorldMatrix(true, true)
    const chain = limbChain(actor, name, saved)
    if (!chain) return
    drag = {
      limb: name, id: event.pointerId, key: 'ik-reach-' + ++turns, last: pointer, chain,
      target: chain.end.clone(), swivel: limbSwivel(chain),
      settle: 0.6 * (chain.root.distanceTo(chain.mid) + chain.mid.distanceTo(chain.end)),
    }
    hold(event)
  }
  /** A plain drag stays in the plane facing the camera. With Shift, up and down is height and sideways is depth. */
  function reach(event, pointer) {
    const { chain, target, last } = drag
    const metres = metresPerPixel(target)
    const x = (pointer.x - last.x) * metres, y = (last.y - pointer.y) * metres
    drag.last = pointer
    const facing = getCamera().getWorldQuaternion(new THREE.Quaternion())
    if (event.shiftKey) {
      const away = new THREE.Vector3(0, 0, -1).applyQuaternion(facing).setY(0)
      target.y += y
      // Straight overhead there is no level depth to push along.
      if (away.lengthSq() > 1e-4) target.addScaledVector(away.normalize(), x)
    } else target.add(new THREE.Vector3(x, y, 0).applyQuaternion(facing))
    // Ease from the elbow or knee direction the pose had into the natural one.
    const ease = 1 - THREE.MathUtils.smoothstep(target.distanceTo(chain.end), 0, drag.settle)
    const solved = solveTwoBoneLimbIK({ ...chain, target, swivel: drag.swivel * ease })
    if (solved) onSolve(drag.limb, solved.rotations, drag.key)
  }

  function stop() {
    if (!drag) return
    const { id, orbit: enabled } = drag
    drag = null
    orbit.enabled = enabled
    delete canvas.dataset.drag
    if (canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id)
    onRelease()
    draw()
  }

  canvas.addEventListener('pointerleave', () => {
    if (drag || hover === null) return
    hover = null
    canvas.style.cursor = ''
    draw()
  })
  canvas.addEventListener('pointermove', event => {
    if (!actor || !overlay.visible) return
    const pointer = aim(event)
    if (!drag) {
      if (event.buttons) return
      const found = pick(pointer)
      const next = found?.limb ?? found?.joint ?? found?.axis ?? null
      if (next === hover) return
      hover = next
      canvas.style.cursor = found ? 'pointer' : ''
      draw()
      return
    }
    if (event.pointerId !== drag.id) return
    if (drag.limb) return reach(event, pointer)
    if (drag.round) {
      const [a, b] = [drag.last, pointer].map(p => Math.atan2(p.y - drag.centre.y, p.x - drag.centre.x))
      drag.angle += drag.round * Math.atan2(Math.sin(b - a), Math.cos(b - a))
    } else drag.angle += pointer.clone().sub(drag.last).dot(drag.along) / drag.rate
    drag.last = pointer
    const turned = drag.from.clone().multiply(new THREE.Quaternion().setFromAxisAngle(drag.local, drag.angle))
    onRotate(drag.joint, jointDegrees(turned), drag.key)
  })
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    canvas.addEventListener(type, event => { if (event.pointerId === drag?.id) stop() })
  }

  return {
    overlay, handles, targets, update, stop,
    get dragging() { return !!drag },
    /** Returns true when the press landed on a handle or a ring, which then owns the pointer. */
    press(event) {
      if (!actor || !overlay.visible) return false
      const pointer = aim(event)
      const found = pick(pointer)
      if (!found) return false
      if (found.limb) {
        onPickLimb(found.limb)
        startReach(event, pointer, found.limb)
      } else if (found.joint) onPick(found.joint)
      else startTurn(event, pointer, found)
      draw()
      return true
    },
    rest() {
      hover = null
      canvas.style.cursor = ''
    },
  }
}

/** The posing controls. `sync` shows a state and the callbacks report what the user did. */
export function createPosePanel({
  onToggle, onPick, onRotate, onReset, onResetAll, onGrip, onSave, onDelete,
  onMode, onPickLimb, onResetLimb, onResetLimbs,
}) {
  const button = (text, className, click) => {
    const node = el('button', text, className)
    node.type = 'button'
    node.onclick = click
    return node
  }
  const field = (text, control) => {
    const label = el('label', null, 'field')
    label.append(el('span', text), control)
    return label
  }
  const root = el('section', null, 'pose-gizmo-panel')
  root.id = 'composer-pose-panel'
  root.setAttribute('aria-label', 'Joint posing')
  root.hidden = true

  const toggle = button('Pose Joints', 'btn-ghost pose-gizmo-toggle', () => onToggle())
  toggle.id = 'composer-pose-toggle'
  const note = el('small', null, 'pose-gizmo-note')
  const head = el('div', null, 'pose-gizmo-head')
  const switcher = el('div', null, 'ik-mode-switch')
  switcher.setAttribute('role', 'group')
  switcher.setAttribute('aria-label', 'Posing mode')
  const modes = [['fk', 'Fine-Tune Joints (FK)'], ['ik', 'Drag Limbs (IK)']].map(([mode, label]) => {
    const choice = button(label, 'ik-mode-btn', () => onMode(mode))
    choice.id = 'composer-pose-mode-' + mode
    choice.dataset.mode = mode
    switcher.append(choice)
    return choice
  })
  head.append(toggle, switcher, note)

  const joints = el('div', null, 'pose-gizmo-joints')
  joints.setAttribute('role', 'group')
  joints.setAttribute('aria-label', 'Joint')
  const chips = POSABLE_JOINTS.map(({ name, label }) => {
    const chip = button(label, 'btn-ghost pose-gizmo-joint', () => onPick(name))
    chip.dataset.joint = name
    joints.append(chip)
    return chip
  })

  const axes = el('div', null, 'pose-gizmo-axes form-grid')
  const inputs = AXES.map(([axis]) => {
    const input = el('input', null, 'pose-gizmo-axis')
    Object.assign(input, { type: 'number', min: -180, max: 180, step: 1, id: 'composer-pose-' + axis })
    input.onchange = () => {
      const degrees = cleanDegrees(inputs.map(other => other.value === '' ? NaN : Number(other.value)))
      if (degrees) onRotate(degrees)
      else show()
    }
    axes.append(field(axis.toUpperCase() + ' °', input))
    return input
  })

  const actions = el('div', null, 'pose-gizmo-actions')
  const reset = button('Reset Joint', 'btn-ghost', () => onReset())
  reset.id = 'composer-pose-reset'
  const resetAll = button('Reset All Joints', 'btn-ghost', () => onResetAll())
  resetAll.id = 'composer-pose-reset-all'
  actions.append(reset, resetAll)

  const limbPanel = el('div', null, 'ik-panel')
  limbPanel.id = 'composer-ik-panel'
  const limbRow = el('div', null, 'ik-limbs')
  limbRow.setAttribute('role', 'group')
  limbRow.setAttribute('aria-label', 'Limb')
  const limbChips = Object.entries(LIMBS).map(([name, { label }]) => {
    const chip = button(label, 'ik-limb', () => onPickLimb(name))
    chip.dataset.limb = name
    limbRow.append(chip)
    return chip
  })
  const resetLimb = button('Reset Limb', 'btn-ghost ik-reset', () => onResetLimb())
  resetLimb.id = 'composer-ik-reset'
  const resetLimbs = button('Reset All Limbs', 'btn-ghost ik-reset', () => onResetLimbs())
  resetLimbs.id = 'composer-ik-reset-all'
  const limbActions = el('div', null, 'ik-actions')
  limbActions.append(resetLimb, resetLimbs)
  limbPanel.append(limbRow, limbActions)

  const grips = el('div', null, 'pose-gizmo-grips')
  const hands = Object.fromEntries([['left', 'Left Hand'], ['right', 'Right Hand']].map(([side, label]) => {
    const select = el('select')
    select.id = 'composer-grip-' + side
    select.append(new Option('From pose', ''), ...Object.entries(HAND_GRIPS).map(([key, name]) => new Option(name, key)))
    select.onchange = () => onGrip(side, select.value || null)
    grips.append(field(label + ' Grip', select))
    return [side, select]
  }))

  const form = el('form', null, 'pose-gizmo-save form-grid')
  const title = el('input')
  Object.assign(title, { type: 'text', maxLength: 80, placeholder: 'Name this pose', id: 'composer-pose-title', autocomplete: 'off' })
  title.setAttribute('aria-label', 'Custom pose name')
  const save = el('button', 'Save Custom Pose', 'btn-ghost')
  save.type = 'submit'
  const remove = button('Delete Pose', 'btn-ghost', () => onDelete())
  remove.id = 'composer-pose-delete'
  form.append(title, save, remove)
  form.onsubmit = async event => {
    event.preventDefault()
    const name = title.value.trim()
    if (!name) return title.focus()
    save.disabled = true
    try { if (await onSave(name)) title.value = '' }
    finally { save.disabled = false }
  }

  const body = el('div', null, 'pose-gizmo-body')
  body.append(joints, axes, actions, limbPanel, grips, form)
  root.append(head, body)

  let state = {}
  function show() {
    const { active = false, joint, mode = 'fk', limb, rotations = {}, grips: held = {}, rig, custom } = state
    const grabbing = mode === 'ik'
    const known = rig?.joints
    toggle.setAttribute('aria-pressed', active)
    toggle.disabled = !known?.length
    note.textContent = known && !known.length ? 'This rig has no joints to pose'
      : active && grabbing ? 'Drag a teal hand or foot · Shift + drag for height and depth · Esc to finish'
      : active ? 'Click a gold dot, then drag a ring · Esc to finish' : 'Turn on to drag joints in the 3D view'
    for (const chip of chips) {
      const { joint: name } = chip.dataset
      chip.disabled = !!known && !known.includes(name)
      chip.setAttribute('aria-pressed', name === joint)
      chip.classList.toggle('is-posed', !!rotations[name])
    }
    for (const choice of modes) {
      choice.setAttribute('aria-pressed', choice.dataset.mode === mode)
      choice.disabled = choice.dataset.mode === 'ik' ? !rig?.limbs?.length : !known?.length
    }
    joints.hidden = axes.hidden = actions.hidden = grabbing
    limbPanel.hidden = !grabbing
    const isPosed = name => [LIMBS[name].upper, LIMBS[name].lower, LIMBS[name].end].some(bone => rotations[bone])
    for (const chip of limbChips) {
      const { limb: name } = chip.dataset
      chip.disabled = !!rig && !rig.limbs?.includes(name)
      chip.setAttribute('aria-pressed', name === limb)
      chip.classList.toggle('is-posed', isPosed(name))
    }
    resetLimb.disabled = !limb || !isPosed(limb)
    resetLimbs.disabled = !Object.keys(LIMBS).some(isPosed)
    const usable = !known || known.includes(joint)
    inputs.forEach((input, i) => {
      input.value = rotations[joint]?.[i] ?? 0
      input.disabled = !usable
    })
    reset.disabled = !rotations[joint]
    resetAll.disabled = !Object.keys(rotations).length
    for (const [side, select] of Object.entries(hands)) {
      select.value = held[side] ?? ''
      select.disabled = !!rig && !rig.grips?.[side]
    }
    remove.hidden = !custom
  }
  return {
    root,
    sync(next) { state = next; show() },
  }
}

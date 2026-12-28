/* Live color tint, shared by the 3D Studio and the Scene Composer.
 * A tint recolors cloned materials. The loaded GLB materials are never changed,
 * so every other copy of the prop, and Reset, keep the original finish.
 */
import { Color } from 'three'
import { el } from './ui_helpers.js'

export const defaultStrength = 0.9
export const swatches = [
  ['Warm Brass', '#c08a3e'], ['Rain Teal', '#1f7a80'], ['Crimson', '#b3202c'], ['Midnight Navy', '#1d2f5f'],
  ['Slate Charcoal', '#4a5058'], ['Taxi Gold', '#f2b01e'], ['Emerald', '#1f8a52'],
]

export const isTint = value => typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value)
export const isStrength = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1

/** Drop tint fields that the server would refuse, so a pack template cannot put them on the page. */
export function cleanTint(item) {
  if ('tint' in item && !isTint(item.tint)) delete item.tint
  if ('tint_strength' in item && !isStrength(item.tint_strength)) delete item.tint_strength
  return item
}

/** Mirrors tinted_rgb in stage/compose_scene.py: linear RGB in, linear RGB out.
 * The target keeps the brightness of the original, so rubber stays dark and chrome stays bright. */
export function tintedColor(base, hex, strength) {
  const shade = Math.max(base.r, base.g, base.b, 0) ** 0.6
  return base.clone().lerp(new Color(hex).multiplyScalar(shade), Math.min(1, Math.max(0, strength)))
}

/** Tinted stand-ins for the materials of one placed model. */
export function createTinter() {
  const originals = new WeakMap()
  let copies = new Map()
  let current = null

  function tinted(material) {
    if (!current || !material?.color) return material
    let copy = copies.get(material)
    if (!copy) copies.set(material, copy = material.clone())
    copy.color.copy(tintedColor(material.color, current.tint, current.strength))
    return copy
  }
  const swap = material => Array.isArray(material) ? material.map(tinted) : tinted(material)
  return {
    set(tint, strength = defaultStrength) {
      current = isTint(tint) && isStrength(strength) && strength > 0 ? { tint, strength } : null
      if (!current) this.dispose()
    },
    material: swap,
    apply(root) {
      root.traverse(mesh => {
        if (!mesh.isMesh) return
        if (!originals.has(mesh)) originals.set(mesh, mesh.material)
        mesh.material = swap(originals.get(mesh))
      })
    },
    // Textures belong to the originals, so only the cloned materials are freed.
    dispose() {
      for (const copy of copies.values()) copy.dispose()
      copies = new Map()
    },
  }
}

/** Swatches, a color picker and a strength slider. `change(tint, strength, gesture)` gets null for Original. */
export function createTintControl(holder, change) {
  let tint = null
  let strength = defaultStrength
  const row = el('div', null, 'tint-swatches')
  row.setAttribute('role', 'group')
  row.setAttribute('aria-label', 'Color tint')
  const buttons = [['Original', null], ...swatches].map(([name, color]) => {
    const button = el('button', null, 'tint-swatch' + (color ? '' : ' original'))
    button.type = 'button'
    button.title = color ? name : 'Original color (reset)'
    button.setAttribute('aria-label', button.title)
    button.dataset.tint = color ?? ''
    if (color) button.style.setProperty('--swatch', color)
    button.onclick = () => update(color, strength)
    return button
  })
  const picker = el('input')
  picker.type = 'color'
  picker.title = 'Pick any color'
  picker.setAttribute('aria-label', 'Custom tint color')
  picker.oninput = () => update(picker.value, strength, 'tint')
  row.append(...buttons, picker)

  const slider = el('input')
  slider.type = 'range'
  slider.min = 0
  slider.max = 1
  slider.step = 0.05
  slider.setAttribute('aria-label', 'Tint strength')
  slider.oninput = () => update(tint, Number(slider.value), 'tint-strength')
  const field = el('label', null, 'tint-strength')
  field.append(el('span', 'Subtle'), slider, el('span', 'Full'))
  holder.replaceChildren(row, field)

  function update(nextTint, nextStrength, gesture) {
    sync(nextTint, nextStrength)
    change(tint, strength, gesture)
  }
  function sync(nextTint, nextStrength) {
    tint = isTint(nextTint) ? nextTint.toLowerCase() : null
    strength = isStrength(nextStrength) ? nextStrength : defaultStrength
    for (const button of buttons) button.setAttribute('aria-pressed', button.dataset.tint === (tint ?? ''))
    picker.value = tint ?? '#c08a3e'
    slider.value = strength
    slider.disabled = !tint
    field.classList.toggle('off', !tint)
  }
  sync(null)
  return { sync }
}

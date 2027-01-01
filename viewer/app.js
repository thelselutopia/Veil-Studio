import { createViewport } from './viewport.js'
import { initPipeline } from './pipeline.js'
import { initComposer } from './composer.js'
import { initHome } from './home.js'
import { dailyId, initPlugins } from './plugins_api.js'
import { initProjects } from './projects.js'
import { initPacks } from './packs_ui.js'
import { initPackBuilder } from './pack_builder_ui.js'
import { initSettings } from './settings_ui.js'
import {
  api, castGroup, collectionIndex, confirmDialog, createCapabilities, createProviders, el, icon, isCast, isImport, loadManifest,
  normalizeManifest, onShelf, post, relativeUrl, shelves, titleCase,
} from './ui_helpers.js'
import { createTintControl } from './tint.js'

const $ = id => document.getElementById(id)
const compact = matchMedia('(max-width: 1120px)')
const number = new Intl.NumberFormat('en-US', { maximumFractionDigits: 4 })
const padded = n => String(n).padStart(2, '0')
const preview = $('preview')
const paper = $('paper')
const drawing = $('drawing')
let manifest, viewport, catalog, packs, pipeline, composer, collections, packManager, home, plugins
const capabilities = createCapabilities()
const providers = createProviders()
let settings
let currentRoom, currentMode = 'home', studioMode = 'props'
let shelfShown = 'props'
let toastTimer

function message(text) {
  clearTimeout(toastTimer)
  $('toast').textContent = text
  $('toast').hidden = false
  // Shown as a popover, so it also sits above an open window.
  if ($('toast').matches(':popover-open')) $('toast').hidePopover()
  $('toast').showPopover()
  toastTimer = setTimeout(() => {
    $('toast').hidePopover()
    $('toast').hidden = true
  }, Math.max(2000, 45 * text.length))
}

function press(button, on) {
  button.setAttribute('aria-pressed', on)
  return on
}

function selectOne(group, button) {
  for (const child of group.children) press(child, child === button)
}

function tabs(group, change) {
  const buttons = [...group.children]
  buttons.forEach((button, i) => {
    button.tabIndex = button.getAttribute('aria-selected') === 'true' ? 0 : -1
    button.onclick = () => {
      for (const tab of buttons) {
        tab.setAttribute('aria-selected', button === tab)
        tab.tabIndex = button === tab ? 0 : -1
        $(tab.getAttribute('aria-controls')).hidden = button !== tab
      }
      change(button.getAttribute('aria-controls'))
    }
    button.onkeydown = e => {
      const index = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: buttons.length - 1 }[e.key]
      if (index == null) return
      e.preventDefault()
      e.stopPropagation()
      const other = buttons[(index + buttons.length) % buttons.length]
      other.focus()
      other.click()
    }
  })
}

function initCategoryScroll() {
  const bar = $('studio-cats'), prev = $('studio-cats-prev'), next = $('studio-cats-next')
  const active = () => $('asset-filters').hidden ? $('material-filters') : $('asset-filters')
  const behavior = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'
  function update() {
    const strip = active()
    // Compare with the full bar so the arrows never cause their own overflow.
    prev.hidden = next.hidden = strip.scrollWidth <= bar.clientWidth
    prev.disabled = strip.scrollLeft <= 0
    next.disabled = strip.scrollLeft + strip.clientWidth >= strip.scrollWidth - 1
  }
  for (const [button, direction] of [[prev, -1], [next, 1]]) {
    button.onclick = event => {
      const strip = active()
      strip.scrollBy({ left: direction * (event.shiftKey ? strip.scrollWidth : 280), behavior })
    }
  }
  const observer = new ResizeObserver(update)
  observer.observe(bar)
  for (const strip of bar.querySelectorAll('.filters')) {
    observer.observe(strip)
    new MutationObserver(update).observe(strip, { childList: true, attributes: true, attributeFilter: ['hidden'] })
    strip.addEventListener('scroll', update)
    strip.addEventListener('wheel', event => {
      if (event.ctrlKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return
      const end = strip.scrollWidth - strip.clientWidth
      if (event.deltaY < 0 ? strip.scrollLeft <= 0 : strip.scrollLeft >= end - 1) return
      event.preventDefault()
      const unit = event.deltaMode === 1 ? 18 : event.deltaMode === 2 ? strip.clientWidth : 1
      strip.scrollBy({ left: event.deltaY * unit, behavior })
    }, { passive: false })
  }
}
initCategoryScroll()

function filters(group, options, choose) {
  group.replaceChildren()
  for (const [key, label] of options) {
    const button = el('button', label)
    button.dataset.key = key
    button.onclick = () => choose(key)
    group.append(button)
  }
}

function highlight(group, key) {
  const active = [...group.children].find(button => button.dataset.key === key)
  selectOne(group, active)
  active?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}

// Remove only the pale graded Sculta backdrop in the small navigation images.
// Keep full-size prop sheets and Blender renders exactly as authored.
function thumbnail(url, cutout = false) {
  const frame = el('span', null, 'thumb')
  const img = new Image()
  img.alt = ''
  img.loading = 'lazy'
  img.decoding = 'async'
  if (cutout) img.onload = () => {
    const canvas = el('canvas')
    const size = canvas.width = canvas.height = 192
    const ctx = canvas.getContext('2d')
    ctx.drawImage(img, 0, 0, size, size)
    const pixels = ctx.getImageData(0, 0, size, size)
    const data = pixels.data
    for (let y = 0; y < size; y++) {
      const row = 4 * size * y
      for (let x = 0; x < size; x++) {
        const i = row + 4 * x
        const diff = Math.max(Math.abs(data[i] - data[row]),
          Math.abs(data[i + 1] - data[row + 1]), Math.abs(data[i + 2] - data[row + 2]))
        if (diff < 18 || (y < 9 && x < 12)) data[i + 3] = 0
      }
    }
    ctx.putImageData(pixels, 0, 0)
    frame.replaceChildren(canvas)
  }
  if (url) img.src = url
  frame.append(url ? img : icon('cube'))
  return frame
}

function card(record, label, thumb) {
  const button = el('button', null, 'item')
  const name = el('span')
  name.append(el('strong', record.title), el('small', label))
  button.append(thumb, name)
  return button
}

// Reuse the same thumbnail nodes as the user types or switches categories.
// `shelf()` returns the filter options and the items to browse, so one library can hold props and cast.
function library(items, group, shelf, list, count, makeCard, matches, inspect) {
  let current, visible = [], category = 'all'
  const buttons = new Map(items.map(item => {
    const node = makeCard(item)
    node.onclick = () => select(item)
    return [item, node]
  }))

  function select(item) {
    buttons.get(current)?.removeAttribute('aria-current')
    const button = buttons.get(item)
    if (!button) return
    button.setAttribute('aria-current', 'true')
    button.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    const changed = item !== current
    current = item
    inspect(item, visible.indexOf(item), visible.length, changed)
  }

  function filter(key = category, preferred = current) {
    const { options, pool } = shelf()
    category = options.some(([option]) => option === key) ? key : 'all'
    filters(group, options, choice => filter(choice))
    highlight(group, category)
    visible = pool.filter(item => matches(item, category))
    list.replaceChildren(...visible.map(item => buttons.get(item)))
    count.textContent = visible.length + ' / ' + pool.length
    if (list === $('results')) {
      $('empty').hidden = !!visible.length || !pool.length
      $('cast-empty').hidden = !!pool.length || shelfShown !== 'cast'
      $('props-empty').hidden = !!pool.length || shelfShown !== 'props'
      $('previous').disabled = $('next-asset').disabled = visible.length < 2
      if (!visible.length) $('position').textContent = current ? 'No matches • Last selection' : ''
    }
    select(visible.includes(preferred) ? preferred : visible[0])
  }

  return {
    filter,
    get place() { return { category, slug: current?.slug } },
    // Return to the same shelf and item after the catalog is rebuilt.
    restore(place) { filter(place?.category, items.find(item => item.slug === place?.slug)) },
    step(delta) {
      if (visible.length > 1) select(visible[(visible.indexOf(current) + delta + visible.length) % visible.length])
    },
  }
}

function fileRow(path, url, symbol) {
  const row = el('div', null, 'file')
  const name = path.split('/').pop()
  const link = el(url ? 'a' : 'span')
  if (url) {
    link.href = url
    link.download = name
    link.title = 'Download ' + path
  } else link.title = path
  const dot = name.lastIndexOf('.')
  const basename = symbol === 'folder' || dot < 1 ? name : name.slice(0, dot)
  const filename = el('span')
  filename.append(el('span', basename), symbol === 'folder' ? '/' : name.slice(basename.length))
  link.append(icon(symbol), filename)
  const copy = el('button', null, 'icon')
  copy.title = 'Copy ' + path
  copy.setAttribute('aria-label', 'Copy path to ' + name)
  copy.append(icon('copy'))
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(path)
      copy.replaceChildren(icon('check'))
      setTimeout(() => copy.replaceChildren(icon('copy')), 1600)
      message('Copied ' + path)
    } catch {
      window.prompt('Copy this repository-relative path', path)
    }
  }
  row.append(link, copy)
  return row
}

function imageButton(url, title, caption = '') {
  const button = el('button', null, 'picture')
  const image = new Image()
  image.alt = title
  image.src = url
  image.loading = 'lazy'
  button.title = 'Enlarge ' + title
  button.append(image)
  const label = el('span', caption)
  label.append(icon('zoom'))
  button.append(label)
  button.onclick = () => showImage(url, title)
  return button
}

function metrics(node, values) {
  node.replaceChildren()
  for (const [key, value] of Object.entries(values)) {
    const pair = el('div')
    pair.append(el('dt', key), el('dd', Number.isFinite(value) ? number.format(value) : '—'))
    node.append(pair)
  }
}

// A live look only. Tints last until the page is reloaded and never touch the GLB.
const tints = new Map()
const tintControl = createTintControl($('studio-tint'), (tint, strength) => {
  const { slug } = catalog.place
  if (tint) tints.set(slug, { tint, strength })
  else tints.delete(slug)
  viewport?.tint(tint, strength)
})

// The 3D viewer starts the first time its workspace is opened, so Home appears without waiting for it.
let viewportTried = false, waiting = null
function startViewport() {
  if (viewportTried) return
  viewportTried = true
  try {
    viewport = createViewport($('model'), $('compass'))
  } catch (error) {
    console.warn('WebGL initialization failed', error)
    document.querySelector('.toolbar').hidden = true
    document.querySelector('.gesture').hidden = true
    $('compass').setAttribute('hidden', '')
  }
  if (!waiting) return
  const saved = tints.get(waiting.slug)
  viewport?.tint(saved?.tint, saved?.strength)
  loadModel(waiting)
  waiting = null
}

let selection = 0
async function loadModel(asset) {
  if (!viewportTried) {
    waiting = asset
    return
  }
  const id = ++selection
  const status = $('status')
  $('model').hidden = false
  $('fallback').hidden = true
  status.textContent = 'Loading model…'
  status.hidden = false
  if (viewport) {
    try {
      await viewport.load(asset)
      if (id === selection) status.hidden = true
      return
    } catch (error) {
      if (id !== selection) return
      console.warn('Could not display ' + asset.slug, error)
    }
  }
  if (asset.urls.iso_png) $('fallback').src = asset.urls.iso_png
  else $('fallback').removeAttribute('src')
  $('fallback').alt = asset.title
  $('fallback').hidden = false
  status.textContent = viewport ? 'GLB unavailable • Isometric view' : 'WebGL 2 unavailable • Isometric view'
}

/** The catalog no longer has the item on show, for example because its pack was turned off. */
function clearAsset() {
  selection++
  waiting = null
  $('inspector').classList.add('vacant')
  $('model').hidden = $('fallback').hidden = true
  $('position').textContent = ''
  $('asset-title').textContent = 'Nothing selected'
  $('status').textContent = manifest.assets.length ? 'Nothing on this shelf' : 'No assets loaded'
  $('status').hidden = false
}

function clearMaterial() {
  $('material-title').textContent = 'Nothing selected'
  for (const id of ['resolution', 'material-summary', 'material-sheet', 'maps', 'material-files']) $(id).replaceChildren()
  $('material-remove').hidden = true
}

async function removeImport(kind, record) {
  if (!await confirmDialog({
    title: 'Remove import?',
    body: `“${record.title}” will be deleted from this project. Saved scenes that use it will show a placeholder instead.`,
    confirm: 'Remove Import', cancel: 'Keep It', danger: true,
  })) return
  try {
    await post('imports/delete', { kind, slug: record.slug })
    await refreshStudio()
    message('Removed ' + record.title)
  } catch (error) { message('Could not remove it: ' + error.message) }
}

function inspectAsset(asset, index, count, changed) {
  $('position').textContent = collections.label(asset.collection) + '  /  ' + padded(index + 1) + ' of ' + padded(count)
  if (!changed) return
  $('inspector').classList.remove('vacant')
  $('asset-title').textContent = asset.title
  $('asset-remove').hidden = !isImport(asset)
  $('asset-remove-button').onclick = () => removeImport([asset.collection, asset.category].includes('cast') ? 'cast' : 'prop', asset)
  $('source').textContent = asset.rigged ? 'Rigged GLB' : asset.source === 'sculta' ? 'Sculta' : asset.source === 'import' ? 'Imported GLB' : 'Blender'
  $('asset-pack').hidden = manifest.packs.length < 2
  $('asset-pack').textContent = manifest.packs.find(pack => pack.id === asset.pack_id)?.title || asset.pack_id || 'Core'
  $('quality').hidden = !asset.watertight
  $('quality').replaceChildren(icon('check'), 'Watertight')
  $('summary').textContent = asset.summary
  const [x, y, z] = asset.dimensions_m || []
  metrics($('dimensions'), { 'X · Width': x, 'Y · Depth': y, 'Z · Height': z })
  metrics($('geometry'), { Parts: asset.part_count, Vertices: asset.vertex_count, Faces: asset.face_count })
  $('size').textContent = asset.glb_bytes ? 'GLB · ' + (asset.glb_bytes / 1048576).toFixed(1) + ' MiB' : ''
  const { files, urls } = asset
  const { quad_png, iso_png } = urls
  $('files').replaceChildren(...[['glb', 'cube'], ['blend', 'layers'], ['sculta', 'code'], ['blueprint_svg', 'download']]
    .filter(([key]) => urls[key])
    .map(([key, symbol]) => fileRow(files[key] || urls[key].replace(/^(\.\.?\/)+/, ''), urls[key], symbol)))
  $('quick-sheet').replaceChildren()
  if (quad_png) {
    const button = el('button', null, 'quick')
    button.append(el('h3', '4-View Prop Sheet'), icon('next'))
    button.onclick = () => { $('sheet-tab').click(); $('sheet-tab').focus() }
    const strip = el('button', null, 'strip')
    strip.setAttribute('aria-label', 'Enlarge 4-View Prop Sheet')
    strip.onclick = () => showImage(quad_png, asset.title + ' • 4-View Prop Sheet')
    for (const position of ['left top', 'right top', 'left bottom', 'right bottom']) {
      const view = el('span')
      view.style.backgroundImage = 'url("' + quad_png.replace(/["\n\r]/g, encodeURIComponent) + '")'
      view.style.backgroundPosition = position
      strip.append(view)
    }
    $('quick-sheet').append(button, strip)
  }
  $('sheets').replaceChildren()
  for (const [url, label] of [[quad_png, '4-View Prop Sheet'], [iso_png, 'Isometric']]) {
    if (!url) continue
    const section = el('section')
    section.append(el('h3', label), imageButton(url, asset.title + ' • ' + label))
    $('sheets').append(section)
  }
  const saved = tints.get(asset.slug)
  tintControl.sync(saved?.tint, saved?.strength)
  viewport?.tint(saved?.tint, saved?.strength)
  document.querySelector('.panel-scroll').scrollTop = 0
  loadModel(asset)
}

function inspectMaterial(pack) {
  $('material-title').textContent = pack.title
  $('material-remove').hidden = !isImport(pack)
  $('material-remove-button').onclick = () => removeImport('material', pack)
  $('resolution').textContent = titleCase(pack.category) +
    (pack.resolution ? '  /  ' + pack.resolution + ' × ' + pack.resolution + ' px' : '')
  $('material-summary').textContent = pack.summary
  const sheet = pack.urls.sheet_png || pack.urls.maps.albedo
  $('material-sheet').replaceChildren(...sheet ? [imageButton(sheet, pack.title + ' • Patina sheet')] : [])
  $('maps').replaceChildren()
  for (const key of ['albedo', 'normal', 'roughness', 'metallic', 'height', 'ao']) {
    const label = key === 'ao' ? 'AO' : titleCase(key)
    if (pack.urls.maps[key]) $('maps').append(imageButton(pack.urls.maps[key], pack.title + ' • ' + label, label))
  }
  $('material-files').replaceChildren(fileRow(pack.folder, null, 'folder'))
  if (pack.urls.pat_file) $('material-files').append(fileRow(pack.pat_file || pack.slug + '.pat', pack.urls.pat_file, 'code'))
  $('materials').querySelector('.details').scrollTop = 0
}

function selectRoom(key) {
  const { presets } = manifest.stage
  currentRoom = Math.max(0, presets.findIndex(room => room.slug === key))
  const room = presets[currentRoom]
  if (!room) {
    $('room-title').textContent = 'No soundstage presets'
    $('room-position').textContent = ''
    $('render').replaceChildren()
    $('finishes').textContent = 'No finishes recorded.'
    return
  }
  key = room.slug
  highlight($('room-filters'), key)
  $('room-position').textContent = 'Soundstage  /  ' + padded(currentRoom + 1) + ' of ' + padded(presets.length)
  $('room-title').textContent = room.title
  if (room.render_url) {
    $('render').replaceChildren(imageButton(room.render_url, room.title + ' • Soundstage'))
  } else {
    const notice = el('div', null, 'empty')
    notice.append(icon('film'), el('strong', titleCase(key) + ' render pending'),
      el('p', 'Use Render Custom Still to make one, or add this file and rescan packs in the Engine Room.'),
      el('code', 'stage/renders/preset_' + key + '.png'))
    $('render').replaceChildren(notice)
  }
  $('finishes').replaceChildren()
  const slotsByMaterial = new Map()
  for (const [slot, slug] of Object.entries(room.materials)) {
    if (!slotsByMaterial.has(slug)) slotsByMaterial.set(slug, [])
    slotsByMaterial.get(slug).push(slot)
  }
  for (const [slug, slots] of slotsByMaterial) {
    const pack = manifest.materials.find(item => item.slug === slug)
    if (!pack) continue
    const button = card(pack, slots.join(' + '), thumbnail(pack.urls.maps.albedo))
    button.title = 'Inspect ' + pack.title
    button.onclick = () => {
      browseMaterials(pack)
    }
    $('finishes').append(button)
  }
  if (!$('finishes').childElementCount) $('finishes').textContent = 'No finishes recorded.'
  pipeline?.syncStageSlots(room)
}

// Scale in native image pixels so 1:1 and fit are independent of window size.
let scale, drag
function fitScale() {
  return Math.min(paper.clientWidth / drawing.naturalWidth, paper.clientHeight / drawing.naturalHeight)
}

function zoom(next, x = paper.clientWidth / 2, y = paper.clientHeight / 2) {
  if (!preview.open || !drawing.naturalWidth) return
  const rect = drawing.getBoundingClientRect()
  const page = paper.getBoundingClientRect()
  const u = (x + page.left - rect.left) / rect.width
  const v = (y + page.top - rect.top) / rect.height
  const min = Math.min(1, fitScale())
  const max = Math.max(8, fitScale() * 4)
  scale = Math.min(max, Math.max(min, next))
  drawing.style.width = Math.floor(drawing.naturalWidth * scale) + 'px'
  paper.scrollTo(u * drawing.clientWidth - x, v * drawing.clientHeight - y)
  paper.classList.toggle('zoomed', scale > fitScale())
  $('fit').textContent = Math.abs(scale - fitScale()) < 0.001 ? 'Fit' : Math.round(scale * 100) + '%'
  $('smaller').disabled = scale <= min
  $('larger').disabled = scale >= max
}

function showImage(path, title) {
  $('image-title').textContent = drawing.alt = title
  drawing.onload = () => { zoom(fitScale()); paper.scrollTo(0, 0) }
  drawing.src = $('save').href = relativeUrl(path)
  preview.showModal()
}

const videoPreview = $('video-preview')
const previewVideo = $('preview-video')
function showVideo(path, title) {
  $('video-preview-title').textContent = title
  const url = relativeUrl(path)
  $('video-save').href = url
  previewVideo.src = url
  videoPreview.showModal()
  previewVideo.play().catch(() => {})
}
videoPreview.onclose = () => {
  previewVideo.pause()
  previewVideo.removeAttribute('src')
  previewVideo.load()
}

$('fit').onclick = () => zoom(fitScale())
$('actual').onclick = () => zoom(1)
$('smaller').onclick = () => zoom(scale / 1.5)
$('larger').onclick = () => zoom(scale * 1.5)
paper.onwheel = event => {
  event.preventDefault()
  const rect = paper.getBoundingClientRect()
  zoom(scale * Math.exp(-event.deltaY * 0.0015), event.clientX - rect.left, event.clientY - rect.top)
}
paper.onpointerdown = event => {
  if (event.button || event.target !== drawing) return
  drag = { x: event.clientX, y: event.clientY, left: paper.scrollLeft, top: paper.scrollTop }
  paper.setPointerCapture(event.pointerId)
}
paper.onpointermove = event => {
  if (!drag || event.pointerType === 'touch') return
  paper.scrollTo(drag.left + drag.x - event.clientX, drag.top + drag.y - event.clientY)
}
paper.onpointerup = event => {
  if (drag && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 5) {
    const rect = paper.getBoundingClientRect()
    zoom(scale > fitScale() ? fitScale() : Math.max(1, fitScale() * 2), event.clientX - rect.left, event.clientY - rect.top)
  }
  drag = null
}
paper.onpointercancel = () => { drag = null }
preview.onclose = () => { drawing.removeAttribute('src'); drag = null }
window.addEventListener('resize', () => { if (preview.open) zoom(fitScale()) })
for (const dialog of [$('help'), preview, $('primer'), videoPreview, $('confirm-delete'), $('engine-room'),
  $('projects-dialog'), $('import-dialog'), $('packs-dialog'), $('pack-builder-dialog'), $('settings-dialog')]) {
  dialog.querySelector('[data-close]').onclick = () => dialog.close()
  dialog.onclick = event => { if (event.target === dialog) dialog.close() }
}

function panel(open, focus = true) {
  $('inspector').hidden = !open
  $('open-panel').hidden = open
  if (focus) (open ? $('close-panel') : $('open-panel')).focus()
}

function expand(on) {
  const button = $('expand-view')
  $('studio').classList.toggle('expanded', on)
  button.replaceChildren(icon(on ? 'contract' : 'expand'))
  const label = on ? 'Restore panels' : 'Expand viewport'
  button.setAttribute('aria-label', label)
  button.title = label + ' (F)'
  press(button, on)
}

/** Switch the 3D Studio between its props, cast and materials shelves. */
const picks = {}
function showLibrary(mode) {
  const materials = mode === 'materials'
  picks[shelfShown] = catalog.place
  const changed = !materials && mode !== shelfShown
  studioMode = mode
  $('studio-import').title = { props: 'Import your own 3D prop', cast: 'Import your own character', materials: 'Import your own material' }[mode]
  for (const button of $('studio-modes').children) press(button, button.dataset.mode === mode)
  $('assets').hidden = $('asset-filters').hidden = materials
  $('materials').hidden = $('material-filters').hidden = !materials
  if (currentMode === 'studio' && !materials) startViewport()
  viewport?.show(currentMode === 'studio' && !materials)
  if (materials) return expand(false)
  $('library-title').textContent = mode === 'cast' ? 'Cast library' : 'Prop library'
  $('query').placeholder = mode === 'cast' ? 'Search cast…' : 'Search props…'
  if (!changed) return
  shelfShown = mode
  $('query').value = ''
  catalog.restore(picks[mode])
}

function browseMaterials(pack) {
  switchTab('studio')
  showLibrary('materials')
  if (pack) packs.filter('all', pack)
  $('studio-modes').querySelector('[data-mode=materials]').focus()
}

function step(delta) {
  if (currentMode === 'studio') (studioMode === 'materials' ? packs : catalog).step(delta)
  if (currentMode === 'stage') {
    const { presets } = manifest.stage
    if (presets.length) selectRoom(presets[(currentRoom + delta + presets.length) % presets.length].slug)
  }
}

const workspaceTabs = () => [...document.querySelectorAll('header nav [role=tab]')]

/** Open a workspace: home, composer, studio, stage, pipeline, or plugin-<id>. */
function switchTab(id) {
  // The soundstage belongs to 3D Studio, so its button sits there and the top bar shows 3D Studio.
  const all = [...workspaceTabs(), $('tab-stage')]
  const target = all.find(tab => tab.dataset.tab === id)
  if (!target) return
  for (const tab of all) {
    const on = tab === target || id === 'stage' && tab === $('tab-studio')
    tab.setAttribute('aria-selected', on)
    tab.tabIndex = on || tab === $('tab-stage') ? 0 : -1
    $(tab.getAttribute('aria-controls')).hidden = tab !== target
  }
  currentMode = id
  if (id === 'studio' && studioMode !== 'materials') startViewport()
  viewport?.show(id === 'studio' && studioMode !== 'materials')
  expand(false)
  if (compact.matches) panel(false, false)
  if (id === 'home') home?.refresh()
  if (id === 'pipeline') pipeline?.onTabOpen()
  if (id === 'composer') {
    composer ??= initComposer({
      $, card, thumbnail, message, manifest, capabilities, showImage, browseMaterials,
      getCollections: () => collections,
      sendToPipeline(fileId) {
        switchTab('pipeline')
        pipeline?.sendToRelight(fileId)
      },
    })
    composer.onTabOpen()
  }
  if (id.startsWith('plugin-')) plugins?.open(id)
}

function workspaceKeys(event) {
  const buttons = workspaceTabs()
  const i = buttons.indexOf(event.target.closest('[role=tab]'))
  const index = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: buttons.length - 1 }[event.key]
  if (i < 0 || index == null) return
  event.preventDefault()
  event.stopPropagation()
  const other = buttons[(index + buttons.length) % buttons.length]
  other.focus()
  switchTab(other.dataset.tab)
}

/** Lay an imported battlemap on the Scene Composer floor. Composer listens for this event. */
function showBattlemap(battlemap) {
  switchTab('composer')
  window.dispatchEvent(new CustomEvent('veil:battlemap-selected', { detail: battlemap }))
}

/** Bring one finished file into view on Pipeline Desk. Its cards arrive a moment after the desk opens. */
let finding = 0
function openDaily(file) {
  const mine = ++finding
  switchTab('pipeline')
  $('dailies-filters').querySelector('[data-filter=all]')?.click()
  const until = Date.now() + 4000
  let shown = null, since = 0
  const look = () => {
    if (mine !== finding || currentMode !== 'pipeline') return
    const card = [...$('dailies-grid').children].find(node => dailyId(node) === file.id)
    // The desk redraws its cards once the file list arrives, so a new card is pointed out again.
    if (card && card !== shown) {
      shown = card
      since = Date.now()
      card.scrollIntoView({ block: 'center' })
      card.classList.add('card-flash')
      card.querySelector('button, audio')?.focus({ preventScroll: true })
    }
    if (Date.now() < until && !(shown && Date.now() - since > 1200)) setTimeout(look, 100)
    else shown?.classList.remove('card-flash')
  }
  look()
}

function controls() {
  const nav = document.querySelector('header nav')
  nav.onclick = event => {
    const tab = event.target.closest('[role=tab]')
    if (tab) switchTab(tab.dataset.tab)
  }
  nav.onkeydown = workspaceKeys
  $('tab-stage').onclick = () => switchTab('stage')
  $('stage-back').onclick = () => {
    switchTab('studio')
    $('tab-stage').focus()
  }
  tabs(document.querySelector('#inspector [role=tablist]'), () => {
    document.querySelector('.panel-scroll').scrollTop = 0
  })
  panel(!compact.matches, false)
  compact.onchange = () => panel(!compact.matches, false)
  $('close-panel').onclick = () => panel(false)
  $('open-panel').onclick = () => panel(true)
  $('expand-view').onclick = () => expand(!$('studio').classList.contains('expanded'))
  $('shortcuts').onclick = () => $('help').showModal()
  $('director-guide').onclick = () => $('primer').showModal()
  $('previous').onclick = () => step(-1)
  $('next-asset').onclick = () => step(1)
  for (const button of $('studio-modes').children) button.onclick = () => showLibrary(button.dataset.mode)
  $('stage-browse-materials').onclick = () => browseMaterials()
  $('query').oninput = () => catalog.filter()
  $('clear').onclick = () => {
    $('query').value = ''
    catalog.filter('all')
    $('query').focus()
  }

  for (const button of $('lights').children) {
    button.onclick = () => {
      selectOne($('lights'), button)
      document.querySelector('.viewport').dataset.mode = button.dataset.mode
      viewport.light(button.dataset.mode)
    }
  }
  for (const [key, method] of [['wire', 'wire'], ['scale', 'grid'], ['spin', 'rotate']]) {
    const button = $(key)
    button.onclick = () => viewport[method](press(button, button.getAttribute('aria-pressed') !== 'true'))
  }
  $('home').onclick = () => viewport.reset()
  document.addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return
    if (document.querySelector('dialog[open]:not(#preview)')) return
    const key = e.key.toLowerCase()
    if (preview.open) {
      if (['-', '+', '=', '0'].includes(key)) {
        e.preventDefault()
        zoom(key === '0' ? fitScale() : key === '-' ? scale / 1.5 : scale * 1.5)
      }
      return
    }
    if (e.target === $('query') || ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target?.tagName)) {
      if (e.target === $('query')) {
        if (key === 'escape' && !$('query').value) $('query').blur()
        if (key === 'enter') $('results').firstElementChild?.click()
      }
      return
    }
    if (key === '?') $('help').showModal()
    if (key === 'arrowleft' || key === 'arrowright') {
      e.preventDefault()
      step(key === 'arrowleft' ? -1 : 1)
    }
    if (key === '/') {
      e.preventDefault()
      if (currentMode !== 'composer') {
        switchTab('studio')
        if (studioMode === 'materials') showLibrary('props')
      }
      const query = $(currentMode === 'composer' ? 'composer-query' : 'query')
      query.focus()
      query.select()
    }
    if (currentMode !== 'studio' || studioMode === 'materials') return
    if (key === 'escape') {
      if ($('studio').classList.contains('expanded')) expand(false)
      else if (!$('inspector').hidden) panel(false)
    }
    if (key === 'f') $('expand-view').click()
    if (!viewport) return
    const shortcut = {
      1: $('lights').children[0], 2: $('lights').children[1], 3: $('lights').children[2],
      w: $('wire'), g: $('scale'), r: $('spin'), 0: $('home'),
    }[key]
    shortcut?.click()
  })
}

// A pack can rename the studio. Its name goes away with it.
const brand = { title: $('brand-title').textContent, subtitle: $('brand-subtitle').textContent }
function applyBranding() {
  const title = manifest.branding.title || brand.title
  $('brand-title').textContent = title
  document.title = title + ' • Modular 3D Soundstage & Filmmaking Studio'
  $('brand-subtitle').textContent = manifest.branding.subtitle || brand.subtitle
}

// Rebuilt in place after a pack rescan; the reader keeps their search and selection.
function renderCatalog() {
  const { assets, materials, stage } = manifest
  const { presets } = stage
  const places = [catalog?.place, packs?.place]
  const room = presets[currentRoom]?.slug
  collections = collectionIndex(manifest)
  applyBranding()
  $('asset-count').textContent = assets.length
  assets.sort((a, b) => collections.compare(a.collection, b.collection) ||
    Number(b.slug === 'nyc_yellow_cab') - Number(a.slug === 'nyc_yellow_cab') || a.title.localeCompare(b.title))
  const cast = assets.filter(isCast)
  const props = assets.filter(asset => !isCast(asset))
  $('props-count').textContent = props.length
  $('cast-count').textContent = cast.length
  $('material-count').textContent = materials.length

  catalog = library(assets, $('asset-filters'), () => {
    const pool = shelfShown === 'cast' ? cast : props
    return { pool, options: shelves(pool, shelfShown === 'cast', collections).map(([key, label]) => [key, key === 'all' ? 'All' : label]) }
  }, $('results'), $('count'),
    item => card(item, collections.label(item.collection), thumbnail(item.urls.iso_png, item.source === 'sculta')),
    (item, category) => {
      if (!onShelf(item, category)) return false
      const haystack = [item.title, item.slug, item.category, collections.label(item.collection), item.summary,
        item.source, ...item.features].join(' ').toLowerCase()
      return $('query').value.toLowerCase().trim().split(/\s+/).every(term => haystack.includes(term))
    }, inspectAsset)
  catalog.restore(places[0])
  if (!catalog.place.slug && $('query').value) {
    // An old search must not hide everything a new pack brought in.
    $('query').value = ''
    catalog.restore(places[0])
  }
  if (!catalog.place.slug) clearAsset()

  materials.sort((a, b) => a.category.localeCompare(b.category) || a.title.localeCompare(b.title))
  const categories = [...new Set(materials.map(pack => pack.category))]
  const placements = [['all', 'All'], ...categories.map(key => [key, titleCase(key)])]
  packs = library(materials, $('material-filters'), () => ({ options: placements, pool: materials }),
    $('packs'), $('pack-count'), pack => card(pack, titleCase(pack.category), thumbnail(pack.urls.maps.albedo)),
    (pack, category) => category === 'all' || category === pack.category, inspectMaterial)
  packs.restore(places[1])
  $('materials-empty').hidden = !!materials.length
  if (!materials.length) clearMaterial()

  filters($('room-filters'), presets.map(p => [p.slug, titleCase(p.slug)]), selectRoom)
  $('stage-ways').textContent = presets.length > 1 ? presets.length + '-Way ' : ''
  $('comparison').hidden = !stage.comparison_url
  $('comparison-label').textContent = `Compare all ${presets.length}`
  $('comparison').onclick = () => showImage(stage.comparison_url, presets.length + '-Way Soundstage Swap')
  selectRoom(room)
}

// Fetch the merged catalog again and redraw every workspace that shows it.
// Reloads run one after another, so a slow answer can never replace a newer one.
let reloading = Promise.resolve()
function reloadCatalog() {
  const next = reloading.then(async () => {
    const fresh = normalizeManifest(await api('manifest'))
    const room = manifest.stage.presets[currentRoom]?.slug
    Object.assign(manifest, fresh)
    currentRoom = Math.max(0, manifest.stage.presets.findIndex(preset => preset.slug === room))
    renderCatalog()
    pipeline.refreshCatalog()
  })
  reloading = next.catch(() => {})
  return next
}

/** Bring every workspace in line with the packs and imports the server has now. */
async function refreshStudio(swap = false) {
  await reloadCatalog()
  composer?.refreshCatalog(swap)
  capabilities.refresh()
  if (!swap) packManager?.refresh()
  home?.refresh()
}

async function switchProject(resetScene, project) {
  pipeline.switchProject(project)
  await reloadCatalog()
  if (resetScene) composer?.openProject()
  else composer?.refreshCatalog()
  packManager?.refresh()
  home?.refresh()
}

/** The import tab that fits what is on screen. */
function importKind() {
  if (currentMode === 'composer') return composer?.category === 'cast' ? 'cast' : 'prop'
  if (currentMode !== 'studio') return 'prop'
  return { cast: 'cast', materials: 'material' }[studioMode] ?? 'prop'
}

async function showImports(results) {
  await refreshStudio()
  const latest = results.findLast(result => ['prop', 'cast', 'material'].includes(result.kind))
  if (!latest || currentMode !== 'studio') return
  if (latest.kind === 'material') {
    showLibrary('materials')
    return packs.restore({ category: 'all', slug: latest.slug })
  }
  const asset = manifest.assets.find(item => item.slug === latest.slug)
  if (!asset) return
  // A rigged model sits on the cast shelf, even when it was imported as a prop.
  const cast = isCast(asset)
  showLibrary(cast ? 'cast' : 'props')
  $('query').value = ''
  catalog.restore({ category: cast ? castGroup(asset) : asset.collection, slug: asset.slug })
}

async function init() {
  manifest = await loadManifest()
  collections = collectionIndex(manifest)
  controls()
  pipeline = initPipeline({
    $, el, message, manifest, capabilities, providers,
    openSettings: provider => settings.open(provider),
    getCurrentRoom: () => manifest.stage.presets[currentRoom],
    showImage, showVideo,
  })
  settings = initSettings({
    $, message, manifest, providers, capabilities, onChange: () => pipeline.settingsChanged(),
    onPlugins: () => plugins.refresh(),
  })
  renderCatalog()
  const packBuilder = initPackBuilder({
    $, message,
    openImport() {
      $('packs-dialog').close()
      $('studio-import').click()
    },
  })
  packManager = initPacks({ $, message, manifest, onChange: () => refreshStudio(true), onBuild: () => packBuilder.open() })
  const projects = initProjects({
    $, message, isDirty: () => !!composer?.dirty, onSwitch: switchProject, onImport: showImports, onBattlemap: showBattlemap, importKind,
  })
  await projects.ready
  home = initHome({
    $, projects, openDaily, go: switchTab, isOpen: () => currentMode === 'home',
    openPacks: () => packManager.open(), openSettings: section => settings.openTab(section),
  })
  // These windows can change what Home shows.
  for (const id of ['projects-dialog', 'settings-dialog']) $(id).addEventListener('close', () => home.refresh())
  plugins = initPlugins({
    $, message,
    onTabsChanged() {
      if (!document.querySelector(`[data-tab="${CSS.escape(currentMode)}"]`)) switchTab('home')
      home.redrawDailies()
    },
  })
  // A link can open one workspace directly: ?tab=composer
  const wanted = new URLSearchParams(location.search).get('tab')
  switchTab(['composer', 'studio', 'stage', 'pipeline'].includes(wanted) ? wanted : currentMode)
}

window.switchTab = switchTab

init().catch(error => {
  // The catalog banner lives in 3D Studio.
  switchTab('studio')
  $('status').hidden = false
  $('status').textContent = 'Catalog unavailable. ' + error.message
  console.error(error)
})

// The head bootstrap has already selected a palette before the first paint.
const themeMenus = [...document.querySelectorAll('.theme-select')]
for (const menu of themeMenus) {
  menu.value = document.documentElement.dataset.theme
  menu.addEventListener('change', () => {
    document.documentElement.dataset.theme = menu.value
    for (const other of themeMenus) other.value = menu.value
    try { localStorage.setItem('veil_studio_theme', menu.value) } catch {}
    window.dispatchEvent(new Event('studio-theme'))
  })
}

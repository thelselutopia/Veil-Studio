/* Project switcher and the import window.
 * Names and messages from the server are always written with textContent.
 */
import { api, confirmDialog, el, hasFiles, icon, plural, post, upload } from './ui_helpers.js'

const MB = 1024 * 1024
const pictures = ['png', 'jpg', 'jpeg', 'webp']
// The server checks everything again, including the real content of each file.
const kinds = {
  prop: { exts: ['glb'], limit: 50, label: '3D prop', drop: 'Drop GLB models here, or click to browse',
    hint: 'GLB, up to 50 MB each' },
  cast: { exts: ['glb'], limit: 50, label: 'Cast', drop: 'Drop GLB characters here, or click to browse',
    hint: 'GLB, up to 50 MB each. Pick the category first' },
  material: { exts: ['zip'], limit: 100, label: 'Material', drop: 'Drop a material .zip or its map images here',
    hint: 'ZIP up to 100 MB, or PNG, JPG and WebP maps up to 50 MB together' },
  portrait: { exts: pictures, limit: 20, label: 'Cast portrait', drop: 'Drop portraits here, or click to browse',
    hint: 'PNG, JPG or WebP, up to 20 MB each' },
  audio: { exts: ['wav', 'mp3', 'ogg'], limit: 50, label: 'Audio clip', drop: 'Drop audio here, or click to browse',
    hint: 'WAV, MP3 or OGG, up to 50 MB each' },
  battlemap: { exts: pictures, limit: 50, label: 'Battlemap', drop: 'Drop a battlemap here, or click to browse',
    hint: 'PNG, JPG or WebP, up to 50 MB each. Lay it on the Scene Composer floor and build on top' },
}
const extOf = name => name.includes('.') ? name.split('.').pop().toLowerCase() : ''
const isPicture = file => pictures.includes(extOf(file.name))
/** The open tab wins when it takes this file. Otherwise the file type decides. */
const kindOf = (name, preferred) => [preferred, ...Object.keys(kinds)].find(kind => kinds[kind]?.exts.includes(extOf(name)))

// File names from the usual texture sites: brick_basecolor.png, Brick_NormalGL.jpg, brick-rough-2k.png.
const maps = [
  ['albedo', 'Albedo', /albedo|base[ _-]?colou?r|diffuse|(^|[ _-])(diff|colou?r|col|alb)([ _.-]|$)/i],
  ['normal', 'Normal', /normal|(^|[ _-])(nrm|nor|norm)([ _.-]|$)/i],
  ['roughness', 'Roughness', /rough|(^|[ _-])rgh([ _.-]|$)/i],
  ['metallic', 'Metallic', /metal|(^|[ _-])mtl([ _.-]|$)/i],
  ['ao', 'AO', /ambient|occlusion|(^|[ _-])ao([ _.-]|$)/i],
  ['height', 'Height', /height|displace|bump|(^|[ _-])disp([ _.-]|$)/i],
]

/** What Scene Composer can do with this character, read from the GLB before it is sent. */
async function rigNote(file) {
  try {
    const head = new DataView(await file.slice(0, 20).arrayBuffer())
    if (head.getUint32(0, true) !== 0x46546c67) return null
    const doc = JSON.parse(await file.slice(20, 20 + head.getUint32(12, true)).text())
    if (!doc.skins?.length) return ['No skeleton · placement only', false]
    // The same bone names that poses.js looks for.
    const bones = new Set((doc.nodes ?? []).map(node => String(node.name ?? '').replace(/^(mixamorig|tripo):*/, '')))
    return ['Hips', 'Head', 'LeftArm', 'RightArm', 'LeftUpLeg', 'RightUpLeg'].every(bone => bones.has(bone))
      ? ['Mixamo rig · all poses', true] : ['Custom rig · limited poses', false]
  } catch { return null }
}

const dataUrl = file => new Promise((resolve, reject) => {
  const reader = new FileReader()
  reader.onerror = () => reject(new Error('Could not read ' + file.name))
  // Some systems report no type, so name it from the extension.
  reader.onload = () => resolve(reader.result.replace(/^data:[^,]*,/,
    `data:image/${extOf(file.name).replace('jpg', 'jpeg')};base64,`))
  reader.readAsDataURL(file)
})

export function initProjects({ $, message, isDirty, onSwitch, onImport, onBattlemap, importKind }) {
  const dialog = $('projects-dialog')
  const importer = $('import-dialog')
  let active = null, projects = [], importing = false, working = false

  // ---- Switcher ----

  function show(data) {
    active = data.active
    $('project-pill').dataset.project = active
    projects = data.projects
    const title = projects.find(p => p.id === active)?.title || active
    $('project-name').textContent = $('import-project').textContent = title
    $('project-pill').title = 'Project: ' + title + '. Switch or create a project'
    for (const id of ['project-pill', 'studio-import', 'composer-import']) $(id).hidden = false
  }

  function status(text, error = false) {
    $('projects-status').textContent = text
    $('projects-status').classList.toggle('err', error)
  }

  // Every action locks the window, then draws the list again from the server's answer.
  async function act(text, action) {
    if (working) return
    working = true
    status(text)
    for (const node of dialog.querySelectorAll('.projects-body button, .projects-body input')) node.disabled = true
    try {
      status(await action() || '')
    } catch (error) {
      status(error.message, true)
    } finally {
      working = false
      await refresh().catch(() => {})
      renderList()
      $('project-create').disabled = $('project-title').disabled = false
    }
  }

  const refresh = async () => show(await api('projects'))

  async function open(project) {
    if (importing) throw new Error('Wait for the import to finish first')
    if (isDirty() && !await confirmDialog({
      title: 'Switch project?',
      body: 'The scene in Scene Composer has changes that are not saved. Switching projects will lose them.',
      confirm: 'Discard Changes', cancel: 'Keep Editing', danger: true,
    })) return
    const data = await post('projects/switch', { id: project.id }).catch(err => {
      // Servers from before projects remembered their packs only know the older name.
      if (err.status !== 404) throw err
      return post('projects/select', { id: project.id })
    })
    await refresh()
    // Everything is drawn again from the new catalog, so packs that came or went need nothing extra.
    await onSwitch(true, active)
    dialog.close()
    message('Opened ' + project.title + (data.packs_switched ? ` with its ${plural(data.enabled_packs?.length ?? 0, 'pack')}` : ''))
  }

  async function create(title) {
    const { project } = await post('projects', { title })
    await open(project)
    return 'Created ' + project.title
  }

  async function duplicate(project) {
    const names = new Set(projects.map(p => p.title.toLowerCase()))
    const base = project.title.slice(0, 66) + ' copy'
    let title = base
    for (let n = 2; names.has(title.toLowerCase()); n++) title = base + ' ' + n
    await post('projects', { title, duplicate_from: project.id })
    return 'Created ' + title
  }

  async function changeName(project, title) {
    await post('projects/rename', { id: project.id, title })
    return 'Renamed to ' + title.trim()
  }

  async function remove(project) {
    if (importing) throw new Error('Wait for the import to finish first')
    const contents = [plural(project.scenes_count, 'scene'), plural(project.imports_count, 'import'),
      plural(project.outputs_count, 'render')].join(', ')
    if (!await confirmDialog({
      title: 'Delete project?',
      body: `“${project.title}” and everything in it (${contents}) will be deleted for good.` +
        (project.id === active ? ' It is open now, so the studio will go back to the default project.' : ''),
      confirm: 'Delete Project', cancel: 'Keep Project', danger: true,
    })) return
    status('Deleting…')
    const before = active
    await post('projects/delete', { id: project.id })
    await refresh()
    if (active !== before) await onSwitch(true, active)
    return 'Deleted ' + project.title
  }

  function rename(row, project) {
    const form = el('form', null, 'project-rename')
    const input = el('input')
    input.type = 'text'
    input.value = project.title
    input.maxLength = 80
    input.required = true
    input.setAttribute('aria-label', 'New name for ' + project.title)
    const save = el('button', 'Save', 'btn-primary')
    const cancel = el('button', 'Cancel', 'btn-ghost')
    cancel.type = 'button'
    cancel.onclick = renderList
    form.onsubmit = event => {
      event.preventDefault()
      const title = input.value
      act('Renaming…', () => changeName(project, title))
    }
    form.append(input, save, cancel)
    row.replaceChildren(form)
    input.select()
  }

  function renderList() {
    $('project-list').replaceChildren(...projects.map(project => {
      const current = project.id === active
      const row = el('div', null, 'project-row')
      row.dataset.project = project.id
      if (current) row.setAttribute('aria-current', 'true')
      const name = el('div', null, 'project-info')
      name.append(el('strong', project.title), el('small', [plural(project.scenes_count, 'scene'),
        plural(project.imports_count, 'import'), plural(project.outputs_count, 'render')].join(' · ')))
      const button = (label, className, action) => {
        const node = el('button', label, className)
        node.type = 'button'
        node.setAttribute('aria-label', label + ' ' + project.title)
        node.onclick = action
        return node
      }
      row.append(name,
        button('Rename', 'btn-ghost', () => rename(row, project)),
        ...project.id === 'default' ? [] : [button('Delete', 'btn-ghost project-delete', () => act('', () => remove(project)))],
        button('Duplicate', 'btn-ghost', () => act('Copying…', () => duplicate(project))),
        current ? el('span', 'Open now', 'project-open') : button('Open', 'btn-primary', () => act('Opening…', () => open(project))))
      return row
    }))
  }

  $('project-pill').onclick = async () => {
    status('')
    renderList()
    dialog.showModal()
    try {
      await refresh()
      if (!working && !dialog.querySelector('.project-rename')) renderList()
    } catch (error) { status(error.message, true) }
  }
  $('project-new').onsubmit = event => {
    event.preventDefault()
    const title = $('project-title').value
    act('Creating…', async () => {
      const done = await create(title)
      $('project-title').value = ''
      return done
    })
  }

  // Another window may have opened a different project. Follow it, but keep unsaved work.
  window.addEventListener('focus', async () => {
    if (!active || working || importing) return
    const before = active
    try {
      await refresh()
      if (active === before) return
      await onSwitch(!isDirty(), active)
      message('Now in ' + $('project-name').textContent + ', opened in another window')
    } catch { /* The next focus tries again. */ }
  })

  // ---- Importer ----

  const zone = $('import-zone')
  const input = $('import-file')
  const error = $('import-error')
  const submit = $('import-maps-submit')
  const slots = new Map()
  let current = 'prop'

  function showKind(kind) {
    current = kind
    for (const button of $('import-kinds').children) button.setAttribute('aria-pressed', button.dataset.kind === kind)
    const cast = kind === 'cast', material = kind === 'material'
    $('import-cast-field').hidden = $('import-rig-note').hidden = !cast
    $('import-tile-field').hidden = $('import-maps').hidden = !material
    $('import-zone-title').textContent = kinds[kind].drop
    $('import-zone-hint').textContent = kinds[kind].hint
    input.accept = [...kinds[kind].exts, ...material ? pictures : []].map(ext => '.' + ext).join(',')
  }
  for (const button of $('import-kinds').children) {
    button.onclick = () => {
      error.hidden = true
      showKind(button.dataset.kind)
    }
  }

  function fail(failures) {
    error.textContent = failures.join('\n')
    error.hidden = !failures.length
  }

  function openImport(kind) {
    if (!importing) {
      error.hidden = $('import-progress').hidden = true
      $('import-title').value = $('import-tile').value = ''
      $('import-done').replaceChildren()
      for (const slot of slots.values()) slot.set(null)
      showKind(kind)
    }
    importer.showModal()
  }
  $('studio-import').onclick = $('composer-import').onclick = () => openImport(importKind())

  // ---- Separate PBR maps ----

  for (const [key, label] of maps) {
    const node = el('div', null, 'map-slot')
    node.dataset.map = key
    const pick = el('button', null, 'map-pick')
    const picker = el('input')
    const clear = el('button', null, 'icon')
    const name = el('small')
    pick.type = clear.type = 'button'
    picker.type = 'file'
    picker.accept = pictures.map(ext => '.' + ext).join(',')
    picker.hidden = true
    clear.append(icon('close'))
    clear.setAttribute('aria-label', 'Clear ' + label)
    const slot = {
      file: null,
      set(file) {
        if (slot.url) URL.revokeObjectURL(slot.url)
        slot.file = file
        slot.url = file && URL.createObjectURL(file)
        let face = icon('plus')
        if (file) {
          face = new Image()
          face.alt = ''
          face.src = slot.url
        }
        name.textContent = file?.name ?? (key === 'albedo' ? 'Required' : 'Optional')
        name.title = file?.name ?? ''
        pick.replaceChildren(face, el('strong', label), name)
        clear.hidden = !file
        submit.disabled = importing || !slots.get('albedo')?.file
      },
    }
    pick.onclick = () => picker.click()
    picker.onchange = () => {
      if (picker.files[0]) stage([picker.files[0]], key)
      picker.value = ''
    }
    clear.onclick = () => {
      slot.set(null)
      pick.focus()
    }
    node.append(pick, clear, picker)
    slots.set(key, slot)
    $('import-map-slots').append(node)
  }
  for (const slot of slots.values()) slot.set(null)

  /** Put images in their map slots: the slot they were dropped on, or the one their name points to. */
  function stage(files, target) {
    const failures = []
    for (const file of files) {
      const stem = file.name.replace(/\.[^.]+$/, '')
      const key = files.length === 1 && target || maps.find(([, , words]) => words.test(stem))?.[0]
        || (slots.get('albedo').file ? null : 'albedo')
      if (!isPicture(file)) failures.push(file.name + ': Maps must be PNG, JPG or WebP')
      else if (!file.size) failures.push(file.name + ': This file is empty')
      else if (!key) failures.push(file.name + ': Which map is this? Drop it on its own slot')
      else slots.get(key).set(file)
    }
    fail(failures)
  }

  // ---- Uploads ----

  function lock(on) {
    importing = on
    for (const node of importer.querySelectorAll('.import-body button, .import-body input, .import-body select')) node.disabled = on
    submit.disabled = on || !slots.get('albedo').file
  }

  function floorButton(battlemap) {
    const node = el('button', 'Load onto Composer Floor', 'btn-secondary battlemap-load')
    node.type = 'button'
    node.onclick = () => {
      importer.close()
      onBattlemap(battlemap)
    }
    return node
  }

  /** Battlemaps travel as JSON, with the picture as plain base64. */
  async function sendBattlemap(file, title, onProgress) {
    const data = (await dataUrl(file)).replace(/^data:[^,]*,/, '')
    return upload('imports/battlemap', JSON.stringify({ title: title || cleanName(file.name), name: file.name, data }),
      { type: 'application/json', onProgress })
  }
  const cleanName = name => name.replace(/\.[^.]+$/, '').replace(/[\s_-]+/g, ' ').trim().slice(0, 80) || 'Battlemap'

  /** Run the uploads one by one, then show the new items everywhere. Returns what was added. */
  async function runImports(jobs, failures = []) {
    if (importing) return []
    lock(true)
    error.hidden = true
    const added = []
    const bar = $('import-bar')
    $('import-progress').hidden = !jobs.length
    for (const [i, { name, kind, run }] of jobs.entries()) {
      const label = name + (jobs.length > 1 ? ` (${i + 1} of ${jobs.length})` : '')
      $('import-label').textContent = 'Importing ' + label
      bar.value = 0
      try {
        const { result, note } = await run(part => {
          if (part < 1) bar.value = part
          else {
            bar.removeAttribute('value')
            $('import-label').textContent = 'Checking ' + label
          }
        })
        const item = result.asset || result.item || result.material || result.battlemap || result.file
        added.push({ ...result, kind, slug: result.slug || item?.slug })
        const row = el('li')
        row.append(icon('check'), el('strong', item?.title || item?.name || name), el('small', kinds[kind].label))
        if (note) row.append(el('span', note[0], 'rig-badge' + (note[1] ? '' : ' plain')))
        if (result.battlemap) row.append(floorButton(result.battlemap))
        $('import-done').append(row)
      } catch (err) {
        failures.push(name + ': ' + err.message)
      }
    }
    try {
      if (added.length) {
        await onImport(added)
        await refresh()
      }
    } catch (err) {
      failures.push('Imported, but the catalog could not be refreshed: ' + err.message)
    }
    $('import-progress').hidden = true
    lock(false)
    if (added.length) $('import-title').value = ''
    fail(failures)
    if (added.length) message(`Imported ${plural(added.length, kinds[added[0].kind].label === 'Material' ? 'material' : 'file')}`)
    else if (!importer.open && failures.length) message(failures[0])
    return added
  }

  function tileSize() {
    const field = $('import-tile')
    if (!field.checkValidity()) throw new Error('Tile size must be between 0.05 and 50 metres')
    return field.value ? Number(field.value) : null
  }

  function importFiles(files, target) {
    if (importing || !files.length) return
    if (current === 'material' && files.some(isPicture)) {
      const others = files.filter(file => !isPicture(file))
      stage(files.filter(isPicture), target)
      if (!others.length) return
      files = others
    }
    const title = files.length === 1 ? $('import-title').value.trim() : ''
    const group = $('import-cast-group').value
    const jobs = [], failures = []
    for (const file of files) {
      const kind = kindOf(file.name, current)
      try {
        if (!kind) throw new Error('This file type cannot be imported. Use GLB, ZIP, PNG, JPG, WebP, WAV, MP3 or OGG')
        if (!file.size) throw new Error('This file is empty')
        if (file.size > kinds[kind].limit * MB) throw new Error(`This kind of file can be up to ${kinds[kind].limit} MB`)
        const tile = kind === 'material' ? tileSize() : null
        const headers = { 'X-Import-Kind': kind, 'X-Filename': encodeURIComponent(file.name) }
        // The query repeats the basics in case a proxy drops the headers.
        const query = { kind, name: file.name }
        if (title) {
          headers['X-Title'] = encodeURIComponent(title)
          query.title = title
        }
        if (kind === 'cast') headers['X-Cast-Group'] = group
        if (tile) headers['X-Tile-Size'] = String(tile)
        jobs.push({ name: file.name, kind, async run(onProgress) {
          if (kind === 'battlemap') return { result: await sendBattlemap(file, title, onProgress) }
          const note = kind === 'cast' ? await rigNote(file) : null
          return { note, result: await upload('imports/upload', file, { headers, query, onProgress }) }
        } })
      } catch (err) { failures.push(file.name + ': ' + err.message) }
    }
    const [first] = jobs
    if (first && !jobs.some(job => job.kind === current)) showKind(first.kind)
    return runImports(jobs, failures)
  }

  submit.onclick = async () => {
    const chosen = [...slots].filter(([, slot]) => slot.file)
    const albedo = slots.get('albedo').file
    let tile
    try {
      tile = tileSize() ?? 1
      if (chosen.reduce((sum, [, slot]) => sum + slot.file.size, 0) > 50 * MB) throw new Error('These maps are over 50 MB together')
    } catch (err) { return fail([err.message]) }
    const title = $('import-title').value.trim() ||
      albedo.name.replace(/\.[^.]+$/, '').replace(maps[0][2], ' ').replace(/[\s_-]+/g, ' ').trim().slice(0, 80) || 'Material'
    const added = await runImports([{ name: title, kind: 'material', async run(onProgress) {
      const files = Object.fromEntries(await Promise.all(chosen.map(async ([key, slot]) => [key, await dataUrl(slot.file)])))
      return { result: await upload('imports/material-maps', JSON.stringify({ title, tile_size: tile, maps: files }),
        { type: 'application/json', onProgress }) }
    } }])
    if (!added.length) return
    for (const slot of slots.values()) slot.set(null)
  }

  zone.onclick = () => input.click()
  input.onchange = () => {
    const files = [...input.files]
    input.value = ''
    importFiles(files)
  }

  // Dropping a file anywhere must never make the browser leave the studio to open it.
  let depth = 0
  const glow = on => zone.classList.toggle('over', on)
  window.addEventListener('dragenter', event => {
    if (!hasFiles(event)) return
    depth++
    glow(true)
  })
  window.addEventListener('dragleave', event => {
    if (!hasFiles(event)) return
    depth = Math.max(0, depth - 1)
    if (!depth) glow(false)
  })
  window.addEventListener('dragover', event => {
    if (!hasFiles(event)) return
    event.preventDefault()
    const allowed = importer.open || (active && !document.querySelector('dialog[open]'))
    event.dataTransfer.dropEffect = allowed && !importing ? 'copy' : 'none'
  })
  window.addEventListener('drop', event => {
    if (!hasFiles(event)) return
    event.preventDefault()
    depth = 0
    glow(false)
    if (!active || importing) return
    const files = [...event.dataTransfer.files]
    if (!importer.open) {
      if (document.querySelector('dialog[open]')) return
      const here = importKind()
      openImport(here === 'material' && files.some(isPicture) ? here : kindOf(files[0]?.name ?? '', here) ?? here)
    }
    importFiles(files, event.target.closest?.('[data-map]')?.dataset.map)
  })

  // An older server or a static copy has no projects, so the controls stay hidden.
  const ready = refresh().catch(() => {})

  // Studio Home runs the same actions from its cards. They report by returning a sentence or throwing.
  const alone = action => async (...details) => {
    if (working) throw new Error('Wait for the other project change to finish')
    working = true
    try { return await action(...details) }
    finally {
      working = false
      await refresh().catch(() => {})
    }
  }
  return {
    ready, open: alone(open), create: alone(create), rename: alone(changeName), duplicate: alone(duplicate), remove: alone(remove),
  }
}

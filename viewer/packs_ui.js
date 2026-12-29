/* Pack Manager: turn packs on and off, import .zip packs and mount local folders.
 * Pack names and server messages are always written with textContent.
 */
import { api, confirmDialog, el, hasFiles, icon, plural, post, PROJECT_PACK, titleCase, upload } from './ui_helpers.js'

const ZIP_LIMIT_MB = 250
const sources = {
  core: ['Core', 'Ships with the studio'],
  linked: ['Linked', 'A folder on this computer. The studio only reads it'],
  imported: ['Imported', 'Unpacked from a .zip into the studio'],
  env: ['Env', 'Set when the studio server was started'],
}
const count = value => Number.isFinite(value) ? Math.max(0, value) : 0

// The server's catch-all answer does not say what to do next.
const explain = (error, advice) => error.status === 400 && /^invalid request parameters$/i.test(error.message)
  ? Object.assign(new Error(advice), { status: 400 }) : error

export function initPacks({ $, message, manifest, onChange, onBuild }) {
  const dialog = $('packs-dialog')
  const zone = $('packs-zone')
  const input = $('packs-file')
  const error = $('packs-error')
  let rows = [], busy = false, managed = false, place = null

  const isOn = pack => pack.enabled !== false

  function status(text, failed = false) {
    for (const id of ['packs-status', 'packs-dialog-status']) {
      $(id).textContent = text
      $(id).classList.toggle('err', failed)
    }
  }

  function packRow(pack) {
    const title = pack.title || titleCase(pack.id)
    const own = pack.id === PROJECT_PACK
    const row = el('div', null, 'pack-row')
    row.dataset.pack = pack.id
    row.classList.toggle('off', !isOn(pack))

    const info = el('div', null, 'pack-info')
    const head = el('div', null, 'pack-name')
    const [label, hint] = own ? ['Project', 'Your own imports in the open project'] : sources[pack.source] ?? []
    head.append(el('strong', title))
    if (pack.version) head.append(el('small', 'v' + String(pack.version).replace(/^v/i, '')))
    if (label) {
      const badge = el('span', label, 'pack-source ' + (own ? 'project' : pack.source))
      badge.title = hint
      head.append(badge)
    }
    const facts = [plural(count(count(pack.assets) - count(pack.cast)), 'prop'),
      count(pack.cast) + ' cast', plural(count(pack.materials), 'mat')]
    if (count(pack.templates)) facts.push(plural(pack.templates, 'template'))
    info.append(head, el('small', facts.join(' · '), 'pack-facts'))
    if (typeof pack.path === 'string' && pack.path) {
      const path = el('code', pack.path, 'pack-path')
      path.title = pack.path
      info.append(path)
    }
    row.append(info)

    if (pack.removable === true && !own) {
      const button = el('button', 'Remove', 'btn-ghost')
      button.type = 'button'
      button.dataset.action = 'remove'
      button.disabled = busy
      button.setAttribute('aria-label', 'Remove ' + title)
      button.onclick = () => remove(pack, title)
      row.append(button)
    }
    // Older servers do not say whether a pack is on, so they get no switch.
    if (!own && typeof pack.enabled === 'boolean') {
      const toggle = el('button', null, 'switch')
      toggle.type = 'button'
      toggle.dataset.action = 'toggle'
      toggle.disabled = busy || pack.toggleable === false
      toggle.setAttribute('role', 'switch')
      toggle.setAttribute('aria-checked', isOn(pack))
      toggle.setAttribute('aria-label', title)
      toggle.title = pack.toggleable === false ? 'This pack is always on' : isOn(pack) ? 'Turn off' : 'Turn on'
      toggle.append(el('i'), el('span', isOn(pack) ? 'On' : 'Off'))
      toggle.onclick = () => act(`Turning ${title} ${isOn(pack) ? 'off' : 'on'}…`, async () => {
        const enabled = !isOn(pack)
        await changed(await post('packs/toggle', { id: pack.id, enabled }))
        return `${title} is ${enabled ? 'on' : 'off'}`
      })
      row.append(toggle)
    }
    return row
  }

  function render() {
    // Redrawing replaces every button, so the keyboard gets its place back once the buttons work again.
    const focused = document.activeElement
    const pack = focused?.closest?.('[data-pack]')
    if (pack) place = { holder: pack.parentElement, id: pack.dataset.pack, action: focused.dataset.action }
    for (const id of ['packs-list', 'engine-packs']) {
      $(id).replaceChildren(...rows.map(packRow))
      if (!rows.length) $(id).append(el('p', 'No packs found.', 'hint'))
    }
    if (place && !busy) {
      const { holder, id, action } = place
      place = null
      const moved = document.activeElement
      if (!moved || moved === document.body || moved.matches('dialog')) {
        const row = [...holder.children].find(node => node.dataset.pack === id)
        row?.querySelector(`[data-action="${action}"]`)?.focus()
      }
    }
    const on = rows.filter(pack => isOn(pack) && pack.id !== PROJECT_PACK).length
    $('packs-count').textContent = on
    $('packs-word').textContent = on === 1 ? 'Pack' : 'Packs'
    $('packs-pill').title = plural(on, 'pack') + ' on. Open the Pack Manager'
    $('packs-pill').setAttribute('aria-label', plural(on, 'pack') + ' on. Pack Manager')
    $('packs-tools').hidden = !managed
    lock()
  }

  function lock() {
    for (const node of [zone, $('packs-build-btn'), $('packs-import-dd-btn'), $('packs-title'), $('packs-path'), $('packs-mount'), $('packs-rescan'), $('btn-packs-rescan'),
      ...document.querySelectorAll('#packs-list [data-action=remove], #engine-packs [data-action=remove]')]) node.disabled = busy
    zone.classList.toggle('busy', busy)
  }

  async function refresh() {
    try {
      const data = await api('packs')
      rows = Array.isArray(data.packs) ? data.packs.filter(pack => pack?.id) : []
      managed = rows.some(pack => typeof pack.enabled === 'boolean')
    } catch (err) {
      // A static copy has no pack service. Show what the catalog was built from.
      if (!rows.length) rows = manifest.packs
      throw err
    } finally { render() }
  }

  // The server has already changed. Show that first, then redraw every workspace from the new catalog.
  async function changed(data) {
    if (Array.isArray(data?.packs)) rows = data.packs.filter(pack => pack?.id)
    render()
    try { await onChange() }
    catch (err) { throw new Error('The packs changed, but the catalog could not be refreshed: ' + err.message) }
  }

  // One change at a time. Whatever happens, the list ends up matching the server.
  async function act(text, action) {
    if (busy) return false
    busy = true
    status(text)
    render()
    let result = '', failed = false
    try { result = await action() || '' }
    catch (err) {
      failed = true
      result = err.status === 404 ? 'This server does not support that. Update the studio server.' : err.message
    }
    busy = false
    await refresh().catch(() => {})
    status(result, failed)
    if (result && !dialog.open && !$('engine-room').open) message(result)
    return !failed
  }

  async function remove(pack, title) {
    const files = pack.source === 'imported'
    if (busy || !await confirmDialog({
      title: files ? 'Delete imported pack?' : 'Remove pack link?',
      body: files
        ? `“${title}” was unpacked from a .zip. Its files in the studio will be deleted. To use it again you will need the .zip.`
        : `Only the link to “${title}” is removed. The folder and all its files stay where they are.`,
      confirm: files ? 'Delete Pack Files' : 'Remove Link', cancel: 'Keep Pack', danger: files,
    })) return
    act(`Removing ${title}…`, async () => {
      await changed(await post('packs/remove', { id: pack.id, delete_files: files }))
      return files ? `Deleted ${title}` : `Removed the link to ${title}`
    })
  }

  const rescan = () => act('Rescanning packs…', async () => {
    await changed(await post('packs/rescan'))
    return `${plural(rows.length, 'pack')} found · ${plural(manifest.assets.length, 'asset')} in the catalog`
  })
  $('packs-rescan').onclick = $('btn-packs-rescan').onclick = rescan
  $('packs-build-btn').onclick = () => onBuild()

  $('packs-add').onsubmit = event => {
    event.preventDefault()
    const path = $('packs-path').value.trim()
    if (!path) return
    act('Mounting folder…', async () => {
      const data = await post('packs/add', { path }).catch(err => {
        throw explain(err, 'That folder could not be mounted. Use the full path of a folder that is not listed yet and has a pack.json, assets or materials inside.')
      })
      $('packs-path').value = ''
      await changed(data)
      return 'Mounted ' + (data.pack?.title || path)
    })
  }

  // ---- .zip import ----

  function fail(text) {
    error.textContent = text
    error.hidden = !text
  }

  const kinds = {
    zip: {
      path: 'packs/import-zip', ending: /\.zip$/i, titleHeader: 'X-Title',
      wrong: name => `${name} is not a .zip file. To use a folder, mount it below.`,
      refused: 'This .zip could not be imported. It must be an undamaged pack with a pack.json, assets or materials folder, and no programs or web pages inside.',
      missing: 'This server cannot import .zip packs. Update the studio server.',
      done: (data, file) => 'Imported ' + (data.pack?.title || file.name),
    },
    dungeondraft: {
      path: 'packs/import-dungeondraft', ending: /\.dungeondraft_pack$/i, titleHeader: 'X-Pack-Title',
      wrong: name => `${name} is not a .dungeondraft_pack file.`,
      refused: 'This Dungeondraft pack could not be read. It must be an undamaged .dungeondraft_pack with floor, wall or tile textures inside.',
      missing: 'This server cannot import Dungeondraft packs. Update the studio server.',
      done: (data, file) => `Imported ${plural(count(data.materials_count), 'floor/wall material')} from ${data.pack?.title || file.name}` +
        (count(data.decals_count) ? ` and ${plural(data.decals_count, 'decal')}` : ''),
    },
  }

  async function importPack(files, kind = kinds.zip) {
    if (busy || !files.length) return
    fail('')
    if (files.length > 1) return fail('Import one pack at a time.')
    const [file] = files
    if (!kind.ending.test(file.name)) return fail(kind.wrong(file.name))
    if (!file.size) return fail(`${file.name} is empty.`)
    if (file.size > ZIP_LIMIT_MB * 1024 * 1024) return fail(`Packs can be up to ${ZIP_LIMIT_MB} MB.`)
    const title = $('packs-title').value.trim()
    const bar = $('packs-bar')
    bar.value = 0
    $('packs-upload-label').textContent = `Uploading ${file.name}`
    $('packs-progress').hidden = false
    let problem, done
    await act('', async () => {
      try {
        const data = await upload(kind.path, file, {
          headers: { 'X-Filename': encodeURIComponent(file.name), ...(title ? { [kind.titleHeader]: encodeURIComponent(title) } : {}) },
          query: { name: file.name, ...(title ? { title } : {}) },
          onProgress(part) {
            if (part < 1) bar.value = part
            else {
              bar.removeAttribute('value')
              $('packs-upload-label').textContent = `Checking and unpacking ${file.name}`
            }
          },
        }).catch(err => {
          throw explain(err, kind.refused)
        })
        $('packs-title').value = ''
        await changed(data)
        done = kind.done(data, file)
        return done
      } catch (err) {
        problem = err.status === 404 ? kind.missing : err.message
        if (!dialog.open) message(problem)
      }
    })
    $('packs-progress').hidden = true
    if (problem) fail(problem)
    else if (done && dialog.open) {
      message(done)
      $('packs-dialog-status').scrollIntoView({ block: 'nearest' })
    }
  }

  zone.onclick = () => input.click()
  input.onchange = () => {
    const files = [...input.files]
    input.value = ''
    importPack(files)
  }
  const ddInput = $('packs-import-dd-file')
  $('packs-import-dd-btn').onclick = () => ddInput.click()
  ddInput.onchange = () => {
    const files = [...ddInput.files]
    ddInput.value = ''
    importPack(files, kinds.dungeondraft)
  }
  let depth = 0
  const glow = change => {
    depth = Math.max(0, change)
    zone.classList.toggle('over', depth > 0 && !busy)
  }
  dialog.addEventListener('dragenter', event => { if (hasFiles(event)) glow(depth + 1) })
  dialog.addEventListener('dragleave', event => { if (hasFiles(event)) glow(depth - 1) })
  dialog.addEventListener('dragover', event => {
    if (!hasFiles(event)) return
    event.preventDefault()
    // The page refuses drops while a window is open. This window is the exception.
    event.stopPropagation()
    event.dataTransfer.dropEffect = managed && !busy ? 'copy' : 'none'
  })
  dialog.addEventListener('drop', event => {
    if (!hasFiles(event)) return
    event.preventDefault()
    glow(0)
    if (!managed) return
    const files = [...event.dataTransfer.files]
    importPack(files, files.some(file => kinds.dungeondraft.ending.test(file.name)) ? kinds.dungeondraft : kinds.zip)
  })

  async function open() {
    if (!busy) {
      status('')
      fail('')
    }
    render()
    if (!dialog.open) dialog.showModal()
    if (busy) return
    try { await refresh() }
    catch (err) { status(err.message, true) }
  }
  for (const id of ['packs-pill', 'engine-manage-packs', 'props-empty-packs', 'materials-empty-packs']) $(id).onclick = open

  $('packs-pill').prepend(icon('layers'))
  rows = manifest.packs
  render()
  refresh().catch(() => {})
  return { open, refresh: () => busy ? Promise.resolve() : refresh().catch(() => {}) }
}

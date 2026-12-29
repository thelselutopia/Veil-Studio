/* Pack Builder: bundle the open project's own content into a .zip that anyone can import.
 * Names from the project and server messages are always written with textContent.
 */
import { api, el, icon, plural, post, relativeUrl, titleCase } from './ui_helpers.js'

const MB = 1024 * 1024
const LIMIT_MB = 250
const SLUG = /^[a-z0-9][a-z0-9_-]{1,47}$/
// The version becomes part of the file name.
const VERSION = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,23}$/
const lines = text => text.replace(/\r\n?/g, '\n')
const labels = { title: 'Title', id: 'Pack Slug', version: 'Version', author: 'Author', description: 'Description' }

function textProblem(value, limit, multiline = false) {
  if ([...value].length > limit) return 'Use at most ' + limit + ' characters.'
  if (multiline) value = value.replaceAll('\n', '')
  if (/[\\/\x00-\x1f\x7f-\x9f]/.test(value)) return 'Remove slashes and control characters.'
  return ''
}

const groups = [
  { key: 'props', label: 'Props', one: 'prop', many: 'props', id: 'slug', icon: 'cube', how: 'Import a .glb model as a 3D Prop and it shows up here.' },
  { key: 'cast', label: 'Cast', one: 'cast member', many: 'cast', id: 'slug', icon: 'cube', how: 'Import a rigged .glb character as Cast and it shows up here.' },
  { key: 'materials', label: 'Materials', one: 'material', many: 'materials', id: 'slug', icon: 'layers', how: 'Import a PBR texture set as a Material and it shows up here.' },
  { key: 'portraits', label: 'Portraits', one: 'portrait', many: 'portraits', id: 'id', icon: 'sheet', how: 'Import a character picture as a Portrait and it shows up here.' },
  { key: 'scenes', label: 'Saved Scenes', one: 'scene', many: 'scenes', id: 'name', icon: 'film', how: 'Save a scene in Scene Composer and it shows up here.' },
]
const counted = (n, { one, many }) => `${n} ${n === 1 ? one : many}`
const bytes = value => Number.isFinite(value) ? Math.max(0, value) : 0

export function fileSize(value) {
  const size = bytes(value)
  if (size < 1024) return `${size} B`
  if (size < MB) return `${Math.max(1, Math.round(size / 1024))} KB`
  return `${(size / MB).toFixed(size < 100 * MB ? 1 : 0)} MB`
}

/** "Élodie's Tavern!" becomes "elodies-tavern". */
export const slugify = text => String(text ?? '').normalize('NFKD').replace(/[\u0300-\u036f'’]/g, '').toLowerCase()
  .replace(/[^a-z0-9]+/g, '-').replace(/^-+/, '').slice(0, 48).replace(/-+$/, '')

export function initPackBuilder({ $, message, openImport }) {
  const at = name => $('pack-builder-' + name)
  const dialog = $('pack-builder-dialog')
  const form = at('form')
  const tabs = at('tabs')
  const list = at('list')
  const items = Object.fromEntries(groups.map(({ key }) => [key, []]))
  const picked = Object.fromEntries(groups.map(({ key }) => [key, new Set()]))
  let shown = groups[0], project = null, loaded = false, building = false, autoSlug = true, request = 0

  const chosen = ({ key }) => items[key].filter(item => picked[key].has(item.key))
  const total = () => groups.reduce((sum, group) => {
    const rows = chosen(group)
    return { count: sum.count + rows.length, size: sum.size + rows.reduce((n, item) => n + item.size, 0) }
  }, { count: 0, size: 0 })

  // ---- Pack info ----

  const checks = {
    author: value => textProblem(value, 60),
    description: value => textProblem(lines(value), 400, true),
    title: value => value.trim() ? textProblem(value, 80) : 'Give the pack a title.',
    id: value => SLUG.test(value) ? '' : !value ? 'The pack needs a slug.'
      : value.length < 2 ? 'Use at least 2 characters.'
        : value.length > 48 ? 'Use 48 characters or fewer.'
          : /^[^a-z0-9]/.test(value) ? 'Start with a lowercase letter or a number.'
            : 'Use only lowercase letters, numbers, - and _.',
    version: value => VERSION.test(value.trim()) ? '' : 'Use a short version such as 1.0.0, without spaces.',
  }
  const hints = {
    id: () => 'Looks good. This names the pack folder and the .zip.',
  }
  function problem(name) {
    const error = checks[name](at(name).value)
    return error ? labels[name] + ': ' + error : ''
  }

  function showInfo(name, strict = true) {
    const text = problem(name)
    const bad = !!text && strict
    const hint = at(name + '-hint')
    at(name).setAttribute('aria-invalid', bad)
    hint.textContent = bad ? text : text ? hint.dataset.idle ?? '' : hints[name]?.() ?? hint.dataset.idle ?? ''
    hint.classList.toggle('is-bad', bad)
    hint.classList.toggle('is-good', !text && name === 'id')
  }

  at('title').oninput = () => {
    if (autoSlug) {
      at('id').value = slugify(at('title').value)
      showInfo('id', !!at('id').value)
    }
    showInfo('title')
    edited()
  }
  at('id').oninput = () => {
    // Emptying the slug hands it back to the title.
    autoSlug = !at('id').value
    showInfo('id')
    edited()
  }
  for (const name of ['version', 'author', 'description']) at(name).oninput = () => {
    showInfo(name)
    edited()
  }
  at('strip').oninput = edited

  // ---- Content ----

  function row(item, group) {
    const node = el('label', null, 'pack-builder-row')
    const box = el('input')
    box.type = 'checkbox'
    box.checked = picked[group.key].has(item.key)
    box.dataset.item = item.key
    box.onchange = () => {
      picked[group.key][box.checked ? 'add' : 'delete'](item.key)
      edited()
    }
    const thumb = el('span', null, 'pack-builder-thumb')
    if (item.thumb) {
      const image = el('img')
      image.alt = ''
      image.loading = 'lazy'
      image.decoding = 'async'
      image.onerror = () => image.replaceWith(icon(group.icon))
      image.src = item.thumb
      thumb.append(image)
    } else thumb.append(icon(group.icon))
    const text = el('span', null, 'pack-builder-text')
    const title = el('strong', item.title)
    title.title = item.title
    text.append(title)
    if (item.note) text.append(el('small', item.note))
    node.append(box, thumb, text, el('span', fileSize(item.size), 'pack-builder-size'))
    return node
  }

  function showGroup(group) {
    shown = group
    for (const tab of tabs.children) {
      const on = tab.dataset.group === group.key
      tab.setAttribute('aria-selected', on)
      tab.tabIndex = on ? 0 : -1
    }
    list.setAttribute('aria-labelledby', 'pack-builder-tab-' + group.key)
    const rows = items[group.key]
    list.replaceChildren(...rows.map(item => row(item, group)))
    if (!rows.length) {
      const empty = el('div', null, 'pack-builder-none')
      empty.append(icon(group.icon), el('strong', `No ${group.label.toLowerCase()} in this project yet`), el('p', group.how))
      list.append(empty)
    }
    list.scrollTop = 0
    sync()
  }

  for (const group of groups) {
    const tab = el('button', null, 'pack-builder-tab')
    tab.type = 'button'
    tab.id = 'pack-builder-tab-' + group.key
    tab.dataset.group = group.key
    tab.setAttribute('role', 'tab')
    tab.setAttribute('aria-controls', list.id)
    tab.append(el('span', group.label), el('b', '0'))
    tab.onclick = () => showGroup(group)
    tabs.append(tab)
  }
  tabs.onkeydown = event => {
    const buttons = [...tabs.children]
    const i = buttons.indexOf(event.target.closest('[role=tab]'))
    const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: buttons.length - 1 }[event.key]
    if (i < 0 || next == null) return
    event.preventDefault()
    const other = buttons[(next + buttons.length) % buttons.length]
    other.focus()
    other.click()
  }

  function pickAll(on) {
    picked[shown.key] = new Set(on ? items[shown.key].map(item => item.key) : [])
    for (const box of list.querySelectorAll('input[type=checkbox]')) box.checked = on
    edited()
  }
  at('all').onclick = () => pickAll(true)
  at('clear').onclick = () => pickAll(false)

  // ---- Summary and build ----

  /** What still stops the build, in one plain sentence. */
  function blocker({ count, size }) {
    if (!loaded) return ''
    if (!groups.some(({ key }) => items[key].length)) return 'Import something first, then build a pack from it.'
    if (!count) return 'Choose at least one item to pack.'
    if (size > LIMIT_MB * MB) return `A pack can hold up to ${LIMIT_MB} MB. Clear a few items.`
    return Object.keys(checks).map(problem).find(Boolean) ?? ''
  }

  function sync() {
    const sum = total()
    for (const group of groups) {
      const tab = $('pack-builder-tab-' + group.key)
      const n = chosen(group).length, all = items[group.key].length
      tab.querySelector('b').textContent = n ? `${n}/${all}` : all
      tab.classList.toggle('has-picks', n > 0)
    }
    const rows = chosen(shown), all = items[shown.key].length
    at('group-count').textContent = all ? `${rows.length} of ${all} selected` : ''
    at('all').disabled = building || rows.length === all
    at('clear').disabled = building || !rows.length
    at('count').textContent = plural(sum.count, 'item')
    at('total').textContent = fileSize(sum.size)
    at('breakdown').textContent = groups.map(group => [chosen(group).length, group])
      .filter(([n]) => n).map(([n, group]) => counted(n, group)).join(' · ')
    at('meter').value = Math.min(sum.size, LIMIT_MB * MB)
    at('summary').classList.toggle('is-over', sum.size > LIMIT_MB * MB)
    const stop = blocker(sum)
    at('blocker').textContent = building ? 'Copying and checking your files…' : stop
    at('build').disabled = building || !loaded || !!stop
    at('build-label').textContent = building ? 'Building…' : 'Build Pack'
    at('info').disabled = at('content').disabled = building
    form.setAttribute('aria-busy', building)
  }

  function fail(text) {
    at('error').textContent = text
    at('error').hidden = !text
  }

  /** The finished .zip no longer matches the form, so it is put away. */
  function edited() {
    at('result').hidden = true
    fail('')
    sync()
  }

  function showResult(data) {
    const url = relativeUrl(data.download_url)
    if (!url) throw new Error('The pack was built, but the server did not say where to download it.')
    const name = data.filename || `${data.pack_id}.zip`
    const facts = groups.map(group => [bytes(data.counts?.[group.key]), group])
      .filter(([n]) => n).map(([n, group]) => counted(n, group))
    at('result-title').textContent = `${at('title').value.trim()} is ready`
    at('result-facts').textContent = [...facts, fileSize(data.size_bytes)].join(' · ')
    const link = at('download')
    link.href = url
    link.download = name
    at('download-label').textContent = `Download ${name}`
    at('result').hidden = false
  }

  form.onsubmit = async event => {
    event.preventDefault()
    if (building || !loaded || blocker(total())) return
    const body = {
      project_id: project,
      id: at('id').value,
      title: at('title').value.trim(),
      version: at('version').value.trim(),
      author: at('author').value.trim(),
      description: lines(at('description').value).trim(),
      ...Object.fromEntries(groups.map(group => [group.key, chosen(group).map(item => item.key)])),
      strip_png_metadata: at('strip').checked,
    }
    edited()
    building = true
    sync()
    let done = false
    try {
      showResult(await post('packs/build-zip', body))
      done = true
    } catch (err) {
      if (err.status === 409) {
        for (const { key } of groups) picked[key].clear()
        await load()
        fail(loaded ? 'Active project changed. Pack Builder reloaded. Select your items again.' : err.message)
      } else {
        fail(err.status === 400 && /^invalid request parameters$/i.test(err.message)
          ? 'The server refused this pack. Review the selected items and try again.' : err.message)
      }
    }
    building = false
    sync()
    if (!dialog.open) return message(done ? `${body.title} is ready to download in the Pack Builder` : 'The pack was not built. Open the Pack Builder to see why')
    const banner = at(done ? 'result' : 'error')
    banner.scrollIntoView({ block: 'nearest' })
    if (done) at('download').focus({ preventScroll: true })
  }

  // ---- Opening ----

  function reset() {
    form.reset()
    autoSlug = true
    for (const { key } of groups) picked[key].clear()
    for (const name of Object.keys(checks)) showInfo(name, false)
    at('result').hidden = true
    fail('')
  }

  function take(data) {
    for (const group of groups) {
      const seen = new Set()
      items[group.key] = (Array.isArray(data[group.key]) ? data[group.key] : []).flatMap(raw => {
        const key = raw?.[group.id]
        if (typeof key !== 'string' || !key || seen.has(key)) return []
        seen.add(key)
        return [{
          key, title: raw.title || raw.name || titleCase(key), size: bytes(raw.size_bytes),
          note: raw.category ? titleCase(raw.category) : '', thumb: relativeUrl(raw.thumb_url),
        }]
      })
      // Something picked earlier may have been deleted since.
      picked[group.key] = new Set([...picked[group.key]].filter(key => seen.has(key)))
    }
  }

  async function load() {
    const mine = ++request
    loaded = false
    at('loading').textContent = 'Looking through your project…'
    at('loading').hidden = false
    at('empty').hidden = at('chooser').hidden = true
    at('retry').hidden = true
    sync()
    try {
      const data = await api('packs/export-candidates')
      if (mine !== request) return
      const id = data.project?.id ?? null
      if (typeof id !== 'string' || !id.trim()) throw new Error('Missing project ID. Reload Pack Builder.')
      // Another project has other content, so the form starts over.
      if (project !== null && id !== project) reset()
      project = id
      at('project').textContent = data.project?.title || 'this project'
      const before = JSON.stringify(groups.map(chosen))
      take(data)
      if (JSON.stringify(groups.map(chosen)) !== before) at('result').hidden = true
      loaded = true
      const some = groups.some(({ key }) => items[key].length)
      at('loading').hidden = true
      at('empty').hidden = some
      at('chooser').hidden = !some
      showGroup(items[shown.key].length ? shown : groups.find(({ key }) => items[key].length) ?? groups[0])
    } catch (err) {
      if (mine !== request) return
      at('loading').textContent = err.status === 404 ? 'This server cannot build packs. Update the studio server.' : err.message
      at('retry').hidden = false
    }
  }

  at('retry').onclick = load
  at('import').onclick = () => {
    dialog.close()
    openImport()
  }

  reset()
  return {
    async open() {
      if (!dialog.open) dialog.showModal()
      // A build that is still running keeps its form. It shows its result here when it is done.
      if (!building) await load()
    },
  }
}

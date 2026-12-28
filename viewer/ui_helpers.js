/* Shared UI, catalog and API helpers.
 * Every URL produced here is relative to viewer/ so the studio keeps working
 * behind a reverse-proxy subpath. Pack data is always written with textContent.
 */

export function el(tag, text, className) {
  const node = document.createElement(tag)
  if (text != null) node.textContent = text
  if (className) node.className = className
  return node
}

export function icon(id) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  const use = document.createElementNS(svg.namespaceURI, 'use')
  use.setAttribute('href', '#' + id)
  svg.setAttribute('viewBox', '0 0 24 24')
  svg.setAttribute('aria-hidden', 'true')
  svg.append(use)
  return svg
}

export const titleCase = key => String(key ?? '').replace(/[_-]+/g, ' ').trim()
  .replace(/\b\w/g, c => c.toUpperCase()) || 'Other'

// ---- API ----

export async function api(path, options = {}) {
  const response = await fetch('../api/' + path, { cache: 'no-store', ...options })
    .catch(() => { throw new Error('Studio server unavailable') })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    const error = new Error(data.error || `Studio server unavailable (HTTP ${response.status})`)
    error.status = response.status
    throw error
  }
  return data
}

// The server's cross-site guard expects a JSON content type on every POST,
// including the ones without a body.
export function post(path, body) {
  return api(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  })
}

/** Send a file or JSON text with upload progress from 0 to 1. Only XMLHttpRequest can report it. */
export function upload(path, body, { type = 'application/octet-stream', headers = {}, query = {}, onProgress } = {}) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    const search = new URLSearchParams(query).toString()
    request.open('POST', '../api/' + path + (search ? '?' + search : ''))
    request.setRequestHeader('Content-Type', type)
    for (const [name, value] of Object.entries(headers)) request.setRequestHeader(name, value)
    request.upload.onprogress = event => { if (event.lengthComputable) onProgress?.(event.loaded / event.total) }
    request.upload.onload = () => onProgress?.(1)
    request.onerror = () => reject(new Error('The upload did not reach the studio server'))
    request.onload = () => {
      let data = {}
      try { data = JSON.parse(request.responseText) || {} } catch { /* Reported below. */ }
      if (request.status >= 200 && request.status < 300) return resolve(data)
      const error = new Error(data.error || `The studio server refused it (HTTP ${request.status})`)
      error.status = request.status
      reject(error)
    }
    request.send(body)
  })
}

/** The pack id the server gives to the open project's own imports. */
export const PROJECT_PACK = 'custom-imports'
// Props imported before v1.2 only carry the project's pack id.
export const isImport = record => record.imported === true || record.pack_id === PROJECT_PACK

export const plural = (n, noun) => n + ' ' + noun + (n === 1 ? '' : 's')
export const hasFiles = event => [...event.dataTransfer?.types ?? []].includes('Files')

// ---- Catalog ----

// Accept only same-origin paths. A pack must not be able to supply a
// javascript: or remote URL that ends up in a link or an image.
export function relativeUrl(value) {
  if (typeof value !== 'string' || !value || /^[a-z][a-z\d+.-]*:/i.test(value) ||
    /^[\\/]{2}/.test(value) || value.includes('\\')) return null
  return /^\.\.?\//.test(value) ? value : '../' + value.replace(/^\/+/, '')
}

const fileUrl = path => typeof path === 'string' && path
  ? relativeUrl(path.split('/').map(encodeURIComponent).join('/')) : null
const list = value => Array.isArray(value) ? value.filter(item => item && typeof item === 'object') : []
const slugged = value => list(value).filter(item => typeof item.slug === 'string' && item.slug)

function urlsFor(files = {}, urls = {}) {
  const result = {}
  for (const key of new Set([...Object.keys(files), ...Object.keys(urls)])) {
    const url = relativeUrl(urls[key]) ?? fileUrl(files[key])
    if (url) result[key] = url
  }
  return result
}

/** Fill the gaps between ./manifest.json, a live manifest and external packs. */
export function normalizeManifest(raw) {
  const assets = slugged(raw?.assets).map(asset => ({
    ...asset,
    title: asset.title || titleCase(asset.slug),
    collection: asset.collection || asset.category || 'other',
    summary: asset.summary || '',
    features: Array.isArray(asset.features) ? asset.features : [],
    files: asset.files || {},
    urls: urlsFor(asset.files, asset.urls),
  }))
  const materials = slugged(raw?.materials).map(pack => {
    const { maps: files = {}, urls = {} } = pack
    const folder = pack.folder || 'materials/' + pack.slug
    return {
      ...pack,
      folder,
      title: pack.title || titleCase(pack.slug),
      category: pack.category || 'other',
      summary: pack.summary || '',
      maps: files,
      urls: {
        sheet_png: relativeUrl(urls.sheet_png),
        pat_file: relativeUrl(urls.pat_file),
        export_json: relativeUrl(urls.export_json),
        maps: urlsFor({}, urls.maps),
      },
    }
  })
  const images = (value, folder) => slugged(value).map(item => ({
    ...item,
    title: item.title || titleCase(item.slug),
    url: relativeUrl(item.url) ?? fileUrl(`assets/${folder}/${item.slug}.png`),
  }))
  const stage = raw?.stage || {}
  const packs = list(raw?.packs).filter(pack => pack.id)
  return {
    branding: raw?.branding || {},
    ui: { delete_modal: raw?.ui?.delete_modal || {} },
    packs: packs.length ? packs : [{
      id: 'core', title: 'Veil Studio Starter', priority: 0,
      assets: assets.length, materials: materials.length,
    }],
    collections: slugged(raw?.collections),
    assets,
    materials,
    skyboxes: images(raw?.skyboxes, 'skyboxes'),
    backdrops: images(raw?.backdrops, 'backdrops'),
    templates: list(raw?.templates).filter(t => t.id && t.scene && typeof t.scene === 'object'),
    voices: list(raw?.voices).filter(voice => voice.id),
    stage: {
      ...stage,
      comparison_url: relativeUrl(stage.comparison_url) ?? fileUrl(stage.comparison_png),
      presets: slugged(stage.presets).map(preset => ({
        ...preset,
        title: preset.title || titleCase(preset.slug),
        materials: preset.materials || {},
        render_url: relativeUrl(preset.render_url) ?? fileUrl(preset.render_png),
      })),
    },
  }
}

/** Live merged catalog first, then the generated file for static hosting. */
export async function loadManifest() {
  let response
  if (location.protocol !== 'file:') {
    response = await fetch('../api/manifest', { cache: 'no-store' })
  }
  if (!response || response.status === 404) {
    response = await fetch('./manifest.json', { cache: 'no-store' })
  }
  if (!response.ok) throw new Error(`Manifest request failed (HTTP ${response.status})`)
  const data = await response.json().catch(() => { throw new Error('Invalid manifest JSON') })
  if (!Array.isArray(data?.assets) || !Array.isArray(data?.materials)) {
    throw new Error('Manifest requires assets and materials arrays')
  }
  return normalizeManifest(data)
}

// Vehicles lead the first contact strip. A pack can override label and order.
const builtinCollections = {
  vehicles: 'Vehicles', street: 'Street', office: 'Office', apartment: 'Apartment', diner: 'Diner',
  restaurant: 'Restaurant', precinct: 'Precinct', bodega: 'Bodega', alley: 'Alley',
  architecture: 'Architecture', organic: 'Organic', wave1_props: 'Hero Props', cast: 'Cast / Actors',
}

/** Labels and order for the collections that are present in the catalog. */
export function collectionIndex(manifest) {
  const known = new Map(Object.entries(builtinCollections)
    .map(([slug, label], i) => [slug, { label, order: (i + 1) * 10 }]))
  for (const { slug, label, order } of manifest.collections) {
    const base = known.get(slug)
    known.set(slug, {
      label: label || base?.label || titleCase(slug),
      order: Number.isFinite(order) ? order : base?.order ?? Infinity,
    })
  }
  const label = slug => known.get(slug)?.label ?? titleCase(slug)
  const order = slug => known.get(slug)?.order ?? Infinity
  const compare = (a, b) => {
    const [x, y] = [order(a), order(b)]
    return x === y ? label(a).localeCompare(label(b)) : x < y ? -1 : 1
  }
  return { label, compare, slugs: [...new Set(manifest.assets.map(a => a.collection))].sort(compare) }
}

// ---- Cast ----

export const isCast = asset => !!asset?.rigged || asset?.category === 'cast'

export const castGroups = [
  ['pcs', 'PCs'], ['named', 'Named Cast'], ['generic', 'Generic NPCs'], ['monsters', 'Monsters'],
]
const groupWords = [
  ['pcs', /^(pcs?|players?|player characters?|party|hero(es)?)$/],
  ['named', /^(named|named (cast|npcs?)|npc named|major npcs?|leads?|principals?)$/],
  ['generic', /^(generic|generic (cast|npcs?)|npcs?|extras?|crowd|background|minor npcs?)$/],
  ['monsters', /^(monsters?|creatures?|beasts?|enem(y|ies)|bestiary)$/],
]
// Only used when a pack does not say which group an actor belongs to.
const creature = /\b(monster|creature|beast|ghoul|zombie|undead|wraith|shade|spect(er|re)|demon|fiend|dragon|troll|ogre|goblin|kobold|orc|redcap|greencap|werewolf|vampire|horror|spawn|swarm|whisperer)s?\b/
const occupation = /\b(agent|attendant|barista|bartender|bouncer|bystander|civilian|clerk|collector|cop|cultist|dancer|driver|elder|enforcer|extra|gangster|goon|guard|guest|lockbreaker|mobster|officer|operative|passerby|patron|pedestrian|resident|sniper|soldier|specialist|staff|student|thug|trooper|vendor|waiter|waitress|watcher|worker|youth)s?\b/
const plain = value => String(value ?? '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim()

/** Which cast shelf an actor sits on: the pack's own label first, then a sensible guess. */
export function castGroup(asset) {
  const labels = [asset.cast_group, asset.role, asset.category, ...Array.isArray(asset.tags) ? asset.tags : []].map(plain)
  for (const label of labels) {
    const match = groupWords.find(([, words]) => words.test(label))
    if (match) return match[0]
  }
  const name = plain(asset.slug) + ' ' + plain(asset.title)
  return creature.test(name) ? 'monsters' : occupation.test(name) ? 'generic' : 'named'
}

/** Filter options [key, label, count] for the props or the cast in the catalog. Empty shelves are left out. */
export function shelves(assets, cast, collections) {
  if (!assets.length) return []
  const count = test => assets.filter(test).length
  const groups = cast
    ? castGroups.map(([key, label]) => [key, label, count(a => castGroup(a) === key)])
    : collections.slugs.map(slug => [slug, collections.label(slug), count(a => a.collection === slug)])
  return [['all', cast ? 'All Cast' : 'All Props', assets.length], ...groups.filter(([, , n]) => n)]
}
export const onShelf = (asset, key) => key === 'all' || key === (isCast(asset) ? castGroup(asset) : asset.collection)

const defaultVoices = [
  { id: 'detective', label: 'Lead Detective' },
  { id: 'witness', label: 'Key Witness' },
  { id: 'narrator', label: 'Noir Narrator' },
]

export function voiceOptions(manifest, capabilities) {
  const voices = [manifest.voices, capabilities.voices, defaultVoices].find(v => v.length)
  return voices.map(voice => new Option(voice.label || titleCase(voice.id), voice.id))
}

// ---- Capabilities ----

const setupHints = {
  blender: 'Install Blender 4.2+ for local Cycles renders.',
  ffmpeg: 'Install FFmpeg to mix audio and video on this machine.',
  earshot: 'Install the earshot sound bank for local effects.',
  acestep: 'Start the local ACE-Step music server.',
  zonos3: 'Start the local ZONOS3 voice server.',
  elevenlabs: 'Add an ElevenLabs key in Settings to enable cloud voices.',
  colab: 'Set up the Colab CLI to use cloud GPUs.',
  colab_ideogram: 'Set up the colab-ideogram CLI to make stills on Colab.',
  colab_previs: 'Set up the colab-previs CLI to export and render previs.',
  sign_rescue: 'Install the sign-rescue CLI to patch signs.',
  bloodshot: 'Install Bloodshot and set VEIL_STUDIO_BLOODSHOT_DIR to its folder.',
  colab_foley: 'Set up the Colab foley tool for video-synced sound.',
}

/** What this machine can run. An older server reports nothing, so nothing is blocked. */
export function createCapabilities() {
  let tools = {}
  const listeners = new Set()
  const store = {
    known: false,
    voices: [],
    async refresh() {
      try {
        const data = await api('capabilities')
        tools = data.tools && typeof data.tools === 'object' ? data.tools : {}
        store.voices = list(data.voices).filter(voice => voice.id)
        store.known = true
      } catch (error) {
        // Keep the last answer through a dropped request.
        if (error.status === 404) {
          tools = {}
          store.voices = []
          store.known = false
        }
      }
      for (const listener of listeners) listener()
    },
    onChange(listener) { listeners.add(listener) },
    /** One plain sentence per missing tool, or an empty list when ready. */
    missing(keys) {
      return keys.filter(key => tools[key]?.ready === false)
        .map(key => tools[key].detail || setupHints[key] || titleCase(key) + ' needs setup.')
    },
    detail(keys) {
      return keys.map(key => tools[key]?.detail).filter(Boolean).join(' · ')
    },
  }
  return store
}

// ---- Providers ----

export const tiers = {
  free_local: ['Free Local', 'Runs on this computer and costs nothing'],
  byo_gpu: ['BYO GPU', 'Runs on a GPU you rent or own'],
  byo_api: ['BYO API', 'Uses your own API key. The service bills you directly'],
}
const isRecord = value => !!value && typeof value === 'object' && !Array.isArray(value)

// Stands in for GET /api/providers on an older server, so its built-in tools stay usable.
const builtinProviders = [
  { id: 'local_free', title: 'Local / Free', pricing_tier: 'free_local', jobs: ['audio', 'titles', 'voice_lipsync'],
    modes: { audio: ['sfx', 'ambience', 'score', 'mix'], titles: ['title_card'], voice_lipsync: ['dialogue'] } },
  { id: 'colab_cli', title: 'Colab CLI', pricing_tier: 'byo_gpu', jobs: ['image', 'video', 'voice_lipsync', 'audio'],
    modes: { image: ['generate', 'relight'], video: ['animate'], voice_lipsync: ['lipsync'], audio: ['sfx'] } },
  { id: 'elevenlabs', title: 'ElevenLabs', pricing_tier: 'byo_api', jobs: ['voice_lipsync', 'audio'],
    modes: { voice_lipsync: ['dialogue'], audio: ['sfx', 'ambience'] } },
]

/** Who can run each creative job. `known` is false on servers that predate providers. */
export function createProviders() {
  let request = 0
  const listeners = new Set()
  const store = {
    known: false,
    list: builtinProviders,
    defaults: {},
    templates: [],
    colabStrip: true,
    async refresh() {
      const mine = ++request
      try {
        const data = await api('providers')
        if (mine !== request) return
        store.list = list(data.providers).filter(provider => typeof provider.id === 'string' && provider.id)
        store.defaults = isRecord(data.defaults) ? data.defaults : {}
        store.templates = list(data.webhook_templates)
        store.colabStrip = data.colab_strip_visible !== false
        store.known = true
      } catch (error) {
        if (mine !== request) return
        // Keep the last answer through a dropped request.
        if (error.status === 404) {
          store.list = builtinProviders
          store.defaults = {}
          store.templates = []
          store.colabStrip = true
          store.known = false
        }
      }
      for (const listener of listeners) listener()
    },
    onChange(listener) { listeners.add(listener) },
    get: id => store.list.find(provider => provider.id === id),
    title: id => store.get(id)?.title || titleCase(String(id).replace(/^http:/, '')),
    /** Enabled providers for one job, in the server's order. `mode` can also be a list of accepted modes. */
    choices(job, mode) {
      return store.list.filter(provider => {
        if (provider.enabled === false || !provider.jobs?.includes(job)) return false
        const modes = provider.modes?.[job]
        return !Array.isArray(modes) || [mode].flat().some(name => modes.includes(name))
      })
    },
    /** The provider a card starts on: the saved default, else the first one that is ready. */
    preferred(job, mode) {
      const choices = store.choices(job, mode)
      return choices.find(provider => provider.id === store.defaults[job])
        ?? choices.find(provider => provider.ready === true) ?? choices[0]
    },
  }
  return store
}

/** The form fields a provider declares for one mode. */
export function optionFields(provider, job, mode) {
  const schema = provider?.option_schema
  if (!isRecord(schema)) return []
  const fields = schema[mode] ?? schema[`${job}.${mode}`] ?? schema[job]
  return list(Array.isArray(fields) ? fields : fields?.[mode]).map(normalizeField).filter(Boolean)
}

export function normalizeField(raw) {
  const key = raw.key ?? raw.name ?? raw.id
  if (typeof key !== 'string' || !key) return null
  const choices = raw.options ?? raw.choices ?? raw.enum
  const word = String(raw.type ?? '').toLowerCase()
  const type = Array.isArray(choices) ? 'select'
    : /^(bool|check|toggle|switch)/.test(word) ? 'checkbox'
      : /^(int|num|float|range)/.test(word) ? 'number'
        : /^(textarea|multiline)/.test(word) ? 'textarea'
          : /^(json|object)/.test(word) ? 'json'
            : /^(password|secret)/.test(word) ? 'secret'
              : ['image', 'video', 'audio'].includes(word) ? word
                : word === 'file' ? raw.kind || 'file' : 'text'
  return {
    key, type,
    label: raw.label || raw.title || titleCase(key),
    value: raw.default ?? raw.value,
    help: raw.help || raw.hint || raw.description || '',
    placeholder: raw.placeholder || '',
    required: raw.required === true,
    min: raw.min ?? raw.minimum, max: raw.max ?? raw.maximum,
    step: raw.step ?? (word.startsWith('int') ? 1 : 'any'),
    choices: (Array.isArray(choices) ? choices : []).map(choice => isRecord(choice)
      ? { value: choice.value ?? choice.id, label: String(choice.label ?? choice.title ?? choice.value ?? choice.id) }
      : { value: choice, label: String(choice) }),
  }
}

/** One labelled control. read() returns a typed value, or undefined when it was left empty. */
export function buildField(field, { id, value = field.value, files } = {}) {
  let control
  if (field.type === 'select') {
    control = el('select')
    // An optional menu can stay empty, so the provider's own default applies.
    if (!field.required && (field.value == null || field.value === '')) control.add(new Option('Default', ''))
    for (const { value, label } of field.choices) control.add(new Option(label, String(value)))
  } else if (files && ['image', 'video', 'audio', 'file'].includes(field.type)) {
    control = el('select')
    control.add(new Option('None', ''))
    for (const file of files(field.type)) control.add(new Option(file.name, file.id))
  } else if (field.type === 'textarea' || field.type === 'json') {
    control = el('textarea')
    control.rows = field.type === 'json' ? 6 : 3
    control.spellcheck = field.type !== 'json'
  } else {
    control = el('input')
    control.type = ['checkbox', 'number'].includes(field.type) ? field.type : 'text'
    control.autocomplete = 'off'
    if (field.type === 'number') {
      for (const limit of ['min', 'max', 'step']) if (field[limit] != null) control[limit] = field[limit]
    }
  }
  if (id) control.id = id
  control.dataset.field = field.key
  if (field.required && field.type !== 'checkbox') control.required = true
  if (field.placeholder) control.placeholder = field.placeholder
  if (field.type === 'checkbox') control.checked = value === true
  else if (value != null) control.value = field.type === 'json' ? JSON.stringify(value, null, 2) : String(value)

  const node = el('label', null, field.type === 'checkbox' ? 'check-inline field-check'
    : 'field' + (['textarea', 'json'].includes(field.type) ? ' full' : ''))
  if (field.type === 'checkbox') node.append(control, el('span', field.label))
  else node.append(el('span', field.label), control)
  if (field.help) node.append(el('small', field.help, 'hint'))
  return {
    node, control, key: field.key,
    read() {
      if (field.type === 'checkbox') return control.checked
      const text = control.value.trim()
      if (!text) return undefined
      if (field.type === 'number') return control.valueAsNumber
      if (field.type === 'select') return field.choices.find(choice => String(choice.value) === control.value)?.value
      if (field.type === 'json') {
        try { return JSON.parse(text) } catch { throw new Error(`${field.label} is not valid JSON.`) }
      }
      return text
    },
  }
}

export function tierBadge(tier) {
  const [label, hint] = tiers[tier] ?? [titleCase(tier), '']
  const badge = el('span', label, 'tier-badge' + (tiers[tier] ? ' ' + tier : ''))
  badge.title = hint
  return badge
}

/** Why a provider cannot run yet, in plain sentences. Empty when it is ready. */
export function providerGaps(provider) {
  if (provider.ready !== false) return []
  if (provider.detail) return [provider.detail]
  const missing = Array.isArray(provider.missing) ? provider.missing.filter(item => typeof item === 'string') : []
  return [`${provider.title || titleCase(provider.id)} needs setup in Settings${missing.length ? ': ' + missing.join(', ') : ''}.`]
}

/** Everything that stops one action: its provider, its tools, or both. */
export const gapsIn = (capabilities, { tools = [], provider }) =>
  [...provider ? providerGaps(provider) : [], ...capabilities.missing(tools)]

/** Draw a Ready / Setup Required pill, with the fix spelled out beside it. */
export function capabilityRow(holder, capabilities, checks) {
  holder.className = 'cap-row'
  holder.hidden = !capabilities.known
  if (!capabilities.known) return
  const hints = new Set()
  const pills = checks.map(({ tools = [], local, label, provider }) => {
    const missing = gapsIn(capabilities, { tools, provider })
    for (const hint of missing) hints.add(hint)
    const text = missing.length ? 'Setup Required' : local ? 'Ready ($0)' : 'Ready'
    const pill = el('span', (label ? label + ' · ' : '') + text, 'cap-pill ' + (missing.length ? 'setup' : 'ready'))
    pill.title = missing.join(' ') || provider?.detail || capabilities.detail(tools) || 'Everything this needs is available.'
    return pill
  })
  holder.replaceChildren(...pills, ...[...hints].map(hint => el('small', hint, 'cap-hint')))
}

const lanes = { local_fast: 'Local Fast', local_blender: 'Local Render', cloud_colab: 'Cloud GPU', cloud_api: 'Cloud API' }
export function laneBadge(job) {
  if (!job.lane) return null
  const badge = el('span', lanes[job.lane] || titleCase(job.lane), 'job-lane ' + (lanes[job.lane] ? job.lane : ''))
  badge.title = 'Jobs in different lanes run at the same time'
  return badge
}

// ---- Dialogs and keys ----

/** Studio-styled yes/no question. Escape and the backdrop cancel. */
export function confirmDialog({ title, body, confirm, cancel = 'Cancel', danger = false }) {
  return new Promise(resolve => {
    const dialog = el('dialog', null, 'confirm-dialog')
    const heading = el('h2', title)
    const copy = el('p', body)
    heading.id = 'confirm-dialog-title'
    copy.id = 'confirm-dialog-body'
    dialog.setAttribute('aria-labelledby', heading.id)
    dialog.setAttribute('aria-describedby', copy.id)
    const head = el('div', null, 'panel-head')
    const close = el('button', null, 'icon')
    close.setAttribute('aria-label', cancel)
    close.append(icon('close'))
    head.append(heading, close)
    const no = el('button', cancel, 'btn-secondary')
    const yes = el('button', confirm, danger ? 'btn-danger' : 'btn-primary')
    no.dataset.choice = 'cancel'
    yes.dataset.choice = 'confirm'
    for (const button of [close, no, yes]) button.type = 'button'
    const actions = el('div', null, 'confirm-actions')
    actions.append(no, yes)
    const content = el('div', null, 'confirm-body')
    content.append(copy, actions)
    dialog.append(head, content)
    close.onclick = no.onclick = () => dialog.close()
    yes.onclick = () => dialog.close('confirm')
    dialog.onclick = event => { if (event.target === dialog) dialog.close() }
    dialog.onclose = () => {
      dialog.remove()
      resolve(dialog.returnValue === 'confirm')
    }
    document.body.append(dialog)
    dialog.showModal()
    no.focus()
  })
}

export const isFormField = node => !!node?.closest?.('input, textarea, select, [contenteditable]')

/** Linear undo history of JSON snapshots.
 * Changes that share a gesture (a drag, a slider, typing) become one step.
 */
export function createHistory(limit = 100) {
  let undo = [], redo = [], present, saved, gesture
  const swap = (from, to) => {
    if (!from.length) return null
    to.push(present)
    present = from.pop()
    gesture = null
    return JSON.parse(present)
  }
  return {
    get canUndo() { return undo.length > 0 },
    get canRedo() { return redo.length > 0 },
    get dirty() { return present !== saved },
    get snapshot() { return present },
    reset(state) {
      undo = []
      redo = []
      gesture = null
      present = saved = JSON.stringify(state)
    },
    record(state, key = null) {
      const next = JSON.stringify(state)
      if (next === present) return
      if (!key || key !== gesture) {
        undo.push(present)
        if (undo.length > limit) undo.shift()
      }
      redo = []
      gesture = key
      present = next
    },
    endGesture() { gesture = null },
    markSaved(snapshot) { saved = snapshot },
    undo: () => swap(undo, redo),
    redo: () => swap(redo, undo),
  }
}

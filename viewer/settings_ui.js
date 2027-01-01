/* Settings: tool paths, local services, default providers, AI provider keys and custom HTTP providers.
 * API keys only ever travel from this window to the server. The server answers with a status and never
 * with the key, so nothing here can show one. Everything on screen is written with textContent.
 */
import { api, buildField, confirmDialog, el, icon, normalizeField, post, providerGaps, tierBadge, titleCase } from './ui_helpers.js'

const isRecord = value => !!value && typeof value === 'object' && !Array.isArray(value)
const read = (object, path) => path.split('.').reduce((node, key) => node?.[key], object)
function write(object, path, value) {
  const keys = path.split('.')
  const last = keys.pop()
  let node = object
  for (const key of keys) node = node[key] ??= {}
  node[last] = value
}

const toolFields = [
  ['blender', 'Blender'], ['ffmpeg', 'FFmpeg'], ['bloodshot_dir', 'Bloodshot folder'], ['earshot', 'earshot'],
  ['colab', 'Colab CLI'], ['colab_ideogram', 'colab-ideogram'], ['colab_previs', 'colab-previs'],
  ['sign_rescue', 'sign-rescue'], ['colab_foley', 'colab-foley'],
]
const serviceFields = [
  ['acestep_url', 'ACE-Step', 'http://127.0.0.1:8085'], ['zonos3_url', 'ZONOS3', 'http://127.0.0.1:1919'],
  ['comfyui_url', 'ComfyUI', 'http://127.0.0.1:8188'], ['mirli_url', 'Mirli', 'http://127.0.0.1:17494'],
  ['voicestudio_url', 'VoiceStudio', 'http://127.0.0.1:3900'],
]
export const jobLabels = {
  image: 'Image', video: 'Video', voice_lipsync: 'Voice & Lip-Sync', audio: 'Audio', titles: 'Titles',
}
const jobModes = {
  image: ['generate', 'relight'], video: ['animate'], voice_lipsync: ['lipsync', 'dialogue'],
  audio: ['sfx', 'ambience', 'score'], titles: ['title_card'],
}
const stripChoices = [
  { value: 'auto', label: 'Auto (only when Colab is set up)' },
  { value: 'always', label: 'Always show' },
  { value: 'never', label: 'Hide' },
]
const text = (key, label, extra) => ({ key, label, type: 'text', ...extra })
const choice = (key, label, options) => ({ key, label, type: 'select', options, required: true })

const builtins = [
  { id: 'local_free', title: 'Local / Free', tier: 'free_local',
    about: 'Blender, FFmpeg, Bloodshot, earshot, ACE-Step and ZONOS3 on this computer. Set their paths under General & Paths.' },
  { id: 'google_gemini', title: 'Google Gemini', tier: 'byo_api', secret: 'GEMINI_API_KEY',
    about: 'Stills, relighting, and Omni video with sound that you can keep refining in plain words.',
    fields: [
      text('video_model', 'Video model'), text('image_model', 'Image model'), text('imagen_model', 'Imagen model'),
      choice('default_resolution', 'Video resolution', ['360p', '720p', '1080p', '4k']),
      choice('default_aspect', 'Aspect', ['16:9', '9:16', '1:1', '4:3', '3:4', '3:2', '2:3', '5:4', '4:5', '21:9']),
      { key: 'relax_safety', label: 'Relax text safety by default', type: 'boolean' },
    ] },
  { id: 'openai', title: 'OpenAI', tier: 'byo_api', secret: 'OPENAI_API_KEY',
    about: 'Photoreal 35mm relighting and still generation with GPT Image models.',
    fields: [
      text('image_model', 'Image model'),
      choice('default_quality', 'Default quality', ['auto', 'low', 'medium', 'high']),
      choice('default_aspect', 'Aspect', ['16:9', '9:16', '1:1', '4:3', '3:4', '3:2', '2:3', '21:9']),
    ] },
  { id: 'colab_cli', title: 'Colab CLI', tier: 'byo_gpu',
    about: 'Ideogram, MiniMax H3, LTX-2.5 and foley on your own Colab account. The CLI keeps its own sign-in, so there is no key here.',
    fields: [text('r2_bucket', 'R2 model bucket (optional)')] },
  { id: 'runpod', title: 'RunPod Serverless', tier: 'byo_gpu', secret: 'RUNPOD_API_KEY',
    about: 'Your own serverless endpoints. Fill in only the jobs you use.',
    fields: [
      ...Object.entries(jobLabels).filter(([job]) => job !== 'titles')
        .map(([job, label]) => text('endpoints.' + job, label + ' endpoint ID')),
      choice('payload_preset', 'Payload preset', [
        { value: 'wan_i2v_v1', label: 'Wan image to video' },
        { value: 'comfyui_worker', label: 'ComfyUI worker' },
        { value: 'custom_json', label: 'Custom JSON' },
      ]),
    ] },
  { id: 'comfyui', title: 'ComfyUI', tier: 'byo_gpu', secret: 'COMFYUI_API_KEY',
    about: 'A ComfyUI server on this computer, your network or the web. The key is only needed for hosted servers.',
    fields: [
      text('url', 'Server URL', { placeholder: 'http://127.0.0.1:8188' }),
      { key: 'allow_private_network', label: 'Allow addresses on my local network', type: 'boolean' },
    ] },
  { id: 'elevenlabs', title: 'ElevenLabs', tier: 'byo_api', secret: 'ELEVENLABS_API_KEY',
    about: 'Cast voices, prompted sound effects and ambience.',
    fields: [text('model_id', 'Voice model')] },
]

// Used when the server does not send its own templates.
const fallbackTemplates = [
  { id: 'fal_ai', title: 'fal.ai', jobs: ['video'], mode: 'async_poll',
    submit_url: 'https://queue.fal.run/fal-ai/kling-video/v2/master/image-to-video',
    auth: { header: 'Authorization', prefix: 'Key ' },
    payload_template: { prompt: '$prompt', image_url: '$image_data_uri', duration: '$duration' },
    response_mapping: { status_url_path: 'status_url', result_url_path: 'response_url', status_path: 'status',
      done_values: ['COMPLETED'], fail_values: ['FAILED', 'CANCELLED'], output_url_path: 'video.url', output_ext: '.mp4' } },
  { id: 'replicate', title: 'Replicate', jobs: ['video'], mode: 'async_poll',
    submit_url: 'https://api.replicate.com/v1/models/OWNER/MODEL/predictions',
    auth: { header: 'Authorization', prefix: 'Bearer ' },
    payload_template: { input: { prompt: '$prompt', image: '$image_data_uri' } },
    response_mapping: { status_url_path: 'urls.get', status_path: 'status', done_values: ['succeeded'],
      fail_values: ['failed', 'canceled'], output_url_path: 'output', output_ext: '.mp4' } },
  { id: 'higgsfield', title: 'Higgsfield', jobs: ['video'], mode: 'async_poll', submit_url: '',
    auth: { header: 'Authorization', prefix: 'Bearer ' },
    payload_template: { prompt: '$prompt', image_url: '$image_data_uri', duration: '$duration' },
    response_mapping: { status_url_path: 'status_url', status_path: 'status', done_values: ['completed'],
      fail_values: ['failed'], output_url_path: 'video.url', output_ext: '.mp4' } },
  { id: 'generic_json', title: 'Generic JSON API', jobs: ['image'], mode: 'sync', submit_url: '',
    auth: { header: 'Authorization', prefix: 'Bearer ' },
    payload_template: { prompt: '$prompt' },
    response_mapping: { output_url_path: 'url', output_ext: '.png' } },
]
const slug = value => String(value ?? '').toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^[_-]+|[_-]+$/g, '').slice(0, 64)

export function initSettings({ $, message, manifest, providers, capabilities, onChange, onPlugins }) {
  const dialog = $('settings-dialog')
  let settings = {}, secrets = {}, probes = {}
  let general = [], cards = new Map()
  let request = 0

  function status(node, words = '', failed = false) {
    node.classList.toggle('err', failed)
    node.textContent = words
  }
  const explain = error => error.status === 404
    ? 'This studio server does not have Settings yet. Update it and restart.' : error.message

  function button(label, className, action) {
    const node = el('button', label, className)
    node.type = 'button'
    node.onclick = action
    return node
  }

  // One request per button at a time, with its result written beside it.
  async function run(node, line, busy, action) {
    node.disabled = true
    status(line, busy)
    try { status(line, await action() || '') }
    catch (error) { status(line, explain(error), true) }
    finally { node.disabled = false }
  }

  /** Only the fields that differ from what is saved. Resending a default would override the server's environment. */
  function collect(fields, base, patch = {}) {
    for (const field of fields) {
      const value = field.read() ?? (field.control.type === 'number' ? undefined : field.json ? {} : '')
      const saved = read(settings, base + field.key) ?? ''
      if (value !== undefined && JSON.stringify(value) !== JSON.stringify(saved)) write(patch, base + field.key, value)
    }
    return patch
  }

  function absorb(data) {
    if (isRecord(data?.settings)) settings = data.settings
    if (isRecord(data?.secrets)) secrets = data.secrets
    if (isRecord(data?.tool_probes)) probes = data.tool_probes
  }

  async function save(patch) {
    absorb(await post('settings', patch))
    await changed()
  }

  /** The server uses new settings at once, so the rest of the studio follows without a reload. */
  async function changed() {
    await Promise.all([providers.refresh(), capabilities.refresh()])
    for (const card of cards.values()) card.sync()
    onChange?.()
  }

  // ---- Tabs ----
  const tabs = [...$('settings-tabs').children]
  function showTab(tab, focus = false) {
    for (const other of tabs) {
      const on = other === tab
      other.setAttribute('aria-selected', on)
      other.tabIndex = on ? 0 : -1
      $(other.getAttribute('aria-controls')).hidden = !on
    }
    $('settings-scroll').scrollTop = 0
    if (focus) tab.focus()
    if (tab.dataset.settingsTab === 'plugins') loadPlugins()
  }
  tabs.forEach((tab, i) => {
    tab.onclick = () => showTab(tab)
    tab.onkeydown = event => {
      const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: tabs.length - 1 }[event.key]
      if (next == null) return
      event.preventDefault()
      showTab(tabs[(next + tabs.length) % tabs.length], true)
    }
  })

  // ---- General & Paths ----
  function probePill(name) {
    const probe = probes[name] ?? {}
    const ready = probe === true || probe.ready === true
    const pill = el('span', ready ? 'Ready' : 'Missing', 'cap-pill ' + (ready ? 'ready' : 'setup'))
    pill.dataset.probe = name
    pill.title = typeof probe.detail === 'string' ? probe.detail : ''
    return pill
  }

  function renderProbes() {
    for (const pill of $('settings-tools').querySelectorAll('[data-probe]')) pill.replaceWith(probePill(pill.dataset.probe))
  }

  function renderGeneral() {
    general = []
    const add = (path, raw) => {
      const field = buildField(normalizeField({ ...raw, key: path }),
        { id: 'set-' + path.replaceAll('.', '-').replaceAll('_', '-'), value: read(settings, path) })
      general.push(field)
      return field.node
    }
    $('settings-tools').replaceChildren(...toolFields.map(([name, label]) => {
      const node = add('tools.' + name, text(name, label, { placeholder: 'Found automatically' }))
      const caption = node.firstElementChild
      const row = el('div', null, 'field-caption')
      caption.replaceWith(row)
      row.append(caption, probePill(name))
      return node
    }))
    $('settings-services').replaceChildren(...serviceFields.map(([name, label, usual]) =>
      add('services.' + name, text(name, label, { placeholder: usual }))))
    $('settings-defaults').replaceChildren(...Object.entries(jobLabels).map(([job, label]) => {
      const options = providers.list.filter(provider => provider.enabled !== false && provider.jobs?.includes(job))
        .map(provider => ({ value: provider.id, label: provider.title || provider.id }))
      const saved = read(settings, 'defaults.' + job)
      // A default that is switched off right now is still shown, so saving cannot drop it silently.
      if (saved && saved !== 'auto' && !options.some(option => option.value === saved)) {
        options.push({ value: saved, label: providers.title(saved) + ' (off)' })
      }
      return add('defaults.' + job, choice(job, label, [{ value: 'auto', label: 'Auto ($0 · local only)' }, ...options]))
    }))
    $('settings-workspace').replaceChildren(
      add('workspace.default_cycles_samples', { label: 'Default Cycles samples', type: 'integer', min: 1, max: 512 }),
      add('workspace.show_colab_strip', choice('strip', 'Colab top-bar strip', stripChoices)),
      add('workspace.strip_output_metadata', { label: 'Remove hidden metadata from finished stills', type: 'boolean' }),
    )
  }

  $('settings-general').onsubmit = event => {
    event.preventDefault()
    run($('settings-save'), $('settings-status'), 'Saving…', async () => {
      const patch = {}
      for (const field of general) {
        // An emptied service address goes back to its usual one.
        const usual = serviceFields.find(([name]) => field.key === 'services.' + name)?.[2]
        if (usual && !field.control.value.trim()) field.control.value = usual
      }
      collect(general, '', patch)
      // ComfyUI's address is also on its provider card. Both always say the same.
      const comfy = read(patch, 'services.comfyui_url')
      if (comfy) write(patch, 'providers.comfyui.url', comfy)
      if (!Object.keys(patch).length) return 'Nothing changed.'
      await save(patch)
      cards.get('comfyui')?.set('url', read(settings, 'providers.comfyui.url'))
      absorb(await api('settings'))
      renderProbes()
      message('Settings saved')
      return 'Saved. The studio is using these now.'
    })
  }

  // ---- API keys ----
  const sources = { secrets_file: 'Configured via Settings', env: 'Configured via Env', env_file: 'Configured via Env File' }

  function keyRow(key, label) {
    const row = el('div', null, 'key-row')
    row.dataset.secret = key
    const badge = el('span', null, 'cap-pill')
    badge.dataset.role = 'key-status'
    const input = el('input')
    input.type = 'password'
    input.autocomplete = 'new-password'
    input.spellcheck = false
    input.placeholder = 'Paste a key to save it'
    input.setAttribute('aria-label', label + ' API key')
    const line = el('div', null, 'mini-status')
    line.setAttribute('role', 'status')

    function sync() {
      const state = secrets[key] ?? {}
      badge.textContent = state.configured ? sources[state.source] ?? 'Configured' : 'Not Configured'
      badge.className = 'cap-pill ' + (state.configured ? 'ready' : 'setup')
      clear.hidden = state.source !== 'secrets_file'
      input.placeholder = state.configured ? 'Paste a new key to replace it' : 'Paste a key to save it'
    }
    async function store(node, body, busy, done) {
      await run(node, line, busy, async () => {
        const data = await post('settings/secrets', { key, ...body })
        input.value = ''
        if (isRecord(data.status)) secrets[key] = data.status
        await changed()
        return done()
      })
    }
    const saveKey = button('Save Key', 'btn-secondary', () => {
      const value = input.value.trim()
      if (!value) {
        status(line, 'Paste a key first.', true)
        return input.focus()
      }
      store(saveKey, { value }, 'Saving key…', () => 'Key saved. It cannot be shown again.')
    })
    const clear = button('Clear Key', 'btn-ghost', () => store(clear, { clear: true }, 'Clearing key…',
      () => secrets[key]?.configured ? 'Saved key cleared. The one from your environment is used now.' : 'Key cleared.'))
    input.onkeydown = event => {
      if (event.key !== 'Enter') return
      event.preventDefault()
      saveKey.click()
    }
    const head = el('div', null, 'field-caption')
    head.append(el('span', 'API key'), badge)
    const controls = el('div', null, 'key-controls')
    controls.append(input, saveKey, clear)
    row.append(head, controls, line)
    sync()
    return { row, sync, forget: () => { input.value = '' } }
  }

  // ---- Provider cards ----
  function fieldsFor(spec, info) {
    const fields = [...spec.fields ?? []]
    if (spec.id === 'elevenlabs') {
      const roles = new Map([['detective', 'Lead Detective'], ['witness', 'Key Witness'], ['narrator', 'Noir Narrator']])
      for (const voice of [...manifest.voices, ...capabilities.voices]) roles.set(voice.id, voice.label || titleCase(voice.id))
      for (const role of Object.keys(read(settings, 'providers.elevenlabs.voices') ?? {})) {
        if (!roles.has(role)) roles.set(role, titleCase(role))
      }
      for (const [role, label] of roles) fields.push(text('voices.' + role, label + ' voice ID'))
    }
    // Anything else the provider declares is added below the fields this window already knows.
    const known = new Set(fields.flatMap(field => [field.key, field.key.split('.')[0]]))
    for (const raw of Array.isArray(info?.config_schema) ? info.config_schema : []) {
      const field = isRecord(raw) && normalizeField(raw)
      if (!field || field.type === 'secret' || field.key === 'enabled' || known.has(field.key) ||
        known.has(field.key.split('.')[0]) || (info.secret_keys ?? []).includes(field.key)) continue
      fields.push(raw)
    }
    return fields.map(normalizeField)
  }

  function cardShell(id, title, tier, about) {
    const node = el('article', null, 'provider-card')
    node.dataset.providerCard = id
    const head = el('div', null, 'provider-head')
    const name = el('div', null, 'provider-name')
    const ready = el('span', null, 'cap-pill')
    ready.dataset.role = 'ready'
    name.append(el('h4', title), tierBadge(tier), ready)
    head.append(name)
    const jobs = el('p', about, 'hint')
    node.append(head, jobs)
    const line = el('div', null, 'mini-status')
    line.dataset.role = 'test-status'
    line.setAttribute('role', 'status')
    function syncReady() {
      const info = providers.get(id)
      const gaps = info ? providerGaps(info) : []
      const off = info?.enabled === false
      ready.hidden = !info || info.ready == null
      ready.textContent = off ? 'Off' : gaps.length ? 'Setup Required' : 'Ready'
      ready.className = 'cap-pill ' + (off ? 'off' : gaps.length ? 'setup' : 'ready')
      ready.title = gaps.join(' ') || info?.detail || ''
      if (id === 'local_free' && !off) {
        ready.textContent = 'Check each task'
        ready.className = 'cap-pill'
        jobs.textContent = info?.detail || about
      }
    }
    return { node, head, line, syncReady }
  }

  async function test(node, line, id, draft) {
    node.disabled = true
    status(line, 'Testing the connection…')
    try {
      const data = await post('providers/test', { provider: id, ...(draft && Object.keys(draft).length ? { draft } : {}) })
      const latency = Number.isFinite(data.latency_ms) ? ` · ${Math.round(data.latency_ms)} ms` : ''
      status(line, `${data.ok ? 'OK' : 'Error'}${latency}${data.detail ? ' · ' + data.detail : ''}`, !data.ok)
    } catch (error) { status(line, 'Error · ' + explain(error), true) }
    finally { node.disabled = false }
  }

  function providerSwitch(title, isOn, flip) {
    const node = button(null, 'switch', () => flip(!isOn()))
    const label = el('span')
    node.setAttribute('role', 'switch')
    node.setAttribute('aria-label', 'Use ' + title)
    node.append(el('i'), label)
    return { node, sync() {
      node.setAttribute('aria-checked', isOn())
      label.textContent = isOn() ? 'On' : 'Off'
    } }
  }

  function builtinCard(spec) {
    const { id } = spec
    const base = 'providers.' + id + '.'
    const info = providers.get(id)
    const title = info?.title || spec.title
    const { node, head, line, syncReady } = cardShell(id, title, info?.pricing_tier || spec.tier, spec.about)
    const enabled = providerSwitch(title, () => read(settings, base + 'enabled') !== false, on =>
      run(enabled.node, line, on ? 'Turning on…' : 'Turning off…', async () => {
        await save({ providers: { [id]: { enabled: on } } })
        return `${title} is ${on ? 'on' : 'off'}.`
      }))
    head.append(enabled.node)

    const keys = [...new Set([spec.secret, ...info?.secret_keys ?? []].filter(Boolean))]
      .map(key => keyRow(key, title + (spec.secret && key !== spec.secret ? ' ' + key : '')))
    node.append(...keys.map(key => key.row))

    const fields = fieldsFor(spec, info).map(field => ({
      ...buildField(field, { id: `set-${id}-${field.key.replaceAll('.', '-')}`, value: read(settings, base + field.key) ?? field.value }),
      json: field.type === 'json',
    }))
    function draft() {
      const values = {}
      for (const field of fields) {
        const value = field.read()
        if (value !== undefined) write(values, field.key, value)
        else if (field.control.type !== 'number') write(values, field.key, field.json ? {} : '')
      }
      return values
    }
    const actions = el('div', null, 'provider-actions')
    if (fields.length) {
      const grid = el('div', null, 'form-grid')
      grid.append(...fields.map(field => field.node))
      node.append(grid)
      const saveFields = button('Save', 'btn-secondary', () => run(saveFields, line, 'Saving…', async () => {
        const patch = collect(fields, base)
        const url = id === 'comfyui' && read(patch, base + 'url')
        if (url) patch.services = { comfyui_url: url }
        if (!Object.keys(patch).length) return 'Nothing changed.'
        await save(patch)
        const twin = url && general.find(field => field.key === 'services.comfyui_url')
        if (twin) twin.control.value = url
        return title + ' settings saved.'
      }))
      saveFields.setAttribute('aria-label', `Save ${title} settings`)
      actions.append(saveFields)
    }
    const tester = button('Test Connection', 'btn-ghost', () => {
      try { test(tester, line, id, draft()) } catch (error) { status(line, error.message, true) }
    })
    tester.setAttribute('aria-label', 'Test Connection to ' + title)
    actions.append(tester, el('small', 'Free. Nothing is generated.', 'hint'))
    node.append(actions, line)
    return {
      node,
      sync() {
        enabled.sync()
        syncReady()
        for (const key of keys) key.sync()
      },
      forget: () => keys.forEach(key => key.forget()),
      set(path, value) {
        const field = fields.find(field => field.key === path)
        if (field && value != null) field.control.value = value
      },
    }
  }

  // ---- Custom HTTP providers ----
  const customList = () => {
    const saved = read(settings, 'providers.custom_http')
    return Array.isArray(saved) ? saved.filter(item => isRecord(item) && item.id) : []
  }
  const secretFor = config => config.auth?.secret_key || 'custom:' + config.id

  function customCard(config) {
    const id = 'http:' + config.id
    const title = config.title || titleCase(config.id)
    const jobs = (config.jobs ?? []).map(job => jobLabels[job] ?? titleCase(job)).join(', ')
    const { node, head, line, syncReady } = cardShell(id, title, 'byo_api', `Custom HTTP provider for ${jobs || 'no jobs yet'}.`)
    const current = () => customList().find(item => item.id === config.id)
    const enabled = providerSwitch(title, () => current()?.enabled !== false, on =>
      run(enabled.node, line, on ? 'Turning on…' : 'Turning off…', async () => {
        await save({ providers: { custom_http: customList().map(item => item.id === config.id ? { ...item, enabled: on } : item) } })
        return `${title} is ${on ? 'on' : 'off'}.`
      }))
    head.append(enabled.node)
    const key = keyRow(secretFor(config), title)
    const url = el('code', config.submit_url || 'No submit URL yet', 'provider-url')
    url.title = config.submit_url || ''
    const actions = el('div', null, 'provider-actions')
    const tester = button('Test Connection', 'btn-ghost', () => test(tester, line, id))
    tester.setAttribute('aria-label', 'Test Connection to ' + title)
    const edit = button('Edit', 'btn-ghost', () => openForm(current() ?? config, true))
    edit.setAttribute('aria-label', 'Edit ' + title)
    const remove = button('Remove', 'btn-ghost', async () => {
      if (!await confirmDialog({
        title: 'Remove custom provider?', body: `“${title}” and its saved key are removed from this studio.`,
        confirm: 'Remove Provider', cancel: 'Keep Provider', danger: true,
      })) return
      run(remove, line, 'Removing…', async () => {
        // The key goes first. A provider without a key is easier to notice than a key without a provider.
        if (secrets[secretFor(config)]?.source === 'secrets_file') {
          await post('settings/secrets', { key: secretFor(config), clear: true })
        }
        await save({ providers: { custom_http: customList().filter(item => item.id !== config.id) } })
        renderCustom()
        message('Removed ' + title)
      })
    })
    remove.setAttribute('aria-label', 'Remove ' + title)
    actions.append(tester, edit, remove)
    node.append(url, key.row, actions, line)
    return { node, sync() { enabled.sync(); syncReady(); key.sync() }, forget: key.forget, set() {} }
  }

  function renderCustom() {
    for (const id of [...cards.keys()]) if (id.startsWith('http:')) cards.delete(id)
    $('settings-custom').replaceChildren(...customList().map(config => {
      const card = customCard(config)
      cards.set('http:' + config.id, card)
      card.sync()
      return card.node
    }))
  }

  let formFields = null, editing = null, modesFor = null
  function openForm(raw, existing = false) {
    const config = isRecord(raw.config) ? { ...raw.config } : isRecord(raw.provider) ? { ...raw.provider } : { ...raw }
    const title = config.title || raw.title || ''
    editing = existing ? config : null
    modesFor = config
    let id = slug(config.id || raw.id || title)
    // Two providers from the same template get different ids.
    if (!existing) for (let n = 2, stem = id.slice(0, 60); customList().some(item => item.id === id); n++) id = `${stem}_${n}`
    const jobs = Array.isArray(config.jobs) ? config.jobs : []
    const make = (field, value) => buildField(normalizeField(field), { id: 'custom-' + field.key.replaceAll('_', '-'), value })
    formFields = {
      title: make(text('title', 'Name', { required: true }), title),
      id: make(text('id', 'ID', { required: true, help: 'Lowercase letters, digits, - and _' }), id),
      mode: make(choice('mode', 'How it answers', [
        { value: config.mode === 'sync_json' ? 'sync_json' : 'sync', label: 'In one reply' }, { value: 'async_poll', label: 'Queue, then check until done' }]), config.mode || 'sync'),
      submit_url: make(text('submit_url', 'Submit URL', { required: true, placeholder: 'https://…' }), config.submit_url),
      health_url: make(text('health_url', 'Health URL (optional)', { placeholder: 'https://…' }), config.health_url),
      header: make(text('header', 'Key header'), config.auth?.header ?? 'Authorization'),
      prefix: make(text('prefix', 'Key prefix', { placeholder: 'Bearer' }), config.auth?.prefix ?? 'Bearer '),
      allow_private_network: make({ key: 'allow_private_network', label: 'Allow addresses on my local network', type: 'boolean' },
        config.allow_private_network === true),
      payload_template: make({ key: 'payload_template', label: 'Request body (JSON)', type: 'json' }, config.payload_template ?? {}),
      response_mapping: make({ key: 'response_mapping', label: 'Reply mapping (JSON)', type: 'json' }, config.response_mapping ?? {}),
    }
    formFields.id.control.readOnly = existing
    formFields.id.control.pattern = '[a-z0-9][a-z0-9_\\-]{0,63}'
    for (const name of ['submit_url', 'health_url']) formFields[name].node.classList.add('full')
    const jobRow = el('div', null, 'field full')
    jobRow.append(el('span', 'Jobs it can do'))
    const boxes = el('div', null, 'inline-row')
    boxes.setAttribute('role', 'group')
    boxes.setAttribute('aria-label', 'Jobs it can do')
    for (const [job, label] of Object.entries(jobLabels)) {
      const box = make({ key: 'job_' + job, label, type: 'boolean' }, jobs.includes(job))
      box.control.dataset.job = job
      boxes.append(box.node)
    }
    jobRow.append(boxes)
    const { title: name, id: ident, submit_url, health_url, ...rest } = formFields
    const nodes = [name.node, ident.node, jobRow, submit_url.node, health_url.node, ...Object.values(rest).map(field => field.node)]
    if (!existing) {
      const key = el('label', null, 'field full')
      const input = el('input')
      input.type = 'password'
      input.id = 'custom-key'
      input.autocomplete = 'new-password'
      input.placeholder = 'Optional. You can also add it later'
      key.append(el('span', 'API key'), input)
      nodes.push(key)
    }
    $('custom-fields').replaceChildren(...nodes)
    $('custom-save').textContent = existing ? 'Save Provider' : 'Add Provider'
    $('custom-form').hidden = false
    status($('custom-status'))
    name.control.focus()
    $('custom-form').scrollIntoView({ block: 'nearest' })
  }

  function closeForm() {
    $('custom-form').hidden = true
    $('custom-fields').replaceChildren()
    formFields = editing = modesFor = null
  }

  function renderTemplates() {
    const templates = providers.templates.length ? providers.templates : fallbackTemplates
    $('custom-templates').replaceChildren(...templates.map(template => {
      const name = template.label || template.title || template.config?.title || titleCase(template.id)
      const node = button(name, 'chip-btn', () => openForm(template))
      node.dataset.template = template.id ?? ''
      if (typeof template.description === 'string') node.title = template.description
      return node
    }))
  }

  $('custom-add').onclick = () => {
    const panel = $('custom-panel')
    panel.hidden = !panel.hidden
    $('custom-add').setAttribute('aria-expanded', !panel.hidden)
    if (panel.hidden) closeForm()
    else $('custom-templates').firstElementChild?.focus()
  }
  $('custom-cancel').onclick = closeForm
  $('custom-form').onsubmit = event => {
    event.preventDefault()
    run($('custom-save'), $('custom-status'), 'Saving…', async () => {
      const jobs = [...$('custom-fields').querySelectorAll('[data-job]')].filter(box => box.checked).map(box => box.dataset.job)
      if (!jobs.length) throw new Error('Tick at least one job.')
      const id = formFields.id.read()
      if (!editing && customList().some(item => item.id === id)) throw new Error('That ID is already used. Pick another one.')
      const wanted = Array.isArray(modesFor.modes) ? modesFor.modes : []
      const allowed = jobs.flatMap(job => jobModes[job])
      const kept = wanted.filter(mode => allowed.includes(mode))
      const sameJobs = JSON.stringify([...jobs].sort()) === JSON.stringify([...modesFor.jobs ?? []].sort())
      const config = {
        ...editing ?? {},
        id, title: formFields.title.read(), jobs,
        modes: sameJobs && kept.length ? kept : allowed,
        mode: formFields.mode.read(),
        submit_url: formFields.submit_url.read(),
        health_url: formFields.health_url.read() ?? '',
        allow_private_network: formFields.allow_private_network.read(),
        // The prefix keeps its trailing space, so it is not trimmed.
        auth: { header: formFields.header.read() ?? 'Authorization', prefix: formFields.prefix.control.value, secret_key: editing ? secretFor(editing) : 'custom:' + id },
        payload_template: formFields.payload_template.read() ?? {},
        response_mapping: formFields.response_mapping.read() ?? {},
      }
      const key = $('custom-key')?.value.trim()
      const others = customList()
      await save({ providers: { custom_http: editing
        ? others.map(item => item.id === id ? config : item) : [...others, config] } })
      let problem
      if (key) {
        try {
          const data = await post('settings/secrets', { key: 'custom:' + id, value: key })
          if (isRecord(data.status)) secrets['custom:' + id] = data.status
          await changed()
        } catch (error) { problem = error }
      }
      closeForm()
      renderCustom()
      const card = cards.get('http:' + id)?.node
      card?.scrollIntoView({ block: 'nearest' })
      if (problem) throw new Error(`${config.title} was added, but its key was not saved: ${problem.message}`)
      message('Saved ' + config.title)
      return `${config.title} is ready to pick on the Pipeline Desk.`
    })
  }

  // ---- Bridges & Plugins ----
  const pluginStates = {
    enabled: ['Enabled', 'ready'], disabled: ['Disabled', 'off'],
    hash_mismatch: ['Changed on Disk — Re-Approve Required', 'setup'], error: ['Error', 'failed'],
  }
  const permissionLabels = {
    routes: ['Studio routes', 'Adds its own addresses to the studio server'],
    provider: ['AI provider', 'Adds a provider you can pick on Pipeline Desk'],
    toolbar: ['Buttons', 'Adds buttons to the studio'],
    tab: ['Workspace tab', 'Adds a tab to the top bar'],
    jobs: ['Runs jobs', 'Can start jobs in the queue'],
    files_read: ['Reads files', 'Can read files in the open project'],
  }
  const pluginLine = $('settings-plugins-status')
  let pluginRequest = 0, pluginBusy = false

  function pluginCard(plugin) {
    const title = plugin.title || titleCase(plugin.id)
    const state = plugin.status === 'enabled' && !plugin.enabled ? 'disabled' : plugin.status ?? (plugin.enabled ? 'enabled' : 'disabled')
    const [word, look] = pluginStates[state] ?? [titleCase(state), 'off']
    const card = el('article', null, 'plugin-card ' + state)
    card.dataset.plugin = plugin.id

    const head = el('div', null, 'plugin-card-head')
    const name = el('div', null, 'plugin-card-name')
    name.append(el('h4', title))
    if (plugin.version) name.append(el('small', 'v' + String(plugin.version).replace(/^v/i, '')))
    if (plugin.author) name.append(el('small', 'by ' + plugin.author))
    const badge = el('span', word, 'cap-pill ' + look)
    badge.dataset.role = 'plugin-status'
    head.append(name, badge)
    card.append(head)
    if (plugin.description) card.append(el('p', plugin.description, 'hint'))
    if (plugin.error) card.append(el('p', plugin.error, 'plugin-card-error'))

    const permissions = Array.isArray(plugin.permissions) ? plugin.permissions : []
    const allowed = el('div', null, 'plugin-card-permissions')
    allowed.append(el('span', permissions.length ? 'Asks for' : 'Asks for no special permissions', 'plugin-card-label'),
      ...permissions.map(permission => {
        const [label, hint] = permissionLabels[permission] ?? [titleCase(permission), '']
        const node = el('span', label, 'tier-badge')
        node.dataset.permission = permission
        node.title = hint
        return node
      }))
    card.append(allowed)

    const foot = el('div', null, 'plugin-card-foot')
    const hash = typeof plugin.sha256 === 'string' ? plugin.sha256 : ''
    if (hash) {
      const print = el('code', 'SHA-256 ' + hash.slice(0, 12), 'plugin-card-hash')
      print.title = 'Fingerprint of the files on disk: ' + hash
      foot.append(print)
    }
    const actions = el('div', null, 'provider-actions')
    const add = (action, label, className, path, body, busy, done) => {
      const node = button(label, className, () => changePlugin(plugin.id, action, path, body, busy, done))
      node.dataset.action = action
      node.disabled = pluginBusy
      node.setAttribute('aria-label', label + ' ' + title)
      actions.append(node)
    }
    // The fingerprint on screen is the one being approved. The server refuses if the files changed since.
    const approve = hash ? { approve_hash: hash } : {}
    if (state === 'hash_mismatch') {
      add('reapprove', 'Re-Approve', 'btn-primary', 'plugins/reapprove', { id: plugin.id, ...approve }, `Approving ${title}…`, `${title} is approved again.`)
    } else if (plugin.enabled) {
      add('disable', 'Disable', 'btn-secondary', 'plugins/toggle', { id: plugin.id, enabled: false }, `Turning off ${title}…`, `${title} is off.`)
    } else {
      add('enable', 'Enable', 'btn-primary', 'plugins/toggle', { id: plugin.id, enabled: true, ...approve }, `Turning on ${title}…`, `${title} is on.`)
    }
    foot.append(actions)
    card.append(foot)
    return card
  }

  function renderPlugins(rows) {
    const list = $('settings-plugins-list')
    if (rows.length) return list.replaceChildren(...rows.map(pluginCard))
    const empty = el('div', null, 'plugin-card-empty')
    const steps = el('ol')
    const first = el('li', 'Copy the bridge’s folder, such as ')
    first.append(el('code', 'flow-bridge', 'plain'), ' or ', el('code', 'veil-bridge', 'plain'), ', into ',
      el('code', '~/.config/veil-studio/plugins/', 'plain'), ' on the computer that runs the studio.')
    steps.append(first, el('li', 'Press Reload. The bridge appears here, switched off.'),
      el('li', 'Check what it asks for, then press Enable.'))
    empty.append(icon('plug'), el('strong', 'No bridges installed'), steps)
    list.replaceChildren(empty)
  }

  const pluginRows = data => (Array.isArray(data?.plugins) ? data.plugins : []).filter(plugin => isRecord(plugin) && typeof plugin.id === 'string')

  async function loadPlugins() {
    if (pluginBusy) return
    const mine = ++pluginRequest
    status(pluginLine, 'Looking for bridges…')
    try {
      const rows = pluginRows(await api('plugins'))
      if (mine !== pluginRequest) return
      renderPlugins(rows)
      status(pluginLine)
    } catch (error) {
      if (mine !== pluginRequest) return
      $('settings-plugins-list').replaceChildren()
      status(pluginLine, error.status === 404 ? 'This studio server does not support bridges yet. Update it and restart.' : error.message, true)
    }
  }

  async function changePlugin(id, action, path, body, busy, done) {
    if (pluginBusy) return
    pluginBusy = true
    pluginRequest++
    status(pluginLine, busy)
    const list = $('settings-plugins-list')
    for (const node of list.querySelectorAll('button')) node.disabled = true
    let failure
    try {
      const data = await post(path, body)
      if (data.plugin?.status === 'error') failure = data.plugin.error || 'The bridge could not start.'
    } catch (error) { failure = error.message }
    pluginBusy = false
    // Read the list again either way, so a refused change shows the files as they are now.
    await loadPlugins()
    if (!pluginLine.classList.contains('err')) status(pluginLine, failure ?? done, !!failure)
    const card = [...list.children].find(node => node.dataset.plugin === id)
    if (document.activeElement === document.body || document.activeElement === dialog) card?.querySelector('button')?.focus()
    // A bridge can add a provider, a tab or buttons, so the rest of the studio follows at once.
    await onPlugins?.()
    await changed()
  }
  $('settings-plugins-reload').onclick = () => {
    loadPlugins()
    onPlugins?.()
  }

  // ---- Opening ----
  async function load() {
    const mine = ++request
    status($('settings-load'), 'Loading settings…')
    $('settings-load').hidden = false
    $('settings-body').hidden = true
    try {
      const [data] = await Promise.all([api('settings'), providers.refresh()])
      if (mine !== request) return
      absorb(data)
      renderGeneral()
      cards = new Map(builtins.map(spec => [spec.id, builtinCard(spec)]))
      $('settings-providers').replaceChildren(...[...cards.values()].map(card => card.node))
      for (const card of cards.values()) card.sync()
      renderCustom()
      renderTemplates()
      $('settings-load').hidden = true
      $('settings-body').hidden = false
    } catch (error) {
      if (mine === request) status($('settings-load'), explain(error), true)
    }
  }

  async function open(tab = 'settings-tab-general', providerId) {
    showTab($(tab))
    if (!dialog.open) dialog.showModal()
    for (const id of ['settings-status', 'custom-status']) status($(id))
    $('custom-panel').hidden = true
    $('custom-add').setAttribute('aria-expanded', false)
    closeForm()
    await load()
    if (providerId) cards.get(providerId)?.node.scrollIntoView({ block: 'start' })
  }

  // The close event is queued. Clear unsaved keys before the dialog disappears.
  function forgetDrafts() {
    for (const card of cards.values()) card.forget()
    closeForm()
  }
  dialog.addEventListener('beforetoggle', event => {
    if (event.newState === 'closed') forgetDrafts()
  })
  // Older browsers only dispatch close. Avoid clearing a newly reopened dialog.
  dialog.addEventListener('close', () => {
    if (!dialog.open) forgetDrafts()
  })
  $('btn-settings').onclick = () => open()

  return {
    open: providerId => open(providerId ? 'settings-tab-providers' : undefined, providerId),
    /** Open on one section: general, providers or plugins. */
    openTab: section => open(tabs.find(tab => tab.dataset.settingsTab === section)?.id),
  }
}

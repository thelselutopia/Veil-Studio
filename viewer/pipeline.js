/* Live Stage Customizer + Pipeline Desk module.
 * Uses strictly relative URLs (../api/...) so it works identically on localhost
 * or behind any reverse proxy path.
 */

import {
  api, buildField, capabilityRow, gapsIn, laneBadge, optionFields, post, titleCase, voiceOptions,
} from './ui_helpers.js'
import { swatches } from './tint.js'

const SLOTS = [
  ['wall_interior', 'Interior Wall'],
  ['wall_exterior', 'Exterior Wall'],
  ['floor_main', 'Floor'],
  ['ceiling_main', 'Ceiling'],
  ['trim_wood', 'Wood Trim'],
]

// Each card names a creative job. The provider picked on it decides who does the work.
// `legacy` providers keep using the original /api/pipeline and /api/sound routes.
const CARDS = {
  generate: { job: 'image', mode: 'generate', legacy: ['colab_cli'] },
  relight: { job: 'image', mode: 'relight', legacy: ['colab_cli'] },
  animate: { job: 'video', mode: 'animate', legacy: ['colab_cli'] },
  speak: { job: 'voice_lipsync', mode: 'lipsync', legacy: ['colab_cli'] },
  sfx: { job: 'audio', mode: ['sfx', 'video_foley'], legacy: ['local_free', 'colab_cli', 'elevenlabs'], localFirst: true,
    engine: 'sfx-mode', engines: { bank: 'local_free', video_foley: 'colab_cli', prompt: 'elevenlabs' } },
  ambience: { job: 'audio', mode: 'ambience', legacy: ['local_free', 'elevenlabs'], localFirst: true,
    engine: 'amb-engine', engines: { acestep: 'local_free', elevenlabs: 'elevenlabs' } },
  score: { job: 'audio', mode: 'score', legacy: ['local_free'], localFirst: true },
  dialogue: { job: 'voice_lipsync', mode: 'dialogue', legacy: ['local_free', 'elevenlabs'], localFirst: true,
    engine: 'dlg-engine', engines: { zonos3: 'local_free', elevenlabs: 'elevenlabs' } },
  mix: { job: 'audio', mode: 'mix', legacy: ['local_free'], localFirst: true },
  titles: { job: 'titles', mode: 'title_card', legacy: ['local_free'], localFirst: true, element: 'card-titles' },
}
// Fields a card already shows, so a provider's own version of them is not drawn twice.
const OWN_FIELDS = ['prompt', 'text', 'source_id', 'image_id', 'audio_id', 'video_id', 'first_frame_id', 'last_frame_id',
  'ref_ids', 'previous_interaction_id', 'voice_source', 'save_as', 'filename']
const CARD_FIELDS = {
  generate: ['aspect'], animate: ['duration'], sfx: ['duration'], ambience: ['duration'], score: ['duration'],
  speak: ['voice', 'custom_voice_id', 'stability'], titles: ['duration', 'title', 'subtitle', 'accent_color'],
}
const OMNI_FIELDS = ['resolution', 'aspect', 'native_audio', 'relax_safety']

export function initPipeline({
  $, el, message, manifest, capabilities, providers, openSettings, getCurrentRoom, showImage, showVideo,
}) {
  let backendOnline = false
  let filesState = { videos: [], audios: [], images: [], portraits: [], scenes: [], all: [] }
  let selectedJobId = null
  let pollTimer = null
  let roiImage = null
  let roiNatW = 768
  let roiNatH = 432
  let roiBox = { x: 245, y: 80, w: 245, h: 125 }
  let dragging = null
  let dailiesFilter = 'renders'

  // What each action needs. `local` actions cost nothing; the rest use cloud credits.
  // A function follows the engine picked on the card.
  const engineTools = {
    acestep: ['acestep'], zonos3: ['zonos3'], elevenlabs: ['elevenlabs'],
    bank: ['earshot'], video_foley: ['colab_foley'], prompt: ['elevenlabs'],
  }
  const engineCheck = (card, id) => () => {
    if (!isLegacy(card)) return providerCheck(card)
    const engine = $(id).value
    return { tools: engineTools[engine] || [], local: ['acestep', 'zonos3', 'bank'].includes(engine) }
  }
  const nobody = { ready: false, detail: 'Auto is local only. Choose a provider to accept possible charges.' }
  const providerCheck = card => {
    const provider = cardProvider(card) ?? nobody
    return { provider, tools: [], local: provider.pricing_tier === 'free_local' }
  }
  const legacyCheck = (card, tools) => () => isLegacy(card) ? { tools } : providerCheck(card)
  const actions = {
    'btn-stage-render': { row: 'cap-stage', label: 'Still', tools: ['blender'], local: true },
    'btn-previs-export': { row: 'cap-stage', label: 'Previs', tools: ['blender', 'colab_previs'], local: true },
    'btn-generate': { row: 'cap-generate', check: legacyCheck('generate', ['colab_ideogram']) },
    'btn-relight': { row: 'cap-relight', check: legacyCheck('relight', ['colab_ideogram']) },
    'btn-animate': { row: 'cap-animate', check: legacyCheck('animate', ['colab_previs']) },
    'btn-speak': { row: 'cap-speak', check: () => {
      const voice = { zonos3: ['zonos3'], elevenlabs: ['elevenlabs'] }[$('speak-source').value] ?? []
      return cardProvider('speak')?.id === 'colab_cli' ? { tools: ['colab_previs', ...voice] }
        : { ...providerCheck('speak'), tools: voice }
    } },
    'btn-previs-render': { row: 'cap-previs', tools: ['colab_previs'] },
    'btn-rescue-patch': { row: 'cap-rescue', label: 'Patch', tools: ['sign_rescue'], local: true },
    'btn-rescue-alpha': { row: 'cap-rescue', label: 'Alpha-Comp', tools: ['sign_rescue', 'colab'] },
    'btn-sfx': { row: 'cap-sfx', check: engineCheck('sfx', 'sfx-mode') },
    'btn-ambience': { row: 'cap-ambience', check: engineCheck('ambience', 'amb-engine') },
    'btn-score': { row: 'cap-score', local: true, check: legacyCheck('score', ['acestep']) },
    'btn-dialogue': { row: 'cap-dialogue', check: engineCheck('dialogue', 'dlg-engine') },
    'btn-bloodshot': { row: 'cap-bloodshot', local: true, check: legacyCheck('titles', ['bloodshot']) },
    'btn-mix': { row: 'cap-mix', local: true, check: legacyCheck('mix', ['ffmpeg']) },
  }
  const busy = new Set()
  const filmJobs = new Map()
  const hints = {}
  let sourceTouched = false

  function syncActions() {
    const rows = new Map()
    for (const [id, action] of Object.entries(actions)) {
      const check = { ...action, ...action.check?.() }
      const missing = gapsIn(capabilities, check)
      $(id).disabled = !backendOnline || busy.has(id) || missing.length > 0
      $(id).title = backendOnline ? missing.join(' ') : ''
      if (!rows.has(action.row)) rows.set(action.row, [])
      rows.get(action.row).push(check)
    }
    for (const [row, checks] of rows) {
      capabilityRow($(row), capabilities, checks)
      const stuck = checks.find(check => gapsIn(capabilities, check).length)
      if (stuck && providers.known) {
        const fix = el('button', 'Open Settings', 'link-btn')
        fix.type = 'button'
        fix.onclick = () => openSettings(stuck.provider?.id)
        $(row).append(fix)
      }
      if (!backendOnline) $(row).hidden = true
    }
    $('stage-build-note').hidden = manifest.stage.blend_ready !== false
  }

  function setBusy(id, on) {
    if (on) busy.add(id)
    else busy.delete(id)
    syncActions()
  }
  capabilities.onChange(() => {
    syncActions()
    fillVoices()
    syncSpeakSources()
  })

  function setBackendState(online) {
    backendOnline = online
    const badge = $('backend-status')
    badge.textContent = online ? 'Live Studio' : 'Offline'
    badge.classList.toggle('live', online)
    $('pipeline-offline-banner').hidden = online
    for (const id of ['btn-upload-relight', 'btn-upload-audio', 'btn-colab-stop', 'btn-colab-refresh']) {
      $(id).disabled = !online
    }
    syncActions()
  }

  // ---- Providers ----
  const chosen = {}       // What the user picked on a card, which outranks the saved default.
  const options = {}      // The provider-specific fields on a card right now.
  const cardNode = card => $(CARDS[card].element ?? 'card-' + card)
  const cardProvider = card => providers.get($(card + '-provider').value)
  // An older server only has the original routes.
  const isLegacy = card => CARDS[card].legacy.includes(cardProvider(card)?.id)
  const modeOf = card => [CARDS[card].mode].flat()[0]

  function providerChoices(card) {
    const { job, mode, localFirst } = CARDS[card]
    const choices = providers.choices(job, mode)
    return localFirst ? choices.sort((a, b) => (b.id === 'local_free') - (a.id === 'local_free')) : choices
  }

  function fillProviders() {
    for (const [card, { job, mode }] of Object.entries(CARDS)) {
      const select = $(card + '-provider')
      const choices = providerChoices(card)
      select.replaceChildren(...choices.map(provider => {
        const free = provider.pricing_tier === 'free_local' ? ' ($0)' : ''
        return new Option(provider.title + free + (provider.ready === false ? ' · needs setup' : ''), provider.id)
      }))
      if (!choices.length) select.add(new Option('No provider turned on', ''))
      const wanted = choices.find(provider => provider.id === chosen[card])
        ?? providers.preferred(job, mode)
      if (!wanted && choices.length) select.prepend(new Option('Choose provider · charges may apply', ''))
      select.value = wanted?.id ?? ''
      syncCard(card)
    }
    applyOmniDefaults()
    $('colab-strip').hidden = !providers.colabStrip
    syncActions()
  }

  // Omni starts on the resolution, aspect and safety choice saved in Settings.
  let omniDefaults = ''
  function applyOmniDefaults() {
    const fields = optionFields(providers.get('google_gemini'), 'video', 'animate')
    const saved = OMNI_FIELDS.map(key => fields.find(field => field.key === key)?.value)
    if (omniDefaults === (omniDefaults = JSON.stringify(saved))) return
    const [resolution, aspect, audio, relax] = saved
    for (const [id, value] of [['animate-resolution', resolution], ['animate-aspect', aspect]]) {
      if (![...$(id).options].some(option => option.value === value)) continue
      if (isRefining()) takeLook[id] = value
      else $(id).value = value
    }
    if (typeof audio === 'boolean') $('animate-native-audio').checked = audio
    if (typeof relax === 'boolean') $('animate-relax-safety').checked = relax
  }

  function pickProvider(card, id) {
    const select = $(card + '-provider')
    if (![...select.options].some(option => option.value === id)) return false
    select.value = chosen[card] = id
    syncCard(card)
    syncActions()
    return true
  }

  function setShown(node, on) {
    node.hidden = !on
    for (const control of node.querySelectorAll('input, select, textarea')) control.disabled = !on
  }

  /** Match one card to its provider: fixed controls, declared options and the sound engine behind it. */
  function syncCard(card) {
    const { job, engine, engines } = CARDS[card]
    const id = $(card + '-provider').value
    const node = cardNode(card)
    const refining = card === 'animate' && isRefining()
    for (const part of node.querySelectorAll('[data-for], [data-new-take]')) {
      setShown(part, (!part.dataset.for || part.dataset.for === id) && !(refining && 'newTake' in part.dataset))
    }
    if (engine) {
      const select = $(engine)
      for (const option of select.options) {
        option.disabled = providers.known && ![...$(card + '-provider').options].some(o => o.value === engines[option.value])
      }
      const match = Object.keys(engines).find(name => engines[name] === id)
      // Other providers work from a description, like the prompt mode does.
      const value = match ?? (card === 'sfx' ? 'prompt' : select.value)
      if (select.value !== value) {
        select.value = value
        select.dispatchEvent(new Event('change'))
      }
    }
    const sourced = { sfx: 'sfx-mode', dialogue: 'dlg-voice' }[card]
    if (sourced) $(sourced).closest('.field').hidden = !isLegacy(card)
    if (card === 'dialogue') {
      const custom = isLegacy(card) && $('dlg-engine').value === 'elevenlabs' && $('dlg-voice').value === 'custom'
      $('dlg-custom-wrap').hidden = !custom
      $('dlg-custom-voice').disabled = !custom
    }
    // Lyrics and adapters belong to ACE-Step, and templates to Bloodshot.
    if (card === 'score') {
      const lyrics = isLegacy(card) && !$('score-instrumental').checked
      $('score-lyrics-wrap').hidden = !lyrics
      $('score-lyrics').disabled = !lyrics
      $('score-adapter-wrap').hidden = !isLegacy(card) || $('score-adapter').options.length < 2
    }
    if (card === 'titles') $('title-preset').closest('.field').hidden = !isLegacy(card)
    renderOptions(card, job)
    if (card === 'animate') syncAnimate()
    if (card === 'speak') syncSpeakSources()
  }

  function renderOptions(card, job) {
    const holder = $(card + '-options')
    if (!holder) return
    const provider = cardProvider(card)
    const mode = card === 'animate' && isRefining() ? 'edit_turn' : modeOf(card)
    const own = [...OWN_FIELDS, ...CARD_FIELDS[card] ?? [],
      ...card === 'animate' && provider?.id === 'google_gemini' ? OMNI_FIELDS : []]
    // A provider that only takes set lengths brings its own duration menu.
    const schema = isLegacy(card) ? [] : optionFields(provider, job, mode)
    // Generate already has an aspect picker, so its provider field is filtered out below.
    const aspectHelp = card === 'generate' && provider?.id === 'openai'
      ? schema.find(field => field.key === 'aspect')?.help : ''
    const fields = schema.filter(field => !own.includes(field.key) || (field.key === 'duration' && field.type === 'select'))
    // Redraw only when the fields change, so a refresh never wipes what someone typed.
    const rule = provider?.id === 'openai' && mode === 'relight'
      ? provider.option_schema?.relight?.find(field => field.key === 'input_fidelity') : null
    const key = JSON.stringify([provider?.id, mode, fields, rule, aspectHelp])
    if (options[card]?.key === key) return
    const built = fields.map(field => ({ ...buildField(field, { id: `${card}-opt-${field.key}`, files: optionFiles }), type: field.type }))
    if (rule) {
      const model = built.find(field => field.key === 'model')
      const fidelity = built.find(field => field.key === 'input_fidelity')
      if (model && fidelity) {
        const sync = () => setShown(fidelity.node, rule.supported_models?.includes(model.read() || rule.configured_model) === true)
        model.control.addEventListener('input', sync)
        sync()
      }
    }
    options[card] = { key, fields: built }
    holder.replaceChildren(...built.map(field => field.node))
    if (aspectHelp) holder.prepend(el('small', aspectHelp, 'hint'))
    holder.hidden = !built.length && !aspectHelp
  }

  const optionFiles = type => ({ image: [...filesState.images ?? [], ...filesState.portraits ?? []],
    video: filesState.videos ?? [], audio: filesState.audios ?? [] })[type] ?? filesState.all ?? []

  function readOptions(card) {
    const values = {}
    for (const field of options[card]?.fields ?? []) {
      if (field.control.disabled) continue
      const value = field.read()
      if (value !== undefined) values[field.key] = value
    }
    return values
  }

  /** Run a card on any provider through the shared job route. */
  function executeJob(card, inputs, extra = {}, mode = modeOf(card)) {
    if (!cardProvider(card)) throw new Error(nobody.detail)
    return post('jobs/execute', {
      job_type: CARDS[card].job, mode, provider: $(card + '-provider').value, inputs,
      options: { ...readOptions(card), ...extra },
    })
  }

  for (const [card, { engine, engines }] of Object.entries(CARDS)) {
    $(card + '-provider').onchange = event => pickProvider(card, event.target.value)
    // Changing the engine moves the provider with it.
    if (engine) $(engine).addEventListener('change', () => {
      const id = engines[$(engine).value]
      if (isLegacy(card) && $(card + '-provider').value !== id) pickProvider(card, id)
    })
  }

  // ---- Tab 3: Live Stage Customizer ----
  const slotSelects = new Map()
  function buildSlotSelectors() {
    const holder = $('slot-overrides')
    holder.replaceChildren()
    slotSelects.clear()
    const packs = [...manifest.materials].sort((a, b) => a.title.localeCompare(b.title))
    for (const [slot, label] of SLOTS) {
      const row = el('div', null, 'slot-row')
      const lbl = el('label', label)
      lbl.htmlFor = 'slot-' + slot
      const sel = document.createElement('select')
      sel.id = 'slot-' + slot
      const optNative = document.createElement('option')
      optNative.value = 'native'
      optNative.textContent = 'Native finish'
      sel.append(optNative)
      for (const p of packs) {
        const opt = document.createElement('option')
        opt.value = p.slug
        opt.textContent = p.title
        sel.append(opt)
      }
      row.append(lbl, sel)
      holder.append(row)
      slotSelects.set(slot, sel)
    }
  }

  function syncStageSlots(room) {
    if (!room) return
    for (const [slot] of SLOTS) {
      const sel = slotSelects.get(slot)
      if (!sel) continue
      const slug = room.materials?.[slot]
      sel.value = slug && [...sel.options].some(o => o.value === slug) ? slug : 'native'
    }
  }

  $('btn-stage-render').onclick = async () => {
    const room = getCurrentRoom()
    if (!room) return
    const overrides = {}
    for (const [slot, sel] of slotSelects) overrides[slot] = sel.value
    const samples = Number($('stage-samples').value) || 24
    const cpu = $('stage-cpu').checked
    const st = $('stage-job-status')
    st.className = 'mini-status'
    st.textContent = 'Queueing Blender render…'
    try {
      const res = await post('stage/render', { preset: room.slug, overrides, samples, cpu })
      selectedJobId = res.job.id
      st.textContent = `Rendering ${room.title} (${samples} spp)…`
      message('Soundstage render queued')
      refreshJobs()
    } catch (err) {
      st.className = 'mini-status err'
      st.textContent = err.message
    }
  }

  $('btn-previs-export').onclick = async () => {
    const st = $('stage-job-status')
    st.className = 'mini-status'
    st.textContent = 'Queueing Blender previs pass export…'
    try {
      const res = await post('previs/export', { start: 1, end: 49, width: 768, height: 512, fps: 24 })
      selectedJobId = res.job.id
      st.textContent = 'Exporting clean + clay + depth MP4s ($0 local)…'
      message('Previs pass export queued')
      refreshJobs()
    } catch (err) {
      st.className = 'mini-status err'
      st.textContent = err.message
    }
  }

  // ---- Colab Status & Emergency Stop ----
  async function refreshColab() {
    if (!backendOnline || !providers.colabStrip) return
    try {
      const data = await api('colab/status')
      const bal = data.balance_cu != null ? `${data.balance_cu.toFixed(2)} CU` : 'Unavailable'
      $('colab-balance').textContent = `Colab CU: ${bal}`
      const act = $('colab-active')
      act.textContent = `Active GPUs: ${data.active_count ?? 0}`
      act.classList.toggle('hot', (data.active_count ?? 0) > 0)
    } catch {
      $('colab-balance').textContent = 'Colab CU: Unavailable'
    }
  }

  $('btn-colab-refresh').onclick = refreshColab
  $('btn-colab-stop').onclick = async () => {
    $('btn-colab-stop').disabled = true
    try {
      const data = await post('colab/stop')
      message('Colab stop --all completed')
      const bal = data.balance_cu != null ? `${data.balance_cu.toFixed(2)} CU` : '—'
      $('colab-balance').textContent = `Colab CU: ${bal}`
      $('colab-active').textContent = `Active GPUs: ${data.active_count ?? 0}`
      $('colab-active').classList.toggle('hot', (data.active_count ?? 0) > 0)
    } catch (err) {
      message('Colab stop failed: ' + err.message)
    } finally {
      $('btn-colab-stop').disabled = !backendOnline
    }
  }

  // ---- File Pickers & Upload ----
  function fillSelect(select, items, { emptyLabel, preferSubstr, compact } = {}) {
    const prev = select.value
    select.replaceChildren()
    if (emptyLabel) {
      const opt = document.createElement('option')
      opt.value = ''
      opt.textContent = emptyLabel
      select.append(opt)
    }
    for (const item of items) {
      const opt = document.createElement('option')
      opt.value = item.id
      opt.textContent = compact ? item.name : item.label
      opt.title = item.label
      select.append(opt)
    }
    if (prev && items.some(i => i.id === prev)) {
      select.value = prev
    } else if (preferSubstr) {
      const match = items.find(i => i.label.toLowerCase().includes(preferSubstr))
      if (match) select.value = match.id
    }
  }

  const castPickers = [1, 2, 3].map(n => $('relight-ref-' + n))

  function isTestFile(item) {
    return /^(live_test_|director_)/i.test(item.name || '')
  }

  // Title cards open on an empty frame, so their thumbnail comes from the moment the type has landed.
  const posterTime = item => /^title_/.test(item.name || '') ? 1.4 : 0

  function classifyDaily(item) {
    if (item.group === 'cast_refs') return 'portraits'
    if (item.kind === 'video') return 'videos'
    if (item.kind === 'audio') return 'audio'
    const name = (item.name || '').toLowerCase()
    const place = (item.label || '').toLowerCase()
    if (
      name.startsWith('relight_') ||
      name.includes('photoreal') ||
      name.includes('35mm') ||
      name.includes('ideogram') ||
      name.startsWith('openai_') ||
      place.startsWith('workspace/outputs/')
    ) return 'photoreal'
    return 'renders'
  }

  function friendlyTitle(item) {
    let base = (item.name || item.label || '').replace(/\.[^.]+$/, '')
    base = base
      .replace(/^(relight|animate|speak|previs|rescue|preset|title)_/i, '')
      .replace(/_\d{8}_\d{4,6}$/, '')
      .replace(/^\d{8}_\d{4,6}_/, '')
      .replace(/[_-]+/g, ' ')
      .trim()
    if (!base) base = (item.name || 'Untitled').replace(/\.[^.]+$/, '')
    return base.replace(/\b\w/g, c => c.toUpperCase())
  }

  function shortTime(mtime) {
    if (!mtime) return ''
    const d = new Date(mtime * 1000)
    const now = new Date()
    const sameDay = d.toDateString() === now.toDateString()
    const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    if (sameDay) return 'Today · ' + time
    return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' · ' + time
  }

  // ---- Tool sidebar: one form at a time ----
  const desk = $('pipeline-desk')
  const toolTabs = [...$('pipeline-tools').children]
  const toolPanels = [...desk.querySelectorAll('[data-tool-panel]')]
  const groups = [...$('creative-tabs').children]
  const queue = $('tool-tab-queue')
  let lastTool = 'create'
  for (const group of groups) {
    group.addEventListener('click', () => showTool(group.dataset.group.split(' ')[0]))
    group.addEventListener('keydown', event => {
      const i = groups.indexOf(group)
      const key = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: groups.length - 1 }[event.key]
      if (key == null) return
      event.preventDefault()
      const target = groups[(key + groups.length) % groups.length]
      target.focus()
      target.click()
    })
  }
  queue.onclick = () => {
    openSidebar(true)
    showTool(queue.getAttribute('aria-expanded') === 'true' ? lastTool : 'queue')
  }
  function showTool(tool) {
    if (tool !== 'queue') lastTool = tool
    queue.setAttribute('aria-expanded', tool === 'queue')
    const active = groups.find(group => group.dataset.group.split(' ').includes(lastTool))
    for (const group of groups) {
      group.setAttribute('aria-selected', group === active && tool !== 'queue')
      group.tabIndex = group === active ? 0 : -1
    }
    $('pipeline-tools').hidden = tool === 'queue' || !active.dataset.group.includes(' ')
    for (const button of toolTabs) button.hidden = !active.dataset.group.split(' ').includes(button.dataset.tool)

    for (const tab of toolTabs) {
      const on = tab.dataset.tool === tool
      tab.setAttribute('aria-pressed', on)
      tab.tabIndex = on ? 0 : -1
    }
    for (const panel of toolPanels) panel.hidden = panel.dataset.toolPanel !== tool
    $('pipeline-tool-scroll').scrollTop = 0
  }
  showTool('create')
  function showCard(cardId) {
    const card = $(cardId)
    const panel = card.closest('[data-tool-panel]')
    showTool(panel.dataset.toolPanel)
    const switcher = panel.querySelector('.tool-switch')
    if (!switcher) return
    for (const button of switcher.children) {
      const on = button.dataset.card === cardId
      button.setAttribute('aria-pressed', on)
      $(button.dataset.card).hidden = !on
    }
  }
  function openSidebar(open) {
    const button = $('pipeline-side-toggle')
    desk.classList.toggle('side-closed', !open)
    button.setAttribute('aria-expanded', open)
    button.textContent = open ? 'Hide Tools ⇥' : '⇤ Show Tools'
  }
  toolTabs.forEach(tab => {
    tab.onclick = () => showTool(tab.dataset.tool)
    tab.onkeydown = event => {
      const visible = toolTabs.filter(t => !t.hidden)
      const i = visible.indexOf(tab)
      const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: visible.length - 1 }[event.key]
      if (next == null) return
      event.preventDefault()
      event.stopPropagation()
      const other = visible[(next + visible.length) % visible.length]
      other.focus()
      other.click()
    }
  })
  for (const button of desk.querySelectorAll('.tool-switch button')) {
    button.onclick = () => showCard(button.dataset.card)
  }
  $('pipeline-side-toggle').onclick = () => openSidebar(desk.classList.contains('side-closed'))

  function flashCard(cardId) {
    const card = $(cardId)
    if (!card) return
    openSidebar(true)
    showCard(cardId)
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    card.classList.remove('card-flash')
    void card.offsetWidth
    card.classList.add('card-flash')
    setTimeout(() => card.classList.remove('card-flash'), 1200)
  }

  function ensureOption(select, item) {
    if (!item || [...select.options].some(o => o.value === item.id)) return
    select.add(new Option(item.name, item.id))
  }

  const finishExtensions = new Set($('upload-cam-finish').accept.split(','))
  const canFinish = item => finishExtensions.has(item.ext?.toLowerCase())

  function routeFile(selectId, fileId, cardId, toastText) {
    const select = $(selectId)
    if (!select) return
    const item = [...(filesState.images || []), ...(filesState.portraits || []), ...(filesState.videos || [])]
      .find(f => f.id === fileId)
    ensureOption(select, item)
    select.value = fileId
    select.dispatchEvent(new Event('change'))
    if (cardId) flashCard(cardId)
    if (toastText) message(toastText)
  }

  function updateRefChips() {
    const holder = $('relight-ref-chips')
    if (!holder) return
    const allRefs = [...(filesState.portraits || []), ...(filesState.images || [])]
    const chips = []
    castPickers.forEach((sel, idx) => {
      if (!sel.value) return
      const item = allRefs.find(f => f.id === sel.value)
      const chip = el('div', null, 'ref-chip')
      const img = new Image()
      img.src = '../api/media?id=' + encodeURIComponent(sel.value)
      img.alt = ''
      const text = el('span', `Ref #${idx + 1}: ${item ? friendlyTitle(item) : sel.selectedOptions[0]?.textContent || ''}`)
      const clear = el('button', '×', 'ref-chip-clear')
      clear.type = 'button'
      clear.title = `Clear Cast Ref ${idx + 1}`
      clear.setAttribute('aria-label', `Clear Cast Ref ${idx + 1}`)
      clear.onclick = () => {
        sel.value = ''
        sel.dispatchEvent(new Event('change'))
      }
      chip.append(img, text, clear)
      chips.push(chip)
    })
    holder.replaceChildren(...chips)
    holder.hidden = chips.length === 0
    syncPortraitSlotButtons()
  }

  function syncPortraitSlotButtons() {
    const grid = $('dailies-grid')
    if (!grid) return
    for (const btn of grid.querySelectorAll('[data-ref-slot]')) {
      const slot = Number(btn.dataset.refSlot)
      const id = btn.dataset.fileId
      const active = castPickers[slot - 1]?.value === id
      btn.setAttribute('aria-pressed', active ? 'true' : 'false')
    }
  }

  for (const sel of castPickers) {
    sel.addEventListener('change', updateRefChips)
  }

  let pendingDelete = null
  const deleteDialog = $('confirm-delete')
  // A mounted pack may reword this dialog. Anything it leaves out keeps the standard text.
  const deleteWording = [['title', 'delete-modal-title'], ['keep_label', 'btn-delete-cancel'],
    ['confirm_label', 'btn-delete-confirm']].map(([key, id]) => [key, $(id), $(id).textContent])
  function openDeleteConfirm(item, title) {
    pendingDelete = item
    for (const [key, node, standard] of deleteWording) {
      const text = manifest.ui.delete_modal[key]
      node.textContent = typeof text === 'string' && text.trim() ? text : standard
    }
    $('delete-file-name').textContent = `${title} (${item.label || item.name})`
    const img = $('delete-preview-img')
    if (item.kind === 'audio') {
      img.hidden = true
      img.removeAttribute('src')
    } else {
      img.hidden = false
      img.src = item.kind === 'video'
        ? `../api/frame?id=${encodeURIComponent(item.id)}&t=${posterTime(item)}`
        : `../api/media?id=${encodeURIComponent(item.id)}`
      img.alt = title
    }
    deleteDialog.showModal()
    $('btn-delete-cancel').focus()
  }
  $('btn-delete-cancel').onclick = () => deleteDialog.close()
  deleteDialog.addEventListener('close', () => { pendingDelete = null })
  $('btn-delete-confirm').onclick = async () => {
    if (!pendingDelete) return
    const victim = pendingDelete
    $('btn-delete-confirm').disabled = true
    try {
      await post('files/delete', { id: victim.id })
      for (const sel of [...castPickers, $('relight-source'), $('animate-first'), $('speak-image'), $('gen-ref')]) {
        if (sel && sel.value === victim.id) sel.value = ''
      }
      deleteDialog.close()
      await refreshFiles()
      message(`Moved ${victim.name} to .trash/`)
    } catch (err) {
      message('Could not delete: ' + err.message)
    } finally {
      $('btn-delete-confirm').disabled = false
    }
  }

  // Sample playback only. No decoding, fetching or indexing the audio library.
  let audioContext
  function audioScope(audio, box) {
    if (!window.AudioContext) return
    const trace = el('canvas')
    trace.width = 360
    trace.height = 32
    trace.setAttribute('aria-hidden', 'true')
    const pen = trace.getContext('2d')
    let analyser, frame
    const samples = new Uint8Array(256)
    function draw() {
      if (!audio.isConnected) return
      analyser.getByteTimeDomainData(samples)
      pen.clearRect(0, 0, trace.width, trace.height)
      pen.beginPath()
      for (const [i, value] of samples.entries()) pen.lineTo(i * trace.width / samples.length, value / 8)
      pen.strokeStyle = getComputedStyle(trace).color
      pen.lineWidth = 2
      pen.stroke()
      if (!audio.paused) frame = requestAnimationFrame(draw)
    }
    audio.addEventListener('play', () => {
      audioContext ??= new AudioContext()
      audioContext.resume()
      if (!analyser) {
        analyser = audioContext.createAnalyser()
        analyser.fftSize = samples.length
        audioContext.createMediaElementSource(audio).connect(analyser)
        analyser.connect(audioContext.destination)
        box.insertBefore(trace, audio)
      }
      cancelAnimationFrame(frame)
      draw()
    })
    audio.addEventListener('pause', () => {
      cancelAnimationFrame(frame)
      pen.clearRect(0, 0, trace.width, trace.height)
    })
  }

  function renderDailies() {
    const grid = $('dailies-grid')
    const empty = $('dailies-empty')
    const countEl = $('dailies-count')
    if (!grid) return
    const showTests = $('dailies-show-tests')?.checked ?? false
    const seen = new Set()
    const pool = []
    for (const item of [...(filesState.images || []), ...(filesState.videos || []), ...(filesState.audios || []), ...(filesState.portraits || [])]) {
      if (!item?.id || seen.has(item.id)) continue
      seen.add(item.id)
      if (!showTests && isTestFile(item)) continue
      pool.push(item)
    }

    const filtered = pool.filter(item => {
      if (dailiesFilter === 'all') return true
      return classifyDaily(item) === dailiesFilter
    })

    if (dailiesFilter === 'portraits') {
      filtered.sort((a, b) => a.name.localeCompare(b.name))
    } else {
      filtered.sort((a, b) => (b.mtime || 0) - (a.mtime || 0))
    }

    if (countEl) countEl.textContent = `${filtered.length} shown`
    empty.hidden = filtered.length > 0
    grid.replaceChildren(...filtered.map(item => {
      const bucket = classifyDaily(item)
      const title = friendlyTitle(item)
      const card = el('article', null, 'daily-card daily-' + bucket)

      if (bucket === 'audio') {
        const box = el('div', null, 'daily-audio-box')
        const nm = (item.name || '').toLowerCase()
        const tag = nm.startsWith('score_') ? 'Score'
          : nm.startsWith('foley_') ? 'Foley'
            : nm.startsWith('ambience_') ? 'Ambience'
              : nm.startsWith('dialogue_') ? 'Dialogue'
                : nm.startsWith('sfx_') ? 'SFX'
                  : nm.startsWith('mix_') ? 'Mix' : 'Audio'
        box.append(el('span', tag, 'daily-badge audio'))
        const aud = document.createElement('audio')
        aud.controls = true
        aud.preload = 'none'
        aud.src = `../api/media?id=${encodeURIComponent(item.id)}`
        box.append(aud)
        audioScope(aud, box)
        if (item.group !== 'stage' && item.group !== 'smoke_test') {
          const delBtn = el('button', '×', 'daily-delete')
          delBtn.type = 'button'
          delBtn.title = `Remove ${item.name}`
          delBtn.setAttribute('aria-label', `Remove ${title}`)
          delBtn.onclick = ev => { ev.stopPropagation(); openDeleteConfirm(item, title) }
          card.append(delBtn)
        }
        const meta = el('div', null, 'daily-meta')
        const nameEl = el('strong', title)
        nameEl.title = item.name
        meta.append(nameEl, el('small', shortTime(item.mtime)))
        const actions = el('div', null, 'daily-actions')
        const b1 = el('button', '→ Lip-Sync', 'daily-btn primary')
        b1.type = 'button'
        b1.onclick = () => {
          useRecording()
          routeFile('speak-audio', item.id, 'card-speak', `Loaded "${title}" into Voice & Lip-Sync`)
        }
        const targetMix = nm.startsWith('score_') ? 'mix-score'
          : nm.startsWith('ambience_') ? 'mix-ambience'
            : (nm.startsWith('foley_') || nm.startsWith('sfx_')) ? 'mix-foley'
              : 'mix-dialogue'
        const b2 = el('button', '→ Mix', 'daily-btn')
        b2.type = 'button'
        b2.onclick = () => routeFile(targetMix, item.id, 'card-mix', `Loaded "${title}" into 4-Track Mixer`)
        actions.append(b1, b2)
        card.append(box, meta, actions)
        return card
      }

      const mediaBtn = el('button', null, 'daily-media')
      mediaBtn.type = 'button'
      mediaBtn.title = bucket === 'videos' ? `Play ${title}` : `Enlarge ${title}`
      const img = new Image()
      img.loading = 'lazy'
      img.decoding = 'async'
      img.alt = title
      img.src = bucket === 'videos'
        ? `../api/frame?id=${encodeURIComponent(item.id)}&t=${posterTime(item)}`
        : `../api/media?id=${encodeURIComponent(item.id)}`
      mediaBtn.append(img)

      const tagLabel = {
        renders: '3D Render',
        photoreal: '35mm Still',
        videos: 'Video',
        portraits: 'Cast',
      }[bucket]
      const badge = el('span', bucket === 'videos' ? '▶ Video' : tagLabel, 'daily-badge ' + bucket)
      mediaBtn.append(badge)
      mediaBtn.onclick = () => {
        if (bucket === 'videos' && showVideo) {
          showVideo('api/media?id=' + encodeURIComponent(item.id), title)
        } else {
          showImage('api/media?id=' + encodeURIComponent(item.id), title)
        }
      }

      if (item.group !== 'stage' && item.group !== 'smoke_test') {
        const delBtn = el('button', '×', 'daily-delete')
        delBtn.type = 'button'
        delBtn.title = `Remove ${item.name}`
        delBtn.setAttribute('aria-label', `Remove ${title}`)
        delBtn.onclick = ev => {
          ev.stopPropagation()
          openDeleteConfirm(item, title)
        }
        card.append(delBtn)
      }

      const meta = el('div', null, 'daily-meta')
      const nameEl = el('strong', title)
      nameEl.title = item.name
      const sub = el('small', bucket === 'portraits' ? item.name : shortTime(item.mtime))
      sub.title = item.label || item.name
      meta.append(nameEl, sub)

      const actions = el('div', null, 'daily-actions')
      if (bucket === 'renders') {
        const b1 = el('button', 'Make 35mm', 'daily-btn primary')
        b1.type = 'button'
        b1.onclick = () => routeFile('relight-source', item.id, 'card-relight', `Loaded "${title}" into Photoreal 35mm Relight`)
        const b2 = el('button', 'Animate', 'daily-btn')
        b2.type = 'button'
        b2.onclick = () => routeFile('animate-first', item.id, 'card-animate', `Loaded "${title}" into Animate Still`)
        const b3 = el('button', 'Finish', 'daily-btn')
        b3.type = 'button'
        b3.onclick = () => routeFile('cam-source', item.id, 'card-cam-finish', `Loaded "${title}" into Cam-Finish & Photo Ruler`)
        actions.append(b1, b2, b3)
      } else if (bucket === 'photoreal') {
        const b1 = el('button', 'Animate', 'daily-btn primary')
        b1.type = 'button'
        b1.onclick = () => routeFile('animate-first', item.id, 'card-animate', `Loaded "${title}" into Animate Still`)
        const b2 = el('button', 'Speak Line', 'daily-btn')
        b2.type = 'button'
        b2.onclick = () => routeFile('speak-image', item.id, 'card-speak', `Loaded "${title}" into Voice & Lip-Sync`)
        const b3 = el('button', 'Finish', 'daily-btn')
        b3.type = 'button'
        b3.onclick = () => routeFile('cam-source', item.id, 'card-cam-finish', `Loaded "${title}" into Cam-Finish & Photo Ruler`)
        actions.append(b1, b2, b3)
      } else if (bucket === 'videos') {
        if (item.interaction_id) {
          const refine = el('button', '→ Refine Take', 'daily-btn primary refine-btn')
          refine.type = 'button'
          refine.title = 'Describe a change and Gemini edits this take'
          refine.onclick = () => refineTake(item, title)
          actions.append(refine)
        }
        const b1 = el('button', '→ Sign-Rescue', 'daily-btn' + (item.interaction_id ? '' : ' primary'))
        b1.type = 'button'
        b1.onclick = () => routeFile('rescue-ai', item.id, 'card-rescue', `Loaded "${title}" into Sign-Rescue`)
        const b2 = el('button', 'Finish', 'daily-btn')
        b2.type = 'button'
        b2.hidden = !canFinish(item)
        b2.onclick = () => routeFile('cam-source', item.id, 'card-cam-finish', `Loaded "${title}" into Cam-Finish`)
        const b3 = el('button', '▶ Play', 'daily-btn')
        b3.type = 'button'
        b3.onclick = () => showVideo?.('api/media?id=' + encodeURIComponent(item.id), title)
        actions.append(b1, b2, b3)
      } else {
        for (const slot of [1, 2, 3]) {
          const b = el('button', `Ref #${slot}`, 'daily-btn slot-btn')
          b.type = 'button'
          b.dataset.refSlot = String(slot)
          b.dataset.fileId = item.id
          b.setAttribute('aria-pressed', castPickers[slot - 1]?.value === item.id ? 'true' : 'false')
          b.onclick = () => {
            const sel = castPickers[slot - 1]
            if (!sel) return
            if (sel.value === item.id) {
              sel.value = ''
              sel.dispatchEvent(new Event('change'))
              message(`Cleared Cast Ref #${slot}`)
            } else {
              routeFile('relight-ref-' + slot, item.id, 'card-relight', `Set Cast Ref #${slot} to ${title}`)
            }
          }
          actions.append(b)
        }
      }

      const missingFinish = capabilities.missing(['cam-finish'])
      if (missingFinish.length && (bucket === 'videos' || capabilities.missing(['photo-ruler']).length)) {
        for (const action of actions.children) if (action.textContent.includes('Finish')) action.hidden = true
      }
      card.append(mediaBtn, meta, actions)
      return card
    }))
  }

  $('dailies-grid').addEventListener('click', event => {
    const card = event.target.closest('.daily-card')
    if (!card) return
    for (const other of $('dailies-grid').children) other.classList.toggle('selected-take', other === card)
  })
  const dailiesFilterBar = $('dailies-filters')
  if (dailiesFilterBar) {
    for (const btn of dailiesFilterBar.children) {
      btn.onclick = () => {
        dailiesFilter = btn.dataset.filter
        for (const other of dailiesFilterBar.children) {
          other.setAttribute('aria-pressed', other === btn ? 'true' : 'false')
        }
        renderDailies()
      }
    }
  }
  if ($('dailies-show-tests')) {
    $('dailies-show-tests').onchange = renderDailies
  }

  function framePicker(id, imageId, zoomId) {
    const select = $(id)
    const img = $(imageId)
    const zoom = $(zoomId)
    let manual = false
    function update() {
      const url = 'api/media?id=' + encodeURIComponent(select.value)
      zoom.disabled = !select.value
      if (select.value) img.src = '../' + url
      else img.removeAttribute('src')
      zoom.onclick = () => showImage(url, select.selectedOptions[0].textContent)
    }
    select.onchange = () => { manual = true; update() }
    return (items, preferred) => {
      if (!items.some(f => f.id === select.value)) manual = false
      fillSelect(select, items, { compact: true })
      if (preferred && !manual) select.value = preferred.id
      update()
    }
  }

  const fillSource = framePicker('relight-source', 'relight-source-image', 'relight-zoom')
  const fillFirst = framePicker('animate-first', 'animate-first-image', 'animate-zoom')
  const fillSpeaker = framePicker('speak-image', 'speak-image-thumb', 'speak-zoom')

  function updateRecording() {
    const player = $('speak-listen')
    const id = $('speak-voice').value === 'audio' && $('speak-audio').value
    const url = id ? '../api/media?id=' + encodeURIComponent(id) : null
    player.hidden = !id
    if (player.getAttribute('src') === url) return
    player.pause()
    if (url) player.src = url
    else player.removeAttribute('src')
  }

  function fillVoices() {
    const select = $('speak-voice')
    const previous = select.value
    select.replaceChildren(...voiceOptions(manifest, capabilities),
      new Option('Custom ElevenLabs Voice ID', 'custom'), new Option('Use Existing Audio File', 'audio'))
    if ([...select.options].some(option => option.value === previous)) select.value = previous
    updateVoice()
    if ($('dlg-engine').value === 'elevenlabs') updateDialogueVoices()
  }

  function updateVoice() {
    const voice = $('speak-voice').value
    const picker = $('speak-source')
    // Older callers pick a recording through the voice menu.
    if (voice === 'audio') picker.value = 'audio'
    else if (picker.value === 'audio') picker.value = 'elevenlabs'
    const source = picker.value
    const audio = source === 'audio'
    const cast = source === 'elevenlabs'
    for (const [id, hidden] of [['speak-voice', !cast], ['speak-custom-voice-id', !cast || voice !== 'custom'],
      ['speak-zonos-voice', source !== 'zonos3'], ['speak-text', audio],
      // Only the one-step Colab route takes a stability setting.
      ['speak-stability', !cast || !isLegacy('speak')]]) {
      $(id).disabled = hidden
      $(id).closest('label').hidden = hidden
    }
    $('speak-voice-env').hidden = $('speak-direction').hidden = !cast
    $('speak-lock-hint').hidden = source === 'native'
    $('speak-recording').hidden = !audio
    $('speak-audio').disabled = !audio
    updateRecording()
    syncActions()
  }
  $('speak-voice').onchange = updateVoice

  function setSource(source) {
    const voice = $('speak-voice')
    $('speak-source').value = source
    if (source === 'audio') voice.value = 'audio'
    else if (voice.value === 'audio') voice.selectedIndex = 0
    updateVoice()
  }
  $('speak-source').onchange = () => {
    sourceTouched = true
    setSource($('speak-source').value)
  }

  /** Omni speaks the line itself. Everyone else needs a voice or a recording to follow. */
  function syncSpeakSources() {
    const omni = $('speak-provider').value === 'google_gemini'
    const picker = $('speak-source')
    for (const option of picker.options) option.hidden = option.disabled = omni !== (option.value === 'native')
    let source = picker.value
    if (omni) source = 'native'
    else if (source === 'native' || !sourceTouched) {
      const ready = tool => capabilities.known && !capabilities.missing([tool]).length
      if (source !== 'audio') source = !ready('elevenlabs') && ready('zonos3') ? 'zonos3' : 'elevenlabs'
    }
    setSource(source)
    filmHint('speak', omni ? 'Omni acts and speaks the line in one pass, with room sound.' : 'The recording sets the clip length.')
  }

  function useRecording() {
    if ($('speak-provider').value === 'google_gemini') {
      const other = providerChoices('speak').filter(provider => provider.id !== 'google_gemini')
      pickProvider('speak', (other.find(provider => provider.ready !== false) ?? other[0])?.id)
    }
    sourceTouched = true
    setSource('audio')
  }

  // ---- Animate: new takes and Omni edits ----
  const refinable = () => (filesState.videos ?? []).filter(item => item.interaction_id)
  const isRefining = () => $('animate-provider').value === 'google_gemini' && !!$('animate-refine').value
  const takePrompt = { take: $('animate-prompt').value, edit: '' }
  const takeLook = {}
  let refineShown = false

  function fillTakes() {
    const takes = refinable()
    fillSelect($('animate-refine'), takes, { compact: true, emptyLabel: 'No, start a new take' })
    $('animate-refine-hint').textContent = takes.length
      ? 'Pick a finished Omni take, then describe what to change. No need to add the images again.'
      : 'Finished Omni takes appear here, so you can change them in plain words.'
    if (refineShown !== isRefining()) syncCard('animate')
  }

  function syncAnimate() {
    const refining = isRefining()
    const prompt = $('animate-prompt')
    if (refining !== refineShown) {
      takePrompt[refineShown ? 'edit' : 'take'] = prompt.value
      prompt.value = takePrompt[refining ? 'edit' : 'take']
      refineShown = refining
      // An edit keeps the take's own length and look until someone chooses otherwise.
      for (const id of ['animate-duration', 'animate-resolution', 'animate-aspect']) {
        const control = $(id)
        const same = control.options?.[0]
        if (same) same.hidden = same.disabled = !refining
        if (refining) takeLook[id] = control.value
        control.value = refining ? '' : takeLook[id]
      }
    }
    $('animate-duration').required = !refining
    $('animate-duration').placeholder = refining ? 'Same' : ''
    $('animate-prompt-label').textContent = refining ? 'What should change?' : 'Acting Prompt'
    prompt.placeholder = refining ? 'Make the rain heavier, and have her look away at the end.' : ''
    $('btn-animate-label').textContent = refining ? 'Refine Take' : 'Animate Clip'

    const input = $('animate-duration')
    const id = $('animate-provider').value
    const own = isLegacy('animate') ? null : optionFields(cardProvider('animate'), 'video', 'animate').find(f => f.key === 'duration')
    const [min, max, step] = id === 'google_gemini' ? [3, !refining && $('animate-last').value ? 10 : 15, 1]
      : isLegacy('animate') ? [2, 8, 0.1] : [own?.min ?? 1, own?.max ?? 60, own?.step ?? 0.1]
    Object.assign(input, { min, max, step })
    if (Number.isFinite(input.valueAsNumber)) {
      const held = Math.min(max, Math.max(min, input.valueAsNumber))
      input.value = step === 1 ? Math.round(held) : held
    }
    const menu = own?.type === 'select'
    $('animate-duration-wrap').hidden = input.disabled = menu
    describeDuration()
  }
  $('animate-last').onchange = syncAnimate
  $('animate-refine').onchange = () => { syncCard('animate'); syncActions() }

  function refineTake(item, title) {
    if (!pickProvider('animate', 'google_gemini')) return message('Turn on Google Gemini in Settings to refine this take')
    ensureOption($('animate-refine'), item)
    routeFile('animate-refine', item.id, 'card-animate', `Refining "${title}". Describe what to change`)
    $('animate-prompt').focus({ preventScroll: true })
  }
  $('speak-audio').onchange = updateRecording

  function fillFilmPickers() {
    const stills = filesState.images.filter(f => f.group !== 'cast_refs')
    const realStills = stills.filter(f => !isTestFile(f))
    const pickPool = realStills.length ? realStills : stills
    const portraits = [...(filesState.portraits || [])].sort((a, b) => a.name.localeCompare(b.name))
    const all = [...stills, ...portraits]
    // /files is newest first. Prefer real user camera renders over automated test files, battlemaps and montage sheets.
    const render = pickPool.find(f => f.label.startsWith('workspace/renders/') && !f.name.includes('_battlemap_'))
      || pickPool.find(f => f.rel.startsWith('stage/renders/') || f.name.endsWith('_preview.png'))
      || pickPool[0]
    const relight = pickPool.find(f => f.group === 'workspace' && f.name.startsWith('relight_'))
    fillSource(all, render)
    const preferred = relight && (!render || relight.mtime >= render.mtime) ? relight : render
    fillFirst(all, preferred)
    fillSpeaker(all, preferred)
    fillSelect($('speak-audio'), filesState.audios || [], { compact: true, emptyLabel: 'Choose a recording' })
    updateRecording()
    fillTakes()
    for (const n of [1, 2, 3, 4]) fillSelect($('animate-ref-' + n), [...portraits, ...stills], { compact: true, emptyLabel: 'None' })
    for (const { fields } of Object.values(options)) {
      for (const field of fields) {
        if (['image', 'video', 'audio', 'file'].includes(field.type)) {
          fillSelect(field.control, optionFiles(field.type), { compact: true, emptyLabel: 'None' })
        }
      }
    }
    fillSelect($('animate-last'), all, { compact: true, emptyLabel: 'None' })
    for (const select of castPickers) {
      fillSelect(select, [...portraits, ...stills], { compact: true, emptyLabel: 'None' })
    }
    if ($('gen-ref')) {
      fillSelect($('gen-ref'), [...portraits, ...stills], { compact: true, emptyLabel: 'None (Text-to-Image)' })
    }
    const audios = filesState.audios || []
    const videos = filesState.videos || []
    if ($('sfx-video')) fillSelect($('sfx-video'), videos, { compact: true, emptyLabel: 'Choose a video clip' })
    if ($('mix-video')) fillSelect($('mix-video'), videos, { compact: true, emptyLabel: 'Audio-Only Mixdown (.wav)' })
    for (const id of ['mix-dialogue', 'mix-foley', 'mix-ambience', 'mix-score']) {
      if ($(id)) fillSelect($(id), audios, { compact: true, emptyLabel: 'None' })
    }
    updateRefChips()
    renderDailies()
  }

  let fileRequest = 0, projectEpoch = 0, rulerRequest = 0, activeProject = null
  function syncSource() {
    ++rulerRequest
    $('ruler-output').hidden = true
    $('ruler-output').textContent = ''
    const still = filesState.images.some(i => i.id === $('cam-source').value)
    $('finish-hint').textContent = capabilities.missing(['cam-finish', 'photo-ruler']).join(' · ')
    $('btn-photo-ruler').disabled = !still || capabilities.missing(['photo-ruler']).length > 0
    $('btn-photo-ruler').title = still ? 'Audit the selected still' : 'Photo Ruler requires a still image'
    $('btn-cam-finish').disabled = capabilities.missing(['cam-finish']).length > 0 || !$('cam-source').value
  }
  capabilities.onChange(syncSource)
  $('cam-upload').onclick = () => $('upload-cam-finish').click()
  $('cam-source').onchange = $('cam-ruler-profile').onchange = syncSource
  function switchProject(project) {
    activeProject = project
    ++projectEpoch
    ++fileRequest
    $('cam-source').replaceChildren()
    syncSource()
    $('cam-output').hidden = true
    $('cam-image').removeAttribute('src')
    $('cam-video').removeAttribute('src')
    $('cam-video').load()
    $('cam-open').onclick = null
    selectedJobId = null
    $('job-logs').textContent = $('log-title').textContent = ''
    $('jobs-list').replaceChildren()
    for (const id of finishPreviews) lastNotifiedDone.delete(id)
    finishPreviews.clear()
    refreshJobs()
  }

  async function refreshFiles() {
    if (!backendOnline) return
    const request = ++fileRequest
    try {
      const files = await api('files')
      if (request !== fileRequest) return
      filesState = files
      fillFilmPickers()
      fillSelect($('previs-control'), filesState.videos, { preferSubstr: 'clay' })
      fillSelect($('previs-first-frame'), filesState.images, { emptyLabel: 'None (text + layout only)' })
      fillSelect($('rescue-ai'), filesState.videos, { preferSubstr: 'previs_ltx' })
      fillSelect($('rescue-clean'), filesState.videos, { preferSubstr: 'clean_plate' })
      const camMedia = [...(filesState.images || []), ...(filesState.videos || [])]
        .filter(canFinish).sort((a, b) => (b.mtime || 0) - (a.mtime || 0))
      const previous = $('cam-source').value
      fillSelect($('cam-source'), camMedia, { compact: true })
      if (!previous || previous !== $('cam-source').value) syncSource()
      loadRoiFrame()
    } catch (err) {
      console.warn('Could not list files', err)
    }
  }

  async function handleUpload(input, targetSelectId) {
    const epoch = projectEpoch
    const file = input.files?.[0]
    input.value = ''
    if (!file) return
    if (targetSelectId === 'cam-source' && !canFinish({ ext: file.name.slice(file.name.lastIndexOf('.')) })) {
      return message('Choose a supported Finish image or video.')
    }
    message(`Uploading ${file.name}…`)
    try {
      const res = await fetch('../api/upload?name=' + encodeURIComponent(file.name), {
        method: 'POST',
        headers: { 'X-Filename': encodeURIComponent(file.name) },
        body: file,
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.error || `Upload HTTP ${res.status}`)
      await refreshFiles()
      if (epoch !== projectEpoch) return
      if (targetSelectId && $(targetSelectId)) {
        $(targetSelectId).value = data.file.id
        $(targetSelectId).dispatchEvent(new Event('change'))
      }
      message(`Uploaded ${file.name}`)
    } catch (err) {
      message('Upload failed: ' + err.message)
    }
  }

  $('upload-previs').onchange = () => handleUpload($('upload-previs'), 'previs-control')
  $('upload-rescue').onchange = () => handleUpload($('upload-rescue'), 'rescue-ai')
  if ($('upload-cam-finish')) $('upload-cam-finish').onchange = () => handleUpload($('upload-cam-finish'), 'cam-source')
  $('btn-upload-relight').onclick = () => $('upload-relight').click()
  $('upload-relight').onchange = () => handleUpload($('upload-relight'), 'relight-source')
  $('btn-upload-audio').onclick = () => $('upload-audio').click()
  $('upload-audio').onchange = () => handleUpload($('upload-audio'), 'speak-audio')

  // ---- Interactive ROI Canvas ----
  const canvas = $('roi-canvas')
  const ctx = canvas.getContext('2d')

  function parseRoiInput() {
    const m = $('rescue-roi').value.trim().match(/^(\d+),(\d+),(\d+),(\d+)$/)
    if (!m) return
    roiBox = { x: +m[1], y: +m[2], w: +m[3], h: +m[4] }
    $('roi-readout').textContent = `${roiBox.x},${roiBox.y},${roiBox.w},${roiBox.h}`
    drawRoi()
  }

  function syncRoiInput() {
    const text = `${Math.round(roiBox.x)},${Math.round(roiBox.y)},${Math.round(roiBox.w)},${Math.round(roiBox.h)}`
    $('rescue-roi').value = text
    $('roi-readout').textContent = text
  }

  window.addEventListener('studio-theme', drawRoi)
  function drawRoi() {
    const colors = getComputedStyle(document.documentElement)
    ctx.clearRect(0, 0, canvas.width, canvas.height)
    if (roiImage && roiImage.complete && roiImage.naturalWidth) {
      ctx.drawImage(roiImage, 0, 0, canvas.width, canvas.height)
    } else {
      ctx.fillStyle = colors.getPropertyValue('--field').trim()
      ctx.fillRect(0, 0, canvas.width, canvas.height)
      ctx.fillStyle = colors.getPropertyValue('--mute').trim()
      ctx.font = '13px Manrope, sans-serif'
      ctx.textAlign = 'center'
      ctx.fillText('Select a clean 3D plate video to load Frame 1', canvas.width / 2, canvas.height / 2)
    }
    const sx = canvas.width / roiNatW
    const sy = canvas.height / roiNatH
    const rx = roiBox.x * sx
    const ry = roiBox.y * sy
    const rw = roiBox.w * sx
    const rh = roiBox.h * sy
    ctx.save()
    ctx.fillStyle = colors.getPropertyValue('--gold').trim() + '2e'
    ctx.strokeStyle = colors.getPropertyValue('--gold').trim()
    ctx.lineWidth = 2.2
    ctx.fillRect(rx, ry, rw, rh)
    ctx.strokeRect(rx, ry, rw, rh)
    ctx.restore()
  }

  function loadRoiFrame() {
    const id = $('rescue-clean').value || $('rescue-ai').value
    if (!id) { roiImage = null; drawRoi(); return }
    const img = new Image()
    img.onload = () => {
      roiImage = img
      roiNatW = img.naturalWidth || 768
      roiNatH = img.naturalHeight || 432
      canvas.width = roiNatW
      canvas.height = roiNatH
      drawRoi()
    }
    img.src = `../api/frame?id=${encodeURIComponent(id)}&t=0`
  }

  function canvasPoint(ev) {
    const rect = canvas.getBoundingClientRect()
    return {
      x: Math.max(0, Math.min(roiNatW, ((ev.clientX - rect.left) / rect.width) * roiNatW)),
      y: Math.max(0, Math.min(roiNatH, ((ev.clientY - rect.top) / rect.height) * roiNatH)),
    }
  }

  canvas.onpointerdown = ev => {
    if (ev.button) return
    const pt = canvasPoint(ev)
    dragging = { x0: pt.x, y0: pt.y }
    canvas.setPointerCapture(ev.pointerId)
  }
  canvas.onpointermove = ev => {
    if (!dragging) return
    const pt = canvasPoint(ev)
    roiBox = {
      x: Math.round(Math.min(dragging.x0, pt.x)),
      y: Math.round(Math.min(dragging.y0, pt.y)),
      w: Math.max(8, Math.round(Math.abs(pt.x - dragging.x0))),
      h: Math.max(8, Math.round(Math.abs(pt.y - dragging.y0))),
    }
    syncRoiInput()
    drawRoi()
  }
  canvas.onpointerup = () => { dragging = null }
  canvas.onpointercancel = () => { dragging = null }
  $('rescue-roi').oninput = parseRoiInput
  $('rescue-clean').onchange = loadRoiFrame
  $('rescue-ai').onchange = () => { if (!$('rescue-clean').value) loadRoiFrame() }

  // ---- Pipeline Submit Handlers ----
  function filmStatus(action, text, error = false) {
    const status = $(action + '-status')
    status.classList.toggle('err', error)
    status.textContent = text
  }
  // Advice about the current settings. It never covers the progress of a job.
  function filmHint(action, text) {
    // Said once per change, so a refresh does not wipe a finished job's message.
    if (filmJobs.has(action) || hints[action] === text) return
    hints[action] = text
    filmStatus(action, text)
  }

  async function submitFilm(action, body) {
    setBusy('btn-' + action, true)
    filmStatus(action, 'Submitting to the job queue…')
    try {
      // `body` is the payload for the original route, or a function that sends the job itself.
      const { job } = await (typeof body === 'function' ? body() : post('pipeline/' + action, body))
      selectedJobId = job.id
      filmJobs.set(action, job.id)
      filmStatus(action, 'Queued. Follow progress in Live Logs.')
      refreshJobs()
    } catch (err) {
      filmStatus(action, err.message, true)
    } finally {
      setBusy('btn-' + action, false)
    }
  }

  function syncGeneratePreset() {
    const preset = $('gen-preset').value
    const needsName = preset === 'cast_ref' || preset === 'backdrop'
    $('gen-filename-wrap').hidden = !needsName
    $('gen-filename').disabled = !needsName
    $('gen-filename').required = needsName
    const defaultAspect = { still: '16:9', cast_ref: '3:4', backdrop: '21:9', square: '1:1' }[preset] || '16:9'
    $('gen-aspect').value = defaultAspect
  }
  $('gen-preset').onchange = syncGeneratePreset
  syncGeneratePreset()

  $('card-generate').onsubmit = event => {
    event.preventDefault()
    const preset = $('gen-preset').value
    const saveAs = preset === 'cast_ref' ? 'cast_ref' : preset === 'backdrop' ? 'backdrop' : 'output'
    const refId = $('gen-ref').value
    const rawName = $('gen-filename').value.trim().replace(/\s+/g, '_').replace(/[^A-Za-z0-9_-]/g, '')
    if (!isLegacy('generate')) {
      return submitFilm('generate', () => executeJob('generate', {
        prompt: $('gen-prompt').value,
        ref_ids: refId ? [refId] : [],
        ...(saveAs === 'output' ? {} : { save_as: saveAs, filename: rawName }),
      }, { aspect: $('gen-aspect').value }))
    }
    submitFilm('generate', {
      prompt: $('gen-prompt').value,
      aspect: $('gen-aspect').value,
      save_as: saveAs,
      filename: rawName || undefined,
      ref_ids: refId ? [refId] : [],
      steps: $('gen-steps').valueAsNumber,
      lora: $('gen-lora').checked ? 'realism-engine' : '',
      gpu: $('gen-gpu').value,
      keep_session: $('gen-keep').checked,
    })
  }

  $('card-relight').onsubmit = event => {
    event.preventDefault()
    if (!isLegacy('relight')) {
      return submitFilm('relight', () => executeJob('relight', {
        source_id: $('relight-source').value,
        ref_ids: castPickers.map(select => select.value).filter(Boolean),
        prompt: $('relight-prompt').value,
      }))
    }
    submitFilm('relight', {
      source_id: $('relight-source').value,
      ref_ids: castPickers.map(select => select.value).filter(Boolean),
      prompt: $('relight-prompt').value,
      steps: $('relight-steps').valueAsNumber,
      lora: $('relight-lora').checked ? 'realism-engine' : '',
      no_snapback: $('relight-no-snapback').checked,
      gpu: $('relight-gpu').value,
      keep_session: $('relight-keep').checked,
    })
  }
  $('card-animate').onsubmit = event => {
    event.preventDefault()
    const omni = $('animate-provider').value === 'google_gemini'
    const seconds = $('animate-duration')
    const length = seconds.disabled || !seconds.value ? {} : { duration: seconds.valueAsNumber }
    const [resolution, aspect] = [$('animate-resolution').value, $('animate-aspect').value]
    const look = omni ? {
      ...(resolution ? { resolution } : {}),
      ...(aspect ? { aspect } : {}),
      native_audio: $('animate-native-audio').checked,
      relax_safety: $('animate-relax-safety').checked,
    } : {}
    if (isRefining()) {
      const take = refinable().find(item => item.id === $('animate-refine').value)
      if (!take) return filmStatus('animate', 'That take is gone. Pick another one.', true)
      return submitFilm('animate', () => executeJob('animate', {
        prompt: $('animate-prompt').value, previous_interaction_id: take.interaction_id,
      }, { ...length, ...look }, 'edit_turn'))
    }
    if (!isLegacy('animate')) {
      const refs = omni ? [1, 2, 3, 4].map(n => $('animate-ref-' + n).value).filter(Boolean) : []
      return submitFilm('animate', () => executeJob('animate', {
        prompt: $('animate-prompt').value,
        first_frame_id: $('animate-first').value,
        ...($('animate-last').value ? { last_frame_id: $('animate-last').value } : {}),
        ...(refs.length ? { ref_ids: refs } : {}),
      }, { ...length, ...look }))
    }
    submitFilm('animate', {
      first_frame_id: $('animate-first').value,
      last_frame_id: $('animate-last').value || undefined,
      prompt: $('animate-prompt').value,
      engine: $('animate-engine').value,
      duration: $('animate-duration').valueAsNumber,
      gpu: $('animate-gpu').value,
      keep_session: $('animate-keep').checked,
      reuse_session: $('animate-reuse').checked,
    })
  }
  // Lip-sync jobs waiting for their voice recording. Settings are fixed when the button is pressed.
  const voiceSteps = new Map()
  function speakFrom(scene) {
    if (!isLegacy('speak')) {
      const body = { job_type: 'voice_lipsync', mode: 'lipsync', provider: $('speak-provider').value, options: readOptions('speak') }
      return audio => post('jobs/execute', { ...body, inputs: { ...scene, audio_id: audio } })
    }
    const body = {
      ...scene, gpu: $('speak-gpu').value,
      keep_session: $('speak-keep').checked, reuse_session: $('speak-reuse').checked,
    }
    return audio => post('pipeline/speak', { ...body, audio_id: audio })
  }
  $('card-speak').onsubmit = event => {
    event.preventDefault()
    const source = $('speak-source').value
    const scene = { image_id: $('speak-image').value, prompt: $('speak-prompt').value }
    if (source === 'native') {
      return submitFilm('speak', () => executeJob('speak', { ...scene, text: $('speak-text').value }))
    }
    if (source === 'zonos3' || (source === 'elevenlabs' && !isLegacy('speak'))) {
      // The voice is its own job. Its recording then goes to whichever provider does the lip-sync.
      const next = speakFrom(scene)
      return submitFilm('speak', async () => {
        const result = await post('sound/dialogue', {
          engine: source,
          voice: source === 'zonos3' ? $('speak-zonos-voice').value : $('speak-voice').value,
          custom_voice_id: $('speak-voice').value === 'custom' && source === 'elevenlabs' ? $('speak-custom-voice-id').value.trim() : '',
          text: $('speak-text').value.trim(),
        })
        voiceSteps.set(result.job.id, next)
        return result
      })
    }
    if (!isLegacy('speak')) return submitFilm('speak', () => speakFrom(scene)($('speak-audio').value))
    const voice = $('speak-voice').value
    const line = voice === 'audio' ? { audio_id: $('speak-audio').value } : {
      text: $('speak-text').value,
      voice,
      custom_voice_id: voice === 'custom' ? $('speak-custom-voice-id').value.trim() : undefined,
      stability: $('speak-stability').valueAsNumber,
    }
    submitFilm('speak', {
      ...line,
      image_id: $('speak-image').value,
      prompt: $('speak-prompt').value,
      gpu: $('speak-gpu').value,
      keep_session: $('speak-keep').checked,
      reuse_session: $('speak-reuse').checked,
    })
  }

  // ---- Title cards ----
  const titleCards = {
    noir_title_sting: {
      hint: 'A tear of light splits your title in two over midnight rain.',
      title: ['Title', 'Rain on Canal Street', 48], subtitle: ['Subtitle (optional)', 'A Midnight Mystery', 60], max: 8,
    },
    dossier_card: {
      hint: 'A case folder lands on the desk, the headline prints and a stamp drops.',
      title: ['Headline', 'The Clockmaker Who Never Came Home', 52], subtitle: ['Stamp (optional)', 'Unsolved', 24], max: 6,
    },
    lower_third: {
      hint: 'A name plate with a see-through background, ready to lay over a shot.',
      title: ['Name', 'Ada Vale', 40], subtitle: ['Role / Title (optional)', 'Night Desk Reporter', 56], max: 6,
    },
  }
  let titleAccent = '#efbc6f'
  const accentPicker = el('input')
  accentPicker.type = 'color'
  accentPicker.title = 'Pick any color'
  accentPicker.setAttribute('aria-label', 'Custom accent color')
  const accentButtons = [['Studio Gold', titleAccent], ...swatches].map(([name, color]) => {
    const button = el('button', null, 'tint-swatch')
    button.type = 'button'
    button.title = name
    button.dataset.accent = color
    button.setAttribute('aria-label', name)
    button.style.setProperty('--swatch', color)
    button.onclick = () => setAccent(color)
    return button
  })
  function setAccent(color) {
    titleAccent = accentPicker.value = color
    for (const button of accentButtons) button.setAttribute('aria-pressed', button.dataset.accent === color)
  }
  accentPicker.oninput = () => setAccent(accentPicker.value)
  $('title-accents').replaceChildren(...accentButtons, accentPicker)
  setAccent(titleAccent)

  function syncTitleSliders() {
    $('title-duration-value').textContent = $('title-duration').valueAsNumber + ' s'
    for (const name of ['rain', 'glow']) $(`title-${name}-value`).textContent = $('title-' + name).value
  }
  for (const name of ['duration', 'rain', 'glow']) $('title-' + name).oninput = syncTitleSliders
  function syncTitlePreset() {
    const preset = $('title-preset').value
    const card = titleCards[preset]
    $('title-hint').textContent = card.hint
    for (const [id, [label, example, longest]] of [['title-text', card.title], ['title-subtitle', card.subtitle]]) {
      $(id + '-label').textContent = label
      $(id).placeholder = example
      $(id).maxLength = longest
      // maxLength only limits typing, so text carried over from another template is trimmed here.
      $(id).value = $(id).value.slice(0, longest)
    }
    $('title-case-wrap').hidden = $('title-case').disabled = preset !== 'dossier_card'
    for (const field of $('card-titles').querySelectorAll('[data-noir]')) field.hidden = preset !== 'noir_title_sting'
    $('title-duration').max = card.max
    syncTitleSliders()
  }
  $('title-preset').onchange = syncTitlePreset
  syncTitlePreset()

  $('card-titles').onsubmit = event => {
    event.preventDefault()
    const preset = $('title-preset').value
    const send = payload => submitFilm('bloodshot', isLegacy('titles') ? payload : () => executeJob('titles', {
      title: payload.title, subtitle: payload.subtitle, accent_color: payload.accent_color,
    }, { duration: payload.duration }))
    send({
      preset,
      title: $('title-text').value,
      subtitle: $('title-subtitle').value,
      case_id: preset === 'dossier_card' ? $('title-case').value : undefined,
      accent_color: titleAccent,
      duration: $('title-duration').valueAsNumber,
      set: preset === 'noir_title_sting'
        ? { rain: $('title-rain').valueAsNumber, glow: $('title-glow').valueAsNumber } : undefined,
    })
  }

  const duration = $('animate-duration')
  function describeDuration() {
    if (filmJobs.has('animate')) return
    if (isRefining()) return filmHint('animate', 'Omni changes the take you picked and saves the result as a new clip.')
    if ($('animate-provider').value === 'google_gemini') {
      return filmHint('animate', $('animate-last').value ? 'With an end frame, Omni makes 3 to 10 seconds at 24 fps.'
        : 'Omni makes 3 to 15 seconds at 24 fps.')
    }
    if (!isLegacy('animate')) return filmHint('animate', 'The clip appears in Studio Dailies → Videos.')
    if (!duration.validity.valid) return
    const n = Math.round(duration.valueAsNumber * 24)
    const frames = n + (5 - n % 17 + 17) % 17
    filmHint('animate', `H3 rounds to ${frames} frames at 24 fps (≈ ${(frames / 24).toFixed(2)} s).`)
  }
  duration.oninput = describeDuration
  providers.onChange(fillProviders)
  fillProviders()

  $('btn-previs-render').onclick = async () => {
    try {
      const res = await post('previs/render', {
          control_video_id: $('previs-control').value,
          first_frame_id: $('previs-first-frame').value || undefined,
          engine: $('previs-engine').value,
          gpu: $('previs-gpu').value,
          prompt: $('previs-prompt').value,
          frames: Number($('previs-frames').value) || 49,
          steps: Number($('previs-steps').value) || 25,
          keep_session: $('previs-keep').checked,
          reuse_session: $('previs-reuse').checked,
        })
      selectedJobId = res.job.id
      message('Previs render queued')
      refreshJobs()
    } catch (err) {
      message('Previs error: ' + err.message)
    }
  }

  $('btn-rescue-patch').onclick = async () => {
    try {
      const res = await post('rescue/patch', {
          ai_video_id: $('rescue-ai').value,
          clean_plate_id: $('rescue-clean').value,
          roi: $('rescue-roi').value.trim(),
          feather: Number($('rescue-feather').value) || 6,
          color_match: $('rescue-color-match').checked,
        })
      selectedJobId = res.job.id
      message('Local Sign-Rescue patch started ($0)')
      refreshJobs()
    } catch (err) {
      message('Sign-Rescue error: ' + err.message)
    }
  }

  $('btn-rescue-alpha').onclick = async () => {
    try {
      const res = await post('rescue/alpha', {
          ai_video_id: $('rescue-ai').value,
          clean_plate_id: $('rescue-clean').value,
          gpu: $('rescue-gpu').value,
          feather: Number($('rescue-feather').value) || 4,
          shadow_band: Number($('rescue-shadow').value) || 12,
          keep_session: $('rescue-keep').checked,
        })
      selectedJobId = res.job.id
      message('Colab Alpha-Comp queued')
      refreshJobs()
    } catch (err) {
      message('Alpha-Comp error: ' + err.message)
    }
  }

  if ($('btn-cam-finish')) {
    $('btn-cam-finish').onclick = async () => {
      try {
        const epoch = projectEpoch
        const stamp = $('cam-stamp').value.normalize('NFKC')
        if (!$('cam-source').value || !$('cam-iso').reportValidity() || !$('cam-ev').reportValidity()) return
        if (/\p{C}|\p{Zl}|\p{Zp}/u.test(stamp) || stamp.trim().startsWith('-') || stamp.length > 80) {
          return message('Use up to 80 printable stamp characters without a leading hyphen.')
        }
        const res = await post('cam-finish', {
          source_id: $('cam-source').value,
          preset: $('cam-preset').value,
          iso: $('cam-iso').valueAsNumber,
          ev: $('cam-ev').valueAsNumber,
          stamp: stamp.trim(),
          calm: $('cam-calm').checked,
          ae: $('cam-ae').checked,
        })
        if (epoch !== projectEpoch || res.job.meta.project !== activeProject) return
        selectedJobId = res.job.id
        message(`Cam-Finish (${$('cam-preset').value}) started ($0 Local)`)
        refreshJobs()
      } catch (err) {
        message('Cam-Finish error: ' + err.message)
      }
    }
  }

  if ($('btn-photo-ruler')) {
    $('btn-photo-ruler').onclick = async () => {
      const out = $('ruler-output')
      const request = ++rulerRequest, project = activeProject, source = $('cam-source').value
      const stale = () => request !== rulerRequest || project !== activeProject || source !== $('cam-source').value
      try {
        out.hidden = false
        out.textContent = 'Measuring…'
        const res = await post('photo-ruler', {
          source_id: $('cam-source').value,
          profile: $('cam-ruler-profile').value,
        })
        if (stale()) return
        const r = res.result
        const m = r.metrics
        const lines = [
          `[${r.status}] ${r.name} (${res.profile})`,
          `d40=${m.d40.toFixed(1)}% · p50=${m.p50.toFixed(0)} · over=${m.over.toFixed(1)}% · S50=${m.S50.toFixed(0)}% · C95=${m.C95.toFixed(1)} · hf50=${m.hf50.toFixed(1)} · flat=${m.flat.toFixed(0)}%`,
        ]
        for (const fl of (r.flags || [])) lines.push(`! ${fl}`)
        out.style.whiteSpace = 'pre-wrap'
        out.textContent = lines.join('\n')
        message(`Photo Ruler: ${r.status}`)
      } catch (err) {
        if (stale()) return
        out.hidden = false
        out.textContent = 'Photo Ruler error: ' + err.message
        message('Photo Ruler error: ' + err.message)
      }
    }
  }

  // ---- Jobs & Live Logs ----
  const lastNotifiedDone = new Set(), finishPreviews = new Set()
  let firstPoll = true

  // Jobs from the shared provider route land in the same preview as the original ones.
  const providerPreviews = {
    generate: 'pipeline_generate', relight: 'pipeline_relight', animate: 'pipeline_animate', edit_turn: 'pipeline_animate',
    lipsync: 'pipeline_speak', dialogue: 'sound_dialogue', sfx: 'sound_sfx', video_foley: 'sound_foley',
    ambience: 'sound_ambience', score: 'sound_score', mix: 'sound_mix', title_card: 'bloodshot_card',
    previs_render: 'previs_render', rescue: 'rescue_patch',
  }
  const previewKind = job => job.kind?.startsWith('provider_') ? providerPreviews[job.meta?.mode] ?? job.kind : job.kind

  function runningOn(job) {
    if (previewKind(job) === 'bloodshot_card' && (job.meta?.provider ?? 'local_free') === 'local_free') return 'Rendering on this computer…'
    const local = 'Running on this computer…'
    if (job.meta?.provider) {
      return providers.get(job.meta.provider)?.pricing_tier === 'free_local' ? local : `Running on ${providers.title(job.meta.provider)}…`
    }
    return job.lane?.startsWith('local_') ? local : `Running on ${providers.title('colab_cli')}…`
  }

  function renderJobOutputPreview(job, historical) {
    const primary = job.outputs[0]
    const kind = previewKind(job)
    if (kind === 'pipeline_generate') {
      $('generate-image').src = primary.media_url
      $('generate-open').onclick = () => showImage('api/media?id=' + primary.id, primary.name)
      $('generate-output').hidden = false
      if (!historical) {
        const dest = job.meta?.save_as
        filmStatus('generate', dest === 'backdrop'
          ? 'Backdrop saved! Open Scene Composer → Outdoor Stage to use it.'
          : dest === 'cast_ref'
            ? 'Portrait saved to Cast Portraits!'
            : 'Image ready in Studio Dailies.')
      }
    } else if (kind === 'pipeline_relight') {
      $('relight-image').src = primary.media_url
      $('relight-open').onclick = () => showImage('api/media?id=' + primary.id, primary.name)
      $('relight-output').hidden = false
      if (!historical) {
        // Select immediately, even if a file list refresh is still in flight.
        for (const select of [$('animate-first'), $('speak-image')]) {
          if (![...select.options].some(o => o.value === primary.id)) {
            select.add(new Option(primary.name, primary.id))
          }
          select.value = primary.id
          select.dispatchEvent(new Event('change'))
        }
        filmStatus('relight', 'Still selected for animation and lip-sync.')
      }
    } else if (kind === 'pipeline_animate' || kind === 'pipeline_speak') {
      const action = kind.slice('pipeline_'.length)
      $(action + '-video').src = primary.media_url
      $(action + '-output').hidden = false
      if (!historical) filmStatus(action, 'Clip ready. Play it below.')
    } else if (kind === 'bloodshot_card') {
      $('bloodshot-video').src = primary.media_url
      $('bloodshot-output').hidden = false
      if (!historical) filmStatus('bloodshot', 'Title card ready in Studio Dailies → Videos.')
    } else if (kind === 'stage_render' && primary) {
      const st = $('stage-job-status')
      st.className = 'mini-status'
      st.textContent = `Rendered ${primary.name}`
      const button = el('button', null, 'picture')
      const img = new Image()
      img.src = primary.media_url
      img.alt = job.title
      button.append(img)
      const cap = el('span', 'Custom Still')
      button.append(cap)
      button.onclick = () => showImage('api/media?id=' + primary.id, job.title)
      $('render').replaceChildren(button)
      message('Custom stage render complete')
    } else if (kind === 'previs_render' && primary) {
      $('previs-video').src = primary.media_url
      $('previs-output').hidden = false
      message('Previs clip ready')
    } else if ((kind === 'rescue_patch' || kind === 'rescue_alpha') && primary) {
      const aiId = job.meta?.ai_video_id
      if (aiId) $('rescue-before').src = `../api/media?id=${encodeURIComponent(aiId)}`
      $('rescue-after').src = primary.media_url
      $('rescue-compare').hidden = false
      message('Sign-Rescue output ready')
    } else if (kind === 'cam_finish' && primary) {
      const isVid = primary.role === 'video'
      $('cam-image').hidden = isVid
      $('cam-open').hidden = isVid
      $('cam-video').hidden = !isVid
      if (isVid) {
        $('cam-video').src = primary.media_url
      } else {
        $('cam-image').src = primary.media_url
        $('cam-open').onclick = () => showImage('api/media?id=' + primary.id, primary.name)
      }
      $('cam-output').hidden = false
      if (!historical) message(`Cam-Finish ready: ${primary.name}`)
    } else if (kind === 'previs_export') {
      const st = $('stage-job-status')
      st.className = 'mini-status'
      st.textContent = `Exported ${job.outputs.length} previs passes`
      message('Previs passes ready in Pipeline Desk')
    } else if (kind === 'sound_sfx' || kind === 'sound_foley') {
      const vid = job.outputs.find(o => o.role === 'video')
      const aud = job.outputs.find(o => o.role === 'audio') || primary
      $('sfx-audio').hidden = !aud
      if (aud) $('sfx-audio').src = aud.media_url
      $('sfx-video-out').hidden = !vid
      if (vid) $('sfx-video-out').src = vid.media_url
      $('sfx-output').hidden = false
      $('sfx-status').className = 'mini-status'
      $('sfx-status').textContent = 'SFX / Foley ready in Studio Dailies → Audio.'
    } else if (kind === 'sound_ambience') {
      $('ambience-audio').src = primary.media_url
      $('ambience-output').hidden = false
      $('ambience-status').className = 'mini-status'
      $('ambience-status').textContent = 'Seamless ambience loop ready.'
    } else if (kind === 'sound_score') {
      $('score-audio').src = primary.media_url
      $('score-output').hidden = false
      $('score-status').className = 'mini-status'
      $('score-status').textContent = 'Original score ready in Audio Dailies.'
    } else if (kind === 'sound_dialogue') {
      $('dialogue-audio').src = primary.media_url
      $('dialogue-output').hidden = false
      $('dialogue-status').className = 'mini-status'
      $('dialogue-status').textContent = 'Dialogue asset ready.'
      $('btn-dlg-to-lipsync').onclick = () => {
        useRecording()
        routeFile('speak-audio', primary.id, 'card-speak', 'Loaded dialogue into Voice & Lip-Sync')
      }
    } else if (kind === 'sound_mix') {
      const isVid = primary.role === 'video' || primary.kind === 'video'
      $('mix-video-out').hidden = !isVid
      $('mix-audio-out').hidden = isVid
      if (isVid) $('mix-video-out').src = primary.media_url
      else $('mix-audio-out').src = primary.media_url
      $('mix-output').hidden = false
      $('mix-status').className = 'mini-status'
      $('mix-status').textContent = isVid ? 'Mixed video ready!' : 'Audio mixdown ready!'
    }
  }

  async function refreshJobs() {
    if (!backendOnline) return
    try {
      const epoch = projectEpoch
      const result = await api('jobs')
      if (epoch !== projectEpoch) return
      const jobs = result.jobs.filter(j => j.kind !== 'cam_finish' || j.meta?.project === activeProject)
      const activeCount = jobs.filter(j => j.status === 'running' || j.status === 'queued').length
      const badge = $('job-badge')
      for (const node of [badge, $('queue-badge')]) {
        node.textContent = String(activeCount)
        node.hidden = node === badge && activeCount === 0
      }

      const list = $('jobs-list')
      if (!jobs.length) {
        list.replaceChildren(el('div', 'No jobs yet. Render a custom stage still or run a local Sign-Rescue patch.', 'empty-note'))
      } else {
        if (!selectedJobId || !jobs.some(j => j.id === selectedJobId)) selectedJobId = jobs[0].id
        list.replaceChildren(...jobs.map(job => {
          const item = el('button', null, 'job-item')
          item.type = 'button'
          if (job.id === selectedJobId) item.setAttribute('aria-current', 'true')
          const top = el('div', null, 'job-top')
          const tags = el('span', null, 'job-tags')
          const lane = laneBadge(job)
          if (lane) tags.append(lane)
          tags.append(el('span', job.status, 'job-pill ' + job.status))
          top.append(el('span', job.title, 'job-title'), tags)
          item.append(top)
          if (job.outputs?.length) {
            const outs = el('div', null, 'job-outputs')
            for (const o of job.outputs) {
              const a = el('a', o.name)
              a.href = o.media_url
              a.target = '_blank'
              a.rel = 'noopener'
              a.onclick = ev => ev.stopPropagation()
              outs.append(a)
            }
            item.append(outs)
          }
          item.onclick = () => { selectedJobId = job.id; refreshJobs() }
          return item
        }))
      }

      // Jobs arrive newest first. Restore only the latest result of each type
      // and refresh the file index once, even when opening a long job history.
      const previewed = new Set()
      for (const j of jobs) {
        if (j.status === 'done' && j.outputs?.length && !lastNotifiedDone.has(j.id)) {
          lastNotifiedDone.add(j.id)
          if (j.kind === 'cam_finish') finishPreviews.add(j.id)
          const kind = previewKind(j)
          if (!previewed.has(kind)) renderJobOutputPreview(j, firstPoll)
          previewed.add(kind)
        }
        if (j.status === 'failed' && j.kind === 'stage_render' && !lastNotifiedDone.has(j.id)) {
          lastNotifiedDone.add(j.id)
          const st = $('stage-job-status')
          st.className = 'mini-status err'
          st.textContent = j.error || 'Render failed'
        }
      }
      if (previewed.size && !firstPoll) {
        refreshFiles()
        refreshColab()
      }
      firstPoll = false
      for (const [action, id] of filmJobs) {
        const job = jobs.find(j => j.id === id)
        if (!job) continue
        if (job.status === 'running' || job.status === 'queued') {
          filmStatus(action, (voiceSteps.has(id) ? 'Step 1 of 2, voice. ' : '') +
            (job.status === 'running' ? runningOn(job) : 'Queued. Follow progress in Live Logs.'))
        } else if (voiceSteps.has(id) && job.status === 'done' && job.outputs?.length) {
          const next = voiceSteps.get(id)
          voiceSteps.delete(id)
          filmJobs.delete(action)
          submitFilm(action, () => next(job.outputs[0].id))
        } else {
          voiceSteps.delete(id)
          filmJobs.delete(action)
          if (job.status !== 'done') filmStatus(action, job.error || job.status, true)
        }
      }

      for (const [statusId, id] of soundJobs) {
        const job = jobs.find(j => j.id === id)
        if (!job || job.status === 'running' || job.status === 'queued') continue
        soundJobs.delete(statusId)
        if (job.status !== 'done') {
          $(statusId).className = 'mini-status err'
          $(statusId).textContent = job.error || titleCase(job.status)
        }
      }

      if (selectedJobId) {
        const detail = await api('jobs/' + selectedJobId)
        if (epoch !== projectEpoch || selectedJobId !== detail.id) return
        $('log-title').textContent = `${detail.title} · ${detail.status}`
        $('log-lane').replaceChildren(...[laneBadge(detail)].filter(Boolean))
        $('btn-job-cancel').hidden = !(detail.status === 'running' || detail.status === 'queued')
        $('job-logs').textContent = detail.logs?.length ? detail.logs.join('\n') : 'Waiting for output…'
        $('job-logs').scrollTop = $('job-logs').scrollHeight
      }
    } catch {
      // ignore transient polling errors
    }
  }

  $('btn-jobs-refresh').onclick = refreshJobs
  $('btn-job-cancel').onclick = async () => {
    if (!selectedJobId) return
    try {
      await post(`jobs/${selectedJobId}/cancel`)
      message('Cancel requested')
      refreshJobs()
    } catch (err) {
      message('Cancel failed: ' + err.message)
    }
  }

  buildSlotSelectors()
  fillVoices()
  drawRoi()

  // ---- Sound Department ----
  let soundCatalog = { earshot_sfx: [], zonos_voices: [], acestep: { online: false, adapters: [] }, elevenlabs_configured: false }

  function renderSfxBankOptions(filterText = '') {
    const sel = $('sfx-bank-id')
    if (!sel) return
    const q = filterText.trim().toLowerCase()
    const items = soundCatalog.earshot_sfx.filter(s => !q || s.id.toLowerCase().includes(q) || s.kinds.toLowerCase().includes(q))
    const prev = sel.value
    sel.replaceChildren()
    for (const s of items) {
      const opt = document.createElement('option')
      opt.value = s.id
      opt.textContent = `${s.id} (${s.dur_s.toFixed(2)}s${s.kinds ? ' · ' + s.kinds : ''})`
      sel.append(opt)
    }
    if (prev && items.some(s => s.id === prev)) sel.value = prev
  }

  function updateSfxMode() {
    const mode = $('sfx-mode')?.value || 'bank'
    const isBank = mode === 'bank'
    const isFoley = mode === 'video_foley'
    const isPrompt = mode === 'prompt'
    $('sfx-bank-wrap').hidden = !isBank
    $('sfx-bank-id').disabled = !isBank
    $('sfx-video-wrap').hidden = !isFoley
    $('sfx-video').disabled = !isFoley
    $('sfx-prompt-wrap').hidden = isBank
    $('sfx-prompt').disabled = isBank
    $('sfx-dur-wrap').hidden = isFoley
    $('sfx-gpu-wrap').hidden = !isFoley
    $('sfx-gpu').disabled = !isFoley
    $('sfx-foley-opts').hidden = !isFoley
    if (isPrompt && !$('sfx-dur').value) $('sfx-dur').value = '5'
    syncActions()
  }
  if ($('sfx-mode')) {
    $('sfx-mode').onchange = updateSfxMode
    $('sfx-bank-search').oninput = e => renderSfxBankOptions(e.target.value)
    updateSfxMode()
  }

  $('amb-engine').onchange = syncActions
  if ($('ambience-presets')) {
    for (const btn of $('ambience-presets').querySelectorAll('[data-amb]')) {
      btn.onclick = () => { $('amb-prompt').value = btn.dataset.amb }
    }
  }

  if ($('score-instrumental')) {
    const syncLyrics = () => {
      const inst = $('score-instrumental').checked
      $('score-lyrics-wrap').hidden = inst
      $('score-lyrics').disabled = inst
    }
    $('score-instrumental').onchange = syncLyrics
    syncLyrics()
  }

  function fillZonosVoices() {
    const select = $('speak-zonos-voice')
    const previous = select.value
    select.replaceChildren(new Option('Default ZONOS3 Voice', ''),
      ...(soundCatalog.zonos_voices || []).map(voice => new Option(voice.label, voice.id)))
    if ([...select.options].some(option => option.value === previous)) select.value = previous
  }

  function updateDialogueVoices() {
    const engine = $('dlg-engine')?.value || 'zonos3'
    const sel = $('dlg-voice')
    if (!sel) return
    const previous = sel.value
    sel.replaceChildren()
    if (engine === 'zonos3') {
      sel.add(new Option('Default ZONOS3 Voice', ''))
      for (const v of soundCatalog.zonos_voices || []) {
        sel.add(new Option(`${v.label}${v.scope !== 'default' ? ' ★' : ''}`, v.id))
      }
      if ([...sel.options].some(option => option.value === previous)) sel.value = previous
      sel.onchange = null
      $('dlg-custom-wrap').hidden = true
      $('dlg-custom-voice').disabled = true
    } else {
      sel.append(...voiceOptions(manifest, capabilities), new Option('Custom ElevenLabs Voice ID', 'custom'))
      if ([...sel.options].some(option => option.value === previous)) sel.value = previous
      const syncCustom = () => {
        const isC = sel.value === 'custom'
        $('dlg-custom-wrap').hidden = !isC
        $('dlg-custom-voice').disabled = !isC
      }
      sel.onchange = syncCustom
      syncCustom()
    }
  }
  if ($('dlg-engine')) {
    $('dlg-engine').onchange = () => { updateDialogueVoices(); syncActions() }
  }

  for (const [rangeId, outId] of [
    ['mix-dialogue-db', 'mix-dialogue-db-val'],
    ['mix-foley-db', 'mix-foley-db-val'],
    ['mix-ambience-db', 'mix-ambience-db-val'],
    ['mix-score-db', 'mix-score-db-val'],
  ]) {
    if ($(rangeId)) {
      $(rangeId).oninput = e => { $(outId).textContent = `${e.target.value} dB` }
    }
  }

  async function loadSoundCatalog() {
    if (!backendOnline) return
    try {
      soundCatalog = await api('sound/catalog')
      renderSfxBankOptions($('sfx-bank-search')?.value || '')
      const sounds = (soundCatalog.earshot_sfx || []).length
      $('sfx-mode').options[0].textContent = 'Local SFX Bank' + (sounds ? ` · ${sounds} sounds` : '') + ' ($0)'
      updateDialogueVoices()
      fillZonosVoices()
      const ace = soundCatalog.acestep || {}
      const pAce = $('pill-acestep')
      if (pAce) {
        pAce.textContent = ace.online ? `ACE-Step: Live ($0)` : 'ACE-Step: Offline'
        pAce.className = 'sound-pill ' + (ace.online ? 'online' : '')
      }
      const pZ = $('pill-zonos3')
      if (pZ) {
        const n = (soundCatalog.zonos_voices || []).length
        pZ.textContent = n ? `ZONOS3: Live (${n} voices, $0)` : 'ZONOS3: Offline'
        pZ.className = 'sound-pill ' + (n ? 'online' : '')
      }
      const pE = $('pill-earshot')
      if (pE) {
        const n = (soundCatalog.earshot_sfx || []).length
        pE.textContent = n ? `earshot: ${n} SFX ($0)` : 'earshot: Offline'
        pE.className = 'sound-pill ' + (n ? 'online' : '')
      }
      if ($('score-adapter-wrap') && ace.adapters?.length) {
        const sel = $('score-adapter')
        sel.replaceChildren(new Option('None (Base ACE-Step 1.5)', ''))
        for (const a of ace.adapters) sel.add(new Option(a, a))
        $('score-adapter-wrap').hidden = !isLegacy('score')
      }
    } catch {
      // ignore
    }
  }

  const soundJobs = new Map()
  async function submitSoundJob(endpoint, payload, statusId, btnId, toast) {
    const st = $(statusId)
    if (st) { st.className = 'mini-status'; st.textContent = 'Queueing sound job…' }
    setBusy(btnId, true)
    try {
      const res = await (typeof payload === 'function' ? payload() : post('sound/' + endpoint, payload))
      selectedJobId = res.job.id
      soundJobs.set(statusId, res.job.id)
      if (st) st.textContent = `Running: ${res.job.title}…`
      message(toast)
      refreshJobs()
    } catch (err) {
      if (st) { st.className = 'mini-status err'; st.textContent = err.message }
    } finally {
      setBusy(btnId, false)
    }
  }

  if ($('card-sfx')) {
    $('card-sfx').onsubmit = ev => {
      ev.preventDefault()
      if (!isLegacy('sfx')) {
        return submitSoundJob('sfx', () => executeJob('sfx', { prompt: $('sfx-prompt').value.trim() },
          { duration: Number($('sfx-dur').value) || 5 }), 'sfx-status', 'btn-sfx', 'Sound effect queued')
      }
      const mode = $('sfx-mode').value
      const payload = { mode }
      if (mode === 'bank') {
        payload.sound_id = $('sfx-bank-id').value
        if ($('sfx-dur').value) payload.duration = Number($('sfx-dur').value)
      } else if (mode === 'video_foley') {
        payload.video_id = $('sfx-video').value
        payload.prompt = $('sfx-prompt').value.trim()
        payload.gpu = $('sfx-gpu').value
        payload.xl = $('sfx-xl').checked
        payload.keep_alive = $('sfx-keep').checked
      } else {
        payload.prompt = $('sfx-prompt').value.trim()
        payload.duration = Number($('sfx-dur').value) || 5
      }
      submitSoundJob('sfx', payload, 'sfx-status', 'btn-sfx', 'SFX / Foley job queued')
    }
  }

  if ($('card-ambience')) {
    $('card-ambience').onsubmit = ev => {
      ev.preventDefault()
      if (!isLegacy('ambience')) {
        return submitSoundJob('ambience', () => executeJob('ambience', { prompt: $('amb-prompt').value.trim() },
          { duration: Number($('amb-dur').value) || 18 }), 'ambience-status', 'btn-ambience', 'Ambience loop queued')
      }
      submitSoundJob('ambience', {
        engine: $('amb-engine').value,
        prompt: $('amb-prompt').value.trim(),
        duration: Number($('amb-dur').value) || 18,
      }, 'ambience-status', 'btn-ambience', 'Ambience loop queued')
    }
  }

  if ($('card-score')) {
    $('card-score').onsubmit = ev => {
      ev.preventDefault()
      const payload = {
        prompt: $('score-prompt').value.trim(),
        instrumental: $('score-instrumental').checked,
        lyrics: $('score-lyrics').value.trim(),
        duration: Number($('score-dur').value) || 25,
        bpm: Number($('score-bpm').value) || 0,
        adapter: $('score-adapter')?.value || '',
      }
      if (!isLegacy('score')) {
        const { prompt, duration } = payload
        return submitSoundJob('score', () => executeJob('score', { prompt }, { duration }), 'score-status', 'btn-score', 'Original score queued')
      }
      submitSoundJob('score', payload, 'score-status', 'btn-score', 'Original score queued')
    }
  }

  if ($('card-dialogue')) {
    $('card-dialogue').onsubmit = ev => {
      ev.preventDefault()
      if (!isLegacy('dialogue')) {
        return submitSoundJob('dialogue', () => executeJob('dialogue', { text: $('dlg-text').value.trim() }),
          'dialogue-status', 'btn-dialogue', 'Dialogue synthesis queued')
      }
      submitSoundJob('dialogue', {
        engine: $('dlg-engine').value,
        voice: $('dlg-voice').value,
        custom_voice_id: $('dlg-custom-voice')?.value.trim() || '',
        text: $('dlg-text').value.trim(),
      }, 'dialogue-status', 'btn-dialogue', 'Dialogue synthesis queued')
    }
  }

  if ($('card-mix')) {
    $('card-mix').onsubmit = ev => {
      ev.preventDefault()
      const send = payload => submitSoundJob('mix', isLegacy('mix') ? payload : () => executeJob('mix',
        Object.fromEntries(Object.entries(payload).filter(([key, value]) => key.endsWith('_id') && value))),
        'mix-status', 'btn-mix', '4-Track Mix queued')
      send({
        video_id: $('mix-video').value,
        keep_video_audio: $('mix-keep-audio').checked,
        dialogue_id: $('mix-dialogue').value,
        dialogue_db: Number($('mix-dialogue-db').value),
        foley_id: $('mix-foley').value,
        foley_db: Number($('mix-foley-db').value),
        ambience_id: $('mix-ambience').value,
        ambience_db: Number($('mix-ambience-db').value),
        score_id: $('mix-score').value,
        score_db: Number($('mix-score-db').value),
      })
    }
  }

  // ---- Engine Room (Hardware Auto-Checker + Hugging Face Recommender) ----
  let engineReport = null
  let hfDeptFilter = 'all'

  function renderEngineRoom() {
    if (!engineReport) return
    const hw = engineReport.hardware || {}
    const hwGrid = $('engine-hw-grid')
    if (hwGrid) {
      hwGrid.replaceChildren(
        ...[
          ['GPU', hw.gpu_name || 'Unknown'],
          ['VRAM', hw.vram_gb ? `${hw.vram_gb} GB` : 'CPU / Shared'],
          ['System RAM', hw.ram_total_gb ? `${hw.ram_total_gb} GB (${hw.ram_avail_gb} GB free)` : '—'],
          ['CPU & OS', `${hw.cpu_cores || '?'} cores · ${hw.os || ''}`],
          ['Free Disk', hw.disk_free_gb ? `${hw.disk_free_gb} GB` : '—'],
        ].map(([k, v]) => {
          const box = el('div', null, 'hw-stat')
          box.append(el('small', k), el('strong', v))
          return box
        }),
      )
    }

    const engGrid = $('engine-status-grid')
    if (engGrid) {
      engGrid.replaceChildren(...(engineReport.engines || []).map(eng => {
        const c = el('div', null, 'eng-card')
        const top = el('div', null, 'eng-card-top')
        top.append(el('strong', eng.name), el('span', eng.status, 'eng-tag ' + eng.status))
        c.append(top, el('small', eng.detail || eng.department))
        return c
      }))
    }

    const dot = $('engine-dot')
    if (dot) {
      dot.classList.toggle('live', (engineReport.online_count || 0) >= 2)
      dot.classList.toggle('warn', (engineReport.online_count || 0) === 1)
    }

    const hfList = $('engine-hf-list')
    if (hfList) {
      const items = (engineReport.recommendations || []).filter(m => hfDeptFilter === 'all' || m.department === hfDeptFilter)
      hfList.replaceChildren(...items.map(m => {
        const card = el('article', null, 'hf-card')
        const top = el('div', null, 'hf-card-top')
        const titleWrap = el('div')
        titleWrap.append(el('div', m.department, 'eyebrow'), el('h4', m.name))
        top.append(titleWrap, el('span', m.fit_label, 'fit-badge ' + m.fit))
        const meta = el('div', null, 'hf-meta')
        meta.append(
          el('span', `VRAM: ${m.min_vram_gb}–${m.recommended_vram_gb} GB`),
          el('span', `License: ${m.license}`),
        )
        if (m.gated || m.hf_gated) meta.append(el('span', 'Gated (HF Login)'))
        if (m.hf_ok) {
          meta.append(el('span', `↓ ${Number(m.hf_downloads || 0).toLocaleString()}/mo`))
          meta.append(el('span', `♥ ${Number(m.hf_likes || 0).toLocaleString()}`))
        }
        const link = el('a', `Open ${m.hf_repo} on Hugging Face ↗`, 'hf-link')
        link.href = m.hf_url
        link.target = '_blank'
        link.rel = 'noopener noreferrer'
        card.append(top, el('p', m.summary), meta, link)
        return card
      }))
    }
  }

  async function loadEngineRoom(liveHf = false) {
    if (!backendOnline) return
    const btnHf = $('btn-engine-hf')
    if (liveHf && btnHf) { btnHf.disabled = true; btnHf.textContent = 'Checking Hugging Face…' }
    try {
      engineReport = await api('system/engines' + (liveHf ? '?live_hf=1' : ''))
      renderEngineRoom()
      if (liveHf) message('Hugging Face model metadata updated')
    } catch (err) {
      if (liveHf) message('Hugging Face check failed: ' + err.message)
    } finally {
      if (btnHf) { btnHf.disabled = false; btnHf.textContent = 'Check Hugging Face Live' }
    }
  }

  if ($('btn-engine-room') && $('engine-room')) {
    $('btn-engine-room').onclick = () => {
      document.getElementById('settings-dialog').close()
      $('engine-room').showModal()
      loadEngineRoom(false)
    }
    $('btn-engine-refresh').onclick = () => {
      loadEngineRoom(false)
      capabilities.refresh()
    }
    $('btn-engine-hf').onclick = () => loadEngineRoom(true)
    for (const btn of $('hf-dept-filters').children) {
      btn.onclick = () => {
        hfDeptFilter = btn.dataset.dept
        for (const o of $('hf-dept-filters').children) o.setAttribute('aria-pressed', o === btn ? 'true' : 'false')
        renderEngineRoom()
      }
    }
  }

  async function boot() {
    try {
      await api('health')
      const projects = await api('projects')
      activeProject ??= projects.active
      setBackendState(true)
      await Promise.all([capabilities.refresh(), providers.refresh().then(refreshColab), refreshFiles(), refreshJobs(), loadSoundCatalog(), loadEngineRoom(false)])
    } catch {
      setBackendState(false)
    }
    if (!pollTimer) {
      pollTimer = setInterval(() => {
        if (!document.hidden && backendOnline) refreshJobs()
      }, 2000)
    }
  }

  boot()

  return {
    switchProject, syncStageSlots,
    refreshCatalog() {
      buildSlotSelectors()
      syncStageSlots(getCurrentRoom())
      fillVoices()
      refreshFiles()
    },
    async sendToRelight(fileId) {
      await refreshFiles()
      routeFile('relight-source', fileId, 'card-relight', 'Loaded render into Photoreal 35mm Relight')
    },
    /** Settings changed: the pickers have already followed, the Colab strip may need fresh numbers. */
    settingsChanged() {
      refreshColab()
      loadSoundCatalog()
    },
    onTabOpen() {
      if (backendOnline) {
        refreshFiles()
        providers.refresh().then(refreshColab)
        refreshJobs()
        loadSoundCatalog()
        capabilities.refresh()
      }
    },
  }
}

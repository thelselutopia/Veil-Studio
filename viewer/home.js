/* Studio Home: where things stand, every project, and the quickest way into each workspace.
 * Everything drawn here comes from the server and is written with textContent.
 */
import { api, el, icon, plural, PROJECT_PACK, titleCase } from './ui_helpers.js'
import { dailyActions } from './plugins_api.js'

const list = value => Array.isArray(value) ? value.filter(item => item && typeof item === 'object') : []
const count = value => Number.isFinite(value) ? Math.max(0, value) : 0
const mediaKinds = ['image', 'video', 'audio']

const ago = new Intl.RelativeTimeFormat('en', { numeric: 'auto' })
function since(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return ''
  const minutes = Math.round((seconds * 1000 - Date.now()) / 60000)
  if (minutes > -1) return 'just now'
  if (minutes > -60) return ago.format(minutes, 'minute')
  if (minutes > -60 * 24) return ago.format(Math.round(minutes / 60), 'hour')
  if (minutes > -60 * 24 * 30) return ago.format(Math.round(minutes / 1440), 'day')
  return new Date(seconds * 1000).toLocaleDateString('en', { month: 'short', day: 'numeric', year: 'numeric' })
}

/** The same summary as GET /api/home, pieced together for a server that does not have it yet. */
async function piecedTogether() {
  const answers = await Promise.allSettled(['projects', 'packs', 'providers', 'files'].map(path => api(path)))
  if (answers.every(answer => answer.status === 'rejected')) throw answers[0].reason
  const [projects, packs, providers, files] = answers.map(answer => answer.value)
  const mounted = list(packs?.packs).filter(pack => pack.id !== PROJECT_PACK)
  const on = mounted.filter(pack => pack.enabled !== false)
  const usable = list(providers?.providers).filter(provider => provider.enabled !== false)
  const ready = usable.filter(provider => provider.ready === true)
  const titles = items => items.map(item => item.title || titleCase(item.id))
  return {
    active_project: list(projects?.projects).find(project => project.id === projects.active),
    projects: projects?.projects,
    packs: packs && { total: mounted.length, enabled: on.length, enabled_titles: titles(on) },
    providers: providers && { total: usable.length, ready: ready.length, ready_titles: titles(ready) },
    recent_dailies: list(files?.all).filter(file => file.group === 'workspace' && mediaKinds.includes(file.kind))
      .sort((a, b) => count(b.mtime) - count(a.mtime)),
  }
}

const launches = [
  { go: 'composer', symbol: 'grid', title: 'Scene Composer', about: 'Stage a 3D room and pose your cast' },
  { go: 'studio', symbol: 'cube', title: '3D Studio', about: 'Inspect props, cast and materials' },
  { go: 'pipeline', symbol: 'sliders', title: 'Pipeline Desk', about: 'Relight, animate, voice, score and title' },
  { go: 'packs', symbol: 'layers', title: 'Packs & Importer', about: 'Swap worlds or bring in your own files' },
]

export function initHome({ $, isOpen, projects, go, openPacks, openSettings, openDaily }) {
  let data = null, request = 0, busy = false, creating = false, renaming = null
  const line = $('home-project-status')

  function button(label, className, action) {
    const node = el('button', label, className)
    node.type = 'button'
    node.onclick = action
    return node
  }

  // ---- Status strip ----

  function pill(id, symbol, value, label, titles, action) {
    const node = el(action ? 'button' : 'div', null, 'home-pill')
    node.id = id
    if (action) {
      node.type = 'button'
      node.onclick = action
    }
    const words = el('span')
    words.append(el('strong', value), el('small', label))
    node.append(icon(symbol), words)
    if (titles?.length) node.title = titles.join(', ')
    return node
  }

  function renderStatus() {
    const { active_project: active, packs, providers, plugins } = data
    const ratio = (part, whole) => `${count(part)} of ${count(whole)}`
    $('home-status').replaceChildren(...[
      active && pill('home-active-project', 'folder', active.title || active.id, 'Active project'),
      packs && pill('home-packs', 'layers', ratio(packs.enabled, packs.total), 'Packs on', packs.enabled_titles, openPacks),
      providers && pill('home-providers', 'spark', ratio(providers.ready, providers.total), 'Providers ready', providers.ready_titles,
        () => openSettings('providers')),
      pill('home-bridges', 'plug', count(plugins?.enabled) ? ratio(plugins.enabled, plugins.discovered) : 'None', 'Bridges active', null,
        () => openSettings('plugins')),
    ].filter(Boolean))
  }

  // ---- Projects ----

  /** One change at a time. The page is drawn again from the server's answer, whatever happened. */
  async function act(text, action) {
    if (busy) return
    busy = true
    line.classList.remove('err')
    line.textContent = text
    for (const node of $('home-projects').querySelectorAll('button, input')) node.disabled = true
    try {
      line.textContent = await action() || ''
      creating = false
      renaming = null
    } catch (error) {
      line.textContent = error.message
      line.classList.add('err')
    }
    busy = false
    await refresh()
    if (data) renderProjects()
  }

  function nameForm(value, label, save, submit, cancel) {
    const form = el('form', null, 'home-name')
    const input = el('input')
    input.type = 'text'
    input.value = value
    input.maxLength = 80
    input.required = true
    input.autocomplete = 'off'
    input.placeholder = 'Project name'
    input.setAttribute('aria-label', label)
    input.onkeydown = event => { if (event.key === 'Escape') cancel() }
    const actions = el('div', null, 'home-name-actions')
    const yes = el('button', save, 'btn-primary')
    yes.type = 'submit'
    actions.append(yes, button('Cancel', 'btn-ghost', cancel))
    form.append(input, actions)
    form.onsubmit = event => {
      event.preventDefault()
      if (input.value.trim()) submit(input.value.trim())
    }
    return form
  }

  function projectCard(project) {
    const title = project.title || titleCase(project.id)
    const current = project.id === data.active_project?.id
    const card = el('article', null, 'home-project')
    card.dataset.project = project.id
    if (current) card.setAttribute('aria-current', 'true')

    if (renaming === project.id) {
      card.append(nameForm(title, 'New name for ' + title, 'Save', name => act('Renaming…', () => projects.rename(project, name)), () => {
        renaming = null
        renderProjects()
        focusOn(project.id, 'rename')
      }))
      return card
    }

    const head = el('div', null, 'home-project-head')
    const name = el('h3', title)
    name.title = title
    head.append(name)
    if (current) head.append(el('span', 'Active', 'cap-pill setup home-active'))
    const facts = el('p', [plural(count(project.scenes_count), 'scene'), plural(count(project.imports_count), 'import'),
      plural(count(project.outputs_count), 'output')].join(' · '), 'home-facts')
    const extra = el('div', null, 'home-project-extra')
    if (Array.isArray(project.enabled_packs)) {
      const badge = el('span', plural(project.enabled_packs.length, 'pack') + ' remembered', 'tier-badge')
      badge.title = 'These packs are switched on when you open this project'
      extra.append(badge)
    }
    const when = since(project.updated_at ?? project.created_at)
    if (when) extra.append(el('small', (project.updated_at ? 'Updated ' : 'Created ') + when))

    const actions = el('div', null, 'home-project-actions')
    const tool = (key, label, className, run) => {
      const node = button(label, className, run)
      node.dataset.action = key
      node.setAttribute('aria-label', label + ' ' + title)
      actions.append(node)
      return node
    }
    const open = tool('open', current ? 'Open now' : 'Open', current ? 'btn-ghost' : 'btn-secondary', () => act('Opening…', () => projects.open(project)))
    open.disabled = current
    tool('rename', 'Rename', 'home-link', () => {
      renaming = project.id
      creating = false
      renderProjects()
      $('home-projects').querySelector('.home-name input').select()
    })
    tool('duplicate', 'Duplicate', 'home-link', () => act('Copying…', () => projects.duplicate(project)))
    const remove = tool('delete', 'Delete', 'home-link home-delete', () => act('', () => projects.remove(project)))
    if (project.id === 'default') {
      remove.disabled = true
      remove.title = 'The default project cannot be deleted'
    }
    card.append(head, facts, extra, actions)
    return card
  }

  function focusOn(id, action) {
    const card = [...$('home-projects').children].find(node => node.dataset.project === id)
    card?.querySelector(`[data-action="${action}"]`)?.focus()
  }

  function newCard() {
    if (creating) {
      const card = el('article', null, 'home-project home-new open')
      card.append(nameForm('', 'New project name', 'Create Project', title => act('Creating…', () => projects.create(title)), () => {
        creating = false
        renderProjects()
        $('home-new-project').focus()
      }))
      return card
    }
    const card = button(null, 'home-project home-new', () => {
      creating = true
      renaming = null
      renderProjects()
      $('home-projects').querySelector('.home-name input').focus()
    })
    card.id = 'home-new-project'
    card.append(icon('plus'), el('strong', 'New Project'), el('span', 'A clean desk with its own scenes, imports and renders'))
    return card
  }

  function renderProjects() {
    const place = document.activeElement?.closest?.('#home-projects [data-project]')?.dataset.project
    const action = document.activeElement?.dataset?.action
    const known = list(data.projects).filter(project => typeof project.id === 'string')
    $('home-projects').closest('section').hidden = !known.length
    $('home-projects').replaceChildren(...known.map(projectCard), newCard())
    if (place && action) focusOn(place, action)
  }

  // ---- Quick launch ----

  $('home-launch').replaceChildren(...launches.map(({ go: where, symbol, title, about }) => {
    const node = button(null, 'home-tile', () => where === 'packs' ? openPacks() : go(where))
    node.dataset.launch = where
    const words = el('span')
    words.append(el('strong', title), el('span', about))
    node.append(icon(symbol), words)
    return node
  }))

  // ---- Recent dailies ----

  function dailyCard(file) {
    const title = titleCase(String(file.name || 'Untitled').replace(/\.[^.]+$/, ''))
    const card = el('article', null, 'home-daily')
    card.dataset.file = file.id
    const open = button(null, 'home-daily-open', () => openDaily(file))
    open.title = `Open ${title} on Pipeline Desk`
    const frame = el('span', null, 'home-daily-media')
    const blank = () => frame.replaceChildren(icon(file.kind === 'audio' ? 'play' : 'film'))
    if (file.kind === 'audio') blank()
    else {
      const image = new Image()
      image.alt = ''
      image.loading = 'lazy'
      image.decoding = 'async'
      image.onerror = blank
      const id = encodeURIComponent(file.id)
      image.src = file.kind === 'video' ? `../api/frame?id=${id}&t=0` : `../api/media?id=${id}`
      frame.append(image)
    }
    const words = el('span', null, 'home-daily-words')
    words.append(el('strong', title), el('small', [titleCase(file.kind), since(file.mtime)].filter(Boolean).join(' · ')))
    open.append(frame, words)
    card.append(open)
    const extra = dailyActions(file, 'daily-btn')
    if (extra.length) {
      const row = el('div', null, 'daily-actions')
      row.append(...extra)
      card.append(row)
    }
    return card
  }

  function renderDailies() {
    const files = list(data.recent_dailies).filter(file => typeof file.id === 'string' && mediaKinds.includes(file.kind)).slice(0, 8)
    $('home-all-dailies').hidden = !files.length
    if (files.length) return $('home-dailies').replaceChildren(...files.map(dailyCard))
    const empty = el('div', null, 'home-empty')
    const words = el('div')
    words.append(el('strong', 'No renders here yet'), el('p', 'Set up a room in Scene Composer and render a still. It will show up here.'))
    empty.append(icon('film'), words, button('Open Scene Composer', 'btn-secondary', () => go('composer')))
    $('home-dailies').replaceChildren(empty)
  }
  $('home-all-dailies').onclick = () => go('pipeline')

  // ---- Loading ----

  async function refresh() {
    if (!isOpen()) return
    const mine = ++request
    let fresh, problem
    try { fresh = await api('home').catch(error => error.status === 404 ? piecedTogether() : Promise.reject(error)) }
    catch (error) { problem = error }
    if (mine !== request) return
    const note = $('home-note')
    note.hidden = !problem
    note.textContent = problem ? 'The studio server is not answering, so projects and dailies cannot be shown. ' + problem.message : ''
    if (problem) {
      for (const id of ['home-projects', 'home-dailies']) $(id).closest('section').hidden = !data
      return
    }
    data = fresh
    data.active_project ??= list(data.projects).find(project => project.active)
    $('home-dailies').closest('section').hidden = false
    renderStatus()
    // A name that is being typed stays put.
    if (!busy && !(creating || renaming)) renderProjects()
    renderDailies()
  }

  return { refresh, redrawDailies: () => { if (data) renderDailies() } }
}

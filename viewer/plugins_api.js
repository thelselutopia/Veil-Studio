/* The browser half of the bridge system.
 * A bridge's ui.js calls window.VeilStudioPlugins to add a workspace tab, provider options or a button.
 * Only bridges the user has turned on are listed by the server. Each one loads on its own, so one that
 * fails is skipped and the studio keeps working.
 */
import { api, el, icon, post } from './ui_helpers.js'

const ID = /^[a-z0-9][a-z0-9_-]{0,47}$/
const TARGETS = ['topbar', 'dailies', 'composer']
const tabs = new Map(), providerUIs = new Map(), actions = new Map()
const listeners = new Set()
// Bridges load one at a time, so whatever is registered meanwhile belongs to this one.
let current
let toast = text => console.info(text)

const report = (what, error) => console.warn(`Bridge ${what} failed`, error)
const changed = () => { for (const listener of listeners) listener() }

// Cooperative helpers for trusted same-origin code. Never forward arbitrary request options.
function scopedStudio(scope) {
  function requirePermission(permission) {
    if (!scope || loaded.get(scope.id) !== scope || !scope.permissions.has(permission)) {
      throw new Error(`Bridge requires ${permission} permission`)
    }
  }
  function route(path) {
    if (typeof path === 'string') {
      const name = path.split('?')[0]
      const parts = name.split('/')
      // Reject encoded separators, dot segments and URL normalization before fetch.
      if (parts.every(part => /^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(part))) {
        if (parts[0] === 'jobs') {
          requirePermission('jobs')
          return path
        }
        if (parts[0] === 'plugins' && parts[1] === scope?.id && parts.length >= 3 && parts[2] !== 'static') {
          requirePermission('routes')
          return path
        }
      }
    }
    throw new Error('Bridge lacks permission for this route')
  }
  return Object.freeze({
    el, icon,
    message: text => toast(String(text ?? '')),
    files: async () => { requirePermission('files_read'); return api('files') },
    api: async path => api(route(path)),
    post: async (path, body) => post(route(path), body),
  })
}

function checked(kind, id, label, ...functions) {
  if (typeof id !== 'string' || !ID.test(id)) throw new Error(`A ${kind} needs an id of lowercase letters, digits, - or _`)
  if (label !== undefined && (typeof label !== 'string' || !label.trim())) throw new Error(`The ${kind} ${id} needs a label`)
  if (functions.some(fn => typeof fn !== 'function')) throw new Error(`The ${kind} ${id} is missing a function`)
}

function add(scope, store, kind, id, value) {
  const permission = store === tabs ? 'tab' : store === actions ? 'toolbar' : 'provider'
  if (!scope || scope !== current || !scope.permissions.has(permission)) {
    throw new Error(`Bridge registration requires ${permission} permission during loading`)
  }
  const owner = scope.id
  const taken = store.get(id)
  if (taken && taken.owner !== owner) throw new Error(`Another bridge already added the ${kind} ${id}`)
  store.set(id, { owner, value: Object.freeze(value) })
  changed()
}
const values = store => [...store.values()].map(entry => entry.value)

const createAPI = scope => Object.freeze({
  studio: scopedStudio(scope),
  registerTab({ id, label, mount } = {}) {
    checked('tab', id, label ?? '', mount)
    add(scope, tabs, 'tab', id, { id, label: label.trim().slice(0, 40), mount: panel => mount(panel, scope.api.studio) })
  },
  registerProviderUI(providerId, { renderOptions, collectParams } = {}) {
    if (typeof providerId !== 'string' || !providerId) throw new Error('Provider options need a provider id')
    if (typeof renderOptions !== 'function' || typeof collectParams !== 'function') {
      throw new Error(`The options for ${providerId} are missing a function`)
    }
    add(scope, providerUIs, 'provider options', providerId, {
      renderOptions: panel => renderOptions(panel, scope.api.studio), collectParams,
    })
  },
  registerToolbarAction({ id, label, target, match, onClick } = {}) {
    checked('toolbar action', id, label ?? '', onClick, ...match === undefined ? [] : [match])
    if (!TARGETS.includes(target)) throw new Error(`The toolbar action ${id} needs a target: ${TARGETS.join(', ')}`)
    const visible = item => !item || scope.permissions.has('files_read') ? item : { id: item.id, kind: item.kind }
    add(scope, actions, 'toolbar action', id, {
      id, label: label.trim().slice(0, 40), target,
      match: match && (item => match(visible(item))),
      onClick: item => onClick(visible(item), scope.api.studio),
    })
  },
  getTabs: () => values(tabs),
  getProviderUI: providerId => providerUIs.get(providerId)?.value ?? null,
  getToolbarActions: target => values(actions).filter(action => target === undefined || action.target === target),
})
const plugins = createAPI(null)
Object.defineProperty(window, 'VeilStudioPlugins', { get: () => current?.api ?? plugins, enumerable: true })

// ---- Loading ----

const root = new URL('../api/plugins/', document.baseURI)
const loaded = new Map()
let attempt = 0

/** Same studio, and inside the bridge's own folder. Anything else is refused. */
function frontendUrl(plugin) {
  const url = new URL(plugin.frontend_url, document.baseURI)
  const home = new URL(encodeURIComponent(plugin.id) + '/static/', root)
  if (url.origin !== home.origin || !url.pathname.startsWith(home.pathname)) throw new Error('Its page file is outside its own folder')
  // The browser remembers modules, so a bridge that is turned on again needs a fresh address.
  if (attempt > 1) url.searchParams.set('load', attempt)
  return url.href
}

function forget(id) {
  loaded.delete(id)
  for (const store of [tabs, providerUIs, actions]) {
    for (const [key, entry] of store) if (entry.owner === id) store.delete(key)
  }
}

async function sync() {
  let enabled
  try {
    const data = await api('plugins/enabled')
    enabled = (Array.isArray(data.plugins) ? data.plugins : [])
      .filter(plugin => typeof plugin?.id === 'string' && ID.test(plugin.id) && typeof plugin.frontend_url === 'string' && plugin.frontend_url)
  } catch (error) {
    // An older server or a static copy has no bridges. A dropped request changes nothing.
    if (error.status !== 404) report('list', error)
    return
  }
  attempt++
  for (const id of loaded.keys()) if (!enabled.some(plugin => plugin.id === id)) forget(id)
  for (const plugin of enabled) {
    const previous = loaded.get(plugin.id)
    if (previous && previous.signature === JSON.stringify(plugin)) continue
    if (previous) forget(plugin.id)
    current = { id: plugin.id, permissions: new Set(Array.isArray(plugin.permissions) ? plugin.permissions : []) }
    current.signature = JSON.stringify(plugin)
    loaded.set(plugin.id, current)
    current.api = createAPI(current)
    try {
      await import(frontendUrl(plugin))
    } catch (error) {
      forget(plugin.id)
      report(plugin.id, error)
    } finally { current = null }
  }
  changed()
}
let queue = Promise.resolve()
/** Bring the page in line with the bridges that are on now. */
export const refreshPlugins = () => queue = queue.then(sync).catch(error => report('loading', error))

// ---- Mounting ----

function actionButton(action, className, item) {
  const node = el('button', action.label, className)
  node.type = 'button'
  node.dataset.pluginAction = action.id
  node.onclick = async event => {
    event.stopPropagation()
    node.disabled = true
    try { await action.onClick(item) }
    catch (error) {
      report(action.id, error)
      toast(`${action.label} failed: ${error?.message || 'unknown error'}`)
    } finally { node.disabled = false }
  }
  return node
}

function matches(action, item) {
  try { return !action.match || !!action.match(item) }
  catch (error) {
    report(action.id, error)
    return false
  }
}

/** Buttons for one finished file, from every bridge that wants it. */
export const dailyActions = (item, className) => plugins.getToolbarActions('dailies')
  .filter(action => matches(action, item)).map(action => actionButton(action, className, item))

/** Draw the bridges' tabs and buttons, and keep them in line as bridges come and go. */
export function initPlugins({ $, message, onTabsChanged }) {
  toast = message
  const mounted = new Map()

  function drawTabs() {
    for (const [id, entry] of mounted) {
      if (tabs.get(id)?.value === entry.tab) continue
      entry.button.remove()
      entry.panel.remove()
      mounted.delete(id)
    }
    for (const tab of plugins.getTabs()) {
      if (mounted.has(tab.id)) continue
      const name = 'plugin-' + tab.id
      const button = el('button')
      button.type = 'button'
      button.id = 'tab-' + name
      button.dataset.tab = name
      button.setAttribute('role', 'tab')
      button.setAttribute('aria-controls', 'panel-' + name)
      button.setAttribute('aria-selected', 'false')
      button.append(icon('plug'), el('span', tab.label))
      const panel = el('section', null, 'plugin-panel')
      panel.id = 'panel-' + name
      panel.setAttribute('role', 'tabpanel')
      panel.setAttribute('aria-labelledby', button.id)
      panel.hidden = true
      document.querySelector('header nav').append(button)
      document.querySelector('main').append(panel)
      mounted.set(tab.id, { tab, button, panel, started: false })
    }
    onTabsChanged()
  }

  function drawActions() {
    for (const [target, holder, className] of [['topbar', $('plugin-topbar'), 'btn-ghost'], ['composer', $('plugin-composer'), 'btn-ghost']]) {
      const wanted = plugins.getToolbarActions(target).filter(action => matches(action, null))
      holder.replaceChildren(...wanted.map(action => actionButton(action, className, null)))
      holder.hidden = !wanted.length
    }
    decorateDailies()
  }

  // Pipeline Desk draws its own cards. The file behind a card is the one its picture or player points to.
  const grid = $('dailies-grid')
  let round = 0
  async function decorateDailies() {
    const mine = ++round
    for (const old of grid.querySelectorAll('[data-plugin-action]')) old.remove()
    const daily = plugins.getToolbarActions('dailies')
    if (!daily.length || !grid.childElementCount) return
    let files
    if (daily.some(action => loaded.get(actions.get(action.id).owner)?.permissions.has('files_read'))) {
      try { files = new Map(((await api('files')).all ?? []).map(file => [file.id, file])) }
      catch { return }
    }
    if (mine !== round) return
    for (const card of grid.children) {
      const id = dailyId(card)
      if (!id) continue
      const kind = card.querySelector('audio') ? 'audio' : card.querySelector('.daily-badge.videos') ? 'video' : 'image'
      const file = files ? files.get(id) : { id, kind }
      if (file) card.querySelector('.daily-actions')?.append(...dailyActions(file, 'daily-btn plugin-daily'))
    }
  }
  new MutationObserver(decorateDailies).observe(grid, { childList: true })

  const redraw = () => { drawTabs(); drawActions() }
  // Several registrations in a row are drawn once.
  let queued = false
  listeners.add(() => {
    if (queued) return
    queued = true
    queueMicrotask(() => { queued = false; redraw() })
  })
  redraw()
  refreshPlugins()

  return {
    refresh: refreshPlugins,
    /** A tab is only started when it is first opened. */
    async open(name) {
      const entry = mounted.get(name.replace(/^plugin-/, ''))
      if (!entry || entry.started) return
      entry.started = true
      try { await entry.tab.mount(entry.panel) }
      catch (error) {
        report(entry.tab.id, error)
        const note = el('div', null, 'empty')
        note.append(icon('plug'), el('strong', entry.tab.label + ' could not start'), el('p', error?.message || 'Unknown error'))
        entry.panel.replaceChildren(note)
      }
    },
  }
}

/** The file id behind a card on Pipeline Desk. */
export function dailyId(card) {
  const source = card.querySelector('.daily-media img, audio')?.getAttribute('src')
  return source ? new URL(source, document.baseURI).searchParams.get('id') : null
}

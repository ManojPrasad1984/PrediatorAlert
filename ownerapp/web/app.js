'use strict'
{
// ------------------------------------------------------------ small tools
const $ = (s, el = document) => el.querySelector(s)
const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }
class Html { constructor(s) { this.s = s } toString() { return this.s } }
const raw = s => new Html(s)
const flat = v => v == null || v === false ? '' : Array.isArray(v) ? v.map(flat).join('') : v instanceof Html ? v.s : String(v).replace(/[&<>"']/g, c => ESC[c])
/** Everything put into a page goes through here, so names and texts can never become markup. */
const h = (parts, ...vals) => raw(parts.reduce((out, p, i) => out + flat(vals[i - 1]) + p))

const ICONS = {
  home: '<path d="M4 11 12 4l8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/>',
  bell: '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 21h4"/>',
  cam: '<path d="m3 8 13-4 2 6-13 4zM9 13l-1 4H4M4 14v6M18 10l3-1"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.4-4 3-6 6.500-6s6.100 2 6.500 6M16 5a3.500 3.500 0 0 1 0 6.500M18 14.500c2 .8 3.200 2.700 3.500 5.500"/>',
  plan: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10.500h18M7 15h4"/>',
  gear: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  check: '<path d="m5 12.500 4.500 4.500L19 7.500"/>', x: '<path d="M6 6l12 12M18 6 6 18"/>',
  biz: '<path d="M4 20V10M10 20V4M16 20v-8M21 20H3"/>',
  lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3M12 15v2"/>',
  phone: '<rect x="7" y="3" width="10" height="18" rx="2.500"/><path d="M11 18h2"/>', msg: '<path d="M4 5h16v11H10l-5 4v-4H4z"/>',
}
const icon = n => raw(`<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n]}</svg>`)

const cap = s => { s = s.replaceAll('_', ' '); return s.charAt(0).toUpperCase() + s.slice(1) }
/** What was seen, in words. For a zone the site phone says it. */
const title = a => `${a.test ? 'Test: ' : ''}${a.zone && a.text ? a.text : cap(a.species)}`
const titleAt = a => a.zone && a.text ? title(a) : `${title(a)} at ${a.camera}`, where = a => a.zone ? `${a.site_name}, ${a.camera}` : a.site_name
const n1 = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`
const rupees = n => '₹' + n.toLocaleString('en-IN')
const clock = (t, tz) => new Date(t * 1000).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', timeZone: tz })
const dayOf = (t, tz) => {
  const f = x => new Date(x * 1000).toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long', timeZone: tz })
  const d = f(t), now = Date.now() / 1000
  return d === f(now) ? 'Today' : d === f(now - 86400) ? 'Yesterday' : d
}
const ago = t => {
  const m = Math.max(0, Math.round((S.now - t) / 60))
  return m < 1 ? 'just now' : m < 60 ? `${m} min ago` : m < 1440 ? n1(Math.round(m / 60), 'hour') + ' ago' : n1(Math.round(m / 1440), 'day') + ' ago'
}
const hhmm = m => `${String(m / 60 | 0).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`
const mins = s => { const [a, b] = s.split(':'); return a * 60 + +b }
const said = m => new Date(2020, 0, 1, 0, m).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' })
const store = { get(k) { try { return localStorage.getItem(k) } catch { return null } }, set(k, v) { try { localStorage.setItem(k, v) } catch {} } }

let toastTimer
const toast = text => { const t = $('#toast'); t.textContent = text; t.classList.add('on'); clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('on'), 4200) }

// ------------------------------------------------------------ the server
const server = {
  async call(method, path, body, ticket) {
    let r
    try {
      r = await fetch('/api' + path, { method, headers: { 'X-WatchDog': '1', ...(body ? { 'Content-Type': 'application/json' } : {}), ...(ticket ? { 'X-Ticket': ticket } : {}) }, body: body && JSON.stringify(body) })
    } catch { throw Object.assign(new Error('No connection. Check the internet and try again.'), { status: 0 }) }
    const data = await r.json().catch(() => ({}))
    if (!r.ok) throw Object.assign(new Error(data.detail || 'That did not work. Please try again.'), { ...data, status: r.status })
    return data
  },
  photo: (alert, n) => `/api/alerts/${alert.id}/photo/${n}`,
  still: (site, cam) => `/api/sites/${site.id}/cameras/${cam.id}/photo?v=${Math.round(cam.photo_at)}`,
}
const api = { ...(window.DEMO || server) }, plain = api.call
/** When the server wants the codes from email and mobile, this asks for them and then repeats the same request. */
api.call = async (method, path, body, ticket) => {
  try { return await plain(method, path, body, ticket) } catch (e) {
    if (e.need !== 'verify') throw e
    await prove(e)
    return api.call(method, path, body, e.ticket)
  }
}
const get = p => api.call('GET', p), post = (p, b) => api.call('POST', p, b)

let phoneId = '', nearAt = 0
let boss = location.pathname === '/admin' || !!window.DEMO_STAFF && location.hash.startsWith('#admin') // the admin's own page: same tools, other account, no sites
let C, S, siteId = store.get('site'), filter = 'all', older = [], noMore = false, seenAlarms = new Set(), installer = null, pushOn = false
const site = () => S.sites.find(s => s.id === siteId) || S.sites[0]
const plan = () => S.plan
const route = () => location.hash.slice(1) || 'home'
const NAMES = { telegram: 'Telegram', call: 'Phone call', whatsapp: 'WhatsApp', sms: 'SMS', email: 'Email' }
const allAlerts = () => { const have = new Set(S.alerts.map(a => a.id)); return [...S.alerts, ...older.filter(a => !have.has(a.id))] }

async function refresh() {
  const next = await get(boss ? '/admin/state' : '/state'), was = S && JSON.stringify({ ...S, now: 0 })
  S = next
  if (boss) return was === JSON.stringify({ ...S, now: 0 }) || draw()
  if (!site()) siteId = null
  if (was !== JSON.stringify({ ...S, now: 0 })) draw()
  ring()
}

// ------------------------------------------------------------ pages
const NAV0 = [['home', 'Home', 'home'], ['alerts', 'Alerts', 'bell'], ['cameras', 'Cameras', 'cam'], ['people', 'People', 'people'], ['plan', 'Plan', 'plan', 1], ['settings', 'Settings', 'gear']]
const nav = () => boss ? business.nav : NAV0
let business = null
/** The admin's page is a file of its own, so that customers never load it. */
async function loadBusiness() {
  if (business) return
  if (!window.Business) await new Promise((ok, no) => { const s = document.createElement('script'); s.src = '/business.js'; s.onload = ok; s.onerror = () => no(new Error('This page could not be loaded. Try again.')); document.head.append(s) })
  business = window.Business({ h, raw, $, get, post, call: (...a) => api.call(...a), ask, sheet, closeSheet, field, val, toast, n1, rupees, ago, clock, dayOf, ACTIONS, forms, route, scan, refresh, start, face, saveCode, scene: () => SCENE, fail: e => fail(e), leave: () => { S = null }, icon: () => api.icon || '/icon.svg', C: () => C, S: () => S, draw: () => S && draw(), plans: () => C.plans, config: async () => { C = await get('/config') } })
}

const face = (name, big) => h`<span class="face ${big ? 'big' : ''}" aria-hidden="true">${name.trim().split(/[\s._-]+/).slice(0, 2).map(x => x[0]).join('').toUpperCase()}</span>`
/** On every page: whose account this is, and the way to everything about it. */
const top = page => h`<header class="top"><a class="logo" href="#${nav()[0][0]}"><img src="${api.icon || '/icon.svg'}" alt="">${C.product}</a>${boss ? h`<span class="badge">Admin</span>` : ''}
  <a class="me" href="#profile" data-key="me" ${page === 'profile' ? raw('aria-current="page"') : ''}>${face(S.account.name)}<span><b>${S.account.name}</b><small>Profile and security</small></span></a></header>`

function draw() {
  if (boss) return frame(nav().some(n => n[0] === route()) || route() === 'profile' ? route() : 'overview', business.page)
  const page = route() === 'phone' && site()?.devices.length ? 'phone' : route().startsWith('alert-') ? 'alerts' : nav().some(n => n[0] === route()) || ['profile', 'help'].includes(route()) ? route() : 'home'
  frame(page, () => PAGES[page]())
}
/** Redraws everything around and in a page, and keeps the focus and the scrolling. */
function frame(page, body) {
  const waiting = boss ? 0 : S.alerts.filter(a => a.status === 'open' && a.type === 'detection').length
  document.title = `${waiting ? `(${waiting}) ` : ''}${nav().find(n => n[0] === page)?.[1] || ({ profile: 'Profile', help: 'Help' }[page] || 'Site phone')} · ${C.product}${boss ? ' admin' : ''}`
  const focus = document.activeElement?.dataset?.key, scroll = $('.wide-scroll')?.scrollLeft
  $('#app').innerHTML = h`<div class="shell"><main id="main">${top(page)}${!boss && page !== 'home' ? nextStep() : ''}${body()}</main>
    <nav aria-label="Main"><div class="brand logo"><img src="${api.icon || '/icon.svg'}" alt="">${C.product}</div>
    ${nav().map(([id, name, ic, wide]) => h`<a href="#${id}" class="${wide ? 'wideonly' : !boss && id === 'settings' && (page === 'plan' || page === 'phone') ? 'near' : ''}" ${id === page ? raw('aria-current="page"') : ''}>${icon(ic)}${name}${id === 'alerts' && waiting ? h`<span class="count" aria-label="${waiting} waiting">${waiting}</span>` : ''}</a>`)}
    </nav></div>`
  if (focus) $(`[data-key="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true })
  if (scroll && $('.wide-scroll')) $('.wide-scroll').scrollLeft = scroll
}

const siteChips = () => S.sites.length > 1 && h`<div class="sites wide-scroll" role="group" aria-label="Site">${S.sites.map(s => h`<button class="chip" data-do="site" data-id="${s.id}" data-key="site-${s.id}" aria-pressed="${s.id === site().id}">${s.name}</button>`)}</div>`

const STATE = { new: ['idle', 'Waiting for the site phone'], connecting: ['idle', 'Connecting'], refused: ['bad', 'Recorder refuses the login'], no_camera: ['bad', 'No camera on this channel'], needs_tap: ['bad', 'Needs one tap on the site phone'] }
/** What a camera is doing, in the person's words. */
function camState(c) {
  if (c.lost) return ['bad', 'No phone watches it']
  const d = S.sites.flatMap(s => s.devices).find(d => c.id.startsWith(d.id + '-'))
  if (d?.api === 2 && !d.watching) return ['idle', 'The watch is stopped']
  if (d?.load_test) return ['idle', 'Camera test is running']
  if (!c.active) return ['idle', c.over_plan ? 'Off, over your plan' : 'Off']
  if (!c.on) return ['idle', 'Off on the site phone']
  if (!c.phone_online) return ['bad', 'Site phone is silent']
  if (STATE[c.state]) return STATE[c.state]
  if (!c.online) return ['bad', 'No picture from camera']
  if (c.behind) return ['', 'Watching, but slowly']
  return ['', c.start !== c.end ? `Alerts ${said(c.start)} to ${said(c.end)}` : 'Watching']
}
const shot = (s, c, btn = true) => {
  const [dot, text] = camState(c), inner = h`${c.photo_at ? h`<img src="${api.still(s, c)}" alt="Latest still from ${c.label}" loading="lazy">` : h`<span class="none">${icon('cam')}${c.active ? 'No still photo yet' : ''}</span>`}
    <span class="tag"><i class="dot ${dot}"></i>${c.label}<small>${text}</small></span>`
  return btn ? h`<button class="shot ${c.active && c.on ? '' : 'off'}" data-do="camera" data-id="${c.id}" data-key="shot-${c.id}">${inner}</button>` : h`<div class="shot ${c.active && c.on ? '' : 'off'}">${inner}</div>`
}

/** The first-time guide: what is done, what comes next, and why. */
const ways = () => Object.keys(NAMES).filter(k => C.live[k])
/** A person without any way that reaches them now. */
const unheard = c => !c.channels.some(k => C.live[k] && !c.unsure?.includes(k) && (k !== 'telegram' || c.telegram))
function guide(s) {
  const shut = s?.contacts.find(unheard), heard = s?.contacts.some(c => !unheard(c))
  const two = s?.devices.some(d => d.api === 2), zoned = s?.cameras.filter(c => c.recorder != null && !c.lost) || []
  return [
    ['Name your site', s, 'add-site', 'Name it', 'Your house, shop, resort or truck yard.'],
    ['Link the site phone', s?.devices.length, 'link', 'Link the phone', `A spare Android phone that stays at the site on a charger, on the same Wi-Fi as the cameras, with the ${C.product} site app on it.`],
    ['Add your cameras', s?.cameras.length, two ? 'open-phone' : 'how-camera', 'Add cameras', two ? 'Pick your recorder, type its password once, and tick the cameras.' : 'Do this in the site app. They then appear here by themselves.'],
    ['Mark the places to guard', s?.no_zones || zoned.some(c => c.zones?.length) || s?.cameras.length && !zoned.length, 'pick-zone', 'Mark a place', 'Draw around a gate, a diesel tank or parked trucks. You are then only alerted for people there.', 'no-zones'],
    !ways().length ? ['Let this mobile ring', S.push_devices, 'push-on', 'Switch on alarms', 'Do this on your own mobile. It then rings for every alert, also when the app is closed.']
      : ['Choose who is alerted', heard, shut ? 'finish-person' : 'person', shut ? 'Connect' : 'Add a person', shut ? `${shut.name} is not reachable yet. One more step connects them.` : 'Yourself first, then a guard or a manager.'],
    ['Send a test alert', s?.tested || S.alerts.some(a => a.test && a.site === s?.id), 'test', 'Send the test', 'See and hear what you and your people will get.'],
  ].map(([title, done, act, btn, why, skip]) => ({ title, done: !!done, act, btn, why, skip }))
}
function setup(s) {
  const steps = guide(s), next = steps.findIndex(x => !x.done)
  if (next < 0) return ''
  return h`<h2 style="margin-top:26px">Set up in ${steps.length} steps</h2><p class="soft">${steps.filter(x => x.done).length} done. Next: ${steps[next].title.toLowerCase()}.</p>
    <ol class="steps">${steps.map((x, i) => h`<li class="${x.done ? 'done' : i === next ? 'next' : ''}" ${i === next ? raw('aria-current="step"') : ''}><span class="tick">${x.done ? icon('check') : i + 1}</span><div><h3>${x.title}</h3>${i === next ? h`<p class="small soft">${x.why}</p>` : ''}</div>${i === next ? h`<div class="row"><button class="btn small" data-do="${x.act}" data-key="step-${i}">${x.btn}</button>${x.skip ? h`<button class="btn small quiet" data-do="${x.skip}" data-key="skip-${i}">Skip</button>` : ''}</div>` : ''}</li>`)}</ol>`
}
/** On every other page, until the setup is done. */
function nextStep() {
  const steps = guide(site()), i = steps.findIndex(x => !x.done), x = steps[i]
  return i < 0 ? '' : h`<div class="nextstep"><p><b>Step ${i + 1} of ${steps.length}: ${x.title}</b><span class="small">${x.why}</span></p><button class="btn small" data-do="${x.act}" data-key="next">${x.btn}</button><a class="small" href="#home">All steps</a></div>`
}
const keyText = k => h`<p class="small">On this same mobile? Copy this key into the authenticator app instead:</p><p class="small" style="user-select:all;overflow-wrap:anywhere"><b>${k.match(/.{1,4}/g).join(' ')}</b></p>`
/** Every picture to scan says in the same place which app is meant: two of them look alike. */
const scan = (kind, app, where, qr, alt, beside) => h`<div class="scan ${kind}"><p>${icon(kind === 'lock' ? 'lock' : 'phone')}<span>Scan with <b>${app}</b><small>${where}</small></span></p><div class="row"><img class="qr" src="${qr}" alt="${alt}"><div>${beside}</div></div></div>`
const saveCode = (code, why) => sheet('Save this recovery code', h`<p>${why} Write it down or take a screenshot.</p><p class="recovery">${code}</p><p class="small soft">We show it only now.</p><button class="btn wide" data-do="close">I have saved it</button>`)

const PAGES = {
  home() {
    const s = site()
    if (!s) return h`<div class="band dark" style="min-height:100%"><h1>Welcome, ${S.account.name.split(' ')[0]}</h1><p class="soft" style="margin-top:10px">About ten minutes. You can stop and carry on later, this list remembers where you were.</p>${setup()}</div>`
    const open = S.alerts.filter(a => a.status === 'open' && a.type === 'detection')
    const silent = s.devices.filter(d => !d.online), on = s.cameras.filter(c => camState(c)[0] === ''), bad = s.cameras.filter(c => camState(c)[0] === 'bad')
    const stopped = s.devices.length && s.devices.every(d => d.api === 2 && !d.watching), trouble = s.devices.flatMap(d => d.online ? (d.problems || []).map(p => ({ ...p, d })) : [])
    const head = stopped ? 'The watch is stopped' : !s.devices.length ? s.cameras.length ? 'Nobody is watching' : 'Nobody is watching yet' : silent.length ? 'The site phone is silent' : !s.cameras.length ? 'Phone linked, no cameras yet'
      : !on.length ? 'No camera is watching' : `${n1(on.length, 'camera')} ${on.length === 1 ? 'is' : 'are'} watching`
    const under = stopped ? 'You stopped it. Nobody is told what happens there. Start it again under Site phone.' : silent.length ? `No word from ${silent[0].name} since ${ago(silent[0].last_seen)}. Check its charger and the site's internet. Alerts can't reach you until it is back.`
      : bad.some(c => c.lost) ? `${bad.filter(c => c.lost).map(c => c.label).join(', ')}: no phone watches ${bad.filter(c => c.lost).length === 1 ? 'it' : 'them'} now. Add the camera in the site app. Its settings are kept.`
      : bad.length ? `${bad.map(c => c.label).join(', ')}: no picture. Check the camera's power and cable.` : s.paused_until ? '' : open.length ? '' : s.devices.length ? `All quiet at ${s.name}.` : `Set up ${s.name} below.`
    const recent = S.alerts.filter(a => a.site === s.id).slice(0, 5)
    const last = s.devices.map(d => d.last_seen).sort((a, b) => b - a)[0]
    return h`${window.DEMO ? h`<p style="background:var(--mint);color:var(--night);padding:9px 18px;font-size:16px"><b>Demo.</b> Names, sightings and photos are samples. Photos: にほ (CC BY 2.0), LILA camera traps.${window.DEMO_STAFF ? h` <button class="link" style="padding:0;min-height:0" data-do="demo-admin">See your admin page</button>` : ''}</p>` : ''}${open.map(a => h`<div class="band open"><div class="pic">${a.photos ? h`<img src="${api.photo(a, 0)}" alt="${title(a)} on ${a.camera}">` : ''}<div>
        <h1>${titleAt(a)}</h1><p style="margin-top:10px">${where(a)}, ${clock(a.ts, a.timezone)}, ${ago(a.ts)}.${a.repeats ? ` Seen ${n1(a.repeats, 'more time')} since.` : ''}</p>
        <div class="row"><button class="btn" data-do="answer" data-id="${a.id}" data-as="confirmed" data-key="yes-${a.id}">I will handle this</button><button class="btn quiet" data-do="answer" data-id="${a.id}" data-as="false" data-key="no-${a.id}">False alarm</button></div>
        <p style="margin-top:12px"><a href="#${a.id}">Who was told</a></p></div></div></div>`)}
      <div class="band dark">${siteChips()}<div class="hero"><div><h1>${head}</h1>${under ? h`<p class="soft" style="margin-top:10px;max-width:56ch">${under}</p>` : ''}
        ${s.paused_until ? h`<p class="note" style="margin-top:14px">Alerts are paused until ${clock(s.paused_until, s.timezone)}. Sightings are saved, but nobody is told. <button class="link" data-do="pause" data-min="0">End the pause</button></p>` : ''}</div>
        <div class="row actions">${s.devices.length ? h`${s.paused_until ? '' : h`<button class="btn quiet" data-do="pause-sheet" data-key="pause">Pause alerts</button>`}<button class="btn quiet" data-do="test" data-key="test">Send test alert</button>` : ''}</div></div>
        ${s.devices.length ? h`<p class="facts" style="margin-top:18px"><span>Last report <b>${ago(last)}</b></span><span><a href="#phone">Site phone</a></span>${s.devices.map(d => d.battery != null && h`<span>${d.name} <b>${d.battery}%${d.charging === false ? ', not charging' : d.charging ? ', charging' : ''}</b></span>`)}<span>Alarm on <b>${S.push_devices ? n1(S.push_devices, 'phone') : 'no phone yet'}</b></span></p>` : ''}
        ${trouble.map(p => h`<p class="note ${p.level === 'bad' ? 'fire' : ''}" style="margin-top:14px"><b>${p.level === 'bad' ? 'Needs help' : 'Early warning'}, ${p.d.name}:</b> ${p.text} <a href="#phone">See the phone</a></p>`)}
        ${setup(s)}
        ${s.cameras.length ? h`<div class="wall" style="--n:${s.cameras.length < 5 ? s.cameras.length : [5, 6, 9].includes(s.cameras.length) ? 3 : 4}">${s.cameras.map(c => shot(s, c))}</div>` : ''}</div>
      <div class="band">${!S.push_devices && s.devices.length ? h`<div class="note row" style="margin-bottom:28px"><div style="flex:1 1 240px"><h3>Let this phone ring</h3><p class="small">The app alarm is free and comes first.</p></div><button class="btn small" data-do="push-on" data-key="push">Switch on alarms</button></div>` : ''}
        ${S.account.phone_ok || !C.codes.phone ? '' : h`<div class="note row" style="margin-bottom:28px"><div style="flex:1 1 240px"><h3>Confirm your mobile</h3><p class="small">Then nobody can change your site without a code from it.</p></div><button class="btn small" data-do="change-phone" data-key="confirm-phone">Confirm</button></div>`}
        <div class="title"><div><h2>Latest at ${s.name}</h2></div><a class="btn small quiet" href="#alerts">All alerts</a></div>
        ${recent.length ? h`<ul class="list">${recent.map(row)}</ul>` : h`<div class="empty"><h3>Nothing seen yet</h3><p class="soft">Sightings show up here with a photo, the time and who was told.</p></div>`}</div>`
  },

  alerts() {
    const kinds = { all: ['All', () => 1], open: ['Waiting', a => a.status === 'open' || a.status === 'unanswered'], confirmed: ['Real', a => a.status === 'confirmed'], false: ['False alarms', a => a.status === 'false'], health: ['Messages', a => a.type === 'health'] }
    const rows = allAlerts().filter(kinds[filter][1]), days = Object.groupBy ? Object.groupBy(rows, a => dayOf(a.ts, a.timezone)) : rows.reduce((o, a) => ((o[dayOf(a.ts, a.timezone)] ??= []).push(a), o), {})
    return h`<div class="band"><div class="title"><div><h1>Alerts</h1><p class="soft" style="margin-top:6px">Kept for ${C.retention} days. Your answers show us which alerts were wrong.</p></div></div>
      <div class="filters wide-scroll" role="group" aria-label="Show">${Object.entries(kinds).map(([k, [name]]) => h`<button class="chip" data-do="filter" data-id="${k}" data-key="f-${k}" aria-pressed="${filter === k}">${name}</button>`)}</div>
      ${Object.entries(days).map(([d, list]) => h`<h2 class="day">${d}</h2><ul class="list">${list.map(row)}</ul>`)}
      ${rows.length ? '' : h`<div class="empty" style="margin-top:20px"><h3>${filter === 'all' ? 'No alerts yet' : 'Nothing here'}</h3><p class="soft">${filter === 'all' ? 'When a camera sees a person or an animal, it appears here.' : 'Choose another filter above.'}</p></div>`}
      ${S.alerts.length >= 40 && !noMore ? h`<p style="margin-top:20px"><button class="btn quiet" data-do="more">Show older alerts</button></p>` : ''}</div>`
  },

  cameras() {
    const s = site(), p = plan(), used = S.usage.cameras
    if (!s) return needSite('Cameras')
    return h`<div class="band">${siteChips()}<div class="title"><div><h1>Cameras</h1><p class="soft" style="margin-top:6px">Switch a camera off to stop its alerts at once. ${used} of ${p.cameras} active cameras used in ${p.name}.</p></div><button class="btn quiet" data-do="${s.devices.length ? 'how-camera' : 'link'}" data-key="addcam">${s.devices.length ? 'Add a camera' : 'Link the site phone'}</button></div>
      ${s.cameras.length ? h`<div class="cams">${s.cameras.map(c => {
        const kinds = c.animals && c.people ? 'People and animals' : c.animals ? 'Animals only' : 'People only'
        return h`<article class="cam">${shot(s, c)}<div class="head"><h3>${c.label}</h3><input type="checkbox" class="switch" role="switch" ${c.active ? raw('checked') : ''} data-change="active" data-id="${c.id}" data-key="sw-${c.id}" aria-label="Alerts from ${c.label}"></div>
          <p class="small soft">${c.active ? `${kinds}, ${c.start === c.end ? 'all day' : `${said(c.start)} to ${said(c.end)}`}` : 'No alerts from this camera'}${c.active && c.zones?.length ? `. ${n1(c.zones.length, 'zone')}: ${c.zones.map(z => z.name).join(', ')}` : ''}${c.muted ? `. ${n1(c.muted, 'sighting')} held back` : ''}</p>
          <button class="link" data-do="camera" data-id="${c.id}" data-key="set-${c.id}">Change what it alerts for</button>${c.recorder == null || c.lost ? '' : h`<button class="link" style="margin-left:20px" data-do="zones" data-id="${c.id}" data-key="zone-${c.id}">${c.zones?.length ? 'Zones' : 'Draw a zone'}</button>`}</article>`
      })}</div>` : h`<div class="empty"><h3>No cameras yet</h3><p class="soft">${s.devices.length ? 'Add your recorder or cameras in the site app on the phone that stays at the site. They appear here by themselves.' : 'First link the phone that stays at the site. It finds the cameras on the site’s Wi-Fi.'}</p>${s.devices.length ? '' : h`<button class="btn" data-do="link">Link the site phone</button>`}</div>`}</div>`
  },

  people() {
    const s = site()
    if (!s) return needSite('People')
    const steps = [...new Set(s.contacts.map(c => c.step))], test = Object.entries(C.live).filter(([k, on]) => !on && s.contacts.some(c => c.channels.includes(k))).map(([k]) => NAMES[k])
    return h`<div class="band">${siteChips()}<div class="title"><div><h1>Who is alerted</h1><p class="soft" style="margin-top:6px">For ${s.name}. The first person to answer stops all further calls.</p></div><button class="btn" data-do="person" data-key="addperson">Add a person</button></div>
      ${test.length ? h`<p class="note fire" style="margin-bottom:26px"><b>Not available now:</b> ${test.join(', ')}. ${test.length === 1 ? 'It reaches' : 'These reach'} nobody yet. ${ways().length ? `Give these people ${ways().map(k => NAMES[k]).join(' or ')} instead.` : 'The app alarm works.'}</p>` : ''}
      <ol class="chain"><li><h3>App alarm</h3><p class="small soft">Free. Rings every phone where you switched it on, at once.</p><div class="person"><div>${S.push_devices ? `On for ${n1(S.push_devices, 'phone')}` : 'Not switched on yet'}</div><button class="btn small quiet" data-do="${pushOn ? 'push-off' : 'push-on'}" data-key="push">${pushOn ? 'Switch off here' : 'Switch on here'}</button></div></li>
      ${steps.map((n, i) => h`<li><h3>${i ? `If nobody answers in ${C.confirm} seconds` : 'First calls and messages'}</h3>${i ? '' : h`<p class="small soft">For a zone that you drew, and for a tiger, leopard, bear or elephant, at once. For anything else ${C.app_first} seconds after the app alarm.</p>`}
        ${s.contacts.filter(c => c.step === n).map(c => h`<div class="person"><div><b>${c.name}</b><br><span class="small soft">${[c.phone, c.email, c.telegram && `Telegram: ${c.telegram_name}`].filter(Boolean).join(', ')}</span></div><span class="small">${c.channels.map(x => NAMES[x]).join(', ')}</span>${C.telegram && !c.telegram && c.channels.includes('telegram') ? h`<button class="btn small" data-do="telegram" data-id="${c.id}" data-key="t-${c.id}">Connect Telegram</button>` : ''}${c.unsure?.length ? h`<button class="btn small" data-do="agree" data-id="${c.id}" data-key="a-${c.id}">Confirm</button>` : ''}<button class="btn small quiet" data-do="person" data-id="${c.id}" data-key="p-${c.id}" aria-label="Edit ${c.name}">Edit</button></div>`)}</li>`)}
      ${steps.length ? h`<li><h3>Then once more from the top</h3><p class="small soft">After two rounds the alert is marked as not answered.</p></li>` : h`<li><h3>Nobody else yet</h3><p class="small soft">Add yourself first, then a guard or a manager.</p></li>`}</ol></div>`
  },

  plan() {
    const p = plan(), bar = (n, max) => h`<div class="bar"><i class="${n >= max ? 'full' : ''}" style="width:${Math.min(100, n / max * 100)}%"></i></div>`
    return h`<div class="band"><div class="title"><div><h1>${S.account.trial ? `You are trying ${p.name}` : `You are on ${p.name}`}</h1><p class="soft" style="margin-top:6px">Every plan has the free app alarm, camera switches and a warning when the site phone goes silent.</p></div></div>
      <div class="use"><div><b>${S.usage.cameras} of ${p.cameras}</b> active cameras${bar(S.usage.cameras, p.cameras)}</div><div><b>${S.usage.alerts} of ${p.alerts}</b> full alerts this month${bar(S.usage.alerts, p.alerts)}</div></div>
      ${C.payments === 'test' ? h`<p class="note" style="margin-bottom:22px"><b>Free for now.</b> Payment has not started, so nothing is charged. You can change plans freely. Prices may still change and are before GST.</p>` : h`<p class="note ${['due', 'over'].includes(S.billing.state) ? 'fire' : ''}" style="margin-bottom:22px">${bill()}</p>`}
      <div class="plans">${C.plans.map(x => { const mine = x.id === S.account.plan && !S.account.trial; return h`<section class="plan ${mine ? 'mine' : ''}" style="margin:0"><h2>${x.name}</h2><p class="price">${rupees(x.price)}<small> a month${x.gst ? `, ${rupees(x.total)} with GST` : ''}</small></p>
        <ul><li>${n1(x.cameras, 'active camera')}</li><li>${n1(x.alerts, 'full alert')} a month</li><li class="soft">${x.for}</li></ul>${mine ? h`<p><b>Your plan</b></p>${C.payments === 'test' ? '' : h`<button class="btn wide quiet" data-do="plan-sheet" data-id="${x.id}" data-key="plan-${x.id}">Pay the next month</button>`}` : h`<button class="btn wide" data-do="plan-sheet" data-id="${x.id}" data-key="plan-${x.id}">Choose ${x.name}</button>`}</section>` })}</div>
      <p class="small soft" style="margin-top:18px;max-width:64ch">A full alert is one call, one WhatsApp and one SMS to one person. We never hold back an alert because the month's number is used up.${C.business?.gstin ? ` ${C.business.name}, GST ${C.business.gstin}.` : ''}</p>
      ${S.payments?.length ? h`<section><h2>Payments</h2><ul class="told" style="margin-top:10px">${S.payments.map(p => h`<li><span>${p.plan}</span><span class="small soft">${rupees(p.total)}, ${dayOf(p.ts)}</span></li>`)}</ul></section>` : ''}</div>`
  },

  phone() {
    const s = site(), d = s.devices.find(x => x.id === phoneId) || s.devices[0], two = d.api === 2
    phoneId = d.id
    const b = (act, text, id = '', more = '') => h`<button class="btn small quiet" data-do="${act}" data-id="${id}" data-key="${act}${id}${more}">${text}</button>`
    const line = (title, text, ...btns) => h`<div><div><h3>${title}</h3>${text ? h`<p class="small soft">${text}</p>` : ''}</div><div class="row">${btns}</div></div>`
    const fact = (name, value, bad) => value == null || value === '' ? '' : h`<div class="fact ${bad ? 'bad' : ''}"><small>${name}</small><b>${value}</b></div>`
    const has = k => (d.problems || []).some(p => p.key.startsWith(k)), mine = s.cameras.filter(c => c.id.startsWith(d.id + '-')), on = mine.filter(c => camState(c)[0] === '').length
    const facts = h`<div class="factgrid">${fact('Last contact', ago(d.last_seen), !d.online)}${fact('Charger', d.charging == null ? null : d.charging ? 'Connected' : 'Not connected', d.charging === false)}${fact('Battery', d.battery == null ? null : d.battery + '%', has('battery'))}${fact('Temperature', d.temp_c ? Math.round(d.temp_c) + ' °C' : null, has('heat'))}
      ${fact('Internet', { wifi: 'Wi-Fi', mobile: 'Mobile data', other: 'Cable' }[d.network], has('network'))}${fact('Wi-Fi signal', d.wifi_dbm == null ? null : d.wifi_dbm > -60 ? 'Strong' : d.wifi_dbm > -70 ? 'Good' : d.wifi_dbm > -78 ? 'Weak' : 'Very weak', has('wifi'))}${fact('Free storage', d.free_mb == null ? null : d.free_mb > 1000 ? (d.free_mb / 1000).toFixed(1) + ' GB' : d.free_mb + ' MB', has('storage'))}
      ${fact('Running for', d.since_start == null ? null : d.since_start < 3600 ? `${Math.round(d.since_start / 60)} min` : d.since_start < 172800 ? n1(Math.round(d.since_start / 3600), 'hour') : n1(Math.round(d.since_start / 86400), 'day'))}${fact('Cameras', two ? `${on} of ${mine.length} watching` : null)}${fact('App version', d.version)}${fact('Phone', d.phone?.model)}${fact('Locked for the watchman', d.locked == null ? null : d.locked ? 'Yes' : 'No')}</div>`
    const head = h`${siteChips()}${s.devices.length > 1 ? h`<div class="filters wide-scroll" role="group" aria-label="Site phone">${s.devices.map(x => h`<button class="chip" data-do="pick-phone" data-id="${x.id}" data-key="ph-${x.id}" aria-pressed="${x.id === d.id}">${x.name}</button>`)}</div>` : ''}
      <div class="title"><div><h1>${d.name}</h1><p class="soft" style="margin-top:6px">${!d.online ? `Silent since ${ago(d.last_seen)}. Check its charger and the site's internet.` : two && !d.watching ? 'The watch is stopped.' : two ? 'Working. Nothing can be changed on the phone itself, only here.' : 'Working.'}</p></div></div>
      ${(d.problems || []).map(p => h`<p class="note ${p.level === 'bad' ? 'fire' : ''}" style="margin-bottom:12px"><b>${p.level === 'bad' ? 'Needs help' : 'Early warning'}:</b> ${p.text}${p.since ? ` Since ${clock(p.since, s.timezone)}.` : ''}</p>`)}`
    const manage = h`<section class="set"><h2>This phone</h2>${line('Name', d.name, b('rename-phone', 'Rename', d.id))}${d.replaces ? '' : line('Change the phone', 'A new phone takes over the cameras and settings.', b('replace', 'Replace', d.id))}${line('Lost or stolen', 'Its access ends at once.', b('unlink', 'Unlink', d.id))}</section>`
    if (!two) return h`<div class="band">${head}<p class="note" style="margin-bottom:22px"><b>Older site app.</b> Install the new version on this phone. Its cameras stay, and from then on everything is set here and nothing on the phone.</p>${facts}${manage}</div>`
    const used = new Set(d.recorders.map(r => r.host.split(':')[0])), found = d.found.filter(f => !used.has(f.host)), last = [...d.commands].reverse(), asked = t => last.some(c => c.type === t && c.status === 'waiting')
    const said = { '': 'Waiting for the phone', ok: 'Connected', checking: 'Connecting', refused: 'Refused the login. To protect the recorder, the phone does not try again by itself.', unreachable: 'No answer. Check its power and network cable.', no_cameras: 'Connected, but no cameras found', no_login: 'Needs its login' }
    return h`<div class="band">${head}${d.waiting ? h`<p class="note" style="margin-bottom:12px" role="status"><b>Waiting for the phone</b> to take over your last change. ${d.online ? 'Usually seconds, at most ten minutes.' : 'It does so when it is back.'}</p>` : ''}${d.error ? h`<p class="note fire" style="margin-bottom:12px"><b>The phone could not apply this:</b> ${d.error}</p>` : ''}${facts}
      <section class="set"><h2>Recorder and cameras</h2>
        ${d.recorders.map(r => { const n = mine.filter(c => c.recorder === r.id).length, bad = r.needs_login || ['refused', 'no_login'].includes(r.state); return line(`${BRAND[r.brand] || 'Recorder'}${r.host ? `, ${r.host}` : ''}`, `${r.needs_login ? 'Type its login once more. It was sealed for the earlier phone.' : said[r.state] || r.state}${n ? ` ${n1(n, 'camera')} chosen.` : ''}`, r.state === 'ok' && b('choose-cameras', 'Choose cameras', r.id), r.state === 'refused' && !r.needs_login && b('run', 'Try once more', 'retry_login', r.id), b('recorder', bad ? 'Type the login' : 'Change login', r.id), b('remove-recorder', 'Remove', r.id)) })}
        ${found.map(f => line(`Found: ${BRAND[f.brand] || 'recorder or camera'}`, `${f.host}${f.name ? `, ${f.name}` : ''}${f.channels ? `, ${n1(f.channels, 'channel')}` : ''}`, b('recorder-found', 'Use this', f.host)))}
        ${line(d.recorders.length ? 'Another recorder or camera' : found.length ? 'Not in this list?' : 'No recorder found yet', asked('search') ? 'The phone is looking on its Wi-Fi.' : 'The site phone must be on the same Wi-Fi as the recorder.', b('run', asked('search') ? 'Looking…' : 'Search', 'search'), b('recorder', 'Type the address'))}
        ${mine.some(c => c.recorder === '') ? '' : line("The phone's own camera", 'Use it as one more camera.', b('own-camera', 'Use it'))}</section>
      <section class="set"><h2>Check it</h2>
        ${line('Detection', 'The phone looks at a test photo of a tiger.', b('run', asked('test_detection') ? 'Running…' : 'Test', 'test_detection'))}
        ${line('New photos', 'One fresh picture from every camera.', b('run', asked('photo') ? 'Asked…' : 'Get photos', 'photo'))}
        ${line('Load test', 'Shows how many cameras this phone can handle. Nobody is watching for up to 15 minutes.', asked('load_test') ? b('run', 'Stop it', 'stop_load_test') : b('load-test', 'Start'))}
        ${last.filter(c => c.status !== 'waiting').slice(0, 3).map(c => h`<p class="small ${c.status === 'failed' ? 'err' : 'soft'}">${JOB[c.type] || c.type}, ${ago(c.at)}: ${c.text || (c.status === 'done' ? 'Done.' : 'Did not work.')}</p>`)}</section>
      <section class="set"><h2>Watching</h2>
        ${line(d.watching ? 'The watch is on' : 'The watch is stopped', d.watching ? 'For a short break, rather pause the alerts on Home.' : 'No camera is checked.', b(d.watching ? 'watch-stop' : 'watch-start', d.watching ? 'Stop the watch' : 'Start the watch', d.id))}
        ${line('Alarm at the site', d.alarm_here ? 'The site phone also rings loudly.' : 'The site phone stays quiet. Only you and your people are told.', b('alarm-here', d.alarm_here ? 'Switch off' : 'Switch on', d.id))}
        ${d.locked || d.lock === false ? line('Lock for the watchman', d.lock === false ? 'Open, for repairs or before you sell the phone.' : 'On. The phone shows only this app.', b('lock', d.lock === false ? 'Lock it' : 'Open it', d.id)) : ''}</section>${manage}</div>`
  },

  settings() {
    const s = site(), ios = /iPhone|iPad/.test(navigator.userAgent) && !matchMedia('(display-mode: standalone)').matches
    const line = (title, text, ...btns) => h`<div><div><h3>${title}</h3>${text ? h`<p class="small soft">${text}</p>` : ''}</div><div class="row">${btns}</div></div>`
    const b = (act, text, id = '') => h`<button class="btn small quiet" data-do="${act}" data-id="${id}" data-key="${act}${id}">${text}</button>`
    return h`<div class="band">${siteChips()}<div class="title"><div><h1>Settings</h1></div></div>
      <section class="set"><h2>This phone</h2>
        ${line('Alarm', pushOn ? 'This phone rings, also when the app is closed.' : ios ? 'On iPhone, first add this app to the Home Screen: tap Share, then Add to Home Screen.' : 'Off. This phone rings only while the app is open.', b(pushOn ? 'push-off' : 'push-on', pushOn ? 'Switch off' : 'Switch on'))}
        ${line('Alarm sound', 'Hear how loud it is.', b('sound', 'Play it'))}
        ${installer ? line('Install the app', 'Puts it on your home screen.', b('install', 'Install')) : ''}</section>
      ${s ? h`<section class="set"><h2>${s.name}</h2>
        ${s.devices.map(d => line(d.name, d.replaces ? `Taking over from ${s.devices.find(x => x.id === d.replaces)?.name || 'the old phone'}. It starts when its first camera works. Until then the old phone keeps watching.` : `${d.online ? 'Site phone, working' : 'Site phone, silent'}. Last report ${ago(d.last_seen)}.${d.battery != null ? ` Battery ${d.battery}%.` : ''}${d.temp_c ? ` ${Math.round(d.temp_c)} °C.` : ''}`, b('open-phone', 'Open', d.id)))}
        ${line(s.devices.length ? 'Another site phone' : 'Site phone', s.devices.length ? 'One phone can watch about ten cameras. Add a second for more.' : 'The phone that stays at the site and watches the cameras.', b('link', 'Link a phone'))}
        ${line('Name of the site', s.name, b('rename-site', 'Rename'))}
        ${line('Remove this site', 'Deletes its cameras, people and alerts.', b('delete-site', 'Remove'))}</section>` : ''}
      <section class="set"><h2>More</h2>
        ${line('Another site', 'A second resort, house or truck.', b('add-site', 'Add a site'))}
        ${line('Help', 'Answers to the most common questions.', h`<a class="btn small quiet" href="#help">Open</a>`)}
        ${line('Your profile', 'Name, email, mobile, plan, password, signed-in devices and sign out.', h`<a class="btn small quiet" href="#profile">Open</a>`)}</section></div>`
  },

  help() {
    const q = (title, ...steps) => h`<details><summary>${title}</summary><ol class="how">${steps.map(x => h`<li>${x}</li>`)}</ol></details>`, a = (href, text) => h`<a href="#${href}">${text}</a>`
    return h`<div class="band"><div class="title"><div><h1>Help</h1><p class="soft" style="margin-top:6px">Tap a question.${S.guide_url ? h` Or read the <a href="${S.guide_url}" target="_blank" rel="noopener">guide with pictures</a>.` : ''}</p></div></div>
      <section class="faq"><h2>Setting up</h2>
        ${q('The site phone does not link', 'Check that the site phone has internet.', h`Use the picture under ${a('settings', 'Settings')}, Link a phone. It works for a few minutes only, so open it again when it is older.`, `Scan it inside the ${C.product} site app, with Scan the QR code. An authenticator app can't do it.`)}
        ${q('No recorder or camera is found', 'The site phone must be on the same Wi-Fi as the recorder. A guest Wi-Fi or a second router does not work.', h`Under ${a('phone', 'Site phone')}, press Search once more.`, 'Still nothing? Press Type the address. The address is in the recorder’s network menu, for example 192.168.0.11.')}
        ${q('The recorder refuses the login', 'Use the user name and password of the recorder itself, not of its mobile app.', 'We try a password only once, because recorders lock after a few wrong tries.', h`Check the password on the recorder’s own screen, then press Type the login under ${a('phone', 'Site phone')}.`)}</section>
      <section class="faq"><h2>Alerts</h2>
        ${q('My mobile does not ring', h`Under ${a('settings', 'Settings')}, switch on Alarm on this mobile, and allow notifications.`, 'On iPhone, first add this app to the Home Screen and open it from there.', 'Turn up the volume and switch off Do not disturb. Then send a test alert from Home.')}
        ${q('Somebody gets no alerts', h`Look under ${a('people', 'People')}. Connect Telegram or Confirm next to the name means that one step is missing.`, 'In Telegram, switch on the sound for our chat.')}
        ${q('Too many false alerts', h`Under ${a('cameras', 'Cameras')}, draw a zone around the place that matters. People elsewhere in the picture then no longer alert you.`, 'Set the hours, for example only at night.', 'Answer false ones with False alarm.')}</section>
      <section class="faq"><h2>Daily use</h2>
        ${q('The site phone is silent', 'Check that it is on, on its charger, and that the site has internet.', 'Open the site app on it once.', 'Nobody watches the site until it reports again.')}
        ${q('New site phone, or it was stolen', h`For a new phone choose Replace under ${a('phone', 'Site phone')}. Cameras and settings are kept.`, 'If it was stolen, choose Unlink there. Its access ends at once.')}
        ${q('New mobile or laptop', 'Open this web address there and sign in. Everything is there.', h`Sign out the old one under ${a('profile', 'Profile')}, Signed-in devices.`)}
        ${q('I forgot my password', 'On the sign-in page, press Forgot password. You need two proofs, such as a code from your email and your recovery code.', h`Lost the recovery code? Make a new one under ${a('profile', 'Profile')} while you are still signed in somewhere.`)}</section></div>`
  },

  profile() {
    const a = S.account, line = (title, text, ...btns) => h`<div><div><h3>${title}</h3>${text ? h`<p class="small soft">${text}</p>` : ''}</div><div class="row">${btns}</div></div>`
    const b = (act, text, id = '') => h`<button class="btn small quiet" data-do="${act}" data-id="${id}" data-key="${act}${id}">${text}</button>`
    return h`<div class="band"><div class="whoami">${face(a.name, 1)}<div><h1>${a.name}</h1><p class="soft">${a.email}${a.phone ? h`<br>${a.phone}` : ''}</p></div><button class="btn quiet" data-do="logout" data-key="logout">Sign out</button></div>
      <section class="set"><h2>About you</h2>
        ${line('Name', `${a.name}. Shown when you answer an alert.`, b('rename-me', 'Change'))}
        ${line('Email', `${S.account.email}. ${proof('email')}`, C.codes.email && !S.account.email_ok ? b('confirm-email', 'Confirm') : '', b('change-email', 'Change'))}
        ${line('Mobile number', `${S.account.phone || 'None yet'}. ${proof('phone')}`, b('change-phone', S.account.phone ? C.codes.phone && !S.account.phone_ok ? 'Confirm or change' : 'Change' : 'Add'))}
        ${line('Plan', `${plan().name}${a.free ? ', free of charge' : a.trial ? ', trial' : ''}`, h`<a class="btn small quiet" href="#plan">See plans</a>`)}</section>
      <section class="set"><h2>Security</h2>
        ${line('Password', 'At least 10 characters, and used nowhere else.', b('password', 'Change'))}
        ${line('Extra sign-in lock', S.account.two_step ? 'On. Signing in also needs a 6-digit code from the authenticator app on your mobile.' : 'Off. Switch it on, so that a stolen password is not enough. You need a free authenticator app on your mobile. It has nothing to do with the site phone.', b(S.account.two_step ? 'two-off' : 'two-on', S.account.two_step ? 'Switch off' : 'Switch on'))}
        ${line('Recovery code', 'Gets you back in when you forget your password. Lost it? Make a new one while you are signed in.', b('new-recovery', 'New code'))}
        ${line('Signed-in devices', 'New laptop or mobile? Sign in there, and sign out the old one here.', b('devices', 'See devices'))}
        ${line('Sign out here', 'This device stops ringing until you sign in again.', b('logout', 'Sign out'))}</section>
      <section class="set"><h2>Your data</h2>
        ${line('Error reports', 'When something fails in this app or on the site phone, we get a short report, to make it better. Without photos, names, passwords or numbers. Deleted after 30 days.')}
        ${line('Delete account', 'Removes everything we store about you, at once.', b('delete-me', 'Delete'))}</section></div>`
  },
}
const bill = () => { const b = S.billing, d = new Date(b.until * 1000).toLocaleDateString('en-IN', { day: 'numeric', month: 'long' }); return { paid: b.trial ? `Your free trial runs until ${d}.` : b.until ? `Paid until ${d}. Choose a plan any time to add a month.` : 'Nothing to pay.', soon: `${b.trial ? 'Your free trial' : 'Your paid month'} ends on ${d}. Choose a plan to go on.`, due: `Please pay: ${b.trial ? 'the trial' : 'your month'} ended on ${d}. Everything still works for a few days.`, over: `Not paid since ${d}. Calls, SMS and WhatsApp have stopped. App alarms, Telegram and email still work.` }[b.state] || '' }
const proof = k => S.account[k + '_ok'] ? C.codes[k] ? 'Confirmed. It gets a code for every security step.' : 'Confirmed.' : !C.codes[k] ? `Not checked yet: we can’t send codes to ${KIND[k]} now, so none are asked.` : 'Not confirmed yet.'
const needSite = title => h`<div class="band"><h1>${title}</h1><div class="empty" style="margin-top:22px"><h3>Name your site first</h3><p class="soft">Your resort, house or truck yard.</p><button class="btn" data-do="add-site">Name it</button></div></div>`

const BRAND = { CP_PLUS: 'CP PLUS recorder', HIKVISION: 'Hikvision recorder', OTHER: 'Camera or recorder' }, JOB = { search: 'Search', list_channels: 'Camera list', retry_login: 'Login', test_detection: 'Detection test', test_alert: 'Test alert', load_test: 'Load test', stop_load_test: 'Load test stopped', photo: 'Photos' }
const STATUS = { open: ['Waiting', 'fire'], unanswered: ['Nobody answered', 'fire'], confirmed: ['Real', 'good'], false: ['False alarm', ''], paused: ['During a pause', ''], info: ['Message', ''] }
const badge = a => { const [t, c] = a.late && a.status === 'info' ? ['Arrived late', 'fire'] : STATUS[a.status]; return h`<span class="badge ${c}">${t}</span>` }
const row = a => h`<li><a class="item" href="#${a.id}" data-key="r-${a.id}">${a.photos ? h`<img class="thumb" src="${api.photo(a, 0)}" alt="" loading="lazy">` : h`<span class="thumb">${icon(a.type === 'health' ? 'msg' : 'cam')}</span>`}
  <div><h3>${a.type === 'health' ? a.text : title(a)}</h3><p class="small soft"><time>${dayOf(a.ts, a.timezone) === 'Today' ? '' : `${dayOf(a.ts, a.timezone)}, `}${clock(a.ts, a.timezone)}</time>, ${a.type === 'health' ? a.site_name : a.camera}</p></div>${a.type === 'health' ? '' : badge(a)}</a></li>`

// ------------------------------------------------------------ dialogs
let onSheetClose = null
function sheet(title, body, onClose) {
  const d = $('#sheet')
  onSheetClose = onClose || null
  d.innerHTML = h`<div class="sheet"><header><h2 id="sheet-title">${title}</h2><button class="x" data-do="close" aria-label="Close">${icon('x')}</button></header>${body}</div>`
  if (!d.open) d.showModal()
  d.scrollTop = 0
}
const closeSheet = () => { if ($('#sheet').open) $('#sheet').close() }
$('#sheet').addEventListener('close', () => { if ($('#sheet').open) return; const f = onSheetClose; onSheetClose = null; $('#sheet').innerHTML = ''; f?.(); if (route().startsWith('alert-')) history.replaceState(null, '', '#alerts') })

const field = (name, label, attrs = '', hint = '') => h`<label class="f" for="f-${name}">${label}${hint ? h`<small>${hint}</small>` : ''}<input id="f-${name}" name="${name}" ${raw(attrs)}></label>`
const forms = {}
/** A form in a dialog. `send` gets the values; what it returns is shown as the message after closing. */
function ask(title, fields, button, send, opts = {}) {
  forms.sheet = send; forms.then = opts.then
  sheet(title, h`<form data-form="sheet">${fields}<p class="err" role="alert"></p><button class="btn wide ${opts.fire ? 'fire' : ''}">${button}</button></form>${opts.after || ''}`)
}
const val = s => flat(s) // for use inside attribute strings

const KIND = { email: 'your email', phone: 'your mobile', app: 'your authenticator app', their_email: 'their email', their_phone: 'their mobile' }
/** The dialog for the codes. Resolves when they were right, rejects when it is closed. */
function prove(e) {
  return new Promise((resolve, reject) => {
    const d = $('#verify'), kinds = Object.keys(e.to), both = kinds.length > 1, sent = kinds.filter(k => k !== 'app')
    let passed = false, wait = e.failed.phone && C.codes_by === 'telegram' ? 0 : 60, timer
    const theirs = kinds.some(k => k.startsWith('their')), where = k => e.to[k] ? `${KIND[k]} ${e.to[k]}` : KIND[k]
    const problem = failed => kinds.map(k => failed[k] && h`<p class="note fire small" data-failed="${k}"><b>Code to ${KIND[k]}:</b> ${failed[k]}</p>`)
    d.innerHTML = h`<div class="sheet"><header><h2 id="verify-title">${theirs ? 'Ask for their yes' : e.two_of ? 'Type two codes' : both ? 'Type both codes' : 'Type the code'}</h2><button class="x" data-do="verify-close" aria-label="Close">${icon('x')}</button></header>
      <p>${theirs ? `We sent a code to ${sent.map(where).join(' and ')}. Ask this person to tell it to you. So nobody is alerted who did not say yes.` : e.two_of ? `If this account exists, we have sent a code to ${sent.map(k => KIND[k]).join(' and ')}. Fill in any two of these.` : sent.length ? `We sent a code to ${sent.map(where).join(' and ')}.${e.to.app != null ? ' Your authenticator app shows the other.' : ''}` : 'Your authenticator app shows it.'}${theirs ? '' : ' This keeps your account yours.'} ${sent.some(k => k.endsWith('email')) ? 'No email after a minute? Look in the spam folder.' : ''}</p>
      ${e.to.phone && C.codes_by === 'telegram' ? h`<p class="note small">The mobile code comes in <b>Telegram</b>. First time? <a href="https://t.me/${C.telegram}" target="_blank" rel="noopener">Open our bot</a>, press Start, share your number, then tap Send again here.</p>` : ''}
      ${e.sample ? h`<p class="note small">${e.sample}</p>` : ''}<div id="v-failed">${problem(e.failed)}</div>
      <form data-form="verify">${kinds.map(k => h`<label class="f" for="v-${k}">Code from ${KIND[k]}<input class="digits" id="v-${k}" name="${k}" inputmode="numeric" autocomplete="${k === 'phone' ? 'one-time-code' : 'off'}" maxlength="8" placeholder="000000"></label>`)}
      ${e.recovery ? h`<label class="f" for="v-recovery" id="v-rescue" ${e.two_of ? '' : raw('hidden')}>Recovery code<small>You saved it when you opened the account.${e.two_of ? '' : ' Leave the code you can’t get empty.'}</small><input id="v-recovery" name="recovery" maxlength="30" autocomplete="off" autocapitalize="characters" placeholder="ABCD-EFGH-JKLM-NPQR"></label>` : ''}
      <p class="err" role="alert"></p><button class="btn wide">Continue</button></form>
      <div class="row" style="gap:0 22px">${sent.length ? h`<button class="link" data-do="verify-again" disabled>Send again</button>` : ''}${e.recovery && !e.two_of ? h`<button class="link" data-do="verify-rescue">${both ? 'Can’t get one of them?' : 'No access to it?'}</button>` : ''}</div></div>`
    const again = $('[data-do=verify-again]', d)
    const count = () => { if (!again) return; again.textContent = wait > 0 ? `Send again in ${wait} s` : 'Send again'; again.disabled = wait > 0; wait-- }
    count(); timer = setInterval(count, 1000)
    const done = list => (list || []).forEach(k => { const i = $('#v-' + k, d); if (i) { i.readOnly = true; i.value = ''; i.placeholder = 'Right' } })
    ACTIONS['verify-close'] = () => d.close()
    ACTIONS['verify-rescue'] = () => { $('#v-rescue').hidden = false; $('#v-recovery').focus() }
    ACTIONS['verify-again'] = async () => { const x = await post('/verify/again', { ticket: e.ticket }); $('#v-failed').innerHTML = h`${problem(x.failed)}`; wait = 60; if (!Object.keys(x.failed).length) toast('New codes are on their way.') }
    forms.verify = async v => {
      let x
      try { x = await post('/verify', { ticket: e.ticket, email: v.email || '', phone: v.phone || '', app: v.app || '', their_email: v.their_email || '', their_phone: v.their_phone || '', recovery: v.recovery || '' }) } catch (err) { done(err.done); throw err }
      passed = true
      if (!x.recovery) return d.close()
      d.innerHTML = h`<div class="sheet"><h2 id="verify-title">Save your new recovery code</h2><p>The old one is used up. Take a screenshot or write this one down.</p><p class="recovery">${x.recovery}</p><p class="small soft">If you lost your mobile, now enter your new number in your profile.</p><button class="btn wide" data-do="verify-close">I have saved it</button></div>`
    }
    d.onclose = () => { clearInterval(timer); d.innerHTML = ''; passed ? resolve() : reject(new Error('Stopped. Nothing was changed.')) }
    d.showModal(); $('input', d).focus()
  })
}

async function openAlert(id) {
  let a
  try { a = allAlerts().find(x => x.id === id) || await get('/alerts/' + id) } catch (e) { toast(e.message); return history.replaceState(null, '', '#alerts') }
  if (a.type === 'health') return sheet(`Message from ${a.site_name}`, h`<p>${a.text}</p><p class="soft">${dayOf(a.ts, a.timezone)}, ${clock(a.ts, a.timezone)}</p>`)
  const res = m => ({ test: 'Not available, not sent', sent: 'Sent', failed: 'Could not be sent', cancelled: 'Not needed', queued: 'Waiting', sending: 'Sending' })[m.status]
  sheet(`${titleAt(a)}`, h`
    ${a.photos ? h`<div class="pics">${Array.from({ length: a.photos }, (_, i) => h`<img class="big" src="${api.photo(a, i)}" alt="Photo ${i + 1} of ${a.photos}">`)}</div>` : ''}
    <p>${where(a)}, ${dayOf(a.ts, a.timezone)}, ${clock(a.ts, a.timezone)}${a.confidence ? `. The detector is ${Math.round(a.confidence * 100)}% sure` : ''}.${a.repeats ? ` Seen ${n1(a.repeats, 'more time')} shortly after.` : ''}</p>
    <div class="row">${badge(a)}${a.closed_by ? h`<span class="small soft">by ${a.closed_by}, ${clock(a.closed_at, a.timezone)}</span>` : ''}</div>
    <div class="row">${a.status !== 'confirmed' ? h`<button class="btn ${a.status === 'open' ? 'fire' : ''}" data-do="answer" data-id="${a.id}" data-as="confirmed">${a.status === 'open' ? 'I will handle this' : 'It was real'}</button>` : ''}${a.status !== 'false' ? h`<button class="btn quiet" data-do="answer" data-id="${a.id}" data-as="false">False alarm</button>` : ''}</div>
    <div><h3 style="margin:6px 0">Who was told</h3>${a.push ? h`<p class="small soft" style="margin-bottom:8px">App alarm to ${n1(a.push, 'phone')}</p>` : ''}
    ${a.messages.length ? h`<ul class="told">${a.messages.map(m => h`<li><span>${m.name}, ${NAMES[m.channel]}${m.round > 1 ? ', second round' : ''}${m.error && m.status === 'failed' ? h`<br><small class="soft">${m.error}</small>` : ''}</span><span class="small ${m.status === 'failed' ? 'err' : 'soft'}" style="text-align:right">${res(m)}${m.status === 'sent' ? ` ${clock(m.at, a.timezone)}` : ''}</span></li>`)}</ul>` : h`<p class="soft">${a.status === 'paused' ? 'Nobody, because alerts were paused.' : 'No calls or messages.'}</p>`}</div>`)
}

function cameraSheet(id) {
  const s = site(), c = s.cameras.find(x => x.id === id)
  if (!c) return
  const some = c.start !== c.end
  ask(c.label, h`<div style="border-radius:14px;overflow:hidden">${shot(s, c, false)}</div>
    ${field('label', 'Name', `required maxlength="100" value="${val(c.label)}"`, c.label === c.name ? 'Such as Main gate. Your people see it in every alert.' : c.recorder == null ? `On the site phone: ${c.name}` : 'Your people see it in every alert.')}
    <fieldset><legend>Alert for</legend><div class="picks"><label><input type="checkbox" name="kinds" value="people" ${c.people ? raw('checked') : ''}>People</label><label><input type="checkbox" name="kinds" value="animals" ${c.animals ? raw('checked') : ''}>Wild animals</label></div>${c.recorder == null ? h`<small>The site phone must watch for them too.</small>` : ''}</fieldset>
    <fieldset><legend>When</legend><div class="picks"><label><input type="radio" name="when" value="all" ${some ? '' : raw('checked')}>All day</label><label><input type="radio" name="when" value="some" ${some ? raw('checked') : ''}>Only some hours</label></div>
    <div class="pair" id="hours" ${some ? '' : raw('hidden')} style="margin-top:6px">${field('start', 'From', `type="time" value="${hhmm(some ? c.start : 1140)}"`)}${field('end', 'Until', `type="time" value="${hhmm(some ? c.end : 360)}"`)}</div></fieldset>`,
  'Save', v => {
    const kinds = v.all('kinds'), all = v.when === 'all'
    if (!all && (!v.start || !v.end || v.start === v.end)) throw new Error('Choose two different times.')
    return api.call('PATCH', `/sites/${s.id}/cameras/${c.id}`, { label: v.label, animals: kinds.includes('animals'), people: kinds.includes('people'), start: all ? 0 : mins(v.start), end: all ? 0 : mins(v.end) })
  }, { after: h`<button class="link" data-do="remove-camera" data-id="${c.id}">Remove from this list</button>` })
}

// ------------------------------------------------------------ zones
const KINDS = { yard: ['Yard or wall', 'the yard', 'enter', 1320, 360], door: ['Door or shutter', 'the door', 'stay', 1320, 360, 30], tank: ['Diesel tank', 'the diesel tank', 'stay', 1320, 360, 20], tyres: ['Tyres', 'the tyres', 'stay', 1320, 360, 30], parked: ['Parked vehicle', 'the parking', 'parked', 1380, 300], other: ['Something else', '', 'enter', 0, 0] }
const WATCH = { enter: 'Someone goes in', stay: 'Someone stays there', parked: 'A parked vehicle moves' }
const zoneText = z => `${WATCH[z.watch]}${z.watch === 'stay' ? ` for ${z.seconds} seconds` : ''}, ${z.start === z.end ? 'all day' : `${said(z.start)} to ${said(z.end)}`}`
const shape = (z, on) => z.points.length ? h`<polygon class="${on ? 'on' : ''}" points="${z.points.map(p => p.map(n => n * 1000).join(',')).join(' ')}"/>` : ''
const stage = (s, c, inner, attrs = '') => h`<div class="stage">${c.photo_at ? h`<img src="${api.still(s, c)}" alt="Picture of ${c.label}">` : h`<p class="none">No picture yet. Ask for one under Site phone, New photos.</p>`}<svg viewBox="0 0 1000 1000" preserveAspectRatio="none" ${raw(attrs)}>${inner}</svg></div>`
const putZones = async (c, zones) => { await api.call('PATCH', `/sites/${site().id}/cameras/${c.id}`, { zones }); await refresh() }
function zonesSheet(id) {
  const s = site(), c = s.cameras.find(x => x.id === id), list = c.zones || [], d = s.devices.find(d => c.id.startsWith(d.id + '-'))
  sheet(`Zones of ${c.label}`, h`${stage(s, c, list.map(z => shape(z)))}
    ${d?.can?.includes('zones') ? '' : h`<p class="note small"><b>Not working yet:</b> the site phone needs the next version of its app. You can draw now, and it starts by itself after the update.</p>`}
    ${list.length ? h`<ul class="told">${list.map(z => h`<li style="align-items:center"><span><b>${cap(z.name)}</b><br><small class="soft">${zoneText(z)}</small></span><button class="btn small quiet" data-do="zone" data-id="${c.id}" data-zone="${z.id}">Edit</button></li>`)}</ul>` : h`<p>Mark a place in the picture, such as a gate, a diesel tank or parked trucks. Alerts from a zone call your people at once. Once you draw a zone for people, people elsewhere in this picture no longer alert you.</p>`}
    ${list.length < 8 ? h`<h3>Add a zone</h3><div class="picks">${Object.entries(KINDS).map(([k, [name]]) => h`<button class="btn small quiet" data-do="zone" data-id="${c.id}" data-kind="${k}">${name}</button>`)}</div>` : h`<p class="small soft">One camera can have 8 zones.</p>`}`)
}
function zoneSheet(id, zoneId, kind) {
  const s = site(), c = s.cameras.find(x => x.id === id), list = c.zones || [], k = KINDS[kind]
  const old = list.find(z => z.id === zoneId), z = old || { id: 'z' + Date.now().toString(36), name: k[1], watch: k[2], points: [], start: k[3], end: k[4], seconds: k[5] || 30 }
  let pts = z.points.map(p => [...p]), held = -1, all = !!old && !pts.length
  ask(old ? cap(z.name) : k[0], h`<p class="small" id="z-say"></p>${stage(s, c, '', 'id="z-draw"')}
    <div class="row"><button type="button" class="btn small quiet" data-do="z-undo">Undo</button><button type="button" class="btn small quiet" data-do="z-clear">Start again</button><button type="button" class="btn small quiet" data-do="z-all">Whole picture</button></div>
    ${field('name', 'Name of the place', `required maxlength="40" autocomplete="off" placeholder="the back gate" value="${val(z.name)}"`, 'As in a sentence: “Someone is at the diesel tank”.')}
    <label class="f" for="f-watch">Alert when<select id="f-watch" name="watch">${Object.entries(WATCH).map(([w, n]) => h`<option value="${w}" ${w === z.watch ? raw('selected') : ''}>${n}</option>`)}</select></label>
    <div id="z-stay" ${z.watch === 'stay' ? '' : raw('hidden')}>${field('seconds', 'For how many seconds', `type="number" min="5" max="3600" value="${z.seconds}"`)}</div>
    <div class="pair">${field('start', 'From', `type="time" required value="${hhmm(z.start)}"`)}${field('end', 'Until', `type="time" required value="${hhmm(z.end)}"`)}</div><p class="small soft">The same time twice means all day.</p>`, 'Save', async v => {
    if (pts.length < 3 && !all) throw new Error('Tap at least three corners in the picture, or choose Whole picture.')
    const made = { id: z.id, name: v.name.trim(), watch: v.watch, points: pts, start: mins(v.start), end: mins(v.end), seconds: v.watch === 'stay' ? +v.seconds : z.seconds }
    await putZones(c, old ? list.map(x => x === old ? made : x) : [...list, made])
  }, { then: () => { zonesSheet(id); toast('Saved.') }, after: old && h`<button class="link" data-do="z-remove">Remove this zone</button>` })
  const svg = $('#z-draw')
  const show = () => {
    svg.innerHTML = h`${list.filter(x => x !== old).map(x => shape(x))}${all ? h`<rect class="on" width="1000" height="1000"/>` : shape({ points: pts }, true)}${pts.map(p => h`<line class="dot" x1="${p[0] * 1000}" y1="${p[1] * 1000}" x2="${p[0] * 1000}" y2="${p[1] * 1000}"/>`)}`
    $('#z-say').textContent = all ? 'The whole picture is watched.' : pts.length < 3 ? `Tap the corners of the place in the picture, around where feet would stand. ${pts.length} of at least 3.` : 'Drag a corner to move it, or tap to add one.'
  }
  const at = e => { const r = svg.getBoundingClientRect(), f = n => Math.round(Math.min(1, Math.max(0, n)) * 1000) / 1000; return [f((e.clientX - r.left) / r.width), f((e.clientY - r.top) / r.height)] }
  svg.onpointerdown = e => {
    e.preventDefault(); svg.setPointerCapture(e.pointerId); all = false
    const r = svg.getBoundingClientRect(), p = at(e), near = pts.map(q => Math.hypot((q[0] - p[0]) * r.width, (q[1] - p[1]) * r.height)), i = near.indexOf(Math.min(...near))
    if (i >= 0 && near[i] < 24) held = i
    else if (pts.length >= 12) return toast('A zone has at most 12 corners.')
    else { // between the two corners whose side is nearest, so that the shape does not cross itself
      const side = (a, b) => { const X = (b[0] - a[0]) * r.width, Y = (b[1] - a[1]) * r.height, x = (p[0] - a[0]) * r.width, y = (p[1] - a[1]) * r.height, t = Math.min(1, Math.max(0, (x * X + y * Y) / (X * X + Y * Y || 1))); return Math.hypot(x - t * X, y - t * Y) }
      const sides = pts.map((a, j) => side(a, pts[(j + 1) % pts.length]))
      held = pts.length < 3 ? pts.length : sides.indexOf(Math.min(...sides)) + 1
      pts.splice(held, 0, p)
    }
    show()
  }
  svg.onpointermove = e => { if (held >= 0) { pts[held] = at(e); show() } }
  svg.onpointerup = svg.onpointercancel = () => { held = -1 }
  ACTIONS['z-undo'] = () => { all = false; pts.pop(); show() }
  ACTIONS['z-clear'] = () => { all = false; pts = []; show() }
  ACTIONS['z-all'] = () => { all = true; pts = []; show() }
  ACTIONS['z-remove'] = async () => { await putZones(c, list.filter(x => x !== old)); zonesSheet(id); toast('Removed.') }
  show()
}

const dev = () => site().devices.find(d => d.id === phoneId) || site().devices[0], at = () => `/sites/${site().id}/devices/${dev().id}`
/** Only the site phone can open this: it holds the other half of the key. The address inside keeps anyone from sending the password elsewhere. */
async function seal(key, what) {
  const text = new TextEncoder().encode(JSON.stringify(what))
  if (text.length > 190) throw new Error('User name and password are too long together.')
  const pub = await crypto.subtle.importKey('spki', Uint8Array.from(atob(key), c => c.charCodeAt(0)), { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'])
  return btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.encrypt({ name: 'RSA-OAEP' }, pub, text))))
}
function recorderSheet(id, host = '') {
  const d = dev(), r = d.recorders.find(r => r.id === id), f = d.found.find(f => f.host === host), brand = r?.brand ?? f?.brand ?? 'CP_PLUS', keep = r && r.state === 'ok' && !r.needs_login
  if (!d.public_key) throw new Error('The phone has not reported yet. Try again in a moment.')
  ask(r ? 'Login of the recorder' : 'Add a recorder or camera', h`${field('host', 'Address', `required maxlength="80" autocomplete="off" autocapitalize="none" inputmode="url" placeholder="192.168.0.11" value="${val(r?.host || host)}"`, 'Its number on the site’s Wi-Fi.')}
    <label class="f" for="f-brand">Brand<select id="f-brand" name="brand">${Object.entries({ CP_PLUS: 'CP PLUS or Dahua', HIKVISION: 'Hikvision', OTHER: 'Other' }).map(([k, n]) => h`<option value="${k}" ${k === brand ? raw('selected') : ''}>${n}</option>`)}</select></label>
    <div id="f-other" ${brand === 'OTHER' ? '' : raw('hidden')}>${field('path', 'Video path', 'maxlength="80" autocomplete="off" autocapitalize="none" placeholder="/stream1"', 'From the camera’s manual, the part after the address.')}</div>
    ${field('user', 'User name', 'required maxlength="60" autocomplete="off" autocapitalize="none" value="admin"')}${field('password', 'Password', `type="password" ${keep ? '' : 'required'} maxlength="100" autocomplete="off"`, keep ? 'Of the recorder. Leave it empty to keep the saved one.' : 'Of the recorder, not of this app.')}
    <p class="small soft">The password is locked in this browser so that only your site phone can open it. We can’t read it. The phone tries it once, because recorders lock after wrong tries.</p>`, 'Save', async v => {
    const addr = v.host.trim().replace(/^\w+:\/\//, '').replace(/\/.*$/, '')
    if (!v.password && addr !== r?.host) throw new Error('For a new address, type the password too.')
    await post(`${at()}/recorders`, { id: r?.id || '', host: addr, brand: v.brand, login: await (api.seal || seal)(d.public_key, { host: addr, user: v.user, password: v.password, path: v.brand === 'OTHER' ? v.path || '' : '' }) })
  })
}

const ACTIONS = {
  close: closeSheet,
  site: d => { siteId = d.id; store.set('site', d.id); draw() },
  filter: d => { filter = d.id; draw() },
  async more() { const last = allAlerts().at(-1), r = (await get('/alerts?before=' + last.ts)).alerts; older.push(...r); noMore = r.length < 40; draw() },
  async answer(d) {
    await post('/alerts/' + d.id, { answer: d.as })
    const old = older.find(a => a.id === d.id); if (old) old.status = d.as
    stopAlarm(); closeSheet(); await refresh()
    toast(d.as === 'false' ? 'Marked as a false alarm. Nobody else is called.' : 'Thank you. Nobody else is called.')
  },
  'pause-sheet': () => sheet('Pause alerts', h`<p>For work on site, or a planned drive past the cameras. Sightings are still saved.</p>${C.pauses.map(m => h`<button class="btn quiet wide" data-do="pause" data-min="${m}">${m < 60 ? m + ' minutes' : m / 60 + ' hours'}</button>`)}`),
  async pause(d) { await api.call('PATCH', '/sites/' + site().id, { pause: +d.min }); closeSheet(); await refresh(); toast(+d.min ? 'Alerts are paused.' : 'Alerts are on again.') },
  async test() { const r = await post(`/sites/${site().id}/test-alert`); await refresh(); toast('Test alert sent.'); return r },
  camera: d => cameraSheet(d.id),
  zones: d => zonesSheet(d.id),
  zone: d => zoneSheet(d.id, d.zone, d.kind),
  'how-camera': () => { const d = site().devices.find(d => d.api === 2); if (d) return ACTIONS['open-phone'](d); sheet('Add a camera', h`<p>Cameras are added on the site phone, because only it is on the same Wi-Fi.</p><ol class="how"><li>Open the ${C.product} site app on that phone.</li><li>Add the recorder or the camera there.</li><li>It appears here by itself.</li></ol><p class="soft small">The recorder's password stays on that phone. We never ask for it here.</p>`) },
  'pick-zone': () => {
    const s = site(), list = s.cameras.filter(c => c.recorder != null && !c.lost)
    if (list.length < 2) return list.length ? zonesSheet(list[0].id) : ACTIONS['open-phone']({})
    sheet('Which camera?', h`<p>Choose the camera that sees the place.</p>${list.map(c => h`<button class="btn quiet wide" data-do="zones" data-id="${c.id}">${c.label}</button>`)}`)
  },
  'no-zones': async () => { await api.call('PATCH', '/sites/' + site().id, { no_zones: true }); await refresh(); toast('Skipped. You can draw zones any time under Cameras.') },
  'demo-admin': async () => { boss = !boss; S = null; history.replaceState(null, '', boss ? '#overview' : '#home'); await start() },
  'add-site': () => ask(S.sites.length ? 'Add a site' : 'Name your site', field('name', 'Name', 'required maxlength="100" placeholder="Moharli Resort" autocomplete="off"', 'Your people see it in every alert.'), 'Save', async v => { siteId = (await post('/sites', { name: v.name })).id; store.set('site', siteId) }),
  'rename-site': () => ask('Rename the site', field('name', 'Name', `required maxlength="100" value="${val(site().name)}"`), 'Save', v => api.call('PATCH', '/sites/' + site().id, { name: v.name })),
  'delete-site': () => ask(`Remove ${site().name}?`, h`<p>This deletes its cameras, people and saved alerts, and unlinks its phone. It cannot be undone.</p>`, 'Remove the site', () => api.call('DELETE', '/sites/' + site().id), { fire: 1 }),
  'open-phone': d => { phoneId = d.id || phoneId; location.hash = 'phone' },
  'pick-phone': d => { phoneId = d.id; draw() },
  'rename-phone': d => ask('Name of the phone', field('name', 'Name', `required maxlength="100" value="${val(dev().name)}"`, 'Such as Reception phone.'), 'Save', v => api.call('PATCH', at(), { name: v.name })),
  recorder: d => recorderSheet(d.id),
  'recorder-found': d => recorderSheet('', d.id),
  'remove-recorder': d => ask('Remove this recorder?', h`<p>Its cameras are removed from this app too, and nobody watches them.</p>`, 'Remove', () => api.call('DELETE', `${at()}/recorders/${d.id}`), { fire: 1 }),
  'choose-cameras'(d) {
    const x = dev(), r = x.recorders.find(r => r.id === d.id), have = new Set(site().cameras.filter(c => c.id.startsWith(x.id + '-') && c.recorder === r.id).map(c => c.channel)), left = plan().cameras - S.usage.cameras
    ask('Choose the cameras', h`${r.channels.length ? h`<fieldset><legend>Cameras on this recorder</legend><div class="picks">${r.channels.map(n => h`<label><input type="checkbox" name="channels" value="${n}" ${have.has(n) ? raw('checked disabled') : ''}>Camera ${n}</label>`)}</div></fieldset>` : field('number', 'Camera number on the recorder', 'type="number" min="1" max="64" required value="1"')}<p class="small soft">One phone watches up to 10 cameras. Your plan has room for ${n1(Math.max(0, left), 'more active camera')}. You can name them afterwards, and remove one from its own settings.</p>`, 'Use these', v => {
      const list = r.channels.length ? v.all('channels').map(Number) : [+v.number]
      if (!list.length) throw new Error('Choose at least one camera.')
      return post(`${at()}/cameras`, { recorder: r.id, channels: list })
    })
  },
  'own-camera': async () => { await post(`${at()}/cameras`, { recorder: '', channels: [] }); await refresh(); toast('Added. Point the phone at the place to watch.') },
  run: async (d, el) => { await post(`${at()}/commands`, { type: d.id, recorder: el?.dataset.key.slice(3 + d.id.length) || '' }); await refresh(); toast('The phone has been asked.') },
  'load-test': () => ask('Start the load test?', h`<p>The phone pretends to have ten cameras and measures its speed. The site is not watched meanwhile. It ends by itself after 15 minutes, and you can stop it any time.</p>`, 'Start', () => post(`${at()}/commands`, { type: 'load_test' })),
  'watch-stop': () => ask('Stop the watch?', h`<p>The phone stops looking at all cameras until you start it again. Nobody is told about anything.</p>`, 'Stop the watch', () => api.call('PATCH', at(), { watching: false }), { fire: 1 }),
  'watch-start': async () => { await api.call('PATCH', at(), { watching: true }); await refresh(); toast('The watch starts again.') },
  'alarm-here': async () => { await api.call('PATCH', at(), { alarm_here: !dev().alarm_here }); await refresh(); toast('Saved.') },
  lock: async () => { await api.call('PATCH', at(), { lock: dev().lock === false }); await refresh(); toast('Saved.') },
  unlink: d => ask('Unlink this phone?', h`<p>It stops reporting at once, and nobody watches its cameras until you link a phone again. Their settings are kept. Use this when the phone is lost or stolen. For a planned change, choose Replace.</p>`, 'Unlink', () => api.call('DELETE', `/sites/${site().id}/devices/${d.id}`), { fire: 1 }),
  'two-on': async () => {
    const r = await post('/two-step/start')
ask('Extra sign-in lock', h`<ol class="how"><li>On your own mobile, install an authenticator app, such as Google Authenticator. It is free.</li><li>In that app, tap + and scan this picture.</li><li>Type the 6 digits it shows.</li></ol>
      ${scan('lock', 'an authenticator app', `Not with the ${C.product} site app. This does not link a site phone.`, r.qr, 'QR code for the authenticator app', keyText(r.secret))}${field('code', '6-digit code', 'inputmode="numeric" autocomplete="one-time-code" required maxlength="8"')}<p class="small soft">If you lose the app, your recovery code still lets you in.</p>`, 'Switch on', v => post('/two-step/on', { code: v.code }))
  },
  'two-off': () => ask('Switch off the extra lock?', field('password', 'Your password', 'type="password" required autocomplete="current-password"'), 'Switch off', v => post('/two-step/off', { password: v.password }), { fire: 1 }),
  async devices() {
    const list = (await get('/sessions')).sessions
    sheet('Signed-in devices', h`<ul class="told">${list.map(x => h`<li style="align-items:center"><span><b>${x.device}</b><br><span class="small soft">${x.this ? 'This device' : `Last used ${ago(x.seen)}`}, signed in ${dayOf(x.since)}</span></span>${x.this ? '' : h`<button class="btn small quiet" data-do="end-session" data-id="${x.id}">Sign out</button>`}</li>`)}</ul>
      <p class="small soft">You don't know one of these? Sign it out and change your password.</p>${list.length > 1 ? h`<button class="btn quiet wide" data-do="end-others">Sign out all others</button>` : ''}`)
  },
  async 'end-session'(d) { await api.call('DELETE', '/sessions/' + d.id); await ACTIONS.devices(); await refresh(); toast('Signed out. That device no longer rings.') },
  async 'end-others'() { await post('/sessions/end-others'); await ACTIONS.devices(); await refresh(); toast('All other devices are signed out.') },
  copy: async d => { await navigator.clipboard.writeText(d.text); toast('Copied.') },
  replace: d => { const p = site().devices.find(x => x.id === d.id); sheet(`Replace ${p.name}`, h`<p>The new phone takes over the camera names, switches and alert times.</p><ol class="how"><li>Put the new phone on a charger, on the same Wi-Fi as the cameras.</li><li>Type the recorder's password here once more. It was locked for the old phone only, so nobody can copy it.</li><li>The old phone keeps watching until the new one sees a camera. Then it is signed off.</li></ol><button class="btn wide" data-do="link" data-id="${p.id}">Continue</button>`) },
  async 'site-app'(d) {
    const r = await post('/site-app')
    sheet('Put the site app on the phone', h`<ol class="how"><li>Take the Android phone that stays at the site. Connect it to the same Wi-Fi as the cameras.</li><li>Scan this picture with its camera, or send it the link.</li><li>Press <b>Download the site app</b> there and install it.</li></ol>
      ${scan('site', 'the camera of the site phone', 'It opens a page with the download.', r.qr, 'QR code with the download page', h`<div class="row"><button class="btn small quiet" data-do="copy" data-text="${r.url}">Copy link</button><a class="btn small quiet" href="https://wa.me/?text=${encodeURIComponent(`Open this on the phone that stays at the site, to get the ${C.product} site app: ${r.url}`)}" target="_blank" rel="noopener">Send by WhatsApp</a></div><p class="small">Works for one day</p>`)}
      <button class="btn wide" data-do="link" data-has="1" data-id="${d.id || ''}">It is installed</button>`)
  },
  async link(d) {
    if (S.site_app && !d.has) return ACTIONS['site-app'](d)
    const s = site(), before = new Set(s.devices.map(d => d.id)), r = await post(`/sites/${s.id}/link-code`, { replaces: d.id || '' })
    const timer = setInterval(async () => {
      try { await refresh() } catch { return }
      const now = S.sites.find(x => x.id === s.id)?.devices.find(d => !before.has(d.id))
      if (now) { clearInterval(timer); sheet('Phone linked', h`<p class="note good"><b>${now.name}</b> now belongs to ${s.name}.</p><p>${now.replaces ? now.api === 2 ? 'Next, type the recorder’s password here. As soon as the new phone sees a camera it takes over, and you get a message.' : 'Next, add the recorder on the new phone. As soon as it sees a camera it takes over, and you get a message. Then you can switch the old phone off.' : now.api === 2 ? 'Next, choose your recorder and cameras here. Nothing more to do on that phone.' : 'Next, add the recorder or cameras on that phone. They appear here by themselves.'}</p><button class="btn wide" data-do="close">Done</button>`, now.api === 2 && (() => { phoneId = now.id; location.hash = 'phone' })) }
    }, 4000)
    sheet('Link the site phone', h`<ol class="how"><li>On the phone that stays at the site, open the ${C.product} site app.</li><li>Tap <b>Scan the QR code</b>.</li><li>Scan this picture, or type the code.</li></ol>
      ${scan('site', `the ${C.product} site app`, 'On the phone that stays at the site. Not with an authenticator app.', r.qr, 'QR code with the link code', h`<p class="code">${r.code.slice(0, 4)}<br>${r.code.slice(4)}</p><p class="small">Works once, for ${r.seconds / 60} minutes</p>`)}
      <p class="note">Waiting for the phone. This changes by itself.</p>`, () => clearInterval(timer))
  },
  person(d) {
    const s = site(), c = s.contacts.find(x => x.id === d.id), last = Math.max(0, ...s.contacts.map(x => x.step))
    if (!c && !ways().length) return sheet('Only the app alarm works now', h`<p>Telegram, email and calls are not available yet. Sign in on each mobile that should ring, and switch on the alarm there.</p><button class="btn wide" data-do="push-on">Switch on alarms here</button>`)
    let made
    const v = c || { name: s.contacts.length ? '' : S.account.name, phone: s.contacts.length ? '' : S.account.phone, email: s.contacts.length ? '' : S.account.email, step: Math.min(5, last + 1), channels: ways().filter(k => k !== 'email').length ? ways().filter(k => k !== 'email') : ways() }
    const order = ['First', 'Second', 'Third', 'Fourth', 'Fifth']
    ask(c ? c.name : 'Add a person', h`${field('name', 'Name', `required maxlength="100" autocomplete="name" value="${val(v.name)}"`)}${field('phone', 'Mobile number', `type="tel" inputmode="tel" autocomplete="tel" placeholder="98765 43210" value="${val(v.phone)}"`)}
      <fieldset><legend>Reach them by</legend><div class="picks">${Object.entries(NAMES).filter(([k]) => C.live[k] || c?.channels.includes(k)).map(([k, name]) => h`<label><input type="checkbox" name="channels" value="${k}" ${v.channels.includes(k) ? raw('checked') : ''}><span>${name}${C.live[k] ? '' : h`<br><small>not available now</small>`}</span></label>`)}</div></fieldset>
      ${field('email', 'Email', `type="email" autocomplete="email" value="${val(v.email)}"`, 'Only needed for email alerts.')}
      <label class="f" for="f-step">When<select id="f-step" name="step">${order.slice(0, Math.min(5, Math.max(last + 1, v.step))).map((o, i) => h`<option value="${i + 1}" ${v.step === i + 1 ? raw('selected') : ''}>${o}${s.contacts.some(x => x.step === i + 1 && x !== c) ? `, together with ${s.contacts.filter(x => x.step === i + 1 && x !== c).map(x => x.name).join(', ')}` : ''}</option>`)}</select></label>`,
    'Save', async x => { made = await api.call(c ? 'PUT' : 'POST', `/sites/${s.id}/contacts${c ? '/' + c.id : ''}`, { name: x.name, phone: x.phone, email: x.email, step: +x.step, channels: x.all('channels') }) },
    { then: () => { const now = site().contacts.find(y => y.id === made?.id); C.telegram && now?.channels.includes('telegram') && !now.telegram ? ACTIONS.telegram(now) : toast('Saved.') }, after: c && h`${c.telegram ? h`<button class="link" data-do="telegram-off" data-id="${c.id}">Disconnect Telegram (${c.telegram_name})</button>` : ''}<button class="link" data-do="remove-person" data-id="${c.id}">Remove ${c.name}</button>` })
  },
  'finish-person': () => { const c = site().contacts.find(unheard); return C.telegram && c.channels.includes('telegram') && !c.telegram ? ACTIONS.telegram(c) : c.unsure?.length ? ACTIONS.agree(c) : ACTIONS.person(c) },
  async telegram(d) {
    const s = site(), c = s.contacts.find(x => x.id === d.id), r = await post(`/sites/${s.id}/contacts/${c.id}/telegram`)
    const timer = setInterval(async () => { try { await refresh() } catch { return } const now = S.sites.find(x => x.id === s.id)?.contacts.find(x => x.id === c.id); if (now?.telegram) { clearInterval(timer); closeSheet(); toast(`${now.telegram_name} is connected on Telegram.`) } }, 4000)
    sheet(`Connect ${c.name} on Telegram`, h`<ol class="how"><li>${c.name} opens this link on their own phone. The free Telegram app must be on it.</li><li>They press Start. That is all.</li></ol>${scan('site', `the camera of ${c.name}'s own mobile`, 'Telegram then opens by itself.', r.qr, 'QR code with the Telegram link', h`<div class="row"><a class="btn" href="${r.url}" target="_blank" rel="noopener">Open on this phone</a><button class="btn quiet" data-do="copy" data-text="${r.url}">Copy link</button><a class="btn quiet" href="https://wa.me/?text=${encodeURIComponent(`Press this link and then Start, to get alerts from ${s.name} on Telegram: ${r.url}`)}" target="_blank" rel="noopener">Send by WhatsApp</a></div>`)}<p class="small soft">The link is only for ${c.name} and works for one person.</p>`, () => clearInterval(timer))
  },
  agree: async d => { const c = site().contacts.find(x => x.id === d.id); await api.call('PUT', `/sites/${site().id}/contacts/${c.id}`, { name: c.name, phone: c.phone, email: c.email, step: c.step, channels: c.channels }); await refresh(); toast(`${c.name} is confirmed.`) },
  'telegram-off': async d => { await api.call('DELETE', `/sites/${site().id}/contacts/${d.id}/telegram`); closeSheet(); await refresh(); toast('Disconnected.') },
  async 'remove-person'(d) { await api.call('DELETE', `/sites/${site().id}/contacts/${d.id}`); closeSheet(); await refresh(); toast('Removed.') },
  'remove-camera': async d => { await api.call('DELETE', `/sites/${site().id}/cameras/${d.id}`); closeSheet(); await refresh(); toast('Removed.') },
  'plan-sheet'(d) {
    const p = C.plans.find(x => x.id === d.id)
    if (C.payments !== 'test' && p.total > 0) return ask(p.name, h`<p class="price">${rupees(p.total)}<small> for one month${p.gst ? `, with ${rupees(p.gst)} GST` : ''}</small></p><p>${n1(p.cameras, 'active camera')} and ${n1(p.alerts, 'full alert')} a month. It starts when the payment is done. What is left of your present month counts.</p><p class="small soft">You pay on Razorpay’s page by UPI or card. We never see your card. Nothing is taken by itself next month.</p>`, 'Go to payment', async () => { const r = await post('/plan', { plan: p.id }); if (r.pay) location.href = r.pay })
    ask(`Choose ${p.name}`, h`<p class="price">${rupees(p.price)}<small> a month, before GST</small></p><p>${n1(p.cameras, 'active camera')} and ${n1(p.alerts, 'full alert')} a month. It starts at once.</p><p class="note">Payment has not started yet. Nothing is charged now.</p>`, 'Start without payment', () => post('/plan', { plan: p.id }))
  },
  'rename-me': () => ask('Your name', field('name', 'Name', `required maxlength="100" value="${val(S.account.name)}"`, 'Shown when you answer an alert.'), 'Save', v => api.call('PATCH', '/me', { name: v.name })),
  password: () => ask('Change password', h`${field('old', 'Present password', 'type="password" required autocomplete="current-password"')}${field('new', 'New password', 'type="password" required minlength="10" autocomplete="new-password"', 'At least 10 characters.')}`, 'Change it', v => post('/password', { old: v.old, new: v.new })),
  'change-email': () => ask('Change your email', h`${field('email', 'New email', 'type="email" required maxlength="200" autocomplete="email"', C.codes.email ? 'We send a code to it.' : 'We can’t check it now, so type it with care. You sign in with it.')}${field('password', 'Your password', 'type="password" required autocomplete="current-password"')}`, 'Change it', v => post('/email', { email: v.email, password: v.password })),
  'confirm-email': () => ask('Confirm your email', field('password', 'Your password', 'type="password" required autocomplete="current-password"', `We send a code to ${S.account.email}.`), 'Send the code', v => post('/email', { email: S.account.email, password: v.password })),
  'change-phone': () => ask('Your mobile number', field('phone', 'Mobile number', `type="tel" inputmode="tel" required maxlength="25" autocomplete="tel" placeholder="98765 43210" value="${val(S.account.phone)}"`, C.codes.phone ? 'We send a code to it.' : 'Saved, but not checked yet.'), 'Save', v => post('/phone', { phone: v.phone })),
  'new-recovery': async () => saveCode((await post('/recovery')).recovery, 'The old code no longer works.'),
  async logout() { if (window.DEMO) return toast('Not part of the demo.'); await pushOff(true); await post('/logout'); S = null; door() },
  'delete-me': () => ask('Delete your account?', h`<p>All sites, cameras, people and alerts are deleted, and the site phones stop reporting. It cannot be undone.</p>${field('password', 'Your password', 'type="password" required autocomplete="current-password"')}`, 'Delete everything', async v => { await post('/delete-account', { password: v.password }); S = null; door() }, { fire: 1 }),
  sound: () => { siren(); setTimeout(quiet, 2500) },
  async install() { installer.prompt(); await installer.userChoice; installer = null; draw() },
  'push-on': pushStart,
  'push-off': async () => { await pushOff(); await refresh(); draw(); toast('This phone no longer rings.') },
  'stop-alarm': () => stopAlarm(),
  mode: d => door(d.id),
  reload: () => location.reload(),
}

// ------------------------------------------------------------ alarms
let audio, osc
function siren() {
  try {
    audio ??= new (window.AudioContext || window.webkitAudioContext)()
    audio.resume(); quiet()
    osc = audio.createOscillator(); const g = audio.createGain(), t = audio.currentTime
    osc.type = 'square'; g.gain.value = .35
    for (let i = 0; i < 120; i++) { osc.frequency.setValueAtTime(740, t + i); osc.frequency.linearRampToValueAtTime(1180, t + i + .5); osc.frequency.linearRampToValueAtTime(740, t + i + 1) }
    osc.connect(g).connect(audio.destination); osc.start(); osc.stop(t + 120)
  } catch {}
}
const quiet = () => { try { osc?.stop() } catch {} osc = null }
const stopAlarm = () => { quiet(); navigator.vibrate?.(0); if ($('#alarm').open) $('#alarm').close() }

const rang = a => a.id + (a.urgent_at || '')  // an alert that became urgent rings again

/** A new open alert while the app is on screen fills the screen and rings. */
function ring() {
  const open = S.alerts.filter(a => a.status === 'open' && a.type === 'detection')
  if ($('#alarm').open && !open.some(a => a.id === $('#alarm').dataset.id)) stopAlarm()
  const a = open.find(x => !seenAlarms.has(rang(x)) && S.now - (x.urgent_at || x.received) < 600)
  open.forEach(x => seenAlarms.add(rang(x)))
  if (!a) return
  const d = $('#alarm'); d.dataset.id = a.id
  d.innerHTML = h`<div class="ring">${a.photos ? h`<img src="${api.photo(a, a.lead || 0)}" alt="${title(a)} on ${a.camera}">` : ''}<div><h1 id="alarm-title">${titleAt(a)}</h1><p style="margin-top:8px">${where(a)}, ${clock(a.seen_at || a.ts, a.timezone)}</p></div>
    <button class="btn" data-do="answer" data-id="${a.id}" data-as="confirmed">I will handle this</button><button class="btn quiet" data-do="answer" data-id="${a.id}" data-as="false">False alarm</button><button class="link" data-do="stop-alarm">Only stop the sound</button></div>`
  if (!d.open) d.showModal()
  siren(); navigator.vibrate?.([600, 200, 600, 200, 600, 200, 1200])
}
$('#alarm').addEventListener('close', quiet)

const bytes = s => Uint8Array.from(atob(s.replaceAll('-', '+').replaceAll('_', '/')), c => c.charCodeAt(0))
async function subscription() { const reg = await navigator.serviceWorker?.getRegistration(); return reg?.pushManager?.getSubscription() }
async function pushStart() {
  if (window.DEMO) { pushOn = true; S.push_devices = 1; draw(); return toast('In the real app this phone now rings, also when it is closed.') }
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) throw new Error(/iPhone|iPad/.test(navigator.userAgent) ? 'First add this app to the Home Screen: tap Share, then Add to Home Screen. Open it from there.' : 'This browser cannot ring when the app is closed. Use Chrome on Android.')
  if (await Notification.requestPermission() !== 'granted') throw new Error('Notifications are blocked. Allow them for this site in the browser settings.')
  const reg = await navigator.serviceWorker.ready
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(C.push_key) })
  await post('/push', { endpoint: sub.endpoint }); pushOn = true; await refresh(); draw(); toast('This phone now rings for every alert.')
}
async function pushOff(silently) {
  if (window.DEMO) { pushOn = false; S.push_devices = 0; return }
  try { const sub = await subscription(); if (sub) { await post('/push/off', { endpoint: sub.endpoint }); await sub.unsubscribe() } } catch (e) { if (!silently) throw e }
  pushOn = false
}

// ------------------------------------------------------------ signing in
const SCENE = raw(`<svg viewBox="0 0 800 900" preserveAspectRatio="xMidYMax slice" aria-hidden="true"><defs><linearGradient id="sk" x2="0" y2="1"><stop offset="0" stop-color="#0c1d17"/><stop offset="1" stop-color="#2c5a48"/></linearGradient><linearGradient id="bm" x1="0" x2="1"><stop offset="0" stop-color="#d9efb8" stop-opacity=".55"/><stop offset="1" stop-color="#d9efb8" stop-opacity="0"/></linearGradient></defs>
<rect width="800" height="900" fill="url(#sk)"/><g class="moon"><circle cx="640" cy="440" r="64" fill="#d9efb8"/><circle cx="618" cy="428" r="56" fill="#1c3d31"/></g>
<path d="M0 640C120 560 210 600 330 560s230-60 470 10v330H0Z" fill="#1f4537"/><path d="M0 720c160-70 300-20 430-50s250-50 370-10v240H0Z" fill="#17352a"/>
<path d="M176 560 800 640v190Z" fill="url(#bm)"/><path d="M120 900V540h12v360ZM96 528l74-20 14 40-74 22Z" fill="#081410"/><circle cx="178" cy="529" r="6" fill="#e8501f"/>
<g fill="#0a1712"><path d="M0 790c200-40 560-40 800 0v110H0Z"/><path d="M412 776c6-26 26-38 58-38h86c20 0 32-6 44-18l14-14c4-10 10-16 18-14l4 10 12-2 6 12 16 10c4 8-2 14-12 14l-18 2-20 26 4 52h-16l-8-42-30 12 2 30h-16l-6-34-74-8-12 42h-18l6-54c-10 6-18 22-22 44-4 18-16 26-30 24 16-10 14-34 12-54Z"/></g><circle cx="644" cy="712" r="3" fill="#d9efb8"/>
<path d="M20 900c10-70 0-120-14-160 34 40 40 90 36 160ZM60 900c0-60 14-96 40-120-16 44-16 80-18 120ZM730 900c0-80 20-130 50-160-14 60-14 110-22 160ZM700 900c0-50-10-80-30-104 34 20 50 56 52 104Z" fill="#050d0a"/></svg>`)

const joining = () => route().startsWith('join-') ? route().slice(5) : ''
async function door(mode, note = '') {
  document.title = C.product
  const token = joining(), open = !C.invite
  let guest = ''
  if (token && !mode) { try { guest = (await post('/invited', { invite: token })).email; mode = 'signup' } catch (e) { note = e.message } }
  mode ||= open && !store.get('known') ? 'signup' : 'login'
  const mail = field('email', 'Email', `type="email" required maxlength="200" autocomplete="username" ${guest ? `readonly value="${val(guest)}"` : ''}`)
  const M = {
    login: ['Sign in', h`${mail}${field('password', 'Password', 'type="password" required autocomplete="current-password"')}<div id="step2" hidden>${field('code', '6-digit code', 'inputmode="numeric" autocomplete="one-time-code" maxlength="8"', 'From your authenticator app. Lost it? Use Forgot password with your recovery code.')}</div>`, 'Sign in', v => post('/login', v)],
    signup: [guest ? 'Welcome. Open your account' : 'Open an account', h`${field('name', 'Your name', 'required maxlength="100" autocomplete="name"')}${mail}${field('phone', 'Mobile number', 'type="tel" inputmode="tel" required maxlength="25" autocomplete="tel" placeholder="98765 43210"', C.codes.email && C.codes.phone ? 'We send a code to both your email and your mobile.' : C.codes.email ? 'We send a code to your email only.' : '')}${field('password', 'Password', 'type="password" required minlength="10" autocomplete="new-password"', 'At least 10 characters.')}`, 'Start the free trial', v => post('/signup', { ...v, invite: guest ? token : '' })],
    reset: ['New password', h`${mail}${C.codes.email || C.codes.phone ? '' : field('recovery', 'Recovery code', 'required maxlength="30" autocomplete="off" autocapitalize="characters" placeholder="ABCD-EFGH-JKLM-NPQR"', 'You saved it when you opened the account.')}${field('password', 'New password', 'type="password" required minlength="10" autocomplete="new-password"')}`, 'Set the new password', v => post('/reset', v)],
  }[mode]
  forms.door = async v => {
    let r
    try { r = await M[3](v) } catch (e) { if (e.need === 'code') { const f = $('#step2'), first = f.hidden; f.hidden = false; $('input', f).focus(); if (first) e.message = '' } throw e }
    if (joining()) history.replaceState(null, '', '/')
    store.set('known', 1); await start()
    if (r.recovery) saveCode(r.recovery, C.codes.email || C.codes.phone ? 'It gets you back in when you lose your mobile or your email.' : 'It is the only way back in if you forget your password.')
  }
  $('#app').innerHTML = h`<div class="door"><div class="scene">${SCENE}<p class="logo"><img src="${api.icon || '/icon.svg'}" alt="">${C.product}</p><div><h1>Know what is at your gate tonight</h1><p style="margin-top:10px;max-width:40ch">Your own cameras, watched all night. You are alerted when a stranger comes, or a wild animal where you need it.</p></div></div>
    <div class="form"><div><h2 style="font-size:30px">${M[0]}</h2>${note ? h`<p class="note">${note}</p>` : ''}${mode === 'signup' && !guest ? h`<p class="soft">Free to try. You set up everything yourself in about 20 minutes.</p>` : ''}<form data-form="door">${M[1]}<p class="err" role="alert"></p><button class="btn wide">${M[2]}</button></form>
    <div class="row" style="gap:0 22px">${mode !== 'login' ? h`<button class="link" data-do="mode" data-id="login">I have an account</button>` : h`${guest || open ? h`<button class="link" data-do="mode" data-id="signup">Open an account</button>` : ''}<button class="link" data-do="mode" data-id="reset">Forgot password</button>`}<a class="link" href="/demo">Look around first</a></div></div></div></div>`
}

// ------------------------------------------------------------ events
const fail = e => { if (/^(Type|Reference|Range)Error$/.test(e.name)) trouble(e); if (e.status === 401 && S) { S = null; stopAlarm(); closeSheet(); boss ? business.door('login', 'Please sign in again.') : door('login', 'Please sign in again.') } else toast(e.message) }
document.addEventListener('click', async e => {
  const b = e.target.closest('[data-do]')
  if (!b) { if (e.target === $('#sheet')) closeSheet(); return }
  if (b.disabled) return
  b.disabled = true
  try { await ACTIONS[b.dataset.do](b.dataset, b) } catch (err) { fail(err) } finally { b.disabled = false }
})
document.addEventListener('change', async e => {
  if (e.target.id === 'f-brand') { $('#f-other').hidden = e.target.value !== 'OTHER'; return }
  if (e.target.id === 'f-watch') { $('#z-stay').hidden = e.target.value !== 'stay'; return }
  if (e.target.name === 'when') { $('#hours').hidden = e.target.value === 'all'; return }
  const el = e.target.closest('[data-change=active]')
  if (!el) return
  const c = site().cameras.find(x => x.id === el.dataset.id)
  try {
    await api.call('PATCH', `/sites/${site().id}/cameras/${c.id}`, { active: el.checked }); await refresh()
    toast(el.checked ? `${c.label} is on again.` : `${c.label} is off. Nobody is told what it sees.`)
  } catch (err) { el.checked = !el.checked; fail(err) }
})
document.addEventListener('submit', async e => {
  e.preventDefault()
  const f = e.target, err = $('.err', f), btn = $('button:not([type])', f), data = new FormData(f), v = Object.fromEntries(data)
  Object.defineProperty(v, 'all', { value: k => data.getAll(k) })
  err.textContent = ''; btn.disabled = true
  try {
    const kind = f.dataset.form
    await forms[kind](v)
    if (kind === 'sheet') { closeSheet(); const then = forms.then; if (S) { await refresh(); then ? then() : toast('Saved.') } }
  } catch (x) { x.status === 401 && S ? fail(x) : err.textContent = x.message } finally { btn.disabled = false }
})
addEventListener('hashchange', () => { if (!S) { if (!boss && joining()) door(); return } const r = route(); if (r.startsWith('alert-')) { if (!$('main')) draw(); openAlert(r) } else { closeSheet(); draw(); scrollTo(0, 0) } })
addEventListener('beforeinstallprompt', e => { e.preventDefault(); installer = e })
document.addEventListener('visibilitychange', () => { if (!document.hidden && S) refresh().catch(fail) })
// Only while someone looks: the free server may sleep the rest of the time.
let reports = 0
const trouble = e => { if (!window.DEMO && S && !boss && reports++ < 5 && e) plain('POST', '/log', { text: `${e.name}: ${String(e.message).slice(0, 160)}${(/(\w+\.js):(\d+)/.exec(e.stack) || []).slice(1).join(':').replace(/^/, ' at ')}` }).catch(() => {}) }
addEventListener('error', e => trouble(e.error)); addEventListener('unhandledrejection', e => e.reason instanceof TypeError && trouble(e.reason))
setInterval(() => { if (!document.hidden && S && route() !== 'phone') refresh().catch(e => e.status && fail(e)) }, 15000)
// The page of the site phone is live: the phone is asked to answer quickly as long as somebody looks.
setInterval(async () => {
  if (document.hidden || boss || !S || route() !== 'phone' || !site()?.devices.length) return
  try {
    if (dev().api === 2 && Date.now() - nearAt > 50000) { nearAt = Date.now(); await post(`${at()}/near`) }
    await refresh()
  } catch (e) { e.status && fail(e) }
}, 4000)

async function start() {
  S = null
  if (boss) { await loadBusiness(); return refresh() }
  if (!window.DEMO && 'serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {})
  pushOn = !window.DEMO && !!(await subscription().catch(() => null)) && Notification.permission === 'granted'
  await refresh()
  if (route().startsWith('alert-')) openAlert(route())
  if (joining()) { history.replaceState(null, '', '/'); toast('You are signed in already. Sign out first to use an invitation.') }
}
(async () => {
  try { C = await get('/config') } catch (e) { $('#app').innerHTML = h`<p class="loading">${e.message} <button class="link" data-do="reload">Try again</button></p>`; return }
  try { await start() } catch (e) { e.status !== 401 ? toast(e.message) : boss ? business.door() : door() }
})()
}

'use strict'
// Sample data for /demo and for the shared preview. It answers the same calls as the server, in memory.
{
const now = () => Date.now() / 1000, T0 = now(), img = window.DEMO_IMG || { tiger: '/demo-tiger.jpg', fence: '/demo-fence.jpg', pond: '/demo-pond.jpg', trail: '/demo-trail.jpg', icon: '/icon.svg' }
const tz = 'Asia/Kolkata', site = 'demo', plans = [
  { id: 'basic', name: 'Basic', price: 299, cameras: 4, alerts: 30, for: 'A home, a shop or a parked truck' },
  { id: 'intermediate', name: 'Intermediate', price: 799, cameras: 10, alerts: 100, for: 'A farmhouse or a small resort' },
  { id: 'advance', name: 'Advance', price: 2999, cameras: 30, alerts: 300, for: 'A large resort or a truck yard' }]
const cam = (id, label, more) => ({ id, name: `Camera ${id.split('c')[1]}`, recorder: 'r1', channel: +id.split('c')[1] || 0, state: 'live', label, active: true, over_plan: false, animals: true, people: true, start: 0, end: 0, online: true, on: true, muted: 0, photo_at: T0, since: T0, phone_online: true, ...more })
const msg = (name, channel, status = 'test', round = 1, step = 1) => ({ name, channel, status, round, step, at: T0, error: '' })
const alert = (n, ago, more) => ({ id: 'alert-' + String(n).padStart(24, '0'), kind: 'alert', type: 'detection', ts: T0 - ago, received: T0 - ago, site, site_name: 'Teak Grove Resort', timezone: tz, camera: '', species: '', text: '', confidence: .8, photos: 0, repeats: 0, test: false, late: false, status: 'confirmed', messages: [], push: 2, closed_by: 'Asha', closed_at: T0 - ago + 40, ...more })
const all = (a, b) => [msg(a, 'telegram', 'sent'), msg(a, 'email', 'sent'), ...(b ? [msg(b, 'telegram', 'cancelled', 1, 2)] : [])]
const phone = (id, name, more) => ({ id, name, api: 2, version: '0.3', last_seen: T0 - 40, battery: 96, charging: true, temp_c: 34, online: true, watching: true, sharp: true, alarm_here: false, public_key: 'demo', waiting: false, error: '', problems: [], found: [{ host: '192.168.0.11', brand: 'CP_PLUS', name: '', channels: 4 }], recorders: [], commands: [], free_mb: 5200, wifi_dbm: -74, network: 'wifi', since_start: 260000, phone: { model: 'realme P1 5G' }, locked: true, can: ['zones'], ...more })
const S = {
  account: { name: 'Asha Demo', email: 'asha@example.com', plan: 'intermediate', trial: true, two_step: false, phone: '+91 55500 10001', phone_ok: true, email_ok: true }, usage: { alerts: 12, cameras: 3 }, push_devices: 2, site_app: true, guide_url: '',
  sites: [{ id: site, name: 'Teak Grove Resort', timezone: tz, paused_until: 0, tested: T0 - 260000,
    contacts: [{ id: 'a', name: 'Asha', phone: '+91 55500 10001', email: '', step: 1, channels: ['telegram', 'email'], telegram: 1, telegram_name: 'Asha' }, { id: 'b', name: 'Night guard', phone: '+91 55500 10002', email: '', step: 1, channels: ['telegram'], telegram: 3, telegram_name: 'Night guard' }, { id: 'c', name: 'Manager', phone: '+91 55500 10003', email: '', step: 2, channels: ['telegram'] }],
    devices: [phone('d', 'Reception phone', { battery: 84, charging: false, problems: [{ key: 'power', level: 'bad', since: T0 - 300, text: 'The charger is unplugged or has no power. Battery 84%.' }, { key: 'wifi', level: 'warn', since: T0 - 1900, text: 'The Wi-Fi signal is weak. Move the phone closer to the router.' }], recorders: [{ id: 'r1', host: '192.168.0.11', brand: 'CP_PLUS', needs_login: false, state: 'ok', channels: [1, 2, 3, 4, 5, 6] }], found: [{ host: '192.168.0.11', brand: 'CP_PLUS' }, { host: '192.168.0.40', brand: 'HIKVISION', name: 'Parking', channels: 8 }], commands: [{ id: 'q', type: 'test_detection', recorder: '', ts: T0 - 7200, at: T0 - 7190, status: 'done', text: 'Passed. Tiger found, 91% sure.' }] })],
    cameras: [cam('d-c1', 'Fence line', { zones: [{ id: 'z1', name: 'the fence gate', watch: 'stay', points: [[.3, .3], [.68, .3], [.72, .95], [.26, .95]], start: 1320, end: 360, seconds: 30 }] }), cam('d-c2', 'Water hole', { people: false }), cam('d-c3', 'East trail', { start: 1140, end: 360 }), cam('d-c4', 'Kitchen yard', { active: false, photo_at: 0, muted: 9 })] }],
  alerts: [
    alert(1, 95, { species: 'person', zone: 'z1', watch: 'stay', text: 'Someone has been at the fence gate for 30 seconds', camera: 'Fence line', photos: 1, status: 'open', confidence: .93, repeats: 2, closed_by: '', messages: [...all('Asha'), msg('Night guard', 'telegram', 'sent')] }),
    alert(2, 9400, { species: 'tiger', camera: 'East trail', photos: 1, messages: all('Asha') }),
    alert(3, 31000, { species: 'sloth_bear', camera: 'Water hole', messages: all('Asha', 'Manager'), closed_by: 'Night guard' }),
    alert(4, 52000, { type: 'health', status: 'info', text: 'Reception phone is back online. The site is being watched again.' }),
    alert(5, 53900, { type: 'health', status: 'info', text: 'No word from Reception phone for 66 minutes. The site is not being watched. Check its power and internet.' }),
    alert(6, 98000, { species: 'leopard', camera: 'Fence line', status: 'false', messages: all('Asha', 'Manager') }),
    alert(7, 181000, { species: 'leopard', camera: 'Water hole', messages: all('Asha', 'Manager'), closed_by: 'Manager', closed_at: T0 - 180880 }),
    alert(8, 260000, { species: 'person', camera: 'Test camera', test: true, confidence: null, messages: all('Asha') })],
}
const PERSON = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 480"><rect width="640" height="480" fill="#2b332f"/><path d="M0 300h640v180H0z" fill="#3c4641"/><g fill="#1b211e"><path d="M40 90h200v230H40z"/><path d="M270 130h6v190h-6zM330 130h6v190h-6zM390 130h6v190h-6zM510 130h6v190h-6zM570 130h6v190h-6zM260 160h380v5H260zM260 250h380v5H260z"/></g><path d="M70 120h50v60H70zM150 120h50v60h-50z" fill="#4b574f"/><g fill="#0c100e"><circle cx="452" cy="182" r="21"/><path d="M426 210q26-14 52 0l10 78-14 4-4-30-2 62 8 92h-22l-10-80-12 80h-22l10-92-2-62-6 34-14-4z"/></g><path d="M484 284h40v30h-40z" fill="#0c100e"/><rect x="400" y="148" width="132" height="278" fill="none" stroke="#e8501f" stroke-width="4"/><path d="M400 120h104v28H400z" fill="#e8501f"/><g font-family="sans-serif" fill="#fff"><text x="409" y="141" font-size="20">Person</text><text x="18" y="462" font-size="18" opacity=".8">Sample drawing, not a photo</text></g></svg>')
const PICS = { 'd-c1': 'fence', 'd-c2': 'pond', 'd-c3': 'trail' }
let next = 100, sessions = [{ id: 'a', device: 'Chrome on Android', since: T0 - 400000, seen: T0, this: true }, { id: 'b', device: 'Edge on Windows', since: T0 - 900000, seen: T0 - 90000, this: false }]
const need = (ok, text) => { if (!ok) throw Object.assign(new Error(text), { status: 422 }) }
const active = () => S.sites.flatMap(s => s.cameras).filter(c => c.active).length
const limit = () => plans.find(p => p.id === S.account.plan)
let proved = 0
const dev = (s, id) => s.devices.find(d => d.id === id), later = (d, b = {}) => { Object.assign(d, b, { waiting: true }); setTimeout(() => { d.waiting = false }, 3000) }
const SECURE = /^(DELETE \/sites\/\w+(\/devices\/\w+(\/recorders\/\w+)?)?|POST \/(sites\/\w+\/link-code|sites\/\w+\/devices\/\w+\/recorders|password|email|phone|two-step\/(start|off)|delete-account))$/
const ask = () => { throw Object.assign(new Error('Please type the codes we sent you.'), { status: 403, need: 'verify', ticket: 'demo', to: { email: 'a•••@example.com', phone: '•••• 0001' }, failed: {}, recovery: true, two_of: false, sample: 'Demo: nothing was sent. Type any 6 digits in both.' }) }
const routes = [
  ['POST', /^\/verify$/, b => { const n = [b.email, b.phone].filter(x => /^\d{6}$/.test(x)).length; need(n === 2 || n === 1 && b.recovery, 'Type 6 digits for every code.'); proved = now(); return b.recovery ? { recovery: 'DEMO-CODE-ONLY-HERE' } : {} }],
  ['POST', /^\/verify\/again$/, () => ({ failed: {} })],
  ['POST', /^\/site-app$/, () => ({ url: 'https://example.com/get/demo', qr: img.icon })],
  ['POST', /^\/recovery$/, () => ({ recovery: 'DEMO-CODE-ONLY-HERE' })],
  ['POST', /^\/email$/, b => { S.account.email = b.email }],
  ['POST', /^\/phone$/, b => { S.account.phone = b.phone }],
  ['GET', /^\/config$/, () => ({ product: 'WatchDog', plans, invite: false, admin_setup: false, pauses: [30, 120, 480], payments: 'test', telegram: 'demo_bot', codes_by: '', business: {}, live: { telegram: true, call: false, whatsapp: false, sms: false, email: true }, push_key: '', app_first: 60, confirm: 90, retention: 30, codes: { email: true, phone: true } })],
  ['GET', /^\/state$/, () => ({ ...S, now: now(), plan: limit(), billing: { state: 'test', until: 0 }, payments: [], usage: { ...S.usage, cameras: active() } })],
  ['GET', /^\/alerts\?/, () => ({ alerts: [] })],
  ['GET', /^\/alerts\/(.+)$/, (_, id) => S.alerts.find(a => a.id === id)],
  ['POST', /^\/alerts\/(.+)$/, (b, id) => Object.assign(S.alerts.find(a => a.id === id), { status: b.answer, closed_by: S.account.name, closed_at: now() })],
  ['POST', /^\/plan$/, b => { const p = plans.find(x => x.id === b.plan), n = active(); need(n <= p.cameras, `${p.name} covers ${p.cameras} active cameras and you have ${n}. Switch off ${n - p.cameras} first.`); Object.assign(S.account, { plan: b.plan, trial: false }) }],
  ['PATCH', /^\/me$/, b => { S.account.name = b.name }],
  ['POST', /^\/sites$/, b => { const id = 's' + next++; S.sites.push({ id, name: b.name, timezone: tz, paused_until: 0, contacts: [], devices: [], cameras: [] }); return { id } }],
  ['PATCH', /^\/sites\/(\w+)$/, (b, s) => { if (b.name) s.name = b.name; if (b.no_zones) s.no_zones = true; if ('pause' in b) s.paused_until = b.pause ? now() + b.pause * 60 : 0 }],
  ['DELETE', /^\/sites\/(\w+)$/, (_, s) => { S.sites = S.sites.filter(x => x !== s) }],
  ['POST', /^\/sites\/(\w+)\/link-code$/, (b, s) => { setTimeout(() => { if (b?.replaces) { const o = s.devices.find(d => d.id === b.replaces); o.name = 'New phone'; return } s.devices.push(phone('p' + next++, 'Spare phone', { last_seen: now() })) }, 6000); return { code: '48210375', seconds: 900, qr: img.icon } }],
  ['POST', /^\/sites\/(\w+)\/test-alert$/, (_, s) => { need(s.contacts.length || S.push_devices, 'Add a person to alert first, or switch on alarms on this phone.'); s.tested = now(); S.alerts.unshift(alert(next++, 0, { site: s.id, site_name: s.name, ts: now(), received: now(), species: 'person', camera: 'Test camera', test: true, status: 'open', closed_by: '', confidence: null, messages: s.contacts.filter(c => c.step === s.contacts[0].step).flatMap(c => c.channels.map(x => msg(c.name, x))) })) }],
  ['DELETE', /^\/sites\/(\w+)\/devices\/(\w+)$/, (_, s, id) => { s.devices = s.devices.filter(d => d.id !== id); s.cameras.forEach(c => { if (c.id.startsWith(id + '-')) c.lost = true }) }],
  ['PATCH', /^\/sites\/(\w+)\/devices\/(\w+)$/, (b, s, id) => later(dev(s, id), b)],
  ['POST', /^\/sites\/(\w+)\/devices\/(\w+)\/near$/, () => {}],
  ['POST', /^\/sites\/(\w+)\/devices\/(\w+)\/recorders$/, (b, s, id) => { const d = dev(s, id), r = d.recorders.find(r => r.id === b.id); r ? Object.assign(r, { host: b.host, brand: b.brand }) : d.recorders.push({ id: 'r' + next++, host: b.host, brand: b.brand, needs_login: false, state: 'checking', channels: [] }); later(d); setTimeout(() => d.recorders.forEach(r => Object.assign(r, { state: 'ok', channels: r.channels.length ? r.channels : [1, 2, 3, 4] })), 3000) }],
  ['DELETE', /^\/sites\/(\w+)\/devices\/(\w+)\/recorders\/(\w+)$/, (_, s, id, rid) => { const d = dev(s, id); d.recorders = d.recorders.filter(r => r.id !== rid); s.cameras = s.cameras.filter(c => c.recorder !== rid); later(d) }],
  ['POST', /^\/sites\/(\w+)\/devices\/(\w+)\/cameras$/, (b, s, id) => { for (const n of b.recorder ? b.channels : [0]) if (!s.cameras.some(c => c.recorder === b.recorder && c.channel === n)) s.cameras.push(cam(`${id}-${next++}`, n ? `Camera ${n}` : 'Phone camera', { recorder: b.recorder, channel: n, photo_at: 0, active: active() < limit().cameras })); later(dev(s, id)) }],
  ['POST', /^\/sites\/(\w+)\/devices\/(\w+)\/commands$/, (b, s, id) => { const d = dev(s, id), c = { id: 'q' + next++, type: b.type, recorder: '', ts: now(), status: 'waiting', text: '' }; d.commands.push(c); setTimeout(() => Object.assign(c, { status: 'done', at: now(), text: { search: 'Found 2.', test_detection: 'Passed. Tiger found, 91% sure.', photo: 'Sent.' }[b.type] || 'Done.' }), 3000) }],
  ['PATCH', /^\/sites\/(\w+)\/cameras\/([\w-]+)$/, (b, s, id) => { const c = s.cameras.find(x => x.id === id); need(!b.active || active() < limit().cameras, `Your ${limit().name} plan covers ${limit().cameras} active cameras. Switch another one off, or choose a bigger plan.`); need((b.animals ?? c.animals) || (b.people ?? c.people), 'Choose animals, people or both. To stop all alerts, switch the camera off.'); Object.assign(c, b, { muted: 0 }) }],
  ['DELETE', /^\/sites\/(\w+)\/cameras\/([\w-]+)$/, (_, s, id) => { s.cameras = s.cameras.filter(c => c.id !== id) }],
  ['POST', /^\/sites\/(\w+)\/contacts$/, (b, s) => person(s, b, 'p' + next++)],
  ['PUT', /^\/sites\/(\w+)\/contacts\/(\w+)$/, (b, s, id) => person(s, b, id)],
  ['DELETE', /^\/sites\/(\w+)\/contacts\/(\w+)$/, (_, s, id) => { s.contacts = s.contacts.filter(c => c.id !== id) }],
  ['POST', /^\/sites\/(\w+)\/contacts\/(\w+)\/telegram$/, (_, s, id) => { setTimeout(() => Object.assign(s.contacts.find(c => c.id === id), { telegram: 2, telegram_name: 'Manager' }), 5000); return { url: 'https://t.me/', qr: img.icon } }],
  ['DELETE', /^\/sites\/(\w+)\/contacts\/(\w+)\/telegram$/, (_, s, id) => { Object.assign(s.contacts.find(c => c.id === id), { telegram: '', telegram_name: '' }) }],
  ...business(),
  ['GET', /^\/sessions$/, () => ({ sessions })],
  ['POST', /^\/sessions\/end-others$/, () => { sessions = sessions.filter(x => x.this) }],
  ['DELETE', /^\/sessions\/(\w+)$/, (_, id) => { sessions = sessions.filter(x => x.id !== id) }],
  ['POST', /^\/two-step\/start$/, () => ({ secret: 'SAMPLEKEYONLYFORDEMO', qr: img.icon })],
  ['POST', /^\/two-step\/on$/, () => { S.account.two_step = true }],
  ['POST', /^\/two-step\/off$/, () => { S.account.two_step = false }],
  ['POST', /^\/password$|^\/push/, () => {}],
]
/** Our own area, only in the preview that is made for us: real answers of the server about made-up customers. */
function business() {
  const B = window.DEMO_STAFF
  if (!B) return []
  const admin = { name: 'asha.office', email: 'office@example.com', phone: '', created: T0 - 900000 }
  const one = id => B.customers.find(c => c.id === id), deed = (what, about = '') => Object.values(B.report).forEach(r => r.deeds.unshift({ what, about, by: 'asha.office', ts: now() }))
  return [
    ['GET', /^\/admin\/state$/, () => ({ now: now(), admin: true, ready: { open: true, email: false, site_app: false, telegram: B.settings.live.telegram, phone_codes: false }, account: admin, sessions: [{ id: 'a', device: 'Chrome on Windows', since: T0 - 3000, seen: T0, this: true }] })],
    ['PATCH', /^\/admin\/me$/, b => { Object.assign(admin, b) }],
    ['POST', /^\/admin\/recovery$/, () => ({ recovery: 'DEMO-CODE-ONLY-HERE' })],
    ['POST', /^\/admin\/authenticator$/, b => b.secret ? {} : { secret: 'SAMPLEKEYONLYFORDEMO', qr: img.icon }],
    ['POST', /^\/admin\/(begin|new-phone)$/, b => b.secret ? { recovery: 'DEMO-CODE-ONLY-HERE' } : { secret: 'SAMPLEKEYONLYFORDEMO', qr: img.icon }],
    ['POST', /^\/admin\/(login|create|new-password|password|logout)$/, () => {}],
    ['GET', /^\/invites$/, () => ({ invites: [] })],
    ['GET', /^\/business$/, () => B.settings],
    ['PUT', /^\/business$/, b => { for (const [k, v] of Object.entries(b.values)) { if (k in B.settings.keys) B.settings.keys[k] = { set: !!v, at: now() }; else B.settings.values[k] = v } B.settings.live.telegram = B.settings.keys.telegram_token.set; deed('settings'); return B.settings }],
    ['POST', /^\/business\/test$/, () => ({ said: 'Demo: nothing was sent.' })],
    ['POST', /^\/business\/summary-key$/, b => { B.settings.summary = b.on ? now() : 0; return { key: 'demo-key-that-opens-nothing' } }],
    ['GET', /^\/business\/report\?days=(\d+)$/, (_, n) => B.report[n]],
    ['GET', /^\/business\/logs$/, () => B.logs],
    ['GET', /^\/business\/customers$/, () => ({ customers: B.customers })],
    ['GET', /^\/business\/customers\/(\w+)$/, (_, id) => ({ ...B.customer[id], plan: one(id).plan, suspended: one(id).suspended ? now() : 0 })],
    ['POST', /^\/business\/customers\/(\w+)$/, (b, id) => { const c = one(id); if (b.what === 'pause') c.suspended = true; if (b.what === 'resume') c.suspended = false; if (b.what === 'plan') c.plan = b.value; if (b.what === 'delete') { need(b.value === c.email, "Type the customer's email address exactly, to be sure."); B.customers = B.customers.filter(x => x !== c) } deed(b.what, c.email) }],
  ]
}
function person(s, b, id) {
  need(b.channels.length, 'Choose at least one way to reach them.'); need(!b.channels.some(c => c !== 'email' && c !== 'telegram') || b.phone.replace(/\D/g, '').length >= 10, 'Please enter a 10-digit mobile number, or one that starts with + and the country code.')
  const old = s.contacts.find(c => c.id === id)
  s.contacts = [...s.contacts.filter(c => c.id !== id), { ...b, id, telegram: old?.telegram, telegram_name: old?.telegram_name }].sort((x, y) => x.step - y.step)
}
window.DEMO = {
  icon: img.icon, seal: async () => 'demo',
  photo: a => a.species === 'person' ? PERSON : img.tiger, still: (s, c) => img[PICS[c.id]] || img.fence,
  async call(method, path, body) {
    await new Promise(r => setTimeout(r, 120))
    if ((SECURE.test(`${method} ${path}`) || body?.watching === false) && now() - proved > 600) ask()
    for (const [m, re, run] of routes) {
      const hit = m === method && re.exec(path)
      if (!hit) continue
      const args = hit.slice(1)
      if (path.startsWith('/sites/')) args[0] = S.sites.find(s => s.id === args[0])
      return structuredClone(run(body, ...args) ?? {})
    }
    throw Object.assign(new Error('Not part of the demo.'), { status: 400 })
  },
}
}

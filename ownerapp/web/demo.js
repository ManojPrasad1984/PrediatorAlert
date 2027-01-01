'use strict'
// Sample data for /demo and for the shared preview. It answers the same calls as the server, in memory.
{
const now = () => Date.now() / 1000, T0 = now(), img = window.DEMO_IMG || { tiger: '/demo-tiger.jpg', fence: '/demo-fence.jpg', pond: '/demo-pond.jpg', trail: '/demo-trail.jpg', icon: '/icon.svg' }
const tz = 'Asia/Kolkata', site = 'demo', plans = [
  { id: 'basic', name: 'Basic', price: 299, cameras: 4, alerts: 30, for: 'A home, a shop or a parked truck' },
  { id: 'intermediate', name: 'Intermediate', price: 799, cameras: 10, alerts: 100, for: 'A farmhouse or a small resort' },
  { id: 'advance', name: 'Advance', price: 2999, cameras: 30, alerts: 300, for: 'A large resort or a truck yard' }]
const cam = (id, label, more) => ({ id, name: `Camera ${id.slice(1)}`, label, active: true, over_plan: false, animals: true, people: true, start: 0, end: 0, online: true, on: true, muted: 0, photo_at: T0, since: T0, phone_online: true, ...more })
const msg = (name, channel, status = 'test', round = 1, step = 1) => ({ name, channel, status, round, step, at: T0, error: '' })
const alert = (n, ago, more) => ({ id: 'alert-' + String(n).padStart(24, '0'), kind: 'alert', type: 'detection', ts: T0 - ago, received: T0 - ago, site, site_name: 'Teak Grove Resort', timezone: tz, camera: '', species: '', text: '', confidence: .8, photos: 0, repeats: 0, test: false, late: false, status: 'confirmed', messages: [], push: 2, closed_by: 'Asha', closed_at: T0 - ago + 40, ...more })
const all = (a, b) => ['call', 'whatsapp', 'sms'].flatMap(c => [msg(a, c), ...(b ? [msg(b, c, 'cancelled', 1, 2)] : [])])
const S = {
  account: { name: 'Asha Demo', email: 'asha@example.com', plan: 'intermediate', trial: true, two_step: false, staff: false, phone: '+91 55500 10001', phone_ok: true, email_ok: true }, needs_setup: false, usage: { alerts: 12, cameras: 3 }, push_devices: 2,
  sites: [{ id: site, name: 'Teak Grove Resort', timezone: tz, paused_until: 0,
    contacts: [{ id: 'a', name: 'Asha', phone: '+91 55500 10001', email: '', step: 1, channels: ['call', 'whatsapp', 'sms'] }, { id: 'b', name: 'Night guard', phone: '+91 55500 10002', email: '', step: 1, channels: ['call'] }, { id: 'c', name: 'Manager', phone: '+91 55500 10003', email: '', step: 2, channels: ['call', 'whatsapp'] }],
    devices: [{ id: 'd', name: 'Reception phone', version: '0.1', last_seen: T0 - 540, battery: 96, charging: true, temp_c: 34, online: true }],
    cameras: [cam('c1', 'Fence line'), cam('c2', 'Water hole', { people: false }), cam('c3', 'East trail', { start: 1140, end: 360 }), cam('c4', 'Kitchen yard', { active: false, photo_at: 0, muted: 9 })] }],
  alerts: [
    alert(1, 95, { species: 'tiger', camera: 'Fence line', photos: 1, status: 'open', confidence: .93, repeats: 2, closed_by: '', messages: [...all('Asha'), msg('Night guard', 'call')] }),
    alert(2, 9400, { species: 'person', camera: 'East trail', photos: 0, messages: [] }),
    alert(3, 31000, { species: 'sloth_bear', camera: 'Water hole', messages: all('Asha', 'Manager'), closed_by: 'Night guard' }),
    alert(4, 52000, { type: 'health', status: 'info', text: 'Reception phone is back online. The site is being watched again.' }),
    alert(5, 53900, { type: 'health', status: 'info', text: 'No word from Reception phone for 66 minutes. The site is not being watched. Check its power and internet.' }),
    alert(6, 98000, { species: 'leopard', camera: 'Fence line', status: 'false', messages: all('Asha', 'Manager') }),
    alert(7, 181000, { species: 'leopard', camera: 'Water hole', messages: all('Asha', 'Manager'), closed_by: 'Manager', closed_at: T0 - 180880 }),
    alert(8, 260000, { species: 'leopard', camera: 'Test camera', test: true, confidence: null, messages: all('Asha') })],
}
const PICS = { c1: 'fence', c2: 'pond', c3: 'trail' }
let next = 100, sessions = [{ id: 'a', device: 'Chrome on Android', since: T0 - 400000, seen: T0, this: true }, { id: 'b', device: 'Edge on Windows', since: T0 - 900000, seen: T0 - 90000, this: false }]
const need = (ok, text) => { if (!ok) throw Object.assign(new Error(text), { status: 422 }) }
const active = () => S.sites.flatMap(s => s.cameras).filter(c => c.active).length
const limit = () => plans.find(p => p.id === S.account.plan)
let proved = 0
const SECURE = /^(DELETE \/sites\/\w+(\/devices\/\w+)?|POST \/(sites\/\w+\/link-code|password|email|phone|two-step\/(start|off)|delete-account))$/
const ask = () => { throw Object.assign(new Error('Please type the codes we sent you.'), { status: 403, need: 'verify', ticket: 'demo', to: { email: 'a•••@example.com', phone: '•••• 0001' }, failed: {}, recovery: true, two_of: false, sample: 'Demo: nothing was sent. Type any 6 digits in both.' }) }
const routes = [
  ['POST', /^\/verify$/, b => { const n = [b.email, b.phone].filter(x => /^\d{6}$/.test(x)).length; need(n === 2 || n === 1 && b.recovery, 'Type 6 digits for every code.'); proved = now(); return b.recovery ? { recovery: 'DEMO-CODE-ONLY-HERE' } : {} }],
  ['POST', /^\/verify\/again$/, () => ({ failed: {} })],
  ['POST', /^\/email$/, b => { S.account.email = b.email }],
  ['POST', /^\/phone$/, b => { S.account.phone = b.phone }],
  ['GET', /^\/config$/, () => ({ product: 'WatchDog', plans, invite: false, setup: false, pauses: [30, 120, 480], payments: 'test', live: { call: false, whatsapp: false, sms: false, email: false }, push_key: '', app_first: 60, confirm: 90, retention: 30, site_app_url: '', codes: { email: true, phone: true } })],
  ['GET', /^\/state$/, () => ({ ...S, now: now(), usage: { ...S.usage, cameras: active() } })],
  ['GET', /^\/alerts\?/, () => ({ alerts: [] })],
  ['GET', /^\/alerts\/(.+)$/, (_, id) => S.alerts.find(a => a.id === id)],
  ['POST', /^\/alerts\/(.+)$/, (b, id) => Object.assign(S.alerts.find(a => a.id === id), { status: b.answer, closed_by: S.account.name, closed_at: now() })],
  ['POST', /^\/plan$/, b => { const p = plans.find(x => x.id === b.plan), n = active(); need(n <= p.cameras, `${p.name} covers ${p.cameras} active cameras and you have ${n}. Switch off ${n - p.cameras} first.`); Object.assign(S.account, { plan: b.plan, trial: false }) }],
  ['PATCH', /^\/me$/, b => { S.account.name = b.name }],
  ['POST', /^\/sites$/, b => { const id = 's' + next++; S.sites.push({ id, name: b.name, timezone: tz, paused_until: 0, contacts: [], devices: [], cameras: [] }); return { id } }],
  ['PATCH', /^\/sites\/(\w+)$/, (b, s) => { if (b.name) s.name = b.name; if ('pause' in b) s.paused_until = b.pause ? now() + b.pause * 60 : 0 }],
  ['DELETE', /^\/sites\/(\w+)$/, (_, s) => { S.sites = S.sites.filter(x => x !== s) }],
  ['POST', /^\/sites\/(\w+)\/link-code$/, (b, s) => { setTimeout(() => { if (b?.replaces) { const o = s.devices.find(d => d.id === b.replaces); o.name = 'New phone'; o.id = 'd' + next++; return } s.devices.push({ id: 'd' + next, name: 'Spare phone', version: '0.1', last_seen: now(), battery: 82, charging: true, online: true }); s.cameras.push(cam('c' + next, 'Camera ' + next, { photo_at: 0, active: active() < limit().cameras })); next++ }, 6000); return { code: '48210375', seconds: 900, qr: img.icon } }],
  ['POST', /^\/sites\/(\w+)\/test-alert$/, (_, s) => { need(s.contacts.length || S.push_devices, 'Add a person to alert first, or switch on alarms on this phone.'); S.alerts.unshift(alert(next++, 0, { site: s.id, site_name: s.name, ts: now(), received: now(), species: 'leopard', camera: 'Test camera', test: true, status: 'open', closed_by: '', confidence: null, messages: s.contacts.filter(c => c.step === s.contacts[0].step).flatMap(c => c.channels.map(x => msg(c.name, x))) })) }],
  ['DELETE', /^\/sites\/(\w+)\/devices\/(\w+)$/, (_, s, id) => { s.devices = s.devices.filter(d => d.id !== id); s.cameras = [] }],
  ['PATCH', /^\/sites\/(\w+)\/cameras\/(\w+)$/, (b, s, id) => { const c = s.cameras.find(x => x.id === id); need(!b.active || active() < limit().cameras, `Your ${limit().name} plan covers ${limit().cameras} active cameras. Switch another one off, or choose a bigger plan.`); need((b.animals ?? c.animals) || (b.people ?? c.people), 'Choose animals, people or both. To stop all alerts, switch the camera off.'); Object.assign(c, b, { muted: 0 }) }],
  ['DELETE', /^\/sites\/(\w+)\/cameras\/(\w+)$/, (_, s, id) => { s.cameras = s.cameras.filter(c => c.id !== id) }],
  ['POST', /^\/sites\/(\w+)\/contacts$/, (b, s) => person(s, b, 'p' + next++)],
  ['PUT', /^\/sites\/(\w+)\/contacts\/(\w+)$/, (b, s, id) => person(s, b, id)],
  ['DELETE', /^\/sites\/(\w+)\/contacts\/(\w+)$/, (_, s, id) => { s.contacts = s.contacts.filter(c => c.id !== id) }],
  ['GET', /^\/sessions$/, () => ({ sessions })],
  ['POST', /^\/sessions\/end-others$/, () => { sessions = sessions.filter(x => x.this) }],
  ['DELETE', /^\/sessions\/(\w+)$/, (_, id) => { sessions = sessions.filter(x => x.id !== id) }],
  ['POST', /^\/two-step\/start$/, () => ({ secret: 'SAMPLEKEYONLYFORDEMO', qr: img.icon })],
  ['POST', /^\/two-step\/on$/, () => { S.account.two_step = true }],
  ['POST', /^\/two-step\/off$/, () => { S.account.two_step = false }],
  ['POST', /^\/password$|^\/push/, () => {}],
]
function person(s, b, id) {
  need(b.channels.length, 'Choose at least one way to reach them.'); need(!b.channels.some(c => c !== 'email') || b.phone.replace(/\D/g, '').length >= 10, 'Please enter a 10-digit mobile number, or one that starts with + and the country code.')
  s.contacts = [...s.contacts.filter(c => c.id !== id), { ...b, id }].sort((x, y) => x.step - y.step)
}
window.DEMO = {
  icon: img.icon,
  photo: () => img.tiger, still: (s, c) => img[PICS[c.id]] || img.fence,
  async call(method, path, body) {
    await new Promise(r => setTimeout(r, 120))
    if (SECURE.test(`${method} ${path}`) && now() - proved > 600) ask()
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

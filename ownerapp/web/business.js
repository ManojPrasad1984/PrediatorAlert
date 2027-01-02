'use strict'
// The admin's page: sign-in, profile, reports, customers, app health and settings. Loaded only at /admin; the server checks every call.
window.Business = t => {
const { h, raw, $, get, post, call, ask, sheet, closeSheet, field, val, toast, n1, rupees, ago, clock, dayOf, ACTIONS, draw, forms, route, scan, refresh, face, saveCode } = t
const NAV = [['overview', 'Overview', 'biz'], ['customers', 'Customers', 'people'], ['health', 'App health', 'check'], ['settings', 'Settings', 'gear']]
const LOAD = { overview: () => get('/business/report?days=' + days), customers: () => get('/business/customers'), health: () => get('/business/logs'), settings: () => get('/business') }
let made, tab = 'overview', days = 30, metric = 'alerts', search = '', show = 'all', data = {}, busy = '', problem = null, loadedAt = {}

async function load(what = tab, force) {
  if (busy === what || problem && !force) return
  busy = what; problem = null
  try { data[what] = await LOAD[what](); loadedAt[what] = Date.now() } catch (e) { problem = e }
  busy = ''
  if (problem?.status === 401) { const e = problem; problem = null; data = {}; return ACTIONS['admin-out'](e) }
  draw()
}
const plan = id => t.plans().find(p => p.id === id)?.name || id
const date = ts => new Date(ts * 1000).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })
const fact = (name, value, bad, note) => h`<div class="fact ${bad ? 'bad' : ''}"><small>${name}</small><b>${value}</b>${note ? h`<small>${note}</small>` : ''}</div>`
const btn = (act, text, id = '', cls = 'quiet') => h`<button class="btn small ${cls}" data-do="${act}" data-id="${id}" data-key="${act}-${id}">${text}</button>`
const line = (title, text, ...btns) => h`<div><div><h3>${title}</h3>${text ? h`<p class="small soft">${text}</p>` : ''}</div><div class="row">${btns}</div></div>`
const chips = (label, act, now, list) => h`<div class="filters wide-scroll" role="group" aria-label="${label}">${list.map(([id, name]) => h`<button class="chip" data-do="${act}" data-id="${id}" data-key="${act}-${id}" aria-pressed="${String(now) === String(id)}">${name}</button>`)}</div>`

// ------------------------------------------------------------ reports
const METRICS = {
  alerts: ['Alerts', n => n1(n, 'alert')], false: ['False alarms', n => n1(n, 'false alarm')], unanswered: ['Not answered', n => `${n} not answered`],
  down_hours: ['Hours without watch', n => `${n} hours without watch`], failed: ['Not sent', n => n1(n, 'message') + ' not sent'], income: ['Income', n => rupees(n)],
}
const nice = n => { if (n <= 4) return 4; const p = 10 ** Math.floor(Math.log10(n)); return [1, 1.2, 1.6, 2, 3, 4, 6, 8, 10].map(x => x * p).find(x => x >= n) }
function chart(r) {
  const size = days > 45 ? 7 : 1, rows = []
  for (let end = r.days.length; end > 0; end -= size) {
    const part = r.days.slice(Math.max(0, end - size), end)
    rows.unshift({ from: part[0].day, to: part.at(-1).day, n: Math.round(part.reduce((s, d) => s + d[metric], 0) * 10) / 10 })
  }
  const top = nice(Math.max(...rows.map(x => x.n))), short = d => new Date(d + 'T12:00').toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })
  const when = x => x.from === x.to ? short(x.from) : `${short(x.from)} to ${short(x.to)}`, [name, say] = METRICS[metric]
  return h`<figure class="chart"><figcaption><h3>${name} per ${size > 1 ? 'week' : 'day'}</h3></figcaption>
    <div class="plot"><span class="y" style="top:0">${top.toLocaleString('en-IN')}</span><span class="y" style="top:50%">${(top / 2).toLocaleString('en-IN')}</span><span class="y" style="top:100%">0</span><div class="cols">${rows.map(x => h`<i tabindex="0" data-tip="${say(x.n)}" data-when="${when(x)}" aria-label="${when(x)}: ${say(x.n)}"><b style="height:${x.n / top * 100}%"></b></i>`)}</div></div>
    <p class="dates small soft"><span>${short(rows[0].from)}</span><span>${short(rows.at(-1).to)}</span></p>
    <details><summary>Show as a table</summary><div class="wide-scroll" style="overflow-x:auto"><table><thead><tr><th>${size > 1 ? 'Week' : 'Day'}</th><th>${name}</th></tr></thead><tbody>${rows.map(x => h`<tr><td>${when(x)}</td><td>${metric === 'income' ? rupees(x.n) : x.n}</td></tr>`)}</tbody></table></div></details></figure>`
}
function forecast(r) {
  const f = r.forecast, a = f.azure, ways = { call: 'calls', sms: 'SMS', whatsapp: 'WhatsApp', code: 'mobile codes' }, sent = Object.entries(f.messages).filter(([, n]) => n)
  const need = [f.have_days < f.need_days && `${n1(f.need_days - f.have_days, 'more day')} of data`, r.now.customers < f.need_customers && `${f.need_customers - r.now.customers} more customers`].filter(Boolean)
  const used = Math.max(a.hours / a.free_hours, a.requests / a.free_requests)
  return h`<section><div class="title"><div><h2>Forecast</h2><p class="small soft">Only an estimate, drawn as a straight line from the last 90 days.</p></div></div>
    ${f.enough ? h`<div style="overflow-x:auto"><table><thead><tr><th>In</th><th>Customers</th><th>Likely income a month</th><th>Likely message cost</th></tr></thead><tbody>${f.months.map(m => h`<tr><td>${n1(m.month, 'month')}</td><td><b>${m.likely}</b> <span class="soft">(${m.low} to ${m.high})</span></td><td>${rupees(m.income)}</td><td>${f.cost_unknown.length ? h`<span class="soft">No prices yet</span>` : rupees(m.cost)}</td></tr>`)}</tbody></table></div>`
      : h`<p class="note"><b>Not enough data yet</b> for customers and income. It starts after ${need.join(' and ')}.</p>`}
    <div class="set"><div><div><h3>Messages, last 30 days</h3><p class="small soft">${sent.length ? `${sent.map(([k, n]) => `${n} ${ways[k]}`).join(', ')}. ${f.cost ? `About ${rupees(f.cost)} at your prices.` : ''} ${f.cost_unknown.length ? `No price yet for ${f.cost_unknown.map(k => ways[k]).join(', ')}.` : ''}${r.paying ? '' : ' In test mode they cost nothing, this is what they would cost.'}` : 'No paid messages so far. App alarms, Telegram and email are free.'}</p></div>${f.cost_unknown.length ? btn('biz-group', 'Enter prices', 'costs') : ''}</div>
      <div><div><h3>Free Azure server</h3><p class="small soft">${a.days_measured < 1 ? 'Measured from the first day it runs on Azure.' : `On the way to ${Math.round(a.hours)} of ${a.free_hours} free hours and ${a.requests.toLocaleString('en-IN')} of ${a.free_requests.toLocaleString('en-IN')} free calls this month, from ${n1(a.days_measured, 'day')} measured.${a.phones_free ? ` The free calls last for about ${a.phones_free} site phones.` : ''}`}</p></div>${a.days_measured < 1 ? '' : h`<span class="badge ${used > .8 ? 'fire' : 'good'}">${used > 1 ? 'Will cost money' : used > .8 ? 'Nearly used up' : 'Free'}</span>`}</div></div></section>`
}

/** Done once by the admin. After that a customer needs nobody: account, site app, alerts. */
function before() {
  const r = t.S().ready, todo = [
    [r.email, 'Connect your email', 'Sends the code with which a new customer opens an account. Free with Gmail.', 'email'],
    [r.site_app, 'Give the download link of the site app', 'Only signed-in customers see it.', 'business'],
    [r.telegram, 'Connect Telegram', 'The free way to alert people who do not have this app.', 'telegram'],
    [r.open, 'Let anyone open an account', 'Now only people with your personal invitation can.', 'business'],
  ], left = todo.filter(x => !x[0]).length
  return left ? h`<section style="margin:0 0 26px"><h2>Before customers can start on their own</h2><p class="soft">${n1(left, 'thing')} left. You do each only once, for all customers.</p><ol class="steps">${todo.map(([ok, title, why, group], i) => h`<li class="${ok ? 'done' : 'next'}"><span class="tick">${ok ? '✓' : i + 1}</span><div><h3>${title}</h3>${ok ? '' : h`<p class="small soft">${why}</p>`}</div>${ok ? '' : h`<div class="row">${btn('biz-group', 'Do it', group, '')}</div>`}</li>`)}</ol></section>` : ''
}

const PAGES = {
  overview(r) {
    const n = r.now, s = r.sum
    return h`${before()}<div class="factgrid">${fact('Customers', n.customers, 0, `${n.trial} in the trial`)}${fact(r.paying ? 'Income a month' : 'Income a month, if charged', rupees(n.income), 0, `${n.paying} on a plan`)}${fact('Site phones', n.phones, n.silent, n.silent ? `${n.silent} silent now` : 'all reporting')}${fact('Active cameras', n.cameras, 0, `at ${n1(n.sites, 'site')}`)}</div>
      <section>${chips('Time', 'biz-days', days, [[7, '7 days'], [30, '30 days'], [90, '90 days']])}
      <div class="factgrid" style="margin:14px 0 22px">${fact('Alerts', s.alerts)}${fact('Answered as real', s.confirmed)}${fact('False alarms', s.false, 0, s.confirmed + s.false ? `${Math.round(s.false / (s.confirmed + s.false) * 100)}% of the answers` : 'none answered yet')}${fact('Nobody answered', s.unanswered, s.unanswered)}${fact('Hours without watch', s.down_hours, s.down_hours, 'site phones silent')}${fact('Messages not sent', s.failed, s.failed)}${r.paying ? fact('Paid to you', rupees(s.income)) : ''}</div>
      ${chips('Show in the chart', 'biz-metric', metric, Object.entries(METRICS).filter(([k]) => k !== 'income' || r.paying).map(([k, [name]]) => [k, name]))}${chart(r)}</section>
      ${forecast(r)}
      <section><h2>Done in this area</h2>${r.deeds.length ? h`<ul class="told" style="margin-top:12px">${r.deeds.slice(0, 12).map(d => h`<li><span>${d.what}${d.about ? h`<br><small class="soft">${d.about}</small>` : ''}</span><span class="small soft" style="text-align:right">${d.by}<br>${dayOf(d.ts)}, ${clock(d.ts)}</span></li>`)}</ul>` : h`<p class="soft">Nothing yet. Every change here is written down.</p>`}</section>`
  },

  customers(r) {
    const list = r.customers.map(c => ({ ...c, state: state(c) })), kinds = { all: ['All', () => 1], help: ['Needs help', c => c.silent || c.bad], trial: ['Trial', c => c.trial], unpaid: ['Not paid', c => ['due', 'over'].includes(c.billing.state)], paused: ['Paused', c => c.suspended] }
    return h`<div class="row" style="margin-bottom:14px"><label style="flex:1 1 240px"><span class="soft small">Find a customer</span><input type="search" id="biz-search" data-key="biz-search" value="${search}" placeholder="Name or email" autocomplete="off"></label><button class="btn" data-do="invite" data-key="biz-invite" style="align-self:end">Invite a customer</button></div>
      ${chips('Show', 'biz-show', show, Object.entries(kinds).map(([k, [name, is]]) => [k, `${name} ${list.filter(is).length}`]))}
      <ul class="list" id="biz-list" style="margin-top:14px">${list.filter(kinds[show][1]).map(c => h`<li data-find="${`${c.name} ${c.email}`.toLowerCase()}" ${`${c.name} ${c.email}`.toLowerCase().includes(search.toLowerCase()) ? '' : raw('hidden')}><button class="item who" data-do="biz-customer" data-id="${c.id}" data-key="c-${c.id}"><div><h3>${c.name}</h3><p class="small soft">${c.email}</p></div><p class="small">${plan(c.plan)}${c.free ? ', yours' : c.trial ? ', trial' : ''}<br><span class="soft">${n1(c.cameras, 'camera')}, ${n1(c.phones, 'phone')}, ${n1(c.alerts, 'alert')}</span></p><p class="small soft">Here ${ago(c.seen)}</p><span class="badge ${c.state[1]}">${c.state[0]}</span></button></li>`)}</ul>
      ${list.length ? '' : h`<div class="empty"><h3>No customers yet</h3><p class="soft">Invite the first one. Each gets a personal link.</p></div>`}<p class="small soft" style="margin-top:16px">Alerts are of the last 30 days. Camera photos, mobile numbers and the people they alert stay private to the customer. ${h`<button class="link" data-do="invites">See invitations</button>`}</p>`
  },

  health(r) {
    return h`<p class="soft" style="max-width:64ch;margin-bottom:20px">What went wrong in the last 7 days, in the server, this app and the site phones. Without names, photos, passwords or numbers.</p>
      ${r.entries.length ? h`<ul class="told">${r.entries.slice(0, 60).map(e => h`<li><span><b>${e.text || e.what}</b><br><small class="soft">${[e.source, e.what, e.version && 'version ' + e.version, e.customers && n1(e.customers, 'customer')].filter(Boolean).join(', ')}</small></span><span class="small" style="text-align:right;white-space:nowrap"><b>${e.n.toLocaleString('en-IN')}×</b><br><span class="soft">${ago(e.last)}</span></span></li>`)}</ul>` : h`<div class="empty"><h3>No errors</h3><p class="soft">Nothing was reported in the last 7 days.</p></div>`}
      <section><h2>Site phones by model</h2>${r.phones.length ? h`<div style="overflow-x:auto;margin-top:12px"><table><thead><tr><th>Phone</th><th>App</th><th>One check</th><th>Slowest camera</th><th>Hottest</th><th>Dropouts</th><th>Days</th></tr></thead><tbody>${r.phones.map(p => h`<tr><td>${p.model}</td><td>${p.version}</td><td>${p.check_ms == null ? '' : p.check_ms + ' ms'}</td><td>${p.slowest_camera_s == null ? '' : p.slowest_camera_s + ' s'}</td><td>${p.temp_max == null ? '' : Math.round(p.temp_max) + ' °C'}</td><td>${p.dropouts ?? ''}</td><td>${p.phone_days}</td></tr>`)}</tbody></table></div>` : h`<p class="soft">Site phones send this from the next version of the site app on.</p>`}</section>`
  },

  settings(r) {
    const on = k => r.live[k], g = id => r.groups.find(x => x.id === id), v = r.values, WAY = { telegram: 'Telegram', email: 'Email', 'phone code': 'Codes', call: 'Call', sms: 'SMS', whatsapp: 'WhatsApp', payment: 'Payment' }
    const opt = n => r.groups.flatMap(x => x.fields).find(f => f.name === n).options[v[n]]
    const say = {
      telegram: on('telegram') ? `On, as @${r.bot}. Free.` : 'Off. Free alerts with a photo and answer buttons.', email: on('email') ? `On, from ${v.smtp_from}. Free.` : 'Off. Needed for email alerts and email codes. Free.',
      codes: on('phone code') ? `On: ${opt('phone_codes')}.` : 'Off. The free authenticator app stands in.', ways: ['call', 'sms', 'whatsapp'].map(k => `${WAY[k]}: ${on(k) ? opt(k + '_provider') : v[k + '_provider'] ? 'not complete yet' : 'off'}`).join(', ') + '.',
      costs: 'For the forecast.', business: [v.product_name, v.business_name, v.gstin ? 'GST ' + v.gst_percent + '%' : 'no GST yet'].filter(Boolean).join(', ') + '.',
      plans: v.plans_json.filter(p => !p.hidden).map(p => `${p.name} ${rupees(p.price)}`).join(', ') + '.', payment: on('payment') ? 'On: Razorpay.' : 'Off. Plans change freely and nothing is charged.',
    }
    const used = { exotel: ['call_provider', 'sms_provider'], twilio: ['call_provider', 'sms_provider', 'whatsapp_provider'], meta: ['whatsapp_provider'] }
    const show = id => line(g(id).title, say[id] || (used[id].some(n => v[n] === id) ? 'In use.' : 'Not in use.'), g(id).tests.filter(x => on(x)).map(x => btn('biz-test', g(id).tests.length > 1 ? `Test ${WAY[x]}` : 'Test', x)), btn('biz-group', 'Change', id))
    return h`<p class="soft" style="max-width:64ch;margin-bottom:22px">A change works at once, without a new app. Only you see this page. Saved keys can be replaced, but nobody can read them here.</p>
      ${r.locked ? '' : h`<p class="note fire" style="margin-bottom:22px"><b>Keys are less protected:</b> this server has no lock of its own for them. Run the Azure setup command once more, it makes one.</p>`}
      <section class="set"><h2>Free</h2>${['telegram', 'email', 'codes'].map(show)}</section>
      <section class="set"><h2>Paid, off until you choose</h2>${['ways', 'exotel', 'twilio', 'meta', 'costs'].map(show)}</section>
      <section class="set"><h2>Plans and money</h2>${['plans', 'payment', 'business'].map(show)}</section>
      <section class="set"><h2>Regular suggestions</h2>${line('Summary for Claude', r.summary ? `On since ${date(r.summary)}. Claude can read numbers and errors, but no names and nothing else.` : 'Off. A key lets Claude read numbers and errors, without names, to suggest improvements. It can change nothing.', r.summary ? btn('biz-key-off', 'Switch off') : '', btn('biz-key', r.summary ? 'New key' : 'Make a key'))}</section>`
  },
}
const state = c => c.suspended ? ['Paused', ''] : c.silent ? ['Phone silent', 'fire'] : c.bad ? ['Needs help', 'fire'] : c.billing.state === 'over' || c.billing.state === 'due' ? ['Not paid', 'fire'] : !c.phones ? ['Setting up', ''] : c.warn ? ['Early warning', ''] : ['Fine', 'good']

function page() {
  if (route() === 'profile') return profile()
  const now = NAV.some(n => n[0] === route()) ? route() : 'overview'
  if (now !== tab) { tab = now; problem = null }
  if (!data[tab] && !problem || Date.now() - (loadedAt[tab] || 0) > 60000) load()
  const head = h`<div class="title"><div><h1>${NAV.find(n => n[0] === tab)[1]}</h1></div></div>`
  if (problem) return h`<div class="band">${head}<div class="empty"><h3>Locked</h3><p class="soft">${problem.message}</p><button class="btn" data-do="biz-reload" data-key="biz-reload">Open</button></div></div>`
  return h`<div class="band biz">${head}${data[tab] ? PAGES[tab](data[tab]) : h`<p class="soft" style="padding:60px 0">Loading…</p>`}</div>`
}

// ------------------------------------------------------------ the admin account
function profile() {
  const { account: a, sessions } = t.S()
  return h`<div class="band"><div class="whoami">${face(a.name, 1)}<div><h1>${a.name}</h1><p class="soft">Super admin since ${date(a.created)}. This account has no sites and no cameras.</p></div><button class="btn quiet" data-do="admin-logout" data-key="admin-logout">Sign out</button></div>
    ${window.DEMO ? h`<p class="note" style="margin-bottom:28px"><b>Demo.</b> <button class="link" style="padding:0;min-height:0" data-do="demo-admin">Back to the owner app</button></p>` : ''}
    <section class="set"><h2>Where tests and security notes go</h2>${line('Email and mobile', `${[a.email, a.phone].filter(Boolean).join(', ') || 'None yet'}. You don't sign in with them.`, btn('admin-edit', 'Change'))}</section>
    <section class="set"><h2>Security</h2>
      ${line('Password', 'At least 12 characters, and used nowhere else.', btn('admin-password', 'Change'))}
      ${line('Authenticator app', 'Always on for this account. Change it here before you give away your old mobile.', btn('admin-authenticator', 'Move to a new mobile'))}
      ${line('Recovery code', 'Gets you back in when you lose the password or the authenticator. Keep it on paper.', btn('admin-recovery', 'Make a new one'))}</section>
    <section><h2>Signed-in devices</h2><ul class="told" style="margin-top:10px">${sessions.map(x => h`<li style="align-items:center"><span><b>${x.device}</b><br><span class="small soft">${x.this ? 'This device' : `Last used ${ago(x.seen)}`}, signed in ${dayOf(x.since)}</span></span>${x.this ? '' : btn('admin-end', 'Sign out', x.id)}</li>`)}</ul><p class="small soft">You are signed out everywhere 12 hours after signing in.</p></section></div>`
}
const keyText = k => h`<p class="small">On this same mobile? Copy this key into the authenticator app instead:</p><p class="small" style="user-select:all;overflow-wrap:anywhere"><b>${k.match(/.{1,4}/g).join(' ')}</b></p>`
const scanKey = r => scan('lock', 'an authenticator app', `Such as Google Authenticator, on your own mobile. Not with the ${t.C().product} site app.`, r.qr, 'QR code for the authenticator app', keyText(r.secret))
const F = {
  user: () => field('username', 'User name', 'required maxlength="40" autocomplete="username" autocapitalize="none" spellcheck="false"'),
  pass: (label = 'Password', is = 'current-password', hint = '') => field('password', label, `type="password" required maxlength="200" autocomplete="${is}"`, hint),
  code: (hint = 'From your authenticator app.') => field('code', '6-digit code', 'class="digits" inputmode="numeric" autocomplete="one-time-code" required maxlength="8"', hint),
  recovery: () => field('recovery', 'Recovery code', 'required maxlength="30" autocomplete="off" autocapitalize="characters" placeholder="ABCD-EFGH-JKLM-NPQR"'),
}
/** The admin's own sign-in page. A step that needs the authenticator keeps what was typed until the code is there. */
function door(mode, note = '', got = null, typed = null) {
  const C = t.C()
  mode = typeof mode === 'string' ? mode : C.admin_setup ? 'setup' : 'login'
  const twice = (path, second) => async v => { door(mode, '', await post(path, v), v) }
  const finish = path => v => post(path, { ...typed, secret: got.secret, [mode === 'setup' ? 'otp' : 'code']: v.code })
  const M = got ? ['Connect your authenticator app', h`${scanKey(got)}${F.code('The one it shows now.')}`, 'Finish', finish(mode === 'setup' ? '/admin/create' : '/admin/new-phone')] : {
    login: ['Admin sign-in', h`${F.user()}${F.pass()}${F.code()}`, 'Sign in', v => post('/admin/login', v)],
    setup: ['Set up your admin account', h`<p class="soft">For running the business only. Your own sites stay in your normal account.</p>${field('code', 'Setup code', 'required maxlength="100" autocomplete="off" autocapitalize="none"', 'The Azure setup printed it. It opens the admin account once.')}${field('username', 'Choose a user name', 'required minlength="3" maxlength="40" pattern="[A-Za-z0-9._\\-]+" autocomplete="username" autocapitalize="none" spellcheck="false"', 'Letters, digits, dots and dashes. Rather not "admin".')}${F.pass('Choose a password', 'new-password', 'At least 12 characters, and used nowhere else.')}`, 'Continue', twice('/admin/begin')],
    password: ['Forgot the password', h`${F.user()}${F.recovery()}${F.code()}${F.pass('New password', 'new-password', 'At least 12 characters.')}`, 'Set the new password', v => post('/admin/new-password', v)],
    phone: ['Lost the authenticator app', h`${F.user()}${F.pass()}${F.recovery()}`, 'Continue', twice('/admin/new-phone')],
  }[mode]
  document.title = `${C.product} admin`
  forms.door = async v => {
    const r = await M[3](v)
    if (!r) return
    history.replaceState(null, '', location.pathname + location.search + '#overview')
    await t.config(); await t.start()
    if (r.recovery) saveCode(r.recovery, 'It gets you back in when you lose the password or the authenticator app.')
  }
  const link = (m, text) => m === mode && !got ? '' : h`<button class="link" data-do="admin-door" data-id="${m}">${text}</button>`
  $('#app').innerHTML = h`<div class="door"><div class="scene">${t.scene()}<p class="logo"><img src="${t.icon()}" alt="">${C.product}</p><div><h1>Run your business</h1><p style="margin-top:10px;max-width:40ch">Customers, reports, settings. Apart from every customer account.</p></div></div>
    <div class="form"><div><h2 style="font-size:30px">${M[0]}</h2>${note ? h`<p class="note">${note}</p>` : ''}<form data-form="door">${M[1]}<p class="err" role="alert"></p><button class="btn wide">${M[2]}</button></form>
    <div class="row" style="gap:0 22px">${C.admin_setup ? link('setup', 'Set up with a setup code') : ''}${link('login', 'Sign in')}${link('password', 'Forgot password')}${link('phone', 'Lost the authenticator')}${window.DEMO ? h`<button class="link" data-do="demo-admin">Back to the owner app</button>` : h`<a class="link" href="/">Customer sign-in</a>`}</div>
    ${mode === 'password' || mode === 'phone' ? h`<p class="small soft">Lost more than one of them? Run the Azure setup once with NEW_CODE=1 in front. It prints a new setup code for a new admin account. Customers and settings stay.</p>` : ''}</div></div></div>`
}
Object.assign(ACTIONS, {
  'admin-door': d => door(d.id),
  'admin-out': e => { t.fail(e) },
  'admin-logout': async () => { await post('/admin/logout'); data = {}; loadedAt = {}; t.leave(); door('login', 'You are signed out.') },
  'admin-edit': () => { const a = t.S().account; ask('Email and mobile', h`${field('email', 'Email', `type="email" maxlength="200" autocomplete="email" value="${val(a.email)}"`)}${field('phone', 'Mobile number', `type="tel" inputmode="tel" maxlength="25" autocomplete="tel" placeholder="98765 43210" value="${val(a.phone)}"`)}`, 'Save', v => call('PATCH', '/admin/me', { email: v.email, phone: v.phone })) },
  'admin-password': () => ask('Change password', h`${field('old', 'Present password', 'type="password" required autocomplete="current-password"')}${field('new', 'New password', 'type="password" required minlength="12" autocomplete="new-password"', 'At least 12 characters. Other devices are signed out.')}`, 'Change it', v => post('/admin/password', { old: v.old, new: v.new })),
  async 'admin-authenticator'() { const r = await post('/admin/authenticator', {}); ask('Move to a new mobile', h`<p>Scan this with the new mobile. The old one stops working for this account as soon as you finish.</p>${scanKey(r)}${F.code('From the new mobile.')}`, 'Finish', v => post('/admin/authenticator', { secret: r.secret, code: v.code })) },
  'admin-recovery': async () => saveCode((await post('/admin/recovery')).recovery, 'The old code no longer works.'),
  'admin-end': async d => { await call('DELETE', '/admin/sessions/' + d.id); await refresh(); toast('Signed out.') },
  invite: () => ask('Invite a customer', h`${field('email', "Customer's email", 'type="email" required maxlength="200" autocomplete="off"', 'The invitation works for this address only.')}${field('note', 'Note for you', 'maxlength="100" autocomplete="off" placeholder="Moharli resort"')}`, 'Make the link', async v => { made = { ...await post('/invites', { email: v.email, note: v.note }), email: v.email } }, { then: () => {
    const text = `You are invited to ${t.C().product}. Open your personal link within ${made.days} days: ${made.url}`
    sheet('Send this link', h`<p>For <b>${made.email}</b> only. It opens one account, works once and ends after ${made.days} days.</p><p class="note small" style="user-select:all;overflow-wrap:anywhere" id="invite-url">${made.url}</p><div class="row"><button class="btn" data-do="copy" data-text="${made.url}">Copy link</button><a class="btn quiet" href="https://wa.me/?text=${encodeURIComponent(text)}" target="_blank" rel="noopener">Send by WhatsApp</a></div><p class="small soft">We show the link only now. If it gets lost, invite the customer again and the old link stops working.</p>`)
  } }),
  async invites() {
    const list = (await get('/invites')).invites, say = { open: ['Not used yet', 'fire'], used: ['Account opened', 'good'], cancelled: ['Cancelled', ''], expired: ['Too old', ''] }
    sheet('Invitations', h`${list.length ? h`<ul class="told">${list.map(i => h`<li style="align-items:center"><span><b>${i.email}</b><br><span class="small soft">${i.note ? i.note + ', ' : ''}${dayOf(i.ts)}</span></span><span class="row" style="justify-content:flex-end"><span class="badge ${say[i.status][1]}">${say[i.status][0]}</span>${i.status === 'open' ? h`<button class="btn small quiet" data-do="cancel-invite" data-id="${i.id}">Cancel</button>` : ''}</span></li>`)}</ul>` : h`<p class="soft">Nobody is invited yet.</p>`}<button class="btn wide" data-do="invite">Invite a customer</button>`)
  },
  async 'cancel-invite'(d) { await api.call('DELETE', '/invites/' + d.id); await ACTIONS.invites(); toast('Cancelled. The link no longer works.') },
})

// ------------------------------------------------------------ dialogs
function input(f, r) {
  const v = r.values[f.name] ?? '', id = `f-${f.name}`, hint = f.hint && h`<small>${f.hint}</small>`
  if (f.kind === 'secret') { const k = r.keys[f.name]; return h`<label class="f" for="${id}">${f.label}${hint}<input id="${id}" name="${f.name}" type="password" maxlength="1000" autocomplete="new-password" placeholder="${k.set ? `Saved${k.at ? ' on ' + date(k.at) : ''}. Leave empty to keep it.` : 'Not set'}"></label>${k.set ? h`<label class="small" style="display:flex;gap:8px;align-items:center;min-height:44px"><input type="checkbox" name="remove" value="${f.name}" style="width:20px;height:20px">Remove the saved one</label>` : ''}` }
  const choices = f.kind === 'choice' ? f.options : f.kind === 'plan' ? Object.fromEntries(r.values.plans_json.map(p => [p.id, p.name])) : null
  if (choices) return h`<label class="f" for="${id}">${f.label}${hint}<select id="${id}" name="${f.name}">${Object.entries(choices).sort(([a], [b]) => !!a - !!b).map(([k, n]) => h`<option value="${k}" ${k === v ? raw('selected') : ''}>${n}</option>`)}</select></label>`
  if (f.kind === 'long') return h`<label class="f" for="${id}">${f.label}${hint}<textarea id="${id}" name="${f.name}" rows="3" maxlength="1000">${v}</textarea></label>`
  return field(f.name, f.label, `${f.kind === 'number' ? `type="number" min="${f.low}" max="${f.high}" required` : f.kind === 'money' ? 'inputmode="decimal" placeholder="0.30"' : ''} maxlength="1000" autocomplete="off" autocapitalize="none" value="${val(v)}"`, f.hint)
}
const planFields = p => h`<fieldset class="planedit" data-plan="${p.id || ''}"><legend>${p.name || 'New plan'}</legend>
  <label class="f">Name<input name="p_name" required maxlength="40" value="${p.name || ''}"></label><div class="pair"><label class="f">Rupees a month<input name="p_price" type="number" min="0" max="1000000" required value="${p.price ?? ''}"></label><label class="f">Active cameras<input name="p_cameras" type="number" min="1" max="1000" required value="${p.cameras ?? ''}"></label></div>
  <div class="pair"><label class="f">Full alerts a month<input name="p_alerts" type="number" min="0" max="1000000" required value="${p.alerts ?? ''}"></label><label class="f">Shown<select name="p_hidden"><option value="">Yes</option><option value="1" ${p.hidden ? raw('selected') : ''}>Hidden</option></select></label></div><label class="f">Meant for<input name="p_for" maxlength="100" value="${p.for || ''}"></label></fieldset>`

const save = async values => { data.settings = await call('PUT', '/business', { values }); delete data.overview }
Object.assign(ACTIONS, {
  'biz-days': async d => { days = +d.id; await load('overview') },
  'biz-metric': d => { metric = d.id; draw() },
  'biz-show': d => { show = d.id; draw() },
  'biz-reload': () => load(tab, true),
  async 'biz-group'(d) {
    if (!data.settings) data.settings = await LOAD.settings()
    const r = data.settings, g = r.groups.find(x => x.id === d.id), address = r.addresses[g.id]
    const plans = g.fields.some(f => f.kind === 'plans')
    ask(g.title, h`${g.note ? h`<p class="note small">${g.note}</p>` : ''}${address ? h`<p class="small">Address for it: <b style="user-select:all;overflow-wrap:anywhere">${address}</b></p>` : ''}
      ${plans ? h`<div id="plan-list" style="display:grid;gap:22px">${r.values.plans_json.map(planFields)}</div><button type="button" class="btn quiet" data-do="biz-add-plan">Add a plan</button>` : ''}${g.fields.filter(f => f.kind !== 'plans' && !f.more).map(f => input(f, r))}${g.fields.some(f => f.more) ? h`<div class="faq"><details><summary>${g.fields.find(f => f.more).more}</summary>${g.fields.filter(f => f.more).map(f => input(f, r))}</details></div>` : ''}`, 'Save', v => {
      const out = {}, gone = v.all('remove')
      for (const f of g.fields) {
        if (f.kind === 'plans') {
          const list = [...document.querySelectorAll('.planedit')].map(el => ({ id: el.dataset.plan, name: $('[name=p_name]', el).value, for: $('[name=p_for]', el).value, hidden: !!$('[name=p_hidden]', el).value, price: +$('[name=p_price]', el).value, cameras: +$('[name=p_cameras]', el).value, alerts: +$('[name=p_alerts]', el).value }))
          if (JSON.stringify(list) !== JSON.stringify(r.values.plans_json.map(p => ({ id: p.id, name: p.name, for: p.for || '', hidden: !!p.hidden, price: p.price, cameras: p.cameras, alerts: p.alerts })))) out[f.name] = list
        } else if (f.kind === 'secret') { if (gone.includes(f.name)) out[f.name] = ''; else if (v[f.name].trim()) out[f.name] = v[f.name].trim() }
        else if (String(r.values[f.name]) !== v[f.name].trim()) out[f.name] = f.kind === 'number' ? +v[f.name] : v[f.name]
      }
      if (!Object.keys(out).length) throw new Error('Nothing was changed.')
      return save(out)
    }, { then: () => { t.config(); t.refresh(); draw(); toast(g.tests.length ? 'Saved. Now press Test.' : 'Saved.') } })
  },
  'biz-add-plan': () => { $('#plan-list').insertAdjacentHTML('beforeend', planFields({})); $('#plan-list fieldset:last-child input').focus() },
  'biz-test': async d => { toast('Testing…'); toast((await post('/business/test', { what: d.id })).said) },
  async 'biz-key'() {
    const r = await post('/business/summary-key', { on: true }); data.settings = await LOAD.settings(); draw()
    sheet('Key for the summary', h`<p>We show it only now. Save it in the project's environment settings, not in a chat. It opens the summary and nothing else.</p><p class="note small" style="user-select:all;overflow-wrap:anywhere">${r.key}</p><button class="btn" data-do="copy" data-text="${r.key}">Copy</button>`)
  },
  async 'biz-key-off'() { await post('/business/summary-key', { on: false }); data.settings = await LOAD.settings(); draw(); toast('Switched off. The old key no longer works.') },
  async 'biz-customer'(d) {
    const c = await get('/business/customers/' + d.id), b = c.billing, money = { test: 'Test mode, nothing is charged', paid: b.trial ? `Trial until ${date(b.until)}` : b.until ? `Paid until ${date(b.until)}` : 'Paid', soon: `Ends ${date(b.until)}`, due: `Not paid since ${date(b.until)}`, over: `Not paid since ${date(b.until)}. Calls, SMS and WhatsApp are stopped.` }[b.state]
    sheet(c.name, h`${c.free ? h`<p class="note small">This is your own customer account. It is free of charge.</p>` : ''}<p>${c.email}<br><span class="small soft">Customer since ${date(c.created)}, signed in on ${n1(c.signed_in, 'device')}, extra sign-in lock ${c.two_step ? 'on' : 'off'}</span></p>
      ${c.suspended ? h`<p class="note fire"><b>Paused</b> since ${date(c.suspended)}. Nobody is alerted at their sites.</p>` : ''}
      <p><b>${plan(c.plan)}${c.trial ? ', trial' : ''}</b><br><span class="small soft">${money}</span></p>
      ${c.sites.map(s => h`<div class="person" style="margin:0"><div><b>${s.name}</b><br><span class="small soft">${s.active} of ${n1(s.cameras, 'camera')} active, ${n1(s.people, 'person', 'people')} to alert</span>${s.phones.map(p => h`<p class="small" style="margin-top:8px">${p.name}${p.model ? `, ${p.model}` : ''}, app ${p.version}<br><span class="${p.silent ? 'err' : 'soft'}">${p.silent ? 'Silent since' : 'Last report'} ${ago(p.last_seen)}</span>${p.problems.map(x => h`<br><span class="${x.level === 'bad' ? 'err' : 'soft'}">${x.text}</span>`)}</p>`)}</div></div>`)}
      ${c.payments.length ? h`<ul class="told">${c.payments.map(p => h`<li><span>${p.plan}</span><span class="small soft">${rupees(p.total)}, ${date(p.ts)}</span></li>`)}</ul>` : ''}
      <div class="row">${btn('biz-plan', 'Change plan', c.id)}${b.state === 'test' ? '' : btn('biz-free', 'Give free days', c.id)}${btn('biz-out', 'Sign out everywhere', c.id)}${btn(c.suspended ? 'biz-resume' : 'biz-pause', c.suspended ? 'Resume' : 'Pause', c.id)}${btn('biz-delete', 'Delete', c.id)}</div>`)
  },
  'biz-plan': d => { const c = who(d.id); ask(`Plan of ${c.name}`, h`<label class="f" for="f-plan">Plan<select id="f-plan" name="plan">${t.plans().map(p => h`<option value="${p.id}" ${p.id === c.plan ? raw('selected') : ''}>${p.name}, ${rupees(p.price)}</option>`)}</select></label><p class="small soft">It starts at once. This takes no payment.</p>`, 'Change it', v => doIt(c, 'plan', v.plan)) },
  'biz-free': d => { const c = who(d.id); ask(`Free days for ${c.name}`, field('days', 'Days', 'type="number" min="1" max="366" required value="30"', 'Added to the end of the trial or the paid month.'), 'Give them', v => doIt(c, 'days', v.days)) },
  'biz-out': d => { const c = who(d.id); ask(`Sign ${c.name} out everywhere?`, h`<p>They sign in again with their password and codes, and switch on the app alarm on each phone once more. The site phones keep watching.</p>`, 'Sign out', () => doIt(c, 'sign-out')) },
  'biz-pause': d => { const c = who(d.id); ask(`Pause ${c.name}?`, h`<p class="note fire"><b>Nobody is alerted at their sites any more,</b> also not about a theft. They can't sign in until you resume.</p><p class="small soft">Sites and settings are kept. If email is connected, we tell them.</p>`, 'Pause the account', () => doIt(c, 'pause'), { fire: 1 }) },
  'biz-resume': async d => { await doIt(who(d.id), 'resume'); closeSheet(); draw(); toast('On again. They must switch on the app alarm on their phones once more.') },
  'biz-delete': d => { const c = who(d.id); ask(`Delete ${c.name}?`, h`<p>All their sites, cameras, people and alerts are deleted, and their site phones stop. This can't be undone.</p>${field('email', 'Type their email to be sure', `required maxlength="200" autocomplete="off" autocapitalize="none" placeholder="${val(c.email)}"`)}`, 'Delete everything', v => doIt(c, 'delete', v.email), { fire: 1 }) },
})
const who = id => data.customers.customers.find(c => c.id === id)
const doIt = async (c, what, value = '') => { await post('/business/customers/' + c.id, { what, value: String(value) }); data.customers = await LOAD.customers(); delete data.overview; draw() }
document.addEventListener('input', e => { if (e.target.id !== 'biz-search') return; search = e.target.value; document.querySelectorAll('#biz-list li').forEach(li => { li.hidden = !li.dataset.find.includes(search.trim().toLowerCase()) }) })

// One small bubble for all columns of the chart.
const tip = document.createElement('div'); tip.id = 'tip'; tip.hidden = true; document.body.append(tip)
const point = e => {
  const el = e.target.closest?.('[data-tip]')
  tip.hidden = !el
  if (!el) return
  const b = document.createElement('b'), s = document.createElement('span'), r = el.getBoundingClientRect()
  b.textContent = el.dataset.tip; s.textContent = el.dataset.when; tip.replaceChildren(b, s)
  tip.style.left = Math.min(innerWidth - tip.offsetWidth - 8, Math.max(8, r.left + r.width / 2 - tip.offsetWidth / 2)) + 'px'; tip.style.top = Math.max(8, r.top - tip.offsetHeight - 4) + 'px'
}
document.addEventListener('pointermove', point); document.addEventListener('pointerdown', point); document.addEventListener('focusin', point); document.addEventListener('scroll', () => { tip.hidden = true }, true)
return { page, door, nav: NAV }
}

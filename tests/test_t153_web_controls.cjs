'use strict';
// Run the shipped handlers with local responses, timer observation and an in-memory DOM.
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const read = f => fs.readFileSync(path.join(__dirname, '../app/web', f), 'utf8');
const desktop = read('desktop.js'), wizard = read('wizard.js');
function part(source, start, end) {
  const i = source.indexOf(start), j = source.indexOf(end, i + start.length);
  if (i < 0 || j < 0) throw Error(start);
  return source.slice(i, j);
}

class Element {
  constructor() {
    this.value = ''; this.children = []; this.dataset = {}; this.listeners = {};
    this.classList = {add() {}, toggle() {}, remove() {}};
  }
  append(...items) { this.children.push(...items); }
  appendChild(item) { this.append(item); }
  replaceChildren(...items) { this.children = items; }
  querySelectorAll() { return []; }
  setAttribute() {}
  addEventListener(event, fn) { (this.listeners[event] ??= new Set()).add(fn); }
  async click() { for (const fn of this.listeners.click || []) await fn(); }
}

function context() {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, new Element());
    return nodes.get(id);
  };
  const box = { $, AbortController, confirm: () => true, setInterval() {}, clearInterval() {},
    setTimeout(fn, delay) { box.delay = delay; return 1; }, clearTimeout() {},
    document: {getElementById: $, createElement: () => new Element(),
               querySelectorAll: () => [], querySelector: () => null} };
  box.window = box;
  return vm.createContext(box);
}

async function timing() {
  const box = context(), timers = {};
  box.id = 'fixture'; box.ApiError = Error;
  box.fetch = async url => {
    timers[url] = box.delay;
    return {ok: true, text: async () => '{"ok":true}'};
  };
  vm.runInContext(part(desktop, 'async function request(path,', 'function setFormError(') +
    part(desktop, 'async function parityApi(', 'function parityConfirm('), box);
  await box.postJson('/xiaoguang/accounts/select', {account:box.id});
  await box.postJson('/xiaoguang/accounts/remark', {account:box.id, nickname:'mock'});
  await box.parityApi('/xiaoguang/renew', {});
  const remove = desktop.match(/request\('\/xiaoguang\/accounts\/delete',[^\n;]+?\);/);
  await vm.runInContext(remove[0], box);
  return timers;
}

async function wizardCalls() {
  const box = context(), requests = [];
  box.$('wz-account-choice').value = 'fixture';
  box.fetch = async (url, init) => {
    requests.push({url, data:JSON.parse(init.body || '{}'), timer:box.delay});
    box.delay = null;
    const ok = url === '/friends' || (url === '/renew' && init.body === '{}');
    return {ok, status:ok ? 200 : 400, json:async () => ({ok, friends:[]})};
  };
  vm.runInContext(part(wizard, 'async function api(', 'function showResult(') +
    part(wizard, 'async function selectGameAccount(', 'function resetOffer(') +
    part(wizard, 'let friendsRecovering', 'async function loadPersonas('), box);
  await box.selectGameAccount();
  await box.recoverFriends();
  return requests;
}

async function trigger() {
  const box = context(), result = [];
  let current = 'a', saves = 0, reads = 0;
  box.fetch = async (url, init) => {
    if (url.endsWith('/personas/select')) current = JSON.parse(init.body).persona;
    if (url.endsWith('/chat/trigger')) init.method === 'POST' ? saves++ : reads++;
    const data = url.endsWith('/status') ? {v:2} : url.endsWith('/personas') ?
      {personas:['a','b'].map(id => ({id, active:id === current, name:id, prompt:id}))} :
      url.endsWith('/logs') ? {rows:[]} : {ok:true};
    return {ok:true, json: async () => data};
  };
  vm.runInContext(read('xiaoguang.js'), box);
  const tick = () => new Promise(resolve => setImmediate(resolve));
  await tick();
  for (const next of [null, 1, 0]) {
    if (next !== null) { await box.$('personas').children[next].click(); await tick(); }
    const before = saves;
    await box.$('b-trig-save').click(); await tick();
    result.push([current, reads, saves - before]);
  }
  return result;
}

function original() {
  const dialog = part(read('desktop.html'), "id='verify-dialog'", '</dialog>');
  const link = dialog.match(/<a\b[^>]+href=['"]\/xiaoguang['"][^>]*>[^<]*原版面板/);
  if (!link) return false;
  let replaced = false;
  const a = {id:link[0].match(/\bid=['"]([^'"]+)/)?.[1], getAttribute:() => '/xiaoguang',
             replaceWith() { replaced = true; }};
  const convert = desktop.split('\n').find(line => line.includes('qsa(') && line.includes('a[href="/xiaoguang"]'));
  if (convert) vm.runInNewContext(convert, {qsa:() => [a], el:() => new Element()});
  return !replaced;
}

(async () => {
  const result = {timing:await timing(), wizard:await wizardCalls(), trigger:await trigger(), original:original()};
  console.log(JSON.stringify(result));
})().catch(err => { console.error(err); process.exitCode = 1; });

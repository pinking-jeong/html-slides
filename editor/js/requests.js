/* 수정 요청 — 왼쪽 칸 ‘요청’ 탭. 지금 장(또는 덱 전체)을 어떻게 고칠지 글로 적어 보내면 클로디(Claude)가 저장된 덱을
   직접 고치고 이 탭에 답을 남긴다.
   - 갤러리: 저장소의 decks/_requests/<덱 경로>.json 에 토큰으로 커밋한다(덱 저장과 같은 토큰 — 페이지 메모리에만).
     '_' 로 시작하는 폴더라 사이트에는 실리지 않고, 읽기는 토큰 없이도 된다(공개 저장소).
   - 이 PC(slides edit): 그 서버의 /api/requests — 저장 전 판을 두는 폴더에 남는다.
   - 받는 쪽: tools/slides.py 의 requests 명령(읽기·처리 표시). 두 쪽이 같은 꼴(v1)과 같은 줄 모양으로 쓴다.
   요청 글·답은 모두 글로만 그린다(h() 의 글 마디) — 저장소의 파일은 남이 고칠 수도 있는 자료다. */

import { b64, clean, enc, fromUtf8, gitBlobSha, h, stamp, utf8 } from './util.js';

export const REQ_DIR = 'decks/_requests';
const API = 'https://api.github.com';
const TEXT_MAX = 2000;          // 요청 글
const NOTE_MAX = 2000;          // 클로디의 답
const PICK_MAX = 120;           // 함께 보내는 ‘고른 상자’의 글 앞부분
const ITEMS_MAX = 200;          // 덱마다 남기는 요청 수(넘으면 오래된 것부터 뺀다)
const FILE_MAX = 1024 * 1024;
const FRESH_MS = 60000;         // 탭을 다시 열 때 이보다 오래된 목록은 새로 읽는다(토큰 없는 읽기는 한 시간 60번까지라 아낀다)
const ID_RE = /^[A-Za-z0-9_-]{6,40}$/;
const STATUS = { open: '기다리는 중', hold: '확인 필요', done: '고쳤습니다' };

const $ = (id) => document.getElementById(id);
const str = (v, max) => (typeof v === 'string' ? v.slice(0, max) : '');
const wait = (ms) => new Promise((r) => { setTimeout(r, ms); });

function fail(code, message) {
  const err = new Error(message);
  err.code = code;
  return err;
}

/* ---------- 요청 파일의 꼴(v1) — tools/slides.py 의 tidy_request 와 같은 규칙 */

export function tidyItem(x) {
  if (!x || typeof x !== 'object' || typeof x.id !== 'string' || !ID_RE.test(x.id)) return null;
  const text = str(x.text, TEXT_MAX).trim();
  if (!text) return null;
  const n = Number.isInteger(x.n) && x.n >= 1 && x.n <= 100000 ? x.n : 0;
  const slide = x.scope === 'slide' && n > 0;
  const r = x.reply && typeof x.reply === 'object' ? x.reply : null;
  const note = r ? str(r.note, NOTE_MAX).trim() : '';
  const when = r ? str(r.at, 40) : '';
  return {
    id: x.id,
    at: str(x.at, 40),
    scope: slide ? 'slide' : 'deck',
    n: slide ? n : 0,
    key: slide ? str(x.key, 200) : '',
    title: slide ? str(x.title, 200) : '',
    pick: slide ? str(x.pick, PICK_MAX) : '',
    base: /^[0-9a-f]{40,64}$/.test(String(x.base || '')) ? String(x.base) : '',
    text,
    status: typeof x.status === 'string' && Object.hasOwn(STATUS, x.status) ? x.status : 'open',
    reply: note || when ? { at: when, note, commit: /^[0-9a-f]{7,64}$/.test(String(r.commit || '')) ? String(r.commit) : '' } : null,
  };
}

export function tidy(raw, deck) {
  const seen = new Set();
  const items = [];
  for (const x of (raw && Array.isArray(raw.items) ? raw.items : [])) {
    const it = tidyItem(x);
    if (!it || seen.has(it.id)) continue;
    seen.add(it.id);
    items.push(it);
  }
  return { v: 1, deck: String(deck || ''), items: items.slice(-ITEMS_MAX) };
}

const pack = (data) => utf8(`${JSON.stringify(data, null, 1)}\n`);

// 덱 파일 경로 → 그 덱의 요청 파일 경로(decks/a/b.html → decks/_requests/a/b.json). 덱 폴더 밖이면 ''.
export function requestPath(deckPath) {
  const p = String(deckPath || '');
  if (!p.startsWith('decks/')) return '';
  const rest = p.slice('decks/'.length).replace(/\.html?$/i, '');
  if (!rest || rest.split('/').some((s) => !s || s === '.' || s === '..')) return '';
  return `${REQ_DIR}/${rest}.json`;
}

function newId() {
  const rnd = new Uint8Array(4);
  crypto.getRandomValues(rnd);
  return `q-${Date.now().toString(36)}-${Array.from(rnd, (b) => b.toString(36).padStart(2, '0')).join('').slice(0, 6)}`;
}

/* ---------- 두는 곳 */

class GithubStore {
  constructor(source) {
    this.source = source;
    this.path = requestPath(source.path);
    this.sha = null;                  // 읽은 요청 파일의 blob sha — 그 판 위에만 쓴다(그사이 바뀌었으면 409)
  }

  get ok() { return !!this.path; }
  url() { return `${API}/repos/${this.source.repo}/contents/${enc(this.path)}`; }

  async read() {
    const s = this.source;
    const r = await s.gh(`${this.url()}?ref=${encodeURIComponent(s.branch)}`,
      { headers: { Accept: 'application/vnd.github.raw+json' } });
    if (r.status === 404) {
      this.sha = null;
      return tidy(null, s.path);
    }
    if (!r.ok) throw await s.apiError(r, 'read');
    const bytes = new Uint8Array(await r.arrayBuffer());
    if (bytes.length > FILE_MAX) throw fail('size', '요청 파일이 너무 커서 읽지 않았습니다 — 저장소에서 그 파일을 살펴보세요.');
    let raw = null;
    try {
      raw = JSON.parse(fromUtf8(bytes));
    } catch (e) {
      throw fail('broken', `저장소의 요청 파일(${this.path})을 읽지 못했습니다 — JSON 이 아닙니다.`);
    }
    this.sha = await gitBlobSha(bytes);
    return tidy(raw, s.path);
  }

  async write(data, message) {
    const s = this.source;
    const bytes = pack(data);
    const body = { message, content: b64(bytes), branch: s.branch };
    if (this.sha) body.sha = this.sha;
    if (s.author) {
      body.author = { ...s.author };
      body.committer = { ...s.author };
    }
    const r = await s.gh(this.url(), { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) throw await s.apiError(r, 'save');
    let j = null;
    try { j = await r.json(); } catch (e) { j = null; }
    this.sha = j && j.content && typeof j.content.sha === 'string' ? j.content.sha : await gitBlobSha(bytes);
  }
}

class LocalStore {
  constructor(source) {
    this.source = source;
    this.hash = '';
  }

  get ok() { return true; }

  async read() {
    const s = this.source;
    const r = await s.api('GET', undefined, undefined, '/api/requests');
    if (!r.ok) throw await s.error(r, 'read');
    let j = null;
    try { j = await r.json(); } catch (e) { j = null; }
    if (!j || typeof j !== 'object') throw fail('broken', '이 PC 의 요청 파일을 읽지 못했습니다.');
    this.hash = str(j.hash, 64);
    return tidy(j.data, s.path);
  }

  async write(data) {
    const s = this.source;
    const r = await s.api('PUT', pack(data), { 'Content-Type': 'application/json; charset=utf-8', 'If-Match': this.hash }, '/api/requests');
    if (!r.ok) throw await s.error(r);
    let j = null;
    try { j = await r.json(); } catch (e) { j = null; }
    this.hash = j ? str(j.hash, 64) : '';
  }
}

// 읽고 → 고치고 → 쓴다. 그사이 다른 곳(다른 창·클로디)이 바꿨으면 다시 읽어 그 위에 고친다. change 가 false 면 쓰지 않는다.
async function mutate(store, change, message) {
  for (let attempt = 0; ; attempt += 1) {
    const data = await store.read();
    if (change(data) === false) return data;
    try {
      await store.write(data, message);
      return data;
    } catch (e) {
      if (e.code !== 'conflict' || attempt >= 2) throw e;
      await wait(300 * (attempt + 1));
    }
  }
}

/* ---------- 화면 */

export class Requests {
  /* source, model, msg, go(i): 장으로, askToken(error, {title, go}): 토큰 묻기, isDirty(): 저장하지 않은 고침이 있나,
     picked(): 하나만 고른 상자의 글('' 이면 없음), showTab(focus): 왼쪽 칸을 이 탭으로 */
  constructor({ source, model, msg, go, askToken, isDirty, picked, showTab }) {
    Object.assign(this, { source, model, msg, go, askToken, isDirty, picked, showTab });
    this.store = source.kind === 'github' ? new GithubStore(source) : new LocalStore(source);
    this.data = tidy(null, source.path);
    this.loaded = 0;                 // 마지막으로 읽은 때(0: 아직)
    this.busy = false;               // 읽거나 쓰는 중
    this.shown = false;              // 이 탭이 보이는 중
    this.filter = 'slide';
    this.editing = null;             // 고치는 중인 요청의 id
    this.confirm = null;             // 지우기를 한 번 누른 요청의 id — 한 번 더 누르면 지운다
    this.stash = '';                 // 고치기를 누를 때 칸에 쓰던 새 요청 글 — 고치기를 마치면 돌려놓는다
    this.error = '';
    this.bootAt = Date.now();
  }

  attach() {
    const local = this.source.kind !== 'github';
    $('reqNote').textContent = local
      ? '보낸 요청은 클로디가 이 파일을 직접 고칩니다. 요청은 이 PC 에만 남습니다.'
      : '보낸 요청은 클로디가 저장된 덱을 직접 고칩니다. 요청 글은 공개 저장소에 그대로 남으니 비밀번호·개인 정보는 적지 마세요.';
    $('reqOpen').addEventListener('click', () => {
      this.showTab(false);
      $('reqText').focus();
    });
    $('reqForm').addEventListener('submit', (e) => e.preventDefault());
    $('reqSend').addEventListener('click', () => this.send());
    $('reqText').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        this.send();
      }
    });
    $('reqText').addEventListener('input', () => this.update());
    for (const id of ['reqScopeSlide', 'reqScopeDeck']) $(id).addEventListener('change', () => this.update());
    $('reqPrev').addEventListener('click', () => this.go(this.model.cur - 1));
    $('reqNext').addEventListener('click', () => this.go(this.model.cur + 1));
    $('reqCancel').addEventListener('click', () => this.stopEdit(true));
    $('reqCopy').addEventListener('click', () => this.copy());
    $('reqRefresh').addEventListener('click', () => this.load());
    $('reqClear').addEventListener('click', () => this.clearDone());
    $('reqReload').addEventListener('click', () => location.reload());
    $('reqShowSlide').addEventListener('click', () => this.setFilter('slide'));
    $('reqShowAll').addEventListener('click', () => this.setFilter('all'));
    $('reqList').addEventListener('click', (e) => this.onListClick(e));
    if (!this.store.ok) {
      this.error = '이 덱은 덱 폴더(decks/) 밖에 있어 요청을 남길 곳이 없습니다 — ‘글로 복사’로 클로디에게 전하세요.';
    }
    this.update();
    this.render();
  }

  /* ---------- 앱이 알려 주는 일 */

  // 왼쪽 칸의 탭이 바뀌었다
  onTab(on) {
    this.shown = on;
    if (!on) return;
    this.update();
    this.render();                    // 탭이 닫힌 동안 장을 넘겼을 수 있다 — ‘이 장’ 목록을 지금 장으로
    if (this.store.ok && !this.busy && Date.now() - this.loaded > FRESH_MS) this.load();
  }

  onSlide() {
    if (!this.shown) return;
    this.update();
    this.render();
  }

  onSelect() { if (this.shown) this.update(); }
  onDirty() { if (this.shown) $('reqDirty').hidden = !this.isDirty(); }

  /* ---------- 지금 장·범위 */

  get scope() { return $('reqScopeDeck').checked ? 'deck' : 'slide'; }

  // 요청이 가리키는 장의 번호(0부터) — 덱 전체 요청이나 찾지 못한 장은 -1. 빌더 덱은 장 이름표(data-key)로, 아니면 차례로.
  slideOf(it) {
    if (it.scope !== 'slide') return -1;
    const slides = this.model.slides;
    if (it.key) {
      const i = slides.findIndex((s) => s.getAttribute('data-key') === it.key);
      if (i >= 0) return i;
    }
    return it.n >= 1 && it.n <= slides.length ? it.n - 1 : -1;
  }

  pending() { return this.data.items.filter((it) => it.status !== 'done'); }

  update() {
    const m = this.model;
    const deck = this.scope === 'deck';
    const editing = this.editing ? this.data.items.find((it) => it.id === this.editing) : null;
    let where = '';
    if (editing) {
      const i = this.slideOf(editing);
      where = `보낸 요청을 고치는 중 — ${editing.scope === 'deck' ? '덱 전체' : `${i >= 0 ? i + 1 : editing.n}장`}`;
    } else if (deck) {
      where = `덱 전체 — ${m.slides.length}장 모두`;
    } else {
      where = `${m.cur + 1}장 · ${m.titleOf(m.current) || '(제목 없음)'}`;
    }
    $('reqWhere').textContent = where;
    $('reqWhere').title = where;
    for (const id of ['reqScopeSlide', 'reqScopeDeck']) $(id).disabled = !!editing;
    $('reqPrev').disabled = m.cur <= 0;
    $('reqNext').disabled = m.cur >= m.slides.length - 1;
    const picked = !deck && !editing ? clean(this.picked()).slice(0, PICK_MAX) : '';
    $('reqPickRow').hidden = !picked;
    $('reqPickText').textContent = picked ? `고른 상자도 알리기 — “${picked.length > 40 ? `${picked.slice(0, 40)}…` : picked}”` : '';
    $('reqText').placeholder = deck
      ? '덱 전체를 어떻게 고칠까요?\n예) 모든 장의 ‘플랫폼’을 ‘통합 플랫폼’으로 바꿔줘'
      : '이 장을 어떻게 고칠까요?\n예) 제목을 더 짧게, 표의 3차년도 열을 굵게 해줘';
    $('reqDirty').hidden = !this.isDirty();
    const left = TEXT_MAX - $('reqText').value.length;
    $('reqLeft').textContent = left < 200 ? `${left}자 남음` : '';
    $('reqSend').textContent = this.busy ? '보내는 중…' : editing ? '고쳐 보내기' : '보내기';
    $('reqSend').disabled = this.busy || !this.store.ok;
    $('reqCancel').hidden = !editing;
    $('reqRefresh').disabled = this.busy || !this.store.ok;
  }

  setFilter(f) {
    this.filter = f;
    this.render();
  }

  /* ---------- 읽기 */

  async load(quiet = false) {
    if (this.busy || !this.store.ok) return;
    this.busy = true;
    this.error = '';
    this.update();
    this.render();
    $('reqState').textContent = '요청을 불러오는 중…';
    try {
      this.data = await this.store.read();
      this.loaded = Date.now();
      this.dropGoneEdit();
    } catch (e) {
      this.error = e.message;
      if (e.forget) this.source.forgetToken();
      if (!quiet) this.msg(e.message, 'err', 12000);
    } finally {
      this.busy = false;
      this.update();
      this.render();
    }
  }

  // 고치던 요청이 목록에서 사라졌거나 끝났으면(다른 창에서 지움·클로디가 고침) 고치기를 푼다 — 칸의 글은 새 요청으로 남는다
  dropGoneEdit() {
    if (!this.editing) return;
    const it = this.data.items.find((x) => x.id === this.editing);
    if (it && it.status !== 'done') return;
    this.editing = null;
    this.stash = '';
    this.msg('고치던 요청이 그사이 지워졌거나 끝났습니다 — 칸의 글은 새 요청으로 보낼 수 있습니다.', 'warn', 9000);
  }

  /* ---------- 쓰기 */

  // 요청 파일을 고쳐 쓴다 — 토큰이 없으면 묻고, 토큰이 틀렸으면 다시 묻는다. 썼으면 true.
  async commit(change, message, what) {
    if (this.busy) {
      this.msg('앞의 일(읽기·보내기)이 끝난 뒤에 다시 눌러 주세요.', 'warn');
      return false;
    }
    if (!this.store.ok) {
      this.msg(this.error, 'warn', 12000);
      return false;
    }
    const ask = { title: 'GitHub 토큰으로 요청 보내기', go: '보내기' };
    let tokenError = '';
    for (;;) {
      if (!this.source.hasToken() && !(await this.askToken(tokenError, ask))) {
        this.msg(tokenError ? `${what} 못했습니다 — ${tokenError}` : `${what} 않았습니다 — 토큰 없이 전하려면 ‘글로 복사’로 복사해 클로디에게 붙여 넣으세요.`,
          tokenError ? 'err' : 'warn', 12000);
        return false;
      }
      this.busy = true;
      this.update();
      try {
        this.data = await mutate(this.store, change, message);
        this.loaded = Date.now();
        this.error = '';
        return true;                        // (고치던 요청이 그사이 사라졌는지는 부른 쪽이 알린다)
      } catch (e) {
        if (e.code !== 'token') {
          this.msg(e.message, 'err', 15000);
          return false;
        }
        this.source.forgetToken();          // 틀린 토큰은 버리고 다시 묻는다
        tokenError = e.message;
      } finally {
        this.busy = false;
        this.update();
        this.render();
      }
    }
  }

  // 지금 칸의 글로 만든 요청 하나 — 고른 범위·지금 장·고른 상자
  draft(text) {
    const m = this.model;
    const slide = this.scope === 'slide';
    const s = m.current;
    return tidyItem({
      id: newId(),
      at: new Date().toISOString(),
      scope: slide ? 'slide' : 'deck',
      n: m.cur + 1,
      key: s.getAttribute('data-key') || '',
      title: m.titleOf(s),
      pick: slide && $('reqPick').checked ? clean(this.picked()).slice(0, PICK_MAX) : '',
      base: this.source.version,
      text,
      status: 'open',
    });
  }

  async send() {
    const box = $('reqText');
    const text = box.value.trim();
    if (!text) {
      this.msg('고칠 내용을 적어 주세요.', 'warn');
      box.focus();
      return;
    }
    const name = this.source.fileName;
    if (this.editing) {
      const id = this.editing;
      let found = false;
      const ok = await this.commit((data) => {
        const it = data.items.find((x) => x.id === id);
        found = !!it;
        if (!it || (it.text === text && it.status === 'open')) return false;
        it.text = text;
        it.status = 'open';                // 답이 달린 요청도 고치면 다시 기다린다(답은 그대로 보인다)
        return true;
      }, `docs: 수정 요청 고침 — ${name}(웹 편집기)`, '요청을 고치지');
      if (!ok) return;
      this.stopEdit(true);
      this.msg(found ? '요청을 고쳐 보냈습니다.' : '그 요청은 이미 지워졌습니다.', found ? 'ok' : 'warn');
      return;
    }
    const item = this.draft(text);
    const where = item.scope === 'slide' ? ` ${item.n}장` : ' 덱 전체';
    const ok = await this.commit((data) => {
      data.items.push(item);
      if (data.items.length > ITEMS_MAX) data.items.splice(0, data.items.length - ITEMS_MAX);
    }, `docs: 수정 요청 —${where} · ${name}(웹 편집기)`, '요청을 보내지');
    if (!ok) return;
    box.value = '';
    this.update();
    this.msg(this.isDirty()
      ? '요청을 보냈습니다 — 저장하지 않은 고침이 있습니다. 클로디는 저장된 판을 고치니 먼저 저장해 두세요.'
      : '요청을 보냈습니다 — 클로디가 덱을 고친 뒤 이 탭에 답을 남깁니다.', this.isDirty() ? 'warn' : 'ok', 10000);
  }

  startEdit(id) {
    const it = this.data.items.find((x) => x.id === id);
    if (!it || it.status === 'done') return;
    const box = $('reqText');
    if (!this.editing) this.stash = box.value;
    this.editing = id;
    this.confirm = null;
    box.value = it.text;
    this.update();
    this.render();
    box.focus();
  }

  stopEdit(clear) {
    if (!this.editing) return;
    this.editing = null;
    if (clear) $('reqText').value = this.stash;      // 고치기 전에 쓰던 글이 있었으면 그 글로
    this.stash = '';
    this.update();
    this.render();
  }

  async remove(id) {
    const ok = await this.commit((data) => {
      const i = data.items.findIndex((x) => x.id === id);
      if (i < 0) return false;
      data.items.splice(i, 1);
      return true;
    }, `docs: 수정 요청 지움 — ${this.source.fileName}(웹 편집기)`, '요청을 지우지');
    if (ok && this.editing === id) this.stopEdit(true);
    if (ok) this.msg('요청을 지웠습니다.');
  }

  async clearDone() {
    const ok = await this.commit((data) => {
      const keep = data.items.filter((x) => x.status !== 'done');
      if (keep.length === data.items.length) return false;
      data.items = keep;
      return true;
    }, `docs: 끝난 수정 요청 지움 — ${this.source.fileName}(웹 편집기)`, '끝난 요청을 지우지');
    if (ok) this.msg('끝난 요청을 목록에서 지웠습니다.');
  }

  // 토큰 없이 전하기 — 요청을 글로 복사해 클로디에게 붙여 넣는다
  async copy() {
    const text = $('reqText').value.trim();
    if (!text) {
      this.msg('고칠 내용을 적어 주세요.', 'warn');
      $('reqText').focus();
      return;
    }
    const it = this.draft(text);
    const lines = ['[html-slides 수정 요청]', `덱: ${this.source.title} (${this.source.path || this.source.fileName})`];
    lines.push(it.scope === 'slide'
      ? `범위: ${it.n}장 · ${it.title || '(제목 없음)'}${it.key ? ` (key ${it.key})` : ''}`
      : '범위: 덱 전체');
    if (it.pick) lines.push(`고른 상자: “${it.pick}”`);
    lines.push(`요청: ${it.text}`);
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      this.msg('요청을 글로 복사했습니다 — 클로디와의 대화에 붙여 넣으세요(보낸 요청 목록에는 남지 않습니다).', 'ok', 9000);
    } catch (e) {
      this.msg('복사하지 못했습니다 — 브라우저가 클립보드 쓰기를 막았습니다.', 'err', 9000);
    }
  }

  /* ---------- 목록 */

  onListClick(e) {
    const go = e.target.closest('[data-go]');
    if (go) { this.go(Number(go.dataset.go)); return; }
    const edit = e.target.closest('[data-edit]');
    if (edit) { this.startEdit(edit.dataset.edit); return; }
    const del = e.target.closest('[data-del]');
    if (!del) return;
    const id = del.dataset.del;
    if (this.confirm !== id) {            // 한 번 더 눌러야 지운다
      this.confirm = id;
      this.render();
      const again = $('reqList').querySelector(`[data-del="${id}"]`);
      if (again) again.focus();
      return;
    }
    this.confirm = null;
    this.remove(id);
  }

  row(it) {
    const i = this.slideOf(it);
    const when = Date.parse(it.at);
    const at = Number.isFinite(when) ? stamp(when).slice(5) : '';
    const where = it.scope === 'deck'
      ? h('span', { class: 'req-wh' }, '덱 전체')
      : i >= 0
        ? h('button', { type: 'button', class: 'ix-go', 'data-go': String(i), title: `${i + 1}장으로` }, String(i + 1))
        : h('span', { class: 'req-wh', title: '지금 덱에서 찾지 못한 장' }, `${it.n}장?`);
    const title = it.scope === 'slide' ? (i >= 0 ? this.model.titleOf(this.model.slides[i]) : it.title) || '(제목 없음)' : '모든 장';
    const kids = [
      h('div', { class: 'req-h' }, where, h('span', { class: 'req-t', title }, title),
        h('span', { class: `req-st ${it.status}` }, STATUS[it.status])),
      h('p', { class: 'req-x' }, it.text),
    ];
    if (it.pick) kids.push(h('p', { class: 'req-pk' }, `고른 상자 — “${it.pick}”`));
    if (it.reply && it.reply.note) {
      const rt = Date.parse(it.reply.at);
      kids.push(h('p', { class: 'req-re' }, h('b', null, '클로디'), ` ${it.reply.note}`,
        Number.isFinite(rt) ? h('span', { class: 'req-at' }, ` · ${stamp(rt).slice(5)}`) : null));
    }
    const sure = this.confirm === it.id;
    kids.push(h('div', { class: 'req-acts' },
      h('span', { class: 'req-at' }, at),
      it.status !== 'done' ? h('button', { type: 'button', class: 'req-b', 'data-edit': it.id, disabled: this.busy }, '고치기') : null,
      h('button', { type: 'button', class: `req-b${sure ? ' sure' : ''}`, 'data-del': it.id, disabled: this.busy },
        sure ? '정말 지우기' : '지우기')));
    return h('li', { class: `req${this.editing === it.id ? ' editing' : ''}`, 'data-id': it.id, 'data-status': it.status }, ...kids);
  }

  render() {
    const items = this.data.items;
    const cur = this.model.cur;
    const here = items.filter((it) => this.slideOf(it) === cur);
    const list = (this.filter === 'slide' ? here : items).slice().reverse();        // 새것부터
    $('reqShowSlide').setAttribute('aria-pressed', String(this.filter === 'slide'));
    $('reqShowAll').setAttribute('aria-pressed', String(this.filter === 'all'));
    $('reqShowSlide').textContent = `이 장 ${here.length}`;
    $('reqShowAll').textContent = `전체 ${items.length}`;
    $('reqClear').hidden = !items.some((it) => it.status === 'done');
    $('reqClear').disabled = this.busy;
    $('reqList').replaceChildren(...list.map((it) => this.row(it)));
    let state = '';
    if (this.error) state = this.error;
    else if (!this.loaded && this.store.ok) state = this.busy ? '요청을 불러오는 중…' : '';
    else if (!items.length) state = '아직 보낸 요청이 없습니다.';
    else if (!list.length) state = '이 장에 보낸 요청은 없습니다 — ‘전체’에 다른 장의 요청이 있습니다.';
    $('reqState').textContent = state;
    $('reqState').classList.toggle('err', !!this.error);
    // 편집기를 연 뒤에 클로디가 고친 요청이 있으면, 열린 덱은 옛 판이다
    const fresh = items.some((it) => it.status === 'done' && it.reply && Date.parse(it.reply.at) > this.bootAt);
    $('reqStale').hidden = !fresh;
    const n = this.pending().length;
    for (const id of ['reqCount', 'reqOpenN']) {
      $(id).textContent = n ? String(n) : '';
      $(id).hidden = !n;
    }
    $('tabReq').title = `수정 요청 — 고칠 내용을 글로 적어 보내면 클로디가 덱을 고칩니다${n ? ` (기다리는 요청 ${n}건)` : ''}`;
    this.mark();
  }

  // 차례에 표시 — 기다리는 요청이 있는 장
  mark() {
    const want = new Set(this.pending().map((it) => this.slideOf(it)).filter((i) => i >= 0));
    for (const li of document.querySelectorAll('#toc li[data-i]')) {
      if (want.has(Number(li.dataset.i))) li.setAttribute('data-req', '');
      else li.removeAttribute('data-req');
    }
  }
}

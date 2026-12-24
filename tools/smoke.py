#!/usr/bin/env python3
"""
Globus smoke test (24.12.2026). Plays the game the way a person does, in a phone
sized browser, and checks the flows that must never break. Run before every push.

  python3 tools/smoke.py              # everything
  python3 tools/smoke.py guest pin    # only these scenarios
  python3 tools/smoke.py --list       # scenario names
  python3 tools/smoke.py --browser chromium
  python3 tools/smoke.py --app DIR    # test another copy of the game

Never touches the real table: the Firebase SDK is replaced by a small in-browser
fake with made-up players, and any request to a host that is not on ALLOWED is
blocked and fails the run. So it does NOT check Firestore itself or its rules.
Needs internet for d3, the world map, the flags and the fonts.
Exit code 1 on any failure. Needs: pip install playwright (WebKit / Chromium).

What counts as a failure, besides the checks inside each scenario:
  - a JavaScript error or console.error
  - a request that failed, came back 400+, or went to an unexpected host
  - a screen that is wider than the phone
"""
import argparse, functools, http.server, json, os, re, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
SPEED = 5            # the game's own waits run this much faster
ALLOWED = {'127.0.0.1', 'cdn.jsdelivr.net', 'flagcdn.com', 'fonts.googleapis.com', 'fonts.gstatic.com'}
PLAY = {'A': 'btn-game-mode-a', 'B': 'btn-game-mode-b', 'C': 'btn-cap-mode-c', 'D': 'btn-cap-mode-d',
        'flags': 'btn-game-flags'}
QUIT = {'A': 'btn-game-quit', 'B': 'btn-game-quit', 'C': 'btn-caps-quit', 'D': 'btn-caps-quit', 'flags': 'btn-flags-quit'}

def player(name, points=0, pin='', passed=True, **more):
    return dict(name=name, avatar='🦊', pin=pin, points=points, countriesLearned={}, capitalsLearned={},
                prizesEarned=[p for p in (500, 1500, 4000, 8000, 15000) if points >= p], levelsCompleted=[],
                continentsPassed=passed, levelStars={}, starsPerGame={}, roundsPerGame={}, badges=[],
                discovered=[], **more)

PLAYERS = [player('בדיקה-אלף', 700, '1111'), player('בדיקה-בית', 300), player('בדיקה-גימל', 20, passed=False)]

# Same calls the game makes, same complaints as the real SDK (undefined values, '/' in an id)
FAKE_FIREBASE = """
(() => {
  const KEY = '__fake_db';
  const read = () => JSON.parse(localStorage.getItem(KEY) || '{}');
  const subs = [];
  const snap = () => ({ docs: Object.values(read()).sort((a, b) => b.points - a.points).map(p => ({ data: () => p })) });
  const write = d => { localStorage.setItem(KEY, JSON.stringify(d)); setTimeout(() => subs.forEach(f => f(snap())), 0); };
  const log = x => { const w = JSON.parse(localStorage.getItem('__fake_writes') || '[]'); w.push(x);
                     localStorage.setItem('__fake_writes', JSON.stringify(w)); };
  const doc = id => {
    if (!id || id.includes('/')) throw new Error('Invalid document reference: ' + id);
    return {
      set: async v => {
        for (const k in v) if (v[k] === undefined) throw new Error('Unsupported field value: undefined in ' + k);
        if (/[<>]/.test(v.name + v.avatar)) throw new Error('permission-denied');
        log('set ' + id); const d = read(); d[id] = JSON.parse(JSON.stringify(v)); write(d); },
      delete: async () => { log('delete ' + id); const d = read(); delete d[id]; write(d); } };
  };
  const q = { onSnapshot(ok, bad) {
    if (window.__dbDown) { setTimeout(() => bad(new Error('test: table is down')), 0); return; }
    subs.push(ok); setTimeout(() => ok(snap()), 0); } };
  window.firebase = { initializeApp() {}, firestore: () => ({ collection: () => ({ doc, orderBy: () => q }) }) };
})();
"""

class NoCache(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Cache-Control', 'no-store'); super().end_headers()
    def log_message(self, *a): pass

class Quiet(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address): pass

class Fail(Exception): pass

def check(ok, msg):
    if not ok: raise Fail(msg)

# ── One phone, one visitor ───────────────────────────────────────────────────
class Phone:
    def __init__(self, browser, url, players=PLAYERS, storage=None, db_down=False):
        self.url, self.problems, self.dialogs, self.expect_errors = url, [], [], db_down
        self.ctx = browser.new_context(viewport={'width': 375, 'height': 667}, has_touch=True,
                                       device_scale_factor=2, locale='he-IL')
        seed = {'__fake_db': json.dumps({p['name']: p for p in players}), '__fake_writes': '[]', **(storage or {})}
        self.ctx.add_init_script("""(() => {
          const s = %s; if (!localStorage.getItem('__fake_db')) for (const k in s) localStorage.setItem(k, s[k]);
          window.__dbDown = %s;
          const st = window.setTimeout; window.setTimeout = (f, ms, ...a) => st(f, (ms || 0) / %d, ...a);
        })();""" % (json.dumps(seed), json.dumps(db_down), SPEED))
        self.ctx.route('**/*', self._route)
        self.page = p = self.ctx.new_page()
        p.set_default_timeout(8000)
        p.on('pageerror', lambda e: self.problems.append('JavaScript error: %s' % e))
        p.on('console', lambda m: m.type == 'error' and not self.expect_errors
             and self.problems.append('console.error: %s' % m.text))
        p.on('response', lambda r: r.status >= 400 and self.problems.append('%d %s' % (r.status, r.url)))
        p.on('dialog', self._dialog)
        self.open()

    def _route(self, route):
        u = urlparse(route.request.url)
        if u.scheme in ('data', 'blob'): return route.continue_()
        if u.hostname == 'www.gstatic.com' and '/firebasejs/' in u.path:
            return route.fulfill(content_type='text/javascript', body=FAKE_FIREBASE if 'app-compat' in u.path else '')
        if u.hostname in ALLOWED: return route.continue_()
        self.problems.append('blocked a request to %s' % u.hostname)
        route.abort()

    def _dialog(self, d):
        self.dialogs.append(d.message); d.accept()

    def open(self):
        self.page.goto(self.url)
        self.wait('screen-loading' if self.expect_errors else 'screen-home')

    def js(self, code, arg=None): return self.page.evaluate(code, arg)
    def tap(self, id): self.page.click('#' + id)
    def text(self, id): return self.page.inner_text('#' + id).strip()
    def shown(self, id): return self.page.is_visible('#' + id)
    def table(self): return self.js("JSON.parse(localStorage.getItem('__fake_db'))")
    def writes(self): return self.js("JSON.parse(localStorage.getItem('__fake_writes'))")

    def wait(self, id):
        try: self.page.wait_for_selector('#' + id, state='visible')
        except Exception: raise Fail('%s did not open (on screen: %s)' % (id, self.where()))
        self.fits()

    def where(self):
        return self.js("[...document.querySelectorAll('.screen:not(.hidden),.modal-overlay:not(.hidden)')].map(e=>e.id).join(', ')")

    def fits(self):
        extra = self.js("document.documentElement.scrollWidth - innerWidth")
        if extra > 1: self.problems.append('%s is %dpx wider than the phone' % (self.where(), extra))

    def dialog(self, part, action):
        n = len(self.dialogs); action(); self.page.wait_for_timeout(50)
        check(any(part in d for d in self.dialogs[n:]), 'no message with "%s"' % part)

    # ── map ──
    def tap_map(self, selector, zoom=None):
        """A real tap on the shape. A small or hidden one is dragged to the middle and zoomed in first."""
        spot = """sel => { const el = document.querySelector(sel); if (!el) return null;
          const r = el.getBoundingClientRect(), N = 32, hit = [];
          for (let i = 0; i <= N; i++) { hit.push([]); for (let j = 0; j <= N; j++)
            hit[i].push(document.elementFromPoint(r.x + r.width * i / N, r.y + r.height * j / N) === el); }
          let best = null, bd = -1;                    // the spot furthest from the edge of the shape
          for (let i = 0; i <= N; i++) for (let j = 0; j <= N; j++) if (hit[i][j]) {
            let d = 1e9;
            for (let a = -1; a <= N + 1; a++) for (let b = -1; b <= N + 1; b++)
              if (!(hit[a] && hit[a][b])) d = Math.min(d, Math.hypot((a - i) * r.width / N, (b - j) * r.height / N));
            if (d > bd) { bd = d; best = [r.x + r.width * i / N, r.y + r.height * j / N, d]; } }
          return best; }"""
        p = self.js(spot, selector)
        if zoom and (not p or p[2] < 5):
            self.tap(zoom + '-reset'); self.page.wait_for_timeout(450)
            for _ in range(5):
                self.drag_to_middle(selector)
                p = self.js(spot, selector)
                if p and p[2] >= 5: break
                self.tap(zoom + '-in'); self.page.wait_for_timeout(350)
        check(p, 'nothing to tap on the map for %s' % selector)
        self.page.touchscreen.tap(p[0], p[1])

    def drag_to_middle(self, selector):
        x0, y0, m = 187, 380, self.page.mouse
        for _ in range(8):
            x, y = self.js("s => { const r = document.querySelector(s).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }", selector)
            dx, dy = max(-150, min(150, x0 - x)), max(-150, min(150, y0 - y))
            if abs(dx) < 25 and abs(dy) < 25: return
            m.move(x0, y0); m.down(); m.move(x0 + dx / 2, y0 + dy / 2); m.move(x0 + dx, y0 + dy); m.up()

    # ── games: the right answer is worked out from what the player sees ──
    def answer(self, game, right=True):
        if game == 'flags':
            iso = re.search(r'/(\w+)\.png', self.page.get_attribute('#flags-img', 'src')).group(1).upper()
            cid, box = self.js("i => COUNTRIES.find(c => c.iso2.toUpperCase() === i).id", iso), 'flags-choice-buttons'
        elif game == 'B':
            cid, box = self.js("Number(document.querySelector('#map-container .highlighted').id.slice(3))"), 'choice-buttons'
        elif game == 'C':
            cap = re.search('"(.+)"', self.text('caps-question-text')).group(1)
            cid, box = self.js("c => Number(Object.keys(CAPITALS).find(k => CAPITALS[k].capital === c))", cap), 'caps-choice-buttons'
        else:
            q = self.text('question-text' if game == 'A' else 'caps-question-text')
            name = re.search('נמצאת (.+)\\?', q).group(1) if game == 'A' else q.split('בירת ', 1)[1]
            cid = self.js("n => COUNTRIES.find(c => c.nameHe === n).id", name)
            box = None
        if box:
            btns = self.page.locator('#%s .choice-btn' % box)
            check(btns.count() == 4, '%s shows %d answers, not 4' % (game, btns.count()))
            sel = '#%s .choice-btn%s' % (box, '[data-country-id="%s"]' % cid if right else ':not([data-country-id="%s"])' % cid)
            check(self.page.locator(sel).count(), '%s: the right answer is not among the four' % game)
            self.page.locator(sel).first.click()
        else:
            m = '#map-container' if game == 'A' else '#caps-map-container'
            self.tap_map('%s #cp-%s' % (m, cid if right else (76 if cid != 76 else 643)),   # Brazil, else Russia
                         'btn-zoom' if game == 'A' else 'btn-caps-zoom')

    def start(self, game):
        self.tap(PLAY[game]); self.wait('screen-setup'); self.tap('btn-start-game')
        self.ready(game)

    def ready(self, game):
        self.wait({'flags': 'screen-flags-game', 'C': 'screen-caps-game', 'D': 'screen-caps-game'}.get(game, 'screen-game'))
        self.page.wait_for_function("g => { const t = i => document.getElementById(i).textContent;"
            "return g === 'flags' ? document.querySelectorAll('#flags-choice-buttons button').length"
            " : t(g === 'C' || g === 'D' ? 'caps-progress-text' : 'progress-text').startsWith('1 /')"
            " && !t(g === 'C' || g === 'D' ? 'caps-question-text' : 'question-text').includes('טוען') }", arg=game)

    def round(self, game, wrong=0):
        """Ten questions, the first `wrong` of them answered wrong. Ends on the summary."""
        prog = {'flags': 'flags-progress-text', 'C': 'caps-progress-text', 'D': 'caps-progress-text'}.get(game, 'progress-text')
        for i in range(10):
            check(self.text(prog) == '%d / 10' % (i + 1), '%s: counter shows %s on question %d' % (game, self.text(prog), i + 1))
            if game == 'flags':
                self.page.wait_for_function("document.getElementById('flags-img').complete")
                check(self.js("document.getElementById('flags-img').naturalWidth"), 'a flag did not load')
            self.answer(game, right=i >= wrong)
            nxt = 'btn-caps-fb-next' if game == 'D' else 'btn-feedback-next'
            try: self.page.wait_for_selector('#' + nxt, state='visible')
            except Exception: raise Fail('%s: no feedback after question %d' % (game, i + 1))
            if game != 'D':
                good = self.text('feedback-title') == 'נכון!'
                check(good == (i >= wrong), '%s: question %d (%s) was marked the wrong way' % (game, i + 1, self.text('feedback-country')))
            self.tap(nxt)
        self.wait('screen-summary')
        check(self.text('summary-correct') == '%d / 10' % (10 - wrong), '%s: summary says %s' % (game, self.text('summary-correct')))

    def continents(self, wrong=0):
        self.tap('btn-game-continents'); self.wait('screen-continents')
        self.page.wait_for_selector('#cont-europe', state='attached')
        for i in range(6):
            self.page.wait_for_function("n => document.getElementById('cont-progress').textContent === n + ' / 6'", arg=i + 1)
            key = self.js("""n => ({'אירופה':'europe','אסיה':'asia','אפריקה':'africa','אמריקה הצפונית':'north-america',
                              'אמריקה הדרומית':'south-america','אוקיאניה':'oceania'})[n]""", self.text('cont-question-name'))
            self.tap_map('#cont-' + (key if i >= wrong else ('asia' if key != 'asia' else 'africa')))
        self.wait('cont-result')

    def switch_to(self, name, pin=None):
        self.tap('btn-switch-player'); self.wait('screen-profile-select')
        self.page.locator('.profile-select-card', has_text=name).click()
        if pin is not None:
            self.wait('modal-pin'); self.page.fill('#pin-entry-input', pin); self.tap('btn-pin-confirm')

    def new_player(self, name, pin=''):
        self.wait('modal-add-profile'); self.page.fill('#new-profile-name', name)
        self.page.fill('#new-profile-pin', pin); self.tap('btn-add-profile-confirm')

    def play(self): self.tap('btn-home-play'); self.wait('screen-dashboard')
    def locked(self): return self.page.locator('.action-btn.locked').count()

# ── Scenarios ────────────────────────────────────────────────────────────────
def guest(new):
    """אורח חדש: נכנס ישר, הכול פתוח, משחק בכל ששת המשחקים פעמיים, ושום דבר לא נכתב לטבלה"""
    p = new(); p.play()
    check(p.text('dash-name') == 'אורח', 'a new visitor is %s, not a guest' % p.text('dash-name'))
    check(p.locked() == 0, '%d games look locked for a guest' % p.locked())
    check('500' in p.text('dash-next-prize'), 'next prize for a guest: %s' % p.text('dash-next-prize'))
    for g in PLAY:
        p.start(g); p.round(g, wrong=4); p.tap('btn-summary-home'); p.wait('screen-dashboard')
        p.start(g)                                     # a second round must open too
        p.dialog('לצאת', lambda: p.tap(QUIT[g]))
        p.wait('screen-dashboard')
    p.continents(wrong=2); p.tap('btn-cont-again')
    p.page.wait_for_function("document.getElementById('cont-progress').textContent === '1 / 6'")
    p.tap('btn-cont-quit'); p.wait('screen-dashboard')
    check(not p.writes(), 'a guest wrote to the table: %s' % p.writes())

def quitting(new):
    """יציאה באמצע משחק: המשחק הבא שבוחרים הוא זה שנפתח"""
    wrong = []
    for first in PLAY:
        for then in ('A', 'B'):                        # C, D and flags name themselves; A and B rely on what was left
            if first == then: continue
            p = new(); p.play(); p.start(first); p.tap(QUIT[first]); p.wait('screen-dashboard')
            p.tap(PLAY[then]); p.wait('screen-setup'); p.tap('btn-start-game'); p.page.wait_for_timeout(300)
            if not p.shown('screen-game'): wrong.append('%s then %s opens %s' % (first, then, p.where()))
    check(not wrong, 'quit, then pick another game: ' + ' | '.join(wrong))

def pin(new):
    """שחקן קיים עם קוד: קוד שגוי נדחה, קוד נכון נכנס, והמכשיר זוכר אותו"""
    p = new(); p.play(); p.switch_to('בדיקה-אלף', '9999')
    check(p.shown('pin-error') and p.shown('modal-pin'), 'a wrong code was not refused')
    p.page.fill('#pin-entry-input', '1111'); p.tap('btn-pin-confirm'); p.wait('screen-dashboard')
    check(p.text('dash-name') == 'בדיקה-אלף' and p.text('dash-points') == '700', 'the player did not load')
    check('1500' in p.text('dash-next-prize'), 'next prize at 700 points: %s' % p.text('dash-next-prize'))
    p.open(); p.play()
    check(p.text('dash-name') == 'בדיקה-אלף', 'the device forgot the last player')
    p.tap('btn-switch-player'); p.tap('btn-profile-guest'); p.open(); p.play()
    check(p.text('dash-name') == 'אורח', 'after choosing guest the device still opens the old player')

def saving(new):
    """ניקוד: סיבוב של שחקן בכל משחק נשמר בטבלה, ונשאר אחרי טעינה מחדש"""
    p = new(); p.play(); p.switch_to('בדיקה-בית'); p.wait('screen-dashboard')
    for g in ('flags', 'A', 'C', 'D'):
        before = p.table()['בדיקה-בית']['points']
        p.start(g); p.round(g, wrong=1)
        shown = int(re.search(r'\d+', p.text('summary-score')).group())
        got = p.table()['בדיקה-בית']['points'] - before
        check(shown > 0 and got == shown, '%s: summary shows %d points, table got %d' % (g, shown, got))
        p.page.wait_for_timeout(8000 / SPEED)          # let the prize screens come and go
        while p.shown('screen-prize'):
            p.tap('btn-prize-continue'); p.page.wait_for_timeout(300)
        if p.shown('screen-summary'): p.tap('btn-summary-home')
        p.wait('screen-dashboard')
    total = p.table()['בדיקה-בית']['points']
    p.open(); p.play()
    check(p.text('dash-points').replace(',', '') == str(total), 'points after reload: %s, table: %d' % (p.text('dash-points'), total))

def verify(new):
    """זהה מדינות: אחרי 8 נכונות נפתח סיבוב הבדיקה על המפה, ואפשר לסיים אותו"""
    p = new(); p.play(); p.switch_to('בדיקה-בית'); p.wait('screen-dashboard')
    p.start('B'); p.round('B')
    check(p.shown('btn-start-verification') and not p.shown('btn-play-again'), 'the map check was not offered')
    p.page.wait_for_timeout(8000 / SPEED)
    if p.shown('screen-prize'): raise Fail('a prize screen covered the map check')
    p.tap('btn-start-verification'); p.ready('A'); p.round('A')
    check(p.shown('btn-summary-home'), 'no way home after the map check')

def newplayer(new):
    """שחקן חדש: שם תפוס, סימנים אסורים וקוד קצר נדחים. משחק היבשות פותח את השאר"""
    p = new(); p.play(); p.tap('btn-switch-player'); p.tap('btn-profile-sel-add')
    p.dialog('כבר קיים', lambda: p.new_player('בדיקה-אלף'))
    p.dialog('אי אפשר', lambda: p.new_player('<b>x'))
    p.dialog('4 ספרות', lambda: p.new_player('בדיקה-חדש', '12'))
    p.new_player('בדיקה-חדש', '4321'); p.wait('screen-dashboard')
    check(p.text('dash-name') == 'בדיקה-חדש', 'the new player did not go straight to the games')
    check(p.table().get('בדיקה-חדש', {}).get('pin') == '4321', 'the new player was not saved')
    check(p.locked() == 5, '%d games locked before the continents game, not 5' % p.locked())
    p.dialog('קודם צריך', lambda: p.tap('btn-game-mode-b'))
    p.continents(wrong=1); p.tap('btn-cont-home'); p.wait('screen-dashboard')
    check(p.locked() == 0, 'passing the continents game did not open the others')
    check(p.table()['בדיקה-חדש']['continentsPassed'] is True, 'passing the continents game was not saved')

def keep(new):
    """אורח שיוצר חשבון בסוף סיבוב שומר את הנקודות שהרוויח"""
    p = new(); p.play(); p.start('A'); p.round('A')
    score = int(re.search(r'\d+', p.text('summary-score')).group())
    p.tap('btn-summary-create-account'); p.new_player('בדיקה-אורח')
    p.tap('btn-summary-home'); p.wait('screen-dashboard')
    check(p.text('dash-name') == 'בדיקה-אורח', 'the guest did not become the new player')
    check(p.table()['בדיקה-אורח']['points'] == score, 'the guest earned %d, saved %s' % (score, p.table()['בדיקה-אורח']['points']))

def table(new):
    """הטבלה: סדר לפי נקודות, עריכה, מחיקה עם קוד, ומפה חופשית"""
    p = new()
    check(p.page.locator('#home-top-3 .profile-name').all_inner_texts() == [x['name'] for x in PLAYERS], 'top 3 order is wrong')
    p.tap('btn-home-leaderboard'); p.wait('screen-profiles')
    card = lambda n: p.page.locator('#profiles-grid .profile-card', has_text=n)
    card('בדיקה-בית').locator('.btn-profile-edit').click()
    p.new_player('בדיקה-שם'); p.page.wait_for_timeout(100)
    check('בדיקה-שם' in p.table() and 'בדיקה-בית' not in p.table(), 'renaming a player failed')
    check(p.table()['בדיקה-שם']['points'] == 300, 'renaming lost the points')
    card('בדיקה-אלף').locator('.btn-profile-delete').click()
    p.wait('modal-pin'); check('בדיקה-אלף' in p.table(), 'deleted before the code was entered')
    p.page.fill('#pin-entry-input', '1111'); p.tap('btn-pin-confirm'); p.page.wait_for_timeout(100)
    check('בדיקה-אלף' not in p.table(), 'deleting with the right code failed')
    p.tap('btn-profiles-back'); p.tap('btn-home-explore'); p.wait('screen-explore')
    p.page.wait_for_selector('.country-labels', state='attached'); p.tap_map('#explore-map-container #cp-76')
    check('ברזיל' in p.text('explore-info-content'), 'tapping Brazil on the free map shows: %s' % p.text('explore-info-content'))

def device(new):
    """מקרי קצה במכשיר: שחקן שנמחק, פרופיל שנשמר רק במכשיר, וטבלה שלא עונה"""
    p = new(storage={'globus.lastPlayer': 'נמחק'}); p.play()
    check(p.text('dash-name') == 'אורח', 'a deleted last player did not fall back to guest')
    p = new(storage={'globus.profiles.v1': json.dumps([player('בדיקה-מקומי', 40)])}); p.page.wait_for_timeout(100)
    check(p.table().get('בדיקה-מקומי', {}).get('points') == 40, 'a profile kept on the device did not move to the table')
    p = new(db_down=True); p.wait('loading-error')

SCENARIOS = {f.__name__: f for f in (guest, saving, verify, quitting, pin, newplayer, keep, table, device)}

# ── Checks that need no browser ──────────────────────────────────────────────
def files(app):
    html = open(os.path.join(app, 'index.html'), encoding='utf-8').read()
    js = open(os.path.join(app, 'js', 'app.js'), encoding='utf-8').read()
    tags = re.findall(r'(?:src|href)="((?:js|css)/[^"]+)"', html)
    vers = {t.partition('?v=')[2] for t in tags}
    check(len(vers) == 1 and vers != {''}, 'the ?v= numbers in index.html differ: %s' % sorted(vers))
    reg = set(re.findall(r"'(screen-[\w-]+)'", js[js.index('const SCREENS'):js.index('];', js.index('const SCREENS'))]))
    miss = set(re.findall(r'id="(screen-[\w-]+)" class="screen', html)) - reg - {'screen-feedback'}   # an overlay
    check(not miss, 'screens missing from SCREENS in app.js: %s' % sorted(miss))
    git = lambda *a: subprocess.run(['git', '-C', app, *a], capture_output=True, text=True)
    live = git('show', 'origin/main:./index.html')
    if live.returncode == 0 and git('diff', '--quiet', 'origin/main', '--', 'js', 'css').returncode == 1:
        check(set(re.findall(r'\?v=(\d+)', live.stdout)) != vers, 'js/css changed but ?v=%s was not bumped' % vers.pop())

def main():
    a = argparse.ArgumentParser()
    a.add_argument('only', nargs='*'); a.add_argument('--list', action='store_true')
    a.add_argument('--browser', choices=['webkit', 'chromium'])   # default: WebKit (iPhone engine) if installed
    a.add_argument('--app', default=os.path.join(HERE, '..'))
    a.add_argument('--jobs', type=int, default=4, help='scenarios at the same time')
    o = a.parse_args(); app = os.path.abspath(o.app)
    if o.list:
        for n, f in SCENARIOS.items(): print('%-10s %s' % (n, f.__doc__))
        return 0
    bad = [n for n in o.only if n not in SCENARIOS]
    if bad: a.error('unknown scenario: %s' % ', '.join(bad))
    srv = Quiet(('127.0.0.1', 0), functools.partial(NoCache, directory=app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url, failed, t0 = 'http://127.0.0.1:%d/index.html' % srv.server_address[1], 0, time.time()
    shots = tempfile.mkdtemp(prefix='globus-smoke-')
    try: files(app); print('✅ קבצים: מספרי הגרסה והמסכים תואמים')
    except Fail as e: failed += 1; print('❌ קבצים: %s' % e)
    with sync_playwright() as pw:
        kind = o.browser or ('webkit' if os.path.exists(pw.webkit.executable_path) else 'chromium')
    print('דפדפן: %s' % kind, flush=True)

    def run(name):                                     # each scenario gets a browser of its own
        phones, why, t = [], [], time.time()
        with sync_playwright() as pw:
            browser = getattr(pw, kind).launch()
            def new(**k):
                ph = Phone.__new__(Phone); phones.append(ph); ph.__init__(browser, url, **k); return ph
            try: SCENARIOS[name](new)
            except Exception as e: why.append(str(e).split('\n')[0] or repr(e))
            for i, ph in enumerate(phones):
                why += dict.fromkeys(getattr(ph, 'problems', []))
                if why and hasattr(ph, 'page') and ph is phones[-1]:
                    f = os.path.join(shots, '%s-%d.png' % (name, i + 1)); ph.page.screenshot(path=f); why.append('screenshot: ' + f)
            browser.close()
        print('\n     '.join(['%s %s (%.0fs)' % ('❌' if why else '✅', SCENARIOS[name].__doc__, time.time() - t)] + why), flush=True)
        return bool(why)

    with ThreadPoolExecutor(o.jobs) as pool: failed += sum(pool.map(run, o.only or SCENARIOS))
    if not os.listdir(shots): os.rmdir(shots)
    print('\n%s (%.0f שניות)' % ('❌ %d נכשלו. לא להעלות.' % failed if failed else '✅ הכול עבר', time.time() - t0))
    return 1 if failed else 0

if __name__ == '__main__': sys.exit(main())

// ============================================================
// Firebase Configuration
// ============================================================
// כיצד למלא:
// 1. נכנס ל: https://console.firebase.google.com
// 2. בחר את הפרויקט שלך
// 3. Project Settings → General → Your apps → Config
// 4. העתק את הערכים והדבק כאן

const FIREBASE_CONFIG = {
  apiKey:            "AIzaSyCMSPc473CqGSnC8Fk1r-bz_y2ZsI8QhGs",
  authDomain:        "globus-game.firebaseapp.com",
  projectId:         "globus-game",
  storageBucket:     "globus-game.firebasestorage.app",
  messagingSenderId: "174589885110",
  appId:             "1:174589885110:web:32eac1af53686e67484417"
};

let db = null;

// ── מצב משפחה / מצב מבקר ─────────────────────────────────────
// ברירת מחדל = מבקר: הפרופילים נשמרים רק במכשיר הזה, ו-Firebase לא נטען בכלל.
// משפחה: נכנסים פעם אחת בכל מכשיר דרך  ?family  ומתחברים. המכשיר זוכר.
// חזרה למצב מבקר:  ?family=off
const FAMILY_FLAG = 'globus.family';
const _familyParam = new URLSearchParams(location.search).get('family');
if (_familyParam === 'off') localStorage.removeItem(FAMILY_FLAG);
const FAMILY_MODE = _familyParam !== 'off' &&
  (_familyParam !== null || localStorage.getItem(FAMILY_FLAG) === '1');

function _loadScript(src) {
  return new Promise((resolve, reject) => {
    const el = document.createElement('script');
    el.src = src;
    el.onload = resolve;
    el.onerror = () => reject(new Error('Failed to load ' + src));
    document.head.appendChild(el);
  });
}

async function connectFamily() {
  const base = 'https://www.gstatic.com/firebasejs/10.7.1/';
  await _loadScript(base + 'firebase-app-compat.js');
  await Promise.all([
    _loadScript(base + 'firebase-auth-compat.js'),
    _loadScript(base + 'firebase-firestore-compat.js'),
  ]);
  firebase.initializeApp(FIREBASE_CONFIG);
  const auth = firebase.auth();
  const user = await new Promise(resolve => {
    const off = auth.onAuthStateChanged(u => { off(); resolve(u); });
  });
  if (!user) await _familyLogin(auth);
  localStorage.setItem(FAMILY_FLAG, '1');
  db = firebase.firestore();
}

function _familyLogin(auth) {
  return new Promise(resolve => {
    const wrap = document.createElement('div');
    wrap.id = 'family-login';
    wrap.className = 'modal-overlay';
    wrap.innerHTML = `
      <form class="modal-card">
        <h2 class="modal-title">כניסת משפחה</h2>
        <input name="email" type="email" class="text-input" placeholder="אימייל" autocomplete="username" dir="ltr" required />
        <input name="password" type="password" class="text-input" placeholder="סיסמה" autocomplete="current-password" dir="ltr" required />
        <p class="pin-error hidden">הכניסה לא הצליחה. נסו שוב</p>
        <div class="modal-actions">
          <button type="submit" class="btn btn-primary">כניסה</button>
          <a class="btn btn-ghost" href="?family=off">לשחק בלי חשבון</a>
        </div>
      </form>`;
    document.body.appendChild(wrap);
    const form = wrap.querySelector('form');
    form.addEventListener('submit', async ev => {
      ev.preventDefault();
      const err = form.querySelector('.pin-error');
      err.classList.add('hidden');
      try {
        await auth.signInWithEmailAndPassword(form.email.value.trim(), form.password.value);
        wrap.remove();
        resolve();
      } catch (e) {
        err.classList.remove('hidden');
      }
    });
  });
}

// ── Admin PIN ─────────────────────────────────────────────────
// רק לדויד — מאפשר כניסה ומחיקה של כל פרופיל
const ADMIN_PIN = '2008'; // שנה לכל מספר שרוצה

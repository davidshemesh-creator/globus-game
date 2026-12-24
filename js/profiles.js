// ============================================================
// גולה עולמי — ניהול פרופילים (Firebase Firestore)
// ============================================================

const AVATAR_OPTIONS = [
  '🌺', '🚀', '⭐', '🦁', '🐬', '🦋',
  '🎮', '🌈', '🐼', '🐯', '🦊', '🐧',
  '🦄', '🐸', '🦅', '🎯', '🏆', '🌍',
  '🎸', '🦖', '🐉', '🎨', '🏄', '🧙',
];

// ── Level progression ───────────────────────────────────────
const LEVEL_ORDER       = ['easy', 'medium', 'hard', 'master'];
const ROUNDS_TO_UNLOCK  = 2; // finish this many rounds of a level (per game) to unlock the next

// ── In-memory cache ─────────────────────────────────────────
let _profilesCache = [];

// ── Firebase init ───────────────────────────────────────────
// Call once on app start. Loads profiles and sets up real-time listener.
async function initProfiles() {
  return new Promise((resolve, reject) => {
    let resolved = false;
    db.collection('profiles')
      .orderBy('points', 'desc')
      .onSnapshot(
        snap => {
          _profilesCache = snap.docs.map(d => d.data());
          if (!resolved) {
            resolved = true;
            _uploadLocalProfiles();
            resolve();
          } else {
            // Live update — notify app to refresh profiles screen
            document.dispatchEvent(new CustomEvent('profiles-updated'));
          }
        },
        err => {
          console.error('Firestore snapshot error:', err);
          if (!resolved) { resolved = true; reject(err); }
        }
      );
  });
}

// ── This device ─────────────────────────────────────────────
// Who played here last, so the next visit goes straight to the games
const LAST_PLAYER_KEY = 'globus.lastPlayer';
function getLastPlayer() { return localStorage.getItem(LAST_PLAYER_KEY); }
function setLastPlayer(name) {
  if (name) localStorage.setItem(LAST_PLAYER_KEY, name);
  else localStorage.removeItem(LAST_PLAYER_KEY);
}

// For a few hours on 24.12.2026 new players were saved only on the device.
// Move them to the shared table; a name that is already taken stays on the device.
function _uploadLocalProfiles() {
  const key = 'globus.profiles.v1';
  try {
    const local = JSON.parse(localStorage.getItem(key)) || [];
    const taken = local.filter(p => getProfile(p.name));
    local.filter(p => !getProfile(p.name)).forEach(p => { _profilesCache.push(p); _saveProfile(p); });
    if (taken.length) localStorage.setItem(key, JSON.stringify(taken));
    else localStorage.removeItem(key);
  } catch (e) {
    console.error('Local profiles upload error:', e);
  }
}

// ── Firestore write helpers ─────────────────────────────────
function _saveProfile(profile) {
  db.collection('profiles').doc(profile.name)
    .set(profile)
    .catch(e => console.error('Firestore write error:', e));
}

function _deleteProfileFromDB(name) {
  db.collection('profiles').doc(name)
    .delete()
    .catch(e => console.error('Firestore delete error:', e));
}

// ── Public API (same signatures as localStorage version) ────

function loadProfiles() {
  // Return cache, sorted by points descending
  return [..._profilesCache].sort((a, b) => b.points - a.points);
}

// Kept for compatibility — Firestore writes happen per-operation
function saveProfiles(profiles) {
  _profilesCache = [...profiles];
}

function getProfile(name) {
  return _profilesCache.find(p => p.name === name) || null;
}

function createProfile(name, avatar, pin) {
  if (_profilesCache.find(p => p.name === name)) return null;
  const newProfile = {
    name,
    avatar,
    pin: pin || '',
    points: 0,
    countriesLearned: {},
    capitalsLearned: {},
    prizesEarned: [],
    levelsCompleted: [],
    continentsPassed: false,
    levelStars: {},
    starsPerGame: {},
    roundsPerGame: {},
    badges: [],
    discovered: [],
  };
  _profilesCache.push(newProfile);
  _saveProfile(newProfile);
  return newProfile;
}

function deleteProfile(name) {
  _profilesCache = _profilesCache.filter(p => p.name !== name);
  _deleteProfileFromDB(name);
}

function editProfile(oldName, newName, newAvatar, newPin) {
  const p = _profilesCache.find(p => p.name === oldName);
  if (!p) return null;
  if (newName !== oldName && _profilesCache.find(pr => pr.name === newName)) return null;

  if (newName !== oldName) {
    // Name changed → delete old doc, create new one
    _deleteProfileFromDB(oldName);
  }
  p.name   = newName;
  p.avatar = newAvatar;
  if (newPin !== undefined) p.pin = newPin;
  _saveProfile(p);
  return p;
}

function checkPin(name, enteredPin) {
  const p = _profilesCache.find(p => p.name === name);
  if (!p) return false;
  if (!p.pin) return true; // no PIN set → free entry
  return enteredPin === p.pin || enteredPin === ADMIN_PIN;
}

function resetProfile(name) {
  const p = _profilesCache.find(p => p.name === name);
  if (!p) return;
  p.points           = 0;
  p.countriesLearned = {};
  p.prizesEarned     = [];
  p.levelsCompleted  = [];
  p.continentsPassed = false;
  p.levelStars       = {};
  p.starsPerGame     = {};
  p.roundsPerGame    = {};
  p.badges           = [];
  p.discovered       = [];
  _saveProfile(p);
}

function addPoints(profileName, delta) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return null;
  const prevPoints = p.points;
  p.points += delta;
  const newPrize = checkMilestone(prevPoints, p.points, p.prizesEarned);
  if (newPrize) p.prizesEarned.push(newPrize.points);
  _saveProfile(p);
  return newPrize;
}

function recordCountryAnswer(profileName, countryId, correct) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return;
  const key = String(countryId);
  if (!p.countriesLearned[key]) p.countriesLearned[key] = { correct: 0, wrong: 0, streak: 0 };
  if (correct) {
    p.countriesLearned[key].correct++;
    p.countriesLearned[key].streak = (p.countriesLearned[key].streak || 0) + 1;
  } else {
    p.countriesLearned[key].wrong++;
    p.countriesLearned[key].streak = 0; // איפוס רצף בטעות
  }
  _saveProfile(p);
}

function markLevelCompleted(profileName, level) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return;
  if (!p.levelsCompleted.includes(level)) p.levelsCompleted.push(level);
  _saveProfile(p);
}

// רמה נפתחת אחרי ROUNDS_TO_UNLOCK סיבובים של הרמה הקודמת — באותו משחק (mode)
function isLevelUnlocked(profileName, level, mode) {
  const idx = LEVEL_ORDER.indexOf(level);
  if (idx <= 0) return true; // קלה (או רמה לא מוכרת) — תמיד פתוחה
  const prevLevel = LEVEL_ORDER[idx - 1];
  if (getRoundsCompleted(profileName, mode, prevLevel) >= ROUNDS_TO_UNLOCK) return true;
  // grandfather: פרופיל שכבר עבר את הסף הישן (מדינות בשליטה) נשאר פתוח — לא נועלים מחדש
  const def = LEVELS[level];
  if (def && def.unlockAt > 0 && getMasteredCount(profileName) >= def.unlockAt) return true;
  return false;
}

// נקרא אחרי recordRoundCompleted — מחזיר את הרמה שזה עתה נפתחה (אם בדיוק חצינו את הסף)
function checkNewLevelUnlock(profileName, mode, completedLevel) {
  const idx = LEVEL_ORDER.indexOf(completedLevel);
  if (idx < 0) return null;
  const nextLevel = LEVEL_ORDER[idx + 1];
  if (!nextLevel) return null;
  // הרגע הגענו בדיוק לסף → נפתח עכשיו (פעם אחת בלבד)
  if (getRoundsCompleted(profileName, mode, completedLevel) === ROUNDS_TO_UNLOCK) {
    return { levelKey: nextLevel, def: LEVELS[nextLevel] };
  }
  return null;
}

// ── Rounds completed per game+level (drives level unlocking) ─
function recordRoundCompleted(profileName, mode, level) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return;
  if (!p.roundsPerGame)        p.roundsPerGame = {};
  if (!p.roundsPerGame[mode])  p.roundsPerGame[mode] = {};
  p.roundsPerGame[mode][level] = (p.roundsPerGame[mode][level] || 0) + 1;
  _saveProfile(p);
}

function getRoundsCompleted(profileName, mode, level) {
  const p = getProfile(profileName);
  return p?.roundsPerGame?.[mode]?.[level] || 0;
}

function isMasterUnlocked(profileName, mode) {
  return isLevelUnlocked(profileName, 'master', mode);
}

function checkMilestone(prevPoints, newPoints, alreadyEarned = []) {
  for (const prize of PRIZES) {
    if (prevPoints < prize.points && newPoints >= prize.points && !alreadyEarned.includes(prize.points)) {
      return prize;
    }
  }
  return null;
}

// מספר מדינות שהושגה שליטה בהן (3 ברציפות או verified)
function getMasteredCount(profileName) {
  const p = getProfile(profileName);
  if (!p) return 0;
  return Object.values(p.countriesLearned).filter(d => (d.streak || 0) >= 3 || d.verified === true).length;
}

function setContinentsPassed(profileName) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return;
  p.continentsPassed = true;
  _saveProfile(p);
}

function hasContinentsPassed(profileName) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return false;
  return p.continentsPassed === true;
}

function markCountryVerified(profileName, countryId) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return;
  const key = String(countryId);
  if (!p.countriesLearned[key]) p.countriesLearned[key] = { correct: 0, wrong: 0, streak: 0 };
  p.countriesLearned[key].verified = true;
  _saveProfile(p);
}

// תאימות אחורה
function getCountriesLearnedCount(profileName) {
  return getMasteredCount(profileName);
}

// רצף נוכחי של מדינה ספציפית
function getCountryStreak(profileName, countryId) {
  const p = getProfile(profileName);
  if (!p) return 0;
  const data = p.countriesLearned[String(countryId)];
  return data ? (data.streak || 0) : 0;
}

// נתוני שליטה לפי יבשת
function getMasteredByContinent(profileName, continentKey) {
  const p = getProfile(profileName);
  const countries = COUNTRIES.filter(c => c.continent === continentKey);
  if (!p) return { mastered: 0, total: countries.length };
  const mastered = countries.filter(c => {
    const d = p.countriesLearned[String(c.id)];
    return d && (d.streak || 0) >= 3;
  }).length;
  return { mastered, total: countries.length };
}

function getCountryWeight(profileName, countryId) {
  const p = getProfile(profileName);
  if (!p) return 1;
  const data = p.countriesLearned[String(countryId)];
  if (!data)                      return 1.2; // מעולם לא נראה
  if ((data.streak || 0) >= 3)    return 0.1; // שלטת — נדיר
  if (data.wrong > data.correct)  return 1.8; // מתקשה
  if (data.correct >= 1)          return 1.0; // בלמידה
  return 1.2;
}

function getNextPrize(profileName) {
  const p = getProfile(profileName);
  if (!p) return null;
  return PRIZES.find(pr => p.points < pr.points) || null;
}

// ── Stars & Badges ──────────────────────────────────────────

function calcRoundStars(correctCount, total) {
  const pct = correctCount / total;
  if (pct >= 0.9) return 3;
  if (pct >= 0.7) return 2;
  if (correctCount > 0) return 1;
  return 0;
}

function addLevelStars(profileName, level, stars) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p || stars <= 0) return null;
  if (!p.levelStars) p.levelStars = {};
  if (!p.badges)     p.badges     = [];
  p.levelStars[level] = (p.levelStars[level] || 0) + stars;

  const badgeDef = LEVEL_BADGES[level];
  if (badgeDef && !p.badges.includes(badgeDef.key) && p.levelStars[level] >= badgeDef.starsNeeded) {
    p.badges.push(badgeDef.key);
    _saveProfile(p);
    return badgeDef;
  }
  _saveProfile(p);
  return null;
}

function addGameStars(profileName, mode, level, stars) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p || stars <= 0) return null;
  if (!p.starsPerGame)        p.starsPerGame = {};
  if (!p.starsPerGame[mode])  p.starsPerGame[mode] = {};
  p.starsPerGame[mode][level] = (p.starsPerGame[mode][level] || 0) + stars;

  // accumulate totals for badge purposes
  if (!p.levelStars) p.levelStars = {};
  if (!p.badges)     p.badges     = [];
  p.levelStars[level] = (p.levelStars[level] || 0) + stars;
  const badgeDef = LEVEL_BADGES[level];
  if (badgeDef && !p.badges.includes(badgeDef.key) && p.levelStars[level] >= badgeDef.starsNeeded) {
    p.badges.push(badgeDef.key);
    _saveProfile(p);
    return badgeDef;
  }
  _saveProfile(p);
  return null;
}

function getGameStars(profileName, mode) {
  const p = getProfile(profileName);
  return p?.starsPerGame?.[mode] || {};
}

function recordDiscovered(profileName, countryIds) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return [];
  if (!p.discovered) p.discovered = [];
  if (!p.badges)     p.badges     = [];

  const before  = p.discovered.length;
  const newIds  = countryIds.filter(id => !p.discovered.includes(id));
  if (newIds.length === 0) return [];
  p.discovered.push(...newIds);
  const after = p.discovered.length;

  const newBadges = [];
  DISCOVERY_BADGES.forEach(bd => {
    if (!p.badges.includes(bd.key) && before < bd.countriesNeeded && after >= bd.countriesNeeded) {
      p.badges.push(bd.key);
      newBadges.push(bd);
    }
  });
  _saveProfile(p);
  return newBadges;
}

function getDiscoveredCount(profileName) {
  const p = getProfile(profileName);
  return p ? (p.discovered || []).length : 0;
}

function getLevelStars(profileName, level) {
  const p = getProfile(profileName);
  return p ? (p.levelStars?.[level] || 0) : 0;
}

function recordCapitalAnswer(profileName, countryId, correct) {
  const p = _profilesCache.find(p => p.name === profileName);
  if (!p) return;
  if (!p.capitalsLearned) p.capitalsLearned = {};
  const key = String(countryId);
  if (!p.capitalsLearned[key]) p.capitalsLearned[key] = { correct: 0, wrong: 0, streak: 0 };
  if (correct) {
    p.capitalsLearned[key].correct++;
    p.capitalsLearned[key].streak = (p.capitalsLearned[key].streak || 0) + 1;
  } else {
    p.capitalsLearned[key].wrong++;
    p.capitalsLearned[key].streak = 0;
  }
  _saveProfile(p);
}

function getMasteredCapitalsCount(profileName) {
  const p = getProfile(profileName);
  if (!p || !p.capitalsLearned) return 0;
  return Object.values(p.capitalsLearned).filter(d => (d.streak || 0) >= 3).length;
}

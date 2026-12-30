/*
 * medi-bucher – Frontend (vanilla JS, keine Abhängigkeiten)
 * Abschnitte: 1 Demo-Daten · 2 API · 3 State/Hilfsfunktionen ·
 *             4 Render · 5 Filter · 6 Aktionen · 7 Start
 * API-Vertrag: siehe Task – GET /api/status, /api/courses,
 * /api/reservations, POST /api/reservations, POST .../cancel.
 * Annahme: `weekday` in Series-POSTs ist ISO (1=Mo … 7=So), `time` ist "HH:MM".
 */
"use strict";

/* ============================================================
   1) DEMO-DATEN + Hilfsfunktionen für Datums-/Textformate
   ============================================================ */

function pad2(n) { return String(n).padStart(2, "0"); }

function localDateKey(date) {
  return date.getFullYear() + "-" + pad2(date.getMonth() + 1) + "-" + pad2(date.getDate());
}

function addDays(date, n) {
  const d = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  d.setDate(d.getDate() + n);
  return d;
}

function atTime(date, hh, mm) {
  const d = new Date(date);
  d.setHours(hh, mm, 0, 0);
  return d;
}

function parseDate(value) {
  if (value == null || value === "") return null;
  if (value instanceof Date) return isNaN(value.getTime()) ? null : value;
  const d = new Date(value);
  return isNaN(d.getTime()) ? null : d;
}

function isoWeekday(date) {
  const d = date.getDay();
  return d === 0 ? 7 : d;
}

const dtfTime = new Intl.DateTimeFormat("de-DE", { hour: "2-digit", minute: "2-digit" });
const dtfWeekdayLong = new Intl.DateTimeFormat("de-DE", { weekday: "long" });
const dtfWeekdayShort = new Intl.DateTimeFormat("de-DE", { weekday: "short" });
const dtfDayMonthLong = new Intl.DateTimeFormat("de-DE", { day: "numeric", month: "long" });

function fmtTime(date) { return date ? dtfTime.format(date) : ""; }
function weekdayLong(date) { return date ? dtfWeekdayLong.format(date) : ""; }
function weekdayShort(date) {
  return date ? dtfWeekdayShort.format(date).replace(/\.$/, "") : "";
}
function fmtDateShort(date) {
  if (!date) return "";
  return weekdayShort(date) + ", " + date.getDate() + "." + (date.getMonth() + 1) + ".";
}
function isSameDay(a, b) {
  return a && b && localDateKey(a) === localDateKey(b);
}
function dayHeading(date) {
  const now = new Date();
  if (isSameDay(date, now)) return "Heute";
  if (isSameDay(date, addDays(now, 1))) return "Morgen";
  return weekdayLong(date) + ", " + dtfDayMonthLong.format(date);
}
function opensPhrase(opens) {
  if (!opens) return "";
  const now = new Date();
  if (isSameDay(opens, now)) return "heute um " + fmtTime(opens) + " Uhr";
  if (isSameDay(opens, addDays(now, 1))) return "morgen um " + fmtTime(opens) + " Uhr";
  return "am " + weekdayLong(opens) + " um " + fmtTime(opens) + " Uhr";
}
function opensShortPhrase(opens) {
  if (!opens) return "";
  const now = new Date();
  if (isSameDay(opens, now)) return "heute, " + fmtTime(opens) + " Uhr";
  if (isSameDay(opens, addDays(now, 1))) return "morgen, " + fmtTime(opens) + " Uhr";
  return weekdayShort(opens) + ", " + fmtTime(opens) + " Uhr";
}
function relativeDayTime(date) {
  if (!date) return "";
  const now = new Date();
  if (isSameDay(date, now)) return "heute um " + fmtTime(date) + " Uhr";
  if (isSameDay(date, addDays(now, -1))) return "gestern um " + fmtTime(date) + " Uhr";
  return fmtDateShort(date) + " um " + fmtTime(date) + " Uhr";
}
function timeHHMM(date) {
  return date ? pad2(date.getHours()) + ":" + pad2(date.getMinutes()) : "";
}
function normalizeTimeStr(value) {
  if (value == null) return null;
  if (value instanceof Date) return timeHHMM(value);
  const m = String(value).match(/(\d{1,2})[:.](\d{2})/);
  if (!m) return null;
  return pad2(Number(m[1])) + ":" + m[2];
}
function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
function normalizeText(value) {
  return String(value == null ? "" : value)
    .toLowerCase()
    .replace(/ä/g, "ae").replace(/ö/g, "oe").replace(/ü/g, "ue").replace(/ß/g, "ss")
    .normalize("NFD").replace(/[\u0300-\u036f]/g, "");
}

const WEEKDAY_NAMES = {
  mo: 1, montag: 1, monday: 1,
  di: 2, dienstag: 2, tuesday: 2,
  mi: 3, mittwoch: 3, wednesday: 3,
  do: 4, donnerstag: 4, thursday: 4,
  fr: 5, freitag: 5, friday: 5,
  sa: 6, samstag: 6, sonnabend: 6, saturday: 6,
  so: 7, sonntag: 7, sunday: 7
};
const WEEKDAY_LONG_BY_ISO = {
  1: "Montag", 2: "Dienstag", 3: "Mittwoch", 4: "Donnerstag",
  5: "Freitag", 6: "Samstag", 7: "Sonntag"
};
/* Werkeltag eines Reservierungs-Felds robust deuten (Zahl, "Mo", "Montag", engl.). */
function weekdayCandidates(value) {
  if (value == null || value === "") return [];
  if (typeof value === "number" && isFinite(value)) {
    if (value === 0) return [1, 7];
    if (value >= 1 && value <= 6) return [value, value + 1];
    if (value === 7) return [7];
    return [];
  }
  const s = String(value).trim().toLowerCase();
  if (/^\d+$/.test(s)) return weekdayCandidates(Number(s));
  if (WEEKDAY_NAMES[s] != null) return [WEEKDAY_NAMES[s]];
  const short = s.slice(0, 2);
  if (WEEKDAY_NAMES[short] != null) return [WEEKDAY_NAMES[short]];
  return [];
}
function displayWeekday(value) {
  if (value == null) return "";
  if (typeof value === "string" && /[a-zA-Z]/.test(value)) {
    const iso = weekdayCandidates(value)[0];
    if (iso && value.trim().length <= 3) return WEEKDAY_LONG_BY_ISO[iso] || value;
    return value.charAt(0).toUpperCase() + value.slice(1);
  }
  if (typeof value === "number") {
    if (value >= 1 && value <= 7) return WEEKDAY_LONG_BY_ISO[value] || "";
    if (value === 0) return "Sonntag";
  }
  return String(value);
}

function hashStr(s) {
  let h = 5381;
  for (let i = 0; i < s.length; i++) {
    h = ((h << 5) + h + s.charCodeAt(i)) >>> 0;
  }
  return h;
}

/* Realistische Demo-Kurse (Namen/Trainer/Räume wie im Mediterana).
   event_type_id: echte IDs aus docs/course_catalog.md, wo bekannt. */
const DEMO_TEMPLATES = [
  {
    key: "bodypump", name: "Body Pump", eventTypeId: "10063773-e87c-4afa-ba27-ffd6e6cf9ac4",
    trainer: "Steden Julian", room: "Kursraum 1", max: 20,
    times: [["19:00", 1], ["19:30", 3], ["18:00", 5], ["10:00", 6]]
  },
  {
    key: "bodybalance", name: "Body Balance", eventTypeId: "b70c61a4-3414-4695-a6ab-3fcf714a17a0",
    trainer: "Hahn Ute", room: "Kursraum 1", max: 18,
    times: [["12:00", 1], ["20:00", 1], ["11:00", 6]]
  },
  {
    key: "aqua", name: "Aqua Fitness", eventTypeId: "cb17205e-c0bc-4438-97f3-e8ca049622c6",
    trainer: "Fischer Jonas", room: "Thermalbad Gesamt", max: 24,
    times: [["11:00", 2], ["10:00", 3], ["09:00", 4], ["18:15", 4]]
  },
  {
    key: "wirbelsaeule", name: "Wirbelsäulengym", eventTypeId: "a3c6181c-7a77-434d-ac5c-96c58282288c",
    trainer: "Rütze Maria", room: "Kursraum 1", max: 15,
    times: [["09:00", 1], ["08:30", 2], ["11:00", 5]]
  },
  {
    key: "zumba", name: "Zumba", eventTypeId: "6054e341-0b4f-4e20-998a-44ee08ed5a4c",
    trainer: "Costa Lena", room: "Kursraum 1", max: 25,
    times: [["11:00", 2], ["10:45", 3], ["20:00", 4], ["18:30", 5]]
  },
  {
    key: "pilates", name: "Pilates", eventTypeId: "2ffe5b9a-b64d-4957-b9e9-16b2bed2c537",
    trainer: "Weber Sabine", room: "Kursraum 1", max: 16,
    times: [["09:45", 1], ["16:00", 1], ["17:00", 2]]
  },
  {
    key: "indoorcycle", name: "Indoor Cycle", eventTypeId: "36d944d3-d78e-41bf-9540-dc2cb1b2c870",
    trainer: "Klein Tim", room: "Kursraum 2", max: 18, hasLayout: true,
    times: [["10:00", 1], ["18:30", 2], ["10:00", 3], ["10:00", 5]]
  }
];

let demoStore = null;

function buildDemoData() {
  const now = new Date();
  const today = addDays(now, 0);
  const instances = [];

  DEMO_TEMPLATES.forEach(function (tpl) {
    tpl.times.forEach(function (pair) {
      const time = pair[0];
      const weekday = pair[1];
      const parts = time.split(":");
      const hh = Number(parts[0]);
      const mm = Number(parts[1]);
      for (let offset = 0; offset < 14; offset++) {
        const day = addDays(today, offset);
        if (isoWeekday(day) !== weekday) continue;
        const start = atTime(day, hh, mm);
        if (start.getTime() <= now.getTime() + 30 * 60000) continue;
        const opens = atTime(addDays(day, -2), 21, 0);
        const h = hashStr(tpl.eventTypeId + "|" + localDateKey(start) + "|" + time);
        let available;
        const roll = h % 10;
        if (roll === 0) available = 0;
        else if (roll <= 2) available = 1 + (h % 3);
        else available = 4 + (h % Math.max(1, tpl.max - 5));
        if (available > tpl.max) available = tpl.max;
        instances.push({
          id: "demo-" + tpl.key + "-" + localDateKey(start) + "-" + time.replace(":", ""),
          name: tpl.name,
          event_type_id: tpl.eventTypeId,
          start_at: start.toISOString(),
          partition_date: localDateKey(start),
          trainer: tpl.trainer,
          room: tpl.room,
          available_places: available,
          max_participants: tpl.max,
          has_layout: !!tpl.hasLayout,
          booking_opens_on: opens.toISOString(),
          booking_user_status: null,
          is_participant: false,
          is_in_waiting_list: false,
          waiting_list_position: null
        });
      }
    });
  });

  instances.sort(function (a, b) { return new Date(a.start_at) - new Date(b.start_at); });

  /* Einladende Demo-Zustände für die Vorschau */
  const pilates = instances.find(function (i) {
    return i.name === "Pilates" && new Date(i.start_at).getTime() > addDays(now, 1).getTime();
  });
  if (pilates) {
    pilates.is_participant = true;
    if (!pilates.available_places) pilates.available_places = 5;
  }
  const balance = instances.find(function (i) { return i.name === "Body Balance"; });
  if (balance) {
    balance.available_places = 0;
    balance.is_in_waiting_list = true;
    balance.waiting_list_position = 2;
  }

  const reservations = [];
  function resFromInstance(inst, status, type, detail) {
    return {
      id: "demo-seed-" + status + "-" + inst.id,
      kind: "one_off",
      account: "Johanna",
      status: status,
      event_type_id: inst.event_type_id,
      instance_id: inst.id,
      partition_date: inst.partition_date,
      name: inst.name,
      trainer: inst.trainer,
      room: inst.room,
      start_at: inst.start_at,
      opens_at: inst.booking_opens_on,
      waitlist_if_full: false,
      created_at: new Date(now.getTime() - 86400000).toISOString(),
      events: [{ at: new Date(now.getTime() - 86400000).toISOString(), type: type, detail: detail }],
      occurrences: []
    };
  }
  if (pilates) reservations.push(resFromInstance(pilates, "booked", "booked", "Gebucht."));
  const armedInst = instances.find(function (i) {
    return i.name === "Body Pump" && new Date(i.booking_opens_on) > now && i.available_places > 0;
  });
  if (armedInst) {
    reservations.push(resFromInstance(armedInst, "armed", "created", "Vorgemerkt – wird automatisch gebucht."));
  }
  if (balance) {
    const wr = resFromInstance(balance, "waitlisted", "waitlisted", "Auf der Warteliste.");
    wr.waiting_list_position = 2;
    reservations.push(wr);
  }
  reservations.push({
    id: "demo-seed-series-bodypump",
    kind: "series",
    account: "Johanna",
    status: "active",
    event_type_id: "10063773-e87c-4afa-ba27-ffd6e6cf9ac4",
    name: "Body Pump",
    trainer: "Steden Julian",
    room: "Kursraum 1",
    weekday: 1,
    time: "19:00",
    created_at: new Date(now.getTime() - 7 * 86400000).toISOString(),
    events: [{ at: new Date(now.getTime() - 7 * 86400000).toISOString(), type: "created", detail: "Serien-Vormerkung gespeichert." }],
    occurrences: []
  });
  const zumbaDay = addDays(today, 1);
  reservations.push({
    id: "demo-seed-failed-zumba",
    kind: "one_off",
    account: "Johanna",
    status: "failed",
    event_type_id: "6054e341-0b4f-4e20-998a-44ee08ed5a4c",
    instance_id: null,
    partition_date: localDateKey(zumbaDay),
    name: "Zumba",
    trainer: "Costa Lena",
    room: "Kursraum 1",
    start_at: atTime(zumbaDay, 18, 30).toISOString(),
    opens_at: atTime(addDays(zumbaDay, -2), 21, 0).toISOString(),
    waitlist_if_full: false,
    created_at: new Date(now.getTime() - 3600000).toISOString(),
    events: [
      { at: new Date(now.getTime() - 3600000).toISOString(), type: "attempt", detail: "Technisch: Buchungsversuch um 21:00 Uhr, Kurs meldete HTTP 409 (keine freien Plätze)." },
      { at: new Date(now.getTime() - 3500000).toISOString(), type: "failed", detail: "Der Kurs war schon ausgebucht, als gebucht wurde." }
    ],
    occurrences: []
  });

  const checkedAt = new Date(now.getTime() - 25 * 60000);
  const status = {
    accounts: [{ name: "Johanna", auth_status: "ok", checked_at: checkedAt.toISOString() }],
    last_discovery_at: checkedAt.toISOString(),
    next_burst_at: armedInst ? armedInst.booking_opens_on : new Date(now.getTime() + 3 * 3600000).toISOString()
  };

  return { instances: instances, reservations: reservations, accounts: ["Johanna"], status: status };
}

function demoCreateReservation(payload) {
  const nowIso = new Date().toISOString();
  const opens = parseDate(payload.opens_at);
  let status = "armed";
  let detail = "Vorgemerkt – wird automatisch gebucht.";
  if (payload.kind === "series") {
    status = "active";
    detail = "Serien-Vormerkung gespeichert.";
  } else if (payload.waitlist_if_full) {
    status = "waitlisted";
    detail = "Auf die Warteliste gesetzt.";
  } else if (!opens || opens <= new Date()) {
    status = "booked";
    detail = "Gebucht.";
  }
  const res = {
    id: "demo-res-" + Date.now() + "-" + Math.floor(Math.random() * 100000),
    kind: payload.kind,
    account: payload.account || state.account,
    status: status,
    event_type_id: payload.event_type_id || null,
    instance_id: payload.instance_id || null,
    partition_date: payload.partition_date || null,
    name: payload.name || "",
    trainer: payload.trainer || "",
    room: payload.room || "",
    weekday: (payload.weekday !== undefined ? payload.weekday : undefined),
    time: (payload.time !== undefined ? payload.time : undefined),
    start_at: payload.start_at || null,
    opens_at: payload.opens_at || null,
    waitlist_if_full: !!payload.waitlist_if_full,
    waiting_list_position: payload.waitlist_if_full ? 3 : undefined,
    created_at: nowIso,
    events: [{ at: nowIso, type: "created", detail: detail }],
    occurrences: []
  };
  demoStore.reservations.push(res);
  const inst = demoStore.instances.find(function (i) {
    return String(i.id) === String(payload.instance_id);
  });
  if (inst) {
    if (status === "booked") inst.is_participant = true;
    if (status === "waitlisted") {
      inst.is_in_waiting_list = true;
      inst.waiting_list_position = 3;
    }
  }
  return res;
}

function demoCancelReservation(id) {
  const res = demoStore.reservations.find(function (r) { return String(r.id) === String(id); });
  if (!res) throw new Error("Vormerkung wurde nicht gefunden.");
  const prev = reservationState(res);
  res.status = "cancelled";
  res.events = (res.events || []).concat([
    { at: new Date().toISOString(), type: "cancelled", detail: "Entfernt." }
  ]);
  const inst = demoStore.instances.find(function (i) {
    return String(i.id) === String(res.instance_id);
  });
  if (inst) {
    if (prev === "booked") inst.is_participant = false;
    if (prev === "waitlisted") {
      inst.is_in_waiting_list = false;
      inst.waiting_list_position = null;
    }
  }
  return res;
}

/* ============================================================
   2) API
   ============================================================ */

async function fetchJson(url, options) {
  const res = await fetch(url, options || {});
  if (!res.ok) {
    let msg = "HTTP " + res.status;
    try {
      const data = await res.json();
      msg = data.detail || data.message || data.error || msg;
    } catch (e) { /* kein JSON-Body */ }
    throw new Error(msg);
  }
  if (res.status === 204) return {};
  return res.json();
}

const api = {
  getStatus: function () {
    if (state.demo && demoStore) return Promise.resolve(demoStore.status);
    return fetchJson("/api/status");
  },
  getCourses: function (account) {
    if (state.demo && demoStore) {
      return Promise.resolve({ accounts: demoStore.accounts, instances: demoStore.instances });
    }
    const from = localDateKey(new Date());
    const to = localDateKey(addDays(new Date(), 13));
    return fetchJson("/api/courses?from=" + from + "&to=" + to + "&account=" + encodeURIComponent(account));
  },
  getReservations: function (account) {
    if (state.demo && demoStore) {
      return Promise.resolve({ reservations: demoStore.reservations });
    }
    return fetchJson("/api/reservations?account=" + encodeURIComponent(account));
  },
  createReservation: function (payload) {
    if (state.demo && demoStore) return Promise.resolve(demoCreateReservation(payload));
    return fetchJson("/api/reservations", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(payload)
    });
  },
  cancelReservation: function (id) {
    if (state.demo && demoStore) return Promise.resolve(demoCancelReservation(id));
    return fetchJson("/api/reservations/" + encodeURIComponent(id) + "/cancel", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: "{}"
    });
  }
};

/* ============================================================
   3) STATE + Abgleich Kurse <-> Reservierungen
   ============================================================ */

const state = {
  demo: false,
  demoFallbackReason: null,
  account: "Johanna",
  accounts: ["Johanna"],
  status: null,
  instances: [],
  reservations: [],
  loading: true,
  filters: { q: "", trainer: "", day: null, freeOnly: false }
};
const instanceById = new Map();

const els = {};
function cacheEls() {
  ["demoBadge", "demoBanner", "demoBannerText", "retryRealBtn", "accountSelect", "accountChip",
    "statusPill", "statusPillText", "statusDetail", "bookingsList", "bookingsEmpty",
    "bookingsLoading", "searchInput", "clearSearchBtn", "freeOnlyToggle", "trainerSelect",
    "dayChips", "resultCount", "courseSkeletons", "courseList", "coursesEmpty",
    "resetFiltersBtn", "toast"].forEach(function (id) {
    els[id] = document.getElementById(id);
  });
}

function reservationState(r) {
  const s = String(r.status || "").toLowerCase();
  if (s.indexOf("cancel") !== -1 || s.indexOf("storn") !== -1) return "cancelled";
  if (s.indexOf("fail") !== -1 || s.indexOf("error") !== -1 || s.indexOf("fehler") !== -1) return "failed";
  if (s.indexOf("skip") !== -1) return "skipped";
  if (s.indexOf("wait") !== -1) return "waitlisted";
  if (s.indexOf("not_book") !== -1 || s.indexOf("unbook") !== -1) return (r.kind === "series" ? "series" : "armed");
  if (s.indexOf("book") !== -1 || s.indexOf("confirm") !== -1 || s.indexOf("gebucht") !== -1 ||
      s.indexOf("teilnehm") !== -1 || s.indexOf("participant") !== -1) return "booked";
  if (r.kind === "series") {
    if (s.indexOf("done") !== -1 || s.indexOf("complete") !== -1 || s.indexOf("ended") !== -1 ||
        s.indexOf("inactive") !== -1 || s.indexOf("disabled") !== -1 || s.indexOf("beendet") !== -1) return "inactive";
    return "series";
  }
  return "armed";
}

function reservationMatchesInstance(r, inst) {
  if (!r || r.kind === "series") return false;
  if (r.instance_id != null && inst.id != null && String(r.instance_id) === String(inst.id)) return true;
  const rStart = parseDate(r.start_at);
  const iStart = parseDate(inst.start_at);
  if (rStart && iStart && Math.abs(rStart.getTime() - iStart.getTime()) < 60000) {
    if (r.name && inst.name && normalizeText(r.name) !== normalizeText(inst.name)) return false;
    return true;
  }
  if (r.partition_date && inst.partition_date && String(r.partition_date) === String(inst.partition_date) &&
      r.event_type_id && inst.event_type_id && String(r.event_type_id) === String(inst.event_type_id)) {
    return true;
  }
  if (r.event_type_id && inst.event_type_id && String(r.event_type_id) === String(inst.event_type_id) &&
      rStart && iStart && isSameDay(rStart, iStart)) {
    return true;
  }
  return false;
}

function findReservationForInstance(inst, wantedState) {
  return state.reservations.find(function (r) {
    return reservationState(r) === wantedState && reservationMatchesInstance(r, inst);
  }) || null;
}

function bookingStatusIndicates(inst, kind) {
  const s = String(inst.booking_user_status || "").toLowerCase();
  if (!s) return false;
  if (kind === "booked") {
    if (s.indexOf("not_book") !== -1 || s.indexOf("unbook") !== -1) return false;
    return s.indexOf("book") !== -1 || s.indexOf("participant") !== -1 || s.indexOf("teilnehm") !== -1;
  }
  if (kind === "waitlisted") return s.indexOf("wait") !== -1;
  return false;
}

function findSeriesForInstance(inst) {
  const start = parseDate(inst.start_at);
  const instTime = start ? timeHHMM(start) : null;
  const instDay = start ? isoWeekday(start) : null;
  return state.reservations.find(function (r) {
    if (r.kind !== "series" || reservationState(r) !== "series") return false;
    const rTime = normalizeTimeStr(r.time || (r.start_at ? parseDate(r.start_at) : null));
    if (rTime && instTime && rTime !== instTime) return false;
    if (r.event_type_id && inst.event_type_id) {
      return String(r.event_type_id) === String(inst.event_type_id);
    }
    if (r.name && inst.name && normalizeText(r.name) === normalizeText(inst.name)) {
      if (r.weekday == null) return true;
      return weekdayCandidates(r.weekday).indexOf(instDay) !== -1;
    }
    return false;
  }) || null;
}

function displayAccountName(name) {
  const s = String(name || "Johanna");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/* ============================================================
   4) RENDER
   ============================================================ */

let lastAccountOptionsKey = "";
function renderAccountPicker() {
  const names = state.accounts && state.accounts.length ? state.accounts : [state.account];
  if (names.length > 1) {
    els.accountChip.hidden = true;
    els.accountSelect.hidden = false;
    const key = names.join("|");
    if (key !== lastAccountOptionsKey) {
      lastAccountOptionsKey = key;
      els.accountSelect.innerHTML = names.map(function (n) {
        return '<option value="' + escapeHtml(n) + '">' + escapeHtml(displayAccountName(n)) + "</option>";
      }).join("");
    }
    els.accountSelect.value = state.account;
  } else {
    els.accountSelect.hidden = true;
    els.accountChip.hidden = false;
    els.accountChip.textContent = displayAccountName(names[0] || state.account);
  }
}

function renderHeader() {
  els.demoBadge.hidden = !state.demo;
  els.demoBanner.hidden = !state.demo;
  if (state.demo) {
    els.demoBannerText.textContent = state.demoFallbackReason
      ? "Der Server ist gerade nicht erreichbar – wir zeigen Demo-Daten. Es wurde nichts verändert."
      : "Demo-Modus (Vorschau mit Beispieldaten) – Buchungen werden nur hier im Browser simuliert.";
  }
  renderAccountPicker();

  const status = state.status || {};
  const acctEntries = (status.accounts || []).map(function (a) {
    return (typeof a === "string") ? { name: a, auth_status: "ok" } : a;
  });
  let entry = acctEntries.find(function (a) {
    return normalizeText(a.name) === normalizeText(state.account);
  }) || null;
  if (!entry && acctEntries.length === 1) entry = acctEntries[0];
  const anyFailed = acctEntries.some(function (a) { return a.auth_status === "failed"; });

  const parts = [];
  const lastDisc = parseDate(status.last_discovery_at);
  const nextBurst = parseDate(status.next_burst_at);
  if (lastDisc) parts.push("Zuletzt nach neuen Kursen geschaut: " + relativeDayTime(lastDisc));
  if (nextBurst) parts.push("Nächste automatische Buchung: " + relativeDayTime(nextBurst));

  if (entry && entry.auth_status === "failed") {
    els.statusPill.className = "status-pill status-pill--warn";
    els.statusPillText.textContent = "⚠ Anmeldung beim Mediterana nicht möglich";
    els.statusDetail.textContent = "Wir können gerade keine Buchungen öffnen. Bitte versuche es später erneut oder gib kurz Bescheid.";
  } else if (entry && entry.auth_status === "ok") {
    els.statusPill.className = "status-pill status-pill--ok";
    els.statusPillText.textContent = "✓ Automatische Buchung aktiv";
    els.statusDetail.textContent = parts.join(" · ") || "Wir schauen regelmäßig nach neuen freien Kursen.";
  } else if (anyFailed) {
    els.statusPill.className = "status-pill status-pill--warn";
    els.statusPillText.textContent = "⚠ Es gibt ein Problem mit der Anmeldung";
    els.statusDetail.textContent = "Bitte versuche es später erneut oder gib kurz Bescheid.";
  } else if (state.loading) {
    els.statusPill.className = "status-pill status-pill--unknown";
    els.statusPillText.textContent = "Wird geladen …";
    els.statusDetail.textContent = "Einen Moment, wir schauen für dich nach …";
  } else {
    els.statusPill.className = "status-pill status-pill--unknown";
    els.statusPillText.textContent = "Status wird geprüft …";
    els.statusDetail.textContent = parts.join(" · ");
  }
}

function bookingMetaText(r) {
  const parts = [];
  const start = parseDate(r.start_at);
  if (start) parts.push(fmtDateShort(start) + " " + fmtTime(start) + " Uhr");
  else if (r.weekday != null && r.time) parts.push(displayWeekday(r.weekday) + " " + r.time + " Uhr");
  if (r.trainer) parts.push("mit " + r.trainer);
  if (r.room) parts.push(r.room);
  return parts.join(" · ");
}

function renderBookings() {
  els.bookingsLoading.hidden = !state.loading;
  const list = els.bookingsList;
  list.innerHTML = "";
  if (state.loading) {
    els.bookingsEmpty.hidden = true;
    return;
  }
  const rank = { armed: 0, series: 1, booked: 2, waitlisted: 3, failed: 4, skipped: 5 };
  const visible = state.reservations
    .filter(function (r) {
      const st = reservationState(r);
      return st !== "cancelled" && st !== "inactive";
    })
    .sort(function (a, b) {
      const ra = rank[reservationState(a)];
      const rb = rank[reservationState(b)];
      if (ra !== rb) return ra - rb;
      const da = parseDate(a.opens_at || a.start_at);
      const db = parseDate(b.opens_at || b.start_at);
      return (da ? da.getTime() : 0) - (db ? db.getTime() : 0);
    });

  els.bookingsEmpty.hidden = visible.length > 0;

  visible.forEach(function (r) {
    const st = reservationState(r);
    const li = document.createElement("li");
    li.className = "booking-item booking-item--" + st;

    let icon = "◷";
    let statusHtml = "";
    if (st === "armed") {
      icon = "◷";
      const opens = parseDate(r.opens_at);
      const txt = opens
        ? "Buchen wir automatisch " + opensPhrase(opens) + "."
        : "Wir buchen automatisch, sobald die Buchung öffnet.";
      statusHtml = '<p class="booking-status">' + escapeHtml(txt) + "</p>";
    } else if (st === "booked") {
      icon = "✓";
      const start = parseDate(r.start_at);
      const when = start ? (" — " + fmtDateShort(start) + " " + fmtTime(start) + " Uhr") : "";
      statusHtml = '<p class="booking-status booking-status--booked">Gebucht ✓' + escapeHtml(when) + "</p>";
    } else if (st === "waitlisted") {
      icon = "◷";
      const pos = r.waiting_list_position != null ? r.waiting_list_position : r.position;
      statusHtml = '<p class="booking-status booking-status--waitlisted">Warteliste' +
        (pos != null ? " · Platz " + escapeHtml(pos) : "") +
        " – wir geben Bescheid, sobald ein Platz frei wird.</p>";
    } else if (st === "series") {
      icon = "↻";
      let nextTxt = "";
      if (Array.isArray(r.occurrences) && r.occurrences.length) {
        const future = r.occurrences
          .map(function (o) { return parseDate(o && (o.start_at || o.date || o)); })
          .filter(function (d) { return d && d >= new Date(); })
          .sort(function (a, b) { return a - b; })[0];
        if (future) nextTxt = " Nächste: " + fmtDateShort(future) + " " + fmtTime(future) + " Uhr.";
      }
      const wd = displayWeekday(r.weekday);
      const tm = normalizeTimeStr(r.time) || (r.time ? String(r.time) : "");
      const txt = "Jede Woche vormerken" + (wd ? ": " + wd : "") + (tm ? " " + tm + " Uhr" : "") + "." + nextTxt;
      statusHtml = '<p class="booking-status">' + escapeHtml(txt) + "</p>";
    } else if (st === "failed" || st === "skipped") {
      icon = "!";
      const label = st === "failed" ? "Das hat leider nicht geklappt." : "Nicht gebucht.";
      const events = Array.isArray(r.events) ? r.events : [];
      const last = events.length ? events[events.length - 1] : null;
      const reason = last && last.detail ? String(last.detail) : "";
      statusHtml = '<p class="booking-status booking-status--' + st + '">' + escapeHtml(label) + "</p>" +
        (reason ? '<p class="booking-reason">' + escapeHtml(reason) + "</p>" : "");
      if (events.length) {
        const items = events.map(function (ev) {
          const at = parseDate(ev.at);
          const when = at ? (fmtDateShort(at) + " " + fmtTime(at) + " Uhr") : "";
          const type = ev.type ? String(ev.type) : "";
          const detail = ev.detail ? String(ev.detail) : "";
          return "<li>" + escapeHtml([when, type, detail].filter(Boolean).join(" – ")) + "</li>";
        }).join("");
        statusHtml += "<details><summary>Technische Details</summary><ul>" + items + "</ul></details>";
      }
    }

    let actionHtml = "";
    if (st === "armed") {
      actionHtml = '<button type="button" class="text-btn text-btn--danger" data-action="cancel-reservation" data-res-id="' +
        escapeHtml(r.id) + '">Entfernen</button>';
    } else if (st === "series") {
      actionHtml = '<button type="button" class="text-btn text-btn--danger" data-action="cancel-reservation" data-res-id="' +
        escapeHtml(r.id) + '">Nicht mehr jede Woche</button>';
    }

    li.innerHTML =
      '<span class="booking-icon" aria-hidden="true">' + escapeHtml(icon) + "</span>" +
      '<div class="booking-body">' +
        '<h3 class="booking-title">' + escapeHtml(r.name || "Kurs") + "</h3>" +
        (bookingMetaText(r) ? '<p class="booking-meta">' + escapeHtml(bookingMetaText(r)) + "</p>" : "") +
        statusHtml +
      "</div>" +
      (actionHtml ? '<div class="booking-action">' + actionHtml + "</div>" : "");
    list.appendChild(li);
  });
}

function buildTrainerOptions() {
  const names = [];
  const seen = new Set();
  state.instances.forEach(function (inst) {
    const t = (inst.trainer || "").trim();
    if (t && !seen.has(t)) { seen.add(t); names.push(t); }
  });
  names.sort(function (a, b) { return a.localeCompare(b, "de"); });
  const prev = state.filters.trainer;
  els.trainerSelect.innerHTML = '<option value="">Alle Trainer:innen</option>' + names.map(function (n) {
    return '<option value="' + escapeHtml(n) + '"' + (n === prev ? " selected" : "") + ">" + escapeHtml(n) + "</option>";
  }).join("");
  if (prev && names.indexOf(prev) === -1) state.filters.trainer = "";
  els.trainerSelect.value = state.filters.trainer;
}

function applyFilters(list) {
  const f = state.filters;
  const q = normalizeText(f.q);
  const filtered = list.filter(function (inst) {
    const start = parseDate(inst.start_at);
    if (f.freeOnly) {
      const avail = inst.available_places;
      if (avail == null || Number(avail) <= 0) return false;
    }
    if (f.trainer && String(inst.trainer || "") !== f.trainer) return false;
    if (f.day != null && start && isoWeekday(start) !== f.day) return false;
    if (q) {
      const hay = normalizeText((inst.name || "") + " " + (inst.trainer || "") + " " + (inst.room || ""));
      if (hay.indexOf(q) === -1) return false;
    }
    return true;
  });
  filtered.sort(function (a, b) {
    const da = parseDate(a.start_at);
    const db = parseDate(b.start_at);
    if (da && db) return da.getTime() - db.getTime();
    if (da) return -1;
    if (db) return 1;
    return String(a.name || "").localeCompare(String(b.name || ""), "de");
  });
  return filtered;
}

function placesHtml(inst) {
  const availRaw = inst.available_places;
  const maxRaw = inst.max_participants;
  if (availRaw == null) {
    return '<div class="places"><p class="places-text">Freie Plätze werden geprüft …</p></div>';
  }
  const avail = Number(availRaw);
  const max = maxRaw != null ? Number(maxRaw) : null;
  let text, cls, fillCls = "", pct = 0;
  if (avail <= 0) {
    text = "Ausgebucht – keine Plätze frei";
    cls = "places-text--full";
    fillCls = " places-fill--full";
    pct = 0;
  } else if (avail === 1) {
    text = "Noch 1 Platz frei";
    cls = "places-text--low";
    fillCls = " places-fill--low";
    pct = max ? Math.round((avail / max) * 100) : 10;
  } else {
    text = "Noch " + avail + " Plätze frei";
    cls = avail <= 3 ? "places-text--low" : "places-text--ok";
    fillCls = avail <= 3 ? " places-fill--low" : "";
    pct = max ? Math.round((avail / max) * 100) : 50;
  }
  if (pct < 3 && avail > 0) pct = 3;
  if (pct > 100) pct = 100;
  const bar = max != null
    ? '<div class="places-bar" role="img" aria-label="' + escapeHtml(text) + '">' +
        '<div class="places-fill' + fillCls + '" style="width:' + pct + '%"></div></div>'
    : "";
  return '<div class="places"><p class="places-text ' + cls + '">' + escapeHtml(text) + "</p>" + bar + "</div>";
}

function primaryActionHtml(inst, info) {
  const idAttr = escapeHtml(inst.id);
  if (info.isBooked) {
    const storno = info.bookedRes
      ? '<button type="button" class="text-btn text-btn--danger" data-action="cancel-reservation" data-res-id="' +
          escapeHtml(info.bookedRes.id) + '">Stornieren</button>'
      : '<button type="button" class="text-btn text-btn--danger" data-action="storno-instance" data-id="' + idAttr + '">Stornieren</button>';
    return '<div class="action-row"><button type="button" class="btn btn--booked" disabled>✓ Gebucht</button>' + storno + "</div>";
  }
  if (info.isWaitlisted) {
    const posTxt = info.position != null ? " · Platz " + escapeHtml(info.position) : "";
    const remove = info.waitRes
      ? '<button type="button" class="text-btn text-btn--danger" data-action="cancel-reservation" data-res-id="' +
          escapeHtml(info.waitRes.id) + '">Entfernen</button>'
      : "";
    return '<div class="action-row"><button type="button" class="btn btn--waitlist-state" disabled>◷ Warteliste' +
      posTxt + "</button>" + remove + "</div>";
  }
  if (info.armedRes) {
    return '<div class="action-row"><button type="button" class="btn btn--armed" disabled>✓ Vorgemerkt</button>' +
      '<button type="button" class="text-btn text-btn--danger" data-action="cancel-reservation" data-res-id="' +
      escapeHtml(info.armedRes.id) + '">Entfernen</button></div>';
  }
  if (inst.has_layout) {
    return '<button type="button" class="btn btn--unavailable btn--stacked" disabled>' +
      "<span>⚠ Gerätewahl nicht verfügbar</span>" +
      '<span class="btn-sub">Für diesen Kurs ist eine Gerätewahl nötig</span></button>';
  }
  const avail = inst.available_places;
  if (avail != null && Number(avail) <= 0) {
    return '<button type="button" class="btn btn--secondary" data-action="primary" data-mode="waitlist" data-id="' +
      idAttr + '">Auf Warteliste setzen</button>';
  }
  const opens = info.opens;
  if (!opens || opens <= new Date()) {
    return '<button type="button" class="btn btn--primary" data-action="primary" data-mode="book" data-id="' +
      idAttr + '">Jetzt buchen</button>';
  }
  return '<button type="button" class="btn btn--primary btn--stacked" data-action="primary" data-mode="arm" data-id="' +
    idAttr + '"><span>Vormerken</span><span class="btn-sub">Wir buchen automatisch ' +
    escapeHtml(opensShortPhrase(opens)) + "</span></button>";
}

function seriesButtonHtml(inst, seriesRes) {
  const pressed = !!seriesRes;
  const label = seriesRes ? "Jede Woche aktiv ✓" : "Jede Woche";
  const ariaLabel = seriesRes
    ? "Serien-Vormerkung für " + (inst.name || "diesen Kurs") + " entfernen"
    : (inst.name || "diesen Kurs") + " jede Woche vormerken";
  const disabled = inst.has_layout ? " disabled" : "";
  const title = inst.has_layout ? ' title="Für diesen Kurs ist eine Gerätewahl nötig"' : "";
  return '<button type="button" class="series-btn" data-action="series" data-id="' + escapeHtml(inst.id) +
    '" aria-pressed="' + pressed + '" aria-label="' + escapeHtml(ariaLabel) + '"' + disabled + title + ">" +
    '<span class="series-icon" aria-hidden="true">↻</span><span>' + escapeHtml(label) + "</span></button>";
}

function cardHtml(inst) {
  const start = parseDate(inst.start_at);
  const opens = parseDate(inst.booking_opens_on || inst.opens_at);
  const bookedRes = findReservationForInstance(inst, "booked");
  const waitRes = findReservationForInstance(inst, "waitlisted");
  const armedRes = findReservationForInstance(inst, "armed");
  const isBooked = !!bookedRes || inst.is_participant === true || bookingStatusIndicates(inst, "booked");
  const isWaitlisted = !isBooked &&
    (!!waitRes || inst.is_in_waiting_list === true || bookingStatusIndicates(inst, "waitlisted"));
  const position = inst.waiting_list_position != null ? inst.waiting_list_position
    : (waitRes ? (waitRes.waiting_list_position != null ? waitRes.waiting_list_position : waitRes.position) : null);
  const info = {
    bookedRes: isBooked ? bookedRes : null,
    waitRes: isWaitlisted ? waitRes : null,
    armedRes: (!isBooked && !isWaitlisted) ? armedRes : null,
    isBooked: isBooked,
    isWaitlisted: isWaitlisted,
    position: position,
    opens: opens
  };
  const seriesRes = findSeriesForInstance(inst);
  const whenText = start
    ? weekdayLong(start) + ", " + dtfDayMonthLong.format(start) + " · " + fmtTime(start) + " Uhr"
    : (inst.partition_date || "");
  const trainerText = inst.trainer ? "mit " + inst.trainer : "";
  const metaParts = [trainerText, inst.room || ""].filter(Boolean);

  return '<article class="course-card">' +
    '<h4 class="course-name">' + escapeHtml(inst.name || "Kurs") + "</h4>" +
    '<p class="course-when">' + escapeHtml(whenText) + "</p>" +
    (metaParts.length
      ? '<p class="course-meta">' +
          (inst.trainer ? 'mit <span class="trainer">' + escapeHtml(inst.trainer) + "</span>" : "") +
          (inst.trainer && inst.room ? " · " : "") +
          (inst.room ? escapeHtml(inst.room) : "") +
        "</p>"
      : "") +
    placesHtml(inst) +
    '<div class="course-actions">' + primaryActionHtml(inst, info) + seriesButtonHtml(inst, seriesRes) + "</div>" +
    "</article>";
}

function renderCourses() {
  instanceById.clear();
  state.instances.forEach(function (inst) { instanceById.set(String(inst.id), inst); });

  els.courseSkeletons.style.display = state.loading ? "" : "none";
  const list = els.courseList;
  list.innerHTML = "";

  if (state.loading) {
    els.coursesEmpty.hidden = true;
    els.resultCount.textContent = "Wird geladen …";
    return;
  }

  const filtered = applyFilters(state.instances);
  els.resultCount.textContent = filtered.length === 1
    ? "1 Kurs gefunden"
    : filtered.length + " Kurse gefunden";
  els.coursesEmpty.hidden = filtered.length > 0;
  if (!filtered.length) return;

  const groups = new Map();
  filtered.forEach(function (inst) {
    const start = parseDate(inst.start_at);
    let key;
    let dateForHeading;
    if (start) {
      key = localDateKey(start);
      dateForHeading = start;
    } else if (inst.partition_date) {
      key = String(inst.partition_date);
      const p = key.split("-").map(Number);
      dateForHeading = p.length === 3 ? new Date(p[0], p[1] - 1, p[2], 12) : new Date();
    } else {
      key = "ohne-datum";
      dateForHeading = new Date();
    }
    if (!groups.has(key)) groups.set(key, { date: dateForHeading, items: [] });
    groups.get(key).items.push(inst);
  });

  const sortedKeys = Array.from(groups.keys()).sort(function (a, b) {
    return groups.get(a).date.getTime() - groups.get(b).date.getTime();
  });

  sortedKeys.forEach(function (key) {
    const group = groups.get(key);
    const section = document.createElement("section");
    section.className = "day-group";
    section.setAttribute("aria-label", dayHeading(group.date));
    const heading = document.createElement("h3");
    heading.className = "day-heading";
    heading.textContent = dayHeading(group.date);
    const grid = document.createElement("div");
    grid.className = "course-grid two-col";
    grid.innerHTML = group.items.map(cardHtml).join("");
    section.appendChild(heading);
    section.appendChild(grid);
    list.appendChild(section);
  });
}

function renderAll() {
  renderHeader();
  renderBookings();
  renderCourses();
}

/* ---------- Toast ---------- */
let toastTimer = null;
function showToast(message, type) {
  const t = els.toast;
  const icon = type === "error" ? "⚠" : (type === "info" ? "ℹ" : "✓");
  t.className = "toast toast--" + (type || "success");
  t.innerHTML = '<span class="toast-icon" aria-hidden="true">' + icon + "</span>";
  const span = document.createElement("span");
  span.textContent = message;
  t.appendChild(span);
  t.hidden = false;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(function () { t.hidden = true; }, 5200);
}

function friendlyError(e) {
  const msg = e && e.message ? String(e.message) : "";
  if (/401|403|unauthorized|login|anmeldung/i.test(msg)) {
    return "Die Anmeldung ist gerade nicht möglich. Bitte versuche es gleich noch einmal.";
  }
  if (/404|not found/i.test(msg)) return "Dieser Kurs wurde nicht gefunden. Bitte lade die Liste neu.";
  return "Bitte versuche es gleich noch einmal.";
}

/* ============================================================
   5) FILTER-EVENTS
   ============================================================ */

let searchDebounce = null;
function bindFilters() {
  els.searchInput.addEventListener("input", function () {
    state.filters.q = els.searchInput.value;
    els.clearSearchBtn.hidden = !els.searchInput.value;
    if (searchDebounce) clearTimeout(searchDebounce);
    searchDebounce = setTimeout(renderCourses, 120);
  });
  els.clearSearchBtn.addEventListener("click", function () {
    els.searchInput.value = "";
    state.filters.q = "";
    els.clearSearchBtn.hidden = true;
    renderCourses();
    els.searchInput.focus();
  });
  els.freeOnlyToggle.addEventListener("change", function () {
    state.filters.freeOnly = els.freeOnlyToggle.checked;
    renderCourses();
  });
  els.trainerSelect.addEventListener("change", function () {
    state.filters.trainer = els.trainerSelect.value;
    renderCourses();
  });
  els.dayChips.addEventListener("click", function (ev) {
    const btn = ev.target.closest ? ev.target.closest(".chip--day") : null;
    if (!btn) return;
    const val = btn.getAttribute("data-day");
    state.filters.day = (val === "" || val == null) ? null : Number(val);
    els.dayChips.querySelectorAll(".chip--day").forEach(function (c) {
      const active = c === btn;
      c.classList.toggle("is-active", active);
      c.setAttribute("aria-pressed", active ? "true" : "false");
    });
    renderCourses();
  });
  els.resetFiltersBtn.addEventListener("click", function () {
    state.filters = { q: "", trainer: "", day: null, freeOnly: false };
    els.searchInput.value = "";
    els.clearSearchBtn.hidden = true;
    els.freeOnlyToggle.checked = false;
    els.trainerSelect.value = "";
    els.dayChips.querySelectorAll(".chip--day").forEach(function (c) {
      const active = c.getAttribute("data-day") === "";
      c.classList.toggle("is-active", active);
      c.setAttribute("aria-pressed", active ? "true" : "false");
    });
    renderCourses();
    els.searchInput.focus();
  });
}

/* ============================================================
   6) AKTIONEN
   ============================================================ */

function setBusy(btn) {
  if (!btn) return;
  btn.disabled = true;
  btn.classList.add("btn--loading");
  if (!btn.dataset.busyLabel) btn.dataset.busyLabel = btn.innerHTML;
  btn.innerHTML = '<span>Bitte warten …</span>';
}

async function refreshData() {
  const coursesData = await api.getCourses(state.account);
  if (Array.isArray(coursesData.accounts) && coursesData.accounts.length) {
    state.accounts = coursesData.accounts;
  }
  const resData = await api.getReservations(state.account);
  state.instances = Array.isArray(coursesData.instances) ? coursesData.instances : state.instances;
  state.reservations = Array.isArray(resData.reservations) ? resData.reservations : [];
}

function buildOneOffPayload(inst, mode) {
  const start = parseDate(inst.start_at);
  return {
    kind: "one_off",
    account: state.account,
    event_type_id: inst.event_type_id != null ? inst.event_type_id : null,
    instance_id: inst.id != null ? inst.id : null,
    partition_date: inst.partition_date || (start ? localDateKey(start) : null),
    name: inst.name || "",
    trainer: inst.trainer || "",
    room: inst.room || "",
    start_at: inst.start_at || null,
    opens_at: inst.booking_opens_on || inst.opens_at || null,
    waitlist_if_full: mode === "waitlist"
  };
}

async function doPrimary(inst, mode, btn) {
  setBusy(btn);
  try {
    const created = await api.createReservation(buildOneOffPayload(inst, mode));
    await refreshData();
    buildTrainerOptions();
    renderAll();
    const st = created && created.status ? reservationState(created) : "";
    const start = parseDate(inst.start_at);
    if (st === "booked") {
      showToast("Gebucht ✓ Viel Spaß bei " + (inst.name || "deinem Kurs") +
        (start ? " am " + fmtDateShort(start) + " " + fmtTime(start) + " Uhr" : "") + "!", "success");
    } else if (st === "waitlisted" || mode === "waitlist") {
      showToast("Auf der Warteliste! Wir geben Bescheid, sobald ein Platz frei wird.", "success");
    } else {
      const opens = parseDate(inst.booking_opens_on || inst.opens_at);
      showToast("Vorgemerkt! Wir buchen automatisch " + opensPhrase(opens) + ".", "success");
    }
  } catch (e) {
    renderAll();
    showToast("Das hat nicht geklappt. " + friendlyError(e), "error");
  }
}

async function doToggleSeries(inst, btn) {
  setBusy(btn);
  try {
    const existing = findSeriesForInstance(inst);
    if (existing) {
      await api.cancelReservation(existing.id);
      await refreshData();
      renderAll();
      showToast("„Jede Woche“ für " + (inst.name || "diesen Kurs") + " wurde entfernt.", "success");
    } else {
      const start = parseDate(inst.start_at);
      const payload = {
        kind: "series",
        account: state.account,
        event_type_id: inst.event_type_id != null ? inst.event_type_id : null,
        name: inst.name || "",
        trainer: inst.trainer || "",
        room: inst.room || "",
        weekday: start ? isoWeekday(start) : null,
        time: start ? timeHHMM(start) : null
      };
      await api.createReservation(payload);
      await refreshData();
      renderAll();
      showToast("Gemerkt! Wir merken " + (inst.name || "den Kurs") + " jede Woche (" +
        weekdayLong(start) + " " + fmtTime(start) + " Uhr) automatisch vor.", "success");
    }
  } catch (e) {
    renderAll();
    showToast("Das hat nicht geklappt. " + friendlyError(e), "error");
  }
}

async function doCancelReservation(resId, btn) {
  setBusy(btn);
  try {
    await api.cancelReservation(resId);
    await refreshData();
    buildTrainerOptions();
    renderAll();
    showToast("Entfernt. Die Vormerkung ist gelöscht.", "success");
  } catch (e) {
    renderAll();
    showToast("Das Entfernen hat nicht geklappt. " + friendlyError(e), "error");
  }
}

function doStornoInstance(inst) {
  if (state.demo && demoStore) {
    const found = demoStore.instances.find(function (i) { return String(i.id) === String(inst.id); });
    if (found) {
      found.is_participant = false;
      found.is_in_waiting_list = false;
      found.waiting_list_position = null;
    }
    renderAll();
    showToast("Storniert. Die Buchung wurde entfernt.", "success");
  } else {
    showToast("Diese Buchung wurde nicht über medi-bucher erstellt und kann hier nicht storniert werden.", "error");
  }
}

function bindActions() {
  document.addEventListener("click", function (ev) {
    const target = ev.target;
    const btn = target && target.closest ? target.closest("[data-action]") : null;
    if (!btn || btn.disabled) return;
    const action = btn.getAttribute("data-action");

    if (action === "primary") {
      const inst = instanceById.get(String(btn.getAttribute("data-id")));
      if (inst) doPrimary(inst, btn.getAttribute("data-mode") || "arm", btn);
    } else if (action === "series") {
      const inst = instanceById.get(String(btn.getAttribute("data-id")));
      if (inst) doToggleSeries(inst, btn);
    } else if (action === "cancel-reservation") {
      doCancelReservation(btn.getAttribute("data-res-id"), btn);
    } else if (action === "storno-instance") {
      const inst = instanceById.get(String(btn.getAttribute("data-id")));
      if (inst) doStornoInstance(inst);
    }
  });
}

/* ============================================================
   7) LADEN + START
   ============================================================ */

function pickAccount(names, preferred) {
  if (preferred) {
    const found = (names || []).find(function (n) {
      return normalizeText(n) === normalizeText(preferred);
    });
    if (found) return found;
    if (!names || !names.length) return preferred;
  }
  if (names && names.length) return names[0];
  return preferred || "Johanna";
}

function enableDemo(reason) {
  state.demo = true;
  state.demoFallbackReason = (reason === "fallback") ? (state.demoFallbackReason || new Error("offline")) : null;
  demoStore = buildDemoData();
  state.status = demoStore.status;
  state.accounts = demoStore.accounts;
  if (!state.accounts.some(function (n) {
    return normalizeText(n) === normalizeText(state.account);
  })) {
    state.account = demoStore.accounts[0];
  }
  state.instances = demoStore.instances;
  state.reservations = demoStore.reservations;
}

async function loadAll(opts) {
  opts = opts || {};
  const params = new URLSearchParams(window.location.search);
  const forceReal = !!opts.forceReal;
  const wantDemo = !forceReal && params.get("demo") === "1";
  const preferredAccount = opts.account || params.get("account") || null;
  if (opts.account) state.account = opts.account;

  state.loading = true;
  state.demo = false;
  demoStore = null;
  renderHeader();
  renderBookings();
  renderCourses();

  try {
    if (wantDemo) throw new Error("demo-mode");
    const statusData = await api.getStatus();
    state.status = statusData;
    const statusAccounts = ((statusData && statusData.accounts) || []).map(function (a) {
      return (typeof a === "string") ? a : a.name;
    }).filter(Boolean);
    state.account = pickAccount(statusAccounts, preferredAccount);
    if (statusAccounts.length) state.accounts = statusAccounts;

    const coursesData = await api.getCourses(state.account);
    if (Array.isArray(coursesData.accounts) && coursesData.accounts.length) {
      state.accounts = coursesData.accounts;
      if (!state.accounts.some(function (n) {
        return normalizeText(n) === normalizeText(state.account);
      })) {
        state.account = state.accounts[0];
      }
    }
    const resData = await api.getReservations(state.account);
    state.instances = Array.isArray(coursesData.instances) ? coursesData.instances : [];
    state.reservations = Array.isArray(resData.reservations) ? resData.reservations : [];
    state.demo = false;
    state.demoFallbackReason = null;
  } catch (e) {
    if (e && e.message === "demo-mode") {
      state.demoFallbackReason = null;
      enableDemo("preview");
    } else {
      state.demoFallbackReason = e;
      enableDemo("fallback");
    }
  }

  state.loading = false;
  buildTrainerOptions();
  renderAll();
}

function init() {
  cacheEls();
  bindFilters();
  bindActions();

  els.retryRealBtn.addEventListener("click", function () {
    loadAll({ forceReal: true, account: state.account });
  });
  els.accountSelect.addEventListener("change", function () {
    const next = els.accountSelect.value;
    if (!next || next === state.account) return;
    state.account = next;
    loadAll({ account: next });
  });

  loadAll();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}

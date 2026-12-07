// One answer from sciebo per file: is it fresh? Alarm only when the state changes.
const CHAT_ID = env.get("TELEGRAM_CHAT_ID") || "PUT-YOUR-CHAT-ID";
const f = msg.check;
if (!f) { return null; }
const now = Date.now();
const state = flow.get("state") || {};
const old = state[f.key] || { ok: null, fails: 0, alerted: false };
let s = Object.assign({}, old, { label: f.label, checked: now });
const code = msg.statusCode;
if (msg.error || !code || code >= 500 || code === 401 || code === 403) {
    // sciebo not reachable or login refused: alarm only after 3 checks in a row (about 6 minutes)
    s.fails = (old.fails || 0) + 1;
    s.problem = code === 401 || code === 403 ? "login refused (user / app password?)" :
                "sciebo not reachable (" + (code || (msg.error && msg.error.message) || "no answer") + ")";
    state[f.key] = s; flow.set("state", state);
    if (s.fails === 3) {
        return { payload: { chatId: CHAT_ID, type: "message", content: "WATCHDOG PROBLEM: " + f.label + ": " + s.problem } };
    }
    return null;
}
s.fails = 0; s.problem = null;
let ok, text;
if (code === 404) {
    // a new day file appears up to about 1 h after 00:00 UTC: no alarm in the first 75 minutes
    const utc = new Date(); const minOfDay = utc.getUTCHours() * 60 + utc.getUTCMinutes();
    ok = !!f.newEachDay && minOfDay < 75;
    s.ageMin = null;
    text = ok ? "not there yet (new day)" : "MISSING in sciebo";
} else {
    const lm = msg.headers && (msg.headers["last-modified"] || msg.headers["Last-Modified"]);
    const t = lm ? Date.parse(lm) : NaN;
    if (isNaN(t)) {
        ok = false; s.ageMin = null; text = "no change time in sciebo's answer";
    } else {
        s.ageMin = Math.round((now - t) / 60000);
        s.lastMod = new Date(t).toISOString();
        ok = s.ageMin <= f.maxAgeMin;
        text = "last change " + s.ageMin + " min ago (limit " + f.maxAgeMin + ")";
    }
}
s.ok = ok; s.text = text;
state[f.key] = s; flow.set("state", state);
node.status({ fill: ok ? "green" : "red", shape: "dot", text: f.key + ": " + text });
if (!ok && !old.alerted) {
    s.alerted = true; state[f.key] = s; flow.set("state", state);
    return { payload: { chatId: CHAT_ID, type: "message",
        content: "NO NEW DATA: " + f.label + ": " + text + ".\nLab PC off, restarted, logged out or offline? Collector window closed?" } };
}
if (ok && old.alerted) {
    s.alerted = false; state[f.key] = s; flow.set("state", state);
    return { payload: { chatId: CHAT_ID, type: "message", content: "DATA BACK: " + f.label + ": " + text } };
}
return null;

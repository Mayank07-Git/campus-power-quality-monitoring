// /status: one line per file, from the last checks
const state = flow.get("state") || {};
const keys = Object.keys(state);
let lines = ["ITS data in sciebo (" + new Date().toLocaleString("de-DE", { timeZone: "Europe/Berlin" }) + "):"];
if (!keys.length) { lines.push("no check yet: wait 2 minutes"); }
for (const k of keys) {
    const s = state[k];
    const mark = s.problem ? "?" : (s.ok ? "OK " : "!! ");
    lines.push(mark + " " + s.label + ": " + (s.problem || s.text || "-"));
}
return { payload: { chatId: msg.payload.chatId, type: "message", content: lines.join("\n") } };

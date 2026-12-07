const fs = require("fs");
function mk(file) {
  const code = fs.readFileSync(file, "utf8");
  return new Function("msg", "node", "flow", "env", code);
}
const store = {}; const flow = { get: k => store[k], set: (k, v) => { store[k] = v; } };
const env = { get: k => ({ TELEGRAM_CHAT_ID: "123" })[k] };
const node = { status: () => {} };
const files = mk(__dirname + "/f_files.js")({}, node, flow, env)[0];
console.log("checks:", files.length, files.map(m => m.method + " " + m.url.split("/").pop()));
const ev = mk(__dirname + "/f_eval.js");
const hdr = minAgo => ({ "last-modified": new Date(Date.now() - minAgo * 60000).toUTCString() });
let out = [];
const live = files[0];
out.push(ev({ ...live, statusCode: 200, headers: hdr(1) }, node, flow, env));      // fresh: nothing
out.push(ev({ ...live, statusCode: 200, headers: hdr(25) }, node, flow, env));     // stale: alarm
out.push(ev({ ...live, statusCode: 200, headers: hdr(27) }, node, flow, env));     // still stale: no repeat
out.push(ev({ ...live, statusCode: 200, headers: hdr(0) }, node, flow, env));      // back
console.log(out.map(o => o ? o.payload.content.split("\n")[0] : null));
out = [];
for (let i = 0; i < 4; i++) out.push(ev({ ...files[2], statusCode: 401, headers: {} }, node, flow, env));
console.log(out.map(o => o ? o.payload.content : null));
const day = files[3];
console.log("404 day file:", ev({ ...day, statusCode: 404, headers: {} }, node, flow, env)?.payload.content || "no alarm", store.state.day.text);
console.log(mk(__dirname + "/f_status.js")({ payload: { chatId: "123" } }, node, flow, env).payload.content);
const csv = fs.readFileSync(process.argv[2] || "campus_live_1min.csv", "utf8");
const req = mk(__dirname + "/f_nowreq.js")({ payload: { chatId: "123" } }, node, flow, env);
console.log(mk(__dirname + "/f_now.js")({ ...req, statusCode: 200, payload: csv }, node, flow, env).payload.content);
console.log(mk(__dirname + "/f_now.js")({ ...req, statusCode: 404, payload: "" }, node, flow, env).payload.content);

// /now: newest minute of every meter from campus_live_1min.csv
const reply = t => ({ payload: { chatId: msg.chatId, type: "message", content: t } });
if (msg.statusCode !== 200 || typeof msg.payload !== "string") {
    return reply("campus_live_1min.csv not available (" + (msg.statusCode || "no answer") + "). Is the collector running? Check /status.");
}
const rows = msg.payload.trim().split(/\r?\n/).map(l => l.split(","));
if (rows.length < 2) { return reply("campus_live_1min.csv has no data yet (the first full minute comes soon)."); }
const head = rows[0], col = n => head.indexOf(n);
const last = {};
for (const r of rows.slice(1)) { last[r[col("meter")]] = r; }        // rows are sorted by time
const num = (r, n) => { const i = col(n); const v = i >= 0 ? parseFloat(r[i]) : NaN; return isNaN(v) ? null : v; };
const f1 = (v, d) => v === null ? "-" : v.toFixed(d);
let total = 0, lines = [];
for (const m of Object.keys(last).sort()) {
    const r = last[m];
    const p = num(r, "p_total_w");
    if (p !== null) { total += p; }
    const u = ["u_l1n_v", "u_l2n_v", "u_l3n_v"].map(n => num(r, n)).filter(v => v !== null);
    const thd = ["thd_u_l1_pct", "thd_u_l2_pct", "thd_u_l3_pct"].map(n => num(r, n)).filter(v => v !== null);
    lines.push(m + "  " + f1(p === null ? null : p / 1000, 2) + " kW  U " +
        (u.length ? Math.min(...u).toFixed(1) + "-" + Math.max(...u).toFixed(1) : "-") + " V  f " +
        f1(num(r, "f_hz"), 2) + " Hz  THD-U " + (thd.length ? Math.max(...thd).toFixed(2) : "-") + " %");
}
const when = last[Object.keys(last)[0]][col("time_berlin")];
return reply("Minute " + when + " (Berlin), 1-min averages:\n" + lines.join("\n") + "\nTotal " + (total / 1000).toFixed(2) + " kW");

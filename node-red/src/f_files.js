// ---- settings: our sciebo folder (WebDAV address, ending with /) ----
const BASE_OURS = env.get("SCIEBO_OURS") || "https://th-koeln.sciebo.de/remote.php/dav/files/CAMPUSID%40th-koeln.de/Power%20Quality%20-group%203-2026_27%20winter/Lab%20Data%20for%20power%20quality/";
// maxAgeMin: alarm when the file in sciebo is older than this (minutes)
const today = new Date().toISOString().slice(0, 10);          // UTC day, like the day file names
const files = [
    { key: "live",    label: "campus_live.db (every 1 min)",              url: BASE_OURS + "campus_live.db",              maxAgeMin: 10 },
    { key: "csv",     label: "campus_live_1min.csv (every 1 min)",        url: BASE_OURS + "campus_live_1min.csv",        maxAgeMin: 10 },
    { key: "history", label: "campus_history.db.gz (hourly)",             url: BASE_OURS + "campus_history.db.gz",        maxAgeMin: 90 },
    { key: "day",     label: "common_" + today + ".db (hourly)",          url: BASE_OURS + "common_" + today + ".db",     maxAgeMin: 90, newEachDay: true },
    { key: "zip",     label: "campus_day_" + today + ".zip (hourly)",     url: BASE_OURS + "campus_day_" + today + ".zip", maxAgeMin: 90, newEachDay: true }
];
return [files.map(f => ({ method: "HEAD", url: f.url, check: f, payload: "" }))];

// /now: fetch campus_live_1min.csv (1-minute averages, one row per meter and minute)
const BASE_OURS = env.get("SCIEBO_OURS") || "https://th-koeln.sciebo.de/remote.php/dav/files/CAMPUSID%40th-koeln.de/Power%20Quality%20-group%203-2026_27%20winter/Lab%20Data%20for%20power%20quality/";
return { method: "GET", url: BASE_OURS + "campus_live_1min.csv", chatId: msg.payload.chatId, payload: "" };

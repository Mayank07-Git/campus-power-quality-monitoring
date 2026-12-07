# Node-RED watchdog and Telegram bot

`its_watchdog_flow.json` is one Node-RED tab. Every 2 minutes it asks sciebo when the collector's
files last changed. If a file stops changing (no data pushed), the bot sends a Telegram message once,
and another one when data comes back.

It doesn't need the sciebo desktop client: Node-RED asks sciebo directly (WebDAV `HEAD`, read-only).
It does need a machine that is on: your laptop, or later a server or Raspberry Pi. If that machine
sleeps, no alarm comes.

| File checked | Alarm when older than |
|---|---|
| `campus_live.db` (ours, every 1 min) | 10 min |
| `campus_live_1min.csv` (ours, every 1 min) | 10 min |
| `common_<today UTC>.db` (hourly) | 90 min (no alarm in the first 75 min after 00:00 UTC) |
| `campus_history.db.gz` (hourly) | 90 min |
| `campus_day_<today UTC>.zip` (hourly) | 90 min (no alarm in the first 75 min after 00:00 UTC) |

Bot commands:
- `/status`: one line per file (OK / !! / ?)
- `/now`: the newest 1-minute values of every meter (kW, voltage range, frequency, THD-U), read from `campus_live_1min.csv`
- `/help`

If sciebo can't be reached or refuses the login, the bot says so after 3 checks in a row
(`WATCHDOG PROBLEM …`), so a wrong password isn't mistaken for "no data".

## Setup (about 15 minutes)

1. **Node-RED** (you have it from the Shelly project): Menu → Manage palette → Install →
   `node-red-contrib-telegrambot`.
2. **Bot:** in Telegram, talk to @BotFather → `/newbot` → copy the token.
   Then send your bot any message and open `https://api.telegram.org/bot<TOKEN>/getUpdates`:
   `"chat":{"id": …}` is your chat ID. For a group chat, add the bot to the group first.
3. **App password for Node-RED:** sciebo → Settings → Security → new app password named `node-red`
   (so you can revoke it alone). Never use the lab PC's app password.
4. **Import:** Menu → Import → select `its_watchdog_flow.json` → Import.
5. **Fill in (stored encrypted in Node-RED's credentials, never in the flow file):**
   - both `http request` nodes (*HEAD in sciebo*, *GET in sciebo*): Use authentication → basic →
     user `CAMPUSID@th-koeln.de`, password = the app password
   - the bot config node (*its_campus_power_bot*): Bot-Name must be the bot username without @ (needed for /command@bot in groups); token; under *Chat IDs*, your chat ID, so nobody
     else can use the commands
6. **Addresses and chat ID:** either set environment variables before starting Node-RED
   (`TELEGRAM_CHAT_ID`, `SCIEBO_OURS`), or edit the constants at the top of the
   function nodes *files to check*, *fresh? alarm on change* and *GET campus_live_1min.csv*.
   The address is our WebDAV folder ending in `/`.
7. **Deploy.** After about 15 s the *fresh? alarm on change* node shows a green or red dot.
   Send `/status` to the bot.

## Test it
- After v1.4.0 runs on the lab PC: all **OK**, and `/now` answers with values.
- Alarm test: stop the collector for 12 minutes → `NO NEW DATA` → start again → `DATA BACK`.

## Not tested yet
The logic was tested with simulated sciebo answers and real data (`src/test.js`). Not tested yet are
sciebo's real answer to `HEAD` (it must contain `Last-Modified`) and the Telegram nodes in your
Node-RED version. If `/status` shows "no change time in sciebo's answer", tell us.

## Change the flow
The function code is in `src/*.js`. Edit there, run `node src/test.js <a campus_live_1min.csv>` to test,
then `python3 src/build.py` to rebuild `its_watchdog_flow.json`.

Without Node-RED: `python3 tools/watch_data.py --src <synced sciebo folder> --telegram` does the same
from the synced folder (needs the sciebo desktop client).

import sys, duckdb, numpy as np, pandas as pd
import os; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "en50160"))
import en50160_weekly as en
rng = np.random.default_rng(1)
con = duckdb.connect()
# one local week: Mon 30 Nov 2026 00:00 CET = 29 Nov 23:00 UTC
t0 = pd.Timestamp("2026-11-29 23:00"); secs = 7*86400
ts = t0 + pd.to_timedelta(np.arange(secs), "s")
raw = []
for sig in ["u_l1n_v","u_l2n_v","u_l3n_v"]:
    u = 231 + rng.normal(0,1,secs)
    if sig=="u_l1n_v": u[3600:3605] = 190     # 5 s dip
    raw.append(pd.DataFrame({"meter_id":"R3105","ts_utc":ts,"signal":sig,"value":u}))
f = 50 + rng.normal(0,0.02,secs); f[100:200]=50.6   # 100 s high freq
raw.append(pd.DataFrame({"meter_id":"R3105","ts_utc":ts,"signal":"f_hz","value":f}))
pq_1s = pd.concat(raw)
pq_1s = pq_1s.iloc[np.r_[0:len(pq_1s)]]
con.register("pq_1s_df", pq_1s); con.execute("CREATE TABLE pq_1s AS SELECT * FROM pq_1s_df")
con.execute("""CREATE TABLE pq_10min AS SELECT meter_id, time_bucket(INTERVAL 10 minute, ts_utc) ts_utc, signal,
  avg(value) avg, min(value) min, max(value) max, count(*) n FROM pq_1s WHERE signal LIKE 'u_%' GROUP BY ALL""")
# make L2 high for 10 % of intervals -> voltage_95 FAIL on L2
con.execute("UPDATE pq_10min SET avg=255 WHERE signal='u_l2n_v' AND (epoch(ts_utc)/600)::BIGINT % 10 = 0")
tt = pd.date_range(t0, periods=1008, freq="10min"); rows=[]
for t in tt:
    rows.append(("R3105",t,"u_unbalance_pct",0.3,0.2,0.4,60))
    for p in "123":
        rows.append(("R3105",t,f"thd_u_l{p}_pct",2.0,1,3,600))
        rows.append(("R3105",t,f"u_l{p}n_h01_v",230,229,231,10))
        for h in range(2,64):
            v = 230*0.01*(4 if h==5 else 0.1)   # h5 = 4 %
            if p=="3" and h==15: v = 230*0.01   # h15 = 1 % > 0.5 % limit -> FAIL
            rows.append(("R3105",t,f"u_l{p}n_h{h:02d}_v",v,v,v,10))
con.execute("INSERT INTO pq_10min SELECT * FROM df", ) if False else None
df = pd.DataFrame(rows, columns=["meter_id","ts_utc","signal","avg","min","max","n"])
con.register("dfr", df); con.execute("INSERT INTO pq_10min SELECT * FROM dfr")
w = en.weekly_table(con)
pd.set_option("display.width",250); pd.set_option("display.max_rows",200)
print(w[["week_start","param","phase","n_valid","n_expected","coverage","share_inside","p95","v_max","verdict"]].to_string())
print(en.event_list(con))
print(len(en.weekly_table(con, exclude_flagged=True)))
v = w[w.param.str.startswith("voltage")][["param","phase","n_valid","n_flagged","share_inside","verdict"]]
print(v.to_string())
x = en.weekly_table(con, exclude_flagged=True)
print(x[x.param.str.startswith("voltage")][["param","phase","n_valid","n_flagged","verdict"]].to_string())
sm = en.meter_summary(w)
print(sm[sm.param.isin(["voltage_95","harmonic_h15","harmonic_h05"])].to_string())

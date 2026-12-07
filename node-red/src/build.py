import json
import os
HERE = os.path.dirname(os.path.abspath(__file__))
rd=lambda f: open(os.path.join(HERE, f)).read()
T="its_tab"; BOT="its_bot_cfg"
fn=lambda i,name,f,x,y,w: {"id":i,"type":"function","z":T,"name":name,"func":rd(f),"outputs":1,"timeout":0,"noerr":0,"initialize":"","finalize":"","libs":[],"x":x,"y":y,"wires":[w]}
http=lambda i,name,x,y,w: {"id":i,"type":"http request","z":T,"name":name,"method":"use","ret":"txt","paytoqs":"ignore","url":"","tls":"","persist":False,"proxy":"","insecureHTTPParser":False,"authType":"basic","senderr":False,"headers":[],"x":x,"y":y,"wires":[w]}
cmd=lambda i,c,d,x,y,w: {"id":i,"type":"telegram command","z":T,"name":c,"command":c,"description":d,"registercommand":True,"language":"","scope":"default","bot":BOT,"strict":False,"hasresponse":True,"useregex":False,"removeregexcommand":False,"outputs":2,"x":x,"y":y,"wires":[w,[]]}
nodes=[
 {"id":T,"type":"tab","label":"ITS data watchdog","disabled":False,"info":"Checks every 2 minutes whether the common collector's files in sciebo are fresh and sends a Telegram message when data stops or comes back. Commands: /status, /now, /help. Setup: node-red/README.md"},
 {"id":"its_note","type":"comment","z":T,"name":"Setup: user + app password in both http request nodes, bot token in the bot node, env TELEGRAM_CHAT_ID / SCIEBO_OURS (README)","info":"","x":470,"y":40,"wires":[]},
 {"id":"its_tick","type":"inject","z":T,"name":"every 2 min","props":[{"p":"payload"}],"repeat":"120","crontab":"","once":True,"onceDelay":"15","topic":"","payload":"","payloadType":"date","x":130,"y":100,"wires":[["its_files"]]},
 fn("its_files","files to check","f_files.js",310,100,["its_head"]),
 http("its_head","HEAD in sciebo (last change)",530,100,["its_eval"]),
 {"id":"its_catch","type":"catch","z":T,"name":"no answer","scope":["its_head"],"uncaught":False,"x":530,"y":160,"wires":[["its_eval"]]},
 fn("its_eval","fresh? alarm on change","f_eval.js",770,100,["its_send"]),
 {"id":"its_send","type":"telegram sender","z":T,"name":"Telegram","bot":BOT,"haserroroutput":False,"outputs":1,"x":990,"y":200,"wires":[[]]},
 cmd("its_cmd_status","/status","are the files in sciebo fresh?",130,240,["its_status"]),
 fn("its_status","status text","f_status.js",330,240,["its_send"]),
 cmd("its_cmd_now","/now","newest 1-min values of all meters",130,300,["its_nowreq"]),
 fn("its_nowreq","GET campus_live_1min.csv","f_nowreq.js",330,300,["its_get"]),
 http("its_get","GET in sciebo",530,300,["its_now"]),
 {"id":"its_catch2","type":"catch","z":T,"name":"no answer","scope":["its_get"],"uncaught":False,"x":530,"y":360,"wires":[["its_now"]]},
 fn("its_now","newest minute per meter","f_now.js",770,300,["its_send"]),
 cmd("its_cmd_help","/help","what this bot does",130,420,["its_help"]),
 fn("its_help","help text","f_help.js",330,420,["its_send"]),
 {"id":BOT,"type":"telegram bot","botname":"its_campus_power_bot","usernames":"","chatids":"","baseapiurl":"","testenvironment":False,"updatemode":"polling","pollinterval":"300","usesocks":False,"sockshost":"","socksprotocol":"socks5","socksport":"6667","socksusername":"anonymous","sockspassword":"","bothost":"","botpath":"","localbotport":"8443","publicbotport":"8443","privatekey":"","certificate":"","useselfsignedcertificate":False,"sslterminated":False,"verboselogging":False}
]
ids={n["id"] for n in nodes}
for n in nodes:
    for out in n.get("wires",[]):
        for w in out: assert w in ids,(n["id"],w)
    for sc in (n.get("scope") or []) if isinstance(n.get("scope"),list) else []: assert sc in ids
s=json.dumps(nodes,indent=1,ensure_ascii=False)
open(os.path.join(HERE, "..", "its_watchdog_flow.json"),"w").write(s)
print(len(nodes),"nodes, wires ok")

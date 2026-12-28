import csv
import catalog
import tuner
import epg
import threading
import json
import os
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent
VERSION = (ROOT/"VERSION").read_text().strip()
DATA = Path(os.getenv("DATA_DIR", ROOT / "data"))
DB = DATA / "channels.db"
GROUPS = {"ARTE Deutsch":"ARTE", "3sat":"3sat", "KiKA international":"KiKA",
          "KiKA DE":"KiKA", "phoenix":"phoenix", "ZDF":"ZDF", "ZDFinfo":"ZDF", "ZDFneo":"ZDF"}


def fill_numbers(db):
    # Keep manual assignments independent of activation, position and tuner ID.
    n = db.execute("SELECT coalesce(max(number),0) FROM manual_numbers").fetchone()[0]
    missing = db.execute("""SELECT id FROM channel WHERE id NOT IN
        (SELECT channel_id FROM manual_numbers) ORDER BY active DESC,position""").fetchall()
    for (channel_id,) in missing:
        n += 1
        if n > 9999:
            n = db.execute("""SELECT min(candidate) FROM
                (SELECT 1 candidate UNION SELECT number+1 FROM manual_numbers)
                WHERE candidate NOT IN (SELECT number FROM manual_numbers)""").fetchone()[0]
        db.execute("INSERT INTO manual_numbers VALUES (?,?)",(channel_id,n))


def configure_numbers(db, value):
    mode = value["mode"]
    if mode not in ("auto","fixed","manual"):
        raise ValueError
    if mode == "manual":
        numbers = value["numbers"]
        ids = {str(r[0]) for r in db.execute("SELECT id FROM channel")}
        if (not isinstance(numbers,dict) or numbers.keys()!=ids
            or any(type(n) is not int or not 1<=n<=9999 for n in numbers.values())
            or len(set(numbers.values()))!=len(ids)):
            raise ValueError
        # Replace in one transaction so exchanging two numbers is valid.
        db.execute("DELETE FROM manual_numbers")
        db.executemany("INSERT INTO manual_numbers VALUES (?,?)",numbers.items())
    db.execute("UPDATE numbering SET mode=? WHERE id=1",(mode,))


def init():
    DATA.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS channel (
            id INTEGER PRIMARY KEY, name TEXT, url TEXT, formats TEXT,
            family TEXT, active INTEGER, position INTEGER)""")
        tuner.migrate(db)
        catalog.migrate(db)
        db.execute("CREATE TABLE IF NOT EXISTS numbering(id INTEGER PRIMARY KEY,mode TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO numbering VALUES(1,'auto')")
        db.execute("""CREATE TABLE IF NOT EXISTS manual_numbers(channel_id INTEGER PRIMARY KEY,
            number INTEGER NOT NULL UNIQUE CHECK(number BETWEEN 1 AND 9999))""")
        fill_numbers(db)
        if db.execute("SELECT COUNT(*) FROM channel").fetchone()[0]:
            return
        with (ROOT / "iptv-pruefung.csv").open(encoding="utf-8-sig") as f:
            for i, row in enumerate(csv.DictReader(f, delimiter=";"), 1):
                group = GROUPS.get(row["Sender"], "ARD")
                db.execute("INSERT INTO channel(id,name,url,formats,family,active,position) VALUES (?,?,?,?,?,?,?)",
                           (i,row["Sender"],row["HLS"],row["Auflösung@fps"],group,group=="ARD",i))
        tuner.defaults(db)
        fill_numbers(db)


def channels():
    with closing(sqlite3.connect(DB)) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute("""SELECT c.*,n.mode AS numbering,m.number AS manual
            FROM channel c CROSS JOIN numbering n LEFT JOIN manual_numbers m ON m.channel_id=c.id
            WHERE n.id=1 ORDER BY c.position""")]
        count = 0
        for r in rows:
            r["regions"] = epg.options.get(r["id"],{})
            r["defaultRegion"] = epg.regions.get(r["id"])
            r["guideNumber"] = None
            if r["active"]:
                count += 1
                r["guideNumber"] = {"auto":count,"fixed":r["id"],"manual":r["manual"]}[r["numbering"]]
        return rows


def coverage():
    active=[r for r in channels() if r["active"]]
    return epg.audit(active,tuner.guide(active))


def check_guide():
    try:
        report=coverage()
        print("EPG 72h",[(r["name"],r["coverage"],len(r["overlaps"])) for r in report["channels"]],flush=True)
    except Exception as exc:
        print("EPG-Diagnose fehlgeschlagen",exc,flush=True)


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime="application/json", status=200):
        body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/catalog":
            with closing(sqlite3.connect(DB)) as db:
                return self.reply(json.dumps(dict(version=VERSION,items=catalog.listing(db),
                    guides=tuner.guide_files(),auto=os.getenv("EPG_AUTO","1")!="0")))
        if self.path == "/api/streaming":
            return self.reply(json.dumps(dict(tuner.streaming.snapshot(), seconds=tuner.buffer_seconds(), tuners=tuner.COUNT)))
        if self.path == "/api/coverage":
            try:
                return self.reply(json.dumps(coverage()))
            except (OSError,tuner.ET.ParseError):
                return self.send_error(422)
        if self.path == "/api/epg":
            return self.reply(json.dumps(epg.status))
        if self.path == "/preferences.js":
            return self.reply((ROOT/"preferences.js").read_text(encoding="utf8"), "text/javascript")
        if self.path == "/icon.svg":
            return self.reply((ROOT/"icon.svg").read_text(), "image/svg+xml")
        if self.path == "/changelog":
            return self.reply((ROOT/"CHANGELOG.md").read_text(encoding="utf8"), "text/plain")
        if self.path == "/":
            return self.reply((ROOT/"index.html").read_text(encoding="utf8").replace("{{VERSION}}", VERSION), "text/html")
        if self.path == "/api/channels":
            return self.reply(json.dumps(channels()))
        if self.path == "/playlist.m3u":
            lines = ["#EXTM3U"]
            for r in channels():
                if r["active"]:
                    lines.extend([f'#EXTINF:-1 tvg-id="{r["guideNumber"]}" tvg-chno="{r["guideNumber"]}" tvg-logo="{r["logo"]}" group-title="{r["family"]}",{r["name"]}', r["url"]])
            return self.reply("\n".join(lines)+"\n", "audio/x-mpegurl")
        tuner.route(self,channels())

    def do_POST(self):
        if self.path.startswith("/lineup.post?"):
            return self.reply("{}")
        if self.path not in ("/api/channels","/api/streaming") or self.headers.get("X-IPTV2Plex",self.headers.get("X-IP2SAT")) != "1":
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 0 < size < 131072:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/streaming":
                seconds = data["seconds"]
                if type(seconds) is not int or not 0 <= seconds <= 8:
                    raise ValueError
                with closing(sqlite3.connect(DB)) as db, db:
                    db.execute("UPDATE playback SET seconds=? WHERE id=1",(seconds,))
                return self.reply(json.dumps(dict(seconds=seconds)))
            key, value = data["field"], data["value"]
            if type(data["id"]) is not int:
                raise ValueError
            with closing(sqlite3.connect(DB)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if key == "numbering":
                    configure_numbers(db,value)
                elif key == "catalog":
                    catalog.activate(db,data)
                elif key == "edit":
                    tuner.edit(db,data)
                    if "region" in value and data["id"] in epg.options:
                        if value["region"] not in epg.options[data["id"]]:
                            raise ValueError
                        db.execute("UPDATE channel SET region=? WHERE id=?",(value["region"],data["id"]))
                elif key == "active" and type(value) is bool:
                    db.execute("UPDATE channel SET active=? WHERE id=?", (value,data["id"]))
                elif key == "name" and isinstance(value,str) and 0<len(value.strip())<=64 and value.isprintable():
                    db.execute("UPDATE channel SET name=? WHERE id=?", (value.strip(),data["id"]))
                elif key == "move" and value in ("first","last"):
                    pos, = db.execute("SELECT position FROM channel WHERE id=?", (data["id"],)).fetchone()
                    if value == "first":
                        target = 1
                        db.execute("UPDATE channel SET position=position+1 WHERE position<?", (pos,))
                    else:
                        target, = db.execute("SELECT MAX(position) FROM channel").fetchone()
                        db.execute("UPDATE channel SET position=position-1 WHERE position>?", (pos,))
                    db.execute("UPDATE channel SET position=? WHERE id=?", (target,data["id"]))
                elif key == "move" and type(value) is int and value in (-1,1):
                    pos, = db.execute("SELECT position FROM channel WHERE id=?", (data["id"],)).fetchone()
                    if db.execute("UPDATE channel SET position=? WHERE position=?", (pos,pos+value)).rowcount:
                        db.execute("UPDATE channel SET position=? WHERE id=?", (pos+value,data["id"]))
                else:
                    raise ValueError
                if key in ("catalog","edit"):
                    fill_numbers(db)
        except (ValueError,TypeError,KeyError,AttributeError):
            return self.send_error(400)
        if key in ("catalog","active","edit"):
            catalog.refresh.set()
        self.reply(json.dumps(channels()))


if __name__ == "__main__":
    init()
    threading.Thread(target=catalog.xml_monitor,args=(DATA,tuner.public,check_guide),daemon=True).start()
    threading.Thread(target=catalog.monitor,args=(DB,tuner.public),daemon=True).start()
    threading.Thread(target=epg.monitor,args=(channels,DATA,check_guide),daemon=True).start()
    threading.Thread(target=tuner.monitor,args=(channels,),daemon=True).start()
    ThreadingHTTPServer((os.getenv("BIND","127.0.0.1"),8787),Handler).serve_forever()

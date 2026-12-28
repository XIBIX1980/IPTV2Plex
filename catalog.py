"""Curated sources. Catalog entries are never inserted on upgrade."""
import json
import sqlite3
import time
from pathlib import Path
from contextlib import closing
import threading
import urllib.request as web
import re

sources = {r["key"]: r for r in json.loads(Path(__file__).with_name("catalog.json").read_text("utf8")) if r["eligible"] and r["url"].startswith("https://")}
refresh = threading.Event()


def migrate(db):
    if "source" not in {r[1] for r in db.execute("pragma table_info(channel)")}:
        db.execute("ALTER TABLE channel ADD COLUMN source TEXT")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS channel_source ON channel(source)")
    db.execute("""CREATE TABLE IF NOT EXISTS checks(
        key TEXT PRIMARY KEY, url TEXT, checked INTEGER, status TEXT, formats TEXT)""")


def listing(db):
    results = {r[0]:r[1:] for r in db.execute("SELECT key,url,checked,status,formats FROM checks")}
    out = []
    for key, row in sources.items():
        url, checked, status, formats = results.get(key, ("",0,"",""))
        item = dict(row, checked=0,status="",formats=row["format"])
        if url and url == row["url"]:
            item.update(checked=checked,status=status,formats=formats or row["format"])
        out.append(item)
    return out


class NoRedirect(web.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def inspect_url(url, validate):
    try:
        validate(url)
        with web.build_opener(NoRedirect).open(url,timeout=7) as resp:
            body=resp.read(512000).decode("utf-8-sig","replace")
        if not body.strip().startswith("#EXTM3U") or "#EXT" not in body[7:] or "#EXT-X-ENDLIST" in body:
            raise ValueError
        modes=[]
        for line in body.splitlines():
            if line.startswith("#EXT-X-STREAM-INF:"):
                size=re.search(r'RESOLUTION=(\d+x\d+)',line)
                fps=re.search(r'FRAME-RATE=([\d.]+)',line)
                if size:
                    modes.append(size[1]+("@"+str(float(fps[1])).removesuffix(".0") if fps else ""))
        return "HLS erreichbar"," ".join(dict.fromkeys(modes))
    except (OSError,ValueError,web.HTTPError):
        return "Prüfung fehlgeschlagen",""


def monitor(path, validate):
    while True:
        with closing(sqlite3.connect(path)) as db:
            items=listing(db)
        for r in items:
            if not r["eligible"] or time.time()-r["checked"]<21600:
                continue
            try:
                status, formats=inspect_url(r["url"],validate)
                with closing(sqlite3.connect(path)) as db,db:
                    db.execute("REPLACE INTO checks VALUES(?,?,?,?,?)",
                               (r["key"],r["url"],int(time.time()),status,formats))
            except Exception as exc:
                print("Katalog",r["key"],type(exc).__name__,flush=True)
        time.sleep(120)


def activate(db, data):
    r=sources.get(data["value"])
    if not r:
        raise ValueError
    if not r["eligible"] or data.get("permission") is not True:
        raise ValueError
    existing=db.execute("SELECT id FROM channel WHERE source=? OR url=?",(r["key"],r["url"])).fetchone()
    if existing:
        raise ValueError
    db.execute("""INSERT INTO channel(name,url,logo,epg,formats,family,active,position,source)
        SELECT ?,?,?,'',?,?,1,count(*)+1,? FROM channel""",
        (r["name"],r["url"],r["logo"],r["format"],r["category"],r["key"]))


def xml_monitor(folder, validate, check=None):
    """Administrator-supplied public XMLTV feeds. Keep the last valid file."""
    import gzip
    import tempfile
    import xml.etree.ElementTree as ET
    config=folder/"xmltv.json"
    limit=32*1024*1024
    while True:
        try:
            feeds=json.loads(config.read_text("utf8")) if config.exists() else {}
            if not isinstance(feeds,dict) or len(feeds)>12:
                raise ValueError
        except (OSError,ValueError):
            print("xmltv.json ungültig",flush=True)
            feeds={}
        for name,url in feeds.items():
            tmp=None
            try:
                if not re.fullmatch("[a-zA-Z0-9_-]{1,48}",name) or not isinstance(url,str):
                    raise ValueError
                validate(url)
                with web.build_opener(NoRedirect).open(url,timeout=20) as res:
                    reader=gzip.GzipFile(fileobj=res) if url.split("?")[0].endswith(".gz") else res
                    data=reader.read(limit+1)
                if len(data)>limit or b"<!ENTITY" in data.upper():
                    raise ValueError
                root=ET.fromstring(data)
                if root.tag!="tv" or root.find("programme") is None:
                    raise ValueError
                target=folder/"xmltv"/("feed-"+name+".xml")
                target.parent.mkdir(exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as out:
                    tmp=Path(out.name)
                    out.write(data)
                tmp.replace(target)
                if check:
                    check()
            except Exception as exc:
                print("XMLTV-Abruf fehlgeschlagen",name,type(exc).__name__,flush=True)
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)
        time.sleep(21600)

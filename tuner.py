import catalog
import streaming
import os, re, json, sqlite3, threading, time, subprocess, socket, ipaddress
import urllib.request as web
from urllib.parse import urlsplit
from contextlib import closing
from xml.etree import ElementTree as ET
from datetime import datetime
from pathlib import Path

DATA = Path(os.getenv("DATA_DIR", Path(__file__).parent / "data"))
DB = DATA / "channels.db"
COUNT = int(os.getenv("TUNERS","2"))
slots = threading.BoundedSemaphore(COUNT)
DEVICE = os.getenv("DEVICE_ID","12345674")
LOGOS = ("daserste arte daserste hr 3sat mdr kika phoenix rbb ndr rbb swr "
         "swr tagesschau24 wdr zdf mdr zdfinfohd zdfneohd mdr srhd rbb kika hr").split()

def defaults(db):
    for i,slug in enumerate(LOGOS,1):
        url=f"https://raw.githubusercontent.com/jnk22/kodinerds-iptv/master/logos/tv/{slug}.png"
        db.execute("UPDATE channel SET logo=? WHERE id=?", (url,i))
fields = {"region":"TEXT DEFAULT '' ","logo":"TEXT DEFAULT ''","epg":"TEXT DEFAULT ''","status":"TEXT DEFAULT ''","checked":"INTEGER DEFAULT 0"}

def buffer_seconds():
    with closing(sqlite3.connect(DB)) as db:
        return db.execute("SELECT seconds FROM playback WHERE id=1").fetchone()[0]

def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS playback(id INTEGER PRIMARY KEY, seconds INTEGER CHECK(seconds BETWEEN 0 AND 8))")
    db.execute("INSERT OR IGNORE INTO playback VALUES(1,3)")
    existing = {r[1] for r in db.execute("pragma table_info(channel)")}
    for name, sql in fields.items():
        if name not in existing:
            db.execute(f"ALTER TABLE channel ADD COLUMN {name} {sql}")
    if "logo" not in existing:
        defaults(db)

def public(url):
    p = urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.port not in (443,None) or not url.isprintable():
        raise ValueError
    try:
        if not all(ipaddress.ip_address(a[4][0]).is_global for a in socket.getaddrinfo(p.hostname,443)):
            raise ValueError
    except OSError as e:
        raise ValueError from e

def edit(db, data):
    name,url,logo,epg = (data['value'][k].strip() for k in ('name','url','logo','epg'))
    if not name or len(name)>64 or not name.isprintable() or not re.fullmatch(r'[\w.:-]*',epg):
        raise ValueError
    old=db.execute("SELECT url,logo FROM channel WHERE id=?",(data["id"],)).fetchone()
    if not old or url!=old[0]:
        public(url)
    if logo and (not old or logo!=old[1]):
        public(logo)
    if not data['id']:
        db.execute("""INSERT INTO channel(name,url,logo,epg,formats,family,active,position)
          SELECT ?,?,?,?,'','Eigene',0,count(*)+1 FROM channel""",(name,url,logo,epg))
    else:
        db.execute("""UPDATE channel SET name=?,logo=?,epg=?,status='',checked=0,
          source=CASE WHEN url=? THEN source ELSE NULL END,formats=CASE WHEN url=? THEN formats ELSE '' END,url=? WHERE id=?""",
          (name,logo,epg,url,url,url,data['id']))

def check(row):
    try:
        status,formats=catalog.inspect_url(row["url"],public)
    except Exception:
        status,formats="Prüfung fehlgeschlagen",""
    with closing(sqlite3.connect(DB)) as db,db:
        db.execute("UPDATE channel SET status=?,checked=?,formats=coalesce(nullif(?,''),formats) WHERE id=? AND url=?",
                   (status,int(time.time()),formats,row['id'],row['url']))

def monitor(channels):
    while True:
        for r in channels():
            if r['active'] and time.time()-r['checked']>21600:
                check(r)
        time.sleep(60)

def guide_paths():
    return [p for p in [DATA/"guide.xml",*sorted((DATA/"xmltv").glob("*.xml"))]
            if p.is_file() and not p.is_symlink()]

def guide_files():
    return [str(p.relative_to(DATA)) for p in guide_paths()]

def guide(rows):
    root=ET.Element("tv")
    mapping={}
    by_name={}
    for r in rows:
        key="ip2sat."+str(r['id'])
        mapping.setdefault(r['epg'] or key,[]).append(key)
        if not r['epg']:
            by_name.setdefault(r['name'].casefold(),[]).append(key)
        c=ET.SubElement(root,"channel",id=key)
        ET.SubElement(c,"display-name").text=r['name']
        if r['logo']:
            ET.SubElement(c,"icon",src=r['logo'])
    automatic=set()
    if os.getenv("EPG_AUTO","1")!="0":
        enabled={"ip2sat."+str(r["id"]) for r in rows if not r["epg"]}
        for path in (DATA/"ard.xml",DATA/"srf.xml"):
            if not path.exists():
                continue
            for item in ET.parse(path).iter("programme"):
                if item.get("channel") in enabled:
                    automatic.add(item.get("channel"))
                    root.append(item)
    from copy import copy
    seen=set()
    for path in guide_paths():
        if len(automatic)==len(rows):
            break
        local=mapping.copy()
        try:
            for _,p in ET.iterparse(path):
                if p.tag=="channel" and p.get("id") not in local:
                    for label in p.findall("display-name"):
                        keys=by_name.get((label.text or "").strip().casefold())
                        if keys:
                            local[p.get("id")]=keys
                            break
                if p.tag=="programme":
                    for k in local.get(p.get("channel"),[]):
                        pair=(k,p.get("start"))
                        if k in automatic or pair in seen or not p.get("start") or not p.get("stop"):
                            continue
                        seen.add(pair)
                        item=copy(p)
                        item.attrib=dict(p.attrib,channel=k)
                        root.append(item)
                    p.clear()
        except (ET.ParseError,OSError):
            if path==DATA/"guide.xml":
                raise
            print("XMLTV nicht lesbar",path.name,flush=True)
    return root

def numbered_xmltv(root, active):
    # Translate once at the export boundary. Cached programmes and the UI
    # continue to use stable keys even when two channels exchange numbers.
    numbers = {"ip2sat."+str(r["id"]): str(r["guideNumber"]) for r in active}
    for node in root:
        attr = "id" if node.tag == "channel" else "channel"
        node.set(attr, numbers[node.get(attr)])
    return ET.tostring(root, encoding="unicode")


def schedule(root):
    now=time.time()
    shows={}
    for p in root.iter("programme"):
        try:
            a,b=[datetime.strptime(p.get(k),"%Y%m%d%H%M%S %z").timestamp() for k in ("start","stop")]
        except (ValueError,TypeError):
            continue
        if b>now:
            shows.setdefault(p.get("channel"),[]).append([a,b,p.findtext("title","")])
    return {k:sorted(v)[:20] for k,v in shows.items()}

def stream(h,r,preview):
    if not slots.acquire(timeout=0.75):
        return h.send_error(503,"All tuners busy")
    try:
        try:
            public(r['url'])
        except ValueError:
            return h.send_error(502)
        streaming.serve(h,r,preview,buffer_seconds())
    finally:
        slots.release()

def route(h,rows):
    base=os.getenv("BASE_URL") or "http://"+h.headers["Host"]
    base=base.rstrip("/")
    path=urlsplit(h.path).path
    active=[r for r in rows if r["active"]]
    def send(obj):
        h.reply(json.dumps(obj))
    if path=="/discover.json":
        return send(dict(FriendlyName="IPTV2Plex",Manufacturer="Silicondust",ModelNumber="HDHR3-US",
             FirmwareName="hdhomerun3_atsc",FirmwareVersion="20231214",DeviceID=DEVICE,DeviceAuth="ip2sat",
             TunerCount=COUNT,BaseURL=base,LineupURL=base+"/lineup.json"))
    if path=="/lineup_status.json":
        return send(dict(ScanInProgress=0,ScanPossible=1,Source="Cable",SourceList=["Cable"]))
    if path=="/lineup.json":
        return send([dict(GuideNumber=str(r["guideNumber"]),GuideName=r["name"],URL=base+"/auto/v"+str(r["id"]),HD=int("x720" in r["formats"] or "x1080" in r["formats"])) for r in active])
    if path in ("/guide.xml","/api/guide"):
        try:
            root=guide(active)
        except (ET.ParseError,OSError):
            return h.send_error(422)
        if path=="/api/guide":
            return send(schedule(root))
        return h.reply(numbered_xmltv(root,active),"application/xml")
    m=re.fullmatch(r"/(auto/v|preview/)([0-9]+)(?:\.mp4)?",path)
    if m:
        row=next((r for r in active if r["id"]==int(m[2])),None)
        if row:
            return stream(h,row,m[1]=="preview/")
    h.send_error(404)

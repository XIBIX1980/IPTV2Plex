import catalog
import json, os, sys, tempfile, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

stations = {1:'daserste',2:'arte',4:'hr',5:'3sat',7:'kika',8:'phoenix',9:'rbb',
            16:'zdf',18:'info',19:'neo',23:'kika',3:'daserste',6:'mdr',10:'ndr',11:'rbb',12:'swr',13:'swr',14:'tagesschau24',
            15:'wdr',17:'mdr',20:'mdr',21:'sr',22:'rbb',24:'hr'}
# Regional windows share a national feed outside the regional slots.
regions = {6:'mdrs',17:'mdrth',20:'mdrsa',9:'rbbbe',11:'rbbbr',22:'rbbbe',
           12:'swrrp',13:'swrbw',10:'ndrnds',15:'wdrkoel','de69':'brnord','de71':'brsued'}
options = {
    10:dict(ndrnds='Niedersachsen',ndrhh='Hamburg',ndrsh='Schleswig-Holstein',ndrmvp='Mecklenburg-Vorpommern'),
    15:dict(wdrkoel='Köln',wdrduis='Duisburg',wdrmuen='Münster',wdresse='Essen',wdrbonn='Bonn',
            wdraach='Aachen',wdrwupp='Wuppertal',wdrdort='Dortmund',wdrsieg='Siegen',wdrbiel='Bielefeld',wdrdues='Düsseldorf')
}


def regional_id(row):
    default=regions.get(row.get('source') or row['id'])
    choice=row.get('region')
    return choice if choice in options.get(row['id'],{}) else default


def broadcasts(entries, parent, region, inherited=None):
    for entry in entries:
        station=(entry.get('channel') or {}).get('id') or inherited or parent
        if not region or station in (parent,region):
            yield entry
        yield from broadcasts(entry.get('followUps') or [],parent,region,station)


def regional_schedule(channel, region):
    parent=channel["id"]
    entries=[p for slot in channel["timeSlots"] for p in slot]
    yield from broadcasts(entries,parent,region)
    if region!='swrrp':
        return
    # The source labels the shared SWR schedule swrbw. Overlay only explicit
    # Rheinland-Pfalz opt-outs, including windows with different durations.
    def interval(p):
        return tuple(datetime.fromisoformat(p[k]) for k in ('beginNet','broadcastEnd'))
    windows=sorted(interval(p) for p in broadcasts(entries,parent,region)
                   if p.get('beginNet') and p.get('broadcastEnd') and p.get('title'))
    for p in broadcasts(entries,parent,'swrbw'):
        if not p.get('beginNet') or not p.get('broadcastEnd'):
            continue
        a,b=interval(p)
        for left,right in windows:
            if right<=a or left>=b:
                continue
            if left>a:
                yield dict(p,beginNet=a.isoformat(),broadcastEnd=left.isoformat())
            a=max(a,right)
        if a<b:
            yield dict(p,beginNet=a.isoformat(),broadcastEnd=b.isoformat())


def audit(rows, root, start=None):
    start=int(time.time() if start is None else start)
    end=start+72*3600
    by_id={'ip2sat.'+str(r['id']):[] for r in rows}
    malformed=set()
    for item in root.iter('programme'):
        key=item.get('channel')
        if key not in by_id:
            continue
        try:
            a,b=[int(datetime.strptime(item.get(k),'%Y%m%d%H%M%S %z').timestamp()) for k in ('start','stop')]
            if b<=a:
                raise ValueError
        except (ValueError,TypeError,OverflowError):
            malformed.add(key)
            continue
        if b<=start or a>=end:
            continue
        title=(item.findtext('title') or '').strip()
        if title.casefold() in ('','unbekannte sendung','unknown program','unknown airing'):
            continue
        by_id[key].append((max(start,a),min(end,b),title))
    channels=[]
    for row in rows:
        key='ip2sat.'+str(row['id'])
        gaps,overlaps,notices=[],[],set()
        pos=start
        for a,b,title in sorted(by_id[key]):
            if a>pos:
                gaps.append([pos,a])
            if a<pos:
                overlaps.append([a,min(pos,b)])
            if title.casefold().startswith(('ausstrahlung von tagesschau24 endet','sendeschluss','sendepause')):
                notices.add(title)
            pos=max(pos,b)
        if pos<end:
            gaps.append([pos,end])
        missing=sum(b-a for a,b in gaps)
        channels.append(dict(id=row['id'],name=row['name'],number=row['guideNumber'],
            coverage=(end-start-missing)*10000//(end-start)/100,missing=missing,
            gaps=gaps,overlaps=overlaps,invalid=key in malformed,notices=sorted(notices),
            region=regional_id(row) if not row.get('epg') else None))
    return dict(start=start,end=end,channels=channels,
                warnings=sum(bool(r['gaps'] or r['overlaps'] or r['invalid']) for r in channels))

def fetch(url):
    with urllib.request.urlopen(url,timeout=25) as f:
        return json.load(f)

from zoneinfo import ZoneInfo
import time

status = {"state":"starting"}
def zdf_grid(day):
    url = "https://il.srgssr.ch/integrationlayer/2.0/srf/programGuideNonSrg/tv/byDate/"
    channels = fetch(url + day.isoformat() + "?reduced=true")["programGuide"]
    shows = []
    for channel in channels:
        if channel["channel"]["id"] == "zdf":
            for entry in channel["programList"]:
                shows.append(dict(title=entry.get("title"), beginNet=entry.get("startTime"),
                                  broadcastEnd=entry.get("endTime")))
    return {"channels":[{"id":"zdf","timeSlots":[shows]}]}


def update(rows, target, source="ard"):
    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo("Europe/Berlin")).date()
    root = ET.Element("tv", {"generator-info-name":"IPTV2Plex "+source})
    ids={}
    local_ids={}
    for row in rows:
        i=row['id']
        src=catalog.sources.get(row.get("source"))
        station=src["ard"] if src and src["url"]==row["url"] else stations.get(i)
        if not row['active'] or not station or row.get("epg"):
            continue
        if (station == 'zdf') != (source == 'srf'):
            continue
        key='ip2sat.'+str(i)
        ids.setdefault(station,[]).append(key)
        local_ids[key]=regional_id(row)
        ch=ET.SubElement(root,'channel',id=key)
        ET.SubElement(ch,'display-name').text=row['name']
        if row['logo']:
            ET.SubElement(ch,'icon',src=row['logo'])
    if not ids:
        return 0
    def stamp(t):
        return t.astimezone(timezone.utc).strftime('%Y%m%d%H%M%S +0000')
    days=set()
    seen=set()
    coverage={}
    for offset in range(-1,5):
        day=today+timedelta(days=offset)
        try:
            grid = zdf_grid(day) if source == "srf" else fetch(
                'https://programm-api.ard.de/program/api/program?day='+day.isoformat())
        except (OSError, ValueError) as err:
            print(day,err)
            continue
        for channel in grid['channels']:
            for key in ids.get(channel['id'],[]):
                for p in regional_schedule(channel,local_ids[key]):
                    if not all(p.get(k) for k in ('beginNet','broadcastEnd','title')):
                        continue
                    a,b=[datetime.fromisoformat(p[k]) for k in ('beginNet','broadcastEnd')]
                    if b<=a or (key,a) in seen:
                        continue
                    days.add((key,a.astimezone(ZoneInfo("Europe/Berlin")).date()))
                    seen.add((key,a))
                    coverage[key]=max(coverage.get(key,b),b)
                    item=ET.SubElement(root,'programme',channel=key,start=stamp(a),stop=stamp(b))
                    ET.SubElement(item,'title',lang='de').text=p['title']
                    if isinstance(p.get('subline'),str) and p['subline']:
                        ET.SubElement(item,'sub-title',lang='de').text=p['subline']
    # A missing regional feed must not freeze the other stations.
    incomplete={key for group in ids.values() for key in group
                if coverage.get(key,now)<now+timedelta(hours=12) or (key,today) not in days}
    if incomplete:
        previous={}
        if target.exists():
            for old in ET.parse(target).iter('programme'):
                if old.get('channel') in incomplete and old.get('stop','')>stamp(now):
                    previous.setdefault(old.get('channel'),[]).append(old)
        for key,items in previous.items():
            if max(p.get('stop') for p in items)>stamp(coverage.get(key,now)):
                root[:]=[p for p in root if p.get('channel')!=key]
                root.extend(items)
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as tmp:
        name=tmp.name
    try:
        ET.ElementTree(root).write(name,encoding="utf-8",xml_declaration=True)
        ET.parse(name)
        os.replace(name,target)
    finally:
        Path(name).unlink(missing_ok=True)
    if incomplete:
        raise ValueError("EPG unvollständig: "+", ".join(sorted(incomplete)))
    return len(seen)

def monitor(channels, folder, check=None):
    global status
    if os.getenv('EPG_AUTO','1')=='0':
        status={'state':'off'}
        return
    local=ZoneInfo('Europe/Berlin')
    targets={'ard':folder/'ard.xml','srf':folder/'srf.xml'}
    while True:
        status={'state':'running'}
        rows=channels()
        counts={}
        failed=[]
        for source,target in targets.items():
            try:
                counts[source]=update(rows,target,source)
            except Exception as exc:
                failed.append(source)
                print('EPG:',source,exc,flush=True)
        if not failed:
            now=datetime.now(local)
            due=now.replace(hour=4,minute=0,second=0,microsecond=0)
            if due<=now:
                due+=timedelta(days=1)
            status={'state':'ok','count':sum(counts.values()),'sources':counts,
                    'updated':int(time.time()),'next':int(due.timestamp())}
        else:
            status={'state':'retry','next':int(time.time())+1800,'failed':failed,'sources':counts}
        if check:
            check()
        print('EPG',status,flush=True)
        catalog.refresh.wait(max(1,status['next']-time.time()))
        catalog.refresh.clear()
        time.sleep(3)

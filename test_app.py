import json
from xml.etree import ElementTree as ET
import os
import subprocess
import sys
import tempfile
import time
import urllib.request as http
from pathlib import Path
from contextlib import contextmanager


@contextmanager
def server(folder):
    p = subprocess.Popen([sys.executable, "app.py"], env=dict(os.environ, DATA_DIR=folder, BIND="127.0.0.1"))
    try:
        for _ in range(50):
            if p.poll() is not None:
                raise RuntimeError("Server failed")
            if Path(folder, "channels.db").exists():
                try:
                    http.urlopen("http://127.0.0.1:8787/", timeout=1).close()
                    break
                except OSError:
                    pass
            time.sleep(.1)
        yield
    finally:
        p.terminate()
        p.wait()


def api(field=None, value=None):
    body = json.dumps(dict(id=2,field=field,value=value)).encode() if field else None
    req = http.Request("http://127.0.0.1:8787/api/channels",body,{"X-IPTV2Plex":"1"})
    return json.load(http.urlopen(req))


with tempfile.TemporaryDirectory() as folder:
    with server(folder):
        rows = api()
        assert len(rows)==24
        assert all(r["logo"] for r in rows)
        base="http://127.0.0.1:8787"
        settings=base+"/api/streaming"
        assert json.load(http.urlopen(settings))["seconds"]==3
        for value in (0,8,-1,9,True,"1",4):
            request=http.Request(settings,json.dumps({"seconds":value}).encode(),{"X-IPTV2Plex":"1"})
            try:
                assert json.load(http.urlopen(request))["seconds"]==value and type(value)==int and 0<=value<=8
            except http.HTTPError as error:
                assert error.code==400 and (type(value)!=int or not 0<=value<=8)
        device=json.load(http.urlopen(base+"/discover.json"))
        lineup=json.load(http.urlopen(device["LineupURL"]))
        assert len(lineup)==16 and lineup[0]["URL"]==base+"/auto/v1"
        Path(folder,"guide.xml").write_text('<tv><channel id="ard"><display-name>Das Erste DE</display-name></channel><programme start="20991224150000 +0100" stop="20991224160000 +0100" channel="ard"><title>Test</title></programme></tv>')
        assert json.load(http.urlopen(base+"/api/guide"))["ip2sat.3"][0][-1]=="Test"
        assert [r["id"] for r in rows if r["active"]]==[1,3,4,6,9,10,11,12,13,14,15,17,20,21,22,24]
        playlist = http.urlopen("http://127.0.0.1:8787/playlist.m3u").read().decode().splitlines()
        assert playlist[2::2]==[r["url"] for r in rows if r["active"]]
        def check_exports():
            lineup=json.load(http.urlopen(device["LineupURL"]))
            xml=ET.fromstring(http.urlopen(base+"/guide.xml").read())
            expected=[(x["GuideNumber"],x["GuideName"]) for x in lineup]
            assert [(c.get("id"),c.findtext("display-name")) for c in xml.findall("channel")]==expected
            number=next(n for n,title in expected if title=="Das Erste DE")
            assert xml.find("programme").get("channel")==number
            entries=http.urlopen(base+"/playlist.m3u").read().decode().splitlines()[1::2]
            assert len(entries)==len(expected)
            for entry,(n,title) in zip(entries,expected):
                assert f'tvg-id="{n}" tvg-chno="{n}"' in entry and entry.endswith(","+title)
        check_exports()
        api("active",True)
        api("name","Test")
        api("move",-1)
        for end,expected in [("last",[1,*range(3,25),2]),("last",[1,*range(3,25),2]),
                             ("first",[2,1,*range(3,25)]),("first",[2,1,*range(3,25)])]:
            sorted_rows=api("move",end)
            check_exports()
            assert [r["id"] for r in sorted_rows]==expected
            assert [r["position"] for r in sorted_rows]==list(range(1,25))
            assert [r["GuideNumber"] for r in json.load(http.urlopen(device["LineupURL"]))]==[str(n) for n in range(1,18)]
            assert http.urlopen(base+"/playlist.m3u").read().decode().splitlines()[2::2]==[r["url"] for r in sorted_rows if r["active"]]
        def lineup_now():
            return json.load(http.urlopen(device["LineupURL"]))
        auto=lineup_now()
        api("numbering",{"mode":"fixed"})
        check_exports()
        assert [x["GuideNumber"] for x in lineup_now()]==[x["URL"].split("/auto/v")[1] for x in auto]
        nums={str(r["id"]):r["id"]+100 for r in sorted_rows}
        api("numbering",{"mode":"manual","numbers":nums})
        check_exports()
        assert lineup_now()[0]["GuideNumber"]=="102"
        assert [x["URL"] for x in lineup_now()]==[x["URL"] for x in auto]
        assert "ip2sat.3" in json.load(http.urlopen(base+"/api/guide"))
        for bad in (0,-1,10000,True,101,"3"):
            try:
                api("numbering",{"mode":"manual","numbers":dict(nums,**{"2":bad})})
                raise AssertionError
            except http.HTTPError as e:
                assert e.code==400
        check_exports()
        assert lineup_now()[0]["GuideNumber"]=="102"
    with server(folder):
        assert api()[0]["numbering"]=="manual"
        assert api("numbering",{"mode":"auto"})[0]["guideNumber"]==1
        assert json.load(http.urlopen(settings))["seconds"]==4
        first=api()[0]
        assert first["active"] and first["name"]=="Test" and first["id"]==2
print("OK")

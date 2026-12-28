"""Offline catalog and guide tests."""
import io
import gzip
import json
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch
import catalog
import tuner
import app

def test():
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        app.DATA=tuner.DATA=folder
        app.DB=tuner.DB=folder/"channels.db"
        app.init()
        with sqlite3.connect(app.DB) as db:
            assert len(catalog.listing(db))==34
            assert all(x["eligible"] and x["url"] for x in catalog.listing(db))
            assert len(app.channels())==24
            for key,authorized in [('de-bund',True),('de119',False)]:
                try:
                    catalog.activate(db,dict(value=key,permission=authorized))
                    raise AssertionError
                except ValueError:
                    pass
            catalog.activate(db,dict(value='de119',permission=True))
            db.commit()
            app.init()
            channel=app.channels()[-1]
            assert channel['id']==25 and channel['active']
            xml=b'<tv><channel id="d"><display-name>DW English</display-name></channel><programme start="20990101000000 +0000" stop="20990101003000 +0000" channel="d"><title>Example</title></programme></tv>'
            (folder/'xmltv.json').write_text(json.dumps({'test':'https://example.org/guide.xml.gz'}))
            for body in [xml,b'broken']:
                with patch('catalog.web.build_opener') as opener,patch('catalog.time.sleep',side_effect=StopIteration):
                    opener.return_value.open.return_value=io.BytesIO(gzip.compress(body))
                    try:
                        catalog.xml_monitor(folder,lambda url:None)
                    except StopIteration:
                        pass
                assert (folder/'xmltv/feed-test.xml').read_bytes()==xml
            assert tuner.schedule(tuner.guide([channel]))['ip2sat.25'][0][2]=='Example'
            assert not tuner.guide([]).findall('programme')
            with patch('tuner.public'):
                tuner.edit(db,dict(id=25,value=dict(name='changed',url='https://example.org/new.m3u8',logo='',epg='')))
            assert db.execute('select source from channel where id=25').fetchone()==(None,)
        db.close()

if __name__=='__main__':
    test()
    print('Catalog + XMLTV OK')

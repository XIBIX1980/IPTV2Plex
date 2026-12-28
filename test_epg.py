import xml.etree.ElementTree as ET
import epg
from datetime import datetime, timezone

def xmlstamp(t):
    return datetime.fromtimestamp(t,timezone.utc).strftime('%Y%m%d%H%M%S +0000')

def test():
    rows=[dict(id=i,guideNumber=i,name=str(i)) for i in [1,2,3]]
    root=ET.Element('tv')
    for n,start,end,title in [(1,0,100,'In unbekannten Tiefen'),(1,110,200,'Film'),
            (1,150,259200,'Doku'),(2,0,259200,'Unbekannte Sendung'),(3,0,259200,'Sendeschluss')]:
        p=ET.SubElement(root,'programme',channel='ip2sat.'+str(n),start=xmlstamp(start),stop=xmlstamp(end))
        ET.SubElement(p,'title').text=title
    result=epg.audit(rows,root,0)
    a,b,c=result['channels']
    assert result['warnings']==2 and a['gaps']==[[100,110]] and a['overlaps']==[[150,200]]
    assert a['coverage']<100 and b['coverage']==0 and c['notices']==['Sendeschluss']
    channel=dict(id='kika',timeSlots=[[dict(title='A',followUps=[dict(title='B',followUps=[dict(title='C')])])]])
    assert [p['title'] for p in epg.regional_schedule(channel,None)]==list('ABC')
    def item(region,start,end):
        return dict(channel=dict(id=region),title=region,beginNet=datetime.fromtimestamp(start,timezone.utc).isoformat(),
                    broadcastEnd=datetime.fromtimestamp(end,timezone.utc).isoformat())
    swr=dict(id='swr',timeSlots=[[item('swrbw',0,100),item('swrrp',10,40),item('swrrp',40,90)]])
    intervals=sorted((p['beginNet'],p['broadcastEnd']) for p in epg.regional_schedule(swr,'swrrp'))
    assert len(intervals)==4 and all(a[1]==b[0] for a,b in zip(intervals,intervals[1:]))
    for parent,regions in [('mdr',['mdrs','mdrsa','mdrth']),('rbb',['rbbbr','rbbbe']),('br',['brsued','brnord']),
                           ('ndr',epg.options[10]),('wdr',epg.options[15])]:
        feed=dict(id=parent,timeSlots=[[item(parent,0,20)]+[item(k,20,50) for k in regions]])
        for key in regions:
            assert [p['title'] for p in epg.regional_schedule(feed,key)]==[parent,key]
    print('EPG checks OK')

if __name__=='__main__':
    test()

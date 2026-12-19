"""Offline experiment only. Read saved OSM + final NET, never update project resources."""
import asyncio
import csv
import hashlib
import json
import os
import subprocess
import sys
import time
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import shapefile
import sumolib
from pyproj import CRS
from sumolib.geomhelper import polyLength, positionAtShapeOffset

HERE = Path(__file__).resolve().parent
BASE = HERE / 'results'
OUT = BASE / 'admin_taz_trial'
sys.path.insert(0,str(HERE.parent))
os.environ['LOG_DIR'] = str(OUT/'logs')
from backend.skill_runtime.runtime import SkillRuntime
from backend.skill_runtime.traffic_models import TRAFFIC_SKILLS
from backend.infrastructure.sumo.environment import find_binary
from backend.uploads.parsing import parse_upload, _inside

PLACES = dict(tiananmen='天安门', university='广州大学城', chancheng='佛山禅城', tianhe='广州天河', baoan='深圳宝安')


def rings(parts, nodes):
    """Assemble unordered and reversed member ways, reject missing or branching joins."""
    work = [list(p) for p in parts]
    result = []
    while work:
        chain = work.pop()
        while chain[-1] != chain[0]:
            following = [i for i, p in enumerate(work) if chain[-1] in (p[0],p[-1])]
            if len(following) != 1:
                raise ValueError('open or ambiguous ring')
            part = work.pop(following[0])
            if part[0] != chain[-1]:
                part.reverse()
            chain.extend(part[1:])
        if len(set(chain)) < 3:
            raise ValueError('degenerate ring')
        result.append([nodes[k] for k in chain])
    return result


def polygons(outer, inner, nodes):
    shells = [[r] for r in rings(outer,nodes)]
    if not shells:
        raise ValueError('no outer ring')
    for hole in rings(inner,nodes):
        candidates = [shell for shell in shells if _inside(hole[0], shell[0])]
        if len(candidates) != 1:
            raise ValueError('unassigned hole')
        candidates[0].append(hole)
    return shells


def boundaries(path):
    nodes, ways, relations = {}, {}, []
    for _, e in ET.iterparse(path):
        if e.tag == 'node':
            nodes[e.get('id')] = (float(e.get('lon')),float(e.get('lat')))
        elif e.tag == 'way':
            ways[e.get('id')] = [nd.get('ref') for nd in e.findall('nd')]
        elif e.tag == 'relation':
            tags = {t.get('k'):t.get('v') for t in e.findall('tag')}
            if tags.get('boundary') == 'administrative':
                members = [(m.get('ref'),m.get('role')) for m in e.findall('member')
                           if m.get('type') == 'way' and m.get('role') in ('','outer','inner')]
                relations.append((e.get('id'), tags, members))
        else:
            continue
        e.clear()
    groups = defaultdict(list)
    skipped = Counter()
    for key, tags, members in relations:
        try:
            level = int(tags.get('admin_level','0'))
            geo = polygons([ways[w] for w,r in members if r != 'inner'],
                           [ways[w] for w,r in members if r == 'inner'],nodes)
        except (KeyError, ValueError, IndexError) as ex:
            skipped[type(ex).__name__] += 1
            continue
        groups[level].append(dict(zone_id='osm_'+key,name=tags.get('name',key),level=level,geo=geo))
    return dict(groups),len(relations),dict(skipped)


def contains(x, y, ring):
    points = np.array(ring)
    lo, hi = points.min(axis=0), points.max(axis=0)
    idx = np.flatnonzero((x>=lo[0]) & (x<=hi[0]) & (y>=lo[1]) & (y<=hi[1]))
    result = np.zeros(len(x),dtype=bool)
    if not len(idx):
        return result
    # Sort by latitude so each segment tests only the crossing scanlines.
    idx = idx[np.argsort(y[idx])]
    yy = y[idx]
    start,stop = np.searchsorted(yy, [np.minimum(points[1:,1],points[:-1,1]),
                                      np.maximum(points[1:,1],points[:-1,1])])
    for i in np.flatnonzero(start<stop):
        target=idx[start[i]:stop[i]]
        a,b=ring[i]; c,d=ring[i+1]
        result[target] ^= x[target] < a + (c-a)*(y[target]-b)/(d-b)
    return result


def assign(groups, net, parent_id):
    edges = [e for e in net.getEdges() if not e.getID().startswith(':') and e.allows('passenger')]
    ids = np.array([e.getID() for e in edges])
    points = [positionAtShapeOffset(e.getShape(),polyLength(e.getShape())/2) for e in edges]
    x,y = net.convertXY2LonLat(*np.asarray(points).T)
    parent = next((z for rows in groups.values() for z in rows if z['zone_id']==parent_id), None)
    target = np.ones(len(ids),dtype=bool)
    if parent:
        target[:] = False
        for shell,*holes in parent['geo']:
            mask = contains(x,y,shell)
            for hole in holes:
                mask &= ~contains(x,y,hole)
            target |= mask
    levels = {}
    for level,zones in groups.items():
        hits = np.zeros(len(ids),dtype=int)
        for z in zones:
            inside = np.zeros(len(ids),dtype=bool)
            for shell,*holes in z['geo']:
                mask = contains(x,y,shell)
                for hole in holes:
                    mask &= ~contains(x,y,hole)
                inside |= mask
            z['mask'] = inside
            inside &= target
            hits += inside
        for z in zones:
            z['edges'] = ids[z.pop('mask') & (hits==1)].tolist()
        valid = [z for z in zones if z['edges']]
        levels[level] = dict(complete=len(zones),usable=len(valid),overlapping=int((hits>1).sum()),
                             mapped=int((hits==1).sum()),total=len(edges),scope=int(target.sum()))
    choices = [level for level,item in levels.items() if item['usable']>=2 and level>(parent['level'] if parent else 0)]
    chosen = max(choices,key=lambda level:(levels[level]['mapped'],level),default=None)
    selected = [z for z in groups.get(chosen,[]) if z['edges']]
    return levels, chosen, selected, ids,x,y,target,parent


def export(folder,zones):
    root=ET.Element('tazs')
    features=[]
    with (folder/'zones.csv').open('w',encoding='utf-8-sig',newline='') as f, shapefile.Writer(str(folder/'zones'),shapeType=5) as shape:
        table=csv.writer(f)
        table.writerow(['zone_id','name','admin_level','edge_count'])
        shape.field('zone_id','C',size=40)
        shape.field('name','C',size=128)
        for z in zones:
            key=z['zone_id']
            ET.SubElement(root,'taz',id=key,edges=' '.join(z['edges']))
            table.writerow([key,z['name'],z['level'],len(z['edges'])])
            parts=[]
            geo=[]
            for poly in z['geo']:
                rings=[]
                for i,ring in enumerate(poly):
                    area=sum(a*d-b*c for (a,b),(c,d) in zip(ring,ring[1:]))
                    forward = ring if (area>0)==(i==0) else ring[::-1]
                    rings.append(forward)
                    parts.append(forward[::-1])
                geo.append(rings)
            shape.poly(parts)
            shape.record(key,z['name'])
            features.append(dict(type='Feature',properties=dict(zone_id=key,name=z['name'],admin_level=z['level']),
                                 geometry=dict(type='MultiPolygon',coordinates=geo)))
    (folder/'zones.prj').write_text(CRS.from_epsg(4326).to_wkt(version='WKT1_ESRI'),encoding='utf8')
    with zipfile.ZipFile(folder/'zones.zip','w',zipfile.ZIP_DEFLATED) as archive:
        for suffix in ('.prj','.shp','.shx','.dbf'):
            archive.write(folder/('zones'+suffix),'zones'+suffix)
    ET.ElementTree(root).write(folder/'zones.taz.xml',encoding='utf-8',xml_declaration=True)
    (folder/'zones.geojson').write_text(json.dumps(dict(type='FeatureCollection',features=features),ensure_ascii=False),encoding='utf8')
    checks={}
    for suffix in ('.geojson','.zip'):
        try:
            checks[suffix]=parse_upload((folder/('zones'+suffix)).read_bytes(),suffix)['feature_count']
        except Exception as exc:
            checks[suffix]=str(exc)
    return checks

def analyze(name):
    start=time.time()
    folder=OUT/name
    folder.mkdir(exist_ok=True,parents=True)
    osm=sorted(BASE.glob('place_live_*/'+name+'/*.osm.xml'))[-1]
    path=next(osm.parent.glob('*.net.xml'))
    groups,total,skipped=boundaries(osm)
    net=sumolib.net.readNet(str(path),withConnections=False,withFoes=False)
    # Prefer the original place search, including when testing a replay of the same bbox.
    meta=json.loads((osm.parent/'manifest.json').read_text(encoding='utf8'))
    search=meta.get('geocoding')
    for p in sorted(BASE.glob('place_live_*/'+name+'/manifest.json')):
        alternate=json.loads(p.read_text(encoding='utf8'))
        if not search and alternate.get('bbox')==meta.get('bbox'):
            search=alternate.get('geocoding')
    parent_id='osm_'+str(search['osm_id']) if search and search.get('osm_type')=='relation' else None
    levels,level,zones,ids,x,y,target,parent=assign(groups,net,parent_id)
    info=dict(name=PLACES[name],net=str(path.relative_to(BASE)),relations=total,skipped=skipped,levels=levels,
              level=level,edges=len(ids),parent=parent['name'] if parent else None)
    if zones:
        info['files']=export(folder,zones)
    np.savez_compressed(folder/'points.npz',ids=ids,x=x,y=y,target=target)
    info['elapsed']=round(time.time()-start,2)
    (folder/'report.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf8')
    print(info,flush=True)


if __name__=='__main__':
    for place in sys.argv[1:] or PLACES:
        analyze(place)

"""Preserve individual zone geometry/IDs instead of the download bbox adapter."""
import io,json,zipfile
from pathlib import Path
import xml.etree.ElementTree as ET
from .traffic_io import is_xml,xml,number,coordinates
from .traffic_common import allowed_edges,resolve_edge

def build_zones(path,net,p):
    if is_xml(path):
        root=xml(path)
        if root.tag not in {'tazs','additional'}:raise ValueError('需要 TAZ XML')
        result=ET.Element('tazs');seen=set()
        for zone in root.findall('taz'):
            name=zone.get('id')
            if not name or name in seen:raise ValueError('分区 ID 缺失或重复')
            seen.add(name);targets=zone.get('edges','').split()
            if targets:
                for edge in targets:resolve_edge(net,edge,p)
                ET.SubElement(result,'taz',id=name,edges=' '.join(targets))
            else:
                item=ET.SubElement(result,'taz',id=name)
                for tag in ('tazSource','tazSink'):
                    values=zone.findall(tag)
                    if not values or not any(number(v.get('weight',1),'TAZ 权重',positive=True)>0 for v in values):raise ValueError('TAZ 必须有正权重源和汇')
                    for v in values:
                        resolve_edge(net,v.get('id'),p);ET.SubElement(item,tag,id=v.get('id'),weight=str(number(v.get('weight',1),'TAZ 权重',positive=True)))
        if not seen:raise ValueError('没有分区记录')
        return result
    data=Path(path).read_bytes();features=[]
    from backend.uploads.parsing import _inside,_intersects,_zone_id,_transformer,parse_upload
    if data.startswith(b'PK'):
        # Existing parser validates traversal, duplicates, symlinks, sizes and .prj.
        parse_upload(data,'.zip')
        import shapefile
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            parts={Path(n).suffix.lower():archive.read(n) for n in archive.namelist() if Path(n).suffix.lower() in {'.shp','.shx','.dbf','.prj'}}
        transform=_transformer(parts['.prj'].decode('utf-8-sig'))
        reader=shapefile.Reader(shp=io.BytesIO(parts['.shp']),shx=io.BytesIO(parts['.shx']),dbf=io.BytesIO(parts['.dbf']))
        for record in reader.iterShapeRecords():
            geo=record.shape.__geo_interface__;features.append({'type':'Feature','properties':record.record.as_dict(),'geometry':geo})
        reader.close()
    else:
        content=json.loads(data.decode('utf-8-sig'))
        features=content.get('features',[]) if content.get('type')=='FeatureCollection' else [content]
        transform=None
        if p.crs=='EPSG:4326':parse_upload(data,'.geojson')
    # Re-import exported administrative polygons with the same midpoint and
    # directional reachability rules. Custom zone geometries keep their old semantics.
    if features and p.crs == 'EPSG:4326' and all(
        (f.get('properties') or {}).get('osm_admin') for f in features
    ):
        from .admin_zones import assign, zone_xml
        groups = {}
        seen_ids = set()
        for feature in features:
            key = _zone_id(feature)
            if not key or key in seen_ids:
                raise ValueError('分区 ID 缺失或重复')
            seen_ids.add(key)
            geo = feature['geometry']
            polygons = [geo['coordinates']] if geo['type'] == 'Polygon' else geo['coordinates']
            if transform:
                polygons = [[[transform.transform(*xy[:2]) for xy in ring] for ring in poly] for poly in polygons]
            level = int(feature['properties']['osm_admin'])
            groups.setdefault(level, []).append(dict(zone_id=key, geo=polygons))
        zones, _ = assign(groups, net, vehicle=p.vehicle_class)
        if not zones:
            raise ValueError('当前车型缺少两个具有可达起终点的行政分区，请更换分区或车型。')
        return zone_xml(zones)
    root=ET.Element('tazs');seen=set()
    for feature in features:
        name=_zone_id(feature)
        if name is None or name in seen:raise ValueError('分区需要唯一 id/zone_id/taz_id，保留字符串编号')
        seen.add(name);geo=feature.get('geometry',{})
        polygons=[geo['coordinates']] if geo.get('type')=='Polygon' else geo.get('coordinates',[]) if geo.get('type')=='MultiPolygon' else []
        if not polygons:raise ValueError('分区必须是 Polygon/MultiPolygon')
        converted=[]
        for polygon in polygons:
            rings=[]
            for ring in polygon:
                points=[]
                for point in ring:
                    x,y=point[:2]
                    if transform:x,y=transform.transform(x,y)
                    points.append(coordinates(net,x,y,p if not transform else p.model_copy(update={'crs':'EPSG:4326'})))
                if len(points)<4 or points[0]!=points[-1]:raise ValueError('分区环必须闭合')
                rings.append(points)
            converted.append(rings)
        selected=[]
        for edge in allowed_edges(net,p):
            shape=edge.getShape()
            match=False
            for rings in converted:
                outer,*holes=rings
                if any(_inside(point,outer) and not any(_inside(point,hole) for hole in holes) for point in shape):match=True
                if any(_intersects(a,b,c,d) for a,b in zip(shape,shape[1:]) for c,d in zip(outer,outer[1:])):match=True
            if match:selected.append(edge.getID())
        if not selected:raise ValueError('分区没有可通行道路：'+name)
        ET.SubElement(root,'taz',id=name,edges=' '.join(sorted(selected)))
    if not seen:raise ValueError('分区文件没有记录')
    return root

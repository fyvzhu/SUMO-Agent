"""Strict demand data adapters shared by uploads and native generators."""
import csv,io,math
from datetime import datetime
from pathlib import Path
import xml.etree.ElementTree as ET
from .real_network import _xml_root

def number(value,label='数值',integer=False,positive=False):
    if isinstance(value,bool):raise ValueError(label+'不能为布尔值')
    try:result=float(value)
    except (ValueError,TypeError) as exc:raise ValueError(label+'必须是数值') from exc
    if not math.isfinite(result) or (positive and result<=0):raise ValueError(label+'必须是有效有限数值')
    if integer and (not result.is_integer() or result<0):raise ValueError(label+'必须为非负整数')
    return int(result) if integer else result

def table(path):
    data=Path(path).read_bytes()
    try:text=data.decode('utf-8-sig')
    except UnicodeError as exc:raise ValueError('CSV 必须使用 UTF-8 编码') from exc
    first=text.splitlines()[0] if text else ''
    reader=csv.DictReader(io.StringIO(text),delimiter=';' if first.count(';')>first.count(',') else ',')
    if not reader.fieldnames or len(set(reader.fieldnames))!=len(reader.fieldnames):raise ValueError('CSV 缺少或重复表头')
    rows=[]
    for index,row in enumerate(reader,2):
        if None in row or any(v is None for v in row.values()):raise ValueError(f'CSV 第{index}行列数不符')
        rows.append({k.strip():v.strip() for k,v in row.items()})
    if not rows:raise ValueError('输入数据没有记录')
    return rows

def require(row,keys):
    missing=[k for k in keys if k not in row or row[k]=='']
    if missing:raise ValueError('数据缺少字段：'+','.join(missing))

def xml(path):
    root=_xml_root(Path(path).read_bytes(),'车流输入')
    for item in root.iter():
        if item.tag in {'include','xi:include'} or '}' in item.tag or any(k in item.attrib for k in ('href','file','files')):
            raise ValueError('输入 XML 不允许外部文件引用')
    return root

def is_xml(path):return Path(path).read_bytes().lstrip(b'\xef\xbb\xbf \r\n\t').startswith(b'<')

def turn_rows(source):
    if not is_xml(source):
        return table(source)
    rows = [
        {**window.attrib, 'from_edge': relation.get('from', ''), 'to_edge': relation.get('to', ''),
         'probability': relation.get('probability', '')}
        for window in xml(source).findall('interval') for relation in window.findall('edgeRelation')
    ]
    if not rows:
        raise ValueError('转向比例文件没有记录')
    return rows


def write(path,root):
    ET.ElementTree(root).write(path,encoding='utf-8',xml_declaration=True)
    return Path(path)

def time_value(value,origin=None):
    try:return number(value,'时间')
    except ValueError:
        if not origin:raise ValueError('实际日期时间需要指定 time_origin（含时区）')
        try:
            a=datetime.fromisoformat(str(value).replace('Z','+00:00'));b=datetime.fromisoformat(origin.replace('Z','+00:00'))
            if a.tzinfo is None or b.tzinfo is None:raise ValueError('时间必须包含时区')
            return (a-b).total_seconds()
        except (ValueError,TypeError) as exc:raise ValueError('无法解析时间或时区') from exc

def interval(row,parameters):
    begin=number(row.get('begin',parameters.begin),'开始时间');end=number(row.get('end',parameters.end),'结束时间')
    if not parameters.begin<=begin<end<=parameters.end:raise ValueError('数据时段越界，请调整生成时段或修正文件')
    return begin,end

def coordinates(net,x,y,parameters):
    x,y=number(x,'坐标'),number(y,'坐标')
    if parameters.crs=='EPSG:4326':
        if not(-180<=x<=180 and -90<=y<=90) or not net.hasGeoProj():raise ValueError('经纬度数据需要有效地理投影和 WGS84 坐标')
        x,y=net.convertLonLat2XY(x,y)
    return x,y

def snap(net,x,y,parameters):
    x,y=coordinates(net,x,y,parameters)
    candidates=sorted(((e,d) for e,d in net.getNeighboringEdges(x,y,parameters.max_snap_distance_m)
        if e.allows(parameters.vehicle_class) and not e.getID().startswith(':')),key=lambda p:(p[1],p[0].getID()))
    if not candidates:raise ValueError('坐标附近没有允许该车型通行的道路，请检查坐标系和吸附距离')
    if len(candidates)>1 and abs(candidates[0][1]-candidates[1][1])<1e-5 and candidates[0][0].getID()!=candidates[1][0].getID():
        raise ValueError('坐标匹配有多个等距方向，请提供更精确的坐标或改用明确 Edge ID')
    return candidates[0][0]

def inspect_input(data,name,role):
    from backend.skill_runtime.traffic_models import ROLES
    from backend.uploads.parsing import MAX_UPLOAD_BYTES
    if role == 'stops':
        root = _xml_root(data,'公交站点')
        if (root.tag!='additional' or not root.findall('busStop')
                or any(e.tag not in {'additional','busStop','access','param'} for e in root.iter())):
            raise ValueError('请提供只含公交站点的 additional 文件')
        return {'format':'xml','records':len(root)}
    if role not in ROLES or not data or len(data)>MAX_UPLOAD_BYTES:raise ValueError('无效输入角色、空文件或文件过大')
    if data.lstrip(b'\xef\xbb\xbf \r\n\t').startswith(b'<'):
        root=_xml_root(data,'车流输入')
        if any(e.tag=='include' or '}' in e.tag or any(k in e.attrib for k in ('file','files','href')) for e in root.iter()):
            raise ValueError('不允许外部 XML 引用')
        return {'format':'xml','records':len(root)}
    if role=='zones' and (data.startswith(b'PK') or Path(name).suffix.lower() in {'.json','.geojson'}):
        from backend.uploads.parsing import parse_upload
        parsed=parse_upload(data,Path(name).suffix.lower())
        return {'format':parsed['kind'],'records':parsed['feature_count'], 'bbox':parsed['bbox'], 'crs':parsed['crs']}
    text=data.decode('utf-8-sig');reader=csv.DictReader(io.StringIO(text),delimiter=';' if text.splitlines()[0].count(';')>text.splitlines()[0].count(',') else ',')
    fields=reader.fieldnames
    if not fields or len(set(fields))!=len(fields):raise ValueError('CSV 缺少或重复表头')
    count=0
    try:
        for row in reader:
            if None in row or any(v is None for v in row.values()):raise ValueError('CSV 列数不符')
            count+=1
    except csv.Error as exc:
        raise ValueError('CSV 数据行格式有误。') from exc
    if not count:raise ValueError('文件没有数据记录')
    return {'format':'csv','records':count,'columns':fields}

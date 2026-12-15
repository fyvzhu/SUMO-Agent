"""Preserve current OSM names and aliases in generated networks."""
import xml.etree.ElementTree as ET
from .network_query import NetworkCatalog


def preserve_osm_names(path, osm_path):
    catalog = NetworkCatalog(path, osm_path)
    for edge_id, edge in catalog.edges.items():
        evidence = catalog.road_details([edge_id])['matches'][0]['name_sources']
        tags = {}
        for row in evidence:
            if row['source'] == 'osm':
                tags.setdefault(row['key'], set()).add(row['name'])
        for key, names in tags.items():
            if key == 'name':
                if not edge.get('name'):
                    edge.set('name', sorted(names)[0])
                continue
            previous = next((p for p in edge.findall('param') if p.get('key') == key),None)
            if previous is None:
                ET.SubElement(edge,'param',key=key,value=';'.join(sorted(names)))
    ET.ElementTree(catalog.root).write(path,encoding='utf-8',xml_declaration=True)

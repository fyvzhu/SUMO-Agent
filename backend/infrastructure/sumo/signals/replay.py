"""Build local SUMO configurations using only files owned by this output."""
from xml.etree import ElementTree as ET


def write_xml(root, path):
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)


def config(path, network, demand, extras, begin, end, seed, gui=None):
    root = ET.Element('configuration')
    inputs = ET.SubElement(root, 'input')
    ET.SubElement(inputs, 'net-file', value=network.name)
    ET.SubElement(inputs, 'route-files', value=demand.name)
    if extras:
        ET.SubElement(inputs, 'additional-files', value=','.join(p.name for p in extras))
    time = ET.SubElement(root, 'time')
    ET.SubElement(time, 'begin', value=str(begin))
    ET.SubElement(time, 'end', value=str(end))
    ET.SubElement(ET.SubElement(root, 'random_number'), 'seed', value=str(seed))
    if gui:
        ET.SubElement(ET.SubElement(root, 'gui_only'), 'gui-settings-file', value=gui.name)
    write_xml(root, path)

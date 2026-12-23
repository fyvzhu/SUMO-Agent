"""Generate fixed bidirectional grids through installed SUMO netgenerate."""
from __future__ import annotations

import asyncio
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from backend.skill_runtime.models import SimplifiedNetworkParameters, SkillResult
from backend.skill_runtime.output import OutputRun
from backend.infrastructure.logging import logger
from .environment import find_binary
from .process_runner import run_process


async def generate_simplified_network(parameters: SimplifiedNetworkParameters, output_dir: Path,
        netgenerate_binary='netgenerate', sumo_home='', skill_version='1.0.0', progress=None,
        manifest_name='manifest.json', allow_existing_output=False):
    parameters.validate_complete()
    binary = find_binary(netgenerate_binary, sumo_home)
    run = OutputRun(output_dir, manifest_name, allow_existing_output)
    run.content['parameters'] = parameters.model_dump(mode='json')
    run.save()
    try:
        await run.notify('正在生成双向网格路网', progress)
        logger.info('[简化路网] 调用 netgenerate 生成 {}×{} 双向网格，间距 {} 米，每方向 {} 车道。',
                    parameters.nx, parameters.ny, parameters.road_length_m, parameters.lanes)
        path = run.reserve('.net.xml', 'simplified_network')
        command = [str(binary), '--grid', '--grid.x-number', str(parameters.nx), '--grid.y-number', str(parameters.ny),
            '--grid.x-length', str(parameters.road_length_m), '--grid.y-length', str(parameters.road_length_m),
            '--grid.attach-length',str(parameters.road_length_m),
            '--default.lanenumber', str(parameters.lanes), '--default.speed', '13.89', '--default-junction-type', 'traffic_light',
            '--no-turnarounds', '--output-file', str(path)]
        with tempfile.TemporaryDirectory(prefix='sumo-netgenerate-') as temporary:
            log_path = Path(temporary) / 'netgenerate.log'
            try:
                run.content['conversion_log'] = await run_process(command, log_path)
            finally:
                if log_path.is_file():
                    run.content['conversion_log'] = log_path.read_text(encoding='utf-8')
                    run.save()
        ET.parse(path).write(path, encoding='utf-8', xml_declaration=True)
        await run.notify('正在检查 SUMO 加载、连通性和严格路径探测', progress)
        from .network_processing import condition_network
        # The user's nx*m contract must retain every generated grid road.
        processing = await condition_network(path, ['passenger'], sumo_home, progress=progress, extract_core=False)
        report = processing['validation']
        grid = ET.parse(path).getroot()
        roads = [edge for edge in grid.findall('edge') if edge.get('function') != 'internal']
        nx, ny = parameters.nx, parameters.ny
        expected = 4 * nx * ny + 2 * (nx + ny)
        links = {(edge.get('from'), edge.get('to')) for edge in roads}
        if (len(links) != expected or len(roads) != expected or any(
                (edge.get('to'),edge.get('from')) not in links
                or len(edge.findall('lane')) != parameters.lanes for edge in roads)):
            raise ValueError('网格规模、边界延伸、双向连接或车道数与确认参数不一致')
        run.content['processing'] = processing
        version = await run_process([str(binary), '--version'])
        metadata = {**run.content, 'skill': 'simplified-network-generation-skill', 'skill_version': skill_version,
            'status': 'SUCCESS', 'validated': True, 'validation': report, 'quality_status': report['status'], 'validation_status': report['status'],
            **report['statistics'], 'timezone': 'Asia/Shanghai', 'finished_at': datetime.now(timezone.utc).isoformat(),
            'artifacts': {'network': path.name}, 'netgenerate_binary': str(binary), 'netgenerate_command': command,
            'sumo_version': version.strip().splitlines()[0],
            'defaults': {'bidirectional': True, 'speed_m_s': 13.89, 'junction_type': 'traffic_light'}}
        run.finish(metadata)
        path = run.directory / path.name
        return SkillResult({'network': path, 'metadata': run.manifest_path, 'log': run.manifest_path}, metadata)
    except (Exception, asyncio.CancelledError) as exc:
        run.fail(exc)
        raise

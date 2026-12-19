"""Opt-in replay of the reported session, with outputs in a temporary directory."""
import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.infrastructure.sumo.traffic_catalog import load_catalog
from backend.infrastructure.sumo.traffic_edit import preview_edit, edit_demand
from backend.infrastructure.sumo.environment import find_binary
from backend.infrastructure.sumo.process_runner import run_process


async def main():
    folder = ROOT/'outputs/U0001__acdaa52ab049/session_008_20261217_112730_385287/output_20261217_113319_293298'
    net = folder/'real_network_20261217_113319_293298.net.xml'
    src = folder/'edited_traffic_20261219_140923_993265.rou.xml'
    runtime = SimpleNamespace(sumo_home=None)
    catalog = await load_catalog(net, src, runtime)
    original = {v.id:v for v in catalog.vehicles}
    assert len(original) == 347
    with TemporaryDirectory() as tmp:
        for pct, expected in [(50,21),(100,29)]:
            opts = dict(operation='reroute', road='680312860', percentage=pct)
            plan = preview_edit(catalog, opts)
            dest = Path(tmp)/f'{pct}.rou.xml'
            result = await edit_demand(catalog, dict(opts,route_plan_sha256=plan['route_plan_sha256']), dest, runtime)
            assert result['route_view'] == plan['route_view']
            assert (plan['matched_count'],plan['feasible_count'],plan['blocked_count']) == (42,29,13)
            after = await load_catalog(net, dest, runtime)
            changed = 0
            assert {v.id for v in after.vehicles} == original.keys()
            for v in after.vehicles:
                old = original[v.id]
                assert (v.origin,v.destination,v.depart,v.type_id) == (old.origin,old.destination,old.depart,old.type_id)
                if v.edges != old.edges:
                    changed += 1
                    assert opts['road'] in old.edges and opts['road'] not in v.edges
            assert changed == expected
            await run_process([str(find_binary('sumo')), '-n', str(net), '-r', str(dest),
                               '--end','3600','--no-step-log','true'])
            print(result['text'],len(result['route_view']['groups']))
    catalog.check_sources()


if __name__ == '__main__':
    asyncio.run(main())

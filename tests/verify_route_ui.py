"""Opt-in Edge and NetEdit replay with in-memory session responses."""
from verify_reroute_real import asyncio, ROOT, SimpleNamespace, load_catalog, preview_edit, edit_demand, TemporaryDirectory, Path
from urllib.parse import urlparse, parse_qs
from playwright.async_api import async_playwright
from backend.api.router.netedit import scene, viewport, route_selections, NativeView
from backend.infrastructure.sumo.network_visualization import build_view
from backend.skill_runtime.visualization_models import VisualizationParameters


async def main():
    folder = ROOT/'outputs/U0001__acdaa52ab049/session_008_20261217_112730_385287/output_20261217_113319_293298'
    net = folder/'real_network_20261217_113319_293298.net.xml'
    src = folder/'edited_traffic_20261219_140923_993265.rou.xml'
    catalog = await load_catalog(net, src, SimpleNamespace(sumo_home=None))
    data = build_view(VisualizationParameters(source_file=str(net)))
    data['route_view'] = preview_edit(catalog, dict(operation='reroute', road='680312860', percentage=50))['route_view']
    digest = data['source_sha256']
    first = catalog.vehicles[0]
    variants = {}
    with TemporaryDirectory() as temp:
        for direction in ('increase','decrease'):
            opts = dict(operation='adjust_od',direction=direction,count=1,vehicle_class=first.vclass,
                        origin=first.origin,destination=first.destination,begin=0,end=3600)
            planned=preview_edit(catalog,opts)
            report=await edit_demand(catalog,{**opts,'route_plan_sha256':planned['route_plan_sha256']},
                                     Path(temp)/(direction+'.rou.xml'),SimpleNamespace(sumo_home=None))
            assert report['route_view']==planned['route_view']
            variants[direction]=report['route_view']
    params = dict(network_type='traffic',method='edit',operation='reroute',parent_network_id='net',
                  route_plan_sha256='verified',source_sha256=digest)
    replies = {
        '/api/sessions':dict(sessions=[dict(session_id='s',title='路测')]),
        '/api/chat/history':dict(messages=[
            dict(role='assistant',text='确认',visualization=dict(operation='traffic_routes',stage='planned',
                title='查看绕行计划',network_id='net',task_id='test',plan_fingerprint='f'*64)),
            dict(role='assistant',text='提交',object=dict(type='job',id='job')),
            dict(role='assistant',text='修改完成',interaction=dict(kind='job_result',job_id='job'))]),
        '/api/jobs':dict(jobs=[dict(id='job',job_id='job',status='SUCCESS',parameters=params,network_id='out')]),
        '/api/traffic':dict(traffic=[dict(id='out',filename='after.rou.xml',parameters=params,status='SUCCESS',metadata={})]),
        '/api/networks/net/visualization':data,
    }
    for i,direction in enumerate(variants):
        replies['/api/chat/history']['messages'].append(dict(role='assistant',text='提交',object=dict(type='job',id=direction)))
        replies['/api/chat/history']['messages'].append(dict(role='assistant',text='修改完成',
            interaction=dict(kind='job_result',job_id=direction)))
        replies['/api/jobs']['jobs'].append(dict(id=direction,job_id=direction,status='SUCCESS',
            parameters={**params,'operation':'adjust_od'},network_id=direction))
    dist = ROOT/'frontend/dist'
    opened, errors = {}, []

    async def respond(route):
        url = urlparse(route.request.url)
        if not url.path.startswith('/api/'):
            f = dist/(url.path.lstrip('/') or 'index.html')
            return await route.fulfill(path=f) if f.is_file() else await route.abort()
        if url.path == '/api/networks/net/visualization':
            key = route.request.post_data_json.get('demand_id')
            if key in variants:
                data['route_view'] = variants[key]
        if url.path == '/api/netedit/open/net':
            i = int(parse_qs(url.query)['route_index'][0])
            paths = route_selections(data,i)
            parts = [scene(data,p,set(),set()) for p in paths]
            box = viewport([p for _,pts in parts for p in pts], data['bounds'])
            key = str(len(opened))
            opened[key] = []
            for selected, _ in parts:
                opened[key].append(NativeView(net,digest,selected,box))
            return await route.fulfill(json=dict(token=key,targets=sorted(set.union(*paths))))
        if url.path == '/api/netedit/frame':
            body = route.request.post_data_json
            items = opened[body['token']]
            if body.get('close'):
                for item in items:
                    item.close()
                items.clear()
                return await route.fulfill(json=dict(closed=True))
            frames=[item.frame(None) for item in items]
            return await route.fulfill(json=dict(frames=frames if all(frames) else []))
        return await route.fulfill(json=replies.get(url.path,{}))

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel='msedge',headless=True)
        try:
            page = await browser.new_page(viewport=dict(width=1550,height=880))
            page.set_default_timeout(18000)
            page.on('pageerror',lambda e:errors.append(str(e)))
            await page.route('**/*',respond)
            await page.goto('http://localhost/')
            await page.get_by_text('查看绕行计划',exact=True).click()
            await page.locator('.native-pair img').nth(1).wait_for()
            assert await page.locator('.native-pair img').count()==2
            assert await page.get_by_text('查看实际绕行对比',exact=True).count() >= 1
            await page.get_by_text('受限 13 辆',exact=True).click()
            await page.locator('.native-pair img').first.wait_for()
            assert await page.locator('.native-pair img').count()==1
            assert '无该车型可通行' in await page.locator('.route-inspector').inner_text()
            await page.locator('.route-inspector li button').first.click()
            await page.locator('canvas').wait_for()
            await page.get_by_text('绕行 21 辆',exact=True).click()
            await page.locator('.route-inspector select').select_option(index=1)
            await page.wait_for_timeout(250)
            assert await page.locator('.route-inspector section').count()==2
            for i,label in enumerate(('新增车辆路线','减少车辆的原路线')):
                await page.locator('.network-viewer-close').click()
                await page.get_by_text('查看实际 OD 路线',exact=True).nth(i).click()
                await page.locator('.native-pair img').first.wait_for()
                assert await page.locator('.native-pair img').count()==1
                assert label in await page.locator('.native-pair figcaption').inner_text()
                assert label in await page.locator('.route-inspector').inner_text()
            print('Actual OD increase and decrease on the real network passed')
            assert not errors,errors
            print('Native pair, retained route, overlay, edge focus, group switch and completion button passed')
        finally:
            await browser.close()
            for items in opened.values():
                for item in items:
                    item.close()
            print(errors)

if __name__=='__main__':
    asyncio.run(main())

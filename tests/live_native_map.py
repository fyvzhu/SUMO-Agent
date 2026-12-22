"""Run against the user's already running local services, with an isolated test identity."""
import asyncio
import sys
import xml.etree.ElementTree as ET
from playwright.async_api import expect
from dialogue_view import confirmed_preview
from live_natural_workspace import main, HERE, REPORT


async def preview_scenario(page, say, complete):
    msg=await say('请生成4×4的简化路网，相邻路口距离400米，每方向3车道，默认目录')
    assert confirmed_preview(REPORT['turns'][-1]['answer'])
    src=await complete()
    original=src.read_bytes()
    msg=await say('我想修改路网，请让我上传一个本地路网文件')
    async with page.expect_response(lambda r:r.url.endswith('/api/uploads'),timeout=30000) as upload:
        await page.locator('.add-file:enabled').click(timeout=1500,trial=True)
        await page.locator('input[type="file"]').last.set_input_files(str(src))
    assert (await upload.value).status==200
    msg=await say('请将这张路网的 left2A2 道路车道数改为4条，默认目录')
    assert confirmed_preview(REPORT['turns'][-1]['answer'])
    explicit = '--same-directory' in sys.argv
    if explicit:
        summary = await say(f'请输出到{src.parent}，并确认提交任务')
        assert REPORT['turns'][-1]['answer']['messages'][-1]['interaction']['directory'] == str(src.parent)
        assert 'left2A2' in summary and '4' in summary,summary
        assert not any(m.get('object') and m['object']['type']=='job' for m in REPORT['turns'][-1]['answer']['messages'])
    edited=await complete()
    if explicit:
        assert edited.parent == src.parent
        assert set(edited.parent.glob('*.net.xml')) == {src, edited}
    else:
        assert edited.parent.parent==src.parent.parent and edited.parent!=src.parent
        assert list(edited.parent.iterdir())==[edited]
    assert src.read_bytes()==original
    assert len(list(src.parent.parent.glob('**/*.net.xml')))==2
    await page.get_by_role('button',name='查看实际修改前后对比').last.click()
    images=page.locator('.native-pair img')
    await expect(images).to_have_count(2,timeout=95000)
    await page.wait_for_timeout(1300)
    await page.screenshot(path=str(HERE/'map.png'))
    first=await images.evaluate_all('(ns)=>ns.map(n=>n.src)')
    await page.locator('.native-view').get_by_role('button',name='放大').click()
    await page.wait_for_timeout(2200)
    zoomed=await images.evaluate_all('(ns)=>ns.map(n=>n.src)')
    print('zoom changes',[a!=b for a,b in zip(first,zoomed)],flush=True)
    await page.screenshot(path=str(HERE/'zoom.png'))
    assert all(a!=b for a,b in zip(first,zoomed))
    box=await images.first.bounding_box()
    await page.mouse.move(box['x']+320,box['y']+160)
    await page.mouse.down()
    await page.mouse.move(box['x']+200,box['y']+180)
    await page.mouse.up()
    await page.wait_for_timeout(1900)
    moved=await images.evaluate_all('(ns)=>ns.map(n=>n.src)')
    print('pan changes',[a!=b for a,b in zip(moved,zoomed)],flush=True)
    assert all(a!=b for a,b in zip(moved,zoomed))
    await page.get_by_role('button',name='路口细节').click()
    await expect(images).to_have_count(2,timeout=95000)
    await page.wait_for_timeout(1200)
    await page.screenshot(path=str(HERE/'detail.png'))
    await page.get_by_role('button',name='关闭路网预览').click()
    await page.wait_for_timeout(1500)
    card=page.locator('.sidebar-card').filter(has_text=edited.name)
    await card.get_by_role('button',name='添加路网').click()
    await page.wait_for_timeout(1300)
    msg=await say('将刚才发送的路网中 Edge ID 为 A1A2 的道路限速改为30公里每小时，默认目录')
    assert confirmed_preview(REPORT['turns'][-1]['answer'])
    other=await complete()
    assert other.parent.parent==src.parent.parent and other.parent not in (src.parent,edited.parent)
    assert list(other.parent.iterdir())==[other]
    def links(path):
        return {tuple(c.get(k) for k in ('from','to','fromLane','toLane')):(c.get('dir'),c.get('state'))
                for c in ET.parse(path).getroot().findall('connection') if not c.get('from').startswith(':')}
    before,after,speed=map(links,(src,edited,other))
    assert len(before)==320 and len(after)==321 and before.items()<=after.items()
    assert after==speed
    REPORT['links']=[len(before),len(after),len(speed)]


if __name__=='__main__':
    asyncio.run(main(preview_scenario))

"""The chart, chat data and both reports use the same statistics."""
import csv
import json
from PIL import Image, ImageDraw, ImageFont
from .controllers import REGISTRY
from .metrics import METRICS


def font(size):
    for name in ['msyh.ttc','NotoSansCJK-Regular.ttc','simhei.ttf','DejaVuSans.ttf']:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def fmt(v):
    return '—' if v is None else f'{v:.2f}'


def chart(path, rows):
    image = Image.new('RGB',(1420,900),'#f1f5f9')
    draw = ImageDraw.Draw(image)
    palette = ['#245aa0','#03877f','#c26621','#7450ae']
    for n,(key,label) in enumerate(METRICS.items()):
        x, y = n%2*700+20, n//2*440+20
        draw.rounded_rectangle((x,y,x+680,y+420),18,fill='white')
        draw.text((x+26,y+18),label,font=font(26),fill='#172945')
        peak = max((r[key] or 0)+(r[key+'_std'] or 0) for r in rows) or 1
        for tick in range(5):
            at = y+350-tick*60
            draw.line((x+92,at,x+655,at),fill='#d7dfed',width=2)
            draw.text((x+82,at),f'{peak*tick/4:.2f}',font=font(17),anchor='rm',fill='#53667e')
        step = 558/len(rows)
        for i,r in enumerate(rows):
            cx = x+92+step*(i+.5)
            top = y+350-240*(r[key] or 0)/peak
            err = 240*(r[key+'_std'] or 0)/peak
            draw.rectangle((cx-step*.25,top,cx+step*.25,y+350),fill=palette[i%len(palette)])
            if err:
                draw.line((cx,top-err,cx,top+err),fill='#12253b',width=3)
                for pos in (top-err,top+err):
                    draw.line((cx-8,pos,cx+8,pos),fill='#12253b',width=3)
            draw.text((cx,top-err-6),fmt(r[key]),font=font(19),anchor='mb',fill='#172945')
            draw.text((cx,y+363),REGISTRY[r['strategy']].label,font=font(min(19,int(step/7))),
                      anchor='mt',fill='#172945')
    image.save(path)
    return image


def report(files, info, rows):
    summary = info['summary']
    for key, data in [('by_seed',rows),('summary',summary)]:
        with files[key].open('w',encoding='utf-8-sig',newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
    picture = chart(files['chart'],summary)
    base = REGISTRY[info['baseline']].label
    key = info['primary']
    detail = []
    for r in summary:
        label = REGISTRY[r['strategy']].label
        detail.append(label+'  '+ '   '.join(f'{m.upper()} {fmt(r[m])} ± {fmt(r[m+"_std"])}' for m in METRICS))
    caution = []
    quantities = []
    if 'max_pressure' in info['strategies'] and info['switchable'] < info['lights']:
        caution.append('Max-Pressure 只在有多个候选绿相位的控制器上切换，其余沿用固定配时。')
        quantities.append(f"可切换控制器 {info['switchable']}/{info['lights']} 个。")
    if min(r['completion'] for r in rows) < 80:
        caution.append('部分策略的全网车辆完成率偏低，已到达样本可能偏向短行程。建议延长观测时间。')
    if key in ('att', 'awt') and all(r[key] is not None for r in summary):
        fastest = min(r[key] for r in summary)
        highest = max(r['completion'] for r in summary)
        for r in summary:
            if r[key] == fastest and r['completion'] < highest:
                label = REGISTRY[r['strategy']].label
                caution.append(f"{label} 的已到达车辆{METRICS[key]}最低，但完成率落后，不能据此判定整体更优。")
    if len(info['seeds'])==1:
        caution.append('仅运行一个种子，无法估计跨种子波动。')
    for field, title in [('teleports', '传送'), ('collisions', '碰撞车辆')]:
        counts = {r['strategy']: sum(row[field] for row in rows if row['strategy'] == r['strategy'])
                  for r in summary}
        affected = [REGISTRY[k].label for k, count in counts.items() if count]
        if affected:
            caution.append('、'.join(affected) + f' 存在{title}记录，请核查逐次统计。')
            quantities.append(f'{title}累计 ' + '、'.join(
                f'{REGISTRY[k].label} {count}' for k, count in counts.items() if count) + '。')
    if len({r['planned'] for r in rows})>1:
        caution.append('各次计划车辆数有差异，请核查随机需求。')
    valid = [r for r in summary if r[key] is not None]
    best = (max if key=='completion' else min)(valid,key=lambda r:r[key]) if valid else None
    finding = '无完整可比结果。'
    if best and len(valid)==len(summary):
        names = '、'.join(REGISTRY[r['strategy']].label for r in valid if r[key]==best[key])
        finding = f'{METRICS[key]}的{"最高" if key=="completion" else "最低"}观测均值为 {fmt(best[key])}，对应 {names}。'
    recommendation = ' '.join(caution) or '建议结合完成率与标准差评估配时，在其他需求强度下复核。'
    info.update(finding=finding, limitations=recommendation, recommendation=' '.join([recommendation, *quantities]))
    recommendation = info['recommendation']
    delta = '，'.join(REGISTRY[r['strategy']].label+' '+fmt(r[key+'_delta']) for r in summary)
    sections = [
        ('实验目的','比较不同信号控制策略对交通拥堵的影响。主指标为'+METRICS[key]+'。'),
        ('路网与车流概况',f"信号控制器 {info['lights']} 个。各次计划车辆 {min(r['planned'] for r in rows)} 至 {max(r['planned'] for r in rows)} 辆。"),
        ('控制策略','、'.join(REGISTRY[r['strategy']].label for r in summary)+'。基准为 '+base+'。'),
        ('实验设计与执行',f"{info['begin']} 至 {info['end']} 秒，步长 1 秒，使用相同输入逐策略仿真。种子 {info['seeds']}，回放种子 {info['seeds'][0]}。"),
        ('核心指标','ATT 和 AWT 为已到达车辆的平均行程与等待秒数。AQL 为逐秒每条受控进口车道的平均停车数。完成率为到达数除以计划数（%）。均值 ± 样本标准差，缺失用 — 表示。\n\n'+'\n\n'.join(detail)),
        ('策略对比图',f"![均值与标准差]({files['chart'].name})"),
        ('结果分析',finding+f' 相对 {base} 的主指标变化（'+('百分点' if key=='completion' else '%')+'）为 '+delta+'。'),
        ('结论与建议',recommendation)]
    title = '信号控制策略与交通拥堵分析'
    files['report_md'].write_text('# '+title+'\n\n'+'\n\n'.join(f'## {i} {h}\n\n{v}' for i,(h,v) in enumerate(sections,1)),encoding='utf8')
    files['experiment'].write_text(json.dumps(dict(**info, runs=rows),ensure_ascii=False,indent=2),encoding='utf8')
    pages = []
    def new_page():
        page = Image.new('RGB',(1240,1754),'white')
        pages.append(page)
        draw = ImageDraw.Draw(page)
        draw.text((75,65),title,font=font(42),fill='#173654')
        return draw, 162
    draw, y = new_page()
    body = font(25)
    for i,(heading,value) in enumerate(sections,1):
        if i==6 or y>1520:
            draw,y = new_page()
        draw.text((75,y),f'{i}   {heading}',font=font(32),fill='#047570')
        y += 62
        if i==6:
            pages[-1].paste(picture.resize((1090,690)),(75,y))
            y += 734
            continue
        for line in value.splitlines():
            while line:
                if y>1630:
                    draw,y = new_page()
                cut = min(len(line),90)
                while body.getlength(line[:cut])>1090:
                    cut-=1
                draw.text((75,y),line[:cut],font=body,fill='#243953')
                y+=43
                line=line[cut:]
        y+=28
    pages[0].save(files['report_pdf'],format='PDF',save_all=True,append_images=pages[1:],resolution=150)

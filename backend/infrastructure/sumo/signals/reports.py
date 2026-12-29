"""The chart, chat data and both reports use the same statistics."""
from dataclasses import dataclass
from functools import lru_cache
import re
import csv
import json
from PIL import Image, ImageDraw, ImageFont
from .metrics import METRICS, EXTRA


@lru_cache(maxsize=32)
def font(size):
    for name in ['msyh.ttc','NotoSansCJK-Regular.ttc','simhei.ttf','DejaVuSans.ttf']:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def fmt(v, metric=None):
    if v is None:
        return '—'
    return f'{v:.4f}' if metric == 'completion' else f'{v:.2f}'


def chart(path, rows, labels, best):
    image = Image.new('RGB',(1420,900),'#f1f5f9')
    draw = ImageDraw.Draw(image)
    for n,(key,label) in enumerate(METRICS.items()):
        x, y = n%2*700+20, n//2*440+20
        draw.rounded_rectangle((x,y,x+680,y+420),18,fill='white')
        draw.text((x+26,y+18),label,font=font(26),fill='#172945')
        direction = '越高越好 ↑' if key == 'completion' else '越低越好 ↓'
        draw.text((x+652,y+25),direction,font=font(20),anchor='rt',fill='#53667e')
        peak = max(r[key] or 0 for r in rows) or 1
        for tick in range(5):
            at = y+350-tick*60
            draw.line((x+92,at,x+655,at),fill='#d7dfed',width=2)
            draw.text((x+82,at),fmt(peak*tick/4,key),font=font(17),anchor='rm',fill='#53667e')
        step = 558/len(rows)
        for i,r in enumerate(rows):
            cx = x+92+step*(i+.5)
            top = y+350-240*(r[key] or 0)/peak
            color = '#007568' if r['strategy'] in best[key] else '#446b9b'
            if r[key] is not None:
                draw.rectangle((cx-step*.25,top,cx+step*.25,y+350),fill=color)
            draw.text((cx,top-6),fmt(r[key],key),font=font(19),anchor='mb',fill=color)
            name = labels[r['strategy']]
            face = font(max(11, min(19, int(step / max(7, len(name))))))
            while len(name) > 1 and face.getlength(name) > step - 4:
                name = name[:-2] + '…'
            draw.text((cx,y+363),name,font=face,anchor='mt',fill='#172945')
    image.save(path)
    return image


@dataclass
class Section:
    title: str
    points: tuple | list = ()
    table: list | None = None
    image: str | None = None


def sections(info, analysis, graph):
    labels, summary = info['labels'], info['summary']
    base, primary = info['baseline'], info['primary']
    scene = info['scene']
    yield Section('实验概况', [
        f"路网包含 {scene['roads']} 条道路边、{scene['junctions']} 个节点（均不含内部元素）和 {scene['lights']} 个信号控制器。"
        f"输入含 vehicle {scene['vehicle']} 条、trip {scene['trip']} 条、flow {scene['flow']} 条，按定义条数统计。",
        f"各策略使用相同路网和车流，仿真区间为 {info['begin']} 至 {info['end']} 秒，"
        f"每种策略运行一次，评测与回放种子均为 {info['replay_seed']}。主指标为{METRICS[primary]}，基准为{labels[base]}。"
    ])
    findings = [analysis.get('summary',info['ranking'])]
    if analysis['status']=='partial':
        findings.append('部分分析未通过核验，仅展示已核验的内容。')
    elif analysis['status']=='unavailable':
        findings = [analysis['chat']]
    yield Section('核心发现', findings)
    table = [['排名','策略','ATT（秒）','AWT（秒）','AQL（辆/交叉口）','完成率（辆/秒）']]
    for row in summary:
        table.append([str(row['rank'] or '—'), labels[row['strategy']], *(fmt(row[k],k) for k in METRICS)])
    yield Section('策略排名与核心指标', [
        '排名按主指标原始值计算。ATT、AWT 和 AQL 越低越好，完成率越高越好。缺测或无法排名时用 — 表示。'
    ], table=table)
    yield Section('指标对比图', ['绿色表示该指标本次最优值，包括并列结果。'], image=graph)
    if analysis.get('comparison'):
        yield Section('策略对比', analysis['comparison'])
    if analysis.get('tradeoffs'):
        yield Section('指标权衡与可能原因', analysis['tradeoffs'])
    t = info['timing']
    times = [f"远程调用总耗时 {t['total_seconds']:.3f} 秒。上传提交 {t['submit_seconds']:.3f} 秒，"
             f"等待评测（含仿真、排队和轮询）{t['wait_seconds']:.3f} 秒，下载 {t['download_seconds']:.3f} 秒。"]
    if t['algorithm_seconds']:
        times.append('服务端耗时（各策略可并行）为 ' + '、'.join(
            f'{labels[k]} {v:.3f} 秒' for k,v in t['algorithm_seconds'].items()) + '。')
    yield Section('远程评测耗时', times + analysis.get('efficiency', []))
    yield Section('实验局限', [
        '本次结果只适用于给定场景和随机种子，单次仿真无法判断多次运行的稳定性。',
        'ATT 和 AWT 仅统计到达车辆。到达车辆较少时，较短的行程或等待时间可能与样本差异有关。',
        f"各控制器首套方案共含 {scene['green_states']} 个非黄放行状态，"
        f"{scene['multi_green']} 个控制器有多个放行状态。此项不代表实际受控范围。"
    ] + analysis.get('limitations', []))
    if analysis.get('recommendation'):
        yield Section('策略选择与后续建议', analysis['recommendation'])
    yield Section('指标明细', [
        '变化列与基准对比。完成率用绝对差（辆/秒），其余指标用百分比，基准为零时不计算相对变化。'
    ])
    for row in summary:
        key = row['strategy']
        detail = [['指标','观测值','相对基准变化']]
        for m,label in {**METRICS, **EXTRA}.items():
            if m not in row:
                continue
            delta = row[m+'_delta']
            change = '—'
            if key != base and delta is not None:
                change = fmt(delta,m) + (' 辆/秒' if m == 'completion' else '%')
            detail.append([label, fmt(row[m],m), change])
        kind = '强化学习' if info['kinds'][key] == 'rl' else '规则'
        yield Section(f"{labels[key]}（{kind}{' · 基准' if key == base else ''}）",
                      [f"到达车辆 {row['completed_vehicles']} 辆。"], table=detail)


def markdown(title, blocks):
    lines = ['# '+title]
    for i, block in enumerate(blocks,1):
        lines.append(f'## {i}. {block.title}')
        lines.extend(('- ' if len(block.points)>1 else '')+p for p in block.points)
        if block.table:
            table = ['| '+' | '.join(row)+' |' for row in block.table]
            table.insert(1,'| :--- |'+' ---: |'*(len(block.table[0])-1))
            lines.append('\n'.join(table))
        if block.image:
            lines.append(f'![各策略单次仿真指标对比]({block.image})')
    return '\n\n'.join(lines)+'\n'


def report(files, info, rows, analysis):
    for key, data in [('by_seed',rows),('summary',info['summary'])]:
        with files[key].open('w',encoding='utf-8-sig',newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
    picture = chart(files['chart'],info['summary'],info['labels'],info['best_by_metric'])
    title = '信号控制策略与交通拥堵' + ('分析报告' if analysis['status']!='unavailable' else '数据报告')
    blocks = list(sections(info,analysis,files['chart'].name))
    files['report_md'].write_text(markdown(title,blocks),encoding='utf8')
    files['experiment'].write_text(json.dumps({**info,'analysis':analysis,'runs':rows},
                                              ensure_ascii=False,indent=2),encoding='utf8')
    pages = pdf_pages(title,blocks,picture)
    pages[0].save(files['report_pdf'],format='PDF',save_all=True,append_images=pages[1:],resolution=150)


def wrap(text, face, width):
    """Keep decimals, abbreviations and closing punctuation together when possible."""
    lines, line = [], ''
    for token in re.findall(r'[a-zA-Z0-9_.+%/-]+|.',text):
        if line and face.getlength(line+token) > width:
            if token in '。，、）！？：' and len(line)>1:
                lines.append(line[:-1])
                line = line[-1]
            else:
                lines.append(line.rstrip())
                line = ''
        for char in token:
            if face.getlength(line+char)>width:
                lines.append(line)
                line = ''
            line = (line+char).lstrip()
    return [*lines,line]


def pdf_pages(title, blocks, picture):
    pages = []
    ink, accent = '#173654', '#006c69'
    body, cell = font(25), font(22)

    def new_page():
        page = Image.new('RGB',(1240,1754),'white')
        pages.append(page)
        draw = ImageDraw.Draw(page)
        draw.rectangle((0,0,1240,14),fill=accent)
        draw.text((75,54),title,font=font(40),fill=ink)
        draw.line((75,1655,1165,1655),fill='#cfdae3',width=2)
        draw.text((75,1672),'SUMO Agent   /   信号控制实验',font=font(20),fill=ink)
        draw.text((1165,1672),f'{len(pages):02}',anchor='rt',font=font(22),fill=accent)
        return draw,140

    def table_row(row,widths,header=False):
        columns = [wrap(text,cell,w-22) for text,w in zip(row,widths)]
        height = max(map(len,columns))*33+20
        return columns, height, header

    def paint(row, widths, odd=False):
        nonlocal y
        columns, height, header = row
        fill = ink if header else ('#f0f5f8' if odd else '#fafcfd')
        draw.rectangle((75,y,1165,y+height),fill=fill)
        left = 75
        for j, (lines,width) in enumerate(zip(columns,widths)):
            for n,line in enumerate(lines):
                draw.text((left+11 if j==0 else left+width-11,y+14+n*33),line,
                          font=cell,fill='white' if header else ink,anchor='lt' if j==0 else 'rt')
            left += width
        y += height

    draw,y = new_page()
    for i,block in enumerate(blocks,1):
        heading = wrap(f'{i:02}   {block.title}',font(31),1080)
        points = [wrap(p,body,1045) for p in block.points]
        height = len(heading)*48+14
        if block.table:
            widths = [100,220,150,150,245,225] if len(block.table[0]) == 6 else [450,295,345]
            cells = [table_row(row,widths,n==0) for n,row in enumerate(block.table)]
            height += sum(r[1] for r in cells)
        height += sum(41*len(lines)+14 for lines in points)
        if block.image:
            space = 1632 - y - height
            chart_height = min(space,691) if space >= 510 else 691
            height += chart_height
        if y+height > 1632 and y>140:
            draw,y = new_page()
        for line in heading:
            draw.text((75,y),line,font=font(31),fill=accent,anchor='lt')
            y += 48
        y += 14
        for lines in points:
            if y+len(lines)*41 > 1632:
                draw,y = new_page()
            bullet = len(points)>1
            if bullet:
                draw.ellipse((80,y+9,91,y+20),fill=accent)
            for line in lines:
                draw.text((110 if bullet else 75,y),line,font=body,fill=ink,anchor='lt')
                y += 41
            y += 14
        if block.table:
            paint(cells[0],widths)
            for j,row in enumerate(cells[1:]):
                if y+row[1] > 1632:
                    draw,y = new_page()
                    paint(cells[0],widths)
                paint(row,widths,j%2==0)
        if block.image:
            width = round(chart_height*picture.width/picture.height)
            scaled = picture.resize((width,chart_height), Image.Resampling.LANCZOS)
            pages[-1].paste(scaled,((1240-width)//2,y))
            y += chart_height
        y += 30
    return pages

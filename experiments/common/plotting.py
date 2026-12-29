"""Offline plots and publication tables derived only from scored CSV files."""

from math import ceil
from unicodedata import east_asian_width

from loguru import logger
import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.ticker import MaxNLocator, PercentFormatter

from .evaluation import groups, write
from .signals import rows


COLORS = ("#166080", "#BC571B", "#22846C", "#76559A", "#946C16", "#517594")
STYLE = {
    "font.sans-serif": ["Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "DejaVu Sans"],
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.axisbelow": True,
    "axes.edgecolor": "#647586",
    "axes.labelcolor": "#22364A",
    "text.color": "#172B3D",
    "svg.fonttype": "none",
    "savefig.dpi": 300,
    "savefig.bbox": "tight",
    "text.parse_math": False,
}
LABELS = {
    "function_calling": "直接工具调用",
    "full": "完整系统",
    "complete_input": "完整输入",
    "no_ask": "禁止补答",
    "forced": "强制澄清",
    "adaptive": "自主澄清",
    "all_skills": "全部预载",
    "target": "指定目标",
    "progressive": "渐进加载",
    "basic_feedback": "基础反馈",
    "no_verification": "关闭修复核验",
    "no_replan": "关闭重规划",
    "direct": "直接输入",
    "update": "中途变更",
    "continuous": "连续执行",
    "near": "同类切换",
    "far": "跨类切换",
    "multiple": "多次切换",
    "fixed_time": "固定配时",
    "max_pressure": "最大压力",
    "greedy": "贪婪",
    "unicorn": "Unicorn",
    "grid_network": "简化路网",
    "real_network": "真实路网",
    "network_query": "路网查询",
    "network_edit": "路网修改",
    "traffic_generation": "车流生成",
    "traffic_query": "车流查询",
    "traffic_edit": "车流修改",
    "signal_control": "信号控制",
    "interaction": "对话交互",
    "passed": "通过",
    "failed": "失败",
    "timeout": "超时",
    "review_required": "待复核",
    "infrastructure_error": "基础设施异常",
}
# Key, filename suffix, axis label. Both single and combined panels use the same renderer.
OVERVIEW = [
    ("success_rate", "success_rate", "任务成功率（95% 区间）↑"),
    ("median_time_s", "execution_time", "耗时中位数（秒）↓"),
    ("mean_total_tokens", "token_usage", "平均 Token 用量 ↓"),
]
TRAFFIC = [
    ("att", "att", "平均行程时间 ATT（秒）↓"),
    ("awt", "awt", "平均等待时间 AWT（秒）↓"),
    ("aql", "aql", "平均排队长度 AQL（辆/路口）↓"),
    ("completion", "completion", "到达率（辆/秒）↑"),
]
SERIES = [
    ("aql", "queue_history", "平均排队长度（辆/路口）"),
    ("arrived", "arrivals", "累计到达（辆）"),
]
RELIABILITY = [
    ("pass_all", "pass_all", "全部成功 pass^k ↑"),
    ("pass_any", "pass_any", "至少一次成功 pass@k ↑"),
]


def label(value):
    return LABELS.get(value, value or "—")


def save_chart(fig, path, data):
    try:
        fig.tight_layout(pad=1.4)
        for ext in ("png", "svg"):
            fig.savefig(path.with_suffix("." + ext))
        write(path.with_suffix(".csv"), data)
    finally:
        plt.close(fig)


def draw(ax, data, field, x, metric, title):
    ax.set_ylabel(title)
    ax.grid(axis="y", color="#DBE3E9", linewidth=0.7)
    if metric in ("success_rate", "pass_all", "pass_any"):
        ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
        ax.set_ylim(0, 1.05)
    if x:
        for i, ((name,), series) in enumerate(groups(data, field).items()):
            series.sort(key=lambda r: float(r[x]))
            ax.plot(
                [float(r[x]) for r in series],
                [float(r[metric]) for r in series],
                label=label(name),
                color=COLORS[i % len(COLORS)],
                lw=1.6,
                marker="o" if x == "k" else None,
                linestyle=("-", "--", "-.", ":")[i % 4],
            )
        ax.set_xlabel("独立尝试次数 k" if x == "k" else "仿真时间（秒）")
        ax.xaxis.set_major_locator(MaxNLocator(integer=True))
        ax.legend(frameon=False, fontsize=9)
        return

    # Leave missing measurements blank, keeping the same group positions and colors.
    ax.set_xticks(range(len(data)), [label(r[field]) for r in data])
    if len(data) > 3:
        ax.tick_params(axis="x", labelrotation=16)
    for i, row in enumerate(data):
        if not row.get(metric):
            ax.text(i, 0.05, "缺测", ha="center", transform=ax.get_xaxis_transform())
            continue
        value = float(row[metric])
        error = None
        if metric == "success_rate":
            error = [[max(0, value - float(row["low"]))], [max(0, float(row["high"]) - value)]]
        ax.bar(i, value, width=0.56, color=COLORS[i % len(COLORS)], yerr=error, capsize=4, ecolor="#263745")
    ax.set_xlim(-0.65, len(data) - 0.35)
    if metric != "success_rate":
        ax.set_ylim(bottom=0)
        ax.ticklabel_format(axis="y", style="plain")


def charts(dest, data, panels, name, *, prefix="", field="variant", x=None):
    cols = 3 if len(panels) == 3 else 2
    height = ceil(len(panels) / cols)
    fig, axes = plt.subplots(height, cols, figsize=(5.4 * cols, 4.1 * height), squeeze=False)
    for ax, (key, suffix, title) in zip(axes.flat, panels):
        draw(ax, data, field, x, key, title)
        single, one = plt.subplots(figsize=(6.4, 4.3))
        draw(one, data, field, x, key, title)
        fields = [k for k in ("case_id", field, x, key) if k in data[0]]
        if key == "success_rate":
            fields += ["low", "high"]
        save_chart(single, dest / (prefix + suffix), [{k: r[k] for k in fields} for r in data])
    save_chart(fig, dest / (prefix + name), data)


# Column definitions use a blank direction for identifiers and descriptive quantities.
SUMMARY = [
    ("variant", "实验组", ""),
    ("n", "样本量", ""),
    ("passed", "通过数", ""),
    ("success_rate", "成功率", "↑"),
    ("median_time_s", "中位耗时（秒）", "↓"),
    ("mean_total_tokens", "平均 Token", "↓"),
]
STRATEGIES = [
    ("case_id", "场景", ""),
    ("strategy", "策略", ""),
    ("rank", "排名", ""),
    ("att", "ATT（秒）", "↓"),
    ("awt", "AWT（秒）", "↓"),
    ("aql", "AQL（辆/路口）", "↓"),
    ("completion", "到达率（辆/秒）", "↑"),
    ("seconds", "耗时（秒）", "↓"),
]
RATES = {"success_rate", "pass_all", "pass_any", "mean_detection"}


def display(key, value, direction):
    if not value or not direction:
        return label(value)
    if key in RATES:
        return f"{float(value):.1%}"
    if key == "mean_total_tokens":
        return f"{float(value):,.1f}"
    return format(float(value), ".4f" if key == "completion" else ".2f")


def three_lines(path, data, columns, group=None):
    if not data or len(data) > 24:
        if data:
            logger.info("表格 {} 共 {} 行，保留 CSV 明细", path.stem, len(data))
        return
    headers = [title + direction for _, title, direction in columns]
    body = [[display(key, r.get(key), arrow) for key, _, arrow in columns] for r in data]

    def width(s):
        return sum(2 if east_asian_width(c) in "WF" else 1 for c in s)

    widths = [max(map(width, col)) + 4 for col in zip(headers, *body)]
    fig, ax = plt.subplots(figsize=(max(5, sum(widths) * 0.085), 0.42 * (1 + len(body))))
    ax.axis("off")
    table = ax.table(
        cellText=body,
        colLabels=headers,
        cellLoc="center",
        bbox=[0, 0, 1, 1],
        colWidths=[w / sum(widths) for w in widths],
        edges="open",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(10)
    for j, (key, _, arrow) in enumerate(columns):
        header = table[0, j]
        header.get_text().set_weight("bold")
        header.visible_edges = "B"
        header.set_linewidth(0.8)
        bottom = table[len(body), j]
        bottom.visible_edges = "B"
        bottom.set_linewidth(1.2)
        if not arrow:
            continue
        for subset in groups(data, *([group] if group else [])).values():
            measured = [float(r[key]) for r in subset if r.get(key)]
            if len(measured) < 2 or len(set(measured)) == 1:
                continue
            best = (max if arrow == "↑" else min)(measured)
            for i, r in enumerate(data, 1):
                if r in subset and r.get(key) and float(r[key]) == best:
                    table[i, j].get_text().set_weight("bold")
    ax.plot([0, 1], [1, 1], transform=ax.transAxes, color="black", lw=1.2, clip_on=False)
    try:
        fig.savefig(path, pad_inches=0.15)
    finally:
        plt.close(fig)


def export_tables(folder, summary):
    if summary:
        write(folder / "summary.csv", [{k: r[k] for k, _, _ in SUMMARY} for r in summary])
        three_lines(folder / "summary.png", summary, SUMMARY)
    for key, title in [
        ("task_type", "任务类型"),
        ("tag", "标签"),
        ("case_id", "用例"),
        ("error_code", "错误类型"),
    ]:
        source = folder / f"by_{key}.csv"
        if source.exists():
            columns = [(key, title, ""), *SUMMARY]
            if key == "error_code":
                columns.append(("mean_detection", "检出率", "↑"))
            three_lines(source.with_suffix(".png"), rows(source), columns, key)
    paired = folder / "paired.csv"
    if paired.exists() and (data := rows(paired)):
        columns = [("case_id", "用例", ""), ("repeat", "重复序号", "")]
        columns.extend((k, label(k), "") for k in data[0] if k not in ("case_id", "repeat"))
        three_lines(folder / "paired.png", data, columns)


@plt.rc_context(STYLE)
def plot(root):
    dest, tables = root / "figures", root / "tables"
    dest.mkdir(exist_ok=True)
    tables.mkdir(exist_ok=True)
    summary = rows(root / "metrics" / "summary.csv")
    export_tables(tables, summary)
    if summary:
        charts(dest, summary, OVERVIEW, "overview")
    if (tables / "strategies.csv").exists():
        strategies = rows(tables / "strategies.csv")
        three_lines(tables / "strategies.png", strategies, STRATEGIES, "case_id")
        histories = groups(rows(tables / "timeseries.csv"), "case_id")
        for (case,), stats in groups(strategies, "case_id").items():
            charts(dest, stats, TRAFFIC, "metrics", prefix=case + "_", field="strategy")
            charts(dest, histories[case,], SERIES, "series", prefix=case + "_", field="strategy", x="time_s")
    if (tables / "reliability.csv").exists() and (data := rows(tables / "reliability.csv")):
        columns = [
            ("variant", "实验组", ""),
            ("k", "k", ""),
            ("cases", "用例数", ""),
            ("pass_all", "全部成功 pass^k", "↑"),
            ("pass_any", "至少一次成功 pass@k", "↑"),
        ]
        three_lines(tables / "reliability.png", data, columns, "k")
        charts(dest, data, RELIABILITY, "reliability", x="k")
    logger.info("图表已导出 {}，三线表已导出 {}", dest, tables)

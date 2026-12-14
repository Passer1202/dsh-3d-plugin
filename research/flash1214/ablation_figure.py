"""Ablation exhibit, generated only from the public paired measurements."""
from argparse import ArgumentParser
import csv
from io import StringIO
from math import ceil

from stopped_ablation import BASE, SCORES, read, need, save, verify
from trajectory_figures import canvas, finish, ink, muted, rule, steel, teal


def figure():
    scores = read(SCORES)["analysis"]
    arms = scores["all"]
    n = arms["C"]["n"]
    m, c = arms["M"], arms["C"]
    gained = len(scores["fullVsMuted"]["wins"])
    lost = len(scores["fullVsMuted"]["losses"])
    changed = scores["reminderEligible"]["C"]["n"]
    need(c["correct"] - m["correct"] == gained - lost, "Unpaired display")
    title = "保留压缩，只改变模型能否看到提醒"
    desc = f"同一批 {n} 道开发题。关闭提醒答对 {m['correct']} 题，开启提醒答对 {c['correct']} 题。"
    svg, txt, rect = canvas(title, desc, n, label="开发消融")
    txt(72, 263, "组别", 29, ink, True)
    txt(407, 263, "答对题数", 29, ink, True)
    txt(983, 263, "每题模型费（元，按已有回执）", 29, ink, True)
    maximum = ceil(100 * max(r["upperCny"]/n for r in (m,c))) / 100
    left, right, width = 407, 995, 365
    for label, x in [(0, left), (n, left+width), (0, right), (f"{maximum:.2f}", right+width)]:
        txt(x, 312, str(label), 22, muted, align="middle")
    for i, (key, label, color) in enumerate((
            ("M", "关闭提醒", steel), ("C", "开启提醒", teal))):
        y = 382 + 122*i
        row = arms[key]
        rect(72, y-52, 1456, 1, rule)
        txt(73, y+12, key, 31, color, True)
        txt(132, y+12, label, 29, ink, key == "C")
        for x,v in ((left, row["correct"]/n), (right, row["cny"]/n/maximum)):
            rect(x, y-17, width, 36, "#E6EDEE")
            rect(x, y-17, width*v, 36, color)
        txt(905, y+12, f"{row['correct']}/{n}", 31, color, True, "end")
        txt(1527, y+12, f"{row['cny']/n:.5f}", 31, color, True, "end")
    txt(72, 630, f"平均决策轮数从 {m['meanDecisions']:.2f} 降到 {c['meanDecisions']:.2f}，平均每题费用降低 {1-c['cny']/m['cny']:.1%} 至 {1-c['cny']/m['upperCny']:.1%}。", 34, teal, True)
    rect(72, 674, 1456, 1, rule)
    txt(72, 733, f"{gained} 题仅开启提醒时答对，{lost} 题仅关闭提醒时答对。", 30, ink, True)
    txt(72, 797, f"计划 24 题，停发前完成 {n} 题。其中 {changed} 题从首次提醒处分开作答，{n-changed} 题没有触发提醒。开发题与独立测试分开统计。", 24, muted)
    txt(72, 849, f"各组费用均含相同开局的历史用量。计入一次网关中断的费用上界后，关闭提醒组平均每题为 {m['upperCny']/n:.5f} 元。", 24, muted)
    return finish(svg)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    verify()
    file = BASE / "guidance.svg"
    if args.write:
        save(file, figure())
    need(file.read_text(encoding="utf8") == figure(), "Changed ablation chart")
    with (BASE/"diagnostic-pairs.csv").open() as source:
        rows = csv.DictReader(source)
        out = StringIO()
        writer = csv.DictWriter(out,[k for k in rows.fieldnames if not k.startswith("A_")],
                                extrasaction="ignore",lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    pairs = BASE/"guidance.csv"
    if args.write:
        save(pairs,out.getvalue())
    need(pairs.read_text() == out.getvalue(), "Changed two-arm CSV")
    print("Verified development ablation figure.")

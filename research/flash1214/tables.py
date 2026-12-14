"""Generate the public per-question appendix from completed numeric records."""
from argparse import ArgumentParser
import csv
from io import StringIO

from replication import BATCHES, PHASES, digest, need, read, save


def render(stage,root=BATCHES):
    folder=root/stage
    diag=read(folder/"diagnostics.json")
    scored=read(folder/"scored.json")
    need(scored["closed"] and digest(folder/"scored.json")==diag["scoredSha256"],"Unverified results")
    title="正式测试" if stage=="confirmation" else "独立验证" if stage=="validation" else "开发筛选"
    n=len(diag["questions"])
    cached=stage in ("screen1","screen2")
    lines=[f"# {title}逐题结果 · {stage}","",
      f"共 {n} 对。A 为官方插件，C 为 `{diag['profile']}`。每格先列对错，再列完整作答使用的模型决策轮数。"
      "“耗尽”按错误计。工具含插件自动执行的检索和原文读取。人民币模型费用计入已知重试支出，"
      "缺失回执按区间列出。分项四舍五入，总计使用原始精度。","",
      "[原始精度 CSV](pairs.csv) · [逐题汇总](diagnostics.json) · [盲评与区间统计](scored.json) · [费用核对](closure.json)","",
      "| 题号 | 顺序 | A 对错 / 轮 | C 对错 / 轮 | A 费用 | C 费用 | A 工具 | C 工具 | C 复查 |",
      "|---:|:---:|:---:|:---:|---:|---:|---:|---:|:---:|"]
    if cached:
        lines[4:4]=["A 全部采用早前同题记录，C 至多复用前两次相同请求的工具决策。费用按完整用量比较。"
                    "表中顺序为本次调度顺序，不能据此比较两组的实际响应时间。",""]
    def verdict(v):
        label="耗尽" if v["status"]=="budget_exhausted" else "对" if v["correct"] else "错"
        return f"{label} / {v['requests']}"
    def fee(v):
        x,y=v["cny"],v["upperCny"]
        return f"{x:.5f}" if x==y else f"{x:.5f}–{y:.5f}"
    csv_out=StringIO()
    fields=("correct","status","requests","cny","upperCny","retryCny","elapsedMs","search","read",
            "reminders","recovery","followup","autoSearch","autoRead","inputTokens","cachedInputTokens","outputTokens")
    writer=csv.writer(csv_out,lineterminator="\n")
    writer.writerow(["question_id","order"]+[a+"_"+k for a in ("A","C") for k in fields])
    for i,(q,row) in enumerate(diag["questions"].items()):
        a,c=row["official"],row["candidate"]
        order="CA" if i%2 else "AC"
        entries=[q,order,verdict(a),verdict(c),fee(a),fee(c),a["search"]+a["read"],c["search"]+c["read"],
                 "是" if c["recovery"] else "否"]
        lines.append("| "+" | ".join(str(e) for e in entries)+" |")
        writer.writerow([q,order]+[v[k] for v in (a,c) for k in fields])
    return {"pairs.csv":csv_out.getvalue(),"逐题结果.md":"\n".join(lines)+"\n"}


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=PHASES+("screen1","screen2"))
    parser.add_argument("--economy",action="store_true")
    parser.add_argument("--write",action="store_true")
    args=parser.parse_args()
    from economy import STAGES, PHASES as phases
    need(args.stage in (phases if args.economy else PHASES),"Wrong study")
    root=STAGES if args.economy else BATCHES
    for name,content in render(args.stage,root).items():
        path=root/args.stage/name
        if args.write:
            save(path,content)
        need(path.read_text()==content,"Changed artifact "+name)
        print(args.stage,name,"verified")


if __name__=="__main__":
    main()

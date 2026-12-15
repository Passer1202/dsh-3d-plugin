"""Two presentation-ready exhibits built from the public 120-row comparison."""
import argparse
from math import ceil
from statistics import fmean

from analyze import BASE, NAMES, ARMS, records, need, save, verify
from trajectory_figures import canvas, finish, ink, muted, rule, steel, teal

COLORS = {"A":"#637789","C":"#395DA3","G":teal}
LIGHT = "#E3EBED"


def pct(x):
    return f"{x*100:.1f}%"


def direction(value, unit):
    delta = f"{abs(value):.1f}"
    return "持平" if delta=="0.0" else ("减少 " if value>0 else "增加 ")+delta+unit


def comparison(stats):
    arms = stats["arms"]
    n = arms["G"]["n"]
    title = "同一批检索题的正确率与模型费用"
    desc = "，".join(f"{NAMES[a]} 答对 {arms[a]['correct']} 题" for a in ARMS)+"。费用柱按已有回执绘制。"
    svg, txt, rect = canvas(title,desc,n,label="同题复测")
    scale = ceil(max(r["meanUpperCny"] for r in arms.values())*20)/20
    txt(72,253,"插件",30,ink,True)
    for x,label,top in ((390,"答对题数",str(n)),(949,"每题平均模型费（元）",f"{scale:.2f}")):
        txt(x,253,label,30,ink,True)
        for place, cap in ((x,"0"),(x+326,top)):
            txt(place,301,cap,22,muted,align="middle")
    for i,a in enumerate(ARMS):
        y = 363 + i*103
        r, color = arms[a], COLORS[a]
        rect(72,y-49,1456,1,rule)
        txt(73,y+10,a,31,color,True)
        txt(129,y+10,NAMES[a],31,ink,a=="G")
        for x,frac in [(390,r["accuracy"]),(949,r["meanCny"]/scale)]:
            rect(x,y-18,326,35,LIGHT)
            rect(x,y-18,round(326*frac,2),35,color)
        txt(880,y-2,f"{r['correct']} / {n}",32,color,True,"end")
        txt(880,y+32,pct(r["accuracy"]),24,muted,False,"end")
        lo,hi = r["meanCny"],r["meanUpperCny"]
        txt(1527,y-2,f"{lo:.5f}",32,color,True,"end")
        txt(1527,y+32,f"上界 {hi:.5f}" if hi>lo else "回执齐全",23,muted,False,"end")
    rect(72,630,1456,2,rule)
    pair = stats["guidedVersus"]["C"]["conservative"]
    gain = len(pair["wins"])-len(pair["losses"])
    change = ("多答对 " if gain>0 else "少答对 ")+str(abs(gain))+" 题" if gain else "答对数相同"
    saving = direction(100*pair["relativeSaving"],"%")
    txt(72,703,f"与 contrast 相比，guided-v2 {change}，按保守口径每题费用{saving}。",34,ink,True)
    txt(72,768,f"仅 guided-v2 答对 {len(pair['wins'])} 题，仅 contrast 答对 {len(pair['losses'])} 题。"
        f"正确率差异的双侧精确检验 p = {pair['twoSidedMcNemarP']:.4f}。",26,muted)
    txt(72,834,"图中费用柱按已有回执绘制。保守比较用新组上界与旧组下界。两组历史成绩来自此前测试，未同期重跑。",24,muted)
    return finish(svg)


def tradeoffs(data,stats):
    n = len(data)
    base, test = stats["arms"]["C"],stats["arms"]["G"]
    svg,txt,rect = canvas("哪些题改变了结果", "按上一版和新版的正误分组，列出题数和两组平均决策轮数。",
                          n,label="同题复测")
    def select(c,g):
        return [r for r in data.values() if r["C"]["correct"]==c and r["G"]["correct"]==g]
    groups = [("两组均答对",select(True,True),ink),("仅 guided-v2 答对",select(False,True),teal),
              ("仅 contrast 答对",select(True,False),COLORS["C"]),("两组均答错",select(False,False),steel)]
    need(sum(len(rs) for _,rs,_ in groups)==n,"Outcomes do not partition questions")
    rect(72,238,1456,52,LIGHT)
    position=0
    for label,rs,color in groups:
        width = 1456*len(rs)/n
        if width:
            rect(round(72+position,2),238,round(width,2),52,color)
            position += width
    for x,s in [(72,"配对结果"),(703,"题数"),(1089,"contrast 平均轮数"),(1527,"guided-v2 平均轮数")]:
        txt(x,361,s,28,muted,True,"start" if x==72 else "end")
    for i,(label,rs,color) in enumerate(groups):
        y=424+69*i
        rect(72,y-42,1456,1,rule)
        rect(72,y-20,22,22,color)
        txt(120,y+2,label,29,ink,True)
        txt(703,y+2,str(len(rs)),32,color,True,"end")
        for x,k in [(1089,"C"),(1527,"G")]:
            number = f"{fmean(r[k]['requests'] for r in rs):.2f}" if rs else "—"
            txt(x,y+2,number,31,COLORS[k],True,"end")
    rect(72,661,1456,2,rule)
    txt(72,726,f"每题平均决策轮数从 {base['meanDecisions']:.2f} 变为 {test['meanDecisions']:.2f}，"
        f"超过 50 轮的题从 {base['over50']} 道变为 {test['over50']} 道。",31,ink,True)
    txt(72,790,f"第 95 百分位耗时从 {base['p95Seconds']:.1f} 秒变为 {test['p95Seconds']:.1f} 秒。"
        "每轮可并行执行最多 4 个工具调用。",26,muted)
    txt(72,847,"每题每组各一次。两批作答时间、缓存及网络条件不同，轮数和延迟只作描述。",24,muted)
    return finish(svg)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write",action="store_true")
    args=parser.parse_args()
    s = verify()
    for name,chart in (("comparison.svg",comparison(s)),("outcomes.svg",tradeoffs(records(),s))):
        if args.write:
            save(BASE/name,chart)
        need((BASE/name).read_text()==chart,"Chart differs from the paired records")
    print("Verified both 16:9 figures.")

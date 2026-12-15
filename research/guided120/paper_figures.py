"""Vector charts for the paper. Each chart compares exactly two conditions."""
import argparse
from math import ceil
from paper_tables import main_results,development,PAPER,EXP,emit
from trajectory_figures import canvas,finish,teal,steel,ink,muted,rule

pale="#E1EBEB"
orange="#AD521D"
deep="#304E63"


def comparison(s,dev=False):
    old="M" if dev else "A"
    keys=(old,"G")
    labels=("关闭提醒","开启提醒") if dev else ("官方原版","guided-v2")
    colors=(steel,teal)
    a,g=(s["arms"][k] for k in keys)
    n=g["n"]
    head="仅改变常规纠偏提醒是否可见" if dev else "相同 120 题上的作答表现与模型费用"
    svg,txt,rect=canvas(head,f"{labels[0]} 答对 {a['correct']} 题，{labels[1]} 答对 {g['correct']} 题。",
                        n,label="开发集消融" if dev else "同题复测")
    cap=ceil(max(a["meanUpperCny"],g["meanUpperCny"])*20)/20
    for x,subtitle,upper in [(72,"答对题数",str(n)),(858,"每道题的平均模型费用（元）",f"{cap:.2f}")]:
        txt(x,263,subtitle,32,ink,True)
        for p,t in [(x+203,"0"),(x+518,upper)]:
            txt(p,313,t,22,muted,align="middle")
    for i,(v,col) in enumerate(zip([a,g],colors)):
        y=385+111*i
        for x,value,frac in [(72,f"{v['correct']} / {n}",v["accuracy"]),(858,f"{v['meanCny']:.5f}",v["meanCny"]/cap)]:
            txt(x,y+10,labels[i],30,col,True)
            rect(x+203,y-16,315,32,pale)
            rect(x+203,y-16,round(315*frac,3),32,col)
            txt(x+671,y+10,value,32,col,True,"end")
    rect(790,235,2,302,rule)
    rect(72,578,1456,2,rule)
    pair=s["paired"] if dev else s["paired"]["conservative"]
    for x,t in [(72,"配对结果"),(540,"两组均答对"),(870,"仅"+labels[0]+"答对"),
                (1200,"仅"+labels[1]+"答对"),(1528,"两组均答错")]:
        txt(x,651,t,26,muted,False,"start" if x==72 else "end")
    txt(72,721,"题数",30,ink,True)
    for x,key,color in [(540,"both",ink),(870,old,steel),(1200,"G",teal),(1528,"neither",ink)]:
        txt(x,721,str(s["outcomes"][key]["n"]),43,color,True,"end")
    rect(72,764,1456,2,rule)
    note=("两个独立会话从头作答，保留压缩和交卷保护。" if dev else
          "官方组沿用封存答卷。图中费用按已有回执计算。")
    txt(72,833,note+f"答对数差异的双侧精确检验 p = {pair['twoSidedMcNemarP']:.4f}。",26,muted)
    return finish(svg)


def costs(s,data):
    a,g=s["arms"]["A"],s["arms"]["G"]
    caption="同一道题上，用官方原版的费用减去 guided-v2 的费用，按差值排序。"
    svg,txt,rect=canvas("模型费用差异分布",caption,len(data),label="同题复测")
    entries=sorted(v["A"]["cny"]-v["G"]["cny"] for v in data.values())
    high=ceil(max(entries)*10)/10
    low=-ceil(-min(entries)*10)/10
    y_of=lambda val:round(302+365*(high-val)/(high-low),2)
    txt(72,259,"每题节省金额（元）",29,ink,True)
    rect(961,236,22,22,teal)
    txt(1000,256,"新版更便宜",26,muted)
    rect(1280,236,22,22,orange)
    txt(1320,256,"官方更便宜",26,muted)
    for tick in range(round(low*10),round(high*10)+1):
        h=y_of(tick/10)
        rect(164,h,1364,2 if not tick else 1,muted if not tick else rule)
        txt(144,h+8,f"{tick/10:.1f}",23,muted,align="end")
    step=1364/len(entries)
    for i,v in enumerate(entries):
        y=y_of(v)
        rect(round(164+step*(i+.08),2),min(y,y_of(0)),round(step*.84,2),round(abs(y-y_of(0)),2),
             teal if v>0 else orange)
    pos=sum(v>0 for v in entries)
    txt(72,750,f"在 {pos} 道题上，新版费用更低。按有回执的用量合计，少花 {a['cny']-g['cny']:.2f} 元。",34,ink,True)
    txt(72,830,caption+"每条竖线对应一道题，零线以上表示新版节省费用。",24,muted)
    return finish(svg)


def timing(s):
    a,g=s["arms"]["A"],s["arms"]["G"]
    svg,txt,rect=canvas("模型在第几轮提交正确答案", "按提交轮数累计，保留原有的 100 轮上限。",
                         a["n"],label="同题复测")
    txt(72,253,"累计答对题数",29,ink,True)
    for x,label,color in [(481,"官方原版",steel),(734,"guided-v2",teal)]:
        rect(x,238,39,6,color)
        txt(x+51,251,label,24,color,True)
    X=lambda step:round(132+step*8.1,2)
    Y=lambda correct:round(688-5.35*correct,2)
    for tick in range(0,71,10):
        y=Y(tick)
        rect(X(0),y,810,1,rule)
        txt(112,y+7,str(tick),22,muted,align="end")
    for step in [0,12,24,36,48,60,72,84,100]:
        txt(X(step),727,str(step),22,muted,align="middle")
    for step in (24,48):
        svg.append(f'<path d="M {X(step)} {Y(70)} V {Y(0)}" stroke="{steel}" stroke-width="1.5" stroke-dasharray="5 6"/>')
    for arm,color in [(a,steel),(g,teal)]:
        path=f"M {X(0)} {Y(0)}"
        for step,num in enumerate(arm["asOf"][1:],1):
            path+=f" H {X(step)} V {Y(num)}"
        svg.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="5"/>')
        for step in (24,48,100):
            svg.append(f'<circle cx="{X(step)}" cy="{Y(arm["asOf"][step])}" r="5.5" fill="{color}"/>')
    rect(1001,234,2,504,rule)
    for x,v,c in [(1054,"截至",ink),(1290,"官方",steel),(1527,"guided-v2",teal)]:
        txt(x,264,v,26,c,True,"start" if x==1054 else "end")
    for i,turn in enumerate((8,12,24,36,48,100)):
        y=339+i*73
        if i%2==0: rect(1033,y-42,505,63,pale)
        txt(1054,y,f"第 {turn} 轮",25,ink)
        for x,arm,c in [(1290,a,steel),(1527,g,teal)]:
            txt(x,y,str(arm["asOf"][turn]),30,c,True,"end")
    txt(72,817,"横轴为决策轮数。累计曲线来自已完成的会话，提前终止可能改变模型的搜索与作答行为。",26,muted)
    return finish(svg)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--write",action="store_true")
    p.add_argument("--only",choices=("main","development"))
    args=p.parse_args()
    charts={}
    if args.only!="development":
        s,data=main_results()
        charts.update({PAPER/"comparison.svg":comparison(s),PAPER/"costs.svg":costs(s,data),
                       PAPER/"rounds.svg":timing(s)})
    if args.only!="main":
        charts[EXP/"guidance.svg"]=comparison(development()[0],True)
    for f,v in charts.items():
        emit(f,v,args.write)
    print("Verified",len(charts),"figures")

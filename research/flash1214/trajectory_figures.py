"""Two presentation figures from closed trajectories, without re-running the model."""
from argparse import ArgumentParser
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from economy import STAGES, read, save, need
from rounds import validate
from reading_opportunities import validate as validate_reading

ink,muted,teal,steel,rule="#132C38","#445E69","#006D64","#526D86","#D6E3E5"


def timeline(arm):
    rows=list(arm["stepsOnCorrect"].values())
    return [sum(v<=t for v in rows) for t in range(101)]


def canvas(title,desc,n,label="独立测试"):
    svg=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900" width="1600" height="900" role="img">',
         f'<title>{escape(title)}</title>',f'<desc>{escape(desc)}</desc>',
         '<rect width="1600" height="900" fill="#FAFCFB"/>',
         '<g font-family="PingFang SC, Hiragino Sans GB, Microsoft YaHei, Noto Sans CJK SC, sans-serif">']

    def txt(x,y,s,size=26,color=ink,strong=False,align="start"):
        weight=700 if strong else 400
        svg.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}" text-anchor="{align}">{escape(s)}</text>')

    def rect(x,y,w,h,fill):
        svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}"/>')

    rect(0,0,1600,11,teal)
    txt(72,74,"DEEPSEEK FLASH 1214     /     BROWSECOMP-PLUS",24,teal,True)
    txt(1528,74,f"{label}    ·    {n} 道题",28,ink,True,"end")
    txt(70,151,title,50,ink,True)
    rect(72,190,1456,2,rule)
    return svg,txt,rect


def finish(svg):
    result="\n".join([*svg,"</g></svg>"])+"\n"
    ElementTree.fromstring(result)
    return result


def round_figure():
    folder=STAGES/"confirmation"
    data=read(folder/"rounds.json")
    diag=read(folder/"diagnostics.json")
    validate("confirmation",data,read(folder/"closure.json"),diag)
    official,ours=data["arms"]["A"],data["arms"]["C"]
    a,c=[timeline(diag["arms"][k]) for k in ("official","candidate")]
    n=diag["arms"]["official"]["n"]
    need(n==120 and all(a[r["through"]]==r["correct"] for r in official) and
         all(c[r["through"]]==r["correct"] for r in ours),"Timeline does not match cutoffs")
    labels=["官方","本文"]
    desc=f"截至第 24 轮，官方与本文分别答对 {a[24]} 和 {c[24]} 题。最终分别答对 {a[100]} 和 {c[100]} 题。"
    svg,txt,rect=canvas("回答轮数与累计正确数",desc,n)
    txt(72,254,"截至该轮已答对的题数",31,ink,True)
    txt(938,254,"累计模型费（元）",31,ink,True)
    left,right,top,bottom=130,844,343,659
    maximum=(max(a[-1],c[-1])//10+1)*10
    x=lambda t:left+(right-left)*t/100
    y=lambda v:bottom-(bottom-top)*v/maximum
    for v in range(0,maximum+1,10):
        rect(left,y(v),right-left,1.3,rule)
        txt(left-13,y(v)+8,str(v),22,muted,False,"end")
    for t in (0,12,24,48,72,100):
        if t in (24,48):
            svg.append(f'<path d="M{x(t)} {top}V{bottom}" stroke="{muted}" stroke-width="1.4" stroke-dasharray="5 6"/>')
        txt(x(t),697,str(t),23,muted,False,"middle")
    for arr,color,is_a in [(c,teal,False),(a,steel,True)]:
        dash=' stroke-dasharray="9 7"' if is_a else ''
        points=f'M{left} {bottom}'+''.join(f'H{x(t):.2f}V{y(arr[t]):.2f}' for t in range(1,101))
        svg.append(f'<path d="{points}" fill="none" stroke="{color}" stroke-width="5"{dash}/>')
        pos=90 if is_a else 277
        svg.append(f'<path d="M{pos} 300h60" stroke="{color}" stroke-width="5"{dash}/>')
        txt(pos+73,307,labels[int(not is_a)],24,color,True)
    for t in (24,48):
        if a[t]==c[t]:
            svg.append(f'<circle cx="{x(t)}" cy="{y(a[t])}" r="7" fill="{ink}"/>')
            rect(x(t)-16,y(a[t])-37,32,24,"#FAFCFB")
            txt(x(t),y(a[t])-15,str(a[t]),23,ink,True,"middle")
    txt(right+12,y(c[-1])-3,str(c[-1]),24,teal,True)
    txt(right+12,y(a[-1])+22,str(a[-1]),24,steel,True)
    txt(487,738,"模型决策轮数",23,muted,False,"middle")
    rect(911,227,2,498,rule)
    for x0,label,color in ((946,"截至",ink),(1262,"官方",steel),(1514,"本文",teal)):
        txt(x0,318,label,26,color,True,"start" if x0==946 else "end")
    for i,(old,new) in enumerate(zip(official,ours)):
        ypos=342+i*76
        if i%2==0:
            rect(938,ypos,590,74,"#EDF4F4")
        txt(948,ypos+49,f"第 {old['through']} 轮",26)
        for right_edge,item,color in [(1262,old,steel),(1514,new,teal)]:
            txt(right_edge,ypos+49,f"{item['cny']:.3f}",29,color,True,"end")
    rect(72,765,1456,2,rule)
    txt(72,820,f"第 48 轮后，官方新增 {a[-1]-a[48]} 份正确答案，本文新增 {c[-1]-c[48]} 份。",29,ink,True)
    txt(72,862,"按 100 轮上限下实际提交的答案统计，费用只计已知用量。提前限制轮数可能改变模型策略。",23,muted)
    return finish(svg)


def reading_figure():
    folder=STAGES/"confirmation"
    data=read(folder/"reading-opportunities.json")
    diag=read(folder/"diagnostics.json")
    validate_reading("confirmation",data,diag,read(folder/"notice-effects.json"))
    events,questions=data["notices"],data["questions"]
    desc=(f"共 {events['delivered']} 次提醒。其中 {events['available']} 次已有未读相关文档，"
          f"{events['shown']} 次建议中包含相关文档，{events['readWithinTwo']} 次在两轮内打开了推荐的相关文档。")
    svg,txt,rect=canvas("提醒发出时，模型已经搜到相关文档了吗？",desc,len(diag["questions"]))
    txt(72,263,"本文插件的实际提醒",30,ink,True)
    txt(547,263,"符合条件的提醒次数",27,ink,True)
    txt(1290,263,"占上一步",27,ink,True,"end")
    txt(1527,263,"涉及题数",27,ink,True,"end")
    rect(72,296,1456,2,rule)
    steps=[("delivered","插件发出提醒"),("available","已搜到未读的相关文档"),
           ("shown","建议中包含这类文档"),("readWithinTwo","两轮内打开了推荐的相关文档")]
    for i,(key,label) in enumerate(steps):
        y=356+110*i
        count=events[key]
        previous=events[steps[i-1][0]] if i else 0
        color=teal if i else steel
        txt(72,y+10,label,28,ink,i==3)
        rect(548,y-16,448,32,"#E7EEEF")
        rect(548,y-16,448*count/events["delivered"],32,color)
        txt(1090,y+11,str(count),34,color,True,"end")
        txt(1290,y+10,f"{count/previous:.1%}" if previous else "—",30,ink,False,"end")
        txt(1527,y+10,str(questions[key]),30,muted,False,"end")
    rect(72,765,1456,2,rule)
    lacking=events["delivered"]-events["available"]
    txt(72,820,f"有 {lacking} 次提醒发出时，当前搜索结果中没有尚未打开的标注相关文档。",29,ink,True)
    txt(72,862,"相关性仅在交卷后核对。每题最多两次提醒，最右列按题去重。打开文档不等于答对。",23,muted)
    return finish(svg)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("kind",choices=("rounds","reading"))
    p.add_argument("--write",action="store_true")
    args=p.parse_args()
    output=round_figure() if args.kind=="rounds" else reading_figure()
    if args.write:
        save(STAGES/"confirmation"/(args.kind+".svg"),output)
    else:
        print(output,end="")

"""Plot all paired price differences and the three measured billing components."""
from argparse import ArgumentParser
from math import ceil, floor, log10
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from economy import STAGES, read, save, digest, need


def scale(values):
    low=min(0,min(values))
    high=max(0,max(values))
    raw=(high-low)/4 or .01
    power=10**floor(log10(raw))
    step=next(m*power for m in (1,2,2.5,5,10) if m*power>=raw)
    start=min(-1,floor(low/step))
    end=max(1,ceil(high/step))
    return [i*step for i in range(start,end+1)]


def render(stage):
    folder=STAGES/stage
    d=read(folder/"diagnostics.json")
    batch=read(folder/"scored.json")
    m=read(folder/"mechanisms.json")
    need(batch["closed"] and d["scoredSha256"]==digest(folder/"scored.json") and
         m["diagnosticsSha256"]==digest(folder/"diagnostics.json"),"Unverified records")
    delta=sorted(row["official"]["cny"]-row["candidate"]["upperCny"] for row in d["questions"].values())
    n=len(delta)
    count=sum(v>0 for v in delta)
    stats=batch["inference"]["adverse"]
    need(count==stats["cheaper"] and m["official"]["n"]==m["candidate"]["n"]==n,"Bad pairing")
    title="逐题费用差与费用构成"
    label="独立测试" if stage=="confirmation" else "开发筛选"
    ink,muted,grid="#132C38","#49616D","#D6E3E5"
    teal,steel,rust="#006D64","#49667B","#BC5436"
    parts=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900" width="1600" height="900" role="img">',
           f'<title>{title} · {label}</title>',f'<desc>{n} 题中{count}题本文费用低于官方。每根柱表示一道题。</desc>',
           '<rect width="1600" height="900" fill="#FAFCFB"/>',
           '<g font-family="PingFang SC, Hiragino Sans GB, Microsoft YaHei, Noto Sans CJK SC, sans-serif">']

    def txt(x,y,s,size=26,fill=ink,bold=False,side="start"):
        weight="700" if bold else "400"
        parts.append(f'<text x="{x}" y="{y}" text-anchor="{side}" font-size="{size}" font-weight="{weight}" fill="{fill}">{escape(s)}</text>')

    def box(x,y,w,h,color):
        parts.append(f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" fill="{color}"/>')

    box(0,0,1600,11,teal)
    txt(72,74,"DEEPSEEK FLASH 1214     /     BROWSECOMP-PLUS",24,teal,True)
    txt(1528,74,f"{label}    ·    {n} 道题",28,ink,True,"end")
    txt(70,151,title,50,ink,True)
    box(72,190,1456,2,grid)
    txt(72,250,"每题节省的模型费（元）",31,ink,True)
    txt(72,297,"每柱一道题，按官方费用减本文费用从小到大排列",24,muted)
    ticks=scale(delta)
    top,bottom=334,640
    y=lambda v:bottom-(v-ticks[0])*(bottom-top)/(ticks[-1]-ticks[0])
    for tick in ticks:
        box(170,y(tick),733,1.3 if tick else 2,grid if tick else muted)
        txt(153,y(tick)+8,"0" if not tick else f"{tick:+.3f}".rstrip("0").rstrip("."),23,muted,False,"end")
    pitch=733/n
    for i,v in enumerate(delta):
        box(170+pitch*(i+.06),min(y(v),y(0)),pitch*.88,abs(y(v)-y(0)),teal if v>=0 else rust)
    box(74,694,19,19,teal)
    txt(105,713,f"本文较低  {count} 题",25,teal,True)
    box(396,694,19,19,rust)
    txt(428,713,f"本文较高  {sum(v<0 for v in delta)} 题",25,rust,True)
    txt(740,713,f"持平  {delta.count(0)} 题",25,muted)
    box(956,228,2,501,grid)
    txt(1010,250,"全批已知费用（元）",31,ink,True)
    box(1011,280,18,18,steel)
    txt(1043,297,"官方",23,steel,True)
    box(1150,280,18,18,teal)
    txt(1182,297,"本文",23,teal,True)
    categories=[("cacheMissCny","未缓存输入"),("cacheReadCny","缓存输入"),("generationCny","模型输出")]
    limit=max(m[side][k] for k,_ in categories for side in ("official","candidate"))
    for i,(field,name) in enumerate(categories):
        ypos=358+135*i
        txt(1010,ypos,name,25)
        for j,(arm,color) in enumerate([("official",steel),("candidate",teal)]):
            value=m[arm][field]
            box(1011,ypos+19+j*36,354,18,"#E8EFF0")
            box(1011,ypos+19+j*36,354*value/limit,18,color)
            txt(1527,ypos+38+j*36,f"{value:.4f}",25,color,True,"end")
    box(72,765,1456,2,grid)
    lo,hi=m["leaveOneOutSavingRange"]
    txt(72,820,f"依次去掉任意一道题重新计算，整批节费率在 {lo:.1%} 至 {hi:.1%} 之间。",28,ink,True)
    note="计入全部已知重试。" if batch["inference"]["exactBilling"] else "左图用官方费用下界、本文费用上界。右图仅含已知费用。"
    txt(72,862,note+"离线检索与评分不计入模型费。",23,muted)
    parts.append("</g></svg>")
    result="\n".join(parts)+"\n"
    ElementTree.fromstring(result)
    return result


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=("screen1","confirmation"))
    parser.add_argument("--write",action="store_true")
    args=parser.parse_args()
    svg=render(args.stage)
    if args.write:
        save(STAGES/args.stage/"costs.svg",svg)
    else:
        print(svg,end="")

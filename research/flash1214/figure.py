"""Create a 16:9 vector figure only from a closed, graded A/C cohort."""
from argparse import ArgumentParser
from math import fsum
from xml.sax.saxutils import escape
from xml.etree import ElementTree
from replication import BATCHES,PHASES,read,digest,need,save


def figure(stage,root=BATCHES):
    path=root/stage
    d=read(path/"diagnostics.json")
    score=read(path/"scored.json")
    need(score["closed"] and d["scoredSha256"]==digest(path/"scored.json"),"Unverified result")
    a,c=d["arms"]["official"],d["arms"]["candidate"]
    stats=score["inference"]["adverse"]
    fee_a=a["cnyPerQuestion"]
    fee_c=fsum(x["candidate"]["upperCny"] for x in d["questions"].values())/c["n"]
    label={"confirmation":"正式测试","validation":"独立验证"}.get(stage,"开发筛选")
    n=a["n"]
    ink="#132C38"
    muted="#445E69"
    teal="#006D64"
    steel="#49667B"
    light="#E4ECEF"
    heading=f"检索引导对正确率与模型费用的影响"
    items=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900" width="1600" height="900" role="img">',
           f'<title>{heading} · {label} {n} 题</title>',
           f'<desc>官方答对 {a["correct"]} 题，本文答对 {c["correct"]} 题，每题模型费分别为 {fee_a:.5f} 和 {fee_c:.5f} 元。</desc>',
           '<rect width="1600" height="900" fill="#FAFCFB"/>',
           '<g font-family="PingFang SC, Hiragino Sans GB, Microsoft YaHei, Noto Sans CJK SC, sans-serif">']
    def txt(x,y,string,size=28,fill=ink,bold=False,right=False):
        style=' font-weight="700"' if bold else ''
        align=' text-anchor="end"' if right else ''
        items.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}"{style}{align}>{escape(str(string))}</text>')
    def rect(x,y,w,h,color):
        items.append(f'<rect x="{x}" y="{y}" width="{w:.2f}" height="{h}" fill="{color}"/>')
    rect(0,0,1600,11,teal)
    txt(72,77,'DEEPSEEK FLASH 1214     /     BROWSECOMP-PLUS',24,teal,True)
    txt(1528,77,f'{label}     ·     {n} 对题',28,ink,True,True)
    txt(70,162,heading,52,ink,True)
    rect(72,205,1456,2,light)
    def panel(x,title,values,labels,maximum,comparison,detail):
        txt(x,269,title,31,ink,True)
        for i,(arm,num,color) in enumerate(zip(("官方","本文"),values,(steel,teal))):
            y=311+i*90
            txt(x,y+33,arm,27,color,True)
            rect(x+92,y,385,41,light)
            rect(x+92,y,385*num/maximum,41,color)
            txt(x+665,y+33,labels[i],30,color,True,True)
        txt(x,519,comparison,32,ink,True)
        txt(x,566,detail,23,muted)
    panel(72,"回答正确率",[a["accuracy"],c["accuracy"]],
          [f'{x["accuracy"]:.2%}' for x in (a,c)],1,f'正确率差  {stats["gain"]*100:+.2f} 个百分点',
          f'双侧精确 McNemar 检验   p = {stats["twoSidedMcNemarP"]:.4g}')
    rect(796,245,2,332,light)
    lo,hi=stats["relativeSaving95"]
    panel(851,"每题模型费（元）",[fee_a,fee_c],[f'{x:.5f}' for x in (fee_a,fee_c)],max(fee_a,fee_c),
          f'费用降幅  {stats["relativeSaving"]:.1%}',f'降幅的配对重采样 95% 区间   {lo:.1%} 至 {hi:.1%}')
    rect(72,616,1456,2,light)
    outcomes=[("两组都对",d["comparison"]["bothCorrect"],ink),("仅官方答对",len(stats["losses"]),steel),
              ("仅本文答对",len(stats["wins"]),teal),("两组都错",d["comparison"]["bothWrong"],ink)]
    need(sum(o[1] for o in outcomes)==n,"Outcomes do not partition questions")
    for i,(name,v,color) in enumerate(outcomes):
        x=72+371*i
        txt(x,679,name,26,muted)
        txt(x,750,str(v),51,color,True)
    rect(72,790,1456,2,light)
    note="计入已知重试费用" if score["inference"]["exactBilling"] else "缺失回执按本文上界和官方下界计算"
    run="开发复用官方答卷和相同开局，按完整用量比较" if stage.startswith("screen") else "相同题目各作答一次，最多 100 轮"
    txt(72,848,f'{run}。{note}。费用不含本地检索和盲评。',23,muted)
    items.append('</g></svg>')
    svg='\n'.join(items)+'\n'
    ElementTree.fromstring(svg)
    return svg


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=PHASES+("screen1","screen2"))
    parser.add_argument("--economy",action="store_true")
    parser.add_argument("--write",action="store_true")
    args=parser.parse_args()
    from economy import STAGES, PHASES as phases
    need(args.stage in (phases if args.economy else PHASES),"Wrong study")
    root=STAGES if args.economy else BATCHES
    result=figure(args.stage,root)
    if args.write:
        save(root/args.stage/"comparison.svg",result)
    else:
        print(result,end="")

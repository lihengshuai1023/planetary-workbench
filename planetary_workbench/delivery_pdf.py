"""Searchable Chinese PDF. Page composition is shared with native GTK fallback."""
from pathlib import Path
import re
import threading
from functools import lru_cache
from . import delivery_present as p

W,H=595.28,841.89
L=38
BODY=W-2*L
INK="#162e42"
MUTED="#4f687c"
ACCENT="#087d78"
RULE="#d6e1e8"
PAPER="#f0f5f8"
LOCK=threading.Lock()
TTC=Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc")


def engine():
    if TTC.is_file():
        try:
            import reportlab.pdfgen.canvas
            return "reportlab"
        except ImportError:
            pass
    try:
        import cairo
        return "cairo"
    except (ImportError,ValueError):
        return None


class Book:
    def __init__(self,path):
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen.canvas import Canvas
        self.font="WbMicro"
        if self.font not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(self.font,str(TTC),subfontIndex=0))
        self.c=Canvas(str(path),pagesize=(W,H),pageCompression=1)
        self.c.setAuthor("Planetary Workbench")
        self.c.setTitle("月球测绘质检报告")
    def text(self,x,y,s,size,color=INK,bold=False):
        self.c.setFillColor(color)
        self.c.setFont(self.font,size)
        self.c.drawString(x,H-y-.9*size,str(s))
    def box(self,x,y,w,h,color):
        self.c.setFillColor(color)
        self.c.rect(x,H-y-h,w,h,stroke=0,fill=1)
    def measure(self,s,size):
        return self.c.stringWidth(s,self.font,size)
    def image(self,path,x,y,w,h):
        self.c.drawImage(str(path),x,H-y-h,w,h)
    def end_page(self):
        self.c.showPage()
    def end(self):
        self.c.save()


class Desktop:
    def __init__(self,path):
        import cairo
        self.surface=cairo.PDFSurface(str(path),W,H)
        self.surface.set_metadata(cairo.PDFMetadata.TITLE,"月球测绘质检报告")
        self.c=cairo.Context(self.surface)
        self.faces={}
        for name in ("Noto Sans CJK SC","WenQuanYi Micro Hei","Droid Sans Fallback"):
            self.c.select_font_face(name)
            glyphs=self.c.get_scaled_font().text_to_glyphs(0,0,"月球测绘质检报告 ABC",False)
            if all(q[0] for q in glyphs):
                for i in (0,1):
                    self.c.select_font_face(name,cairo.FONT_SLANT_NORMAL,i)
                    self.faces[i]=self.c.get_font_face()
                return
        raise ValueError("需要中文字体。请安装 Noto Sans CJK SC，或取消 PDF 选项")
    def measure(self,s,size):
        self.c.set_font_face(self.faces[0])
        self.c.set_font_size(size)
        return self.c.text_extents(str(s)).x_advance
    def color(self,v):
        self.c.set_source_rgb(*(int(v[i:i+2],16)/255 for i in (1,3,5)))
    def text(self,x,y,s,size,color=INK,bold=False):
        self.c.set_font_face(self.faces[int(bold)])
        self.c.set_font_size(size)
        self.color(color)
        self.c.move_to(x,y+size*.95)
        self.c.show_text(str(s))
    def box(self,x,y,w,h,color):
        self.color(color)
        self.c.rectangle(x,y,w,h);self.c.fill()
    def image(self,path,x,y,w,h):
        import cairo
        src=cairo.ImageSurface.create_from_png(str(path))
        self.c.save();self.c.translate(x,y);self.c.scale(w/src.get_width(),h/src.get_height())
        self.c.set_source_surface(src);self.c.paint();self.c.restore()
    def end_page(self):
        self.c.show_page()
    def end(self):
        self.surface.finish()


class Layout:
    def __init__(self,folder,doc,d):
        self.folder=folder
        self.doc=doc
        self.info=p.facts(doc)
        self.d=d
        self.no=0
        self.y=0
        self.widths=lru_cache(maxsize=4096)(d.measure)

    def wrap(self,value,width,size):
        value=str(value if value is not None else p.NA)
        lines=[]
        while self.widths(value,size)>width and len(value)>1:
            lo,hi=1,len(value)
            while hi-lo>1:
                mid=(hi+lo)//2
                if self.widths(value[:mid],size)<=width:
                    lo=mid
                else:
                    hi=mid
            # Move the entire word, percentage or decimal to the next line
            # if it fits there. Long IDs still hard-wrap in narrow columns.
            token=re.search(r"[-+−±]?[A-Za-z0-9][A-Za-z0-9_.,/+-]*$",value[:lo])
            if token and token.start()>0 and re.match(r"[A-Za-z0-9%°².,]",value[lo]):
                lo=token.start()
            while lo>1 and (value[lo] in "，。、；：！？」】）》" or value[lo-1] in "「【（《"
                            or value[lo-1] in "-+−±" and value[lo].isdigit()):
                lo-=1
            lines.append(value[:lo].rstrip())
            value=value[lo:].lstrip()
        return [*lines,value]

    def start(self):
        d=self.d
        if self.no:
            d.end_page()
        self.no+=1
        d.box(L,30,11,11,ACCENT)
        d.text(L+19,29,"月球测绘  /  质检报告",10,INK,True)
        d.text(W-L-155,30,"PLANETARY WORKBENCH        QA",8.5,MUTED)
        d.box(L,50,BODY,.65,RULE)
        d.box(L,795,BODY,.65,RULE)
        d.text(L,804,self.info["meta"],8,MUTED)
        d.text(W-L-23,803,f"{self.no:02}",10,ACCENT,True)
        self.y=67

    def space(self,need):
        if self.y+need>782:
            self.start()

    def heading(self,title):
        self.space(50)
        self.d.text(L,self.y,title,14,INK,True)
        self.y+=27

    def note(self,text):
        for line in self.wrap(text,BODY-16,9):
            self.space(17)
            self.d.box(L,self.y+1,2,11,ACCENT)
            self.d.text(L+9,self.y,line,9,MUTED)
            self.y+=14
        self.y+=4

    def figure(self,issue=False,height=250):
        q=self.doc["map"]
        d=self.d
        ratio=min(BODY/q["width"],height/q["height"])
        w,h=ratio*q["width"],ratio*q["height"]
        x,y=(W-w)/2,self.y
        d.box(L,y,BODY,h,"#eef2f7")
        d.image(self.folder/"quality"/("issues.png" if issue else "overview.png"),x,y,w,h)
        self.y+=h+9
        sampled=self.doc["scope"]=="sampled"
        if not issue and (empty:=p.empty_map_note(self.doc)):
            d.text(L,self.y,empty,8,MUTED)
        elif not issue:
            lo,hi=q["range"]
            d.text(L,self.y,p.fmt(lo,4),8,MUTED)
            dx=L+self.widths(p.fmt(lo,4),8)+7
            for i,rgb in enumerate(q["colors"] or []):
                color="#%02x%02x%02x"%tuple(rgb)
                d.box(dx+i*13,self.y+1,13.1,7,color)
            d.text(dx+13*len(q["colors"] or [])+6,self.y,p.fmt(hi,4)+" "+self.info["unit"],8,MUTED)
            d.text(L+247,self.y,"深灰无检核值 · 浅灰区外" if sampled else "深灰缺测 · 浅灰区外",8,MUTED)
        else:
            legend=p.sample_legend(self.doc)[0] if sampled else (
                ("#2d928a","有值"),("#f6b93e","风险"),("#c34743","缺测"),("#eef2f7","区外"))
            for i,(color,name) in enumerate(legend):
                d.box(L+i*57,self.y,9,9,color)
                d.text(L+i*57+14,self.y-1,name,8,MUTED)
        fraction,label=p.scale(self.doc)
        dx=W-L-59
        d.box(dx-w*fraction,self.y+7,w*fraction,1,INK)
        for end in (dx-w*fraction,dx-1):
            d.box(end,self.y+2,1,5,INK)
        d.text(dx+7,self.y,label,8,INK)
        self.y+=16
        d.text(L,self.y,p.caption(self.doc),8,MUTED)
        self.y+=25

    def overview(self):
        self.start()
        d,f=self.d,self.info
        d.text(L,self.y,f["name"]+"  /  "+f["tag"],10,ACCENT,True)
        self.y+=19
        for line in self.wrap(f["title"],BODY-10,22):
            d.text(L,self.y,line,22,INK,True)
            self.y+=30
        for line in self.wrap(f["grid"],BODY-8,10):
            d.text(L,self.y,line,10,MUTED)
            self.y+=14
        self.y+=11
        w=(BODY-16)/3
        for i,(k,v) in enumerate(f["cards"]):
            x=L+i*(w+8)
            d.box(x,self.y,w,63,PAPER)
            d.box(x,self.y,w,2,ACCENT)
            d.text(x+11,self.y+9,k,9,MUTED)
            size=min(17,17*(w-30)/max(1,self.widths(v,17)))
            if size<10 and " / " in v:
                first,last=v.split(" / ",1)
                for j,line in enumerate((first+" /",last)):
                    d.text(x+11,self.y+24+j*16,line,min(14,14*(w-30)/max(1,self.widths(line,14))),INK,True)
            else:
                d.text(x+11,self.y+26,v,size,INK,True)
        self.y+=76
        if note:=p.sampling_note(self.doc):
            self.note(note)
        self.figure(height=286)
        for i,(k,v) in enumerate(f["limits"]):
            x=L+i*BODY/4
            d.text(x,self.y,k,min(9,9*(BODY/4-6)/max(1,self.widths(k,9))),MUTED)
            size=min(11,11*(BODY/4-6)/max(1,self.widths(v,11)))
            d.text(x,self.y+16,v,size,INK if v!="未满足" else "#b03326",True)
        self.y+=48
        d.box(L,self.y,BODY,.7,RULE)
        self.y+=13
        for text in self.doc["limitations"]:
            self.note(text)
        self.note("月球参考半径 1,737,400 m。原始位置用零基行列记录，坐标取像元中心。")

    def section(self,s):
        """Keep table headings, short tables and their notes together."""
        d=self.d
        weights=s["weights"]
        widths=[BODY*a/sum(weights) for a in weights]
        font=8 if len(weights)>=8 else 8.8

        def measure(values):
            cells=[self.wrap(v,w-11,font) for v,w in zip(values,widths,strict=True)]
            return cells,max(map(len,cells))*12+7

        def row(measured,head=False,alternate=False):
            cells,height=measured
            if head or alternate:
                d.box(L,self.y,BODY,height,"#e6eff2" if head else "#f6f8fa")
            x=L
            for lines,w in zip(cells,widths):
                for j,line in enumerate(lines):
                    d.text(x+5,self.y+3+12*j,line,font,INK,head)
                x+=w
            self.y+=height
            d.box(L,self.y-.5,BODY,.5,RULE)

        heading=measure(s["head"])
        rows=[measure(r) for r in s["rows"]]
        after=4+(14*len(self.wrap(s["note"],BODY-16,9))+7 if s["note"] else 0)
        start=27+heading[1]
        total=start+sum(h for _,h in rows)+after
        # Prefer one page for a small section. Long tables repeat their
        # headings and reserve the last two rows with the explanatory note.
        self.space(total if total<=265 else start+sum(h for _,h in rows[:2]))
        self.heading(s["title"])
        row(heading,True)
        for i,entry in enumerate(rows):
            need=entry[1]
            if len(rows)-i<=2:
                tail=sum(h for _,h in rows[i:])+after
                if tail+start<=715:
                    need=tail
            if self.y+need>782:
                self.start()
                self.heading(s["title"]+" · 续")
                row(heading,True)
            row(entry,alternate=i%2)
        self.y+=4
        if s["note"]:
            self.note(s["note"])
        self.y+=12

    def draw(self):
        self.overview()
        if self.doc.get("issues"):
            self.start()
            sampled=self.doc["scope"]=="sampled"
            self.heading("检核点分布与风险" if sampled else "空间缺口与风险")
            for line in self.wrap(p.issue_note(self.doc),BODY-8,10):
                self.d.text(L,self.y,line,10,MUTED)
                self.y+=14
            self.y+=11
            self.figure(True,220)
            self.note(p.sample_legend(self.doc)[1] if sampled else
                      "缩略图按缺测、风险、有值的顺序显示。按原始格网计算连通区和面积，风险格可能正常成像。")
            rows=p.gap_rows(self.doc)
            if rows:
                self.section(p.section("无检核值区域" if sampled else "缺口定位",["编号","位置","格数","投影面积 / m²","行 / 列","标记"],
                    rows[:7],[.65,.72,1,1.4,1.15,2.45],"按面积显示前 7 个。见 quality/gaps.csv。打开本版成果，在全区缺口列表输入编号定位。"))
                self.section(p.gap_dimensions(self.doc,7))
        for record in p.details(self.doc):
            self.section(record)
        self.d.end_page()
        self.d.end()


def render(folder,doc):
    path=folder/"report.pdf"
    backend=engine()
    if not backend:
        raise ValueError("无法生成中文 PDF。请安装PyCairo 与中文字体，或取消 PDF 选项")
    with LOCK:
        Layout(folder,doc,Book(path) if backend=="reportlab" else Desktop(path)).draw()
    if path.stat().st_size<1000:
        raise ValueError("PDF 未能完整写出")
    with path.open("rb") as f:
        if f.read(5)!=b"%PDF-":
            raise ValueError("PDF 文件头不完整")
        f.seek(-128,2)
        if b"%%EOF" not in f.read():
            raise ValueError("PDF 尚未完整生成")

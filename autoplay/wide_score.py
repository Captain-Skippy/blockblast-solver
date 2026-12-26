"""Opt-in screen-only wide-score evidence. No device or controller imports.

Full numerals need independent OCR layouts and glyph evidence. Clipped numerals
need an accepted score interval, intact middle OCR, and a unique completion.
The interval is deliberately broad; it never predicts an exact award.
"""
import base64, json, math, re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import numpy as np
from PIL import Image

@dataclass
class ScoreReading:
    score: int
    source: str
    confidence: str
    evidence: dict = field(default_factory=dict)

@lru_cache(maxsize=1)
def templates():
    data=json.loads(Path(__file__).with_name('score_glyphs.json').read_text())
    return {d:[np.unpackbits(np.frombuffer(base64.b64decode(v['data']),dtype='uint8'))[:v['w']*v['h']].reshape(v['h'],v['w']).astype(bool) for v in vs] for d,vs in data['glyphs'].items()}

def glyph_options(glyph, clipped=None):
    """All visually plausible glyphs, never select the nearest ambiguous digit.

    Template height includes the common numeral baseline. Partial glyphs align
    at the intact side. Tiny remnants and incomplete vertical bands refuse.
    """
    height,width=glyph.shape
    if height<35 or width<8:return set()
    options=set()
    for digit,refs in templates().items():
        for ref in refs:
            full_width=round(ref.shape[1]*height/ref.shape[0])
            if clipped:
                if not .45*full_width<=width<=full_width+2:continue
            elif abs(full_width-width)>max(3,.05*full_width):continue
            scaled=np.array(Image.fromarray((ref*255).astype('uint8')).resize((full_width,height)))>=128
            if clipped=='left':scaled=scaled[:,-width:]
            elif clipped=='right':scaled=scaled[:,:width]
            elif scaled.shape[1]!=width:
                scaled=np.array(Image.fromarray((scaled*255).astype('uint8')).resize((width,height)))>=128
            if scaled.shape!=glyph.shape:continue
            # Symmetric difference normalized by foreground union tolerates only
            # small codec/threshold variation; all candidates below it survive.
            error=np.logical_xor(glyph,scaled).sum()/max(1,np.logical_or(glyph,scaled).sum())
            if error<=.10:options.add(digit);break
    return options

def unique_completion(options, lower, upper):
    """Enumerate bounded digit choices, refuse multiple possible full scores."""
    if not isinstance(lower,int) or not isinstance(upper,int) or lower<0 or upper<lower:return None
    if not 1<=len(options)<=15 or any(not x for x in options):return None
    found=[]
    def visit(prefix, i):
        if len(found)>1:return
        remaining=len(options)-i
        if prefix*10**remaining>upper or (prefix+1)*10**remaining-1<lower:return
        if not remaining:
            if lower<=prefix<=upper:found.append(prefix)
            return
        for digit in sorted(options[i]):
            if i==0 and len(options)>1 and digit=='0':continue
            visit(prefix*10+int(digit),i+1)
    visit(0,0)
    return found[0] if len(found)==1 else None

def continuity_bounds(previous, modeled_gain):
    """Match the existing broad continuity ceiling; missing history is no bound."""
    if not isinstance(previous,int) or previous<0:return None
    if not isinstance(modeled_gain,(int,float)) or not math.isfinite(modeled_gain) or modeled_gain<0:return None
    ceiling=max(1000000,math.ceil(.05*previous),math.ceil(10*modeled_gain))
    return previous,previous+ceiling

def masks(crop,layout):
    for threshold in (210,225,240):
        if layout=='best':
            yellow=(crop[...,0]>=threshold)&(crop[...,1]>140)&(crop[...,1]<245)&(crop[...,2]<110)
            magenta=(crop[...,0]>=threshold)&(crop[...,1]<140)&(crop[...,2]>180)
            yield 'best',threshold,yellow|magenta
        else:
            yield 'white',threshold,crop.min(axis=2)>=threshold
            # Record-score lime; exclude gold gem and sky independently of white.
            yield 'lime',threshold,(crop[...,0]>120)&(crop[...,1]>=threshold)&(crop[...,2]<140)&(crop[...,1].astype(int)>crop[...,0].astype(int)+15)

def segments(mask):
    # Limit glyph analysis to one coherent, vertically complete numeral band.
    ys=np.flatnonzero(mask.sum(axis=1)>10)
    if not len(ys) or ys[0]==0 or ys[-1]==mask.shape[0]-1:return None
    band=mask[ys[0]:ys[-1]+1]
    columns=band.sum(axis=0)>max(3,band.shape[0]*.07)
    edges=np.diff(np.r_[False,columns,False].astype(int))
    starts=np.flatnonzero(edges==1);ends=np.flatnonzero(edges==-1)
    if not len(starts) or np.any(ends-starts<5):return None
    return band,list(zip(starts.tolist(),ends.tolist()))

def ocr_votes(reader,mask,length,pad=30):
    xs=np.flatnonzero(mask.sum(axis=0)>3)
    if not len(xs):return None
    raw=np.pad(np.where(mask[:,xs[0]:xs[-1]+1],0,255).astype('uint8'),pad,constant_values=255)
    values=[]
    for psm in (7,8,13):
        text=reader.text(raw,psm=psm).strip()
        if re.fullmatch(r'\d{'+str(length)+r'}',text):values.append(text)
    winners=[v for v,n in Counter(values).items() if n>=2]
    return winners[0] if len(winners)==1 else None

def read_wide(reader,im,layout='game',bounds=None):
    a=reader.normalized(im)
    if layout=='game':crop=a[270:500,:]
    elif layout=='gameover':crop=a[950:1370,:]
    elif layout=='best':crop=a[145:260,153:850]
    else:raise ValueError('unknown score layout: '+layout)
    reads=[]
    for color,threshold,mask in masks(crop,layout):
        parsed=segments(mask)
        if parsed is None:continue
        band,boxes=parsed;n=len(boxes)
        if not 1<=n<=15:continue
        left=boxes[0][0]<4;right=boxes[-1][1]>crop.shape[1]-4
        if left or right:
            # Best is never a current score substitute. Fully lost glyphs,
            # >15 digits and unanchored/restarted gaps remain unavailable.
            if layout=='best' or bounds is None or n<10:continue
            # Both bounds must certify the same total digit count. Otherwise
            # wholly hidden endpoint glyphs could masquerade as a shorter score.
            if len(str(bounds[0]))!=n or len(str(bounds[1]))!=n:continue
            options=[]
            for i,(start,end) in enumerate(boxes):
                edge='left' if i==0 and left else 'right' if i==n-1 and right else None
                candidates=glyph_options(band[:,start:end],edge)
                options.append(candidates)
            i0=1 if left else 0;i1=n-1 if right else n
            middle=ocr_votes(reader,band[:,boxes[i0][0]:boxes[i1-1][1]],i1-i0)
            if middle is None:continue
            if any(digit not in options[i] for i,digit in enumerate(middle,i0)):continue
            for i,digit in enumerate(middle,i0):options[i]={digit}
            value=unique_completion(options,*bounds)
            if value is None:continue
            # Every visible end must retain >=45% of a template glyph. Entirely
            # lost digits also fail the anchored score/digit-count interval.
            reads.append((value,'continuity',color,threshold,dict(bounds=list(bounds),pattern=''.join(next(iter(v)) if len(v)==1 else '?' for v in options),visible_glyphs=n)))
        else:
            value=ocr_votes(reader,band,n,pad=10 if layout=='best' else 30)
            if value is None:continue
            # Large score glyphs get a second, segmentation-independent check.
            # Best header is a different font; its full source uses OCR votes.
            if layout!='best' and any(digit not in glyph_options(band[:,start:end]) for digit,(start,end) in zip(value,boxes)):continue
            reads.append((int(value),'full_width',color,threshold,dict(visible_glyphs=n)))
    # Each color/threshold has one vote. Conflicting valid candidates refuse.
    values={v[0] for v in reads}
    if len(values)!=1 or len({(v[2],v[3]) for v in reads})<2:return None
    value=values.pop();source='full_width' if any(v[1]=='full_width' for v in reads) else 'continuity'
    evidence=next(v[4] for v in reads if v[1]==source)
    evidence.update(layout=layout,masks=len(reads))
    return ScoreReading(value,source,'visual_consensus' if source=='full_width' else 'conditional_on_accepted_anchor_and_gain_bound',evidence)

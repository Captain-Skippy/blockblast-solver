"""Screen-only score observation and conservative combo calibration (no device code)."""
import io, os, re, shutil, subprocess, time, math
from pathlib import Path
from collections import Counter
from dataclasses import dataclass
import numpy as np
from PIL import Image

class OCRError(RuntimeError): pass
class UnsettledScore(OCRError): pass

def require_ocr():
    exe = os.environ.get('BB_TESSERACT') or shutil.which('tesseract')
    if not exe: raise OCRError('tesseract unavailable: set BB_TESSERACT or add tesseract to PATH; score observation cannot run')
    try:
        r = subprocess.run([exe, '--version'], capture_output=True, text=True, timeout=5, check=True)
        langs = subprocess.run([exe, '--list-langs'], capture_output=True, text=True, timeout=5, check=True)
        if 'eng' not in langs.stdout.splitlines():
            raise OCRError('tesseract English traineddata missing; score observation cannot run')
    except (OSError, subprocess.SubprocessError) as exc: raise OCRError(f'tesseract startup check failed: {exc}') from exc
    return exe, r.stdout.splitlines()[0]

class ScreenReader:
    def __init__(self, wide_scores=None):
        self.exe, self.version = require_ocr()
        self.wide_scores=(os.environ.get('BB_WIDE_SCORE_READER')=='1') if wide_scores is None else wide_scores
        self.last_score_reading=None
    def text(self, a, psm=7, digits=True, tsv=False):
        buf=io.BytesIO(); Image.fromarray(a).save(buf,format='PNG')
        cmd=[self.exe,'stdin','stdout','--psm',str(psm)]
        if digits: cmd+=['-c','tessedit_char_whitelist=0123456789']
        if tsv: cmd+=['tsv']
        try:
            r=subprocess.run(cmd,input=buf.getvalue(),capture_output=True,timeout=4,
                             env=dict(os.environ,OMP_THREAD_LIMIT='1'))
        except (OSError,subprocess.SubprocessError) as exc: raise OCRError(f'OCR execution failed: {exc}') from exc
        if r.returncode: raise OCRError(f'OCR rc={r.returncode}: {r.stderr.decode(errors="replace")[:300]}')
        return r.stdout.decode(errors='replace')
    @staticmethod
    def normalized(im):
        a=np.asarray(im)
        if a.shape[:2] != (2400,1080):
            a=np.asarray(Image.fromarray(a).resize((1080,2400)))
        return a
    def score(self, im, layout='game', bounds=None):
        if getattr(self,'wide_scores',False):
            from wide_score import read_wide
            self.last_score_reading=read_wide(self,im,layout,bounds)
            if self.last_score_reading is None:
                # Preserve the established small-score layouts. Never reinterpret
                # a clipped 10+ digit crop as a short score: legacy rejects edges
                # and mismatched independent glyph counts before accepting.
                small=self._legacy_score(im,layout)
                if small is not None and small<10**9:
                    from wide_score import ScoreReading
                    self.last_score_reading=ScoreReading(small,'full_width_legacy','threshold_consensus_legacy',{'layout':layout})
            return self.last_score_reading.score if self.last_score_reading else None
        return self._legacy_score(im,layout)
    def _legacy_score(self, im, layout='game'):
        a=self.normalized(im)
        if layout=='best':crop=a[145:260,150:980]
        elif layout=='game':crop=a[270:500,:]  # true screen edges, not artificial20px crop edges
        elif layout=='gameover':crop=a[950:1370,20:1060]
        else:raise ValueError('unknown score layout: '+layout)
        # Multiple thresholds: gem/background excluded; reject disagreement rather than invent digits.
        reads=[]
        for threshold in (210,225,240):
            if layout=='best':
                m=(crop[...,0]>=threshold)&(crop[...,1]>140)&(crop[...,1]<245)&(crop[...,2]<110)
            else:m=crop.min(axis=2)>=threshold
            # A numeral clipped by the crop/screen cannot be repaired honestly.
            if m[:,:4].sum()>10 or m[:,-4:].sum()>10:continue
            raw=np.where(m,0,255).astype('uint8')
            columns=m.sum(axis=0)>10
            edges=np.diff(np.r_[False,columns,False].astype(int))
            starts=np.flatnonzero(edges==1);ends=np.flatnonzero(edges==-1)
            glyphs=sum(end-start>=5 for start,end in zip(starts,ends))
            line=None
            for pad in (40,0):
                t=self.text(np.pad(raw,pad,constant_values=255)).strip()
                if re.fullmatch(r'\d{1,12}',t) and (not glyphs or len(t)==glyphs):
                    line=t;break
            if layout=='game':
                # Line segmentation can turn a clean leading9 into2. Two raw
                # word/line layouts can agree on the intact glyph when PSM7
                # disagrees. Each layout has one vote, not one per padding.
                values=[line] if line is not None else []
                for psm in (8,13):
                    t=self.text(raw,psm=psm).strip()
                    if re.fullmatch(r'\d{1,12}',t) and (not glyphs or len(t)==glyphs):values.append(t)
                common=Counter(values).most_common(1)
                if common and common[0][1]>=2:reads.append(int(common[0][0]))
            elif line is not None:reads.append(int(line))
        common=Counter(reads).most_common(1)
        return common[0][0] if common and common[0][1]>=2 else None
    def combo(self, im):
        a=self.normalized(im)[700:1510,:]
        white=(a[...,0]>205)&(a[...,1]>225)&(a[...,2]>235)
        lime=(a[...,0]>175)&(a[...,1]>230)&(a[...,2]>100)&(a[...,2]<225)
        cyan=(a[...,0]>100)&(a[...,1]>190)&(a[...,2]>220)
        yellow=(a[...,0]>225)&(a[...,1]>185)&(a[...,2]<115)
        # Keep the word Combo; score popups and praise must never count as a combo.
        balanced=(a.min(axis=2)>205)&((a.max(axis=2).astype(int)-a.min(axis=2))<45)
        words=[]
        for mask in (white|cyan|lime,balanced):
            text=self.text(np.where(mask,0,255).astype('uint8'),11,False,True)
            for line in text.splitlines()[1:]:
                p=line.split('\t')
                if len(p)==12 and p[11].strip():
                    words.append(dict(text=p[11],x=int(p[6]),y=int(p[7]),w=int(p[8]),h=int(p[9]),conf=float(p[10])))
        for w in words:
            letters=re.sub('[^a-z]','',w['text'].lower())
            literal=letters=='combo' and w['conf']>=70
            # Known outline/sparkle substitutions, still require a recognisable word,
            # two independent complete digit reads and later temporal confirmation.
            fuzzy=bool(re.fullmatch(r'co[mrn][blp]o',letters)) and w['conf']>=30 and w['w']>=150
            if literal or fuzzy:
                y0=max(0,w['y']-60); y1=min(a.shape[0],w['y']+w['h']+70)
                x0=w['x']+w['w']+15
                digit=a[y0:y1,x0:]
                values=[]
                for rt,gt,bt in ((225,185,115),(235,210,70)):
                    m=(digit[...,0]>rt)&(digit[...,1]>gt)&(digit[...,2]<bt)
                    # Sliding labels can lose suffix digits; edge contact means reject.
                    if not m.any() or m[:,-10:].any(): continue
                    t=self.text(np.where(m,0,255).astype('uint8')).strip()
                    if re.fullmatch(r'\d{1,7}',t):values.append(int(t)+1)
                if len(values)==2 and values[0]==values[1]:return values[0]

        return None

@dataclass
class Settled:
    score:int
    combo:int|None
    sequence:int
    received_at:float
    seconds:float
    reads:list
    source:str|None=None
    confidence:str|None=None
    evidence:dict|None=None

class StableValues:
    def __init__(self,min_span=.25): self.value=None; self.since=None; self.count=0; self.min_span=min_span
    def add(self,value,at):
        if value is None: self.value=None; self.since=None; self.count=0; return None
        if value!=self.value: self.value=value; self.since=at; self.count=1; return None
        self.count+=1
        return value if self.count>=2 and at-self.since>=self.min_span else None

def read_settled(video,reader,after_input=0,timeout=7,layout='game',save=None,score_bounds=None):
    """Caller holds input still. Never certify the plateau inside the ~2s rolling animation."""
    started=time.monotonic(); deadline=started+timeout; seq=0; stable=StableValues(); combos=StableValues(.12)
    combo=None; reads=[]; last_frame=None
    while time.monotonic()<deadline:
        try:
            f=video.get(after_sequence=seq,timeout=min(1,max(.05,deadline-time.monotonic())))
        except TimeoutError as exc:
            raise UnsettledScore(f'fresh frame unavailable: {exc}') from exc
        seq=f.sequence; last_frame=f; a=f.array()
        # Early frames retain the Combo label; settled score frames usually do not.
        if combo is None and f.received_at-after_input<2.3:
            c=reader.combo(a); confirmed=combos.add(c,f.received_at)
            if confirmed is not None:
                combo=confirmed
                if save: f.image().save(Path(save).with_suffix('.combo.png'))
        if f.received_at-after_input<2.3:
            time.sleep(.12); continue
        v=reader.score(a,layout,bounds=score_bounds) if score_bounds is not None else reader.score(a,layout)
        reads.append([seq,f.received_at,v])
        found=stable.add(v,f.received_at)
        if found is not None:
            if save: f.image().save(save)
            evidence=getattr(reader,"last_score_reading",None)
            return Settled(found,combo,seq,f.received_at,time.monotonic()-started,reads,
                           evidence.source if evidence else None,evidence.confidence if evidence else None,
                           evidence.evidence if evidence else None)
        time.sleep(.15)
    if save and last_frame: last_frame.image().save(save)
    raise UnsettledScore(f'no settled score within {timeout}s; reads={reads[-8:]}')

def score_rejection(previous,current,modeled_gain):
    """Reject decreased scores and isolated prefix-scale jumps before fitting.

    A generous ceiling allows5% of the saved total or10 times all accumulated
    model awards (minimum1M). A larger read needs a stopped-state audit; it must
    never become a new anchor or calibrate C. No leading-digit freeze at a real
    decimal boundary, and downward combo corrections remain observable.
    """
    gain=current-previous
    if gain<0:return 'score decreased'
    ceiling=max(1000000,.05*previous,10*max(0,modeled_gain))
    if gain>ceiling:return 'score jump exceeds continuity ceiling'
    return None

def accepted_receipt(observed,monitor,tray,modeled_score):
    if observed.get('rejected'):return None
    return dict(accepted=True,ratio=monitor.ratio,ratio_bounds=monitor.ratio_bounds,
                divergences=monitor.divergences,tray=tray,score=observed['score'],modeled_score=modeled_score,score_source=observed.get('score_source'),score_confidence=observed.get('score_confidence'))

def latest_accepted(path):
    """Last accepted native observation in a bounded log tail, no live service."""
    if not path.exists():return None
    with path.open('rb') as f:
        size=f.seek(0,2);f.seek(max(0,size-2000000));raw=f.read()
    for line in reversed(raw.splitlines()):
        try:e=__import__('json').loads(line)
        except (ValueError,UnicodeDecodeError):continue
        if e.get('kind')=='score_observation' and not e.get('rejected'):return e
    return None

class ScoreMonitor:
    """Fit per-game multiplier and constant combo offset from aligned clear awards.

    High-C arithmetic is linear: line bonus=ratio*(model_bonus + offset*20W).
    Ceil-before-tier gives <2 points/clear rounding error. Require a unique or tightly bounded
    compatible combo offset across >=3 independent windows, never choose a
    convenient ratio from a single interval. Board uncertainty invalidates a window.
    """
    def __init__(self):
        self.anchor=None; self.anchor_independent=True; self.anchor_label=None; self.bonus=0; self.base=0; self.coeff=0; self.clears=0
        self.valid=True; self.high=True; self.windows=[]; self.ratio=None; self.ratio_bounds=None; self.fit_source=None; self.fit_bounds=None; self.fit_conflict=False; self.candidate_resets=0; self.divergences=0
    def record(self,cells,lines,perfect,combo,delta,round_no):
        base=cells+(300 if perfect and round_no>5 else 0)
        self.base+=base; self.bonus+=delta-base; self.clears+=bool(lines)
        self.coeff+=20*(1 if lines==1 else lines*(lines-1)) if lines else 0
        if lines and combo<=10:self.high=False
    def invalidate(self): self.valid=False
    def reset_interval(self):
        self.bonus=0; self.base=0; self.coeff=0; self.clears=0; self.valid=True; self.high=True
    def resume_anchor(self, accepted):
        self.anchor=(accepted['score'],accepted['tray'])
        self.anchor_independent=accepted.get('score_source')!='continuity'
        # Unobserved moves before restart lack an aligned geometry window.
        self.invalidate()
    def read_bounds(self, extra_gain=0):
        from wide_score import continuity_bounds
        if self.anchor is None or extra_gain is None:return None
        return continuity_bounds(self.anchor[0],self.bonus+self.base+extra_gain)
    def observe(self,score,tray,combo,label=None,independent=True):
        result=dict(score=score,tray=tray,model_combo=combo,divergence=False,calibration=None)
        if self.anchor is not None:
            old_score,old_tray=self.anchor
            gain=score-old_score; result.update(real_increment=gain,trays=tray-old_tray,
                model_increment=self.bonus+self.base,base=self.base,bonus=self.bonus,W=self.coeff/20,
                valid=self.valid,high=self.high,ratio=self.ratio)
            rejection=score_rejection(old_score,score,self.bonus+self.base)
            if rejection:
                result['rejected']=rejection; return result
            tolerance=2*self.clears+2
            result['raw_increment_disagrees']=abs(gain-(self.bonus+self.base))>max(tolerance+2,.015*max(gain,self.bonus+self.base))
            if self.ratio is not None and self.coeff:
                predicted=self.ratio*self.bonus+self.base
                result['predicted_increment']=predicted
                if abs(gain-predicted)>max(tolerance+2,.015*max(gain,predicted)):
                    result['divergence']=True;self.divergences+=1
                    result['divergence_cause']='uncertain_execution_or_geometry' if not self.valid else 'combo_multiplier_or_geometry_unresolved'
            if independent and self.anchor_independent and self.valid and self.coeff and self.high:
                w=dict(label_offset=(label-combo if label is not None and self.anchor_label==label-combo else None),y=gain-self.base,b=self.bonus,a=self.coeff,tolerance=2*self.clears+2,
                       tray=tray,combo=combo)
                self.windows.append(w); self.windows=self.windows[-256:]
                resets_before=self.candidate_resets
                fit=self.fit()
                if self.candidate_resets>resets_before:
                    result['candidate_resets']=self.candidate_resets-resets_before
                    result['candidate_reset_reason']='incompatible real/model relation; combo, multiplier or geometry changed'
                if fit:
                    offset,ratio=fit
                    if self.ratio is None or offset:
                        result['calibration']=dict(offset=offset,combo=combo+offset,ratio=ratio,
                                                   windows=len(self.windows),source=self.fit_source or 'aligned_score_fit',
                                                   combo_interval=([combo+x for x in self.fit_bounds] if self.fit_bounds else [combo+offset,combo+offset]))
                        if offset and not result['divergence']:
                            result['divergence']=True; self.divergences+=1
                        self.ratio=ratio; self.windows=[]
            elif not independent or not self.anchor_independent:
                result['excluded']='continuity-derived score endpoint; no independent calibration'
                result['valid_windows_retained']=len(self.windows)
            elif not self.valid:
                result['excluded']='board/input/re-entry uncertainty'
                result['valid_windows_retained']=len(self.windows)
        self.anchor_label=label-combo if label is not None else None
        self.anchor=(score,tray); self.anchor_independent=independent; self.reset_interval(); result['divergences_total']=self.divergences
        return result
    def fit(self):
        while True:
            self.fit_conflict=False
            result=self._fit()
            if result is not None or not self.fit_conflict:return result
            if not self.windows:return None
            self.windows.pop(0);self.candidate_resets+=1

    def _fit(self):
        if len(self.windows)<(2 if self.ratio_bounds else 3):return None
        ws=self.windows; mat=np.array([[w['b'],w['a']] for w in ws],float); ys=np.array([w['y'] for w in ws],float)
        if self.ratio_bounds is None and np.linalg.matrix_rank(mat)<2:return None
        # Round23: labels can slide/scale to repeated complete-looking suffixes.
        # They remain diagnostics. Only independent aligned score windows may
        # identify combo and multiplier; never bootstrap from label offsets.
        if self.ratio_bounds is not None:
            low=-10**9;high=10**9
            for w in ws[-2:]:
                lower=((w['y']-w['tolerance'])/self.ratio_bounds[1]-w['b'])/w['a']
                upper=(w['y']/self.ratio_bounds[0]-w['b'])/w['a']
                low=max(low,math.ceil(lower-1e-8));high=min(high,math.floor(upper+1e-8))
            if low>high:
                self.fit_conflict=True;return None
            if any(w['combo']+low<=10 for w in ws[-2:]):return None
            if high-low>max(12,.005*(ws[-1]['combo']+(low+high)/2)):return None
            offset=0 if low<=0<=high else round((low+high)/2)
            if offset and abs(offset)<20 and low!=high:return None
            self.fit_bounds=(low,high)
            self.fit_source='two_score_windows_known_multiplier' if low==high else 'two_score_windows_bounded_combo'
            return offset,self.ratio
        # Every pair bounds slope, so the candidate range is not an arbitrary search radius.
        lower_r,upper_r=.1,10.
        for left in ws:
            for right in ws:
                xl=left['b']/left['a'];xr=right['b']/right['a']
                if xr<=xl+1e-10:continue
                lower_r=max(lower_r,((right['y']-right['tolerance'])/right['a']-left['y']/left['a'])/(xr-xl))
                upper_r=min(upper_r,(right['y']/right['a']-(left['y']-left['tolerance'])/left['a'])/(xr-xl))
        if lower_r>upper_r or lower_r<=0:
            self.fit_conflict=True;return None
        low=math.ceil(max((w['y']-w['tolerance'])/(w['a']*upper_r)-w['b']/w['a'] for w in ws)-1e-8)
        high=math.floor(min(w['y']/(w['a']*lower_r)-w['b']/w['a'] for w in ws)+1e-8)
        if low>high or high-low>max(12,.005*(ws[-1]['combo']+(low+high)/2)):return None
        candidates=[]
        for offset in range(low,high+1):
            if any(w['combo']+offset<=10 for w in ws):continue
            lo,hi=lower_r,upper_r
            for w in ws:
                b=w['b']+offset*w['a']
                if b<=0:break
                lo=max(lo,(w['y']-w['tolerance'])/b);hi=min(hi,w['y']/b)
            else:
                if lo<=hi:candidates.append((offset,(lo+hi)/2,lo,hi))
        if candidates:
            chosen=next((v for v in candidates if v[0]==0),candidates[len(candidates)//2])
            offset,ratio,lo,hi=chosen
            if offset and abs(offset)<20 and len(candidates)>1:return None
            self.ratio_bounds=(lo,hi) if len(candidates)==1 else (lower_r,upper_r)
            self.fit_bounds=(candidates[0][0],candidates[-1][0])
            self.fit_source='unique_integer_score_fit' if len(candidates)==1 else 'bounded_combo_score_fit'
            return offset,ratio
        return None


def recalibrate(state,combo):
    """Only controller bookkeeping; preserve debt, map valid remembered C by same offset."""
    offset=combo-state['combo'];out=dict(state,combo=combo)
    if out['remembered']:out['remembered']=max(0,out['remembered']+offset)
    return out

"""Screen-only restart evidence. Never complete hidden digits from Best or model.

A score label can lose entire endpoint digits, leaving ten intact interior
numerals. Its visible ink and position are an identity, not a numeric score.
"""
import base64
from functools import lru_cache
import numpy as np
from wide_score import glyph_options as _glyph_options, read_wide, templates


from collections import OrderedDict
import hashlib
from score_observation import ScreenReader

class RestartReader(ScreenReader):
    """Exact-pixel OCR memoization; capture freshness is never cached.

    Reset before each restart transaction. Distinct pixels, shapes or OCR modes
    always get independent entries. The two direct screen captures still occur.
    """
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self._restart_text=OrderedDict()
    def clear_restart_cache(self):
        self._restart_text.clear()
    def text(self,im,psm=7,digits=True,tsv=False):
        key=(im.shape,im.dtype.str,hashlib.sha256(im.tobytes()).digest(),psm,digits,tsv)
        if key in self._restart_text:
            self._restart_text.move_to_end(key);return self._restart_text[key]
        value=super().text(im,psm=psm,digits=digits,tsv=tsv)
        self._restart_text[key]=value
        if len(self._restart_text)>1024:self._restart_text.popitem(last=False)
        return value


@lru_cache(maxsize=8192)
def _cached_glyph(height,width,packed):
    mask=np.unpackbits(np.frombuffer(packed,dtype='uint8'))[:height*width].reshape(height,width).astype(bool)
    return frozenset(_glyph_options(mask))


def glyph_options(mask):
    return _cached_glyph(*mask.shape,np.packbits(mask).tobytes())


def palette_masks(crop):
    """Binarize around observed foreground colors, including narrow white cores.

    Bin medians retain the actual ink color; fixed RGB bin centers can merge a
    warm gem highlight into cool white numerals. No skin color list is needed.
    """
    flat=crop.reshape(-1,3);bins=flat//16
    colors,count=np.unique(bins,axis=0,return_counts=True)
    rgb=crop.astype('int16')
    for bin_color in colors[np.argsort(count)[-12:]]:
        selected=np.all(bins==bin_color,axis=1)
        observed=np.median(flat[selected],axis=0).astype('int16')
        for color in (bin_color.astype('int16')*16+8,observed):
            distance=np.max(abs(rgb-color),axis=2)
            for radius in (3,5,8,12,24,36,48,64):
                yield 1000+radius,distance<=radius


def visible_score(reader, im):
    """Recognize the visible sequence, retaining clipped fragments and native position.

    Direct screenshots can differ at antialiased edges with a different theme.
    Digits/positions must match exactly; ink comparison permits only one-pixel
    edge tint changes. Four capture-border pixels are excluded on both sides.
    """
    crop = reader.normalized(im)[270:500]
    candidates = []
    rgb = crop.astype('int16')
    masks=[]
    # Keep established masks first for exact historical pair compatibility.
    for threshold in (240,225,210,190,170,150):
        white=(rgb.min(2)>=threshold)&(np.ptp(rgb,axis=2)<25)
        lime=((rgb[...,0]>120)&(rgb[...,1]>=threshold)&(rgb[...,2]<140)&(rgb[...,1]>rgb[...,0]+15))
        masks.extend([(threshold,white),(threshold,lime)])
    masks.extend(palette_masks(crop))
    for threshold,mask in masks:
        mask[:,:4] = False;mask[:,-4:] = False
        ys = np.flatnonzero(mask.sum(1) > 10)
        if len(ys):
            runs=np.split(ys,np.flatnonzero(np.diff(ys)>1)+1)
            ys=max(runs,key=len)  # isolated gem sparkles are not numeral rows
        if not len(ys) or not 70 <= ys[-1]-ys[0]+1 <= 190:
            continue
        band = mask[ys[0]:ys[-1]+1]
        columns = band.sum(0) > max(3,band.shape[0]*.07)
        edges = np.diff(np.r_[False,columns,False].astype(int))
        boxes = list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)))
        if not 1 <= len(boxes) <= 15:
            continue
        if any(not 8 <= c-b <= 40 for (_,b),(c,_) in zip(boxes,boxes[1:])):
            continue
        glyphs = [];full = []
        for i,(x,y) in enumerate(boxes):
            options = glyph_options(band[:,x:y])
            if len(options) == 1:
                digit = next(iter(options));full.append(i)
            elif (i == 0 and x <= 8) or (i == len(boxes)-1 and y >= 1072):
                # A fragment stays observed ink, never a guessed numeral.
                digit = None
            else:
                break
            glyphs.append(dict(x=[int(x),int(y)], digit=digit))
        else:
            if not full or full != list(range(full[0],full[-1]+1)):
                continue
            # Fragments need a substantial intact interior. Tiny score-zero
            # labels still require a complete independently read numeral.
            if len(full) != len(boxes) and len(full) < 6:
                continue
            digits = ''.join(glyphs[i]['digit'] for i in full)
            body = band.copy()
            body[:,:boxes[full[0]][0]] = False
            body[:,boxes[full[-1]][1]:] = False
            candidates.append(dict(body=body,digits=digits,threshold=threshold,
                y=[int(ys[0])+270,int(ys[-1])+271], glyphs=glyphs,
                shape=list(band.shape), ink=base64.b64encode(np.packbits(band).tobytes()).decode()))
        # Two independent thresholds must agree on the ordered visible digits.
        # Their edge boxes can differ by a pixel; the selected fixed threshold's
        # boxes are retained and later compared exactly between observations.
    if len(candidates) < 2:
        return None
    # Confirm each proposed visible sequence before treating it as evidence.
    # A very thin color mask can suggest a wrong template glyph; OCR must agree.
    groups={}
    for row in candidates:
        groups.setdefault(tuple(g['digit']for g in row['glyphs']),[]).append(row)
    accepted=[]
    for sequence,rows in groups.items():
        proved=[]
        for row in rows:
            body=row.pop('body');digits=row.pop('digits')
            layouts=(7,8,10,13)if len(digits)==1 else(7,8,13)
            raw=np.pad(np.where(body,0,255).astype('uint8'),30,constant_values=255)
            votes=[reader.text(raw,psm=psm).strip()for psm in layouts]
            if votes.count(digits)<2:
                xs=np.flatnonzero(body.sum(0)>3)
                tight=np.pad(np.where(body[:,xs[0]:xs[-1]+1],0,255).astype('uint8'),30,constant_values=255)
                votes=[reader.text(tight,psm=psm).strip()for psm in layouts]
            if votes.count(digits)>=2:
                proved.append(row)
                if len({v['threshold']for v in proved})>=2:
                    accepted.extend(proved);break
    if not accepted:return None
    size=max(len(row['glyphs'])for row in accepted)
    accepted=[row for row in accepted if len(row['glyphs'])==size]
    intact=max(sum(g['digit']is not None for g in row['glyphs'])for row in accepted)
    accepted=[row for row in accepted if sum(g['digit']is not None for g in row['glyphs'])==intact]
    if len({tuple(g['digit']for g in row['glyphs'])for row in accepted})!=1:return None
    return accepted[0]


def restart_best(reader, im):
    """Fully visible header selected from the rendered palette, on any skin.

    Old yellow/magenta masks remain the first reader. A missing color mask is
    not evidence of a missing Best, nor evidence that current equals Best.
    """
    standard = read_wide(reader,im,'best')
    if standard is not None:
        return standard
    from wide_score import segments, ScoreReading, ocr_votes
    crop = reader.normalized(im)[145:260,153:850]
    readings = []
    votes_cache={}
    def votes(band,count,pad):
        key=(band.shape,np.packbits(band).tobytes(),count,pad)
        if key not in votes_cache:votes_cache[key]=ocr_votes(reader,band,count,pad=pad)
        return votes_cache[key]
    masks=[(t,crop.min(2)>=t)for t in (150,170,190,210,225,240)]
    masks.extend(palette_masks(crop))
    for threshold,mask in masks:
        parsed = segments(mask)
        if parsed is None:
            continue
        band,boxes = parsed
        if not (1 <= len(boxes) <= 15 and 35 <= band.shape[0] <= 70):
            continue
        if boxes[0][0] < 4 or boxes[-1][1] > crop.shape[1]-4:
            continue
        options=[glyph_options(band[:,x:y])for x,y in boxes]
        value = votes(band,len(boxes),10)
        if value is None and sum(len(o)==1 for o in options)>=max(1,(len(boxes)+1)//2):
            # Tesseract 5.5.2 can add a leading 1 with the ten-pixel pad.
            # A second whitespace layout must still have two agreeing OCR modes.
            value=votes(band,len(boxes),30)
        if value is not None:
            if any(o and d not in o for d,o in zip(value,options)):continue
            certified=sum(d in o for d,o in zip(value,options))
            readings.append((int(value),threshold,len(boxes),np.packbits(mask).tobytes(),certified,tuple(next(iter(o))if len(o)==1 else None for o in options)))
    if not readings:return None
    count=max(row[2]for row in readings)
    readings=[row for row in readings if row[2]==count]
    values = {row[0]for row in readings}
    if len(values)>1:
        quality=max(row[4]for row in readings)
        if quality<max(1,(count+1)//2):return None
        strong=[row for row in readings if row[4]==quality]
        constraints=[]
        for i in range(count):
            digits={row[5][i]for row in strong if row[5][i]is not None}
            if len(digits)>1:return None
            constraints.append(next(iter(digits))if digits else None)
        # Resolve a competing OCR value only when independently observed glyphs
        # contradict it. Differences confined to unknown glyphs still hold.
        values={value for value in values if all(d is None or str(value).zfill(count)[i]==d
                                                for i,d in enumerate(constraints))}
        if len(values)!=1:return None
        readings=[row for row in readings if row[0]in values]
    if len(values) != 1 or (len({row[1]for row in readings})<2 and len({row[3]for row in readings})<2):
        return None
    return ScoreReading(values.pop(),'full_width','palette_header_consensus',
                        dict(layout='best',masks=len(readings)))


def score_identity(reader, im, current_reader):
    best = restart_best(reader,im)
    if best is None or best.source != 'full_width':
        return None
    visible = visible_score(reader,im)
    if visible is None:
        return None
    glyphs = visible['glyphs']
    digits = ''.join(g['digit'] or '?' for g in glyphs)
    # Entire endpoint digits can be absent without touching a screen edge.
    # Example: 241257594864 renders the intact interior 4125759486. Do not
    # call that ten-digit interior the current numeric score. Certify absence
    # of hidden digits by Best's count, or by whitespace wider than an entire
    # font glyph plus its inter-glyph gap on BOTH sides.
    if len(glyphs) > len(str(best.score)):
        return None
    count_bound = len(glyphs) == len(str(best.score))
    clearance = max(round(ref.shape[1]*visible['shape'][0]/ref.shape[0])
                    for refs in templates().values() for ref in refs) + 40
    whitespace = glyphs[0]['x'][0] > clearance and 1080-glyphs[-1]['x'][1] > clearance
    current = None
    proof = dict(source='visible_identity_only',hidden_digits='not_inferred')
    if count_bound or whitespace:
        current = current_reader(reader,im)
        if current is not None:
            proof = dict(reader.restart_score_evidence)
        elif '?' not in digits:
            # This lower-contrast full label already has independent OCR and
            # glyph consensus at two thresholds; the old reader may be too bright.
            current = int(digits)
            proof = dict(source='full_width',visibility='best_count' if count_bound else 'clear_margins')
    if current is not None:
        if current > best.score or ('?' not in digits and
                (current != int(digits) or (len(digits) > 1 and digits[0] == '0'))):
            return None
    return dict(score=current,score_proof=proof,
                score_identity=dict(best=best.score,visible=visible))


def _ink(row):
    shape = row['shape']
    if len(shape) != 2 or not 70 <= shape[0] <= 190 or shape[1] != 1080:
        raise ValueError('invalid visible score mask shape')
    raw = np.unpackbits(np.frombuffer(base64.b64decode(row['ink'],validate=True),dtype='uint8'))
    if len(raw) != ((shape[0]*shape[1]+7)//8)*8:
        raise ValueError('invalid visible score mask length')
    return raw[:shape[0]*shape[1]].reshape(shape).astype(bool)


GEM_X = (410, 670)
GEM_STRAY = 12


def same_visible(a,b):
    # Binarization settings are evidence metadata. Native glyphs and ink below
    # determine identity, so changing a text color cannot itself change the key.
    if any(a[k] != b[k] for k in ('y','shape')):
        return False
    if [g['digit'] for g in a['glyphs']] != [g['digit'] for g in b['glyphs']]:
        return False
    x,y = _ink(a),_ink(b)
    union = np.count_nonzero(x|y)
    if not union or np.count_nonzero(x^y) > .005*union:
        return False
    def dilate(m):
        p = np.pad(m,1)
        return np.logical_or.reduce([p[j:j+m.shape[0],i:i+m.shape[1]]
                                     for j in range(3) for i in range(3)])
    stray = (x & ~dilate(y)) | (y & ~dilate(x))
    # The pulsing gem behind the label's centre (x ~410-670) adds or drops a few
    # isolated glow pixels between captures of a still screen (pink skin, game 44,
    # Oct 24: 1-4 pixels at x 482-608). Tolerate at most GEM_STRAY of them there;
    # anywhere else one stray pixel still refuses. Digits, the 0.5% XOR bound and
    # the per-glyph zero-shift alignment below stay exact.
    if np.any(stray[:, :GEM_X[0]]) or np.any(stray[:, GEM_X[1]:]) or np.count_nonzero(stray) > GEM_STRAY:
        return False
    # Native pixel POSITION is proved by the ink's best integer alignment,
    # not a threshold bounding box (its last column can change with tint).
    # Every intact glyph must fit strictly best at ZERO horizontal movement.
    # A one-pixel glyph/label shift has a better nonzero alignment and refuses.
    for ga,gb in zip(a['glyphs'],b['glyphs']):
        if ga['digit'] is None:
            continue  # clipped ink is checked above; intact interior locates label
        lo = max(4,min(ga['x'][0],gb['x'][0])-3)
        hi = min(1076,max(ga['x'][1],gb['x'][1])+3)
        xx,yy = x[:,lo:hi],y[:,lo:hi]
        padded = np.pad(yy,((0,0),(2,2)))
        errors = [np.count_nonzero(xx ^ padded[:,2+shift:2+shift+yy.shape[1]])
                  for shift in (-2,-1,0,1,2)]
        if errors[2] >= min(errors[:2]+errors[3:]):
            return False
    return True


def same_scene(a,b):
    """Exact native board/tray, Best, available current value, and visible label."""
    try:
        if any(a[k] != b[k] for k in ('kind','board','pieces','score','score_proof')):
            return False
        aa,bb = a['score_identity'],b['score_identity']
        return aa['best'] == bb['best'] and same_visible(aa['visible'],bb['visible'])
    except (KeyError,TypeError,ValueError):
        return False

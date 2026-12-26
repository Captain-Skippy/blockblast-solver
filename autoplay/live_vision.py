"""Selected read-only recognition/coordinate functions from archive/block-blast; no retired player."""
import dataclasses
import os
import numpy as np
FULL=(1<<64)-1
ROWS=[255 << (8*i) for i in range(8)]
COLS=[0x0101010101010101 << i for i in range(8)]

class RecognitionError(Exception): pass

@dataclasses.dataclass(frozen=True)
class Piece:
    slot: int
    cells: tuple
    cx: float
    cy: float
    width: int
    height: int
    def identity(self): return self.slot,self.cells
    def as_dict(self): return dataclasses.asdict(self)

def decode_board_legacy(im):
    if im.shape!=(2400,1080,3): raise RecognitionError('unexpected screen dimensions')
    # The gutter is untouched by sprites, but is darker than empty white cells.
    reference=np.median(im[610:1500:120,61:64],axis=(0,1)).astype(float)
    outside=np.median(im[610:1500:120,15:30],axis=(0,1)).astype(float)
    if (np.max(np.abs(reference-[214,219,230]))<=8 and
            np.max(np.abs(outside-[247,251,255]))<=8):
        # Verified white theme after an all-clear. Use its empty face color,
        # never a majority of board cells (which may be occupied).
        reference=np.array([255,253,255],dtype=float)
    if (np.max(np.abs(reference-[110.5,155,117]))<=8 and outside[1]>outside[0]+20 and outside[1]>outside[2]+20):
        reference=np.array([175.5,212,174],dtype=float)
    # Split board axes into cell/within-cell coordinates without resampling.
    cells=im[580:1540,60:1020].reshape(8,120,8,120,3).transpose(0,2,1,3,4)
    faces=np.median(cells[:,:,48:68,48:68],axis=(2,3))
    distances=np.max(np.abs(faces-reference),axis=2)
    if np.any((distances>30)&(distances<50)):raise RecognitionError('ambiguous board cell color')
    result=sum(1<<int(index) for index in np.flatnonzero(distances.reshape(-1)>=50))
    if any(result&m==m for m in ROWS+COLS):
        raise RecognitionError('line-clear animation or non-board screen')
    return result

def decode_board(im):
    try:return decode_board_legacy(im)
    except RecognitionError:
        from live_bevel import decode_board as bevel_board, VisionError
        try:return bevel_board(im)
        except VisionError as exc:raise RecognitionError(str(exc)) from exc

def tray_mask(tile,background,require_bright=True):
    # Evaluate contrast through channel bounds without a float RGB copy.
    # Brown block faces differ by only 30-40 levels from their tan tray.
    mask=np.zeros(tile.shape[:2],dtype=bool)
    bright=np.zeros(tile.shape[:2],dtype=bool)
    threshold=30 if np.max(np.abs(background-[158,112,75]))<=12 else 45
    for channel in range(3):
        values=tile[:,:,channel]
        mask|=(values>background[channel]+threshold)|(values<background[channel]-threshold)
        bright|=values>150
    if require_bright:mask&=bright
    return mask

def validate_tray_geometry(im,slot,cells,width,height):
    # Shadows shift segmented bounds, so prove full-size cells at the fixed
    # tray grid. A shrinking five-cell bar can otherwise round to three cells.
    centers=[(225+315*slot+(2*x-width+1)*27,
              1818+(2*y-height+1)*27) for x,y in cells]
    def sample(top,bottom,left,right):
        return np.median(np.stack([im[y+top:y+bottom,x+left:x+right]
                                   for x,y in centers]),axis=(1,2))
    center=sample(-5,5,-5,5)
    top=sample(-23,-19,-8,8)
    bottom=sample(19,23,-8,8)
    if not np.all((np.mean(top-bottom,axis=1)>=25) &
                  (np.mean(top-center,axis=1)>=8) &
                  (np.mean(center-bottom,axis=1)>=8)):
        raise RecognitionError('tray cells are not full-size settled blocks')

def decode_tray_piece(im,slot,left,tile,background,dark=False,tight=False):
    mask=tray_mask(tile,background,require_bright=not dark)
    # Only the tight retry uses this full-tile float contrast and percentile.
    # Keep ordinary/contrast-only recognition free of that allocation and work.
    # Fresh deal halos widen the bounds; strong block faces survive the retry.
    if tight:
        deviation=np.abs(tile.astype(float)-background).max(2)
        strong=float(np.percentile(deviation,99))
        if strong<90:return None
        mask&=deviation>=strong*.5
    if np.count_nonzero(mask)<100:return None
    xs=np.flatnonzero(np.any(mask,axis=0));ys=np.flatnonzero(np.any(mask,axis=1))
    x0,x1=int(xs[0]+left),int(xs[-1]+left)
    y0,y1=int(ys[0]+1670),int(ys[-1]+1670)
    width,height=round((x1-x0+1)/54),round((y1-y0+1)/54)
    if not(1<=width<=5 and 1<=height<=5):raise RecognitionError('tray contains overlay or unknown shape bounds')
    if abs((x1-x0+1)-width*54)>24 or abs((y1-y0+1)-height*54)>24:
        raise RecognitionError('tray grid does not match block spacing')
    cx,cy=(x0+x1)/2,(y0+y1)/2
    if abs(cx-[225,540,855][slot])>20 or abs(cy-1821)>9:
        raise RecognitionError('tray is moving or obscured')
    cells=[]
    for y in range(height):
        for x in range(width):
            xx=round(cx+(x-(width-1)/2)*54);yy=round(cy+(y-(height-1)/2)*54)
            delta=np.median(np.abs(im[yy-5:yy+5,xx-5:xx+5].astype(float)-background).max(2))
            if delta<=10 or (delta<20 and not dark):
                if 10<delta<20 and not dark and not tight: raise RecognitionError('ambiguous tray cell color')
                continue
            # A cell is a block only with its raised face. Sample the fixed
            # tray grid as validate_tray_geometry does. A faint tint without a
            # bevel is the halo or shadow around freshly dealt pieces, not a cell.
            gx=225+315*slot+(2*x-width+1)*27
            gy=1818+(2*y-height+1)*27
            center=np.median(im[gy-5:gy+5,gx-5:gx+5],axis=(0,1)).astype(float)
            top=np.median(im[gy-23:gy-19,gx-8:gx+8],axis=(0,1)).astype(float)
            bottom=np.median(im[gy+19:gy+23,gx-8:gx+8],axis=(0,1)).astype(float)
            bevel=(np.mean(top-bottom)>=25 and np.mean(top-center)>=8 and np.mean(center-bottom)>=8)
            if tight and delta<strong*.6:
                # Halo or a neighbour's shadow: faint face, sometimes a weak
                # gradient that passes the bevel test. Never a cell.
                continue
            if not bevel:
                raise RecognitionError('ambiguous dark tray block bevel' if dark else 'ambiguous tray block bevel')
            cells.append((x,y))
    if not cells or len(cells)>9:raise RecognitionError('invalid piece cell count')
    if min(x for x,y in cells)!=0 or min(y for x,y in cells)!=0 or max(x for x,y in cells)!=width-1 or max(y for x,y in cells)!=height-1:
        raise RecognitionError('piece bounding box disagrees with occupied cells')
    validate_tray_geometry(im,slot,cells,width,height)
    return Piece(slot,tuple(cells),cx,cy,width,height)

def decode_pieces(im):
    result=[]
    background=np.median(im[1730:1900,15:30],axis=(0,1)).astype(float)
    for slot,(left,right) in enumerate([(70,370),(390,690),(710,1010)]):
        tile=im[1670:1970,left:right]
        # Bright bevels alone can exceed 100 pixels while omitting dark faces.
        # Retry rejected geometry using contrast, requiring a bevel at every cell.
        try:
            piece=decode_tray_piece(im,slot,left,tile,background)
        except RecognitionError:
            try:
                piece=decode_tray_piece(im,slot,left,tile,background,dark=True)
                if piece is None:raise RecognitionError('no dark piece')
            except RecognitionError:
                # Fresh deals: a fading halo and shadow around strong-contrast
                # pieces. The tight retry produced wrong shapes twice on
                # 2026-09-13, so it is opt-in until proven on recorded frames.
                if os.environ.get('BLOCK_BLAST_TRAY_HALO')!='1':raise
                piece=decode_tray_piece(im,slot,left,tile,background,tight=True)
                if piece is None:raise
        if piece is None:
            piece=decode_tray_piece(im,slot,left,tile,background,dark=True)
        if piece is not None:result.append(piece)
    if not result: raise RecognitionError('no stable tray pieces')
    return result

def drag_coordinates(piece,x,y):
    sx,sy=round(piece.cx),round(piece.cy)
    tx=60+120*(x+piece.width/2);ty=580+120*(y+piece.height/2)
    # Observed game mapping: sprite moves 1.5x finger displacement, lifted 270 px.
    return sx,sy,round(sx+(tx-sx)/1.5),round(sy+(ty-sy+270)/1.5)

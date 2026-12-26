import android.os.SystemClock;
import android.view.InputDevice;
import android.view.InputEvent;
import android.view.MotionEvent;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.reflect.Method;

/** One bounded drag per explicit command. Never retries a failed injection. */
public final class BlockBlastInput {
    private static Object manager;
    private static Method inject;
    private static volatile boolean stopping;
    private static volatile boolean touching;
    private static long downTime;
    private static float lastX, lastY;

    static final class Drag {
        final String id;
        final int x0,y0,x1,y1,duration,steps,hold,endHold;final boolean syncMoves;
        Drag(String[] p) {
            if(p.length<8||p.length>11)throw new IllegalArgumentException("DRAG id x0 y0 x1 y1 milliseconds steps [hold_ms] [end_hold_ms] [sync_moves]");
            id=token(p[1]);x0=number(p[2],0,16383);y0=number(p[3],0,16383);
            x1=number(p[4],0,16383);y1=number(p[5],0,16383);
            duration=number(p[6],20,3000);steps=number(p[7],2,120);
            // Optional: keep the finger down and still before the motion starts.
            hold=p.length>=9?number(p[8],0,2000):0;
            // Optional: keep the finger still at the endpoint before UP, and
            // inject MOVE samples synchronously so the app has seen them.
            endHold=p.length>=10?number(p[9],0,2000):0;
            syncMoves=p.length>=11&&number(p[10],0,1)==1;
        }
        float x(int i){return i==steps?x1:x0+(x1-x0)*(i/(float)steps);}
        float y(int i){return i==steps?y1:y0+(y1-y0)*(i/(float)steps);}
        long offset(int i){return (long)duration*i/steps;}
    }
    static String token(String text) {
        if(!text.matches("[A-Za-z0-9_-]{1,32}"))throw new IllegalArgumentException("invalid id");
        return text;
    }
    static int number(String text,int min,int max) {
        int value=Integer.parseInt(text);
        if(value<min||value>max)throw new IllegalArgumentException("number out of bounds");
        return value;
    }
    static String boundedLine(BufferedReader reader)throws Exception {
        StringBuilder b=new StringBuilder();int c;
        while((c=reader.read())!=-1) {
            if(c=='\n')return b.toString().trim();
            if(b.length()>=511)throw new IllegalArgumentException("command too long");
            b.append((char)c);
        }
        return b.length()==0?null:b.toString().trim();
    }
    static void initialize()throws Exception {
        Class<?> type;
        try {type=Class.forName("android.hardware.input.InputManagerGlobal");}
        catch(ClassNotFoundException e){type=Class.forName("android.hardware.input.InputManager");}
        manager=type.getMethod("getInstance").invoke(null);
        inject=type.getMethod("injectInputEvent",InputEvent.class,int.class);
    }
    static boolean syncMove;
    static synchronized void event(int action,float x,float y)throws Exception {
        if(stopping&&action!=MotionEvent.ACTION_CANCEL)throw new IllegalStateException("stopped");
        MotionEvent e=MotionEvent.obtain(downTime,SystemClock.uptimeMillis(),action,x,y,
                action==MotionEvent.ACTION_UP||action==MotionEvent.ACTION_CANCEL?0:1,
                1,0,1,1,0,0);
        e.setSource(InputDevice.SOURCE_TOUCHSCREEN);
        try {
            // DOWN and UP use WAIT_FOR_FINISH so rejection is reported and DONE
            // means the app consumed the gesture. Intermediate MOVE samples are
            // queued asynchronously: waiting for the app to finish each one
            // stalled every sample on the app's frame and doubled drag time.
            int mode=action==MotionEvent.ACTION_MOVE&&!syncMove?0:2;
            if(!Boolean.TRUE.equals(inject.invoke(manager,e,mode)))
                throw new IllegalStateException("input injection rejected");
        } finally {e.recycle();}
        lastX=x;lastY=y;
    }
    static synchronized void cancel() {
        if(touching) {
            touching=false;
            try {event(MotionEvent.ACTION_CANCEL,lastX,lastY);}
            catch(Exception failure){System.err.println("CANCEL_FAILED "+failure.getClass().getSimpleName());}
        }
    }
    static void drag(Drag d)throws Exception {
        downTime=SystemClock.uptimeMillis();lastX=d.x0;lastY=d.y0;touching=true;syncMove=d.syncMoves;
        try {
            event(MotionEvent.ACTION_DOWN,d.x0,d.y0);
            while(SystemClock.uptimeMillis()-downTime<d.hold) {
                if(stopping)throw new IllegalStateException("stopped");
                SystemClock.sleep(Math.min(16,Math.max(1,d.hold-(SystemClock.uptimeMillis()-downTime))));
                event(MotionEvent.ACTION_MOVE,d.x0,d.y0);
            }
            downTime=SystemClock.uptimeMillis();
            for(int i=1;i<=d.steps;i++) {
                if(stopping)throw new IllegalStateException("stopped");
                long delay=downTime+d.offset(i)-SystemClock.uptimeMillis();
                if(delay>0)SystemClock.sleep(delay);
                event(MotionEvent.ACTION_MOVE,d.x(i),d.y(i));
            }
            long held=SystemClock.uptimeMillis();
            while(SystemClock.uptimeMillis()-held<d.endHold) {
                if(stopping)throw new IllegalStateException("stopped");
                SystemClock.sleep(Math.min(16,Math.max(1,d.endHold-(SystemClock.uptimeMillis()-held))));
                event(MotionEvent.ACTION_MOVE,d.x1,d.y1);
            }
            // The final MOVE is always the exact destination, then UP at it.
            event(MotionEvent.ACTION_UP,d.x1,d.y1);touching=false;
        } catch(Exception e){cancel();throw e;}
    }
    static void selftest()throws Exception {
        Drag d=new Drag("DRAG a 100 200 399 501 100 7".split(" "));
        if(d.x(7)!=399||d.y(7)!=501||d.offset(7)!=100)throw new AssertionError("endpoint");
        for(int i=1;i<=7;i++)if(d.offset(i)<d.offset(i-1))throw new AssertionError("timing");
        for(String command:new String[]{"DRAG a -1 0 1 1 100 5","DRAG a 0 0 1 1 0 5","DRAG a 0 0 1 1 100 121","DRAG a 0 0 1 1 100"}) {
            boolean rejected=false;try{new Drag(command.split(" "));}catch(IllegalArgumentException e){rejected=true;}
            if(!rejected)throw new AssertionError("bad command accepted");
        }
        System.out.println("SELFTEST OK");
    }
    public static void main(String[] args) {
        boolean probe=args.length==0||(args.length==1&&args[0].equals("--probe"));
        try {
            if(args.length==1&&args[0].equals("--selftest")){selftest();return;}
            if(!probe&&!(args.length==1&&args[0].equals("--input")))throw new IllegalArgumentException("unknown option");
            initialize();
            Runtime.getRuntime().addShutdownHook(new Thread(()->{stopping=true;cancel();}));
            System.out.println("HELLO 1 "+(probe?"PROBE":"INPUT"));System.out.flush();
            BufferedReader reader=new BufferedReader(new InputStreamReader(System.in,"UTF-8"));
            String line;
            while(!stopping&&(line=boundedLine(reader))!=null) {
                String[] p=line.split("\\s+");
                if(p.length==2&&p[0].equals("PING"))System.out.println("PONG "+token(p[1]));
                else if(p.length==1&&p[0].equals("STOP")){System.out.println("BYE");break;}
                else if(p[0].equals("DRAG")) {
                    if(probe)throw new IllegalStateException("input disabled in probe mode");
                    Drag d=new Drag(p);long started=SystemClock.uptimeMillis();drag(d);
                    System.out.println("DONE "+d.id+" "+(SystemClock.uptimeMillis()-started));
                } else throw new IllegalArgumentException("unknown command");
                System.out.flush();
            }
            stopping=true;cancel();
        } catch(Throwable e) {
            stopping=true;cancel();
            System.out.println("ERROR "+e.getClass().getSimpleName()+" "+String.valueOf(e.getMessage()).replace('\n',' '));
            System.out.flush();System.exit(1);
        }
    }
}

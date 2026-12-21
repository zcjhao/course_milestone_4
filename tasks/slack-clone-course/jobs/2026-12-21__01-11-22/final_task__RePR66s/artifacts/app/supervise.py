import os,sys,time,subprocess
cmd=sys.argv[1:]
while True:
    p=subprocess.Popen(cmd)
    try:
        rc=p.wait()
    except KeyboardInterrupt:
        p.terminate(); p.wait(); raise
    time.sleep(.2)

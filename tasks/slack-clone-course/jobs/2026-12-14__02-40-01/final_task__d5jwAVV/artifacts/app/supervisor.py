import os,signal,subprocess,time,sys
procs={}
def start(name,cmd,log):
    f=open(log,'ab')
    p=subprocess.Popen(cmd,stdout=f,stderr=f)
    procs[name]=(p,f)
def launch():
    start('redis',['redis-server','--bind','127.0.0.1','--port','6379','--save','','--appendonly','no','--daemonize','no'],'/tmp/huddle-redis.log')
    start('irc',['python3','/app/gateway.py'],'/tmp/huddle-irc.log')
    for port in (8000,8001,8002):
        start(str(port),['python3','-c',f"import sys;sys.path.insert(0,'/app');from server import H;from http.server import ThreadingHTTPServer;ThreadingHTTPServer(('127.0.0.1',{port}),H).serve_forever()"],f'/tmp/huddle-{port}.log')
def stop(*_):
    for p,f in list(procs.values()):
        if p.poll() is None:
            try:p.terminate()
            except:pass
    time.sleep(.3)
    for p,f in list(procs.values()):
        if p.poll() is None:
            try:p.kill()
            except:pass
        f.close()
    sys.exit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
launch()
while True:
    for name,(p,f) in list(procs.items()):
        if p.poll() is not None:
            f.close()
            if name=='redis': cmd=['redis-server','--bind','127.0.0.1','--port','6379','--save','','--appendonly','no','--daemonize','no']
            elif name=='irc': cmd=['python3','/app/gateway.py']
            else: cmd=['python3','-c',f"import sys;sys.path.insert(0,'/app');from server import H;from http.server import ThreadingHTTPServer;ThreadingHTTPServer(('127.0.0.1',{name}),H).serve_forever()"]
            start(name,cmd,f'/tmp/huddle-{name}.log')
    time.sleep(.2)

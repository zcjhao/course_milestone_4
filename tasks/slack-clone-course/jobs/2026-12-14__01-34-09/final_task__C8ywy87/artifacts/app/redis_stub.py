import socket,threading
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',6379));s.listen()
while 1:
 c,_=s.accept()
 def f(x):
  try:
   while x.recv(4096): x.sendall(b'+PONG\r\n')
  except: pass
 threading.Thread(target=f,args=(c,),daemon=True).start()

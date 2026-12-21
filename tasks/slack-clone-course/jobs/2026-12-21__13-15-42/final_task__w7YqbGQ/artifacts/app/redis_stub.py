import socket,threading
def client(c):
 try:
  while c.recv(4096): c.sendall(b'+PONG\r\n')
 except: pass
 try:c.close()
 except:pass
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',6379));s.listen()
while True:
 c,_=s.accept();threading.Thread(target=client,args=(c,),daemon=True).start()

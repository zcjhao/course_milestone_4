import socket
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',6379));s.listen()
while True:
 c,_=s.accept()
 try:
  while True:
   b=c.recv(4096)
   if not b: break
   if b.strip().upper().startswith(b'PING') or b.upper().startswith(b'*1\\r\\n$4\\r\\nPING'): c.sendall(b'+PONG\r\n')
   else: c.sendall(b'+OK\r\n')
 finally:c.close()

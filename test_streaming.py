"""Run inside the test container with python -B - < test_streaming.py."""
import threading
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from streaming import command, Clock

def packet(t):
    return bytes([71, 0, 0, 32, 7, 16]) + (t << 7).to_bytes(5, "big") + bytes(177)

clock = Clock()
ts = packet((1<<33)-45000) + packet(45000)
for k in range(0,len(ts),37):
    clock.feed(ts[k:k+37])
assert clock.seconds == 1

data = subprocess.check_output(["ffmpeg","-v","error","-f","lavfi","-i",
    "testsrc2=size=128x96:rate=25","-t","2","-c:v","mpeg2video","-f","mpegts","pipe:1"])
class Source(BaseHTTPRequestHandler):
    attempts = 0
    def do_GET(self):
        Source.attempts += 1
        if Source.attempts == 1:
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

with HTTPServer(("127.0.0.1",0),Source) as server:
    threading.Thread(target=server.serve_forever,daemon=True).start()
    cmd = command("http://127.0.0.1:%s/test.ts" % server.server_port,False)
    cmd[cmd.index("-protocol_whitelist")+1] = "http,tcp"
    i = cmd.index("-tls_verify")  # Local fixture uses plain HTTP only
    del cmd[i:i+2]
    out = subprocess.check_output(cmd,timeout=12)
    assert Source.attempts==2 and len(out)>188 and out[0]==71
    server.shutdown()
print("PCR and recovery OK")

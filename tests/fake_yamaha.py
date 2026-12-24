"""A stand-in for the RX-A840's network control, for tests and for trying the UI.

    python tests/fake_yamaha.py 8840      then connect Liner to 127.0.0.1:8840
"""

import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeYamaha:
    def __init__(self, port=0, volume=-400):
        self.on, self.volume, self.muted, self.puts = True, volume, "Off", []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                rc, out = fake.answer(body) if self.path == "/YamahaRemoteControl/ctrl" else (3, "")
                cmd = "GET" if 'cmd="GET"' in body else "PUT"
                data = f'<YAMAHA_AV rsp="{cmd}" RC="{rc}">{out}</YAMAHA_AV>'.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/xml; charset=UTF-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, body):
        if "<Config>GetParam" in body:
            return 0, "<System><Config><Model_Name>RX-A840</Model_Name></Config></System>"
        if "<Basic_Status>GetParam" in body:
            return 0, ("<Main_Zone><Basic_Status><Power_Control><Power>"
                       f"{'On' if self.on else 'Standby'}</Power><Sleep>Off</Sleep></Power_Control>"
                       f"<Volume><Lvl><Val>{self.volume}</Val><Exp>1</Exp><Unit>dB</Unit></Lvl>"
                       f"<Mute>{self.muted}</Mute></Volume></Basic_Status></Main_Zone>")
        if 'cmd="PUT"' in body and self.on:
            self.puts.append(body)
            if m := re.search(r"<Lvl><Val>(-?\d+)</Val><Exp>1</Exp><Unit>dB</Unit></Lvl>", body):
                v = int(m[1])
                if v % 5 or not -805 <= v <= 165:
                    return 4, ""
                self.volume = v
                return 0, ""
            if m := re.search(r"<Mute>(On|Off)</Mute>", body):
                self.muted = m[1]
                return 0, ""
        return 4, ""

    def close(self):
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":
    f = FakeYamaha(int(sys.argv[1]) if len(sys.argv) > 1 else 8840)
    print("Pretending to be an RX-A840 at", f.host, flush=True)
    threading.Event().wait()

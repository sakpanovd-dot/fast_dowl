"""Имитирует Chrome: запускает host.exe как Native Messaging хост и гоняет протокол.
Использование: python test_host.py <host.exe> <папка_для_скачивания> [preset] [cancel]"""
import json
import struct
import subprocess
import sys
import threading
import time

host, out_dir = sys.argv[1], sys.argv[2]
preset = sys.argv[3] if len(sys.argv) > 3 else "720"
do_cancel = len(sys.argv) > 4 and sys.argv[4] == "cancel"
URL = sys.argv[5] if len(sys.argv) > 5 else "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

p = subprocess.Popen([host, "chrome-extension://ahijhopahionahgkajdbidlbmdmfhiah/", "--parent-window=0"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def send(m):
    d = json.dumps(m).encode()
    p.stdin.write(struct.pack("<I", len(d)) + d)
    p.stdin.flush()


finished = threading.Event()


def reader():
    while True:
        h = p.stdout.read(4)
        if len(h) < 4:
            print("<host closed>")
            finished.set()
            return
        m = json.loads(p.stdout.read(struct.unpack("<I", h)[0]))
        print("<-", json.dumps(m, ensure_ascii=False), flush=True)
        if m.get("type") in ("done", "error", "cancelled"):
            finished.set()


threading.Thread(target=reader, daemon=True).start()
send({"type": "hello"})
time.sleep(1)
import os
cookies = open(os.environ["FD_COOKIES"], encoding="utf-8").read() if os.environ.get("FD_COOKIES") else ""
send({"type": "download", "id": "t1", "url": URL, "preset": preset, "dir": out_dir, "cookies": cookies})
if do_cancel:
    time.sleep(4)
    send({"type": "cancel", "id": "t1"})
finished.wait(300)
p.stdin.close()
p.wait(10)
print("host exit code:", p.returncode)

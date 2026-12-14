"""Имитирует Chrome для проверки самообновления: подключается к host.exe, шлёт hello
и печатает все сообщения в течение N секунд.
Использование: python test_update.py <host.exe> [секунды]"""
import json
import struct
import subprocess
import sys
import threading
import time

host = sys.argv[1]
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 25
p = subprocess.Popen([host, "chrome-extension://ahijhopahionahgkajdbidlbmdmfhiah/"],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def reader():
    while True:
        h = p.stdout.read(4)
        if len(h) < 4:
            return
        m = json.loads(p.stdout.read(struct.unpack("<I", h)[0]))
        print("<-", json.dumps(m, ensure_ascii=False), flush=True)


threading.Thread(target=reader, daemon=True).start()
d = json.dumps({"type": "hello"}).encode()
p.stdin.write(struct.pack("<I", len(d)) + d)
p.stdin.flush()
time.sleep(secs)
p.stdin.close()
p.wait(10)

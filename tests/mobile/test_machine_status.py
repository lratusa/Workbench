"""On-demand PC metrics. No project history, addresses or commands in responses."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
import json
from pathlib import Path
import subprocess
import time

import pytest
from test_project_access import phone
from workbench import machine_status as ms


class Probes:
    def __init__(self,monkeypatch):
        self.now=100
        self.calls=0
        self.counter=1000
        def cpu():
            self.calls+=1
            return NS(user=self.now,system=2*self.now,idle=7*self.now,interrupt=200,dpc=90)
        def totals(**kwargs):
            return {k:NS(bytes_recv=self.counter*m,bytes_sent=self.counter*m//2)
                    for k,m in [("WLAN",1),("Tailscale",5),("vEthernet (WSL)",10),
                                ("ZeroTier One [secret]",8),("VPN",20),("Loopback Pseudo-Interface 1",6),
                                ("Ethernet 4",40)]}
        monkeypatch.setattr(ms.psutil,"net_io_counters",totals)
        monkeypatch.setattr(ms.psutil,"net_if_stats",lambda:{k:NS(isup=k!="Ethernet 4",speed=1300) for k in totals()})
        monkeypatch.setattr(ms.psutil,"cpu_times",cpu)
        monkeypatch.setattr(ms.psutil,"virtual_memory",lambda:NS(available=5*2**30,total=20*2**30,percent=75.0))
        monkeypatch.setattr(ms.psutil,"disk_usage",lambda path:NS(free=12*2**30,total=120*2**30,percent=90))
        monkeypatch.setattr(ms.psutil,"disk_io_counters",lambda **kw:NS(read_bytes=3*self.counter,write_bytes=2*self.counter))
        self.monitor=ms.MachineStatus(Path("D:/projects/private-folder"),clock=lambda:self.now)


def test_rates_are_real_deltas_and_do_not_duplicate_virtual_interfaces(monkeypatch):
    p=Probes(monkeypatch)
    one=p.monitor.read()
    assert one["cpu"] is None and one["network"]["down"] is None
    assert one["network"]["kind"]=="Wi-Fi"
    assert one["memory"]["available"]==5*2**30 and one["memory"]["percent"]==75
    assert one["volumes"][0]["free"]==12*2**30
    p.counter+=1000
    p.now+=4
    two=p.monitor.read()
    assert two["cpu"]==30 and two["network"]["down"]==250 and two["network"]["up"]==125
    assert two["io"]["read"]==750 and two["io"]["write"]==500
    assert not any(x in json.dumps(two) for x in ("secret","private-folder","WLAN","virtual","WSL"))
    p.counter=3
    p.now+=3
    assert p.monitor.read()["network"]["up"] is None
    p.now+=180
    p.counter+=100
    three=p.monitor.read()
    assert three["cpu"] is None and three["io"]["write"] is None and three["network"]["down"] is None


def test_cache_is_bounded_and_reused_across_phone_clients(monkeypatch):
    p=Probes(monkeypatch)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results=list(pool.map(lambda _:p.monitor.read(),range(12)))
    assert p.calls==1
    assert all(it["cpu"] is None for it in results)
    p.now+=3
    assert p.monitor.read()["cpu"]==30 and p.calls==2


def test_switching_interfaces_does_not_turn_old_counters_into_a_traffic_spike(monkeypatch):
    p=Probes(monkeypatch)
    p.monitor.read()
    monkeypatch.setattr(ms.psutil,"net_if_stats",lambda:{"Ethernet 4":NS(isup=True)})
    p.now+=3
    p.counter+=10**8
    first=p.monitor.read()["network"]
    assert first=={"kind":"有线网络","down":None,"up":None}
    p.now+=4
    p.counter+=200
    assert p.monitor.read()["network"]["down"]==2000


def test_delayed_gpu_probe_never_blocks_or_runs_twice_and_old_data_expires(monkeypatch):
    from threading import Event
    p=Probes(monkeypatch)
    ready,finish=Event(),Event()
    calls=[]
    def probe():
        calls.append(1)
        ready.set()
        if finish.wait(5):
            return dict(percent=70,used=4,total=16,temperature=66)
    monkeypatch.setattr(ms,"read_gpu",probe)
    try:
        assert p.monitor.read(full=True)["gpu"] is None
        assert ready.wait(2)
        p.now+=12
        assert p.monitor.read(full=True)["gpu"] is None
        assert len(calls)==1
    finally:
        finish.set()
    for _ in range(100):
        if not p.monitor.gpu_busy:
            break
        time.sleep(.01)
    assert p.monitor.read()["gpu"]["percent"]==70
    p.now+=10.5
    assert p.monitor.read()["gpu"] is None and p.monitor.read()["gpu_age"] is None
    assert len(calls)==1


@pytest.mark.parametrize("times",[(0,1.85,6.65,11.45),(0,5.4,10.8),(0,3.5,7,10.5)])
def test_gpu_warmup_and_slow_mobile_refresh_keep_the_previous_frame(times,monkeypatch):
    p=Probes(monkeypatch)
    calls=[]
    def sensor():
        calls.append(p.now)
        return dict(percent=65,used=6400,total=16384,temperature=64)
    monkeypatch.setattr(ms,"read_gpu",sensor)
    for seconds in times:
        p.now=100+seconds
        observed=p.monitor.read(full=True)
        if seconds:
            assert observed["gpu"] and observed["gpu"]["percent"]==65
            assert observed["gpu_age"]==pytest.approx(seconds,abs=.06)
        for _ in range(100):
            if not p.monitor.gpu_busy:
                break
            time.sleep(.005)
    assert len(calls)==2
    assert p.monitor.read()["gpu_age"]==0
    p.now+=19
    assert p.monitor.read()["gpu"] is None


def test_recent_gpu_sample_recovers_from_one_timeout_but_not_a_persistent_failure(monkeypatch):
    p=Probes(monkeypatch)
    calls=[]
    def sensor():
        calls.append(p.now)
        if len(calls)==1 or len(calls)==3:
            return dict(percent=len(calls)*20,used=1024,total=16384,temperature=64)
        raise subprocess.TimeoutExpired("hardware counter",2)
    monkeypatch.setattr(ms,"read_gpu",sensor)
    def full():
        p.monitor.read(full=True)
        for _ in range(150):
            if not p.monitor.gpu_busy:break
            time.sleep(.01)
        assert not p.monitor.gpu_busy
        return p.monitor.read()
    assert full()["gpu"]["percent"]==20
    p.now+=8.5
    assert full()["gpu"]["percent"]==60
    assert len(calls)==3
    p.now+=8.5
    assert full()["gpu"] is None
    assert len(calls)==5
    p.now+=8.5
    assert full()["gpu"] is None
    assert len(calls)==6
    assert p.monitor.read()["memory"]["percent"]==75


def test_losing_a_sensor_never_prevents_the_other_measurements(monkeypatch):
    p=Probes(monkeypatch)
    def unavailable(*a,**kw):raise OSError("private path")
    for key in ["cpu_times","disk_io_counters","net_if_stats","disk_usage","boot_time"]:
        monkeypatch.setattr(ms.psutil,key,unavailable)
    data=p.monitor.read()
    assert data["memory"]["percent"]==75 and data["cpu"] is None
    assert not data["volumes"] and data["network"]["down"] is None
    assert data["uptime"] is None and "private" not in str(data)


def test_nvidia_is_optional_and_never_returns_raw_output():
    assert ms.parse_gpu("34, 3000, 16384, 64\n")==dict(percent=34,used=3000,total=16384,temperature=64)
    assert ms.parse_gpu("78, 4290, 16384, 82.16\n")["temperature"]==82.2
    assert ms.parse_gpu("78, 4290, 16384, nan\n")["temperature"] is None
    assert ms.parse_gpu("N/A, 500, 16000, [N/A]\n")==dict(percent=None,used=500,total=16000,temperature=None)
    assert ms.parse_gpu("unknown\n") is None
    assert ms.parse_gpu("900, 11, 0, 999, secret\n") is None


def test_telemetry_needs_login_has_no_commands_and_gpu_is_on_demand(phone,monkeypatch):
    reads=[]
    def gpu():
        reads.append(1)
        return dict(percent=4,used=3000,total=16384,temperature=54)
    monkeypatch.setattr(ms,"read_gpu",gpu)
    result=phone.get("/api/pc-status")
    assert result.status_code==200 and "no-store" in result.headers["cache-control"]
    body=result.json()
    assert set(body)=={"cpu","memory","network","io","volumes","uptime","gpu","gpu_age","sample_age"}
    assert not reads
    assert body["memory"]["total"]>0
    assert phone.get("/api/pc-status?full=1",headers={"Tailscale-User-Login":"wrong@example.invalid"}).status_code==403
    assert not reads
    assert phone.post("/api/pc-status").status_code==405
    for _ in range(40):
        result=phone.get("/api/pc-status?full=1")
        if result.json().get("gpu"):break
        time.sleep(.025)
    assert result.json()["gpu"]["percent"]==4 and len(reads)==1
    assert not any(x in result.text for x in ("psutil","project","username","ip_address","Wi-Fi-SSID","auth","command"))
    phone.cookies.clear()
    assert phone.get("/api/pc-status?full=1").status_code==401
    assert phone.get("/heartbeat.txt").text.strip()=="wb-phone-1"

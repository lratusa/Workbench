"""Small, authenticated host snapshot. Sampling only happens while the phone asks."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import threading
import time

import psutil

# Exclude virtual adapters so a download through the overlay isn't counted
# again on the underlying NIC. The API never returns interface names or addresses.
_VIRTUAL=re.compile(r"loopback|vethernet|tailscale|zerotier|wireguard|wintun|openvpn|vpn|vmware|"
                    r"hyper-v|virtualbox|bluetooth|wi-fi direct|local area connection\*|"
                    r"^lo$|^docker|^veth|^br-|^tun\d|^tap|^wg\d|^zt\w{8,}|虚拟|回环|仮想",re.I)
_REFRESH=1.5
_MAX_INTERVAL=25
_GPU_INTERVAL=8
_GPU_REFRESH_LIMIT=2*_GPU_INTERVAL+2


def optional(fn,default=None):
    try:
        return fn()
    except (OSError,psutil.Error,subprocess.SubprocessError,ValueError,AttributeError,NotImplementedError,RuntimeError):
        return default


def parse_gpu(text):
    fields=text.strip().split(",")
    if len(fields)!=4:
        return None
    def bounded(index,maximum):
        try:
            # Recent Windows drivers can report the temperature to two decimals.
            value=round(float(fields[index]),1) if index==3 else int(fields[index])
        except ValueError:
            return None
        return value if 0<=value<=maximum else None
    total=bounded(2,2**30) or None
    used=bounded(1,total) if total else None
    percent=bounded(0,100)
    if percent is None and used is None:
        return None
    return dict(percent=percent,used=used,total=total,temperature=bounded(3,160))


def read_gpu():
    """Read hardware counters only, without starting a CUDA workload or changing GPU state."""
    if os.name!="nt":
        return None
    cmd=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32"/"nvidia-smi.exe"
    if not cmd.is_absolute() or not cmd.is_file():
        return None
    result=subprocess.run([str(cmd),"-i","0","--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
                           "--format=csv,noheader,nounits"],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,timeout=2,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode==0:
        return parse_gpu(result.stdout.decode("ascii","replace"))


def _cpu():
    t=psutil.cpu_times()
    # Windows counts the interrupt and DPC components inside system time.
    busy=t.user+t.system+getattr(t,"nice",0)
    return busy,busy+t.idle+getattr(t,"iowait",0)


def _memory():
    m=psutil.virtual_memory()
    return dict(total=m.total,available=m.available,percent=round(m.percent,1))


def _network():
    stats=psutil.net_if_stats()
    counts=psutil.net_io_counters(pernic=True,nowrap=False)
    return {name:(s.bytes_recv,s.bytes_sent) for name,s in counts.items()
            if name in stats and stats[name].isup and not _VIRTUAL.search(name)}


def _kind(links):
    if not links:
        return None
    if len(links)>1:
        return "多网卡"
    name=next(iter(links))
    if re.search(r"wi-?fi|wlan|无线|無線",name,re.I):
        return "Wi-Fi"
    return "有线网络" if re.search(r"ethernet|以太网|イーサネット",name,re.I) else "活动网卡"


def _io():
    s=psutil.disk_io_counters(nowrap=False)
    return (s.read_bytes,s.write_bytes) if s else None


def _rates(now,prev,seconds):
    if not seconds or not now or not prev or any(a<b for a,b in zip(now,prev)):
        return None,None
    return tuple(round((a-b)/seconds) for a,b in zip(now,prev))


class MachineStatus:
    """One shared delta baseline, independent of FastAPI's per-request thread choice."""
    def __init__(self,root,clock=time.monotonic):
        self.clock=clock
        self.lock=threading.Lock()
        self.volumes=[]
        for role,path in (("项目盘",Path(root)),("系统盘",Path(os.environ.get("SystemRoot",r"C:\Windows")))):
            if role=="系统盘" and os.name!="nt":
                continue
            anchor=path.anchor
            if not anchor or (os.name=="nt" and not re.fullmatch(r"[A-Za-z]:",path.drive)):
                continue
            if not any(a.casefold()==anchor.casefold() for a,_,_ in self.volumes):
                self.volumes.append((anchor,role,path.drive))
        self.previous=None
        self.snapshot=None
        self.gpu=self.gpu_at=self.gpu_request=None
        self.gpu_busy=False

    def _volumes(self):
        items=[]
        for anchor,role,letter in self.volumes:
            space=optional(lambda:psutil.disk_usage(anchor))
            if space:
                items.append(dict(label=role,drive=letter,total=space.total,free=space.free,percent=round(space.percent,1)))
        return items

    def _poll_gpu(self):
        try:
            result=optional(read_gpu)
            # Under load a single driver query can miss its deadline. Retry
            # once in this worker only if the sensor was recently available.
            # A missing or persistently failing sensor stays on normal cadence.
            if result is None and self.gpu_at is not None and self.clock()-self.gpu_at<_GPU_REFRESH_LIMIT:
                result=optional(read_gpu)
            with self.lock:
                self.gpu=result
                self.gpu_at=self.clock() if result else None
        finally:
            with self.lock:
                self.gpu_busy=False

    def _sample(self,now):
        cpu,network,io=optional(_cpu),optional(_network,{}),optional(_io)
        previous=self.previous
        self.previous=now,cpu,network,io
        percent=down=up=read=write=None
        if previous and 0<now-previous[0]<=_MAX_INTERVAL:
            stamp,old_cpu,old_net,old_io=previous
            elapsed=now-stamp
            if cpu and old_cpu:
                busy,total=(a-b for a,b in zip(cpu,old_cpu))
                if total>0 and 0<=busy<=total:
                    percent=round(busy/total*100,1)
            read,write=_rates(io,old_io,elapsed)
            if network and old_net and network.keys()==old_net.keys():
                rates=[_rates(pair,old_net[name],elapsed) for name,pair in network.items()]
                if all(run[0] is not None for run in rates):
                    down,up=map(sum,zip(*rates))
        return dict(cpu=percent,memory=optional(_memory),network=dict(kind=_kind(network),down=down,up=up),
                    io=dict(read=read,write=write),volumes=self._volumes(),
                    uptime=optional(lambda:max(0,int(time.time()-psutil.boot_time()))))

    def read(self,full=False):
        with self.lock:
            now=self.clock()
            if not self.previous or now-self.previous[0]>=_REFRESH:
                self.snapshot=self._sample(now)
            if full and not self.gpu_busy and (self.gpu_request is None or now-self.gpu_request>=_GPU_INTERVAL):
                self.gpu_request=now
                self.gpu_busy=True
                try:
                    threading.Thread(target=self._poll_gpu,daemon=True,name="phone-gpu-read").start()
                except RuntimeError:
                    self.gpu_busy=False
            age=now-self.gpu_at if self.gpu_at is not None else None
            # A request starting the next asynchronous probe cannot see its
            # result yet. Bridge a slow round trip only while a probe is active.
            limit=_GPU_REFRESH_LIMIT if self.gpu_busy else _GPU_INTERVAL+2
            fresh=age is not None and age<=limit
            return dict(self.snapshot,sample_age=round(max(0,now-self.previous[0]),2),
                        gpu=self.gpu if fresh else None,gpu_age=round(age,1) if fresh else None)

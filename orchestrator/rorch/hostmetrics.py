# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

"""What this host has free: cores, load, memory and CPU temperature.

Read from /proc and /sys inside the orchestrator container. In an LXC without lxcfs,
load and memory are the physical host's, which is what peers need to compare.
"""

import logging
import math
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Set when the orchestrator runs on another host than its runners (Docker over TCP):
# the full ID of a small long-running container on the runner host, read with
# `docker exec`, so peers compare the runner host's cores, load and temperature, not the
# orchestrator's. Jobs share that Docker daemon, so they can stop, pause or exec into the
# container: everything read from it is untrusted. It is pinned by container ID (a job
# cannot swap in another container under the same ID) and, with RORCH_METRICS_IMAGE, by
# image ID; output is capped and range-checked, and anything odd gives SAFE_METRICS.
METRICS_CONTAINER_ENV = "RORCH_METRICS_CONTAINER"
METRICS_IMAGE_ENV = "RORCH_METRICS_IMAGE"
MAX_CORES = 1024
MAX_REMOTE_BYTES = 64 * 1024
_CONTAINER_ID_RE = re.compile(r"[0-9a-f]{64}")
_IMAGE_ID_RE = re.compile(r"sha256:[0-9a-f]{64}")
_REMOTE_SCRIPT = r"""
echo "cores $(nproc)"
echo "cpus $(getconf _NPROCESSORS_CONF)"
echo "load $(cut -d' ' -f1 /proc/loadavg)"
grep -E '^(MemTotal|MemAvailable):' /proc/meminfo | sed 's/^/mem /'
for c in /sys/class/hwmon/hwmon*; do
  n=$(cat "$c/name" 2>/dev/null) || continue
  for l in "$c"/temp*_label; do
    [ -r "$l" ] && echo "temp $n|$(cat "$l")|$(cat "${l%_label}_input" 2>/dev/null)"
  done
done
"""

# hwmon chip name -> the label of its package/die sensor. First match wins.
CPU_SENSORS = (("k10temp", "Tctl"), ("zenpower", "Tdie"), ("coretemp", "Package id 0"))


@dataclass(frozen=True)
class HostMetrics:
    cores: int  # CPUs this process may run on (cgroup/affinity limit)
    cpu_count: int  # CPUs the kernel sees; load average is relative to these
    load1: float
    mem_total_mb: int
    mem_available_mb: int
    temp_c: float | None  # None: no sensor readable, shown as "unknown"

    @property
    def free_cores(self) -> int:
        busy_share = self.load1 / self.cpu_count if self.cpu_count else 1.0
        return math.floor(self.cores * max(0.0, 1.0 - busy_share))

    def is_hot(self, max_temp_c: float) -> bool:
        """Unknown temperature never blocks: a host without sensors must still run jobs."""
        return self.temp_c is not None and self.temp_c >= max_temp_c

    def as_dict(self) -> dict[str, object]:
        return {**asdict(self), "free_cores": self.free_cores}


def read(root: str = "/") -> HostMetrics:
    container = os.environ.get(METRICS_CONTAINER_ENV, "").strip()
    if container:
        remote = read_remote(container, os.environ.get(METRICS_IMAGE_ENV, "").strip())
        if remote is not None:
            return remote
        log.warning("Host metrics from the runner host unreadable or invalid; no spare cores")
        return SAFE_METRICS
    base = Path(root)
    return HostMetrics(
        cores=_cores(),
        cpu_count=os.cpu_count() or 1,
        load1=_load1(base / "proc/loadavg"),
        mem_total_mb=_meminfo_mb(base / "proc/meminfo", "MemTotal"),
        mem_available_mb=_meminfo_mb(base / "proc/meminfo", "MemAvailable"),
        temp_c=cpu_temp(base / "sys/class/hwmon"),
    )


def _cores() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def _load1(path: Path) -> float:
    try:
        return float(path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def _meminfo_mb(path: Path, key: str) -> int:
    try:
        for line in path.read_text().splitlines():
            name, _, rest = line.partition(":")
            if name == key:
                return int(rest.split()[0]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def cpu_temp(hwmon: Path) -> float | None:
    """CPU package temperature in C, or None when no known sensor is readable."""
    chips = {}
    for chip in sorted(hwmon.glob("hwmon*")):
        name = _text(chip / "name")
        if name:
            chips.setdefault(name, chip)
    for name, label in CPU_SENSORS:
        chip = chips.get(name)
        if chip is None:
            continue
        for label_file in sorted(chip.glob("temp*_label")):
            if _text(label_file) == label:
                value = _text(label_file.with_name(label_file.name.replace("_label", "_input")))
                if value and value.lstrip("-").isdigit():
                    return int(value) / 1000
    return None


def _text(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


# Used whenever the runner host's metrics are unreadable or implausible: no spare cores, so
# bad or spoofed data can never enlarge this host's share. Not "hot": the host keeps
# running what federation still assigns it, so a broken reader does not stop CI.
SAFE_METRICS = HostMetrics(
    cores=1, cpu_count=1, load1=1.0, mem_total_mb=0, mem_available_mb=0, temp_c=None
)


def read_remote(container: str, image: str = "", timeout: float = 10) -> HostMetrics | None:
    """Metrics of the Docker host that runs `container`; None if unreadable or invalid."""
    if not _CONTAINER_ID_RE.fullmatch(container) or (image and not _IMAGE_ID_RE.fullmatch(image)):
        log.error(
            "%s must be a full container ID and %s an image ID",
            METRICS_CONTAINER_ENV,
            METRICS_IMAGE_ENV,
        )
        return None
    if image:
        found = _run(["docker", "inspect", "--format", "{{.Image}}", container], timeout)
        if found is None or found.strip() != image:
            return None
    out = _run(["docker", "exec", container, "sh", "-c", _REMOTE_SCRIPT], timeout)
    return None if out is None else parse_remote(out)


def _run(args: list[str], timeout: float) -> str | None:
    try:
        done = subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or len(done.stdout) > MAX_REMOTE_BYTES:
        return None
    return done.stdout.decode("utf-8", "replace")


def parse_remote(text: str) -> HostMetrics | None:
    """Range-checked metrics from the reader script's output; None on anything odd."""
    if len(text) > MAX_REMOTE_BYTES:
        return None
    values: dict[str, str] = {}
    temps: dict[tuple[str, str], str] = {}
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "mem":
            name, _, amount = rest.partition(":")
            values[name] = amount.split()[0] if amount.split() else ""
        elif kind == "temp":
            chip, label, value = [*rest.split("|"), "", ""][:3]
            temps.setdefault((chip, label), value.strip())
        elif kind in {"cores", "cpus", "load"}:
            values[kind] = rest.strip()
    try:
        cores = int(values["cores"])
        cpus = int(values.get("cpus") or cores)
        load1 = float(values["load"])
        mem_total = int(values.get("MemTotal") or 0) // 1024
        mem_available = int(values.get("MemAvailable") or 0) // 1024
    except (KeyError, ValueError):
        return None
    if not (
        1 <= cores <= cpus <= MAX_CORES
        and math.isfinite(load1)
        and 0 <= load1 <= 100_000
        and 0 <= mem_available <= mem_total <= 1 << 30
    ):
        return None
    temp_c = None
    for chip, label in CPU_SENSORS:
        value = temps.get((chip, label), "")
        if value.lstrip("-").isdigit():
            temp_c = int(value) / 1000
            break
    if temp_c is not None and not -50 <= temp_c <= 150:
        return None
    return HostMetrics(cores, cpus, load1, mem_total, mem_available, temp_c)

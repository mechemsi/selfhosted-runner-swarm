# Copyright (c) 2026 Mechemsi. All rights reserved.
# Licensed under the MIT License. See LICENSE file in the project root.

from pathlib import Path

import pytest

from rorch import hostmetrics
from rorch.hostmetrics import HostMetrics


def _chip(hwmon: Path, index: int, name: str, sensors: dict[str, int]) -> None:
    chip = hwmon / f"hwmon{index}"
    chip.mkdir(parents=True)
    (chip / "name").write_text(f"{name}\n")
    for n, (label, millic) in enumerate(sensors.items(), start=1):
        (chip / f"temp{n}_label").write_text(f"{label}\n")
        (chip / f"temp{n}_input").write_text(f"{millic}\n")


def test_reads_k10temp_tctl_and_ignores_other_chips(tmp_path: Path) -> None:
    hwmon = tmp_path / "sys/class/hwmon"
    _chip(hwmon, 0, "nvme", {"Composite": 39850})
    _chip(hwmon, 1, "amdgpu", {"edge": 51000})
    _chip(hwmon, 2, "k10temp", {"Tccd1": 70000, "Tctl": 72625})
    assert hostmetrics.cpu_temp(hwmon) == 72.625


def test_reads_intel_coretemp_package(tmp_path: Path) -> None:
    hwmon = tmp_path / "hwmon"
    _chip(hwmon, 0, "coretemp", {"Core 0": 50000, "Package id 0": 55000})
    assert hostmetrics.cpu_temp(hwmon) == 55.0


def test_absent_or_unreadable_sensor_is_unknown_not_cool(tmp_path: Path) -> None:
    hwmon = tmp_path / "hwmon"
    assert hostmetrics.cpu_temp(hwmon) is None
    _chip(hwmon, 0, "nvme", {"Composite": 39850})
    _chip(hwmon, 1, "k10temp", {"Tctl": 0})
    (hwmon / "hwmon1/temp1_input").write_text("garbage\n")
    assert hostmetrics.cpu_temp(hwmon) is None
    unknown = HostMetrics(4, 4, 0.0, 1, 1, None)
    assert not unknown.is_hot(85)


def test_read_parses_proc_files(tmp_path: Path) -> None:
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/loadavg").write_text("3.50 2.00 1.00 2/300 1234\n")
    (tmp_path / "proc/meminfo").write_text(
        "MemTotal:       32768000 kB\nMemFree: 1 kB\nMemAvailable:   16384000 kB\n"
    )
    metrics = hostmetrics.read(str(tmp_path))
    assert metrics.load1 == 3.5
    assert (metrics.mem_total_mb, metrics.mem_available_mb) == (32000, 16000)
    assert metrics.temp_c is None


def test_free_cores_and_hot() -> None:
    m = HostMetrics(
        cores=10, cpu_count=12, load1=6.0, mem_total_mb=1, mem_available_mb=1, temp_c=85.0
    )
    assert m.free_cores == 5
    assert m.is_hot(85) and not m.is_hot(86)
    overloaded = HostMetrics(6, 16, 40.0, 1, 1, 50.0)
    assert overloaded.free_cores == 0
    assert overloaded.as_dict()["free_cores"] == 0


def test_parse_remote_reads_the_runner_hosts_metrics() -> None:
    parse_remote = hostmetrics.parse_remote

    metrics = parse_remote(
        "cores 6\ncpus 16\nload 3.5\nmem MemTotal:       65536000 kB\n"
        "mem MemAvailable:   32768000 kB\ntemp acpitz|temp1|30000\n"
        "temp k10temp|Tctl|71250\ntemp k10temp|Tccd1|60000\n"
    )
    assert metrics is not None
    assert (metrics.cores, metrics.cpu_count, metrics.load1) == (6, 16, 3.5)
    assert (metrics.mem_total_mb, metrics.mem_available_mb) == (64000, 32000)
    assert metrics.temp_c == 71.25


def test_parse_remote_rejects_incomplete_output() -> None:
    parse_remote = hostmetrics.parse_remote

    assert parse_remote("cores 6\n") is None
    assert parse_remote("") is None


@pytest.mark.parametrize(
    "text",
    [
        "cores 6\ncpus 16\nload nan\n",
        "cores 6\ncpus 16\nload inf\n",
        "cores 6\ncpus 16\nload -1\n",
        "cores 100000\ncpus 100000\nload 1\n",
        "cores 32\ncpus 16\nload 1\n",
        "cores 0\ncpus 16\nload 1\n",
        "cores 6\ncpus 16\nload 1\nmem MemTotal: 10 kB\nmem MemAvailable: 99999999 kB\n",
        "cores 6\ncpus 16\nload 1\ntemp k10temp|Tctl|999000\n",
        "cores 6\ncpus 16\nload 1\n" + "x" * (70 * 1024),
    ],
)
def test_parse_remote_rejects_spoofed_values(text: str) -> None:
    assert hostmetrics.parse_remote(text) is None


def test_unreadable_remote_metrics_give_no_spare_cores(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(hostmetrics.METRICS_CONTAINER_ENV, "a" * 64)
    monkeypatch.setattr(hostmetrics, "read_remote", lambda _name, _image: None)
    metrics = hostmetrics.read()
    assert metrics == hostmetrics.SAFE_METRICS
    assert metrics.free_cores == 0
    assert not metrics.is_hot(85)


def test_remote_reader_requires_a_pinned_container_id(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(hostmetrics, "_run", lambda args, _t: calls.append(args) or "")
    assert hostmetrics.read_remote("rorch-metrics") is None
    assert hostmetrics.read_remote("a" * 64, "latest") is None
    assert calls == []


def test_remote_reader_refuses_a_container_with_another_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def run(args: list[str], _timeout: float) -> str:
        calls.append(args)
        return "sha256:" + "b" * 64 + "\n"

    monkeypatch.setattr(hostmetrics, "_run", run)
    assert hostmetrics.read_remote("a" * 64, "sha256:" + "c" * 64) is None
    assert [c[1] for c in calls] == ["inspect"]

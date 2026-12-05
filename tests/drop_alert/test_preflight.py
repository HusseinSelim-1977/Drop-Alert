from __future__ import annotations

import pytest

from drop_alert.errors import ErrorCode
from drop_alert.preflight import PreflightChecker, PreflightError


class Runner:
    def __init__(self, outputs):
        self.outputs = outputs

    def __call__(self, command):
        return self.outputs(command)


def clean_host(command: str):
    if "printf 'DRM" in command:
        return (
            0,
            "DRM\nGRAPHICS\nFB\nPCI\nNVIDIA\nDRMDEV\nGPU\nLSPCI\n",
            "",
        )
    if "os-release" in command:
        return 0, "debian 12", ""
    if command == "uname -m":
        return 0, "x86_64", ""
    if command == "uname -r":
        return 0, "6.1.0-18-amd64", ""
    if "getconf PAGESIZE" in command:
        return 0, "4096", ""
    if "if_inet6" in command:
        return (
            0,
            "00000000000000000000000000000001 01 80 10 80 lo\n"
            "20010db8000000000000000000000001 02 40 00 80 eth0",
            "",
        )
    if "binder" in command:
        return 0, "binderfs\nloadable", ""
    if "memfd" in command:
        return 0, "memfd", ""
    if "dma_heap" in command:
        return 0, "dmabuf", ""
    if "id -u" in command:
        return 0, "0", ""
    if "docker version" in command:
        return 0, "24.0.7", ""
    if "nproc" in command:
        return 0, "4", ""
    if "MemTotal" in command:
        return 0, "MemTotal: 8123456 kB", ""
    if "df -Pk" in command:
        return 0, "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/sda1 50000000 1000000 40000000 3% /", ""
    if "pgrep" in command:
        return 0, "", ""
    return 1, "", "unexpected command"


def test_clean_host_passes():
    report = PreflightChecker(clean_host).assert_compatible()
    assert report.ok


@pytest.mark.parametrize(
    "needle, code",
    [
        ("0x030000", ErrorCode.VGA_GPU_DETECTED),
        ("0x038000", ErrorCode.VGA_GPU_DETECTED),
        ("card0", ErrorCode.VGA_GPU_DETECTED),
        ("renderD128", ErrorCode.VGA_GPU_DETECTED),
        ("nvidia", ErrorCode.VGA_GPU_DETECTED),
    ],
)
def test_any_display_device_is_hard_failure(needle, code):
    def runner(command):
        rc, out, err = clean_host(command)
        if "printf 'DRM" in command:
            out = out.replace("PCI\n", "PCI\n" + needle + "\n")
        return rc, out, err

    result = PreflightChecker(runner).check_no_display_device()
    assert not result.ok
    assert result.code == code


def test_framebuffer_device_is_hard_failure():
    def runner(command):
        rc, out, err = clean_host(command)
        if "printf 'DRM" in command:
            out = out.replace("GPU\n", "GPU\n/dev/fb0\n")
        return rc, out, err

    result = PreflightChecker(runner).check_no_display_device()
    assert not result.ok
    assert result.code == ErrorCode.VGA_GPU_DETECTED


def test_gpu_node_is_hard_failure():
    def runner(command):
        rc, out, err = clean_host(command)
        if "printf 'DRM" in command:
            out = out.replace("GPU\n", "GPU\n/dev/mali0\n")
        return rc, out, err

    result = PreflightChecker(runner).check_no_display_device()
    assert not result.ok


def test_wrong_page_size_is_refused():
    def runner(command):
        if "getconf" in command:
            return 0, "65536", ""
        return clean_host(command)

    checker = PreflightChecker(runner)
    assert not checker.check_page_size().ok


def test_missing_binder_stops_with_one_sentence():
    def runner(command):
        if "binder" in command:
            return 0, "", ""
        return clean_host(command)

    with pytest.raises(PreflightError) as info:
        PreflightChecker(runner).assert_compatible()
    sentence = str(info.value)
    assert "Binder" in sentence
    assert sentence.endswith(".")
    assert sentence.count(".") == 1


def test_missing_ashmem_is_hard_refusal():
    def runner(command):
        if "memfd" in command:
            return 0, "", ""
        return clean_host(command)

    checker = PreflightChecker(runner)
    assert not checker.check_ashmem().ok
    with pytest.raises(PreflightError) as info:
        checker.assert_compatible()
    assert "ashmem" in str(info.value).lower()
    assert "success" not in str(info.value).lower()


def test_missing_dmabuf_is_refused():
    def runner(command):
        if "dma_heap" in command:
            return 0, "", ""
        return clean_host(command)

    assert not PreflightChecker(runner).check_dmabuf().ok


def test_wrong_os_is_refused():
    def runner(command):
        if "os-release" in command:
            return 0, "ubuntu 20.04", ""
        return clean_host(command)

    result = PreflightChecker(runner).check_os()
    assert not result.ok
    assert result.sentence.endswith(".")
    assert "22.04" in result.sentence


def test_old_kernel_is_refused():
    def runner(command):
        if command == "uname -r":
            return 0, "4.19.0-27-amd64", ""
        return clean_host(command)

    assert not PreflightChecker(runner).check_kernel().ok


def test_ipv6_loopback_only_is_refused():
    def runner(command):
        if "if_inet6" in command:
            return 0, "00000000000000000000000000000001 01 80 10 80 lo", ""
        return clean_host(command)

    assert not PreflightChecker(runner).check_ipv6().ok


def test_missing_runtime_is_refused():
    def runner(command):
        if "docker version" in command:
            return 1, "", "docker: not found"
        return clean_host(command)

    assert not PreflightChecker(runner).check_runtime().ok


def test_running_desktop_is_refused():
    def runner(command):
        if "pgrep" in command:
            return 0, "Xorg", ""
        return clean_host(command)

    assert not PreflightChecker(runner).check_no_desktop().ok


def test_small_vps_is_refused():
    def runner(command):
        if "MemTotal" in command:
            return 0, "MemTotal: 900000 kB", ""
        return clean_host(command)

    assert not PreflightChecker(runner).check_memory().ok

"""Production close commits one 256-byte state and one matching 128-byte record."""
import struct

import pytest

from shamaos.flashfs import MINER_CHECKPOINT_MAGIC, ShamaFS
from shamaos.machine_spec import FLASH_WRITE_LIMIT_BYTES
from test_flash_filesystem import FilesystemCPU, DATA, error
from test_flash_supervisor import cpu, firmware, Launch, PowerOff


def sample(generation):
    data = bytearray(range(256))
    struct.pack_into("<7I", data, 0, 0x31524d53, 1, generation, 79, 80, 0, 1)
    struct.pack_into("<I", data, 252, 2)
    return data


def verify(flash, data):
    image = ShamaFS.deserialize(flash)
    assert image.read_file("miner-state.cfg") == data
    i = data[8] * 128
    log = image.read_file("miner-history.log")
    assert log == bytes(i) + data[:128] + bytes(32768-i-128)


@pytest.mark.parametrize("kind", ["Home", "Exit", "Editor", "Files", "Shutdown", "Power"])
def test_miner_departure_commits_matching_snapshot(cpu, kind):
    cpu.switch("miner")
    data = sample(511)
    cpu.memory[0x40b0:0x41b0] = data
    if kind in ("Shutdown", "Power"):
        with pytest.raises(PowerOff):
            cpu.service(0x1000 if kind=="Power" else "SYS_SHUTDOWN")
    else:
        cpu.controls.append({"Home":22, "Exit":23, "Editor":24, "Files":25}[kind])
        with pytest.raises(Launch):
            cpu.service(0x1001)
    data[24] = 0
    verify(cpu.flash, data)
    cpu.boot()
    verify(cpu.flash, data)


def test_close_checkpoint_interruptions_and_both_readers():
    t = FilesystemCPU()
    t.mount()
    fresh = bytes(t.flash)
    data = sample(257)
    t.memory[DATA:DATA+256] = data
    t.writes.clear()
    assert t.call(".fs_entry", (DATA,256), syscall=0x54) == (256,0)
    writes = t.writes.copy()
    commit = writes.index((64, struct.pack("<I",MINER_CHECKPOINT_MAGIC)))
    assert writes.count((64,bytes(4))) == 1
    stage = bytearray(fresh)
    for i,(off,value) in enumerate(writes):
        stage[off:off+len(value)] = value
        expected = data if i>=commit else bytes(256)
        verify(bytes(stage),expected)
        t.flash[:] = stage
        t.memory[:] = bytes(len(t.memory))
        assert t.mount()[1] == 0, i
        verify(t.flash,expected)
        if i == commit:
            frozen = bytes(stage)
            replay = t.writes.copy()
    stage[:] = frozen
    for off,value in replay:
        stage[off:off+len(value)] = value
        t.flash[:] = stage
        assert t.mount()[1] == 0
        verify(t.flash,data)
    # A damaged descriptor, entry or state must never drive a history store.
    block = int.from_bytes(frozen[80:84],"little")
    for off in (68,72,136,140,144,148,152,block*256+8,block*256+255):
        t.flash[:] = frozen
        t.flash[off] ^= 1
        assert t.mount() == error(5) and not t.writes
        with pytest.raises(ValueError):
            ShamaFS.deserialize(t.flash)


def test_invalid_history_or_full_flash_never_partially_checkpoints():
    for full in (False,True):
        t = FilesystemCPU(fill=FLASH_WRITE_LIMIT_BYTES if full else None)
        t.mount()
        t.memory[DATA:DATA+256] = sample(0)
        if not full:
            assert t.enter("FILE_DELETE", t.open("miner-history.log")) == (0,0)
        t.writes.clear()
        assert t.call(".fs_entry", (DATA,256), syscall=0x54) == error(8 if full else 5)
        assert not t.writes

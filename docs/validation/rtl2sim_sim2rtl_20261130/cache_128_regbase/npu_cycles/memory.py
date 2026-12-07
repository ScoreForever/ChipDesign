"""Token timing model of the 16 KiB activation store with model side port.

Data bits are omitted; tags, nibble masks and arbitration state are retained.
step() returns signals immediately BEFORE the edge, then commits next state.
The shared-store wrapper's extra FPGA response register is modeled separately.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class MemoryInputs:
    reset: bool = False
    read_valid: bool = False
    read_addr: int = 0             # nibble address
    rsp_ready: bool = True
    write_valid: bool = False
    write_addr: int = 0            # nibble address
    write_mask: int = 0
    flush: bool = False
    side_valid: bool = False
    side_addr: int = 0             # nibble address, immutable model region


class ActivationStore:
    IDLE, CACHED, FIRST, MEMORY, HELD, RMW = range(6)

    def __init__(self):
        self.cache_stats=[0,0]
        self.state = self.IDLE
        self.head = self.tail = self.count = 0
        self.addresses = [0]*8
        self.masks = [0]*8
        self.cache = [None]*32
        self.saved0 = self.saved1 = 0
        self.high = False
        self.side_wait = self.side_response = False

    def step(self, i: MemoryInputs):
        state, count, head, tail = self.state, self.count, self.head, self.tail
        word0 = (i.read_addr >> 3) & 4095
        word1 = (word0+1) & 4095
        hit0 = self.cache[word0 & 31] == word0
        hit1 = self.cache[word1 & 31] == word1
        second = bool(i.read_addr & 7)
        all_hit = hit0 and (not second or hit1)
        shifted = (i.write_mask & 255) << (i.write_addr & 7)
        low = bool(shifted & 255)
        w0 = ((i.write_addr >> 3)+(not low)) & 4095
        w1 = ((i.write_addr >> 3)+1) & 4095
        mask0 = (shifted if low else shifted >> 8) & 255
        two = low and bool(shifted >> 8)
        last = (tail-1) & 7
        same_tail = count != 0 and self.addresses[last] == w0
        response_slot = state == self.IDLE or (state in (self.CACHED,self.HELD,self.MEMORY) and i.rsp_ready)
        locked = state in (self.FIRST,self.RMW) or (state == self.MEMORY and not i.rsp_ready)
        mask = self.masks[head]
        partial = any(((mask >> n) & 3) in (1,2) for n in (0,2,4,6))
        flushable = count != 0 and (i.flush or count > 1 or mask == 255 or
                      (i.write_valid and mask0 != 0 and not same_tail))
        claim = i.side_valid and self.side_wait
        miss = not i.reset and i.read_valid and not all_hit and response_slot
        urgent = i.flush or count >= 6
        defer = miss and not urgent
        drain = not i.reset and not locked and flushable and not defer and not claim and (not partial or response_slot)
        start_rmw = drain and partial
        pop = (drain and not partial) or (not i.reset and state == self.RMW)
        merge = same_tail and not (pop and count == 1) and mask0 != 0
        pushes = int(mask0 != 0 and not merge) + int(two)
        wr = not i.reset and not locked and 8-count+int(pop) >= pushes and not defer and not start_rmw
        wf = i.write_valid and wr
        rr = not i.reset and not start_rmw and response_slot and (all_hit or (not drain and not wf and not claim))
        rf = i.read_valid and rr
        sram_en = not i.reset and (pop or state == self.FIRST or (rf and not all_hit) or start_rmw)
        sram_addr = self.addresses[head] if pop or start_rmw else self.saved1 if state == self.FIRST else word1 if hit0 else word0
        sr = not i.reset and not (sram_en and (sram_addr >> 11) == ((i.side_addr >> 14) & 1))
        sf = i.side_valid and sr
        result = dict(state=state, count=count, head=head, tail=tail,
                      read_ready=int(rr), write_ready=int(wr), side_ready=int(sr),
                      rsp_valid=int(not i.reset and state in (self.CACHED,self.MEMORY,self.HELD)),
                      side_rsp_valid=int(self.side_response), idle=int(not i.reset and state==self.IDLE and count==0),
                      sram_en=int(sram_en), sram_we=int(pop), sram_addr=sram_addr,
                      side_fire=int(sf), side_wait=int(self.side_wait), hit0=int(hit0),hit1=int(hit1))
        if i.reset:
            self.__init__()
            return result
        if rf:self.cache_stats[int(not all_hit)]+=1
        self.side_response = sf
        self.side_wait = i.side_valid and not sr
        next_state = state
        if state in (self.CACHED,self.HELD) and i.rsp_ready:
            next_state = self.IDLE
        if state in (self.FIRST,self.MEMORY):
            fill = self.saved0 if state == self.FIRST or not self.high else self.saved1
            self.cache[fill & 31] = fill
            if state == self.FIRST:
                self.high = True
                next_state = self.MEMORY
            else:
                next_state = self.IDLE if i.rsp_ready else self.HELD
        if state == self.RMW:
            next_state = self.IDLE
        if pop:
            self.head = (head+1) & 7
        self.count = count + (pushes if wf else 0) - int(pop)
        if wf:
            self.tail = (tail+pushes) & 7
            if mask0:
                if merge:
                    self.masks[last] |= mask0
                else:
                    self.addresses[tail], self.masks[tail] = w0, mask0
            if two:
                at = (tail+int(not merge and mask0 != 0)) & 7
                self.addresses[at], self.masks[at] = w1, (shifted >> 8) & 255
        if start_rmw:
            next_state = self.RMW
        if rf:
            if all_hit:
                next_state = self.CACHED
            else:
                self.saved0,self.saved1 = word0,word1
                self.high = hit0
                next_state = self.FIRST if not hit0 and second and not hit1 else self.MEMORY
        self.state = next_state
        return result


@dataclass(frozen=True)
class SharedInputs:
    reset: bool = False
    model_bytes: int = 1024
    model_read: bool = False
    model_read_addr: int = 0       # byte offset in image
    model_write: bool = False
    model_write_addr: int = 0
    read_valid: bool = False
    read_addr: int = 0            # nibble address
    rsp_ready: bool = True
    write_valid: bool = False
    write_addr: int = 0
    write_mask: int = 0
    flush: bool = False


class SharedStore:
    """Production SIDE_MODEL=1 wrapper, including FPGA response/base registers."""
    def __init__(self, memory='fpga_mem'):
        if memory not in ('fpga_mem','ra1shd','behavioral'):
            raise ValueError('unsupported memory target')
        self.memory = memory
        self.store = ActivationStore()
        self.model_dirty = self.base_valid = self.model_response = False
        self.model_bytes_q = self.model_base_q = 0
        self.base_updates=0

    def step(self, i: SharedInputs):
        fpga = self.memory == 'fpga_mem'
        base_ready = self.base_valid and self.model_bytes_q == i.model_bytes
        base = self.model_base_q
        side_valid = i.model_read and base_ready and not self.model_dirty
        core = self.store.step(MemoryInputs(
            reset=i.reset,read_valid=i.read_valid and base_ready,read_addr=i.read_addr,
            rsp_ready=i.rsp_ready,write_valid=(i.model_write or i.write_valid) and base_ready,
            write_addr=(base+(i.model_write_addr << 1)) & 65535 if i.model_write else i.write_addr,
            write_mask=255 if i.model_write else i.write_mask,
            flush=i.flush or i.model_write or self.model_dirty,
            side_valid=side_valid,side_addr=(base+(i.model_read_addr << 1)) & 65535))
        result=dict(model_read_ready=core['side_fire'],
            model_rsp_valid=int(self.model_response) if fpga else core['side_rsp_valid'],
            model_write_ready=int(core['write_ready'] and base_ready),
            read_ready=int(core['read_ready'] and base_ready),rsp_valid=core['rsp_valid'],
            write_ready=int(core['write_ready'] and not i.model_write and base_ready),
            idle=int(core['idle'] and not self.model_response and base_ready) if fpga else core['idle'],
            model_dirty=int(self.model_dirty),base_ready=int(base_ready),
            store_state=core['state'],store_count=core['count'],
            sram_en=core['sram_en'],sram_we=core['sram_we'],sram_addr=core['sram_addr'],
            side_fire=core['side_fire'])
        if i.reset:
            self.model_dirty=self.base_valid=self.model_response=False
            self.base_updates=0
        else:
            self.base_updates+=int(not base_ready)
            if i.model_write and core['write_ready'] and base_ready:
                self.model_dirty=True
            elif core['idle']:
                self.model_dirty=False
            self.base_valid=True
            self.model_bytes_q=i.model_bytes
            self.model_base_q=((16384-i.model_bytes) << 1) & 65535
            if fpga:self.model_response=bool(core['side_rsp_valid'])
        return result

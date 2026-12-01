"""Cycle-stepped token model of fixed-control-flow ABI 5 programs.

Runs from a normalized empty-cache state with an already resident package.
No RTL measurements or recorded request traces are used by this implementation.
"""
from collections import deque
import hashlib
import struct

from .memory import SharedStore, SharedInputs


class Descriptor:
    def __init__(self, words):
        self.d=words; f=words[0]; self.op=f&255
        if self.op not in range(1,8) or (f>>20)&3 or words[15]!=0x49340f88:
            raise ValueError('unsupported descriptor opcode/format')
        self.mac=self.op in (1,2);self.quant=bool(f&256) or self.op==5
        self.pool=self.mac and bool(f&1024);self.pool1d=bool(f&(1<<14))
        self.depthwise=bool(f&(1<<13));self.src32=bool(f&(1<<11));self.dst32=bool(f&(1<<12))
        self.src=words[1]*2;self.dst=words[2]*2;self.src2=words[11]*2
        self.ih=words[3]&65535;self.iw=words[3]>>16
        self.ic=words[4]&65535;self.oc=words[4]>>16
        self.kh,self.kw,self.sh,self.sw=[(words[5]>>(8*n))&255 for n in range(4)]
        self.pt,self.pl,self.pb,self.pr=[(words[6]>>(8*n))&255 for n in range(4)]
        self.dh=words[10]&65535;self.dw=words[10]>>16;self.pixels=self.dh*self.dw
        self.channels=self.oc if self.mac else self.ic;self.octs=(self.channels+7)//8
        self.rowpad=self.mac and not self.depthwise and self.ic==1 and self.kw<=8 and self.kh>1
        self.groups=(self.kh if self.rowpad else self.kh*self.kw if self.depthwise else
                     (self.kh*self.kw*self.ic+7)//8) if self.mac else 0
        self.positions=self.pixels*(2 if self.pool1d else 4) if self.pool else self.pixels
        self.ow=self.dw*2 if self.pool else self.dw
        self.elem_pool=self.op in (3,6)
        if self.elem_pool and not words[5]:self.kh=self.kw=self.sh=self.sw=2
        self.skew=bool(words[14]>>31)
        if self.skew and (not self.mac or self.pool or not 2<=self.groups<=16):
            raise ValueError('unsupported skew schedule')
        self.phases=[]
        if self.mac:
            if not self.skew:
                for t in range((self.positions+15)//16):
                    for g in range(self.groups):
                        self.phases.append((g,t*16,min(self.positions,(t+1)*16),None,None))
            else:
                table=words[13]|((words[14]&0x0fffffff)<<32)
                e=[(table>>(4*g))&15 for g in range(self.groups-1)]+[16]
                if any(a>=b for a,b in zip([0]+e,e)):raise ValueError('invalid skew table')
                t=0
                while True:
                    for g in range(self.groups):
                        start=max(0,16*t-16+e[g]);end=min(self.positions,16*t+e[g])
                        next_start=max(0,16*t+e[0] if g==self.groups-1 else 16*t-16+e[g+1])
                        first_end=16*t+(e[g-1] if g else 0)
                        self.phases.append((g,start,end,next_start,first_end))
                        if next_start>=self.positions:return
                    t+=1

    def gather(self,g,p,octile):
        if self.pool:
            taps=2 if self.pool1d else 4;out,tap=divmod(p,taps)
            y=(out//self.dw)*(1 if self.pool1d else 2)+(0 if self.pool1d else tap//2)
            x=(out%self.dw)*2+tap%2
        else:y,x=divmod(p,self.ow)
        addresses=[];normalized=[];mask=0
        for r in range(8):
            k=g*8+r
            if self.rowpad:ky,kx,c,valid=g,r,0,r<self.kw
            elif self.depthwise:ky,kx,c,valid=g//self.kw,g%self.kw,r,True
            else:ky,kx,c,valid=k//(self.kw*self.ic),(k//self.ic)%self.kw,k%self.ic,k<self.kh*self.kw*self.ic
            iy=y*self.sh-self.pt+ky;ix=x*self.sw-self.pl+kx
            offset=(ky*self.iw+kx)*self.ic+c
            normalized.append(offset-r)
            addresses.append((self.src+(iy*self.iw+ix)*self.ic+c+(octile*8 if self.depthwise else 0))&65535)
            if valid and 0<=iy<self.ih and 0<=ix<self.iw:mask|=1<<r
        return addresses,normalized,mask


class Core:
    IDLE,FREQ,FWAIT,BASIC,CHECK,PREQ,PWAIT,SETUP,EXECUTE,NEXT=range(10)
    INIT_A,INIT_B,DERIVE=11,12,14

    def __init__(self,package,memory='fpga_mem'):
        self.package=package;self.memory=SharedStore(memory);self.memory_name=memory
        self.descriptors=[Descriptor(struct.unpack_from('<16I',package.image,pc*64)) for pc in range(package.manifest['op_count'])]
        # The image is resident at the SRAM tail, cache/queues empty. Stabilize
        # the FPGA registered base before accepting the core's run pulse.
        for _ in range(3):self.memory.step(SharedInputs(model_bytes=len(package.image)))
        self.state=self.FREQ;self.pc=0;self.fetch=0;self.param=0;self.astep=0
        self.oct=0;self.check_done=False;self.cycle=0
        self.counters=[0]*24;self.mpending=self.apending=False;self.mstreak=self.astreak=0
        self.opstart=0;self.operators=[];self.opwait=[0]*4
        self.begin_tile()

    @property
    def d(self):return self.descriptors[self.pc]

    def begin_tile(self):
        self.slot_busy=[False]*4;self.slot_ready=[False]*4;self.slot_addr=[0]*4
        self.read_slot=0;self.read_lane=0;self.writeq=deque();self.rqpipe=[None]*4
        self.inflight=[0,0];self.bank_ready=[False,False];self.macpipe=[None]*15;self.ret2=None
        self.phase=0;self.ip=0;self.issue_more=True;self.prepare=True;self.prep_left=0
        self.gstate=0;self.gmask=0;self.grow=0;self.gaddr=[0]*8;self.gnorm=[0]*8
        self.lseq=0;self.lstate=0;self.load_row=0;self.req_row=0;self.lout=0;self.lqueue=0
        self.load_more=True;self.load_addr=0;self.req_addr=0
        self.epos=0;self.estate=0;self.elane=0;self.eslot=0;self.tap=0;self.add_second=False
        self.ret_pos=0

    def responses(self):
        s=self.memory.store
        return bool(self.memory.model_response if self.memory_name=='fpga_mem' else s.side_response),s.state in (s.CACHED,s.MEMORY,s.HELD)

    def step(self):
        d=self.d;state=self.state;mresp,aresp=self.responses()
        execute=state==self.EXECUTE
        element_slot_free=not self.slot_busy[self.eslot]
        rq=self.rqpipe[-1];out=self.macpipe[-1];ret2=self.ret2
        post=execute and self.slot_ready[self.read_slot] and len(self.writeq)+sum(x is not None for x in self.rqpipe)<8
        channel=self.oct*8+self.read_lane
        pair=not d.dst32;two=pair and self.read_lane!=7 and channel+1<d.channels
        postlast=channel+(2 if pair else 1)>=d.channels or self.read_lane>=(6 if pair else 7)
        postaddr=(self.slot_addr[self.read_slot]+channel*(8 if d.dst32 else 1))&65535
        posttoken=(postaddr,two)
        push=execute and (rq is not None or (post and not d.quant))
        wt=rq if d.quant else posttoken
        if push:
            at,wtwo=wt;tail=(d.pixels*d.channels+1)//2*2+d.dst-2
            pad=bool(d.pixels&1 and d.channels&1 and at+int(wtwo)==tail)
            write_item=(at,255 if d.dst32 else (7 if pad else 3) if wtwo else (3 if pad else 1))
        mv=False;ma=0;av=False;aa=0;issue=False;slotavail=True;gfull=False;chunk=0
        load_req=False;load_rsp=False;weight_we=False;lpop=False;lpush=False;load_start=False
        phase=None;has_next=False;last=False;first=False;islot=0;reserve=False
        if d.mac:
            if self.issue_more:
                phase=d.phases[self.phase];g,start,end,nstart,fend=phase;p=start+self.ip
                has_next=p+1<end
                last=(p<nstart) if d.skew else g==d.groups-1
                first=(p>=fend) if d.skew else g==0
                islot=(p//(2 if d.pool1d else 4) if d.pool else p)%4
                reserve=not d.pool or p%(2 if d.pool1d else 4)==0
                slotavail=not last or not reserve or not self.slot_busy[islot]
                chunk=sum(1<<r for r in range(self.grow,8) if self.gmask&(1<<r) and self.gnorm[r]==self.gnorm[self.grow])
                gfull=self.gstate==3 or (self.gstate==2 and aresp and (self.gmask&~chunk)==0)
                issue=execute and gfull and self.bank_ready[self.phase%2] and slotavail
            if execute:
                load_start=self.load_more and self.lstate==0 and not self.bank_ready[self.lseq%2] and self.lseq in (self.phase,self.phase+1)
                if self.load_more:
                    lg=d.phases[self.lseq][0]
                    reqzero=not d.depthwise and (self.req_row>=d.kw if d.rowpad else lg*8+self.req_row>=d.kh*d.kw*d.ic)
                    loadzero=not d.depthwise and (self.load_row>=d.kw if d.rowpad else lg*8+self.load_row>=d.kh*d.kw*d.ic)
                    hold=d.depthwise and self.load_row!=0
                    load_req=self.lstate==1 and self.req_row<8 and not reqzero and self.lout+self.lqueue<3
                    load_rsp=mresp and self.lout!=0
                    weight_we=self.lstate==1 and (loadzero or hold or self.lqueue!=0 or load_rsp) and self.inflight[self.lseq%2]==0
                    lpop=weight_we and not loadzero and not hold and self.lqueue!=0
                    lpush=load_rsp and not(weight_we and not loadzero and not hold and self.lqueue==0)
        if state==self.FREQ:mv=True;ma=self.pc*64+self.fetch*4
        elif state==self.FWAIT and mresp and self.fetch!=15:mv=True;ma=self.pc*64+(self.fetch+1)*4
        elif state==self.PREQ:mv=True;ma=d.d[8]+self.param*4
        elif state==self.PWAIT and mresp and self.param!=min(d.channels-1,self.oct*8+7):mv=True;ma=d.d[8]+(self.param+1)*4
        elif load_req:mv=True;ma=self.req_addr
        next_gather=None
        if execute and d.mac and self.issue_more and not self.prepare:
            if self.gstate in (0,1):av=bool(self.gmask);aa=self.gaddr[self.grow]
            elif issue and has_next:
                next_gather=d.gather(phase[0],phase[1]+self.ip+1,self.oct)
                av=bool(next_gather[2]);aa=next_gather[0][(next_gather[2]&-next_gather[2]).bit_length()-1] if av else next_gather[0][0]
        elif execute and not d.mac and self.estate==1:
            av=True;ey,ex=divmod(self.epos,d.dw)
            if d.elem_pool:iy=ey*d.sh+self.tap//d.kw;ix=ex*d.sw+self.tap%d.kw
            else:iy,ix=ey,ex
            aa=((d.src2 if d.op==7 and self.add_second else d.src)+(iy*d.iw+ix)*d.ic*(8 if d.src32 else 1)+(self.oct*8+self.elane)*(8 if d.src32 else 1))&65535
        drained=(not self.writeq and ret2 is None and not any(self.slot_busy) and not any(self.rqpipe) and
                 ((not self.issue_more and not any(self.inflight) and self.lstate==0 and not self.load_more and self.lout==0 and self.lqueue==0) if d.mac else
                  self.epos==d.pixels and self.estate==0))
        wv=execute and bool(self.writeq);wa,wm=self.writeq[0] if self.writeq else (0,0)
        memory=self.memory.step(SharedInputs(model_bytes=len(self.package.image),model_read=mv,model_read_addr=ma,
            read_valid=av,read_addr=aa,write_valid=wv,write_addr=wa,write_mask=wm,flush=execute and drained))
        mf=mv and memory['model_read_ready'];af=av and memory['read_ready'];wf=wv and memory['write_ready']
        pmac=execute and d.mac and self.issue_more and not self.prepare
        waitslot=pmac and not slotavail;waitweight=pmac and slotavail and not self.bank_ready[self.phase%2]
        waitact=pmac and slotavail and self.bank_ready[self.phase%2] and not gfull
        pgather=pmac and (self.gstate==0 or issue and has_next)
        gm=next_gather if issue and has_next else (self.gaddr,self.gnorm,self.gmask)
        selected=[gm[1][r] for r in range(8) if gm[2]&(1<<r)]
        contiguous=len(set(selected))<=1
        # trace uses meaningful request addresses only, making idle wires irrelevant.
        event=dict(cycle=self.cycle,pc=self.pc,state=state,m_valid=int(mv),m_addr=ma if mv else 0,
            m_ready=memory['model_read_ready'],m_rsp=int(mresp),a_valid=int(av),a_addr=aa if av else 0,
            a_ready=int(av and memory['read_ready']),a_rsp=int(aresp),w_valid=int(wv),w_addr=wa if wv else 0,w_mask=wm if wv else 0,
            w_ready=int(wv and memory['write_ready']),issue=int(issue),post=int(post),slot_busy=sum(int(x)<<k for k,x in enumerate(self.slot_busy)),
            slot_ready=sum(int(x)<<k for k,x in enumerate(self.slot_ready)),gstate=self.gstate,lstate=self.lstate,
            prepare=int(self.prepare),memory_idle=memory['idle'])
        # Aggregate event sampling has the RTL's same old-pending semantics.
        increments={0:True,1:mf,2:mv and not memory['model_read_ready'],4:mresp,5:self.mpending and not mresp,
            6:af,7:av and not memory['read_ready'],9:aresp,10:self.apending and not aresp,11:wf,12:issue,
            13:waitact,14:waitweight,15:waitslot,16:execute and d.mac and self.issue_more and self.prepare,
            20:post,21:pgather and gm[2]!=0 and contiguous,22:pgather and gm[2]!=0 and not contiguous,23:pgather and gm[2]==0}
        for k,v in increments.items():self.counters[k]+=int(bool(v))
        self.mstreak=self.mstreak+1 if increments[2] else 0;self.astreak=self.astreak+1 if increments[7] else 0
        self.counters[3]=max(self.counters[3],self.mstreak);self.counters[8]=max(self.counters[8],self.astreak)
        for k,v in ((17,sum(self.slot_busy)),(18,sum(self.bank_ready)),(19,sum(self.inflight))):self.counters[k]=max(self.counters[k],v)
        if mf:self.mpending=True
        elif mresp:self.mpending=False
        if af:self.apending=True
        elif aresp:self.apending=False
        for k,v in enumerate((waitact,waitweight,waitslot,issue)):self.opwait[k]+=int(bool(v))
        self.cycle+=1
        # Advance every fixed-latency pipeline from old values.
        self.rqpipe=[posttoken if post and d.quant else None]+self.rqpipe[:-1]
        itoken=(self.phase%2,last,islot,not d.pool or (phase[1]+self.ip)%(2 if d.pool1d else 4)==(1 if d.pool1d else 3)) if issue else None
        self.macpipe=[itoken]+self.macpipe[:-1]
        if state==self.FREQ:
            if mf:self.state=self.FWAIT
        elif state==self.FWAIT and mresp:
            if self.fetch==15:self.state=self.BASIC
            else:self.fetch+=1;self.state=self.FWAIT if mf else self.FREQ
        elif state==self.BASIC:self.state=self.DERIVE;self.astep=0
        elif state==self.DERIVE:
            self.astep+=1
            if self.astep==8:self.state=self.CHECK;self.check_done=False
        elif state==self.CHECK:
            if not self.check_done:self.check_done=True
            else:self.oct=0;self.param=0;self.astep=0;self.state=self.PREQ if d.mac or d.quant else self.SETUP
        elif state==self.PREQ:
            if mf:self.state=self.PWAIT
        elif state==self.PWAIT and mresp:
            if self.param==min(d.channels-1,self.oct*8+7):self.state=self.SETUP
            else:self.param+=1;self.state=self.PWAIT if mf else self.PREQ
        elif state==self.SETUP:
            if self.astep==0:self.begin_tile()
            self.astep+=1
            if self.astep==10:self.state=self.INIT_A
        elif state==self.INIT_A:self.state=self.INIT_B
        elif state==self.INIT_B:
            self.load_addr=d.d[7]+self.oct*d.groups*(4 if d.depthwise else 32)
            self.ret_pos=d.dst;self.state=self.EXECUTE
        elif execute:
            if wf:self.writeq.popleft()
            if push:self.writeq.append(write_item)
            if post:
                if postlast:self.slot_ready[self.read_slot]=False;self.slot_busy[self.read_slot]=False;self.read_slot=(self.read_slot+1)%4;self.read_lane=0
                else:self.read_lane+=2 if pair else 1
            if d.mac:
                if issue:self.inflight[itoken[0]]+=1
                if out:self.inflight[out[0]]-=1
                if self.prepare and self.issue_more:
                    needed=1 if d.rowpad or d.op==2 or (8 if d.depthwise else d.ic)%8==0 else 8
                    if self.prep_left<needed:self.prep_left+=1
                    else:
                        self.prepare=False;self.gaddr,self.gnorm,self.gmask=d.gather(phase[0],phase[1],self.oct)
                        self.grow=(self.gmask&-self.gmask).bit_length()-1 if self.gmask else 0
                if load_start:self.lstate=1;self.req_row=0;self.req_addr=self.load_addr
                if load_req and mf:self.req_row=8 if d.depthwise else self.req_row+1;self.req_addr+=2 if d.channels-self.oct*8<=4 else 4
                self.lout+=int(load_req and mf)-int(load_rsp);self.lqueue+=int(lpush)-int(lpop)
                if weight_we:
                    lg=d.phases[self.lseq][0];rowbytes=2 if d.channels-self.oct*8<=4 else 4
                    if self.load_row==7 and lg==d.groups-1:self.load_addr=d.d[7]+self.oct*d.groups*(4 if d.depthwise else 32)
                    elif not d.depthwise or self.load_row==7:self.load_addr+=rowbytes
                    if self.load_row==7:
                        self.bank_ready[self.lseq%2]=True;self.lseq+=1;self.load_row=0;self.lstate=0
                        if self.lseq==len(d.phases):self.load_more=False
                    else:self.load_row+=1
                if not event['prepare'] and self.issue_more:
                    if self.gstate==0:self.gstate=3 if not self.gmask else 2 if af else 1
                    elif self.gstate==1 and memory['read_ready']:self.gstate=2
                    elif self.gstate==2 and aresp:
                        self.gmask&=~chunk
                        if self.gmask:self.grow=(self.gmask&-self.gmask).bit_length()-1;self.gstate=1
                        else:self.gstate=3
                if issue:
                    if last and reserve:self.slot_busy[islot]=True
                    if has_next:
                        self.ip+=1;self.gaddr,self.gnorm,self.gmask=next_gather
                        self.grow=(self.gmask&-self.gmask).bit_length()-1 if self.gmask else 0
                        self.gstate=3 if not self.gmask else 2 if af else 1
                    else:
                        self.bank_ready[self.phase%2]=False;self.phase+=1;self.ip=0;self.prepare=True;self.prep_left=0;self.gstate=0
                        if self.phase==len(d.phases):self.issue_more=False
                self.ret2=None
                if out and out[1]:
                    self.ret2=(out[2],out[3],self.ret_pos)
                    if out[3]:self.ret_pos+=d.channels*(8 if d.dst32 else 1)
                if ret2 and ret2[1]:self.slot_ready[ret2[0]]=True;self.slot_addr[ret2[0]]=ret2[2]
            else:
                if self.estate==0:
                    if self.epos<d.pixels and element_slot_free:
                        self.slot_busy[self.eslot]=True;self.elane=0;self.tap=0;self.add_second=False;self.estate=1
                elif self.estate==1 and memory['read_ready']:self.estate=2
                elif self.estate==2 and aresp:self.estate=4
                elif self.estate==4:
                    more=(not self.add_second) if d.op==7 else d.elem_pool and self.tap<d.kh*d.kw-1
                    if more:
                        if d.op==7:self.add_second=True
                        else:self.tap+=1
                        self.estate=1
                    else:
                        self.tap=0;self.add_second=False
                        if not d.src32 or self.elane==7 or self.oct*8+self.elane==d.channels-1:self.estate=3
                        else:self.elane+=1;self.estate=1
                elif self.estate==3:
                    self.slot_addr[self.eslot]=d.dst+self.epos*d.channels*(8 if d.dst32 else 1)
                    self.slot_ready[self.eslot]=True;self.epos+=1;self.eslot=(self.eslot+1)%4;self.estate=0
            if drained and memory['idle']:
                if self.oct==d.octs-1:self.state=self.NEXT
                else:self.oct+=1;self.param=self.oct*8;self.astep=0;self.state=self.PREQ if d.mac or d.quant else self.SETUP
        elif state==self.NEXT:
            self.operators.append([self.opstart,self.cycle,d.d[0],11,*self.opwait])
            if self.pc==len(self.descriptors)-1:self.state=self.IDLE
            else:self.pc+=1;self.fetch=0;self.state=self.FREQ;self.opstart=self.cycle;self.opwait=[0]*4
        return event


def simulate_normalized(package,*,memory='fpga_mem',max_cycles=10000000,trace=False):
    core=Core(package,memory);events=[]
    while core.state!=core.IDLE:
        if core.cycle>=max_cycles:raise TimeoutError('cycle model exceeded limit')
        event=core.step()
        if trace:events.append(event)
    return dict(schema=1,fidelity='cycle-stepped-unvalidated',initial_state='normalized-empty-cache',
                image_hash=hashlib.sha256(package.image).hexdigest(),memory=memory,cycles=core.cycle,
                extra_counters=dict(zip(('cache_hits','cache_misses'),core.memory.store.cache_stats),base_updates=core.memory.base_updates),performance=core.counters,operators=core.operators,events=events)

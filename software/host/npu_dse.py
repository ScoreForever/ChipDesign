"""Bounded compiler search using normalized-state RTL2Sim cycle estimates.

The existing compiler remains responsible for fusion and lifetime legality.
Search varies existing compiler options, legal per-descriptor K-group offsets,
and pinned tensor placements. Winners still require numerical RTL validation.
"""
import copy
import hashlib
import struct
import time

from npu_program import Package,compile_model
from npu_cycles import simulate
from npu_cycles.core import Descriptor


def compile_candidate(model,spec):
    package=compile_model(model,fuse=spec['fuse'],schedule=spec['schedule'],placement=spec.get('placement'))
    image=bytearray(package.image)
    for pc,ends in spec.get('skew',{}).items():
        pc=int(pc)
        if not 0<=pc<package.manifest['op_count']:raise ValueError('invalid schedule PC')
        descriptor=Descriptor(struct.unpack_from('<16I',image,pc*64))
        if not descriptor.mac or descriptor.pool or not 2<=descriptor.groups<=16:
            raise ValueError('descriptor cannot use skew')
        if len(ends)!=descriptor.groups-1 or any(type(e) is not int for e in ends):
            raise ValueError('invalid K-group offset count')
        if any(a>=b for a,b in zip([0]+ends,ends+[16])):raise ValueError('offsets must increase within 1..15')
        table=sum(e<<(4*g) for g,e in enumerate(ends))
        struct.pack_into('<II',image,pc*64+52,table&0xffffffff,(table>>32)|(1<<31))
    return Package(bytes(image),package.manifest)


def search(model,*,budget=32,memory='fpga_mem'):
    if budget<1:raise ValueError('budget must be positive')
    started=time.monotonic();rows=[];rejected=[];packages={};seen=set()

    def propose(spec,label):
        if len(rows)>=budget:return
        try:package=compile_candidate(model,spec)
        except ValueError as exc:
            rejected.append(dict(label=label,reason=str(exc)));return
        identity=hashlib.sha256(package.image).hexdigest()
        if identity in seen:return
        seen.add(identity)
        before=time.monotonic();prediction=simulate(package,memory=memory)
        name=f'c{len(rows):03d}';packages[name]=package
        rows.append(dict(id=name,label=label,spec=copy.deepcopy(spec),image_hash=identity,
            cycles=prediction['cycles'],performance=prediction['performance'],
            model_seconds=time.monotonic()-before,model_bytes=len(package.image),
            activation_peak=package.manifest['activation_peak']))

    def best():return min(rows,key=lambda r:(r['cycles'],r['model_bytes'],r['id']))

    propose(dict(fuse=True,schedule='auto'),'compiler-default')
    if not rows:raise ValueError('default compilation failed')
    # Compare all global on/off/auto settings and a small set of fusion policies.
    for fuse in (True,['requant','relu'],['requant'],False):
        for schedule in ('auto','off','on'):
            propose(dict(fuse=fuse,schedule=schedule),f'fusion={fuse},schedule={schedule}')
    # Coordinate search: each layer uses the current best settings of its peers.
    count=packages[best()['id']].manifest['op_count']
    for pc in range(count):
        package=packages[best()['id']]
        descriptor=Descriptor(struct.unpack_from('<16I',package.image,pc*64))
        g=descriptor.groups
        if not descriptor.mac or descriptor.pool or not 2<=g<=16:continue
        for label,ends in [('early',list(range(1,g))),('late',list(range(17-g,16)))]:
            spec=copy.deepcopy(best()['spec']);spec.setdefault('skew',{})[str(pc)]=ends
            propose(spec,f'pc={pc},skew={label}')
    # Recompile for every placement: compiler checks simultaneous lifetimes,
    # capacity, alignment and safe in-place cases, including provenance scratch.
    tensors=list(packages[best()['id']].manifest['tensors'])
    input_name=model['input']['name']
    for name in tensors:
        if name==input_name:continue
        for base in (32,64,128,8192):
            spec=copy.deepcopy(best()['spec'])
            spec.setdefault('placement',{input_name:0})[name]=base
            propose(spec,f'tensor={name},base={base}')
    selected=best()
    return dict(best=packages[selected['id']],baseline=packages[rows[0]['id']],packages=packages,
                report=dict(memory=memory,initial_state='normalized-empty-cache',budget=budget,
                    baseline=rows[0]['id'],selected=selected['id'],candidates=rows,rejected=rejected,
                    predicted_speedup=rows[0]['cycles']/selected['cycles'],
                    wall_seconds=time.monotonic()-started,
                    selection='bounded greedy search; no claim of global optimality'))

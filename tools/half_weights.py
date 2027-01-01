# Stores big weights with half precision and a Cast back. The phone unpacks them while loading, so it computes as before.
import onnx,sys,numpy as np
from onnx import numpy_helper as nh, helper as h, TensorProto as T
m=onnx.load(sys.argv[1])
casts=[]
for t in list(m.graph.initializer):
    if t.data_type!=T.FLOAT: continue
    a=nh.to_array(t)
    if a.size<1000 or np.abs(a).max()>60000: continue
    n=t.name
    t.CopyFrom(nh.from_array(a.astype(np.float16),n+'_h'))
    casts.append(h.make_node('Cast',[n+'_h'],[n],to=T.FLOAT,name=n+'_cast'))
rest=list(m.graph.node)
del m.graph.node[:]
m.graph.node.extend(casts+rest)
onnx.checker.check_model(m)
onnx.save(m,sys.argv[2])

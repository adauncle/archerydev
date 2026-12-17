import inspect

import openpyxl
from openpyxl.compat import safe_string

print("###VERSION", openpyxl.__version__)
print("###SRC")
print(inspect.getsource(safe_string))
for v in (810000000000000101, 840000000000000107, 9000000000000051, 15,
          999999999999999, 1000000000000000, 9007199254740993):
    print("###SAFE %r -> %r" % (v, safe_string(v)))

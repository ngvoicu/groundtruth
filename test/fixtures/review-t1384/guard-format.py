"""Format the project's existing guard fixture two ways, then query its read-only source linter."""
import sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'test'))
from test_ports import NoDefault, FORBIDDEN
for port in FORBIDDEN:
    with tempfile.TemporaryDirectory() as t:
        p=Path(t)/'fixture.py'
        for layout,sep in [('same line',' '),('one argument per line','\n    ')]:
            p.write_text(f'args = [\n    "--gateway-port",{sep}"{port}",\n]\n')
            print(port,layout,'findings',len(NoDefault().found(t)))

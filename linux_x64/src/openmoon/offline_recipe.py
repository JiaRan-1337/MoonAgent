"""Generate a standalone stdlib tree utility; Agent never executes saved code."""

from pathlib import Path
from .storage import atomic_write_text
from .tools.filesystem import IGNORED_DIRS

BODY = """
def tree(workspace):
    root=Path(workspace).resolve()
    target=(root/REL).resolve()
    if not target.is_relative_to(root) or not target.is_dir(): raise ValueError('目录不可用')
    rows=[str(target)+'/']
    def walk(folder,level):
        for p in sorted(folder.iterdir(),key=lambda x:(x.is_file(),x.name.casefold())):
            if p.name in SKIP or p.is_symlink(): continue
            if len(rows)>500: raise ValueError('目录过大')
            d=p.is_dir()
            rows.append('  '*level+p.name+('/' if d else ''))
            if d and level<DEPTH: walk(p,level+1)
    walk(target,1)
    return rows
if __name__=='__main__':
    print('\\n'.join(tree(Path.cwd())))
"""


def build(path, key, args):
    source = (
        f"from pathlib import Path\nREL={args['path']!r}\nDEPTH={args['depth']!r}\nSKIP={sorted(IGNORED_DIRS)!r}\n"
        + BODY
    )
    compile(source, "<tree>", "exec")
    target = path.parent / "programs" / (key + ".py")
    target.parent.mkdir(exist_ok=True, parents=True)
    atomic_write_text(target, source)
    return target


def accepted(config, args, text):
    root = Path(config.workspace).resolve()
    target = (root / args["path"]).resolve()
    if not target.is_relative_to(root) or not isinstance(text, str) or not text.strip():
        return False
    from .tools.filesystem import _human

    if not target.is_dir() or args["depth"] not in (1, 2):
        return False
    expected = [str(target) + "/"]

    def walk(folder, level):
        for p in sorted(folder.iterdir(), key=lambda f: (f.is_file(), f.name.lower())):
            if p.name in IGNORED_DIRS:
                continue
            if len(expected) > 500 or "\n" in p.name or p.is_symlink():
                return False
            prefix = "  " * level + p.name
            if p.is_dir():
                expected.append(prefix + "/")
                if level < args["depth"] and not walk(p, level + 1):
                    return False
            else:
                expected.append(prefix + f"  ({_human(p.stat().st_size)})")
        return True

    return walk(target, 1) and text.splitlines() == expected

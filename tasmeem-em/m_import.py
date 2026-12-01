# Import an openEMS Octave script (.m) as a TASMEEM EM design (.json).
# First version by Mekhi San (m2json.py); built into the app in version 1.5.
#
# Reads the geometry the script builds: the substrate (the largest dielectric box, with its
# permittivity and loss from the material it uses), copper boxes and polygons on the top, the
# bottom or through the board, the ground plane, microstrip and lumped ports, the frequency
# range and the simulation box. Two kinds of script are known to work: hand-written ones in
# the style of the openEMS tutorials, and the ones Qucs-RFlayout writes for microstrip circuits.
# Anything it cannot read is listed as a note, and the rest of the design is still made.
#
# Nothing in the script is run as code. Expressions are worked out by a small calculator that
# only knows numbers, + - * / ^, brackets, comparisons and a short list of math functions.
#
# Command line:  python3 m_import.py input.m output.json

import ast
import json
import math
import os
import re
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import em_engine as eng

C0 = 299792458.0
EPS0 = 8.8541878128e-12
MUE0 = 4e-7 * math.pi

# values of the cli.* switches in a Qucs-RFlayout script when it is run with no options
CLI_DEFAULTS = {"conductingsheet": True, "preprocess": True, "mesh": True, "highresmesh": True,
                "metalresmesh": True, "thirdsrule": True, "smoothmesh": True, "nf2ff": False, "mur": False,
                "dump_et": False, "dump_ht": False, "dump_jt": False, "dump_cdt": False}


class Unknown(Exception):
    """An expression the calculator cannot work out."""


# ---------------------------------------------------------------- the calculator

def _linspace(a, b, n=100):
    return np.linspace(float(a), float(b), int(n))


def _numel(v):
    return int(np.size(v))


def _mesh_lines(lines, *rest):
    """SmoothMeshLines and friends only add lines between the given ones; the extent is what matters here."""
    return np.unique(np.ravel(np.asarray(lines, float)))


FUNCS = {"sqrt": np.sqrt, "abs": np.abs, "sin": np.sin, "cos": np.cos, "tan": np.tan, "asin": np.arcsin,
         "acos": np.arccos, "atan": np.arctan, "atan2": np.arctan2, "exp": np.exp, "log": np.log,
         "log10": np.log10, "log2": np.log2, "round": np.round, "floor": np.floor, "ceil": np.ceil,
         "fix": np.trunc, "mod": np.mod, "rem": np.fmod, "min": lambda *a: np.min(np.concatenate([np.ravel(x) for x in a])) if len(a) > 1 else np.min(a[0]),
         "max": lambda *a: np.max(np.concatenate([np.ravel(x) for x in a])) if len(a) > 1 else np.max(a[0]),
         "sum": np.sum, "mean": np.mean, "linspace": _linspace, "numel": _numel, "length": _numel,
         "deg2rad": np.deg2rad, "rad2deg": np.rad2deg, "double": float, "real": np.real, "sign": np.sign,
         "SmoothMeshLines": _mesh_lines, "SmoothMeshLines2": _mesh_lines, "AutoSmoothMeshLines": _mesh_lines,
         "unique": np.unique, "sort": np.sort,
         "zeros": lambda *a: np.zeros(tuple(int(v) for v in a) if len(a) > 1 else (int(a[0]), int(a[0]))),
         "ones": lambda *a: np.ones(tuple(int(v) for v in a) if len(a) > 1 else (int(a[0]), int(a[0])))}
CONSTS = {"pi": math.pi, "c0": C0, "C0": C0, "EPS0": EPS0, "MUE0": MUE0, "Z0": math.sqrt(MUE0 / EPS0),
          "true": True, "false": False, "inf": math.inf, "Inf": math.inf, "eps": 2.2e-16}

BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
       ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b, ast.Mod: lambda a, b: a % b}
CMP = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: a < b,
       ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b}


def _node(n, env):
    """Work out one node of a parsed expression. Only plain arithmetic is allowed."""
    if isinstance(n, ast.Expression):
        return _node(n.body, env)
    if isinstance(n, ast.Constant) and isinstance(n.value, (int, float, bool)):
        return n.value
    if isinstance(n, ast.Name):
        if n.id in env:
            return env[n.id]
        if n.id in CONSTS:
            return CONSTS[n.id]
        raise Unknown("unknown name '%s'" % n.id)
    if isinstance(n, ast.BinOp) and type(n.op) in BIN:
        a, b = _node(n.left, env), _node(n.right, env)
        return BIN[type(n.op)](a, b)
    if isinstance(n, ast.UnaryOp):
        v = _node(n.operand, env)
        if isinstance(n.op, ast.USub):
            return -v
        if isinstance(n.op, ast.UAdd):
            return v
        if isinstance(n.op, ast.Not):
            return not v
    if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP:
        return CMP[type(n.ops[0])](_node(n.left, env), _node(n.comparators[0], env))
    if isinstance(n, ast.BoolOp):
        vals = [_node(v, env) for v in n.values]
        return all(vals) if isinstance(n.op, ast.And) else any(vals)
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
        args = [_node(a, env) for a in n.args]
        name = n.func.id
        if name in env and not callable(env[name]):          # Octave indexing: SimBox(1)
            v = np.ravel(np.asarray(env[name], float))
            if len(args) == 1:
                i = int(round(float(args[0])))
                if 1 <= i <= len(v):
                    return float(v[i - 1])
            raise Unknown("index out of range: " + name)
        if name in FUNCS:
            return FUNCS[name](*args)
        raise Unknown("unknown function '%s'" % name)
    raise Unknown("not plain arithmetic")


DOTTED = re.compile(r"\b([A-Za-z_]\w*)((?:\.[A-Za-z_]\w*)+)")
# Octave names that are Python words (Qucs-RFlayout scripts use "lambda") get a trailing _
PY_WORDS = re.compile(r"\b(lambda|in|is|def|class|from|import|global|with|as|yield|pass|return|del|raise|try|"
                      r"except|finally|while|for|elif|assert|break|continue|nonlocal|None|async|await|if|else|"
                      r"and|or|not)\b")


def flatten(name):
    """Sub1.substrate.h -> Sub1_substrate_h (struct fields become plain names), and Octave
    names that Python reserves get a trailing _ (lambda -> lambda_)."""
    return PY_WORDS.sub(r"\1_", DOTTED.sub(lambda m: m.group(0).replace(".", "_"), name))


def _split_top(text, seps):
    """Split text at any character in seps that is not inside brackets or quotes."""
    out, cur, depth, quote = [], "", 0, False
    for ch in text:
        if ch == "'" and depth == 0:
            quote = not quote
        if not quote:
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch in seps and depth == 0:
                out.append(cur)
                cur = ""
                continue
        cur += ch
    out.append(cur)
    return out


def split_items(text):
    """Split the inside of [ ... ] into items. Octave rule: 'a -b' is two items,
    'a - b' and 'a-b' are one; commas and plain spaces separate items. (Mekhi's rule.)"""
    items, cur, depth = [], "", 0
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if depth == 0 and ch == ",":
            items.append(cur)
            cur = ""
        elif depth == 0 and ch.isspace():
            j = i
            while j < n and text[j].isspace():
                j += 1
            prev = cur.rstrip()[-1:] if cur.strip() else ""
            nxt, nxt2 = text[j:j + 1], text[j + 1:j + 2]
            if not cur.strip():
                pass
            elif prev in "+-*/^(" or nxt in "*/^)" or text[j:j + 2] in ("==", "~=", "<=", ">="):
                cur += " "
            elif nxt in "+-" and nxt2 not in (" ", ""):
                items.append(cur)
                cur = ""
            elif nxt in "+-":
                cur += " "
            else:
                items.append(cur)
                cur = ""
            i = j
            continue
        else:
            cur += ch
        i += 1
    if cur.strip():
        items.append(cur)
    return [s.strip() for s in items if s.strip()]


def evaluate(expr, env):
    """Number, vector or 2-row matrix value of an Octave expression, or Unknown."""
    expr = flatten(expr.strip())
    if not expr:
        raise Unknown("empty")
    # x(end) and x(end-9): Octave's "last element" inside an index
    expr = re.sub(r"\b([A-Za-z_]\w*)\(([^()]*\bend\b[^()]*)\)",
                  lambda m: "%s(%s)" % (m.group(1), re.sub(r"\bend\b", "numel(%s)" % m.group(1), m.group(2))), expr)
    if "'" in expr or '"' in expr:
        raise Unknown("text")
    # a range a:b or a:step:b at the top level
    parts = _split_top(expr, ":")
    if len(parts) in (2, 3):
        v = [float(evaluate(x, env)) for x in parts]
        a, step, b = (v[0], 1.0, v[1]) if len(v) == 2 else v
        if step == 0:
            raise Unknown("range with step 0")
        return np.arange(a, b + step * 1e-9, step)
    # a matrix [ ... ] filling the whole expression
    if expr.startswith("[") and _close(expr, 0) == len(expr) - 1:
        rows = [r for r in _split_top(expr[1:-1], ";\n") if r.strip()]
        vals = []
        for r in rows:
            items = [evaluate(x, env) for x in split_items(r)]
            vals.append(np.concatenate([np.ravel(np.asarray(x, float)) for x in items]) if items else np.zeros(0))
        if not vals:
            return np.zeros(0)
        if len(vals) == 1:
            return vals[0]
        if len({len(v) for v in vals}) != 1:
            raise Unknown("rows of different length")
        return np.vstack(vals)
    # brackets inside a bigger expression: work them out first
    i, sub = 0, dict(env)
    while "[" in expr[i:]:
        a = expr.index("[", i)
        b = _close(expr, a)
        if b < 0:
            raise Unknown("unbalanced brackets")
        key = "_m%d" % len([k for k in sub if k.startswith("_m")])
        sub[key] = evaluate(expr[a:b + 1], env)
        expr = expr[:a] + key + expr[b + 1:]
        i = a + len(key)
    py = expr
    py = py.replace(".^", "**").replace(".*", "*").replace("./", "/").replace("^", "**")
    py = py.replace("~=", "!=").replace("&&", " and ").replace("||", " or ")
    py = re.sub(r"~(?!=)", " not ", py).replace("&", " and ").replace("|", " or ")
    try:
        tree = ast.parse(py, mode="eval")
    except SyntaxError:
        raise Unknown("cannot read '%s'" % expr)
    try:
        return _node(tree, sub)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError, IndexError) as e:
        raise Unknown(str(e))


def _close(text, a):
    depth = 0
    for i in range(a, len(text)):
        if text[i] in "([":
            depth += 1
        elif text[i] in ")]":
            depth -= 1
            if depth == 0:
                return i
    return -1


# ---------------------------------------------------------------- reading the script

def strip_comment(line):
    out, quote = [], False
    for i, ch in enumerate(line):
        if ch == "'" and not (i > 0 and (line[i - 1].isalnum() or line[i - 1] in ")]_.'") and not quote):
            quote = True
        elif ch == "'" and quote:
            quote = False
        if ch in "%#" and not quote:
            break
        out.append(ch)
    return "".join(out).strip()


def statements(text):
    """(statement, comment line just above it) pairs, with ... continuations joined, block
    comments removed and several statements on one line split at ';'."""
    out, buf, last_comment, in_block = [], "", "", False
    for raw in text.splitlines():
        s = raw.strip()
        if s in ("%{", "#{"):
            in_block = True
            continue
        if s in ("%}", "#}"):
            in_block = False
            continue
        if in_block:
            continue
        m = re.match(r"\s*[%#]+\s*(.*)", raw)
        if m and not buf:
            c = m.group(1).strip()
            if c and not c.startswith("--"):
                last_comment = c
            continue
        code = strip_comment(raw)
        if code.endswith("..."):
            buf += code[:-3] + " "
            continue
        code = (buf + code).strip()
        buf = ""
        if not code:
            continue
        for part in _split_top(code, ";"):
            part = part.strip()
            if part:
                out.append((part, last_comment))
        last_comment = ""
    return out


BLOCK_START = re.compile(r"^(if|for|while|switch|function|parfor|do|try|unwind_protect)\b")
BLOCK_END = re.compile(r"^(end|endif|endfor|endwhile|endswitch|endfunction|end_try_catch|until|"
                       r"end_unwind_protect|endparfor)\b")


def parse_blocks(stmts, i=0, stop=()):
    """Turn the flat statement list into a tree: ("stmt", text, comment) or
    ("if", [(cond, body), ...], else_body) or ("for", var, range_expr, body) or ("skip", kind)."""
    out = []
    while i < len(stmts):
        s, c = stmts[i]
        word = s.split("(")[0].split()[0] if s.split() else ""
        if BLOCK_END.match(s) or (stop and word in stop):
            return out, i
        m = BLOCK_START.match(s)
        if not m:
            out.append(("stmt", s, c))
            i += 1
            continue
        kind = m.group(1)
        if kind == "if":
            branches, else_body = [], None
            cond = s[2:].strip().rstrip(",")
            body, i = parse_blocks(stmts, i + 1, ("elseif", "else"))
            branches.append((cond, body))
            while i < len(stmts):
                s2 = stmts[i][0]
                if s2.startswith("elseif"):
                    body, i = parse_blocks(stmts, i + 1, ("elseif", "else"))
                    branches.append((s2[6:].strip().rstrip(","), body))
                elif s2.split()[0] == "else" if s2.split() else False:
                    rest = s2[4:].strip().lstrip(",").strip()
                    else_body, i = parse_blocks(stmts, i + 1, ())
                    if rest:
                        else_body.insert(0, ("stmt", rest, ""))
                else:
                    break
            out.append(("if", branches, else_body or []))
            i += 1                                     # past the end
        elif kind in ("for", "parfor"):
            m2 = re.match(r"^(?:par)?for\s*\(?\s*([A-Za-z_]\w*)\s*=\s*(.+?)\)?\s*,?$", s)
            body, i = parse_blocks(stmts, i + 1, ())
            out.append(("for", m2.group(1), m2.group(2), body) if m2 else ("skip", "for loop: " + s))
            i += 1
        else:
            body, i = parse_blocks(stmts, i + 1, ())
            out.append(("skip", kind))
            i += 1
    return out, i


GEOMETRY_CALLS = ("AddBox", "AddPolygon", "AddLinPoly", "AddMSLPort", "AddLumpedPort", "AddMetal",
                  "AddMaterial", "SetMaterialProperty", "AddConductingSheet", "SimBox", "mesh.")


def has_geometry(bodies):
    for body in bodies:
        for node in body:
            if node[0] == "stmt" and any(g in node[1] for g in GEOMETRY_CALLS):
                return True
            if node[0] == "if" and has_geometry([b for _, b in node[1]] + [node[2]]):
                return True
            if node[0] == "for" and has_geometry([node[3]]):
                return True
    return False


# ---------------------------------------------------------------- the importer

class Reader:
    def __init__(self):
        self.env = {}
        self.notes = []
        self.materials = {}     # name -> {"eps": , "kappa": }
        self.metals = set()
        self.dumps = set()
        self.boxes = []         # (property, p1, p2, comment)
        self.polys = []         # (property, points 2xN, z0, z1, comment)
        self.msl = []           # (number, start, stop, excite, comment)
        self.lumped = []        # (number, R, start, stop, direction vector, excite, comment)
        self.nf2ff = False
        self.gauss = None
        self.freq = None
        self.mesh = {"x": [], "y": [], "z": []}
        self.skipped = set()
        self.unit = None
        self.bc = None          # boundary conditions, e.g. ['PML_8', ..., 'PEC', 'MUR'] (xmin xmax ymin ymax zmin zmax)

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def val(self, expr, what):
        try:
            return evaluate(expr, self.env)
        except Unknown as e:
            self.note("could not work out %s (%s): %s" % (what, e, expr[:70]))
            return None

    def run(self, tree):
        for node in tree:
            kind = node[0]
            if kind == "stmt":
                self.statement(node[1], node[2])
            elif kind == "if":
                taken = False
                geometry = has_geometry([b for _, b in node[1]] + [node[2]])
                for cond, body in node[1]:
                    if self.condition(cond, geometry):
                        self.run(body)
                        taken = True
                        break
                if not taken:
                    self.run(node[2])
            elif kind == "for":
                try:
                    values = np.ravel(np.asarray(evaluate(node[2], self.env), float))
                except Unknown as e:
                    self.note("skipped a for loop it could not read (%s): for %s = %s" % (e, node[1], node[2]))
                    continue
                if len(values) > 2000:
                    self.note("skipped a for loop with %d steps" % len(values))
                    continue
                for v in values:
                    self.env[node[1]] = float(v)
                    self.run(node[3])
            elif kind == "skip" and node[1] not in ("function",):
                self.note("skipped a %s block (not translated)" % node[1])

    def set_element(self, name, index, rhs):
        try:
            idx = [int(round(float(evaluate(i, self.env)))) for i in _split_top(index, ",")]
            val = float(np.ravel(evaluate(rhs, self.env))[0])
        except (Unknown, ValueError, TypeError):
            return
        arr = np.array(self.env.get(name, np.zeros(0)), dtype=float)
        if any(i < 1 for i in idx) or len(idx) > 2:
            return
        if len(idx) == 1:
            arr = np.ravel(arr) if arr.ndim <= 1 or 1 in arr.shape else arr
            if arr.ndim == 2:          # linear index into a matrix, column by column like Octave
                flat = arr.flatten(order="F")
                if idx[0] <= flat.size:
                    flat[idx[0] - 1] = val
                    self.env[name] = flat.reshape(arr.shape, order="F")
                return
            if idx[0] > arr.size:
                arr = np.concatenate([arr, np.zeros(idx[0] - arr.size)])
            arr[idx[0] - 1] = val
        else:
            if arr.ndim < 2:
                arr = arr.reshape(1, -1) if arr.size else np.zeros((0, 0))
            r, c = idx
            if r > arr.shape[0] or c > arr.shape[1]:
                grown = np.zeros((max(r, arr.shape[0]), max(c, arr.shape[1])))
                grown[:arr.shape[0], :arr.shape[1]] = arr
                arr = grown
            arr[r - 1, c - 1] = val
        self.env[name] = arr

    def condition(self, cond, geometry=True):
        cond = cond.strip()
        m = re.match(r"^cli\.(\w+)$", cond)
        if m:
            return CLI_DEFAULTS.get(m.group(1), False)
        try:
            return bool(np.all(evaluate(cond, self.env)))
        except Unknown:
            if geometry:
                self.note("could not decide 'if %s', so its first branch was used" % cond[:60])
            return True

    def args(self, stmt, fn):
        i = stmt.index(fn + "(")
        j = _close(stmt, i + len(fn))
        inner = stmt[i + len(fn) + 1:j]
        return [a.strip() for a in _split_top(inner, ",")]

    def name_arg(self, a):
        a = a.strip()
        if len(a) >= 2 and a[0] == a[-1] and a[0] in "'\"":
            return a[1:-1]
        return None

    def statement(self, s, comment):
        if re.match(r"^(close|clear|clc|disp|figure|hold|plot|grid|title|xlabel|ylabel|legend|drawnow|"
                    r"fprintf|printf|warning|addpath|confirm_recursive_rmdir|axis|subplot)\b", s):
            return
        if s.startswith("physical_constants"):
            return
        for fn in ("AddMaterial", "AddMetal", "AddConductingSheet", "AddDump", "AddProbe", "AddLumpedElement",
                   "AddExcitation"):
            if fn + "(" in s:
                a = self.args(s, fn)
                nm = self.name_arg(a[1]) if len(a) > 1 else None
                if nm:
                    if fn == "AddMaterial":
                        self.materials.setdefault(nm, {"eps": 1.0, "kappa": 0.0})
                    elif fn in ("AddMetal", "AddConductingSheet"):
                        self.metals.add(nm)
                    elif fn == "AddLumpedElement":
                        self.dumps.add(nm)
                        self.note("lumped element '%s' (a resistor, capacitor or coil) is not translated" % nm)
                    else:
                        self.dumps.add(nm)
                return
        if "SetMaterialProperty(" in s:
            a = self.args(s, "SetMaterialProperty")
            nm = self.name_arg(a[1]) if len(a) > 1 else None
            if nm:
                mat = self.materials.setdefault(nm, {"eps": 1.0, "kappa": 0.0})
                for k in range(2, len(a) - 1, 2):
                    key = (self.name_arg(a[k]) or "").lower()
                    if key in ("epsilon", "kappa"):
                        v = self.val(a[k + 1], "the %s of '%s'" % (key, nm))
                        if v is not None:
                            mat["eps" if key == "epsilon" else "kappa"] = float(np.ravel(v)[0])
            return
        if "AddBox(" in s:
            a = self.args(s, "AddBox")
            nm = self.name_arg(a[1]) if len(a) > 4 else None
            p1, p2 = (self.val(a[3], "a box corner"), self.val(a[4], "a box corner")) if nm else (None, None)
            if nm and p1 is not None and p2 is not None and np.size(p1) == 3 and np.size(p2) == 3:
                self.boxes.append((nm, [float(v) for v in np.ravel(p1)], [float(v) for v in np.ravel(p2)], comment))
            elif nm:
                self.note("a box of '%s' was not translated: %s" % (nm, s[:80]))
            return
        for fn in ("AddPolygon", "AddLinPoly"):
            if fn + "(" in s:
                a = self.args(s, fn)
                nm = self.name_arg(a[1]) if len(a) > 5 else None
                if not nm:
                    self.note("a polygon was not translated: " + s[:80])
                    return
                normal = self.val(a[3], "a polygon direction")
                if fn == "AddPolygon":
                    pts, elev = self.val(a[4], "polygon corners"), self.val(a[5], "a polygon height")
                    length = 0.0
                else:
                    elev, pts = self.val(a[4], "a polygon height"), self.val(a[5], "polygon corners")
                    length = self.val(a[6], "a polygon thickness") if len(a) > 6 else 0.0
                if normal is None or pts is None or elev is None or length is None:
                    return
                if not np.allclose(np.ravel(normal), [2]) and not (np.size(normal) == 3 and
                                                                   np.allclose(np.ravel(normal), [0, 0, 1])):
                    self.note("polygon of '%s' is not flat on the board (only z-normal polygons are translated)" % nm)
                    return
                pts = np.asarray(pts, float)
                if pts.ndim != 2 or 2 not in pts.shape:
                    self.note("polygon of '%s': the corners are not a 2-row list" % nm)
                    return
                if pts.shape[0] != 2:
                    pts = pts.T
                z0, z1 = sorted((float(elev), float(elev) + float(length)))
                self.polys.append((nm, pts, z0, z1, comment))
                return
        if "AddCylinder(" in s or "AddSphere(" in s or "AddCurve(" in s or "AddWire(" in s or \
                "AddRotPoly(" in s or "ImportSTL(" in s:
            fn = s[s.index("Add") if "Add" in s else 0:].split("(")[0]
            self.note("%s is not translated (the app builds with rectangles, tapers, arcs and polygons)" % fn)
            return
        if "AddMSLPort(" in s:
            a = self.args(s, "AddMSLPort")
            try:
                nr = int(round(float(evaluate(a[2], self.env))))
                p1, p2 = evaluate(a[4], self.env), evaluate(a[5], self.env)
            except (Unknown, IndexError) as e:
                self.note("a microstrip port was not translated (%s): %s" % (e, s[:80]))
                return
            exc = False
            for k in range(8, len(a) - 1):
                if (self.name_arg(a[k]) or "").lower() == "exciteport":
                    try:
                        exc = bool(evaluate(a[k + 1], self.env))
                    except Unknown:
                        exc = True
            self.msl.append((nr, list(np.ravel(p1)), list(np.ravel(p2)), exc, comment))
            return
        if "AddLumpedPort(" in s:
            a = self.args(s, "AddLumpedPort")
            try:
                nr = int(round(float(evaluate(a[2], self.env))))
                R = float(evaluate(a[3], self.env))
                p1, p2 = evaluate(a[4], self.env), evaluate(a[5], self.env)
                d = np.ravel(evaluate(a[6], self.env))
            except (Unknown, IndexError) as e:
                self.note("a lumped port was not translated (%s): %s" % (e, s[:80]))
                return
            exc = True
            if len(a) > 7:
                try:
                    exc = bool(np.size(evaluate(a[7], self.env)) and np.all(evaluate(a[7], self.env)))
                except Unknown:
                    exc = None              # e.g. find(cli.active_ports == 1): decided later (port 1)
            self.lumped.append((nr, R, list(np.ravel(p1)), list(np.ravel(p2)), list(d), exc, comment))
            return
        m = re.match(r"^(?:BC\s*=\s*|FDTD\s*=\s*SetBoundaryCond\s*\(\s*FDTD\s*,\s*)\{(.*)\}", s)
        if m:
            items = re.findall(r"'([^']*)'|\"([^\"]*)\"|(-?\d+)", m.group(1))
            bc = [a or b or c for a, b, c in items]
            if len(bc) == 6:
                self.bc = bc
            return
        if "DefineRectGrid(" in s:
            a = self.args(s, "DefineRectGrid")
            if len(a) > 1:
                try:
                    self.unit = float(evaluate(a[1], self.env))
                except Unknown:
                    pass
            return
        if "CreateNF2FFBox(" in s:
            self.nf2ff = True
            return
        if "SetGaussExcite(" in s:
            a = self.args(s, "SetGaussExcite")
            try:
                self.gauss = (float(evaluate(a[1], self.env)), float(evaluate(a[2], self.env)))
            except (Unknown, IndexError):
                pass
            return
        m = re.match(r"^freq\s*=\s*linspace\s*\((.+)\)$", s)
        if m:
            a = _split_top(m.group(1), ",")
            try:
                self.freq = (float(evaluate(a[0], self.env)), float(evaluate(a[1], self.env)))
            except (Unknown, IndexError):
                self.note("could not read the frequency range: " + s)
            return
        m = re.match(r"^mesh\.([xyz])\s*=\s*(.+)$", s)
        if m:
            ax, rhs = m.groups()
            env = dict(self.env)
            for k in "xyz":
                env["mesh_" + k] = np.asarray(self.mesh[k], float)
            try:
                self.mesh[ax] = [float(v) for v in np.ravel(evaluate(rhs, env))]
                self.env["mesh_" + ax] = np.asarray(self.mesh[ax], float)
            except Unknown:
                pass                        # mesh lines are only used for the size of the box
            return
        m = re.match(r"^([A-Za-z_][\w.]*)\s*\(([^()=]+)\)\s*=\s*([^=].*)$", s)
        if m:                               # one element: start(3) = 0, p(1, 2) = 5
            self.set_element(flatten(m.group(1)), m.group(2), m.group(3))
            return
        m = re.match(r"^([A-Za-z_][\w.]*)\s*=\s*(.+)$", s)
        if m and not re.match(r"^\[", s):
            name, rhs = m.groups()
            if name in ("CSX", "FDTD", "mesh", "BC", "nf2ff") or name.startswith(("cli.", "CSX.")) or "(" in rhs \
                    and re.match(r"^(InitCSX|InitFDTD|DefineRectGrid|SmoothMesh|DetectEdges|SetBoundaryCond|"
                                 r"WriteOpenEMS|RunOpenEMS|calcPort|CalcNF2FF|AutoSmoothMeshLines|"
                                 r"AddExcitation|SetExcitation)", rhs.strip()):
                return
            try:
                self.env[flatten(name)] = evaluate(rhs, self.env)
            except Unknown:
                pass                        # text, structs and plots are not needed


def translate(text, name="Imported design"):
    """Design dict (as clean_project returns it) and a list of notes."""
    r = Reader()
    lines = text.splitlines()
    # Qucs-RFlayout scripts hold the plotting helpers first; the design starts at the last
    # "%%%% VARIABLES" marker (Mekhi's rule)
    marks = [i for i, s in enumerate(lines) if s.strip() == "%%%% VARIABLES"]
    if marks:
        lines = lines[marks[-1]:]
    tree, _ = parse_blocks(statements("\n".join(lines)))
    r.run(tree)
    notes = r.notes

    # ---- lengths: the script's unit (DefineRectGrid) to mm, the app's unit
    unit = r.unit
    if unit is None:
        u = r.env.get("unit")
        unit = float(u) if u is not None and not isinstance(u, bool) and np.size(u) == 1 and float(u) > 0 else 1e-3
        if "unit" not in r.env:
            notes.append("no length unit found in the script, so lengths were read as mm")
    k = unit / 1e-3
    if abs(k - 1) > 1e-12:
        notes.append("lengths were converted from the script's unit (%g m) to mm" % unit)
        sc = lambda v: [float(x) * k for x in v]
        r.boxes = [(nm, sc(p1), sc(p2), c) for nm, p1, p2, c in r.boxes]
        r.polys = [(nm, np.asarray(pts, float) * k, z0 * k, z1 * k, c) for nm, pts, z0, z1, c in r.polys]
        r.msl = [(n, sc(p1), sc(p2), e, c) for n, p1, p2, e, c in r.msl]
        r.lumped = [(n, R, sc(p1), sc(p2), d, e, c) for n, R, p1, p2, d, e, c in r.lumped]
        r.mesh = {ax: sc(v) for ax, v in r.mesh.items()}
        if isinstance(r.env.get("SimBox"), np.ndarray):
            r.env["SimBox"] = r.env["SimBox"] * k

    # ---- the substrate: the biggest box of a dielectric material
    def vol(b):
        return abs(np.prod([b[2][k] - b[1][k] for k in range(3)]))
    diel = [b for b in r.boxes if b[0] in r.materials and r.materials[b[0]]["eps"] > 1.0001]
    if not diel:
        diel = [b for b in r.boxes if "substrate" in b[0].lower() or "sub" in b[0].lower().split(".")[0]]
    if not diel:
        if any(n[0] == "skip" and n[1] == "function" for n in tree[:3]) and not r.boxes:
            raise ValueError("This file is an Octave function (it takes inputs), not a script, so there is nothing to "
                             "read without running it. Import the script that calls it, or a copy with the inputs "
                             "written in as values.")
        raise ValueError("No substrate found: the script has no box made of a dielectric material.")
    sub = max(diel, key=vol)
    for b in diel:
        if b is not sub and vol(b) > 1e-9:
            notes.append("dielectric box '%s' is not the main substrate and was not translated" % b[0])
    x0s, x1s = sorted((sub[1][0], sub[2][0]))
    y0s, y1s = sorted((sub[1][1], sub[2][1]))
    z0s, z1s = sorted((sub[1][2], sub[2][2]))
    SL, SW, SH = x1s - x0s, y1s - y0s, z1s - z0s
    cx, cy = (x0s + x1s) / 2, (y0s + y1s) / 2
    if abs(cx) > 1e-9 or abs(cy) > 1e-9 or abs(z0s) > 1e-9:
        notes.append("the board was moved so its center is at the origin and its bottom at z = 0 "
                     "(shift x %.3f, y %.3f, z %.3f mm)" % (0.0 - cx + 0.0, 0.0 - cy + 0.0, 0.0 - z0s + 0.0))

    # ---- frequency range
    if r.freq:
        f_lo, f_hi = r.freq
    elif "fstart" in r.env and "fstop" in r.env:
        f_lo, f_hi = float(r.env["fstart"]), float(r.env["fstop"])
    elif "f_start" in r.env and "f_stop" in r.env:
        f_lo, f_hi = float(r.env["f_start"]), float(r.env["f_stop"])
    elif r.gauss:
        f_lo, f_hi = max(r.gauss[0] - r.gauss[1], 0.05 * r.gauss[0]), r.gauss[0] + r.gauss[1]
        notes.append("no frequency range found; used the range of the excitation pulse")
    else:
        f_lo = f_hi = 0.0
        notes.append("no frequency range found; set it in step 2")

    # ---- material of the substrate
    mat = r.materials.get(sub[0])
    eps = mat["eps"] if mat and mat["eps"] > 1.0001 else None
    if eps is None:
        for k in ("epsR", "eps_r", "epsilon_r", "er", "Er", "substrate_epsR", "Sub1_substrate_Er"):
            if k in r.env and np.size(r.env[k]) == 1:
                eps = float(r.env[k])
                break
    if eps is None:
        eps = 1.0
        notes.append("the substrate permittivity was not found; set it in step 1")
    tand = None
    for k in ("tanD", "tand", "tan_d", "tan_delta", "substrate_tanD", "Sub1_substrate_tand"):
        if k in r.env and np.size(r.env[k]) == 1:
            tand = float(r.env[k])
            break
    if tand is None and mat and mat["kappa"] > 0:
        f_k = r.gauss[0] if r.gauss else (f_lo + f_hi) / 2
        tand = mat["kappa"] / (2 * math.pi * f_k * EPS0 * eps) if f_k > 0 else 0.0
        notes.append("loss tangent %.4f worked out from the substrate conductivity at %.3f GHz" % (tand, f_k / 1e9))
    tand = tand or 0.0

    # ---- copper: top, bottom, through; a bottom box over the whole board is the ground plane
    tol = max(0.1 * SH, 0.05)

    def layer_of(za, zb):
        za, zb = sorted((za - z0s, zb - z0s))
        if abs(za - SH) <= tol and abs(zb - SH) <= tol:
            return "top"
        if abs(za) <= tol and abs(zb) <= tol:
            return "bottom"
        if abs(za) <= tol and abs(zb - SH) <= tol:
            return "through"
        return None

    used = {}

    def label(prop, comment, k):
        if re.match(r"^[A-Za-z]+\d+$", prop):
            return prop
        if 0 < len(comment) <= 30:
            return comment[:1].upper() + comment[1:]
        used[prop] = used.get(prop, 0) + 1
        return "%s %d" % (prop[:1].upper() + prop[1:], used[prop])

    ground = False
    zmesh = r.mesh.get("z") or []
    if r.bc and str(r.bc[4]).upper() in ("PEC", "0") and zmesh and abs(min(zmesh) - z0s) <= tol:
        ground = True
        notes.append("the ground is the script's PEC boundary right under the substrate; it became the ground plane")
    shapes = []
    metal_props = r.metals | {b[0] for b in r.boxes if b[0] not in r.materials and b[0] not in r.dumps}
    for k, (prop, p1, p2, comment) in enumerate(r.boxes, 1):
        if prop not in metal_props or prop in r.materials:
            continue
        lay = layer_of(p1[2], p2[2])
        xa, xb = sorted((p1[0], p2[0]))
        ya, yb = sorted((p1[1], p2[1]))
        if lay is None:
            notes.append("metal box '%s' is not on the board's top, bottom or through it, so it was skipped" % prop)
            continue
        if xb - xa < 1e-9 or yb - ya < 1e-9:
            notes.append("metal '%s' has no area seen from above (a wire or a side wall), so it was skipped" % prop)
            continue
        if lay == "bottom" and xa <= x0s + 1e-6 and xb >= x1s - 1e-6 and ya <= y0s + 1e-6 and yb >= y1s - 1e-6:
            ground = True
            continue
        shapes.append({"type": "rectangle", "name": label(prop, comment, k), "layer": lay,
                       "x": (xa + xb) / 2 - cx, "y": (ya + yb) / 2 - cy, "length": xb - xa, "width": yb - ya})
    for k, (prop, pts, za, zb, comment) in enumerate(r.polys, 1):
        if prop in r.materials:
            notes.append("a dielectric polygon of '%s' was not translated" % prop)
            continue
        lay = layer_of(za, zb)
        if lay is None:
            notes.append("polygon of '%s' is not on the board's top, bottom or through it, so it was skipped" % prop)
            continue
        shapes.append({"type": "polygon", "name": label(prop, comment, len(shapes) + 1), "layer": lay,
                       "points": [[float(x - cx), float(y - cy)] for x, y in zip(pts[0], pts[1])]})

    # ---- ports
    ports, excited = [], []

    def touching(px, py):
        best, best_d = None, 1e9
        for s in shapes:
            if s.get("layer") not in eng.ON_TOP:
                continue
            xs, ys = eng.shape_outline(s)
            d = math.hypot(max(min(xs) - px, 0, px - max(xs)), max(min(ys) - py, 0, py - max(ys)))
            if d < best_d:
                best, best_d = s, d
        return best, best_d

    for nr, p1, p2, exc, comment in sorted(r.msl, key=lambda t: t[0]):
        # openEMS draws the strip under a microstrip port itself; the app wants it as a shape
        xa, xb = sorted((p1[0], p2[0]))
        ya, yb = sorted((p1[1], p2[1]))
        covered = all(any(s.get("layer") in eng.ON_TOP and eng.point_in_shape(qx - cx, qy - cy, s) for s in shapes)
                      for qx, qy in [(xa, ya), (xb, ya), (xa, yb), (xb, yb), ((xa + xb) / 2, (ya + yb) / 2)])
        if xb - xa > 1e-9 and yb - ya > 1e-9 and not covered and \
                layer_of(max(p1[2], p2[2]), max(p1[2], p2[2])) == "top":
            shapes.append({"type": "rectangle", "name": "Port %d line" % nr, "layer": "top",
                           "x": (xa + xb) / 2 - cx, "y": (ya + yb) / 2 - cy, "length": xb - xa, "width": yb - ya})
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        if abs(dx) >= abs(dy):
            sign, axis, length, width = ("-" if dx < 0 else "+"), "x", abs(dx), abs(dy)
            x, y = p1[0] - cx, (p1[1] + p2[1]) / 2 - cy
        else:
            sign, axis, length, width = ("-" if dy < 0 else "+"), "y", abs(dy), abs(dx)
            x, y = (p1[0] + p2[0]) / 2 - cx, p1[1] - cy
        ports.append({"x": x, "y": y, "width": width, "length": length, "direction": sign + axis,
                      "impedance": 50.0, "type": "msl"})
        excited.append(exc)
    for nr, R, p1, p2, d, exc, comment in sorted(r.lumped, key=lambda t: t[0]):
        if not (np.size(d) == 3 and abs(d[2]) > 0.5) and not (np.size(d) == 1 and int(d[0]) == 2):
            notes.append("lumped port %d is not vertical (from the ground up to the copper), so it was skipped" % nr)
            continue
        px, py = (p1[0] + p2[0]) / 2 - cx, (p1[1] + p2[1]) / 2 - cy
        s, dist = touching(px, py)
        if s is None or dist > 0.5:
            notes.append("lumped port %d does not touch any top copper, so it was skipped" % nr)
            continue
        xs, ys = eng.shape_outline(s)
        # start on the edge of that copper nearest the port, pointing into it
        cands = [(abs(px - min(xs)), min(xs), "+x"), (abs(px - max(xs)), max(xs), "-x"),
                 (abs(py - min(ys)), min(ys), "+y"), (abs(py - max(ys)), max(ys), "-y")]
        gap, edge, direction = min(cands)
        if gap > 1.0 and dist == 0:
            # a probe feed in the middle of the copper (a coax pin through the board): keep it there
            w = max(abs(p2[1] - p1[1]), 0.2)
            ports.append({"x": px - eng.LUMPED_LEN / 2, "y": py, "width": w, "length": eng.LUMPED_LEN,
                          "direction": "+x", "impedance": R, "type": "lumped"})
            excited.append(exc)
            notes.append("lumped port %d is a probe feed inside '%s'; it became a lumped port at (%.2f, %.2f) mm"
                         % (nr, s["name"], px, py))
            continue
        across = abs(p2[1] - p1[1]) if direction[1] == "x" else abs(p2[0] - p1[0])
        extent = (max(xs) - min(xs)) if direction[1] == "x" else (max(ys) - min(ys))
        width = across if across > 1e-6 else ((max(ys) - min(ys)) if direction[1] == "x" else (max(xs) - min(xs)))
        x, y = (edge, py) if direction[1] == "x" else (px, edge)
        ports.append({"x": x, "y": y, "width": width, "length": min(eng.LUMPED_LEN, extent),
                      "direction": direction, "impedance": R, "type": "lumped"})
        excited.append(exc)
        if dist > 1e-6 or abs((edge - (px if direction[1] == "x" else py))) > 0.2:
            notes.append("lumped port %d was placed at the end of '%s' (%.2f mm from where the script has it)"
                         % (nr, s["name"], max(dist, abs(edge - (px if direction[1] == "x" else py)))))
    if not shapes and not ports:
        raise ValueError("The script has a substrate but no copper or ports the app can use. It probably builds "
                         "3D or curved parts (waveguides, horns, wires, cylinders), which the app does not draw.")
    if not ports:
        notes.append("no port found; add one in step 4")
    excite = 1
    for i, e in enumerate(excited, 1):
        if e:
            excite = i
            break

    # ---- simulation box: from the script's mesh lines or SimBox, otherwise automatic
    airbox, auto = [0.0, 0.0, 0.0], True
    if all(len(r.mesh[k]) >= 2 for k in "xyz"):
        mx, my, mz = r.mesh["x"], r.mesh["y"], r.mesh["z"]
        bx = 2 * max(abs(min(mx) - cx), abs(max(mx) - cx))
        by = 2 * max(abs(min(my) - cy), abs(max(my) - cy))
        bz = max(-3 * (min(mz) - z0s), 1.5 * (max(mz) - z0s))
        if bx > SL and by > SW and bz > SH:
            airbox, auto = [round(bx, 3), round(by, 3), round(bz, 3)], False
    elif isinstance(r.env.get("SimBox"), np.ndarray) and np.size(r.env["SimBox"]) == 3:
        airbox, auto = [float(v) for v in np.ravel(r.env["SimBox"])], False
    if auto:
        notes.append("simulation box not in the script; the app sets it automatically")
    else:
        notes.append("simulation box %.0f x %.0f x %.0f mm taken from the script (step 2 can switch it to "
                     "automatic)" % tuple(airbox))

    design = {
        "name": name,
        "board": {"length": SL, "width": SW, "thickness": SH, "epsR": eps, "tanD": tand, "ground": ground},
        "airbox": airbox, "airbox_auto": auto,
        "freq": {"start": f_lo / 1e9, "stop": f_hi / 1e9},
        "mesh": "normal",
        "shapes": shapes,
        "ports": ports,
        "excite": excite,
        "farfield": bool(r.nf2ff),
    }
    if not r.nf2ff:
        notes.append("the script makes no far-field box, so the far field is off (turn it on in step 4 for an antenna)")
    if len(ports) > 1:
        notes.append("%d ports: port %d is driven and the others are matched loads, so you get S%d%d and the "
                     "transmission to every other port. Choose all ports in step 4 for the full matrix."
                     % (len(ports), excite, excite, excite))

    def rnd(o):
        if isinstance(o, float):
            return round(o, 6)
        if isinstance(o, list):
            return [rnd(v) for v in o]
        if isinstance(o, dict):
            return {k: rnd(v) for k, v in o.items()}
        return o
    q, problem = eng.clean_project(rnd(design))
    if problem:
        raise ValueError("the translated design is not valid: " + problem)
    xl, yl = eng.edge_lines(q)
    gaps = [v for v in (eng.smallest_gap(xl), eng.smallest_gap(yl)) if v is not None]
    if gaps and min(gaps) < eng.MESH_QUALITY["normal"][1] - 1e-6:
        q["mesh"] = "fine"
        notes.append("the smallest strip or gap is %.3g mm, so the fine mesh was chosen (the normal mesh is too "
                     "coarse for it)" % min(gaps))
    return q, notes


def translate_file(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    return translate(text, os.path.splitext(os.path.basename(path))[0])


def main():
    if len(sys.argv) != 3:
        print("usage: python3 m_import.py input.m output.json")
        sys.exit(1)
    try:
        design, notes = translate_file(sys.argv[1])
    except ValueError as e:
        print("Could not import: %s" % e)
        sys.exit(1)
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump(design, f, indent=2)
    print("Wrote %s: %d shapes, %d port(s)" % (sys.argv[2], len(design["shapes"]), len(design["ports"])))
    for n in notes:
        print("note:", n)
    print("Not translated: solver settings, mesh lines and plotting. The simulator picks those itself.")


if __name__ == "__main__":
    main()

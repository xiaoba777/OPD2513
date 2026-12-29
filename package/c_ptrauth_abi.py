# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unify C-ABI callback function-pointer ptrauth schemas across C and C++ TUs.

On arm64e with -fptrauth-calls (and -fptrauth-function-pointer-type-discrimination
in the XNU recipe), Clang signs unannotated C function pointers with key ASIA and
discriminator 0 (`paciza` / `blraaz`), whereas unannotated C++ function pointers
default to a type-hash discriminator (`pacia` with type hash / `blraa`). Pure C
kits whose callback tables or callback arguments cross into C++ callers therefore
fail IA-key authentication on C `blraaz` call sites.

Two rules from Clang's `__ptrauth` model drive the fix:
  1. Struct fields accept `__ptrauth(0, 0, 0)` directly and honor it on storage
     (`paciza` store / `autiza` or `blraaz` use). Adding it to shared struct fields
     forces BOTH C and C++ to store and load these function pointers with key ASIA
     + discriminator 0 (pointer width and struct layout are unchanged). Function
     pointer *typedefs* themselves are left unannotated, because Clang rejects
     using a `__ptrauth`-carrying typedef name in function parameter position
     (`parameter type may not be qualified with '__ptrauth'` in both .h and .c).
     Instead each typedef gets a `Name__iceland_pa` companion typedef and only
     struct fields of type `Name` switch to that companion type; parameters keep
     the original unannotated typedef (disc 0 in C, bridged if called from C++).
  2. Top-level `__ptrauth` on a function *parameter* is either a compile error
     (written directly) or silently stripped (via typedef). So for the handful of
     C-defined functions whose callback parameter is also invoked from C++, we
     bridge the parameter through a one-field `__ptrauth(0, 0, 0)` struct passed
     by value: the C++ inline wrapper initializes the struct field (which signs
     the incoming C++ pointer with ASIA/disc=0), and the C bridge function loads
     the field and forwards it to the C function as a disc-0 C function pointer.
     Parameters of header `static inline` functions and pure C++-only functions
     share the same TU/language schema on both sides and are left untouched.
"""
import hashlib
import re
from pathlib import Path

_DECL_RE = re.compile(r'\(\s*\*\s*(?!__ptrauth\b)([A-Za-z_]\w*)\s*\)(?=\s*\()')
_C_KEYWORDS = {
    'if', 'while', 'for', 'switch', 'return', 'sizeof', 'decltype', '__attribute__',
    'void', 'char', 'short', 'int', 'long', 'signed', 'unsigned', 'float', 'double',
    'const', 'volatile', 'struct', 'union', 'enum', 'size_t', 'ssize_t', 'ptrdiff_t',
}
# C-defined functions with callback parameters that are called from C++ TUs.
_BRIDGE_FUNCTIONS = {
    'geni_i2c_recover', 'AdrenoHfiInitializeStopped', 'AdrenoHfiExchange',
    'qcom_glink_init', 'qcom_qmp_init',
    # QcomMdt.c functions taking QcomMdtRead typedef callback, called from C++ probes.
    'qcom_mdt_parse', 'qcom_mdt_metadata',
}
_TD_DECL_RE = re.compile(
    r'\btypedef\s+([^;{}()]+?)\s*\(\s*\*\s*([A-Za-z_]\w*)\s*\)\s*\(([^;{}]*?)\)\s*;'
)
# Identifiers that look like parameter names in a regex tail but are type names.
_TYPE_NAMES = {
    'uint8_t', 'uint16_t', 'uint32_t', 'uint64_t', 'int8_t', 'int16_t', 'int32_t', 'int64_t',
    'uintmax_t', 'intptr_t', 'uintptr_t', 'bool', 'size_t', 'AdrenoHfi', 'GeniI2c',
    'QcomGlink', 'QcomGlinkFifo', 'QcomQmp', 'GeniIo', 'boolean_t', 'uint32_t',
}


def _find_enclosing_paren(text: str, pos: int):
    stack = 0
    i = pos - 1
    while i >= 0:
        ch = text[i]
        if ch in ')]}':
            stack += 1
        elif ch in '([{':
            if stack == 0:
                return i if ch == '(' else None
            stack -= 1
        i -= 1
    return None


def _match_paren(text: str, op: int) -> int:
    depth = 0
    for i in range(op, len(text)):
        ch = text[i]
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return i
    return -1


def _enclosing_function_name(text: str, m):
    """If `m` is a function parameter declarator, return (func_name, open_paren, close_paren)."""
    p = _find_enclosing_paren(text, m.start())
    if p is None:
        return None
    before = text[:p].rstrip()
    idm = re.search(r'([A-Za-z_]\w*)$', before)
    if not idm or idm.group(1) in _C_KEYWORDS:
        return None
    close = _match_paren(text, p)
    if close < 0:
        return None
    after = text[close + 1:close + 80]
    if not re.match(r'\s*(;|\{|\bconst\b|\bnoexcept\b)', after):
        return None
    return idm.group(1), p, close


def _cb_ret_args(text: str, m, p_bound=None):
    """Return (ret_text, args_text, ret_start) for a callback match m."""
    p = _find_enclosing_paren(text, m.start()) if p_bound is None else p_bound
    if p is None:
        raise RuntimeError('callback declarator has no enclosing parameter paren')
    op_args = m.end()
    while text[op_args].isspace():
        op_args += 1
    cl_args = _match_paren(text, op_args)
    args_text = text[op_args + 1:cl_args].strip()

    i = m.start() - 1
    while i > p and text[i].isspace():
        i -= 1
    ret_end = i + 1
    depth = 0
    while i > p:
        ch = text[i]
        if ch in ')]>':
            depth += 1
        elif ch in '([<':
            if depth == 0:
                break
            depth -= 1
        elif ch == ',' and depth == 0:
            break
        i -= 1
    ret_start = i + 1
    while ret_start < ret_end and text[ret_start].isspace():
        ret_start += 1
    ret_text = text[ret_start:ret_end].strip()
    if not ret_text or ';' in ret_text or '{' in ret_text:
        raise RuntimeError(f'cannot parse callback return type {ret_text!r}')
    return ret_text, args_text, ret_start, cl_args + 1


def _split_top_level(s: str):
    """Split on commas outside parens/brackets; returns list of (start, end, text)."""
    out = []
    start = 0
    depth = 0
    for i, ch in enumerate(s):
        if ch in '([':
            depth += 1
        elif ch in ')]':
            depth -= 1
        elif ch == ',' and depth == 0:
            out.append((start, i, s[start:i]))
            start = i + 1
    if s[start:].strip():
        out.append((start, len(s), s[start:]))
    return out


def _param_name(s: str):
    t = s.strip()
    m = re.search(r'([A-Za-z_]\w*)$', t)
    if not m:
        return None
    name = m.group(1)
    if name in _C_KEYWORDS or name in _TYPE_NAMES or name.endswith('_t'):
        return None
    # must have a type part before the identifier
    rest = t[:len(t) - len(name)].strip()
    if not rest:
        return None
    return name


def _build_bridge_block(text, m, fn_name, open_p, close_p, td_table=None, orig_src=None):
    """Build replacement text for the whole prototype containing bridged callback."""
    semi = close_p + 1
    while text[semi].isspace():
        semi += 1
    if text[semi] != ';':
        raise RuntimeError(f'expected ; after prototype of {fn_name}, got {text[close_p:close_p+20]!r}')
    proto_end = semi + 1

    # Prototype starts on the line containing its '(' (walk up if return type wraps).
    proto_start = text.rfind('\n', 0, open_p) + 1
    for _ in range(10):
        before_fn = text[proto_start:open_p].rstrip()
        if re.search(r'\b' + re.escape(fn_name) + r'\s*$', before_fn):
            break
        if proto_start == 0:
            break
        prev_end = proto_start - 1
        prev_start = text.rfind('\n', 0, prev_end) + 1
        prev = text[prev_start:prev_end].strip()
        if prev.endswith(';') or prev.endswith('}') or prev.startswith('#'):
            break
        proto_start = prev_start

    params_inner = text[open_p + 1:close_p]
    # Find callback inside params_inner: literal (*name)(args) or typedef'd callback type.
    cb_in_params = []
    for cm in _DECL_RE.finditer(params_inner):
        cb_in_params.append(('lit', cm.start(), cm.end(), cm))
    if not cb_in_params and td_table:
        for cs, ce, raw in _split_top_level(params_inner):
            tm = re.match(r'\s*([A-Za-z_]\w*)\s+([A-Za-z_]\w*)\s*$', raw)
            if tm and tm.group(1) in td_table:
                tname, pname = tm.group(1), tm.group(2)
                cb_in_params.append(('td', cs + tm.start(1), cs + tm.end(1),
                                     (td_table[tname][0], td_table[tname][1], pname)))
    if len(cb_in_params) != 1:
        raise RuntimeError(f'{fn_name}: expected exactly 1 callback param in bridged prototype, got {len(cb_in_params)}')
    kind_cb, cb_s, cb_e, cbm_info = cb_in_params[0]
    if kind_cb == 'lit':
        cb_ret, cb_args, _, _ = _cb_ret_args(params_inner, cbm_info, p_bound=0)
        cb_name = cbm_info.group(1)
    else:
        cb_ret, cb_args, cb_name = cbm_info

    tag = hashlib.sha256(f'{fn_name}:{cb_ret}({cb_args})'.encode('utf-8')).hexdigest()[:8]
    wrap_struct = f'__iceland_cb_wrap_{tag}'
    bridge_fn = f'__iceland_cb_bridge_{fn_name}'

    bridge_params = []
    wrapper_params = []
    bridge_call_args = []
    wrap_init_stmts = []
    for idx, (cs, ce, raw) in enumerate(_split_top_level(params_inner)):
        s = raw.strip()
        if not s:
            continue
        # Does this chunk contain the callback declarator?
        if cs <= cb_s and cb_e <= ce:
            bridge_params.append(f'struct {wrap_struct} __cbwrap_{idx}')
            wrapper_params.append(s)
            bridge_call_args.append(f'__cbwrap_{idx}')
            wrap_init_stmts.append(f'struct {wrap_struct} __cbwrap_{idx} = {{ {cb_name} }};')
        else:
            pname = _param_name(s)
            if pname:
                bridge_params.append(s)
                wrapper_params.append(s)
                bridge_call_args.append(pname)
            else:
                argname = f'__p{idx}'
                bridge_params.append(f'{s} {argname}')
                wrapper_params.append(f'{s} {argname}')
                bridge_call_args.append(argname)

    ret_text_match = re.match(r'([A-Za-z_]\w*(?:\s*\*)?)', text[proto_start:open_p])
    fn_ret_type = text[proto_start:open_p].strip()
    # fn_ret_type includes function name! Extract just return type:
    before_fn = text[proto_start:open_p].rstrip()
    fname_re = re.search(r'\b' + re.escape(fn_name) + r'\s*$', before_fn)
    if not fname_re:
        raise RuntimeError(f'cannot isolate return type for {fn_name}: {before_fn!r}')
    fn_ret_type = before_fn[:fname_re.start()].strip()

    bridge_params_s = ', '.join(bridge_params) if bridge_params else 'void'
    wrapper_params_s = ', '.join(wrapper_params) if wrapper_params else 'void'
    call_args_s = ', '.join(bridge_call_args)
    call_stmt = f'{bridge_fn}({call_args_s});'
    if fn_ret_type != 'void':
        call_stmt = f'return {call_stmt}'

    orig_proto = (orig_src if orig_src is not None else text)[proto_start:proto_end]
    block = (
        f'/* iceland-ptrauth-block-begin */\n'
        f'struct {wrap_struct} {{ {cb_ret} (* __ptrauth(0, 0, 0) fn)({cb_args}); }};\n'
        f'#ifdef __cplusplus\n'
        f'extern "C" {fn_ret_type} {bridge_fn}({bridge_params_s});\n'
        f'static inline {fn_ret_type} {fn_name}({wrapper_params_s}) {{ '
        + ' '.join(wrap_init_stmts) + f' {call_stmt} }}\n'
        f'#else\n'
        f'{orig_proto}\n'
        f'#endif\n'
        f'/* iceland-ptrauth-block-end */'
    )
    c_bridge_body = f'{fn_ret_type} {bridge_fn}({bridge_params_s}) {{ '
    c_args = []
    for idx, (cs, ce, raw) in enumerate(_split_top_level(params_inner)):
        s = raw.strip()
        if not s:
            continue
        if cs <= cb_s and cb_e <= ce:
            c_args.append(f'__cbwrap_{idx}.fn')
        else:
            pname = _param_name(s) or f'__p{idx}'
            c_args.append(pname)
    inner_call = f'{fn_name}({", ".join(c_args)});'
    if fn_ret_type != 'void':
        inner_call = f'return {inner_call}'
    c_bridge_body += inner_call + ' }'

    meta = {
        'fn_name': fn_name,
        'bridge_fn': bridge_fn,
        'c_body': c_bridge_body,
        'span': (proto_start, proto_end),
        'replace': block,
    }
    return meta


def _mask_comments(text: str) -> str:
    """Replace comments with spaces (preserving offsets and newlines) for regex scanning."""
    def _blank(m):
        s = m.group(0)
        return ''.join(ch if ch == '\n' else ' ' for ch in s)
    text = re.sub(r'/\*.*?\*/', _blank, text, flags=re.S)
    text = re.sub(r'//[^\n]*', _blank, text)
    return text


def _annotate_text(text: str, include_name: str = '', td_table=None):
    td_table = td_table or {}
    replacements = []
    bridges = []
    field_count = 0
    done_spans = []
    pos = 0
    while True:
        b = text.find('/* iceland-ptrauth-block-begin */', pos)
        if b < 0:
            break
        e = text.find('/* iceland-ptrauth-block-end */', b)
        if e < 0:
            break
        done_spans.append((b, e))
        pos = e

    clean = _mask_comments(text)

    def in_done(p):
        return any(s <= p < e for s, e in done_spans)

    # 1. Leave typedefs unannotated; emit a disc-0 companion typedef for struct fields.
    for tm in _TD_DECL_RE.finditer(clean):
        if in_done(tm.start()):
            continue
        name = tm.group(2)
        if f'{name}__iceland_pa' in clean:
            continue
        ret, args = tm.group(1).strip(), tm.group(3).strip()
        comp = f'\ntypedef {ret} (* __ptrauth(0, 0, 0) {name}__iceland_pa)({args});'
        replacements.append((tm.end(), tm.end(), comp))

    # 2. Struct fields of a function-pointer typedef type switch to the disc-0 companion.
    if td_table:
        names_pat = '|'.join(re.escape(n) for n in sorted(td_table, key=len, reverse=True))
        fld_re = re.compile(r'\b(' + names_pat + r')\s+[A-Za-z_]\w*(?:\s*\[[^\]]*\])*\s*;')
        for fm in fld_re.finditer(clean):
            if in_done(fm.start()):
                continue
            stmt_start = max(clean.rfind(';', 0, fm.start()),
                             clean.rfind('{', 0, fm.start()),
                             clean.rfind('}', 0, fm.start())) + 1
            if 'typedef' in clean[stmt_start:fm.start(1)]:
                continue
            replacements.append((fm.start(1), fm.end(1), f'{fm.group(1)}__iceland_pa'))

    seen_bridge_spans = set()
    # Discover prototypes of cross-language C functions to bridge by function name,
    # so callback parameters written via typedef (without literal (*cb)(...)) are found too.
    for fn_name in sorted(_BRIDGE_FUNCTIONS):
        for pm in re.finditer(r'\b' + re.escape(fn_name) + r'\s*\(', clean):
            open_p = pm.end() - 1
            if in_done(open_p) or any(s <= open_p <= e for s, e in seen_bridge_spans):
                continue
            before_sig = clean[max(0, open_p - 300):open_p]
            if re.search(r'\bstatic\s+inline\b[^;{}]*$', before_sig):
                continue
            close_p = _match_paren(clean, open_p)
            if close_p < 0:
                continue
            after = clean[close_p + 1:close_p + 80]
            if not re.match(r'\s*;', after):
                continue  # function definition or call, not a prototype
            stmt_start = max(clean.rfind(';', 0, pm.start()),
                             clean.rfind('{', 0, pm.start()),
                             clean.rfind('}', 0, pm.start())) + 1
            decl_head = clean[stmt_start:pm.start()].strip()
            if not decl_head or not re.match(r'^[A-Za-z_][\w\s\*]*$', decl_head):
                continue  # call expression or member access, not a return-type prototype head
            if decl_head.split()[0] in ('return', 'if', 'while', 'sizeof'):
                continue
            bmeta = _build_bridge_block(clean, None, fn_name, open_p, close_p,
                                        td_table=td_table, orig_src=text)
            seen_bridge_spans.add((bmeta['span'][0], bmeta['span'][1]))
            bridges.append(bmeta)

    for m in _DECL_RE.finditer(clean):
        if in_done(m.start()):
            continue
        # Skip typedef declarators (handled above via companion typedefs only).
        stmt_start = max(clean.rfind(';', 0, m.start()),
                         clean.rfind('{', 0, m.start()),
                         clean.rfind('}', 0, m.start())) + 1
        if 'typedef' in clean[stmt_start:m.start()]:
            continue
        # Leave `extern ... (*name)(...)` global function-pointer variables alone.
        line_start = clean.rfind('\n', 0, m.start()) + 1
        line_prefix = clean[line_start:m.start()]
        if line_prefix.lstrip().startswith('extern '):
            continue
        fctx = _enclosing_function_name(clean, m)
        if fctx is not None:
            # Parameter declarators (bridged or same-TU) are handled above or left unchanged.
            continue
        # Skip literal (*cb)(...) declarators already covered by a bridge prototype span.
        if any(s <= m.start() < e for s, e in seen_bridge_spans):
            continue
        replacements.append((m.start(), m.end(), f'(* __ptrauth(0, 0, 0) {m.group(1)})'))
        field_count += 1

    # Merge replacement spans (bridged prototype spans already include their inner (*cb) span).
    all_repls = list(replacements) + [(b['span'][0], b['span'][1], b['replace']) for b in bridges]
    all_repls.sort(key=lambda r: r[0], reverse=True)
    for i in range(len(all_repls) - 1):
        # ensure no overlapping spans
        if all_repls[i][0] < all_repls[i + 1][1]:
            raise RuntimeError(f'overlapping annotation spans: {all_repls[i]} vs {all_repls[i+1]}')
    for start, end, repl in all_repls:
        text = text[:start] + repl + text[end:]

    n_total = field_count + len(bridges)
    for b in bridges:
        b['include_name'] = include_name
        # drop large text fields before returning to caller
        b.pop('span', None)
        b.pop('replace', None)
    return text, n_total, bridges


def annotate_c_abi_headers(dirs, label='c-abi', bridge_c_path=None):
    """Annotate `*.h` files directly inside each existing directory in `dirs`.

    If `bridge_c_path` is given, writes the C bridge implementations generated
    for cross-language C callback parameters into that C source file.
    """
    seen = set()
    hdr_paths = []
    changed_files = 0
    total = 0
    all_bridges = {}
    td_table = {}
    for raw_dir in dirs:
        if not raw_dir:
            continue
        d = Path(raw_dir)
        if not d.is_dir():
            continue
        key = str(d.resolve())
        if key in seen:
            continue
        seen.add(key)
        for hdr in sorted(d.glob('*.h')):
            if hdr.is_file():
                hdr_paths.append(hdr)
    # Collect typedef table across all headers first so cross-header field rewrites see it.
    for hdr in hdr_paths:
        raw = hdr.read_text(encoding='utf-8')
        for tm in _TD_DECL_RE.finditer(_mask_comments(raw)):
            td_table[tm.group(2)] = (tm.group(1).strip(), tm.group(3).strip())

    for hdr in hdr_paths:
        text = hdr.read_text(encoding='utf-8')
        new_text, n, bridges = _annotate_text(text, hdr.name, td_table=td_table)
        if bridges:
            for b in bridges:
                all_bridges[b['fn_name']] = b
        if new_text != text:
            hdr.write_text(new_text, encoding='utf-8')
            changed_files += 1
            total += n

    if bridge_c_path is not None:
        lines = ['/* Auto-generated C callback ptrauth bridges (see c_ptrauth_abi.py). */']
        for inc in sorted({b['include_name'] for b in all_bridges.values()}):
            lines.append(f'#include "{inc}"')
        lines.append('')
        for fn_name in sorted(all_bridges):
            lines.append(all_bridges[fn_name]['c_body'])
        lines.append('')
        Path(bridge_c_path).parent.mkdir(parents=True, exist_ok=True)
        bp = Path(bridge_c_path)
        if all_bridges or not bp.exists():
            bp.write_text('\n'.join(lines), encoding='utf-8')

    print(f'[ptrauth-c-abi] {label}: annotated {total} callback declarations in {changed_files} headers '
          f'({len(all_bridges)} C parameter bridges, {len(seen)} dirs scanned)', flush=True)
    return total

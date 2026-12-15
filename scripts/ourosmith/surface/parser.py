"""Source-parser ABI and grammar observations with construction-owned oracles."""
from __future__ import annotations

from ourosmith.surface.library import run_expressions

MODES = """MExpr MPipe MPipeTail MPi MApp MAppTail MAtom MParen MFun MLet MMatch MFix
MTypedBinder MTypedBinderGroup MTypedBinders MFunBinders MPattern MPatternVars
MPatterns MMultiBranches MScrutList MKeywordAtom MEffectAnnotation MEffectRow
MCommaList MListElems MListTail MIdentCommaList MDoExprs MPerform MDo MHandle
MHandleClauses MPiFromApp MDoStmt MIf MTrailingLambda MCoalesce""".split()

# This is an observation schema, not a parser or a copy of its decision logic.
# The exercised expression payloads distinguish a changed AST from a success
# with the right token count. The existing inventory gate owns schema coverage.
EXPRS = {
    "EVar": ["Nat"], "EHole": ["Maybe Nat"], "ESort": ["Nat"], "ENat": ["Nat"],
    "EApp": ["Expr", "Expr"], "ELam": ["Nat", "Maybe Expr", "Expr"],
    "EPi": ["Nat", "Expr", "Expr"], "ELet": ["Nat", "Maybe Expr", "Expr", "Expr"],
    "EAscribe": ["Expr", "Expr"], "EMatch": ["Expr", "Expr"],
    "EFix": ["Nat", "Expr", "Expr", "Expr"], "EEffectRow": ["Expr", "List Nat"],
    "EPerform": ["Nat", "List Expr"], "EDo": ["List Expr"],
    "EHandle": ["Expr", "List (Pair Nat (Pair (List Nat) Expr))"],
    "EBranch": ["List Nat", "Expr", "Expr"], "ENoBranch": [],
    "EBinder": ["Nat", "Expr", "Expr"], "ENoBinder": [],
    "EMultiMatch": ["List Expr", "List (Pair (List (Pair Nat (List Nat))) Expr)"],
    "EStr": ["Nat"], "EDoBind": ["Nat", "Expr"], "EList": ["List Expr"],
    "ESpan": ["Nat", "Nat", "Expr"], "EFallible": ["Expr", "Nat", "Nat", "Expr"],
    "EOpen": ["Nat", "Expr"],
    "EListSpread": ["List Expr", "Expr"],
    "ENamedCall": ["Expr", "List (Pair Nat Expr)"],
    "ERange": ["Nat", "Nat", "Bool"],
    "EIf": ["Expr", "Expr", "Expr"],
    "EIfLet": ["List Nat", "Expr", "Expr", "Expr"],
    "ECoalesce": ["Expr", "Expr"],
    "ENumeric": ["Bool", "Nat", "Nat"],
    "EInterpolate": ["Nat", "Nat", "List Expr"],
    "EOperator": ["Nat", "Nat"],
}


def printer(type_name):
    if type_name == "Nat":
        return "show_nat"
    if type_name == "Bool":
        return "show_bool"
    if type_name == "Expr":
        return "observe_child"
    # Compound payloads not constructed by this recipe still need exhaustive
    # matches, but their contents are irrelevant to its expected observations.
    if "Pair" in type_name:
        return f'(fun (unused : {type_name}) => "compound")'
    container, item = type_name.split(" ", 1)
    return f"(show_{container.lower()} ({item}) {printer(item)})"


def definitions():
    arms = []
    for constructor, fields in EXPRS.items():
        names = [f"field{i}" for i in range(len(fields))]
        pieces = [f'"{constructor}("']
        for index, (name, type_name) in enumerate(zip(names, fields, strict=True)):
            if index:
                pieces.append('","')
            pieces.append(f"({printer(type_name)} {name})")
        expression = '")"'
        for piece in reversed(pieces):
            expression = f"str_concat {piece} ({expression})"
        arms.append(f"| {constructor} {' '.join(names)} => {expression}")
    return ("def observe_expr : Nat -> Expr -> String :=\n"
            "fix observe_expr (fuel : Nat) (expr : Expr) : String := match fuel with\n"
            '| Z => "exhausted"\n| S remaining =>\n'
            "  let observe_child (child : Expr) : String := observe_expr remaining child in\n"
            "  match expr with\n"
            + "\n".join(arms) + "\nend end;\n" + '''
def observe_parse (result : ParseResult Value) : String :=
  match result with
  | PErr pos => str_concat "error:" (show_nat pos)
  | POk value rest pos =>
      match asExpr value with
      | Nothing => "wrong-value-kind"
      | Just expr => str_cat4 (observe_expr 40 expr) ":" (show_nat pos)
          (str_concat ":" (show_list Nat show_nat (map Token Nat token_tag rest)))
      end
  end;

def observe_tokens (pos : Nat) (tokens : List Token) : String :=
  observe_parse (parse 300 MExpr tokens pos (VNat 0));
''')


def operator_tree(code, name, *operands):
    term = f"EOperator({code},{name})"
    for operand in operands:
        term = f"EApp({term},{operand})"
    return term


def rows(seed):
    n = seed % 9 + 1
    numeric = f"TNumeric True {n} 2"
    parts = f"([Left Nat Nat {n}, Right Nat Nat {n + 1}] : List (Either Nat Nat))"
    interpolated = f"TInterpolated {n + 2} {n + 3} {parts}"
    tokens = [f"TIdent {n}", f"TNat {n}", f"TKeyword {n}", f"TType {n}",
              "TColon", "TColonEq", "TArrow", "TFatArrow", "TBar", "TLparen", "TRparen", "TSemi",
              "THole (Nothing Nat)", f"TString {n}", "TComma", "TBraceL", "TBraceR", "TExclam",
              "TEof", "TBind", "TPipe", "TBracketL", "TBracketR", "TDotDot", "TDotDotEq",
              f"TByteString ([{n}] : List Nat)", "TCoalesce", numeric, interpolated, f"TOperator {n} {n + 1}"]
    accessors = []
    expected_tokens = []
    for token in [*tokens, f"THole (Just Nat {n})"]:
        tag = 12 if token.startswith("THole") else tokens.index(token)
        token_rows = [(f"show_nat (token_tag ({token}))", str(tag))]
        for getter, expected_tag in (("Ident", 0), ("Nat", 1), ("Keyword", 2), ("Type", 3),
                                     ("String", 13), ("Operator", 29)):
            token_rows.append((f"show_maybe Nat show_nat (tokenIs{getter} ({token}))",
                               f"just({n})" if tag == expected_tag else "none"))
        hole = "none" if tag != 12 else ("just(none)" if "Nothing" in token else f"just(just({n}))")
        token_rows.append((f"show_maybe (Maybe Nat) (show_maybe Nat show_nat) (tokenIsHole ({token}))", hole))
        binder = f"just({n})" if tag == 0 else ("just(0)" if token == tokens[12] else "none")
        token_rows.append((f"show_maybe Nat show_nat (tokenIsBinderName ({token}))", binder))
        token_rows.append((f"show_bool (is_binder_name ({token}))", "false" if binder == "none" else "true"))
        expected_tokens.append(":".join(value for _, value in token_rows))
        if not accessors:
            accessors = [expression.replace(f"({token})", "token") for expression, _ in token_rows]
    token_source = "([" + ", ".join(f"({token})" for token in [*tokens, f"THole (Just Nat {n})"]) + "] : List Token)"
    observer = '(fun (token : Token) => str_join ":" ([' + ", ".join(accessors) + '] : List String))'
    observations = [(f"show_list Token {observer} {token_source}", "[" + ", ".join(expected_tokens) + "]")]
    modes = "([" + ", ".join(MODES) + "] : List Mode)"
    observations.append((f"show_list Mode (fun (mode : Mode) => observe_parse (parse 0 mode ([TNat {n}] : List Token) {n} (VNat 0))) {modes}",
                         "[" + ", ".join(f"error:{n}" for _ in MODES) + "]"))
    cases = [
        ([f"TNat {n}"], f"ENat({n})"), ([f"TIdent {n}"], f"EVar({n})"),
        ([numeric], f"ENumeric(true,{n},2)"),
        ([interpolated], f"EInterpolate({n + 2},{n + 3},[EStr({n}), EVar({n + 1})])"),
        (["TNat 1", "TDotDot", "TNat 2"], "ERange(1,2,false)"),
        (["TNat 1", "TDotDotEq", "TNat 2"], "ERange(1,2,true)"),
        (["TType 2"], "ESort(2)"), ([tokens[12]], "EHole(none)"),
        ([f"THole (Just Nat {n})"], f"EHole(just({n}))"), ([f"TString {n}"], f"EStr({n})"),
        ([f"TByteString ([{n}] : List Nat)"], f"EList([ENat({n})])"),
        ([f"TIdent {n}", "TNat 2"], f"EApp(EVar({n}),ENat(2))"),
        ([f"TIdent {n}", "TCoalesce", "TNat 2"], f"ECoalesce(EVar({n}),ENat(2))"),
        (["TNat 1", "TPipe", f"TIdent {n}"], f"EApp(EVar({n}),ENat(1))"),
        (["TType 0", "TArrow", "TType 1"], "EPi(0,ESort(0),ESort(1))"),
        (["TLparen", "TNat 1", "TRparen"], "ENat(1)"),
        ([f"TIdent {n}", "TLparen", "TNat 1", "TRparen", "TBraceL",
          f"TIdent {n + 1}", "TArrow", f"TIdent {n + 1}", "TBraceR"],
         f"EApp(EApp(EVar({n}),ENat(1)),ELam({n + 1},none,EVar({n + 1})))"),
        (["TKeyword kwFun", f"TIdent {n}", "TFatArrow", f"TIdent {n}"], f"ELam({n},none,EVar({n}))"),
        (["TKeyword kwLet", f"TIdent {n}", "TColonEq", "TNat 2", "TKeyword kwIn", f"TIdent {n}"], f"ELet({n},none,ENat(2),EVar({n}))"),
        (["TKeyword kwOpen", f"TIdent {n}", "TKeyword kwIn", f"TIdent {n}"], f"EOpen({n},EVar({n}))"),
        (["TBracketL", "TNat 1", "TComma", "TNat 2", "TBracketR"], "EList([ENat(1), ENat(2)])"),
        (["TBracketL", "TNat 1", "TComma", "TDotDot", f"TIdent {n}", "TBracketR"],
         f"EListSpread([ENat(1)],EVar({n}))"),
        (["TBracketL", "TDotDot", f"TIdent {n}", "TComma", "TBracketR"],
         f"EListSpread([],EVar({n}))"),
    ]
    product = operator_tree(3, 32, "ENat(2)", "ENat(3)")
    cases.append((["TNat 1", "TOperator opAdd 31", "TNat 2", "TOperator opMul 32", "TNat 3",
                   "TOperator opLe 33", "TNat 4"],
                  operator_tree(8, 33, operator_tree(1, 31, "ENat(1)", product), "ENat(4)")))
    for separator, code in (("TDotDot", 11), ("TDotDotEq", 12)):
        callback = f"ELam({n},none,ELam({n + 1},none,EVar({n})))"
        cases.append((["TKeyword kwFor", f"TIdent {n}", "TKeyword kwIn", "TNat 0", separator,
                       f"TIdent {n + 2}", "TKeyword kwWith", f"TIdent {n + 1}", "TColonEq",
                       "TNat 1", "TKeyword kwDo", f"TIdent {n}", "TKeyword kwEnd"],
                      operator_tree(code, 0, "ENat(0)", f"EVar({n + 2})", "ENat(1)", callback)))
    for body, expected in cases:
        token_list = "([" + ", ".join(f"({token})" for token in [*body, "TSemi"]) + "] : List Token)"
        observations.append((f"observe_tokens {n} {token_list}", f"{expected}:{n + len(body)}:[11]"))
    for body in ([], ["TNat 1", "TDotDot"], ["TNat 1", "TDotDotEq"],
                 ["TNat 1", "TArrow"], ["TLparen", "TNat 1"], ["TKeyword kwFun"],
                 [f"TIdent {n}", "TCoalesce"], ["TNat 1", "TOperator opAdd 31"]):
        token_list = "([" + ", ".join(f"({token})" for token in body) + "] : List Token)"
        observations.append((f"observe_tokens {n} {token_list}", f"error:{n + len(body)}"))
    chain = "([TNat 1, TOperator opLt 34, TNat 2, TOperator opEq 35, TNat 3] : List Token)"
    observations.append((f"observe_tokens {n} {chain}", f"error:{n + 3}"))
    observations.append((f"observe_expr 40 (ESpan {n} {n + 3} (ESpan {n + 1} {n + 2} (ENat {n})))",
                         f"ESpan({n},{n + 3},ESpan({n + 1},{n + 2},ENat({n})))"))
    # The public source fuel also bounds lexing. Exercise the resolver's own
    # exhaustion branch directly and map its result through the public error.
    observations.append((
        'match module_rewrite_decls 0 [] [] [] [] [] [] with '
        '| RErr code detail => match import_err Nat code detail with '
        '| CErr error => match error with | ErrCode mapped at => '
        'str_concat (show_nat mapped) (str_concat "/" (show_nat at)) end '
        '| COk _ => "accepted" end | ROk _ => "accepted" end',
        "97/0"))
    observations.append((f"observe_expr 40 (EFallible (EVar {n}) {n + 1} {n + 2} (ENat {n}))",
                         f"EFallible(EVar({n}),{n + 1},{n + 2},ENat({n}))"))
    return observations


def run_checks(run, directory, saved=None):
    # Saved probes refer to import_err. Bind that name with the resolver alone.
    run_expressions(run, directory, "parser_contract", rows(run.seed),
                    ("compiler/parser_parse.ouro", "compiler/module_names.ouro"), "parser-contract",
                    saved=saved, definitions=definitions(),
                    prelude=("private def import_err (A : Type) (code : Nat) (detail : Nat) : CompResult A :=\n"
                             "    module_import_error A code detail;\n"),
                    optimize_generated=False)
    run.count("features", "parser:abi-and-grammar")
    if saved is None or "module_rewrite_decls 0" in saved.get("source", ""):
        run.count("features", "module-resolution-fuel")

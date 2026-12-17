import tempfile
import unittest
from pathlib import Path

from law_observations import read_rows


def name(text):
    codes = text.encode("ascii")
    return [len(codes), *codes]


def app(function, *arguments):
    for argument in arguments:
        function = [4, *function, *argument]
    return function


def ctor(family, ordinal, parameters):
    return [8, *name(family), ordinal, parameters]


NAT = [7, *name("Nat")]
LIST = [7, *name("List")]
NATS = app(LIST, NAT)
TABLE = app(LIST, NATS)
NIL = ctor("List", 0, 1)
CONS = ctor("List", 1, 1)
ZERO = ctor("Nat", 0, 0)
SUCC = ctor("Nat", 1, 0)
PRIOR = [0, *name("a"), 1, 0, 0]
HEADER = b"ouro.checked-program.v1\n"
SCOPED = ("_ouro_m_0_List", "_ouro_m_0_Nat")


def nat(value, family="Nat"):
    return [4, *ctor(family, 1, 0)] * value + ctor(family, 0, 0)


def values(typ, items, family="List"):
    result = app(ctor(family, 0, 1), typ)
    cons = ctor(family, 1, 1)
    for item in reversed(items):
        result = app(cons, typ, item, result)
    return result


def table(rows, families=("List", "Nat")):
    list_family, nat_family = families
    nat_type = [7, *name(nat_family)]
    sample_type = app([7, *name(list_family)], nat_type)
    samples = [values(nat_type, [nat(n, nat_family) for n in sample], list_family) for sample in rows]
    return values(sample_type, samples, list_family)


def table_type(families):
    list_type = [7, *name(families[0])]
    return app(list_type, app(list_type, [7, *name(families[1])]))


def entry(label, body, typ=TABLE):
    return [0, *name(label), *typ, 1, *body]


def emitted(label, body):
    return [*name(label), *body]


def dump(tables, typ=TABLE):
    entries = [token for label, body in reversed(tables) for token in entry(label, body, typ)]
    emissions = [token for label, body in tables for token in emitted(label, body)]
    return [len(tables) + 1, *entries, *PRIOR, len(tables), *emissions]


def snapshot(tokens):
    return HEADER + " ".join(map(str, tokens)).encode("ascii") + b" \n"


class ObservationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "observations.checked"

    def write(self, tokens):
        self.path.write_bytes(snapshot(tokens))

    def test_reads_real_table_prefix_and_returns_source_order(self):
        observed = list(map(int, (
            "4 4 4 8 4 76 105 115 116 1 1 4 7 4 76 105 115 116 7 3 78 97 116 "
            "4 4 4 8 4 76 105 115 116 1 1 7 3 78 97 116 8 3 78 97 116 0 0 "
            "4 8 4 76 105 115 116 0 1 7 3 78 97 116 "
            "4 8 4 76 105 115 116 0 1 4 7 4 76 105 115 116 7 3 78 97 116"
        ).split()))
        self.write(dump([("first", table([[2, 1]])), ("ouro_laws_table", observed)]))
        self.assertEqual(read_rows(self.path, ["first", "ouro_laws_table"], 1), [((2, 1),), ((0,),)])

    def test_scoped_pair_allows_plain_or_exact_resolved_families(self):
        labels = ["first", "last"]
        for families in (("List", "Nat"), SCOPED):
            with self.subTest(families=families):
                bodies = [("first", table([[2, 0]], families)), ("last", table([[]], families))]
                self.write(dump(bodies, table_type(families)))
                self.assertEqual(read_rows(self.path, labels, 1, scoped=SCOPED), [((2, 0),), ((),)])
        with self.assertRaises(ValueError):
            read_rows(self.path, labels, 1)

    def test_rejects_mixed_and_foreign_family_names(self):
        for families in (("List", SCOPED[1]), (SCOPED[0], "Nat"), ("_ouro_m_1_List", "_ouro_m_1_Nat")):
            with self.subTest(families=families), self.assertRaises(ValueError):
                self.write(dump([("row", table([[0]], families))], table_type(families)))
                read_rows(self.path, ["row"], 1, SCOPED)
        wrong_ctor = values(NATS, [values(NAT, [ctor(SCOPED[1], 0, 0)])])
        for typ, body in ((TABLE, wrong_ctor), (table_type(SCOPED), table([[1]])), (TABLE, table([[1]], SCOPED))):
            with self.subTest(typ=typ), self.assertRaises(ValueError):
                self.write(dump([("row", body)], typ))
                read_rows(self.path, ["row"], 1, SCOPED)

    def test_all_observations_use_the_same_resolved_pair(self):
        plain = (TABLE, table([[1]]))
        scoped = (table_type(SCOPED), table([[2]], SCOPED))
        for (first_type, first_body), (last_type, last_body) in ((plain, scoped), (scoped, plain)):
            self.write([3, *entry("last", last_body, last_type), *entry("first", first_body, first_type),
                        *PRIOR, 2, *emitted("first", first_body), *emitted("last", last_body)])
            with self.assertRaises(ValueError):
                read_rows(self.path, ["first", "last"], 1, SCOPED)

    def test_empty_lists_and_iterative_nats(self):
        self.write(dump([("empty", table([]))]))
        self.assertEqual(read_rows(self.path, ["empty"], 0), [()])
        self.write(dump([("deep", table([[], [1300], [1, 0, 1]]))]))
        self.assertEqual(read_rows(self.path, ["deep"], 3), [((), (1300,), (1, 0, 1))])

    def test_rejects_bad_declaration_type_presence_and_export_order(self):
        body = table([[2]])
        names = ["first", "last"]
        first = entry("first", body)
        last = entry("last", body)
        exports = [*emitted("first", body), *emitted("last", body)]
        for invalid in (
            [3, *first, *last, *PRIOR, 2, *exports],
            [3, *entry("lost", body), *first, *PRIOR, 2, *exports],
            [3, 1, *last[1:], *first, *PRIOR, 2, *exports],
            [3, 0, 3, *last[2:], *first, *PRIOR, 2, *exports],
            [3, 0, *name("last"), *TABLE, 0, *first, *PRIOR, 2, *exports],
            [3, *entry("last", body, NATS), *first, *PRIOR, 2, *exports],
            [3, *last, *first, *PRIOR, 2, *emitted("last", body), *emitted("first", body)],
            [3, *last, *first, *PRIOR, 2, *emitted("first", body), *emitted("last", table([[4]]))],
        ):
            with self.subTest(prefix=invalid[:12]), self.assertRaises(ValueError):
                self.write(invalid)
                read_rows(self.path, names, 1)

    def test_rejects_wrong_family_ordinal_parameters_arity_and_open_data(self):
        sample = values(NAT, [ZERO])
        end = app(NIL, NATS)
        for bad in (
            app(ctor("Lisp", 1, 1), NATS, sample, end),
            app(ctor("List", 2, 1), NATS, sample, end),
            app(ctor("List", 1, 0), NATS, sample, end),
            app(CONS, NAT, sample, end),
            app(CONS, NATS, sample),
            app(CONS, NATS, sample, end, ZERO),
            app(CONS, NATS, values(NATS, [ZERO]), end),
            app(CONS, NATS, sample, app(NIL, NAT)),
            values(NATS, [values(NAT, [ctor("Not", 0, 0)])]),
            values(NATS, [values(NAT, [ctor("Nat", 2, 0)])]),
            values(NATS, [values(NAT, [ctor("Nat", 0, 1)])]),
            values(NATS, [values(NAT, [SUCC])]),
            values(NATS, [values(NAT, [app(ZERO, ZERO)])]),
            values(NATS, [values(NAT, [[6, *name("value")]])]),
            values(NATS, [values(NAT, [[0, 0]])]),
        ):
            with self.subTest(body=bad), self.assertRaises(ValueError):
                self.write(dump([("row", bad)]))
                read_rows(self.path, ["row"], 1)

    def test_sample_count_and_requested_names(self):
        self.write(dump([("row", table([[0]]))]))
        for names, count in ((["row"], -1), (["row"], 0), (["row"], 2), (["row", "row"], 1), (["absent"], 1)):
            with self.subTest(names=names, count=count), self.assertRaises(ValueError):
                read_rows(self.path, names, count)

    def test_no_success_from_truncated_reordered_or_missing_records(self):
        body = table([[0]])
        tokens = dump([("row", body)])
        for cut in range(1, len(tokens)):
            with self.subTest(cut=cut), self.assertRaises(ValueError):
                self.write(tokens[:cut])
                read_rows(self.path, ["row"], 1)
        for tokens in (
            [1, *entry("row", body), 1, *emitted("row", body)],
            [2, *entry("row", body), 1, *emitted("row", body)],
            [2, *entry("row", body), 4, *PRIOR[1:], 1, *emitted("row", body)],
        ):
            with self.subTest(prefix=tokens[:10]), self.assertRaises(ValueError):
                self.write(tokens)
                read_rows(self.path, ["row"], 1)

    def test_counts_and_trailing_emissions_cannot_hide_a_different_body(self):
        body = table([[1]])
        entries = [2, *entry("row", body), *PRIOR]
        expected = emitted("row", body)
        changed = emitted("row", table([[]]))
        for middle in ([], [0], [2], [99], [1, *changed], [2, *changed], [1, *expected]):
            with self.subTest(middle=middle[:5]), self.assertRaises(ValueError):
                self.write([*entries, *middle, *expected])
                read_rows(self.path, ["row"], 1)

    def test_imported_declarations_and_emissions(self):
        sort = [1, 0]
        arrow = [2, *NAT, *NAT]
        family = [1, *name("Nat"), *name("Nat"), 0, 0, 0, 2, *name("Z"), *NAT, *name("S"), *arrow]
        role = [3, 0, *name("Nat"), 0, 0, *sort, 2, *NAT, *arrow]
        string = [2, *name("String"), *sort, 0, *name("ouro.string"), 0, 0, 0]
        external = [2, *name("host"), *arrow, 1, 0, 0, *name("test.dll"), *name("call"),
                    3, 0, *name("U32"), 1, *NAT, 2, *arrow, 1, 0, *name("U32"), 1]
        case = [9, *name("Nat"), 0, 2, 0, 1, 3, *NAT, *NAT]
        branches = [2, *ZERO, 3, *NAT, 0, 0]
        worker = [10, 0, 1, *arrow, 3, *NAT, 5, *case, *case, 0, 0, *branches, *branches, *NAT, 0, 0]
        literal = [12, *name("String"), 3, 65, 0, 255]
        body = table([[1]])
        self.write([7, *entry("row", body), *entry("text", literal, [6, *name("String")]),
                    *entry("pred", worker, arrow), *external, *string, *role, *family,
                    3, *emitted("pred", worker), *emitted("text", literal), *emitted("row", body)])
        self.assertEqual(read_rows(self.path, ["row"], 1), [((1,),)])

    def test_extern_target_tags(self):
        body = table([[2]])
        for target in (0, 1, 2):
            with self.subTest(target=target):
                external = [2, *name("host"), 1, 0, 1, target, 0, *name("provider"), *name("symbol"), 0, 0, 0]
                self.write([2, *entry("row", body), *external, 1, *emitted("row", body)])
                if target == 2:
                    with self.assertRaisesRegex(ValueError, "extern target"):
                        read_rows(self.path, ["row"], 1)
                else:
                    self.assertEqual(read_rows(self.path, ["row"], 1), [((2,),)])

    def test_imported_emissions_must_match_their_definitions(self):
        body = table([[1]])
        entries = [3, *entry("row", body), *entry("first", ZERO, NAT), *entry("second", ZERO, NAT)]
        for prefix in ([2, *emitted("unknown", ZERO)], [2, *emitted("first", nat(1))],
                       [3, *emitted("first", ZERO), *emitted("first", ZERO)]):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                self.write([*entries, *prefix, *emitted("row", body)])
                read_rows(self.path, ["row"], 1)

    def test_imported_terms_are_iterative_and_framed(self):
        body = table([[]])
        deep = nat(3500)
        prefix = [2, *entry("row", body)]
        tail = emitted("row", body)
        self.write([*prefix, *entry("large", deep, NAT), 2, *emitted("large", deep), *tail])
        self.assertEqual(read_rows(self.path, ["row"], 1), [((),)])
        wrong_count = [9, *name("Nat"), 0, 2, 0, 1, 3, *NAT, *NAT, *ZERO, 1, *ZERO]
        for broken in ([11], [4, *SUCC], [6, 999999], wrong_count):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                self.write([*prefix, *entry("large", broken, NAT), 2, *emitted("large", broken), *tail])
                read_rows(self.path, ["row"], 1)

    def test_snapshot_framing_applies_to_the_whole_file(self):
        self.write(dump([("row", table([[7]]))]))
        valid = self.path.read_bytes()
        for bad in (b"bad\n" + valid, valid[:-1], valid.replace(b"1 97 ", b"1 097 "), valid + b"\n"):
            with self.subTest(tail=bad[-10:]), self.assertRaises(ValueError):
                self.path.write_bytes(bad)
                read_rows(self.path, ["row"], 1)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "cannot read"):
            read_rows(self.path, ["row"], 1)

"""Read normalized law observations from a successful checked-program snapshot."""

from itertools import chain, repeat
from pathlib import Path

from ourosmith.surface.run import checked_program_snapshot


def _encoded_name(name: str) -> str:
    codes = name.encode("utf-8")
    return f"{len(codes)} " + "".join(f"{code} " for code in codes)


class _Reader:
    def __init__(self, snapshot: str, position: int, list_name: str, nat_name: str):
        self.snapshot = snapshot
        self.position = position
        self.max_digits = len(str(len(snapshot)))
        list_family = _encoded_name(list_name)
        nat_family = _encoded_name(nat_name)
        list_type = "4 7 " + list_family
        self.nat_type = "7 " + nat_family
        self.nat_list_type = list_type + self.nat_type
        self.table_type = list_type + self.nat_list_type
        self.nil = "4 8 " + list_family + "0 1 "
        self.cons = "4 4 4 8 " + list_family + "1 1 "
        self.zero = "8 " + nat_family + "0 0 "
        self.succ = "4 8 " + nat_family + "1 0 "

    def take(self, encoded: str) -> bool:
        if not self.snapshot.startswith(encoded, self.position):
            return False
        self.position += len(encoded)
        return True

    def expect(self, encoded: str, expected: str) -> None:
        if not self.take(encoded):
            raise ValueError(f"expected {expected} at snapshot offset {self.position}")

    def skip(self, count: int = 1) -> None:
        for _ in range(count):
            end = self.snapshot.find(" ", self.position)
            if end < 0:
                raise ValueError(f"truncated snapshot at offset {self.position}")
            self.position = end + 1

    def number(self, maximum: int | None = None) -> int:
        start = self.position
        self.skip()
        if self.position - start - 1 <= self.max_digits:
            value = int(self.snapshot[start:self.position - 1])
            if value <= (len(self.snapshot) if maximum is None else maximum):
                return value
        raise ValueError(f"invalid snapshot length or tag at offset {start}")

    def number_list(self) -> int:
        count = self.number()
        self.skip(count)
        return count

    def name(self) -> str:
        start = self.position
        self.number_list()
        return self.snapshot[start:self.position]

    def terms(self, pending: int = 1) -> None:
        # In compiler/checked_program_output.ouro only CCase places a count
        # after child terms. Its motive and scrutinee precede the branch list.
        cases = []
        while pending or cases:
            if not pending:
                pending, branches = cases.pop()
                self.expect(f"{branches} ", "case branch count")
                pending += branches
                continue
            pending -= 1
            tag = self.number(12)
            if tag in (0, 1):
                self.skip()
            elif tag in (2, 3, 4):
                pending += 2
            elif tag == 5:
                pending += 3
            elif tag in (6, 7, 8, 9, 12):
                self.number_list()
                if tag == 8:
                    self.skip(2)
                elif tag == 9:
                    self.skip()
                    cases.append((pending, self.number_list()))
                    pending = 2
                elif tag == 12:
                    self.number_list()
            elif tag == 10:
                self.skip(2)
                pending += 2
            else:
                raise ValueError(f"invalid Core term tag {tag}")

    def abi_value(self) -> None:
        if self.number(2) == 0:
            self.number_list()
        else:
            self.terms()

    def binding(self) -> None:
        if self.number(1) == 0:
            self.number_list()
            self.number(2)
            self.number(1)
            if self.number(1):
                self.terms()
        else:
            if not self.take("0 "):
                self.expect("1 ", "extern target")
            self.number(1)
            self.number_list()
            self.number_list()
            for _ in range(self.number()):
                self.abi_value()
            if self.number(1):
                self.abi_value()
            self.number(1)

    def entry(self, bodies: dict[str, tuple[int, int]]) -> None:
        tag = self.number(3)
        if tag == 3:
            self.number(7)
            self.number_list()
            self.skip(2)
            self.terms()
            self.terms(self.number())
        elif tag == 1:
            self.number_list()
            self.number_list()
            self.terms(self.number())
            self.terms(self.number())
            self.skip()
            for _ in range(self.number()):
                self.number_list()
                self.terms()
        else:
            name = self.name()
            self.terms()
            if tag == 2:
                self.binding()
            elif self.number(1):
                if name in bodies:
                    raise ValueError("duplicate snapshot definition")
                start = self.position
                self.terms()
                bodies[name] = start, self.position

    def emissions(self, bodies: dict[str, tuple[int, int]], names: list[str]) -> None:
        count = self.number()
        if not len(names) <= count <= len(bodies):
            raise ValueError("invalid snapshot emission count")
        # Imported definitions precede the generated rows. The compiler copies
        # each checked body verbatim after static evaluation.
        for expected in chain(repeat(None, count - len(names)), names):
            label = f"observation {expected}" if expected is not None else "definition"
            name = self.name()
            span = bodies.pop(name, None)
            if span is None or (expected is not None and name != _encoded_name(expected)):
                raise ValueError(f"missing or inconsistent emitted {label}")
            start, end = span
            while start < end:
                stop = min(end, start + 64 * 1024)
                if not self.take(self.snapshot[start:stop]):
                    raise ValueError(f"missing or inconsistent emitted {label}")
                start = stop
        if self.position != len(self.snapshot) - 1:
            raise ValueError("trailing data after snapshot emissions")

    def list_item(self, element_type: str) -> bool:
        cons = self.take(self.cons)
        if not cons:
            self.expect(self.nil, "List constructor Nil or Cons")
        self.expect(element_type, "List element type")
        return cons

    def nat(self) -> int:
        value = 0
        while self.take(self.succ):
            value += 1
        self.expect(self.zero, "Nat constructor Z or S")
        return value

    def table(self, samples: int) -> tuple[tuple[int, ...], ...]:
        row = []
        while self.list_item(self.nat_list_type):
            if len(row) == samples:
                raise ValueError(f"more than {samples} samples")
            sample = []
            while self.list_item(self.nat_type):
                sample.append(self.nat())
            row.append(tuple(sample))
        if len(row) != samples:
            raise ValueError(f"expected {samples} samples, found {len(row)}")
        return tuple(row)


def read_rows(path: Path, names: list[str], samples: int,
              scoped: tuple[str, str] | None = None) -> list[tuple[tuple[int, ...], ...]]:
    if samples < 0 or len(set(names)) != len(names) or any(not name for name in names):
        raise ValueError("invalid observation names or sample count")
    try:
        snapshot = checked_program_snapshot(path)
    except OSError as error:
        raise ValueError(f"cannot read checked-program snapshot {path}: {error}") from error

    reader = _Reader(snapshot, snapshot.index("\n") + 1, "List", "Nat")
    remaining = reader.number() - len(names)
    if remaining < 1:
        raise ValueError("expected environment entries in addition to the observations")
    if scoped is not None and names:
        first = "0 " + _encoded_name(names[-1]) + reader.table_type
        if not snapshot.startswith(first, reader.position):
            reader = _Reader(snapshot, reader.position, *scoped)
    bodies = {}
    rows = []
    for name in reversed(names):
        encoded_name = _encoded_name(name)
        try:
            reader.expect("0 " + encoded_name, f"definition {name}")
            reader.expect(reader.table_type + "1 ", "List (List Nat) with a body")
            body_start = reader.position
            rows.append(reader.table(samples))
            bodies[encoded_name] = body_start, reader.position
        except ValueError as error:
            raise ValueError(f"observation {name}: {error}") from error

    for _ in range(remaining):
        reader.entry(bodies)
    reader.emissions(bodies, names)
    rows.reverse()
    return rows
